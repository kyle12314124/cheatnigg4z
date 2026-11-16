"""Reading the game.

Two ideas hold this together.

**Anchors are resolved, not trusted.** `offsets.cfg` may carry several values for
`dwEntityList` and friends; each is validated against the live process and the
first one that produces a coherent chunk table wins. A CS2 patch then costs a new
number in a list, not a new build.

**The slot pitch is measured.** A chunk read at the wrong pitch never touches
offset 0 of an entry, so the entity list renders as unrelated objects and the
ESP is empty while the server in front of you is full. It is found by locating
our own pawn, and - when there is no pawn to anchor on - by scoring each
candidate pitch on how many plausible bodies it yields.
"""

from __future__ import annotations

import array
import math
import struct
import threading
import time

from .mathx import (CHUNK_COUNT, PITCH_CANDIDATES, ang_delta,
                    camera_from_matrix, dist3, matrix_axes,
                    matrix_window_layout, norm_deg, pick_lens, plausible,
                    project, project_matrix, project_tans, tans_from_matrix)
from .offsets import Offsets
from .proc import Proc, find_module, list_modules

# Bone indices as this build orders them: pelvis, spine chain, legs 17-22.
PELVIS, SPINE1, SPINE2, SPINE3, NECK, HEAD = 0, 2, 3, 4, 5, 6
L_SHLDR, R_SHLDR, L_ELBOW, R_ELBOW, L_HAND, R_HAND = 8, 9, 10, 14, 11, 15
L_HIP, R_HIP, L_KNEE, R_KNEE, L_FOOT, R_FOOT = 17, 20, 18, 21, 19, 22

SKELETON_CHAINS = (
    ((PELVIS, SPINE1, SPINE2, SPINE3, NECK, HEAD), 1.15),
    ((SPINE3, L_SHLDR, L_ELBOW, L_HAND), 0.90),
    ((SPINE3, R_SHLDR, R_ELBOW, R_HAND), 0.90),
    ((PELVIS, L_HIP, L_KNEE, L_FOOT), 0.95),
    ((PELVIS, R_HIP, R_KNEE, R_FOOT), 0.95),
)

BODY_BONES = (HEAD, PELVIS, SPINE1, SPINE2, SPINE3, NECK, L_SHLDR, R_SHLDR,
              L_ELBOW, R_ELBOW, L_HAND, R_HAND, L_HIP, R_HIP, L_KNEE, R_KNEE,
              L_FOOT, R_FOOT)

# Aim bones, best first. Falls back along the chain when a skeleton is partial.
AIM_BONES = ((HEAD,), (NECK, HEAD), (SPINE3, SPINE2), (PELVIS, SPINE1))

# Matrix sources for the live field of view, best first. A projection-only
# matrix is the only one whose diagonal is `1/tan(fov/2)`; the combined
# world-to-projection matrix has the view rotation multiplied in.
MATRIX_SOURCES = ("dwViewProj", "dwViewMatrix")

HEAP_LO, HEAP_HI = 0x10000, 0x7F0000000000

# A handful of weapon ids, so the label is not a bare number. Unknown ids fall
# back to the raw value rather than a wrong name.
WEAPONS = {
    1: "deagle", 2: "elite", 3: "fiveseven", 4: "glock", 7: "ak47", 8: "aug",
    9: "awp", 10: "famas", 11: "g3sg1", 13: "galil", 14: "m249", 16: "m4a4",
    17: "mac10", 19: "p90", 24: "ump45", 25: "xm1014", 26: "bizon",
    27: "mag7", 28: "negev", 29: "sawedoff", 30: "tec9", 31: "taser",
    32: "hkp2000", 33: "mp7", 34: "mp9", 35: "nova", 36: "p250",
    38: "scar20", 39: "sg556", 40: "ssg08", 60: "m4a1_silencer", 61: "usp_silencer",
    63: "cz75a", 64: "revolver", 43: "flashbang", 44: "hegrenade",
    45: "smokegrenade", 46: "molotov", 47: "decoy", 48: "incgrenade",
    49: "c4", 59: "knife",
}


# Aim punch conventions. `m_angEyeAngles` either is the view the frame was
# drawn with, or is the un-punched aim; the two look identical in one frame, so
# the overlay measures which by watching the punch move (see PunchCal).
PUNCH_AUTO, PUNCH_INCLUDED, PUNCH_SEPARATE = 0, 1, 2

# The narrowest lens that can be a world camera. A viewmodel or scope-render
# matrix shares our eye and our direction and differs only in field of view, so
# a tiny lens is how an impostor gives itself away: the real world matrix reads
# about 106 degrees hip fire and about 40 scoped, and nothing the world is drawn
# with is narrower than this.
MIN_HFOV = 25.0


class Entity:
    """One body on the server, as far as a read-only external can know it."""

    __slots__ = ("index", "pawn", "health", "team", "life", "origin", "head",
                 "bones", "dormant", "friendly", "known_team", "by_class",
                 "armour", "spotted", "weapon", "eye", "eye_ang", "name",
                 "dist", "last_seen")

    def __init__(self, index: int, pawn: int):
        self.index = index
        self.pawn = pawn
        self.health = 0
        self.team = 0
        self.life = 0
        self.origin = None
        self.head = None
        self.bones: dict[int, tuple] = {}
        self.dormant = False
        self.friendly = False
        self.known_team = False
        self.by_class = False
        self.armour = -1
        self.spotted = 0
        self.weapon = ""
        self.eye = None
        self.eye_ang = None
        self.name = ""
        self.dist = 0.0
        self.last_seen = 0.0


class PunchCal:
    """Work out, from the game itself, whether the eye angles already carry the
    aim punch.

    Guessing this is what produced three rounds of "still the same". The two
    conventions are indistinguishable in a single frame, but not across two:

    * if `m_angEyeAngles` is the view the frame was drawn with, it moves with
      the punch, so a stationary mouse still shows the eye angle moving by the
      same amount as the punch;
    * if it is the un-punched aim, the eye angle holds still while the punch
      grows.

    Feeding consecutive pairs of (eye yaw, punch yaw) while shots are being
    fired therefore decides it in a few frames, and the answer is measured on
    the build rather than assumed.

    The starting point is `PUNCH_SEPARATE`, i.e. the punch is added: in CS2 the
    frame is drawn from `m_angEyeAngles + punch`, so the eye angles on their own
    are the *un-punched* aim. Skipping the addition draws the boxes from a camera
    looking lower than the screen, which lifts every box relative to the body it
    belongs to - the exact "recoil pushes the esp up and the aim follows the esp"
    report. The measurement only ever moves away from that when the deltas say
    the angles already carry it.
    """

    # how close the two deltas must be to count as "moving together"
    TOL = 0.45
    QUIET = 0.03          # degrees; smaller than this is noise, not movement
    MIN_SAMPLES = 6
    DECIDE = 3

    def __init__(self):
        self.same = 0          # eye moved by the punch
        self.still = 0         # eye held still while the punch moved
        self.samples = 0
        self._last = None
        self._at = 0.0
        self.mode = PUNCH_SEPARATE

    def feed(self, ang, punch, now: float = None):
        """(mode) after one observation. `punch` is None when not firing.

        Rate-limited to one sample per 6 ms so the renderer and the aim thread
        cannot both feed the same frame and read the pair as two tiny deltas."""
        now = time.monotonic() if now is None else now
        if punch is None:
            self._last = None
            return self.mode
        if now - self._at < 0.006:
            return self.mode
        self._at = now
        cur = (ang[1], punch[1])
        prev, self._last = self._last, cur
        if prev is None:
            return self.mode
        d_ang = norm_deg(cur[0] - prev[0])
        d_punch = norm_deg(cur[1] - prev[1])
        if abs(d_punch) <= self.QUIET:
            return self.mode
        self.samples += 1
        tol = self.TOL * abs(d_punch) + self.QUIET
        if abs(d_ang - d_punch) <= tol:
            self.same += 1
        elif abs(d_ang) <= tol:
            self.still += 1
        if self.samples >= self.MIN_SAMPLES:
            if self.same >= self.DECIDE and self.same > 2 * self.still:
                self.mode = PUNCH_INCLUDED
            elif self.still >= self.DECIDE and self.still > 2 * self.same:
                self.mode = PUNCH_SEPARATE
        if self.samples > 600:          # let it change its mind on a new weapon
            self.same //= 2
            self.still //= 2
            self.samples //= 2
        return self.mode

    def name(self) -> str:
        return ("already in eye angles" if self.mode == PUNCH_INCLUDED
                else "added by the overlay")


