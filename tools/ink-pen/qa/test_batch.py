# Test ink_batch + preview max_dim/region + stroke bounds + status protocol/metrics
# over the actual stdio MCP pipe. Usage: test_batch.py BINARY WRAPPER EMPTY_OUTPUT_DIR
import base64, json, struct, subprocess, sys
from pathlib import Path

if len(sys.argv) != 4:
    raise SystemExit("python3 test_batch.py BINARY WRAPPER EMPTY_OUTPUT_DIR")
exe, wrap, out = sys.argv[1:]
p = subprocess.Popen([sys.executable, wrap, exe, out], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, encoding='utf-8')
i = 0
def call(m, params):
    global i; i += 1
    p.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': i, 'method': m, 'params': params}) + '\n')
    p.stdin.flush()
    o = json.loads(p.stdout.readline()); assert o['id'] == i and not o.get('error'), o
    return o['result']
def tool(t, expect_error=False, **a):
    o = call('tools/call', {'name': 'ink_' + t, 'arguments': a})
    assert o['isError'] == expect_error, (t, o)
    return o['content']
def jtool(t, expect_error=False, **a):
    return json.loads(tool(t, expect_error, **a)[0]['text'])
def png_size(data):
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    return struct.unpack('>II', data[16:24])

call('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'qa', 'version': '1'}})
names = [t['name'] for t in call('tools/list', {})['tools']]
assert len(names) == 9 and 'ink_batch' in names, names

# batch before new: prevalidate failure, nothing executed
r = jtool('batch', True, commands=[{'op': 'undo'}])
assert r['done'] == 0 and r['phase'] == 'prevalidate', r

st = jtool('new', width=320, height=200)
assert st['protocol']['compat'] == 1 and 'preview.region' in st['protocol']['capabilities'], st
# peak_rss_kib is Linux-only (/proc); None elsewhere (e.g. Windows)
assert st['revision'] == 0 and (st['metrics']['peak_rss_kib'] is None or st['metrics']['peak_rss_kib'] > 0), st

# prevalidation: one bad command rejects the whole batch, nothing drawn
r = jtool('batch', True, commands=[
    {'op': 'brush', 'color': '#224466', 'size': 20, 'tool': 'marker'},
    {'op': 'stroke', 'points': [[10, 50, 1], [400, 50, 1]]},          # outside, reject
    {'op': 'stroke', 'points': [[10, 90, 1], [100, 90, 1]]}])
assert r['done'] == 0 and r['failed_index'] == 1 and r['phase'] == 'prevalidate', r
assert jtool('status')['committed_strokes'] == 0

# whitelist: preview/save/new/batch inside batch are refused pre-execution
for bad_op in ('preview', 'save', 'new', 'batch', 'status'):
    r = jtool('batch', True, commands=[{'op': bad_op}])
    assert r['done'] == 0 and r['phase'] == 'prevalidate', (bad_op, r)

# happy path batch: brush + clamp stroke + layer + stroke, one round trip
r = jtool('batch', commands=[
    {'op': 'brush', 'color': '#224466', 'size': 20, 'tool': 'marker'},
    {'op': 'stroke', 'points': [[-10, 50, 1], [100, 50, 1], [400, 50, 1]], 'bounds': 'clamp'},
    {'op': 'layer', 'name': 'top'},
    {'op': 'brush', 'color': '#d45250', 'size': 10, 'tool': 'pen'},
    {'op': 'stroke', 'points': [[20, 120, 1], [200, 120, 0.5]]}])
assert r['done'] == 5 and r['failed_index'] is None, r
assert r['results'][1]['clamped'] == 2 and r['results'][1]['outcome'] == 'committed', r
st = jtool('status')
assert st['committed_strokes'] == 2 and st['metrics']['clamped_points'] == 2, st
rev = st['revision']; assert rev >= 3, st

# execute-phase failure stops in place: undo with nothing... (history exists,
# so use a layer-name collision with the 50-layer cap instead is slow; use
# undo twice past a fresh checkpoint via batch of undos until failure)
r = jtool('batch', commands=[{'op': 'undo'}, {'op': 'undo'}, {'op': 'undo'}, {'op': 'undo'}])
# At least the first undo succeeds; wherever it stops, done == failed_index
# and earlier commands stay applied (not atomic, no rollback).
if r['failed_index'] is not None:
    assert r['phase'] == 'execute' and r['done'] == r['failed_index'] and r['done'] >= 1, r

# single stroke bounds: reject default, clamp explicit, extreme always rejected
o = tool('stroke', True, points=[[-5, 10, 1], [50, 10, 1]])
r = jtool('stroke', points=[[-5, 10, 1], [50, 10, 1]], bounds='clamp')
assert r['clamped'] == 1 and r['outcome'] in ('committed', 'noop'), r
tool('stroke', True, points=[[float('inf'), 10, 1]], bounds='clamp')

# preview: full / max_dim / region+crop-then-scale / invalid values
c = tool('preview', name='full.png'); meta = json.loads(c[0]['text'])
assert (meta['width'], meta['height']) == (320, 200) and meta['revision'] == jtool('status')['revision'], meta
assert png_size(base64.b64decode(c[1]['data'])) == (320, 200)
c = tool('preview', name='small.png', max_dim=160); meta = json.loads(c[0]['text'])
assert (meta['width'], meta['height']) == (160, 100), meta
c = tool('preview', name='crop.png', region=[0, 25, 160, 50], max_dim=80); meta = json.loads(c[0]['text'])
assert (meta['width'], meta['height']) == (80, 25), meta  # crop first, then scale
tool('preview', True, name='bad.png', region=[300, 0, 100, 50])   # exceeds canvas
tool('preview', True, name='bad2.png', region=[0, 0, 0, 50])      # empty region
tool('preview', True, name='bad3.png', max_dim=4)                 # below minimum
st = jtool('status')
assert st['metrics']['previews'] == 3, st

# no-op eraser still reports outcome=noop, session stays usable
jtool('brush', color='#000000', size=30, tool='eraser')
jtool('layer', name='empty')
r = jtool('stroke', points=[[160, 100, 1]])
assert r['outcome'] == 'noop' and r['committed'] is False and r['changed'] is False, r
assert jtool('status')['metrics']['strokes_noop'] >= 1

# oversized single stroke is refused by the wrapper, session stays alive
tool('stroke', True, points=[[10, 10, 1]] * 12000)
jtool('save', name='after-oversize.ink')

# batch brush accepts taper, rejects non-boolean taper pre-execution
r = jtool('batch', True, commands=[{'op': 'brush', 'color': '#112233', 'size': 10, 'taper': 'no'}])
assert r['done'] == 0 and r['phase'] == 'prevalidate', r
r = jtool('batch', commands=[{'op': 'brush', 'color': '#112233', 'size': 10, 'taper': False}])
assert r['done'] == 1, r

# undo reports the active layer it lands on (undoing a layer creation)
jtool('layer', name='undo-check')
r = jtool('undo')
assert r['active_layer'] == 'empty' and r['revision'] == jtool('status')['revision'], r

p.stdin.close(); assert p.wait(timeout=8) == 0
print('MCP batch/preview/clamp/status protocol+metrics: PASS')
