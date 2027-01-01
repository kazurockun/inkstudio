#!/usr/bin/env python3
"""InkStudio local stdio MCP server. No network or external Python packages.

v0.2.0 adds ink_batch (many commands in one MCP round trip), preview
max_dim/region, and stroke bounds="clamp". Batch semantics: commands are
prevalidated as a whole, then executed strictly in order; execution stops
at the first failure and reports done/failed_index. A batch is a transport
unit, not an undo unit, and is NOT atomic. If the engine connection is
lost mid-batch the outcome of the in-flight command is reported as
unknown; never resend the whole batch (that would double-draw).
"""
import base64, json, math, re, subprocess, sys, threading, uuid
from pathlib import Path

VERSION = '0.2.1'
BATCH_MAX_COMMANDS = 512
BATCH_MAX_POINTS = 32768
BATCH_OPS = ('brush', 'stroke', 'layer', 'undo')  # whitelist; no new/preview/save/batch
MAX_LINE = 8 * 1024 * 1024

def obj(**props):
    return {"type": "object", "properties": props, "additionalProperties": False}
num = {"type": "number"}; str_ = {"type": "string"}
def sch(desc, props, required=()):
    return {"description": desc, "inputSchema": dict(obj(**props), required=list(required))}
tools = {
    'ink_new': sch('Create ONE blank InkStudio CPU canvas per session; dimensions in pixels. Result includes protocol compat/capabilities, revision and metrics.',
                   {'width': {'type': 'integer', 'minimum': 16, 'maximum': 2048},
                    'height': {'type': 'integer', 'minimum': 16, 'maximum': 2048}, 'background': str_},
                   ['width', 'height']),
    'ink_brush': sch('Select a brush; #RRGGBB, width in pixels, tool=pen/soft/eraser/marker. pen/soft taper naturally at '
                      'stroke ends (ends and dots end up far thinner than size); for uniform lines or dots use tool=marker or '
                      'taper=false (full width to the ends; width at pressure 0 also grows, about 16px at size 60 vs 6px).',
                     dict(color=str_, size=num, tool={'enum': ['pen', 'soft', 'eraser', 'marker'], 'type': 'string'}, opacity=num,
                          taper={'type': 'boolean'}),
                     ['color', 'size']),
    'ink_stroke': sch('Draw one freehand line (or one point) using [x,y,pressure] samples; pressure is 0..1 and positions in document pixels. '
                      'bounds="reject" (default) rejects the whole stroke if any sample is outside the canvas; bounds="clamp" pulls finite '
                      'out-of-canvas coordinates onto the edge and reports how many were clamped. Result: committed/changed/outcome '
                      '(committed|noop|unknown)/clamped/revision. outcome="unknown" means unconfirmed: do not blindly resend.',
                      dict(points={'type': 'array', 'minItems': 1, 'maxItems': 2048,
                                   'items': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': num}},
                           bounds={'enum': ['reject', 'clamp'], 'type': 'string'}),
                      ['points']),
    'ink_batch': sch('Execute many commands in ONE round trip, in order. commands is a list of {"op": ...} objects; allowed ops: '
                     'brush, stroke, layer, undo (no new/preview/save/batch). All commands are prevalidated before any executes. '
                     'Execution stops at the first failure: result has done, failed_index, error and per-command results; resume from '
                     'failed_index, NEVER resend the whole batch (earlier strokes are already drawn). A batch is not atomic and not '
                     'an undo unit. Limits: 512 commands, 32768 total stroke points.',
                     {'commands': {'type': 'array', 'minItems': 1, 'maxItems': BATCH_MAX_COMMANDS,
                                   'items': {'type': 'object'}}},
                     ['commands']),
    'ink_layer': sch('Create or select a named paint layer. New layers go on top.', {'name': str_}, ['name']),
    'ink_undo': sch('Reverse the most recent native drawing/layer edit. History keeps the most recent 200 entries (layer creation '
                    'counts as a step, so about 199 edits are undoable in practice). Result reports active_layer (undo can move it), can_undo and revision.', {}),
    'ink_status': sch('Canvas dimensions, layers, commit counter, revision, protocol compat/capabilities and metrics '
                      '(command/stroke counts, clamped points, previews, uptime, peak RSS).', {}),
    'ink_preview': sch('Save a PNG and return the actual canvas as an image for visual feedback. No image generation. '
                       'Optional region [x,y,w,h] crops in document pixels (must lie fully inside the canvas); optional max_dim '
                       'caps the longer side after cropping (aspect preserved, never upscales). Result includes the revision rendered.',
                       {'name': str_, 'max_dim': {'type': 'integer', 'minimum': 16, 'maximum': 2048},
                        'region': {'type': 'array', 'minItems': 4, 'maxItems': 4, 'items': {'type': 'integer'}}}),
    'ink_save': sch('Save the layered document in the native .ink format.', {'name': str_}),
}

class EngineLost(Exception):
    pass

class BatchInvalid(Exception):
    def __init__(self, index, message):
        super().__init__(message); self.index = index

def _finite(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

def validate_batch(commands, canvas):
    """Prevalidate every command before any executes. Raises BatchInvalid."""
    if not isinstance(commands, list) or not 1 <= len(commands) <= BATCH_MAX_COMMANDS:
        raise BatchInvalid(None, f'commands must be a list of 1..{BATCH_MAX_COMMANDS}')
    if canvas is None:
        raise BatchInvalid(None, 'ink_new first (batch needs known canvas size)')
    w, h = canvas
    total_points = 0
    for i, c in enumerate(commands):
        def bad(msg):
            raise BatchInvalid(i, msg)
        if not isinstance(c, dict):
            bad('command must be an object')
        op = c.get('op')
        if op not in BATCH_OPS:
            bad(f'op {op!r} not allowed in batch (allowed: {", ".join(BATCH_OPS)})')
        keys = set(c) - {'op'}
        if op == 'brush':
            if not {'color', 'size'} <= keys <= {'color', 'size', 'tool', 'opacity', 'taper'}:
                bad('brush needs color+size, optional tool/opacity/taper only')
            if 'taper' in c and not isinstance(c['taper'], bool):
                bad('taper must be true or false')
            if not isinstance(c['color'], str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', c['color']):
                bad('color must be #RRGGBB')
            if not _finite(c['size']) or not 0.5 <= c['size'] <= 256:
                bad('size must be 0.5..256')
            if c.get('tool', 'pen') not in ('pen', 'soft', 'eraser', 'marker'):
                bad('tool must be pen/soft/eraser/marker')
            if 'opacity' in c and (not _finite(c['opacity']) or not 0.01 <= c['opacity'] <= 1):
                bad('opacity must be 0.01..1')
        elif op == 'stroke':
            if not {'points'} <= keys <= {'points', 'bounds'}:
                bad('stroke needs points, optional bounds only')
            bounds = c.get('bounds', 'reject')
            if bounds not in ('reject', 'clamp'):
                bad('bounds must be reject or clamp')
            pts = c['points']
            if not isinstance(pts, list) or not 1 <= len(pts) <= 2048:
                bad('points must be a list of 1..2048 samples')
            total_points += len(pts)
            if total_points > BATCH_MAX_POINTS:
                bad(f'total stroke points exceed {BATCH_MAX_POINTS}')
            for p in pts:
                if not isinstance(p, list) or len(p) != 3 or not all(_finite(v) for v in p):
                    bad('each point must be [x,y,pressure] finite numbers')
                x, y, pr = p
                if not 0 <= pr <= 1:
                    bad('pressure outside 0..1')
                if bounds == 'reject' and not (0 <= x < w and 0 <= y < h):
                    bad('coordinates outside canvas (bounds=reject)')
                if bounds == 'clamp' and (abs(x) > 1e6 or abs(y) > 1e6):
                    bad('coordinates must be finite')
        elif op == 'layer':
            if keys != {'name'}:
                bad('layer needs name only')
            n = c['name']
            if not isinstance(n, str) or not n.strip() or len(n) > 60 or n == 'Background' \
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in n):
                bad('invalid/reserved layer name')
        elif op == 'undo':
            if keys:
                bad('undo takes no arguments')
    return total_points

def rpc(id, result=None, error=None):
    msg = {'jsonrpc': '2.0', 'id': id, ('error' if error is not None else 'result'): (error if error is not None else result)}
    print(json.dumps(msg, ensure_ascii=False, separators=(',', ':')), flush=True)

def main():
    sys.stdout.reconfigure(encoding='utf-8', newline='\n')
    if len(sys.argv) != 3:
        sys.exit('Usage: python3 inkpen_mcp.py ABSOLUTE_INK_PEN_BINARY PRIVATE_OUTPUT_DIRECTORY')
    exe, root = Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    # A .py engine path is launched through this Python, so QA fakes work
    # on Windows too (where .py files are not directly executable).
    engine_cmd = [sys.executable, str(exe), str(root)] if exe.suffix == '.py' else [str(exe), str(root)]
    proc = subprocess.Popen(engine_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            encoding='utf8', bufsize=1)
    lock = threading.Lock()  # one command/batch at a time against the engine
    canvas = None
    dead = False

    def send(cmd):
        """One engine round trip. Raises EngineLost if the reply never arrives:
        the command may or may not have been applied (outcome unknown)."""
        nonlocal dead
        if dead:
            raise EngineLost('engine connection lost earlier; restart MCP server')
        try:
            proc.stdin.write(json.dumps(cmd) + '\n'); proc.stdin.flush()
        except (OSError, ValueError) as e:
            dead = True
            raise EngineLost(f'engine write failed ({e}); outcome unknown, do not resend')
        s = proc.stdout.readline()
        if not s:
            dead = True
            raise EngineLost('engine exited; outcome unknown, do not resend, restart MCP server')
        return json.loads(s)

    def run_batch(commands):
        """Returns (payload_dict, is_error)."""
        try:
            total = validate_batch(commands, canvas)
        except BatchInvalid as e:
            return {'done': 0, 'failed_index': e.index, 'phase': 'prevalidate',
                    'error': str(e), 'results': [],
                    'note': 'nothing executed; fix and resend the whole batch'}, True
        results = []
        for i, cmd in enumerate(commands):
            try:
                answer = send(cmd)
            except EngineLost as e:
                return {'done': i, 'unknown_index': i, 'phase': 'unknown',
                        'error': str(e), 'results': results, 'total_points': total,
                        'do_not_resend': True,
                        'note': 'commands before unknown_index are drawn; the in-flight '
                                'command may or may not be. Check status/preview after restart.'}, True
            if not answer.get('ok'):
                return {'done': i, 'failed_index': i, 'phase': 'execute',
                        'error': answer.get('error', 'engine command failed'),
                        'results': results, 'total_points': total,
                        'note': 'commands before failed_index are drawn; resume from '
                                'failed_index, never resend the whole batch'}, False
            results.append(answer['result'])
        return {'done': len(commands), 'failed_index': None, 'phase': 'complete',
                'results': results, 'total_points': total}, False

    try:
        while True:
            line = sys.stdin.buffer.readline(MAX_LINE + 1)
            if not line:
                break
            if len(line) > MAX_LINE:
                break
            try:
                m = json.loads(line)
            except (ValueError, UnicodeError):
                rpc(None, error={'code': -32700, 'message': 'parse error'}); continue
            if not isinstance(m, dict):
                rpc(None, error={'code': -32600, 'message': 'invalid request'}); continue
            method = m.get('method'); id = m.get('id')
            if 'id' not in m:
                continue
            if method == 'initialize':
                v = m.get('params', {}).get('protocolVersion')
                supported = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
                rpc(id, {'protocolVersion': v if v in supported else supported[0],
                         'capabilities': {'tools': {}},
                         'serverInfo': {'name': 'ink-pen', 'version': VERSION}}); continue
            if method == 'ping':
                rpc(id, {}); continue
            if method == 'tools/list':
                rpc(id, {'tools': [dict(name=k, **t) for k, t in tools.items()]}); continue
            if method != 'tools/call':
                rpc(id, error={'code': -32601, 'message': 'method not found'}); continue
            try:
                args = m['params']; name = args['name']
                if name not in tools:
                    raise ValueError('tool not found')
                inp = args.get('arguments', {}); op = name[4:]
                if not isinstance(inp, dict) or 'op' in inp:
                    raise ValueError('expected object of tool parameters')
                with lock:
                    if op == 'batch':
                        payload, is_error = run_batch(inp.get('commands'))
                        rpc(id, {'content': [{'type': 'text',
                                               'text': json.dumps(payload, ensure_ascii=False)}],
                                 'isError': is_error})
                        continue
                    if op == 'stroke' and not (isinstance(inp.get('points'), list) and 1 <= len(inp['points']) <= 2048):
                        raise ValueError('points must be a list of 1..2048 samples')
                    cmd = {**inp, 'op': op}
                    if op in ('preview', 'save') and 'name' not in cmd:
                        cmd['name'] = op + '-' + uuid.uuid4().hex + ('.png' if op == 'preview' else '.ink')
                    answer = send(cmd)
                    if not answer['ok']:
                        raise ValueError(answer.get('error', 'engine command failed'))
                    if op == 'new':
                        canvas = (answer['result']['width'], answer['result']['height'])
                    content = [{'type': 'text', 'text': json.dumps(answer['result'], ensure_ascii=False)}]
                    if op == 'preview':
                        # Only read after the native bridge created and validated this unique file.
                        image = root / answer['result']['name']
                        content.append({'type': 'image', 'mimeType': 'image/png',
                                        'data': base64.b64encode(image.read_bytes()).decode('ascii')})
                    rpc(id, {'content': content, 'isError': False})
            except EngineLost as e:
                rpc(id, {'content': [{'type': 'text', 'text': str(e)}], 'isError': True})
            except (OSError, RuntimeError, ValueError, TypeError, KeyError) as e:
                rpc(id, {'content': [{'type': 'text', 'text': str(e)}], 'isError': True})
    finally:
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.terminate(); proc.wait(timeout=3)

if __name__ == '__main__':
    main()
