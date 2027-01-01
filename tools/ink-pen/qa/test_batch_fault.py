# Fault injection: engine dies mid-batch without replying. The wrapper must
# report phase="unknown" + do_not_resend (never invite a whole-batch resend,
# which would double-draw), and refuse further commands.
# Usage: test_batch_fault.py WRAPPER
import json, subprocess, sys, tempfile
from pathlib import Path

if len(sys.argv) != 2:
    raise SystemExit("python3 test_batch_fault.py WRAPPER")
wrap = sys.argv[1]
FAKE = '''#!/usr/bin/env python3
import sys, json
n = 0
for line in sys.stdin:
    c = json.loads(line); n += 1
    if c['op'] == 'stroke' and n >= 4:
        sys.exit(3)  # die mid-batch without replying: outcome unknown
    r = {'width': c['width'], 'height': c['height']} if c['op'] == 'new' else \\
        {'committed': True, 'outcome': 'committed'} if c['op'] == 'stroke' else {}
    print(json.dumps({'ok': True, 'result': r}), flush=True)
'''
with tempfile.TemporaryDirectory() as d:
    fake = Path(d) / 'fake_engine.py'
    fake.write_text(FAKE)  # wrapper launches .py engines via Python (Windows-safe)
    p = subprocess.Popen([sys.executable, wrap, str(fake), d], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, encoding='utf-8')
    i = 0
    def call(m, params):
        global i; i += 1
        p.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': i, 'method': m, 'params': params}) + '\n')
        p.stdin.flush()
        return json.loads(p.stdout.readline())['result']
    def tool(t, **a):
        return call('tools/call', {'name': 'ink_' + t, 'arguments': a})
    call('initialize', {'protocolVersion': '2025-06-18'})
    assert tool('new', width=100, height=100)['isError'] is False
    o = tool('batch', commands=[
        {'op': 'brush', 'color': '#112233', 'size': 5},
        {'op': 'stroke', 'points': [[1, 1, 1], [50, 50, 1]]},
        {'op': 'stroke', 'points': [[2, 2, 1], [60, 60, 1]]},
        {'op': 'stroke', 'points': [[3, 3, 1], [70, 70, 1]]}])
    assert o['isError'] is True, o
    r = json.loads(o['content'][0]['text'])
    assert r['phase'] == 'unknown' and r['done'] == 2 and r['unknown_index'] == 2, r
    assert r['do_not_resend'] is True and len(r['results']) == 2, r
    # Session is dead afterwards; further commands error instead of guessing.
    assert tool('status')['isError'] is True
    p.stdin.close(); p.wait(timeout=8)
print('MCP batch fault injection (unknown outcome, do_not_resend): PASS')
