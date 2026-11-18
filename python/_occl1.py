"""Throwaway: is the map's .occlusion file plain world-space triangles?

CS:GO and CS2 ship maps/de_<map>.custom.occlusion - the sound-occlusion mesh that
Hammer bakes from the map's solid brushes. It is walls, floors and ceilings as
geometry, which is exactly what a wall test needs. If it is float triangles, the
phase-free in-bounds test lights up straight away.
"""
import array
import math
import struct

MAP = (r"C:\Program Files (x86)\Steam\steamapps\common"
       r"\Counter-Strike Global Offensive\game\csgo\maps\de_dust2.vpk")
BASE = 44197
WANT = "occlusion"

f = open(MAP, "rb")
_s, _v, tree, data_sec, _a, _o, _sg = struct.unpack("<7I", f.read(28))
f.seek(28)
blob = f.read(tree)
pos = 0


def cstr():
    global pos
    end = blob.index(b"\0", pos)
    s = blob[pos:end].decode("utf-8", "replace")
    pos = end + 1
    return s


entries = []
while pos < len(blob) - 1:
    ext = cstr()
    if not ext:
        break
    while True:
        path = cstr()
        if not path:
            break
        while True:
            name = cstr()
            if not name:
                break
            while True:
                save = pos
                if pos + 18 > len(blob):
                    break
                _crc, pre, arch = struct.unpack_from("<IHH", blob, pos)
                off, ln, term = struct.unpack_from("<IIH", blob, pos + 8)
                if not (term == 0xFFFF and arch == 0x7FFF
                        and off + ln <= data_sec and ln > 0):
                    pos = save
                    break
                pos += 18 + pre
                entries.append((f"{path}/{name}.{ext}".lstrip("/"), off, ln))

hit = [e for e in entries if WANT in e[0]]
for name, off, ln in hit:
    print(f"{name}  {ln} bytes")

name, off, ln = [e for e in hit if e[2] > 1000][0]
f.seek(BASE + off)
raw = f.read(ln)
f.close()
open(r"C:\Users\123\AppData\Local\Temp\dust2.occlusion", "wb").write(raw)
print(f"\n{len(raw)} bytes, head:")
print(" ", raw[:64].hex())
print(" ", "".join(chr(b) if 32 <= b < 127 else "." for b in raw[:64]))

vals = array.array("f")
vals.frombytes(raw[:len(raw) - (len(raw) % 4)])
n = len(vals)
inb = 0
for i in range(0, n, 997):
    v = vals[i]
    if -8000.0 < v < 8000.0:
        inb += 1
print(f"\nsampled floats in map range: {inb}/{len(range(0, n, 997))}"
      f" = {inb / max(1, len(range(0, n, 997))):.3f}")

# triangle soup: does a group of 9 consecutive floats form a plausible face?
tri = 0
tot = 0
prev = None
for i in range(0, n - 9, 9):
    x, y, z = vals[i], vals[i + 1], vals[i + 2]
    if not (-8000 < x < 8000 and -8000 < y < 8000 and -8000 < z < 8000):
        prev = None
        continue
    a, b = (vals[i + 3], vals[i + 4], vals[i + 5]), (vals[i + 6],
                                                       vals[i + 7],
                                                       vals[i + 8])
    tot += 1
    d1 = math.dist((x, y, z), a)
    d2 = math.dist(a, b)
    if 0.01 < d1 < 2000 and 0.01 < d2 < 2000:
        tri += 1
print(f"aligned 9-float faces that look like vertices: {tri}/{tot}")
