#!/usr/bin/env python3
"""Bench: N strokes via MCP one-by-one vs ink_batch. Usage: bench.py BINARY WRAPPER [N]
Reports MCP round trips, wall time, PNG identity and status metrics (peak RSS)."""
import hashlib, json, math, subprocess, sys, tempfile, time
from pathlib import Path

EXE, WRAP = sys.argv[1], sys.argv[2]
N = int(sys.argv[3]) if len(sys.argv) > 3 else 200

def strokes(n):
    out = []
    for i in range(n):
        y = 20 + (i % 40) * 10
        pts = [[10 + j * 8, y + 4 * math.sin(j / 3 + i), 0.6] for j in range(20)]
        out.append(pts)
    return out

class Mcp:
    def __init__(self, outdir):
        self.p = subprocess.Popen([sys.executable, WRAP, EXE, outdir],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding='utf-8')
        self.i = 0; self.calls = 0
        self.call('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'bench', 'version': '1'}})
    def call(self, m, params):
        self.i += 1
        self.p.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': self.i, 'method': m, 'params': params}) + '\n')
        self.p.stdin.flush()
        o = json.loads(self.p.stdout.readline())
        assert o['id'] == self.i and not o.get('error'), o
        return o['result']
    def tool(self, t, **a):
        self.calls += 1
        o = self.call('tools/call', {'name': 'ink_' + t, 'arguments': a})
        assert not o['isError'], o
        return o['content']
    def close(self):
        self.p.stdin.close(); self.p.wait(timeout=10)

def run(mode):
    with tempfile.TemporaryDirectory() as d:
        m = Mcp(d)
        t0 = time.perf_counter()
        m.tool('new', width=640, height=480)
        m.tool('brush', color='#3355aa', size=6, tool='marker')
        ss = strokes(N)
        if mode == 'batch':
            cmds = [{'op': 'stroke', 'points': s} for s in ss]
            for k in range(0, len(cmds), 128):
                m.tool('batch', commands=cmds[k:k+128])
        else:
            for s in ss:
                m.tool('stroke', points=s)
        t_draw = time.perf_counter() - t0
        st = json.loads(m.tool('status')[0]['text'])
        pv = m.tool('preview', name='bench.png')
        meta = json.loads(pv[0]['text'])
        png = (Path(d) / 'bench.png').read_bytes()
        total = time.perf_counter() - t0
        m.close()
        return {'mode': mode, 'strokes': N, 'mcp_calls': m.calls,
                'draw_s': round(t_draw, 3), 'total_s': round(total, 3),
                'png_sha256': hashlib.sha256(png).hexdigest()[:16], 'png_bytes': len(png),
                'status': {k: st.get(k) for k in ('committed_strokes', 'revision', 'metrics', 'protocol') if k in st},
                'preview_meta': meta}

res = [run('single')]
try:
    res.append(run('batch'))
    res.append({'png_identical': res[0]['png_sha256'] == res[1]['png_sha256']})
except Exception as e:
    res.append({'batch': 'unavailable', 'error': str(e)[:200]})
print(json.dumps(res, indent=1, ensure_ascii=False))
