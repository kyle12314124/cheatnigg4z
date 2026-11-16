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


def project_matrix(pos, m, w: float, h: float, flip: bool = False):
    """World -> screen through the game's own view-projection matrix.

    This is the exact answer, and it is exact for a reason the angle-based path
    can only approximate: the matrix already contains the camera position, the
    camera rotation (recoil included, because it is the matrix the renderer just
    used), and the projection - so the field of view, the scope zoom and the
    viewmodel scale are all whatever they are right now, with nothing derived
    and nothing assumed.

    Layout: Source 2 stores the combined matrix with the `w` coefficients in
    elements 12..15, so a world point becomes

        x = m0*px + m1*py + m2*pz + m3
        y = m4*px + m5*py + m6*pz + m7
        w = m12*px + m13*py + m14*pz + m15

    and the divide by `w` is the perspective. `flip` transposes first, for a
    build that stores the other way round; the caller decides which by testing,
    never by guessing.

    Returns None when the point is behind the camera, which is the `w <= 0`
    case - the same test the renderer uses to clip."""
    if flip:
        m = (m[0], m[4], m[8], m[12], m[1], m[5], m[9], m[13],
             m[2], m[6], m[10], m[14], m[3], m[7], m[11], m[15])
    px, py, pz = pos[0], pos[1], pos[2]
    depth = m[12] * px + m[13] * py + m[14] * pz + m[15]
    if depth <= 0.001:
        return None
    x = m[0] * px + m[1] * py + m[2] * pz + m[3]
    y = m[4] * px + m[5] * py + m[6] * pz + m[7]
    return (w * 0.5 * (1.0 + x / depth), h * 0.5 * (1.0 - y / depth))


def project_tans(m):
    """(tan(hfov/2), tan(vfov/2)) if `m` is a projection-only matrix, else None.

    A projection matrix has a zero third column top-half and -1 at [11], so
    elements 3 and 7 are the discriminator: the combined world-to-projection
    matrix has the view rotation multiplied in and they are not zero."""
    if abs(m[3]) > 1e-2 or abs(m[7]) > 1e-2:
        return None
    th, tv = abs(m[0]), abs(m[5])
    if not (0.05 < th < 50.0 and 0.05 < tv < 50.0):
        return None
    return (1.0 / th, 1.0 / tv)


def matrix_axes(m, flip: bool = False):
    """(forward, right) unit vectors for the camera that built this matrix.

    The combined world-to-projection matrix keeps its `w` coefficients in
    elements 12..14, and projection divides by that - so the row is the camera's
    forward direction, scaled. Row one is the same thing for screen-x, which
    makes it the camera's right vector.

    This is how the overlay proves a matrix is the live camera without trusting
    an angle read: project a point along the derived forward and it must land on
    the crosshair, whatever the field of view.

    Returns None if either row is degenerate."""
    if flip:
        m = (m[0], m[4], m[8], m[12], m[1], m[5], m[9], m[13],
             m[2], m[6], m[10], m[14], m[3], m[7], m[11], m[15])
    fx, fy, fz = m[12], m[13], m[14]
    rx, ry, rz = m[0], m[1], m[2]
    f_len = math.sqrt(fx * fx + fy * fy + fz * fz)
    r_len = math.sqrt(rx * rx + ry * ry + rz * rz)
    if f_len < 1e-6 or r_len < 1e-6:
        return None
    return ((fx / f_len, fy / f_len, fz / f_len),
            (rx / r_len, ry / r_len, rz / r_len))


def _solve3(rows, rhs):
    """Cramer's rule for a 3x3 system, or None if it is singular."""
    a, b, c = rows

    def det(p, q, r):
        return (p[0] * (q[1] * r[2] - q[2] * r[1])
                - p[1] * (q[0] * r[2] - q[2] * r[0])
                + p[2] * (q[0] * r[1] - q[1] * r[0]))

    d = det(a, b, c)
    if abs(d) < 1e-9:
        return None
    return (det((rhs[0], a[1], a[2]), (rhs[1], b[1], b[2]),
                (rhs[2], c[1], c[2])) / d,
            det((a[0], rhs[0], a[2]), (b[0], rhs[1], b[2]),
                (c[0], rhs[2], c[2])) / d,
            det((a[0], a[1], rhs[0]), (b[0], b[1], rhs[1]),
                (c[0], c[1], rhs[2])) / d)


def camera_from_matrix(m, flip: bool = False):
    """(eye, (pitch, yaw)) recovered from a world-to-projection matrix.

    The camera sits where three planes meet: the screen centre ray, the screen
    right ray, and the `w` divide. That is the null vector of rows 0, 1 and 3,
    three equations in three unknowns, solved exactly.

    This matters beyond tidiness. Reading the eye from our own pawn is only
    correct while we are alive - after death the camera is the spectate view and
    the boxes were drawn from the corpse. The matrix has no such opinion: it
    describes the camera that drew the frame, whoever it happens to be attached
    to.

    Returns None if the rows are degenerate."""
    if flip:
        m = (m[0], m[4], m[8], m[12], m[1], m[5], m[9], m[13],
             m[2], m[6], m[10], m[14], m[3], m[7], m[11], m[15])
    eye = _solve3(((m[0], m[1], m[2]),
                   (m[4], m[5], m[6]),
                   (m[12], m[13], m[14])),
                  (-m[3], -m[7], -m[15]))
    if eye is None:
        return None
    axes = matrix_axes(m)
    if axes is None:
        return None
    fx, fy, fz = axes[0]
    pitch = -math.degrees(math.asin(clamp(fz, -1.0, 1.0)))
    yaw = math.degrees(math.atan2(fy, fx))
    return eye, (pitch, yaw)


