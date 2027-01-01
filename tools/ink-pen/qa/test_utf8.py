#!/usr/bin/env python3
"""MCP wrapper must speak UTF-8 even when the OS default encoding is
cp932 (Japanese Windows): a Japanese layer name must round-trip.
Usage: test_utf8.py BINARY WRAPPER EMPTY_OUTPUT_DIR"""
import json, os, subprocess, sys

exe, wrap, out = sys.argv[1:4]
env = dict(os.environ, PYTHONIOENCODING='cp932')
p = subprocess.Popen([sys.executable, wrap, exe, out], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, env=env)  # raw bytes on purpose
i = 0
def call(m, params):
    global i; i += 1
    p.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': i, 'method': m, 'params': params},
                             ensure_ascii=False).encode('utf-8') + b'\n')
    p.stdin.flush()
    return json.loads(p.stdout.readline().decode('utf-8'))['result']  # must decode as UTF-8
def tool(t, **a):
    o = call('tools/call', {'name': 'ink_' + t, 'arguments': a})
    assert not o['isError'], o
    return json.loads(o['content'][0]['text'])

call('initialize', {'protocolVersion': '2025-06-18'})
tool('new', width=100, height=100)
tool('layer', name='空')
st = tool('status')
assert '空' in st['layers'] and st['active_layer'] == '空', st
p.stdin.close(); assert p.wait(timeout=8) == 0
print('MCP UTF-8 under PYTHONIOENCODING=cp932 (Japanese layer name): PASS')
