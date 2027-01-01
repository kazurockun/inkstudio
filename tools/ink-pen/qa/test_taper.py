#!/usr/bin/env python3
"""brush taper check: pen size 60, pressure 1, two-point line.
Default (taper on) ends are far thinner than 60px; taper=false keeps
about full width to the ends. Usage: test_taper.py /path/to/ink-pen
Standard library only."""
import json, struct, subprocess, sys, tempfile, zlib
from pathlib import Path


def read_png(path):
    b = path.read_bytes(); pos = 8; data = b''
    while pos < len(b):
        n, kind = struct.unpack('>I4s', b[pos:pos + 8]); body = b[pos + 8:pos + 8 + n]; pos += 12 + n
        if kind == b'IHDR': w, h, _, ctype = struct.unpack('>IIBB', body[:10])
        if kind == b'IDAT': data += body
    bpp = {2: 3, 6: 4}[ctype]; raw = zlib.decompress(data); stride = w * bpp
    prev = bytearray(stride); rows = []
    for y in range(h):
        f = raw[y * (stride + 1)]; r = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride if f else 0):
            a = r[i - bpp] if i >= bpp else 0; u = prev[i]; c = prev[i - bpp] if i >= bpp else 0
            q = a + u - c; d = (abs(q - a), abs(q - u), abs(q - c))
            r[i] = (r[i] + (0, a, u, (a + u) // 2, (a, u, c)[d.index(min(d))])[f]) & 255
        rows.append(r); prev = r
    return w, h, lambda x, y: tuple(rows[y][x * bpp:x * bpp + 3])


def column_height(exe, taper):
    with tempfile.TemporaryDirectory() as d:
        cmds = [
            {'op': 'new', 'width': 220, 'height': 140},
            {'op': 'brush', 'color': '#202020', 'size': 60, 'tool': 'pen', 'taper': taper},
            {'op': 'stroke', 'points': [[40, 70, 1], [180, 70, 1]]},
            {'op': 'preview', 'name': 'p.png'},
        ]
        p = subprocess.run([exe, d], input='\n'.join(json.dumps(c) for c in cmds),
                           capture_output=True, encoding='utf-8')
        assert p.returncode == 0, p.stderr
        w, h, at = read_png(Path(d) / 'p.png')
        dark = lambda x: sum(1 for y in range(h) if at(x, y)[0] < 128)
        return dark(44), dark(110), dark(176)  # near start, centre, near end


exe = sys.argv[1]
on = column_height(exe, True)
off = column_height(exe, False)
print(f'taper on:  start/centre/end heights {on}')
print(f'taper off: start/centre/end heights {off}')
# two-point line with taper: the whole line stays thin (about 6px)
assert max(on) <= 20, on
assert off[0] >= 50 and off[1] >= 55 and off[2] >= 50, off
print('brush taper (default thin ends, taper=false full width): PASS')
