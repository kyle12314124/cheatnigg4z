"""Pure maths: angles, projection, distance, plausibility.

Nothing here touches the game or the OS, so every function is checkable in a
selftest with no process running.
"""

from __future__ import annotations

import math
import struct

CHUNK_COUNT = 32                 # 32 chunks x 512 slots = the whole 16384 list
PITCH_CANDIDATES = (0x78, 0x70, 0x80, 0x68, 0x88)
UNITS_PER_METRE = 0.01905        # one Source unit, in metres


def norm_deg(a: float) -> float:
    """Wrap an angle into (-180, 180]."""
    while a > 180.0:
        a -= 360.0
    while a < -180.0:
        a += 360.0
    return a


def angles_to(eye, target):
    """Aim angles for a direction, in the engine's convention: pitch is negative
    when looking up, yaw is measured from +X toward +Y."""
    dx = target[0] - eye[0]
    dy = target[1] - eye[1]
    dz = target[2] - eye[2]
    flat = math.hypot(dx, dy)
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = -math.degrees(math.atan2(dz, flat)) if (flat or dz) else 0.0
    return pitch, yaw


def project(eye, ang, point, w: float, h: float, fov: float = 90.0,
            tans=None):
    """World -> screen.

    `tans` is (tan(hfov/2), tan(vfov/2)) read from the live view matrix. Pass it
    and the projection is exact for whatever the camera is doing right now -
    which matters because the field of view is not a constant: scoping narrows
    it from 106 degrees to 40 or 15, and a fixed 90 renders every body at the
    wide angle, so the boxes shrink to specks over a zoomed model.

    Without `tans` it falls back to the engine's Hor+ layout: a 90 degree
    horizontal reference and a vertical field of view three quarters of it.
    """
    pr = math.radians(ang[0])
    yr = math.radians(ang[1])
    cp, sp = math.cos(pr), math.sin(pr)
    cy, sy = math.cos(yr), math.sin(yr)

    fwd = (cp * cy, cp * sy, -sp)
    right = (sy, -cy, 0.0)
    up = (right[1] * fwd[2] - right[2] * fwd[1],
          right[2] * fwd[0] - right[0] * fwd[2],
          right[0] * fwd[1] - right[1] * fwd[0])

    dx, dy, dz = point[0] - eye[0], point[1] - eye[1], point[2] - eye[2]
    depth = dx * fwd[0] + dy * fwd[1] + dz * fwd[2]
    if depth <= 0.01:
        return None

    if tans and tans[0] > 0.01 and tans[1] > 0.01:
        th, tv = tans
    else:
        # The engine's Hor+ layout: a 90 degree vertical reference widened 4:3,
        # which is a 106 degree horizontal field of view at 16:9 - CS2's default.
        f = fov if 1.0 < fov < 179.0 else 90.0
        tan_h = math.tan(math.radians(f) * 0.5)
        tv = tan_h * 0.75
        th = tv * (w / h)

    rx = dx * right[0] + dy * right[1] + dz * right[2]
    ux = dx * up[0] + dy * up[1] + dz * up[2]
    return (w * 0.5 * (1.0 + (rx / depth) / th),
            h * 0.5 * (1.0 - (ux / depth) / tv))


def dist3(a, b) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 +
                     (a[2] - b[2]) ** 2)


def dist_m(a, b) -> float:
    return dist3(a, b) * UNITS_PER_METRE


def plausible(v) -> bool:
    """A world position that could belong to a body on a CS2 map."""
    if v is None:
        return False
    if any(x != x for x in v):
        return False
    if abs(v[0]) >= 20000 or abs(v[1]) >= 20000 or abs(v[2]) >= 5000:
        return False
    return not (v[0] == 0.0 and v[1] == 0.0 and v[2] == 0.0)


def pitch_for(raw: bytes, want: int, pitches=PITCH_CANDIDATES) -> int:
    """The slot pitch that puts `want` exactly on a slot boundary, or 0.

    Pure, so it can be checked without a game: a chunk read at the wrong pitch
    never touches offset 0 of an entry, which is the whole reason the list can
    look empty while a match is running."""
    for pitch in pitches:
        for o in range(0, len(raw) - 7, pitch):
            if struct.unpack_from("<Q", raw, o)[0] == want:
                return pitch
    return 0


def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def lerp_colour(a, b, t: float):
    t = clamp(t, 0.0, 1.0)
    return (a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t)


def health_colour(frac: float):
    """Green at full, amber at half, red at empty - one gradient, three stops."""
    green = (0.22, 0.93, 0.42)
    amber = (0.98, 0.78, 0.20)
    red = (0.96, 0.26, 0.30)
    if frac >= 0.5:
        return lerp_colour(amber, green, (frac - 0.5) * 2.0)
    return lerp_colour(red, amber, frac * 2.0)