def tans_from_matrix(m, flip: bool = False):
    """(tan(hfov/2), tan(vfov/2)) from any view-projection matrix, camera-free.

    This is the trick that makes the field of view independent of everything
    else. In a combined matrix the `w` row is the view normal and the first two
    rows are the right and up vectors divided by the half-angle tangents, all
    at the same scale. So the *ratio* of their lengths is the tangent:

        |row3| / |row0| = tan(hfov/2)
        |row3| / |row1| = tan(vfov/2)

    No camera position, no eye angle, no validation, and no distinction between
    a combined matrix and a projection-only one - a projection matrix has the
    same three rows with a unit third row, so the same formula holds.

    That matters because scoping can then be corrected even on a build where
    nothing proves the matrix is the live camera."""
    if flip:
        m = (m[0], m[4], m[8], m[12], m[1], m[5], m[9], m[13],
             m[2], m[6], m[10], m[14], m[3], m[7], m[11], m[15])

    def norm(i):
        return math.sqrt(m[i] * m[i] + m[i + 1] * m[i + 1]
                         + m[i + 2] * m[i + 2])

    r0, r1, r3 = norm(0), norm(4), norm(12)
    if r0 < 1e-6 or r1 < 1e-6 or r3 < 1e-6:
        return None
    th, tv = r3 / r0, r3 / r1
    if not (0.02 < th < 20.0 and 0.02 < tv < 20.0):
        return None
    return (th, tv)


def matrix_rows_ok(m) -> bool:
    """Do these 16 floats have the shape of a view-projection matrix?

    Rotation-free and cheap: a unit-ish third row (the view normal), two
    non-degenerate first rows (right and up over the half-angle tangents), the
    first row orthogonal to the third, and a lens between 20 and 160 degrees.

    Deliberately says nothing about the camera, because a projection-only matrix
    has no camera in it at all and is still worth finding - it carries the field
    of view, which is the whole scoping problem."""
    if len(m) < 16:
        return False
    z = m[12] * m[12] + m[13] * m[13] + m[14] * m[14]
    if not 0.25 <= z <= 4.0:
        return False
    a = m[0] * m[0] + m[1] * m[1] + m[2] * m[2]
    if not 1e-8 <= a <= 400.0:
        return False
    b = m[4] * m[4] + m[5] * m[5] + m[6] * m[6]
    if not 1e-8 <= b <= 400.0:
        return False
    dot = m[0] * m[12] + m[1] * m[13] + m[2] * m[14]
    if abs(dot) > 0.15 * (a * z) ** 0.5:
        return False
    return tans_from_matrix(m) is not None


def matrix_window_layout(f, i: int):
    """(matrix16, flip) for a matrix-shaped window, or None.

    Both storage orders are tried, because that is the one thing that differs
    between builds and it fails silently: a column-major matrix read row-major
    has a third row of `(0, 0, 0, 1)` and looks like nothing at all."""
    if i < 0 or i + 16 > len(f):
        return None
    m = tuple(f[i:i + 16])
    if matrix_rows_ok(m):
        return m, False
    t = (m[0], m[4], m[8], m[12], m[1], m[5], m[9], m[13],
         m[2], m[6], m[10], m[14], m[3], m[7], m[11], m[15])
    if matrix_rows_ok(t):
        return t, True
    return None


def matrix_window_ok(f, i: int) -> bool:
    """Cheap shape test for the module scan."""
    return matrix_window_layout(f, i) is not None


def pick_lens(options, floor: float = 25.0, ceiling: float = 130.0):
    """The widest lens between `floor` and `ceiling`, from (th, tv) pairs.

    The widest wins because the world is drawn with the widest matrix on the
    card: viewmodel and scope-render passes narrow the lens and keep the camera,
    so they always look like a *tighter* version of the real thing.

    The floor is what rejects them when nothing wider is on the card: a 17.5
    degree lens turned thirteen bodies into zero boxes. The ceiling is the other
    end - no lens CS2 draws the world with is wider than this, so anything past
    it is a coincidental arrangement of floats, not a camera.
    """
    best = None
    for tans in options:
        if not tans:
            continue
        hfov = 2.0 * math.degrees(math.atan(tans[0]))
        if hfov < floor or hfov > ceiling:
            continue
        if best is None or tans[0] > best[0]:
            best = tans
    return best


def ang_delta(a, b) -> float:
    """Degrees between two (pitch, yaw) view angles, ignoring roll.

    Two matrices can share a camera position and still not be the one the world
    was drawn with - a viewmodel or scope-render matrix sits at the same eye with
    a narrower lens - so direction has to be compared, not assumed."""
    pa, ya = math.radians(a[0]), math.radians(a[1])
    pb, yb = math.radians(b[0]), math.radians(b[1])
    va = (math.cos(pa) * math.cos(ya), math.cos(pa) * math.sin(ya), -math.sin(pa))
    vb = (math.cos(pb) * math.cos(yb), math.cos(pb) * math.sin(yb), -math.sin(pb))
    dot = va[0] * vb[0] + va[1] * vb[1] + va[2] * vb[2]
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def dedupe_windows(indexes, span: int = 16):
    """Drop windows that overlap one already kept.

    A matrix read one float out of phase can still pass the shape test through
    the transposed reading - the same bytes seen crooked - so the scan has to
    keep one and discard the neighbour rather than report both as candidates.
    """
    kept = []
    for i in sorted(indexes):
        if all(abs(i - k) >= span for k in kept):
            kept.append(i)
    return kept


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
