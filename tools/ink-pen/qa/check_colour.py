#!/usr/bin/env python3
"""色ずれの確かめ。使い方: python3 check_colour.py /path/to/ink-pen  （標準ライブラリだけ）"""
import json, math, struct, subprocess, sys, tempfile, time, zlib
from pathlib import Path

COLOURS = ['#ff0000', '#00ff00', '#0000ff', '#ffff00', '#ff00ff', '#00ffff', '#808080', '#ff8000']
rgb = lambda c: tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))

class Pen:
    def __init__(self, exe):
        self.dir = Path(tempfile.mkdtemp())
        self.p = subprocess.Popen([exe, str(self.dir)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, encoding='utf-8')
    def __call__(self, op, **a):
        self.p.stdin.write(json.dumps({'op': op, **a}) + '\n'); self.p.stdin.flush()
        r = json.loads(self.p.stdout.readline()); assert r['ok'], r
        return r['result']

def read_png(path):
    b = path.read_bytes(); pos = 8; data = b''
    while pos < len(b):
        n, kind = struct.unpack('>I4s', b[pos:pos + 8]); body = b[pos + 8:pos + 8 + n]; pos += 12 + n
        if kind == b'IHDR': w, h, _, ctype = struct.unpack('>IIBB', body[:10])
        if kind == b'IDAT': data += body
    bpp = {2: 3, 6: 4}[ctype]; raw = zlib.decompress(data); stride = w * bpp; prev = bytearray(stride); rows = []
    for y in range(h):
        f = raw[y * (stride + 1)]; r = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride if f else 0):
            a = r[i - bpp] if i >= bpp else 0; u = prev[i]; c = prev[i - bpp] if i >= bpp else 0
            q = a + u - c; d = (abs(q - a), abs(q - u), abs(q - c))
            r[i] = (r[i] + (0, a, u, (a + u) // 2, (a, u, c)[d.index(min(d))])[f]) & 255
        rows.append(r); prev = r
    return lambda x, y: tuple(rows[y][x * bpp:x * bpp + 3])

def short_lines(pen, count, y0):
    """8色を順に替えながら短い線を引き、各線の色を見る"""
    spots = []
    for k in range(count):
        x, y = 20 + (k % 10) * 70, y0 + (k // 10) * 20
        pen('brush', color=COLOURS[k % 8], size=12, tool='marker')
        pen('stroke', points=[[x, y, 1], [x + 40, y, 1]]); spots.append((x + 20, y))
    pen('preview', name='p.png'); at = read_png(pen.dir / 'p.png')
    return sum(at(*s) != rgb(COLOURS[k % 8]) for k, s in enumerate(spots))

def case_a(exe):
    """同じ場所で終わる大きな円を続けて描く"""
    pen = Pen(exe); pen('new', width=1600, height=1000); noop = 0
    for k in range(6):
        pen('layer', name=f'L{k}')   # 空のレイヤーに描くので、noop が返れば必ず誤り
        pen('brush', color='#202020', size=200, tool='marker')
        pts = [[1100 + r * math.cos(t), 500 + r * math.sin(t), 1]
               for i in range(2001) for r, t in [(330 * (1 - i / 2000), i / 2000 * math.tau * 12)]]
        noop += pen('stroke', points=pts)['outcome'] == 'noop'
    pen('layer', name='lines')
    return noop, short_lines(pen, 200, 20)

def case_b(exe):
    """1本で5秒より長くかかる線のあとに短い線を描く"""
    for n in (200, 400, 800, 1600):
        pen = Pen(exe); pen('new', width=2048, height=2048)
        pen('brush', color='#202020', size=256, tool='marker'); t = time.time()
        r = pen('stroke', points=[[10 if i % 2 else 2000, 700 + i * 0.5, 1] for i in range(n)])
        sec = time.time() - t
        if sec >= 5 or r['outcome'] == 'unknown': break
    return r['outcome'], sec, short_lines(pen, 60, 20)

exe = sys.argv[1]; bad = 0
for i in range(3):
    noop, wrong = case_a(exe); bad += noop + wrong
    print(f'A-{i + 1}: 誤ったnoop {noop}/6、違う色 {wrong}/200')
out, sec, wrong = case_b(exe); bad += wrong + (out != 'committed')
print(f'B: 最初の線 {out}（{sec:.1f}秒）、違う色 {wrong}/60')
print('OK' if not bad else 'NG: 色ずれあり'); sys.exit(bool(bad))