class Game:
    def __init__(self, proc: Proc, off: Offsets):
        self.p = proc
        self.off = off
        self.lock = threading.RLock()
        self.scan_lock = threading.Lock()
        self.chunk_cache: dict[int, tuple[float, bytes]] = {}
        self.bone_cache: dict[int, tuple[int, int, int]] = {}
        self.bone_fail: dict[int, float] = {}
        self.last_origin: dict[int, tuple] = {}
        self.anchors: dict[str, int] = {}
        self.names: dict[int, str] = {}
        self.pitch = 0
        self.pitch_at = 0.0
        self.pawn_locked = False
        self.raw_client = 0
        self.cands: list[Entity] = []
        self.ctrls: list[Entity] = []
        self.cands_at = 0.0
        self.snap_cache: dict[tuple, tuple[float, list, list]] = {}
        self.bomb = None            # (blow_at, defuse_at, defused, being_defused)
        self.bomb_at = 0.0
        self._tans = None           # (when, (tan_h, tan_v)) fallback projection
        self._layout = None         # (when, (source, address, flip) or None)
        self._vp = None             # (when, (matrix, flip, source, address))
        self._cam = None            # (when, (eye, (pitch, yaw))) for the frame
        self._probe = None          # (when, pawn eye, pawn origin)
        self._rays = None           # (when, (eye, forward, right)) own view
        self._bad = None            # (address, flip, until) - a matrix that lied
        self._faults = 0
        self._fov_src = "not read yet"
        self._layout_tier = "none"
        self.fov_override = 0.0     # esp.fov; 0 means "read it from the matrix"
        self.matrix_camera = False  # esp.matrix_cam; the matrix owns the camera
        self.punch_mode = PUNCH_AUTO   # esp.punch; measured when automatic
        self.punch_cal = PunchCal()
        self.vmatrix = 0            # esp.vmatrix; an offset the scan proved
        self.vmatrix_list = []       # [(offset, flip)] - the scan's shortlist
        self._scan_thread = None
        self._scan_done = False
        self._scan_again = 0.0      # earliest time a dead find may be re-scanned
        self._scan_state = "idle"
        self._scan_offset = 0

    # -- anchors ----------------------------------------------------------

    def anchor(self, name: str, default: int = 0) -> int:
        """The offset value that validated for this anchor, or the first
        candidate as a fallback."""
        with self.lock:
            hit = self.anchors.get(name)
        if hit is not None:
            return hit
        cands = self.off.candidates(name)
        if not cands:
            return default
        best = cands[0]
        for value in cands:
            if self._valid(name, value):
                best = value
                break
        with self.lock:
            self.anchors[name] = best
        return best

    def _valid(self, name: str, value: int) -> bool:
        """Does this anchor produce something coherent right now?

        The entity list check is deliberately strict. A wrong offset still lands
        inside client.dll and still hands back *some* heap pointer, so a single
        plausible read proves nothing - the anchor only counts if it yields a
        chunk table with more than one real chunk **and** a client-class object
        in it. Accepting the loose test was how a stale anchor could hijack a
        working build."""
        if name in ("dwViewMatrix", "dwViewProj"):
            # An inline matrix, not a pointer. This only checks that it is a
            # matrix at all: whether it is *the live camera* is decided by
            # projecting through it in `_view_layout`, because a matrix can pass
            # every numeric test and still be the wrong one.
            raw = self.p.read(self.p.client + value, 64)
            if not raw:
                return False
            m = struct.unpack("<16f", raw)
            if any(v != v for v in m):
                return False
            return any(abs(m[i]) > 1e-3 for i in (0, 5, 12, 13, 14, 15))
        ptr = self.p.module_ptr(value)
        if not ptr or not (HEAP_LO <= ptr < HEAP_HI):
            return False
        if name in ("dwEntityList", "dwGameEntitySystem"):
            chunks = []
            for ci in range(CHUNK_COUNT):
                chunk = self.p.u64(ptr + self.off.entChunkBase +
                                   self.off.entChunkStride * ci)
                if HEAP_LO <= chunk < HEAP_HI:
                    chunks.append(chunk)
                if len(chunks) >= 4:
                    break
            if len(chunks) < 2:
                return False
            for chunk in chunks[:2]:
                for pitch in PITCH_CANDIDATES:
                    raw = self.p.read(chunk, 64 * pitch)
                    if raw is None:
                        continue
                    for slot in range(64):
                        ent = struct.unpack_from("<Q", raw, slot * pitch)[0]
                        if ent and self.p.in_module(self.p.u64(ent)):
                            return True
            return False
        if name in ("dwLocalPlayerPawn", "dwLocalPlayerController"):
            return self.looks_like_entity(ptr)
        return True

    def reset_anchors(self):
        with self.lock:
            self.anchors.clear()
            self.chunk_cache.clear()
            self.bone_cache.clear()
            self.pitch = 0
            self.pawn_locked = False

    # -- primitives -------------------------------------------------------

    def list_root(self) -> int:
        return self.p.module_ptr(self.anchor("dwEntityList"))

    def chunk_ptr(self, root: int, chunk_i: int) -> int:
        return self.p.u64(root + self.off.entChunkBase +
                          self.off.entChunkStride * chunk_i)

    @staticmethod
    def real_chunk(chunk: int) -> bool:
        return HEAP_LO <= chunk < HEAP_HI

    def chunk_bytes(self, chunk: int, pitch: int):
        span = (self.off.entChunkMask + 1) * pitch
        now = time.monotonic()
        with self.lock:
            hit = self.chunk_cache.get(chunk)
            if hit and now - hit[0] < 0.10:
                return hit[1]
        raw = self.p.read(chunk, span)
        if raw is None:
            return None
        with self.lock:
            if len(self.chunk_cache) > 8:
                self.chunk_cache.clear()
            self.chunk_cache[chunk] = (now, raw)
        return raw

    # -- slot pitch -------------------------------------------------------

    def probe_pitch(self, force: bool = False) -> int:
        """The slot pitch: our own pawn first, plausible bodies second."""
        now = time.monotonic()
        with self.lock:
            if not force and self.pawn_locked and self.pitch:
                return self.pitch
            if not force and now - self.pitch_at < 2.0:
                return self.pitch
            self.pitch_at = now

        root = self.list_root()
        if not root:
            return self.pitch

        span = self.off.entChunkMask + 1
        me, _team = self.local_player()

        if me:
            for pitch in PITCH_CANDIDATES:
                for ci in range(CHUNK_COUNT):
                    chunk = self.chunk_ptr(root, ci)
                    if not self.real_chunk(chunk):
                        continue
                    raw = self.p.read(chunk, span * pitch)
                    if raw is None:
                        continue
                    found = False
                    for slot in range(span):
                        if struct.unpack_from("<Q", raw, slot * pitch)[0] == me:
                            found = True
                            break
                    if not found:
                        continue
                    hits = 0
                    for slot in range(span):
                        ent = struct.unpack_from("<Q", raw, slot * pitch)[0]
                        if not ent:
                            continue
                        if self.p.in_module(self.p.u64(ent)):
                            hits += 1
                    if hits:
                        with self.lock:
                            self.pitch = pitch
                            self.pawn_locked = True
                            self.chunk_cache.clear()
                        return pitch
                    break                  # our chunk decides this pitch

        if self.pitch:
            return self.pitch          # seeded from plate.ini, nothing better yet

        scores = {}
        for pitch in PITCH_CANDIDATES:
            pairs = clients = 0
            for ci in range(CHUNK_COUNT):
                chunk = self.chunk_ptr(root, ci)
                if not self.real_chunk(chunk):
                    continue
                raw = self.p.read(chunk, span * pitch)
                if raw is None:
                    continue
                for slot in range(span):
                    ent = struct.unpack_from("<Q", raw, slot * pitch)[0]
                    if not ent:
                        continue
                    if not self.p.in_module(self.p.u64(ent)):
                        continue
                    clients += 1
                    scalars = self.read_pawn(ent)
                    if scalars and scalars[0] and 0 < scalars[1] <= 100:
                        pairs += 1
            scores[pitch] = pairs * 4 + clients

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        best, score = ranked[0]
        if score > ranked[1][1]:
            with self.lock:
                self.pitch = best
                self.chunk_cache.clear()
            return best
        return self.pitch

    @property
    def pitch_in_use(self) -> int:
        return self.pitch or self.off.entStride

    # -- pawn reads -------------------------------------------------------

    def read_pawn(self, pawn: int):
        """One bulk read for the scalars: (scene, health, life, team)."""
        lo, hi = self.off.m_pGameSceneNode, self.off.m_iTeamNum
        if hi <= lo or hi - lo > 0x800:
            return None
        raw = self.p.read(pawn + lo, hi + 1 - lo)
        if raw is None:
            return None

        def rel(off: int) -> int:
            return off - lo

        scene = struct.unpack_from("<Q", raw, rel(lo))[0]
        health = struct.unpack_from("<i", raw, rel(self.off.m_iHealth))[0]
        life = raw[rel(self.off.m_lifeState)]
        team = raw[rel(hi)]
        return scene, health, life, team

    def looks_like_entity(self, addr: int) -> bool:
        if not addr:
            return False
        return self.p.in_module(self.p.u64(addr))

    def scene_of(self, pawn: int) -> int:
        return self.p.u64(pawn + self.off.m_pGameSceneNode)

    def origin_of(self, pawn: int):
        sn = self.scene_of(pawn)
        if not sn:
            return None
        v = self.p.vec3(sn + self.off.snAbsOrigin)
        return v if plausible(v) else None

    def is_dormant(self, pawn: int) -> bool:
        sn = self.scene_of(pawn)
        if not sn:
            return True
        return self.p.u8(sn + self.off.snDormant) != 0

    def local_player(self):
        """(pawn, team): the static slot, then controller -> handle, then the
        controller's own team, which survives death and spectating."""
        direct = self.p.module_ptr(self.anchor("dwLocalPlayerPawn"))
        if self.looks_like_entity(direct):
            s = self.read_pawn(direct)
            if s and s[3] in (2, 3):
                return direct, s[3]

        ctrl = self.p.module_ptr(self.anchor("dwLocalPlayerController"))
        if not ctrl:
            return (direct, 0) if direct else (0, 0)
        ctrl_team = self.p.u8(ctrl + self.off.m_iTeamNum)

        handle = self.p.u32(ctrl + self.off.m_hPlayerPawn) & 0x7FFF
        via_ctrl = self.entity(handle) if handle else 0
        if self.looks_like_entity(via_ctrl):
            team = self.p.u8(via_ctrl + self.off.m_iTeamNum)
            if team not in (2, 3):
                team = ctrl_team
            if team in (2, 3):
                return via_ctrl, team
        if ctrl_team in (2, 3):
            return direct, ctrl_team
        return (direct, 0) if direct else (0, 0)

    def entity(self, idx: int) -> int:
        if idx < 0 or idx >= 0x10000:
            return 0
        root = self.list_root()
        if not root:
            return 0
        chunk = self.chunk_ptr(root, idx >> self.off.entChunkShift)
        if not self.real_chunk(chunk):
            return 0
        raw = self.chunk_bytes(chunk, self.pitch_in_use)
        if raw is None:
            return 0
        off = (idx & self.off.entChunkMask) * self.pitch_in_use
        if off + 8 > len(raw):
            return 0
        return struct.unpack_from("<Q", raw, off)[0]

    def eye_position(self, pawn: int):
        origin = self.origin_of(pawn)
        if origin is None:
            return None
        view = self.p.vec3(pawn + self.off.m_vecViewOffset, (0.0, 0.0, 64.0))
        return (origin[0] + view[0], origin[1] + view[1], origin[2] + view[2])

    def eye_angles(self, pawn: int):
        return self.p.vec3(pawn + self.off.m_angEyeAngles)

    def spotted(self, pawn: int) -> int:
        base = self.p.u64(pawn + self.off.m_entitySpottedState)
        if not base:
            return 0
        return self.p.u8(base + self.off.spotted_bSpotted)

    def armour_of(self, pawn: int) -> int:
        off = self.off.optional("m_ArmorValue")
        if not off:
            return -1
        v = self.p.u8(pawn + off)
        return v if 0 <= v <= 100 else -1

    def weapon_of(self, pawn: int) -> str:
        services = self.off.optional("m_pWeaponServices")
        handle = self.off.optional("m_hActiveWeapon")
        if not services or not handle:
            return ""
        svc = self.p.u64(pawn + services)
        if not svc:
            return ""
        idx = self.p.u32(svc + handle) & 0xFFF
        if not idx:
            return ""
        ent = self.entity(idx)
        if not ent:
            return ""
        attr = self.off.optional("m_AttributeManager")
        item = self.off.optional("m_Item")
        defidx = self.off.optional("m_iItemDefinitionIndex")
        if not (attr and item and defidx):
            return ""
        base = self.p.u64(ent + attr)
        if not base:
            return ""
        sid = self.p.u32(base + item + defidx) & 0xFFFF
        return WEAPONS.get(sid, "")

    def controller_names(self) -> dict:
        """pawn pointer -> sanitised player name, from the controller objects.

        Controllers sit in the same list as pawns and carry health 0, which is
        exactly what keeps them out of the body set - so they are walked once
        here and their `m_hPlayerPawn` handle is followed back to a pawn."""
        names = {}
        pawn_off = self.off.m_hPlayerPawn
        name_off = self.off.m_sSanitizedPlayerName
        if not pawn_off or not name_off:
            return names
        with self.lock:
            controllers = list(self.ctrls)
        for c in controllers:
            handle = self.p.u32(c.pawn + pawn_off) & 0x7FFF
            if not handle:
                continue
            pawn = self.entity(handle)
            if not pawn:
                continue
            text = self.p.wstr(c.pawn + name_off, 32)
            if text and text.isprintable():
                names[pawn] = text
        return names

    # -- bones ------------------------------------------------------------

    def _score_bones(self, array: int, stride: int, pos: int, origin) -> int:
        if not array:
            return 0
        raw = self.p.read(array, stride * (R_FOOT + 1) + pos)
        if raw is None:
            return 0
        hits = 0
        verts: list = []
        for b in range(R_FOOT + 1):
            o = b * stride + pos
            if o + 12 > len(raw):
                verts.append(None)
                continue
            v = struct.unpack_from("<3f", raw, o)
            verts.append(v)
            if plausible(v) and dist3(v, origin) < 150.0:
                hits += 1
        score = hits
        pelvis = verts[PELVIS]
        if pelvis and plausible(pelvis) and dist3(pelvis, origin) < 48.0:
            score += 6
        head = verts[HEAD]
        if head and plausible(head):
            dz = head[2] - origin[2]
            if 40.0 < dz < 120.0:
                score += 6
            if dist3(head, origin) < 120.0:
                score += 3
        return score

    def bone_layout(self, pawn: int):
        """(array, stride, pos) for this pawn's skeleton, located by shape: the
        pelvis sits on the origin and the head 40-120 units above it."""
        sn = self.scene_of(pawn)
        if not sn:
            return None
        with self.lock:
            hit = self.bone_cache.get(sn)
            failed_at = self.bone_fail.get(sn)
        if hit:
            return hit
        origin = self.origin_of(pawn)
        if origin is None:
            return None
        now = time.monotonic()
        if failed_at and now - failed_at < 1.5:
            return None

        offsets = []
        if self.off.get("snBoneArray"):
            offsets.append(self.off.snBoneArray)
        offsets += [0x1C0, 0x1E0, 0x1A0, 0x1B0, 0x180, 0x160]
        offsets += list(range(0x100, 0x340 + 1, 8))

        best, best_score = None, 0
        for o in offsets:
            cand = self.p.u64(sn + o)
            if not cand or cand < 0x10000:
                continue
            for pos in (0x0, 0xC, 0x10):
                score = self._score_bones(cand, 0x20, pos, origin)
                if score > best_score:
                    best, best_score = (cand, 0x20, pos), score
            if best_score >= 28:
                break

        with self.lock:
            if best and best_score >= 12:
                if len(self.bone_cache) > 512:
                    self.bone_cache.clear()
                self.bone_cache[sn] = best
            else:
                self.bone_fail[sn] = now
                best = None
        return best

    def bones_of(self, pawn: int, wanted) -> dict:
        layout = self.bone_layout(pawn)
        if not layout or not wanted:
            return {}
        array, stride, pos = layout
        wanted = sorted(wanted)
        first, last = wanted[0], wanted[-1]
        raw = self.p.read(array + first * stride + pos,
                          (last - first) * stride + 12)
        if raw is None:
            return {}
        out = {}
        for b in wanted:
            o = (b - first) * stride
            if o + 12 > len(raw):
                continue
            v = struct.unpack_from("<3f", raw, o)
            if plausible(v):
                out[b] = v
        return out

    # -- the list ---------------------------------------------------------

    def scan(self) -> list:
        """One pass over every chunk: 32 bulk reads of 512 slots."""
        with self.scan_lock:
            self.probe_pitch()
            root = self.list_root()
            if not root:
                return []
            pitch = self.pitch_in_use
            shift = self.off.entChunkShift
            mask = self.off.entChunkMask
            me, _team = self.local_player()
            ref_vt = self.p.u64(me) if me else 0

            found: list[Entity] = []
            ctrls: list[Entity] = []
            seen: set[int] = set()
            raw_client = 0
            for ci in range(CHUNK_COUNT):
                chunk = self.chunk_ptr(root, ci)
                if not self.real_chunk(chunk):
                    continue
                raw = self.chunk_bytes(chunk, pitch)
                if raw is None:
                    continue
                base = ci << shift
                for slot in range(mask + 1):
                    o = slot * pitch
                    if o + 8 > len(raw):
                        break
                    pawn = struct.unpack_from("<Q", raw, o)[0]
                    if not pawn or pawn in seen:
                        continue
                    vt = self.p.u64(pawn)
                    if not self.p.in_module(vt):
                        continue
                    raw_client += 1
                    by_class = bool(ref_vt) and vt == ref_vt
                    scalars = self.read_pawn(pawn)
                    if scalars is None:
                        continue
                    _scene, health, life, team = scalars
                    # A live pawn is health 1..100. Controllers share every other
                    # field - same offsets, team, scene node - but carry health 0,
                    # which keeps them out of the body set without needing to
                    # match our own class. Depending on the class alone was a
                    # trap: while spectating, every player in the match was
                    # dropped. Controllers are kept aside instead of discarded,
                    # because they are the only source of player names.
                    seen.add(pawn)
                    if not by_class and not (0 < health <= 100):
                        ctrls.append(Entity(base + slot, pawn))
                    else:
                        found.append(Entity(base + slot, pawn))
            with self.lock:
                self.cands = found
                self.ctrls = ctrls
                self.cands_at = time.monotonic()
                self.raw_client = raw_client
                self.snap_cache.clear()
            return found

    def snapshot(self, team: int, me: int, include_team: bool = True,
                 need_spotted: bool = False, need_weapon: bool = False,
                 need_armour: bool = False):
        """(entities, drops) - everything the draw and the aim need, plus the
        reason each candidate was left out.

        Cached for 8 ms: the aim thread asks 250 times a second and the renderer
        60, and both would otherwise pay for the same reads twice."""
        key = (team, me, include_team, need_spotted, need_weapon, need_armour)
        now = time.monotonic()
        with self.lock:
            hit = self.snap_cache.get(key)
            if hit and now - hit[0] < 0.008:
                return hit[1], hit[2]

        if not self.cands or now - self.cands_at > 0.40:
            if not self.cands and now - self.cands_at < 0.25:
                return [], []
            self.scan()
            self.names = self.controller_names()

        out: list[Entity] = []
        drops: list[tuple[int, str]] = []

        for c in list(self.cands):
            if c.pawn == me:
                continue                                  # never draw ourselves
            scalars = self.read_pawn(c.pawn)
            if scalars is None:
                drops.append((c.index, "unreadable pawn"))
                continue
            _scene, health, life, pteam = scalars

            if health <= 0:
                drops.append((c.index, "dead" if health == 0 else "health < 0"))
                continue

            e = Entity(c.index, c.pawn)
            e.health = health
            e.life = life
            e.team = pteam
            e.known_team = pteam in (2, 3)
            e.friendly = e.known_team and pteam == team
            e.by_class = c.by_class
            e.name = self.names.get(c.pawn, "")

            if not e.known_team and not e.by_class and not (0 < health <= 100):
                drops.append((c.index, "unknown team and class"))
                continue
            if e.friendly and not include_team:
                drops.append((c.index, "teammate (aim view)"))
                continue

            origin = self.origin_of(c.pawn)
            dormant = self.is_dormant(c.pawn)
            if origin is None:
                with self.lock:
                    cached = self.last_origin.get(c.pawn)
                if cached is None:
                    drops.append((c.index, "no origin, never seen"))
                    continue
                origin = cached
            elif not dormant:
                with self.lock:
                    if len(self.last_origin) > 256:
                        self.last_origin.clear()
                    self.last_origin[c.pawn] = origin

            e.origin = origin
            e.dormant = dormant
            e.bones = self.bones_of(c.pawn, BODY_BONES)
            head = e.bones.get(HEAD)
            e.head = head if head else (origin[0], origin[1], origin[2] + 72.0)
            e.last_seen = now

            if need_spotted:
                e.spotted = self.spotted(c.pawn)
            if need_weapon:
                e.weapon = self.weapon_of(c.pawn)
            if need_armour:
                e.armour = self.armour_of(c.pawn)
            out.append(e)

        with self.lock:
            if len(self.snap_cache) > 8:
                self.snap_cache.clear()
            self.snap_cache[key] = (now, out, drops)
        return out, drops

    # -- camera -----------------------------------------------------------

    def camera(self, pawn: int, punch=None):
        """(eye, the view angle the frame was drawn with).

        `punch` selects the convention: None believes the calibration, 0 means
        "eye angles as they are", 1 means "the punch has to be added". The
        default used to be a blind subtraction, which is how a spray ended up
        with boxes climbing: if CS2 already writes the punched view into
        `m_angEyeAngles`, subtracting or adding the punch again moves the overlay
        exactly as far as the punch and in the same direction.

        Both the boxes and the aim solver read this one camera, so whatever the
        convention turns out to be, they agree with each other and with the
        frame on screen."""
        eye = self.eye_position(pawn)
        if eye is None:
            return None
        ang = self.eye_angles(pawn)
        raw = self.read_punch(pawn)
        mode = self.punch_cal.feed(ang, raw)
        if punch in (0, -1):
            return eye, ang                      # raw angles, asked for
        if punch == 1:
            add = True
        elif self.punch_mode == PUNCH_AUTO:
            add = (mode == PUNCH_SEPARATE)
        else:
            add = (self.punch_mode == PUNCH_SEPARATE)
        if add and raw:
            ang = (ang[0] + raw[0], ang[1] + raw[1], 0.0)
        return eye, ang

    def punch_trim(self) -> str:
        """Short punch state for the panel and the trace."""
        if self.punch_mode == PUNCH_INCLUDED:
            return "in, forced"
        if self.punch_mode == PUNCH_SEPARATE:
            return "+punch, forced"
        if self.punch_cal.samples < PunchCal.MIN_SAMPLES:
            return "+punch (auto, no spray seen)" if self.punch_cal.mode == \
                PUNCH_SEPARATE else "in (auto, no spray seen)"
        return "in" if self.punch_cal.mode == PUNCH_INCLUDED else "+punch"

    def _found_offsets(self):
        """Module offsets the scan picked, best first.

        A shortlist rather than one number, because a scan hit can stop being a
        matrix a moment later - a transient window in a page something else
        writes - and a single stored offset turns that into a permanently dead
        feature with no way back."""
        if self.vmatrix_list:
            return list(self.vmatrix_list)
        if self.vmatrix:
            return [(self.p.client + int(self.vmatrix), False)]
        return []

    def _matrix_candidates(self):
        """Every (source, absolute address, 16 floats) that reads as a matrix.

        Loose on purpose: a matrix can look perfectly sane and still be the wrong
        one, so the decision is made by testing it further down. Only NaN and
        all-zero reads are refused here.

        Addresses are absolute, because a candidate can be inline (client + off)
        or behind a pointer anywhere in the process, and reading the wrong base
        afterwards was silently re-reading the anchor instead of the matrix.

        Three sources, in order: the module offsets this process found by
        scanning (a shortlist, not a single guess), the `offsets.cfg` anchors
        inline, and those anchors as a pointer."""
        for off, _flip in self._found_offsets():
            addr = int(off)
            raw = self.p.read(addr, 64)
            if raw:
                m = struct.unpack("<16f", raw)
                if not any(v != v for v in m) and any(m):
                    yield "found", addr, m
        for name in MATRIX_SOURCES:
            for off in self.off.candidates(name):
                where = self.p.client + off
                raw = self.p.read(where, 64)
                if raw:
                    m = struct.unpack("<16f", raw)
                    if not any(v != v for v in m) and any(m):
                        yield name, where, m
                target = self.p.u64(where)
                # A pointer to the matrix can live in the module as easily as on
                # the heap, and the old heap-only window threw those away.
                if HEAP_LO <= target < 0x800000000000:
                    raw = self.p.read(target, 64)
                    if raw:
                        m = struct.unpack("<16f", raw)
                        if not any(v != v for v in m) and any(m):
                            yield name, target, m

    def scan_module_floats(self, base: int = 0, size: int = 0,
                           chunk: int = 4 << 20):
        """(float index, floats) for each readable slice of a module.

        A single read of the whole module cannot work: `read()` refuses anything
        over 16 MB, and one unmapped page anywhere in a range fails the whole
        call. Slices overlap by fifteen floats so a matrix lying across a
        boundary is still seen whole."""
        base = base or self.p.client
        size = size or self.p.client_size
        step = chunk - 60
        off = 0
        while off < size:
            want = min(chunk, size - off)
            raw = self.p.read(base + off, want)
            if raw:
                f = array.array("f")
                f.frombytes(raw[: len(raw) // 4 * 4])
                yield off // 4, f
            off += step

    def scan_targets(self):
        """[(name, base, size)] for the modules worth scanning, best first.

        The matrix is a renderer structure, so `client.dll` first (that is where
        `dwViewMatrix` normally lives), then the rendering modules, then nothing.
        Scanning every module in the process would take half a minute and find
        the same thing."""
        try:
            mods = list_modules(self.p.pid)
        except Exception:
            mods = []
        wanted = ("client.dll", "engine2.dll", "scenesystem.dll",
                  "materialsystem2.dll", "rendersystemdx11.dll")
        by_name = {name.lower(): (name, base, size) for name, base, size in mods}
        out = [by_name[w] for w in wanted if w in by_name]
        if not out and mods:
            out = mods[:3]
        return out

    def find_matrix(self, deep: bool = False, limit: int = 8):
        """Scan client.dll for the live view-projection matrix.

        This exists because an offset can be wrong while the matrix is right
        there in the module, and rebuilding around a bad number wastes a session.
        The shape test is narrow (unit third row, orthogonal first row, a 20-160
        degree lens) but a constant table can still pass it by luck, so the scan
        takes **two snapshots** and prefers the windows that moved between them:
        a live view matrix follows the camera, a lookalike does not.

        Survivors are ranked by whether our own feet project below the crosshair,
        which is a fact about the world rather than about the matrix.

        Returns (module_offset, flip, matrix), best first."""
        def snapshot():
            found = {}
            for name, base, size in self.scan_targets():
                for foff, f in self.scan_module_floats(base, size):
                    step = 1 if deep else 4
                    for i in range(0, len(f) - 16, step):
                        got = matrix_window_layout(f, i)
                        if got is not None:
                            found[(base, foff + i)] = got
            return found

        first = snapshot()
        if not first:
            return []
        time.sleep(0.12)
        second = snapshot()
        pawn_eye, _origin = self._pawn_probe()
        rays = self._probe_rays()
        scored = []
        for (base, idx), (m, flip) in first.items():
            again = second.get((base, idx))
            moved = again is not None and any(
                abs(a - b) > 1e-4 for a, b in zip(m, again[0]))
            # the second snapshot's values win when both agree on the shape
            m2, flip2 = (again if again is not None else (m, flip))
            tier, _reasons = self._candidate_verdict(m2, flip2, pawn_eye, rays)
            if tier is None:
                # A projection-only matrix has no camera in it but still carries
                # the field of view, which is the whole scoping problem. Keep it
                # as the last resort: it fixes the lens and leaves the camera on
                # our own pawn.
                if tans_from_matrix(m2, flip2) is None:
                    continue
                rank = 3
            else:
                rank = 0 if tier == "strong" else 2
            if not moved:
                rank += 1             # static lookalike; still usable, lower
            # Among equally proven candidates the widest lens wins: that is the
            # matrix the world is drawn with, and it is the one the field of view
            # has to come from.
            tans = tans_from_matrix(m2, flip2) or (0.0, 0.0)
            scored.append((rank, -tans[0], base + idx * 4, flip2, m2))
        scored.sort(key=lambda row: row[:2])
        out, seen = [], []
        for _rank, _w, addr, flip, m in scored:
            if any(abs(addr - k) < 64 for k in seen):
                continue          # the same matrix read out of phase
            seen.append(addr)
            out.append((addr, flip, m))
        return out[:limit]

    def start_matrix_scan(self):
        """Look for the view-projection matrix in the background.

        Two seconds of scanning does not belong on the render thread. The whole
        ranked shortlist is kept, not just the winner: a scan hit can stop being
        a matrix a second later, and having the runner-up on hand means the
        overlay never has to go a whole scan without a lens."""
        if self._scan_thread is not None and self._scan_thread.is_alive():
            return
        if self._scan_done:
            return

        def work():
            self._scan_state = "scanning"
            try:
                hits = self.find_matrix()
            except Exception:
                hits = []
            if hits:
                self.vmatrix_list = [(addr, flip) for addr, flip, _m in hits]
                # only an offset inside client.dll can be persisted; a hit in
                # another module moves with that module's load address
                self.vmatrix = (hits[0][0] - self.p.client
                                if self.p.in_module(hits[0][0]) else 0)
                with self.lock:
                    self._layout = None
                    self._vp = None
                    self._cam = None
                    self._tans = None
                self._scan_state = f"found {len(hits)}"
                self._scan_offset = hits[0][0]
                self._scan_again = time.monotonic() + 20.0
            else:
                self._scan_state = "no match"
                self._scan_offset = 0
                self._scan_again = time.monotonic() + 60.0
            self._scan_done = True

        self._scan_thread = threading.Thread(target=work, daemon=True)
        self._scan_thread.start()

    def ensure_scan(self):
        """Start the module scan, or re-run it once its offsets go stale.

        This has to live on the *lens* path, not the camera path. With
        `esp.matrix_cam` off - the default - `view_proj()` returns before it ever
        touches `_view_layout()`, so the scan was never started: the panel said
        `scan idle` forever, the lens never left the fallback constant, and the
        one thing the matrix is now trusted for never arrived."""
        if not self._scan_done:
            self.start_matrix_scan()
        else:
            self.maybe_rescan()

    def scan_state(self) -> str:
        """Scan progress, short enough for a panel cell: `scan found 0x2247D90`
        used to overflow into the next column and read as one word."""
        return self._scan_state

    def scan_detail(self) -> str:
        """Scan progress with the offset, for the trace and the CLI."""
        if self._scan_offset:
            return f"{self._scan_state} @ 0x{self._scan_offset:X}"
        return self._scan_state

    def maybe_rescan(self):
        """Re-scan when every offset we hold has stopped being a matrix.

        Without this a bad pick is permanent: the scan runs once, the offset
        points at something else a second later, and the panel says
        `found 0x...` next to `matrix none` forever. Rate-limited, because a
        scan walks 40 MB."""
        now = time.monotonic()
        if not self._scan_done or now < self._scan_again:
            return
        if self._scan_thread is not None and self._scan_thread.is_alive():
            return
        self._scan_done = False
        self.vmatrix_list = []
        self.vmatrix = 0
        self._scan_state = "rescan"
        with self.lock:
            self._layout = None
            self._tans = None
        self.start_matrix_scan()

    def _probe_rays(self):
        """(eye, forward, right) from our own eye angles, while alive.

        This is the honest way to prove a matrix without trusting its camera:
        a point 500 units along our own view and a second one 120 units to the
        right of it are inside the frustum by construction, and a real lens puts
        the first near the centre column and the second clearly to the right of
        it.

        The previous version used our own *origin*, which is almost directly
        under the eye - so it projects to the edge of the frustum or behind the
        camera, and a perfectly good matrix was refused for failing a test that
        could never pass. That is what `matrix none` was: the matrix was fine and
        the proof was wrong. It is also why the same check could never catch a
        collapsed projection.

        None while dead, when there is nothing to prove against."""
        now = time.monotonic()
        with self.lock:
            hit = self._rays
            if hit and now - hit[0] < 0.008:
                return hit[1]
        rays = None
        me, _team = self.local_player()
        if me:
            scalars = self.read_pawn(me)
            eye = self.eye_position(me) if scalars and scalars[1] > 0 \
                and scalars[2] == 0 else None
            if eye:
                ang = self.eye_angles(me)
                pitch = math.radians(ang[0])
                yaw = math.radians(ang[1])
                cp = math.cos(pitch)
                fwd = (cp * math.cos(yaw), cp * math.sin(yaw),
                       -math.sin(pitch))
                right = (-math.sin(yaw), math.cos(yaw), 0.0)
                rays = (eye, fwd, right)
        with self.lock:
            self._rays = (now, rays)
        return rays

    def _project_proof(self, m, flip, rays):
        """Why this matrix cannot be the camera, from the two probe rays.

        Empty means it passed. Nothing here depends on the field of view, so it
        is equally valid hip fire and through a scope."""
        if rays is None:
            return []
        eye, fwd, right = rays
        ahead = tuple(eye[i] + fwd[i] * 500.0 for i in range(3))
        side = tuple(ahead[i] + right[i] * 120.0 for i in range(3))
        p1 = project_matrix(ahead, m, 1920, 1080, flip)
        p2 = project_matrix(side, m, 1920, 1080, flip)
        if p1 is None or p2 is None:
            return ["our own line of sight projects behind the camera"]
        reasons = []
        if abs(p1[0] / 1920.0 - 0.5) > 0.20:
            reasons.append(f"the view centre lands at x {p1[0] / 1920.0:.2f}")
        if (p2[0] - p1[0]) / 1920.0 < 0.01:
            reasons.append("120 units to the right lands on the same pixel, so "
                           "the lens is collapsed")
        return reasons

    def _agrees(self, m, flip):
        """(ok, why) - is this matrix *our* camera, not just *a* camera.

        Shape alone cannot answer that, and this is what the panel proved: the
        scan found eight matrix-shaped windows, picked one with a 17.5 degree
        lens, and drew nothing at all, because a viewmodel or scope-render matrix
        shares our eye and our direction and differs only in the lens.

        So while we are alive the matrix has to sit within 200 units of our own
        eye and look within 12 degrees of our own view. Punch, sprint smoothing
        and interpolation all live inside that window. A shadow cascade, a
        viewmodel and a stale frame all fail it."""
        rays = self._probe_rays()
        if rays is None:
            return True, ""            # dead or spectating: nothing to compare
        own_eye, _fwd, _right = rays
        cam = camera_from_matrix(m, flip)
        if cam is None:
            return False, "no camera in the rows"
        gap = dist3(cam[0], own_eye)
        if gap > 200.0:
            return False, f"eye is {gap:.0f}u from ours"
        me, _team = self.local_player()
        view = self.camera(me, 0) if me else None
        if view is not None:
            off = ang_delta(cam[1], view[1])
            if off > 12.0:
                return False, f"looks {off:.0f} deg away from our view"
        return True, ""

    def _candidate_verdict(self, m, flip, pawn_eye, rays):
        """(tier, reasons) for one candidate matrix.

        `strong` means it agrees with our own eye and view and passes the ray
        proof. `weak` means it recovers a plausible camera and a sane field of
        view but one of those disagreed - kept only as a last resort, because a
        slightly unconfirmed projection still beats drawing nothing. None means
        refused."""
        cam = camera_from_matrix(m, flip)
        if cam is None:
            return None, ["rows are singular"]
        eye = cam[0]
        if not plausible(eye):
            return None, [f"eye {eye[0]:.0f} {eye[1]:.0f} {eye[2]:.0f} is not "
                          f"a plausible world position"]
        tans = tans_from_matrix(m, flip)
        if not tans:
            return None, ["rows give no field of view"]
        hfov = 2.0 * math.degrees(math.atan(tans[0]))
        if hfov < MIN_HFOV:
            return None, [f"a {hfov:.0f} deg lens is narrower than any world "
                          f"camera - that is a viewmodel or scope matrix"]
        loose = []
        gap = dist3(eye, pawn_eye) if pawn_eye else 0.0
        if pawn_eye and gap > 120.0:
            loose.append(f"eye is {gap:.0f}u from our pawn")
        loose += self._project_proof(m, flip, rays)
        if not loose:
            return "strong", []
        if pawn_eye and gap > 400.0:
            return None, loose + ["too far from our pawn to be the camera"]
        return "weak", loose

    def _pawn_probe(self):
        """(pawn eye, pawn origin) while alive, else (None, None).

        After death neither is the camera - the corpse is not what the frame was
        drawn from - so the checks that need them are skipped and the decision
        made while alive stands.

        Cached for 8 ms: this runs in the per-frame matrix proof as well as in
        selection, and a handful of reads per frame is enough."""
        now = time.monotonic()
        with self.lock:
            hit = self._probe
            if hit and now - hit[0] < 0.008:
                return hit[1], hit[2]
        me, _team = self.local_player()
        eye = origin = None
        if me:
            scalars = self.read_pawn(me)
            if scalars and scalars[1] > 0 and scalars[2] == 0:
                eye, origin = self.eye_position(me), self.origin_of(me)
        with self.lock:
            self._probe = (now, eye, origin)
        return eye, origin

    def _blacklisted(self, addr: int) -> bool:
        """A matrix this process already threw out for not being the camera.

        Time-limited, because the address may be a different matrix after a
        level change."""
        bad = self._bad
        if not bad:
            return False
        if time.monotonic() >= bad[2]:
            self._bad = None
            return False
        return addr == bad[0]

    def _view_layout(self):
        """(source, offset, flip) for the matrix that is the live camera.

        Once found it stands for the life of the process: which offset holds the
        matrix and which way round it is stored are properties of the build, not
        of the frame. That is what carries the overlay through death, spectator
        and demo playback, when our own pawn stops being what the camera is
        attached to.

        A strong candidate wins outright. Otherwise the first weak one is used,
        because a projection that is confirmed by two of three checks still puts
        boxes on bodies while a fallback puts them nowhere useful.

        None means nothing is usable and the overlay falls back to the angle
        projection. A failure is retried once a second, not every frame."""
        now = time.monotonic()
        with self.lock:
            hit = self._layout
        if hit and hit[1]:
            _name, addr, _flip = hit[1]
            raw = self.p.read(addr, 64)
            if raw and any(struct.unpack("<16f", raw)):
                return hit[1]
        if hit and not hit[1] and now - hit[0] < 1.0:
            return None
        pawn_eye, _origin = self._pawn_probe()
        rays = self._probe_rays()
        found, weak, tier_used = None, None, None
        for name, addr, m in self._matrix_candidates():
            if self._blacklisted(addr):
                continue
            for flip in (False, True):
                tier, _reasons = self._candidate_verdict(m, flip, pawn_eye,
                                                         rays)
                if tier == "strong":
                    found, tier_used = (name, addr, flip), "strong"
                    break
                if tier == "weak" and weak is None:
                    weak = (name, addr, flip)
            if found:
                break
        if found is None and weak:
            found, tier_used = weak, "weak"
        if found is None and not self._scan_done:
            self.start_matrix_scan()
        elif found is None:
            self.maybe_rescan()
        # A matrix found by the scan is only worth keeping if it can still be
        # read; a stale one is re-tested rather than trusted forever.
        with self.lock:
            self._layout = (now, found)
            self._layout_tier = tier_used or ("scanning" if not self._scan_done
                                              else "none")
        return found

    def layout_tier(self) -> str:
        """strong, weak or none - how much proof the live matrix came with."""
        return self._layout_tier

    def layout_report(self):
        """Every candidate, the camera it recovers, and why it was refused.

        This is the `--fov` answer: a build where the matrix is not found needs
        to say *which* check failed, not just that nothing worked."""
        pawn_eye, _origin = self._pawn_probe()
        rays = self._probe_rays()
        rows = []
        for name, off, m in self._matrix_candidates():
            for flip in (False, True):
                tier, reasons = self._candidate_verdict(m, flip, pawn_eye,
                                                        rays)
                rows.append((name, off, flip, camera_from_matrix(m, flip),
                             tier, reasons))
        return rows

    def _live_check(self, m, flip):
        """(ok, why) for the matrix chosen right now, this frame.

        Selection runs once; a matrix that was ours can stop being ours - a
        rebuild, a spectate switch, a candidate that slipped in as "weak". If it
        is not the camera, every bone lands on nearly the same pixel and the
        whole overlay collapses into a dot at the crosshair, so this re-proves
        the lens every frame with two rays along our own view: one straight
        ahead, which must stay near the centre column, and one 120 units to the
        right, which must land somewhere else.

        Nothing here depends on the field of view, so a scope does not read as a
        fault."""
        ok, why = self._agrees(m, flip)
        if not ok:
            return False, why
        reasons = self._project_proof(m, flip, self._probe_rays())
        return (not reasons), (reasons[0] if reasons else "")

    def matrix_fault(self, why: str):
        """Blacklist the current layout for a few seconds and drop to the pawn.

        A wrong matrix must never be able to hold the picture. Falling back costs
        the scope tracking for a moment; keeping it costs every box on screen."""
        now = time.monotonic()
        with self.lock:
            layout = self._layout[1] if self._layout else None
            if layout:
                _name, addr, flip = layout
                self._bad = (addr, flip, now + 5.0)
            self._layout = (now, None)
            self._vp = None
            self._cam = None
            self._tans = None
            self._layout_tier = f"fault: {why}"
        self._faults += 1

    def faults(self) -> int:
        """How many times a matrix was thrown out for not being the camera."""
        return self._faults

    def view_proj(self):
        """(matrix, flip, source, address) as of this frame, or None.

        Off by default. A matrix camera is only worth a box's position if the
        matrix is provably ours, and three rounds of evidence say the module
        carries several matrix-shaped windows that are not - a viewmodel pass, a
        scope-render pass, a shadow cascade - and picking the wrong one moves
        every box somewhere wrong, including into nothing at all.

        What the overlay actually needs from the matrix is the **lens**, and
        `view_tans()` takes that straight from the row lengths without trusting
        any camera. So the boxes are projected from our own pawn - the one camera
        we can verify - and the matrix only supplies the field of view. Turn
        `esp.matrix_cam` on to hand the camera over as well; the death and
        spectate view is what that buys.

        Re-read every frame and re-proved every frame when it is on."""
        if not self.matrix_camera:
            return None
        now = time.monotonic()
        with self.lock:
            hit = self._vp
            if hit and now - hit[0] < 0.004:
                return hit[1]
        vp = None
        layout = self._view_layout()
        if layout:
            name, addr, flip = layout
            raw = self.p.read(addr, 64)
            if raw:
                m = struct.unpack("<16f", raw)
                if not any(v != v for v in m):
                    ok, why = self._live_check(m, flip)
                    if ok:
                        vp = (m, flip, name, addr)
                    else:
                        self.matrix_fault(why)
        with self.lock:
            self._vp = (now, vp)
        return vp

    def frame_start(self):
        """Drop the per-frame caches at the top of a draw.

        The view matrix moves with the recoil, and at 144 fps a 30 ms cache is
        four frames of stale camera - which reads as boxes detaching from the
        bodies and climbing with the spray, and then as an aimbot chasing its
        own overlay. The renderer asks for the camera once per frame, so it gets
        a fresh one every frame."""
        with self.lock:
            self._vp = None
            self._cam = None
            self._tans = None

    def view_camera(self):
        """(eye, (pitch, yaw)) for the camera the frame was drawn with.

        The matrix first, because it *is* the camera rather than a guess about
        it. That is what keeps boxes on bodies after death and while spectating,
        when the camera belongs to a corpse or to whoever we are watching - the
        pawn's eye belonged to the wrong thing entirely.

        Falls back to our own pawn's eye and eye angles, recoil-added, when no
        matrix validates - the same convention the aim solver assumes."""
        now = time.monotonic()
        with self.lock:
            hit = self._cam
            if hit and now - hit[0] < 0.004:
                return hit[1]
        cam = None
        vp = self.view_proj()
        if vp:
            cam = camera_from_matrix(vp[0], vp[1])
        if cam is None:
            me, _team = self.local_player()
            cam = self.camera(me) if me else None
        with self.lock:
            self._cam = (now, cam)
        return cam

    def world_to_screen(self, eye, ang, point, w, h):
        """The one projection every caller uses.

        The game's own matrix first. It is exact - it follows the scope, follows
        an AWP's second stage, and has the recoil already in it because it is the
        matrix the frame was drawn with, so nothing has to be subtracted.

        The angle projection is the fallback for a build where no matrix
        validates, so a stale offset degrades instead of going blind."""
        vp = self.view_proj()
        if vp:
            p = project_matrix(point, vp[0], w, h, vp[1])
            if p is not None:
                return p
        return project(eye, ang, point, w, h, tans=self.view_tans())

    def view_tans(self):
        """(tan(hfov/2), tan(vfov/2)) for the fallback projection.

        Read from the shape of the matrix rows, not its camera: the `w` row and
        the first two rows share a scale, so their length ratios are the
        half-angle tangents. That means scoping is corrected even on a build
        where the camera cannot be recovered, which is the difference between a
        cosmetic problem and a dead feature.

        Cached for 50 ms because the aim thread asks for it as often as the
        renderer does."""
        now = time.monotonic()
        with self.lock:
            hit = self._tans
            if hit and now - hit[0] < 0.05:
                return hit[1]
        # The lens is the whole point of the matrix now, so the scan that finds
        # it starts here rather than from the camera path - which, with the
        # matrix camera off, never runs at all.
        if not self._scan_done:
            self.ensure_scan()
        if self.fov_override > 1.0:
            # A manual lens, for a build where no matrix validates. The vertical
            # angle keeps the engine's Hor+ ratio so the overlay is not stretched.
            th = math.tan(math.radians(min(179.0, self.fov_override)) * 0.5)
            tans = (th, th * 0.75)
            self._fov_src = f"manual {self.fov_override:.0f} deg"
            with self.lock:
                self._tans = (now, tans)
            return tans
        options = []
        for _name, addr, m in self._matrix_candidates():
            if self._blacklisted(addr):
                continue
            options.append(tans_from_matrix(m) or tans_from_matrix(m, True))
        tans, src = pick_lens(options, MIN_HFOV), "view matrix"
        if tans is None:
            for _name, addr, m in self._matrix_candidates():
                if self._blacklisted(addr):
                    continue
                got = project_tans(m)
                if got:
                    options.append(got)
            tans, src = pick_lens(options, MIN_HFOV), "projection matrix"
        if tans is None:
            tans = (1.0 / 0.75, 0.75)      # 106 deg horizontal at 16:9
            src = "fallback constant"
            self.ensure_scan()
        self._fov_src = src
        with self.lock:
            self._tans = (now, tans)
        return tans

    def fov_source(self) -> str:
        """Where the field of view is coming from, for the panel and the trace."""
        return self._fov_src


    def read_punch(self, pawn: int):
        """Aim punch while firing, so the ESP does not climb with recoil."""
        if self.p.i32(pawn + self.off.m_iShotsFired) <= 0:
            return None
        base = self.p.u64(pawn + self.off.m_pAimPunchServices)
        if not base:
            return None
        v = self.p.vec3(base + self.off.vecPunchAngle)
        if not v or (v[0] == 0.0 and v[1] == 0.0):
            return None
        return v

    # -- bomb -------------------------------------------------------------

    def read_bomb(self):
        """(seconds_left, defuse_seconds, defused, being_defused) or None.

        Needs the optional C4 fields; with them unset this returns None and the
        panel simply does not draw a timer."""
        blow_off = self.off.optional("m_flC4Blow")
        if not blow_off or not self.off.get("dwPlantedC4"):
            return None
        now = time.monotonic()
        if now - self.bomb_at < 0.10:
            return self.bomb
        self.bomb_at = now
        root = self.p.module_ptr(self.anchor("dwPlantedC4"))
        if not root:
            self.bomb = None
            return None
        ent = self.p.u64(root)
        if not ent:
            self.bomb = None
            return None
        raw = self.p.read(ent + blow_off, 4)
        if raw is None:
            self.bomb = None
            return None
        blow = struct.unpack("<f", raw)[0]
        gv = self.off.get("dwGlobalVars")
        curtime = self.p.f32(self.p.module_ptr(gv) + 0x30) if gv else 0.0
        left = blow - curtime if curtime else 0.0
        if not (0.0 < left < 90.0):
            self.bomb = None
            return None
        result = (left, 0.0, False, False)
        self.bomb = result
        return result
