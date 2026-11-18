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

from .mathx import (CHUNK_COUNT, PITCH_CANDIDATES, camera_from_matrix, dist3,
                    matrix_axes, matrix_window_ok, plausible, project,
                    project_matrix, project_tans, tans_from_matrix)
from .offsets import Offsets
from .proc import Proc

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


class Entity:
    """One body on the server, as far as a read-only external can know it."""

    __slots__ = ("index", "pawn", "health", "team", "life", "origin", "head",
                 "bones", "dormant", "friendly", "known_team", "by_class",
                 "armour", "spotted", "mask", "weapon", "eye", "eye_ang",
                 "name", "why",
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
        self.spotted = -1          # -1: nobody asked, or the read is untrusted
        self.why = ""              # what decided `spotted`; see apply_vision
        self.mask = (0, 0)         # m_bSpottedByMask, both words
        self.weapon = ""
        self.eye = None
        self.eye_ang = None
        self.name = ""
        self.dist = 0.0
        self.last_seen = 0.0


SPOT_MIN_SAMPLES = 150   # in-frame samples before the engine may answer alone
SPOT_MIN_RATE = 3        # numerator of 1/3; hit * 3 >= samples
SPOT_MIN_OUT = 100       # off-screen samples before the leak test means anything
SPOT_MAX_OFF_RATE = 50   # denominator: off-screen hits * 50 <= off samples


def spot_dense(mask_slot: int, bit_in: int, bit_hit: int,
               bit_out: int = 0, bit_out_hit: int = 0) -> bool:
    """May the engine's spotted bit answer "can we see him" on its own?

    Two separate questions, and the gate needs both answered yes.

    *Density.* Our own bit of `m_bSpottedByMask` can only be set for a body
    inside our frustum, so how often it is set while a body is on screen is how
    much the engine is actually telling us. Measured on the 2026-11-18 client
    that rate is between 0.003 and 0.085 depending on the round. A bit like that
    is real evidence and useless as a gate: believe it alone and the aim refuses
    the enemy standing in the open.

    *Specificity.* A bit that also lights up for bodies nowhere near our screen
    is somebody else's vision - on this build the team's. A gate on it means
    "only when a teammate happens to be watching him", which is the reported
    symptom exactly: sometimes it locks, sometimes it will not, with the enemy
    plain as day in front of you. Only a bit that stays quiet off screen is ours.

    Both tests are needed, and that is not belt and braces: `bSpotted` is dense
    enough to pass the first and team-scoped enough to fail the second, so
    density alone is what let a teammate's eyes refuse our shot.
    """
    if mask_slot < 0 or bit_in < SPOT_MIN_SAMPLES:
        return False
    if bit_hit * SPOT_MIN_RATE < bit_in:
        return False
    if bit_out >= SPOT_MIN_OUT and bit_out_hit * SPOT_MAX_OFF_RATE > bit_out:
        return False
    return True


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
        self._layout = None         # (when, (source, offset, flip) or None)
        self._vp = None             # (when, (matrix, flip, source, offset))
        self._cam = None            # (when, (eye, (pitch, yaw))) for the frame
        self._fov_src = "not read yet"
        self._layout_tier = "none"
        self.fov_override = 0.0     # esp.fov; 0 means "read it from the matrix"
        self.vmatrix = 0            # esp.vmatrix; an offset the scan proved
        self._scan_thread = None
        self._scan_done = False
        # Which bit of m_bSpottedByMask is us, learned at runtime: see vote_slot.
        self.mask_slot = -1
        self._slot_votes: dict[int, int] | None = {}
        self._slot_n = 0
        # What we have actually looked at, when the engine's spotted flag cannot
        # be trusted: pawn -> last time it was inside our frame. See apply_vision.
        self.spot_seen: dict[int, float] = {}
        self.spot_hold = 1.2
        self.spot_engine = 0         # bodies the engine itself called spotted
        # How often our own mask bit is set *while we are looking at the body*,
        # and how often it is set for a body we are not looking at at all. The
        # first is density, the second is specificity, and a gate needs both: a
        # team-scoped bit is dense and leaks, which is what "sometimes it locks,
        # sometimes it does not" is made of. See spot_dense().
        self.bit_in = 0              # body on screen, mask readable
        self.bit_hit = 0             # ... and our bit was set
        self.bit_out = 0             # body off screen, mask readable
        self.bit_out_hit = 0         # ... and our bit was set anyway (leak)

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
            if hit and now - hit[0] < 0.016:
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

    def spotted(self, pawn: int, mine: int = 0):
        """(visible, mask words). 1 visible, 0 not, -1 the read is untrusted.

        `bSpotted` alone is **team** visibility - the engine sets it when any
        teammate sees the body - so a gate built on it lets you lock a body a
        teammate spotted from across the map. The per-player answer is
        `m_bSpottedByMask`, and the bit that is *ours* is learned from the mask
        itself: see `vote_slot`. Until enough samples land the flag is used, so
        an uncalibrated build still works, just coarser.
        """
        raw = self.p.read(pawn + self.off.m_entitySpottedState, 0x18)
        if not raw:
            return -1, (0, 0)
        flag_at = self.off.optional("spotted_bSpotted")
        if not flag_at or flag_at >= len(raw):
            return -1, (0, 0)
        flag = raw[flag_at]
        if flag > 1:
            return -1, (0, 0)     # not a bool: this offset is not bSpotted
        words = (0, 0)
        mask_at = self.off.get("spotted_bSpottedByMask")
        if mask_at and mask_at + 8 <= len(raw):
            words = struct.unpack_from("<II", raw, mask_at)
        slot = (mine - 1) if 1 <= mine <= 64 else self.mask_slot
        if 0 <= slot <= 63 and (words[0] or words[1]):
            word = words[1] if slot >= 32 else words[0]
            return (1 if word & (1 << (slot % 32)) else 0), words
        return flag, words

    def vote_slot(self, slot: int, weight: int) -> None:
        """One sample toward "which mask bit is me".

        Our own bit is the only one that can be set *and* have the body inside
        our view frustum: a teammate's bit is set for bodies anywhere on the
        map. So a set bit on a body we are looking at is evidence for that slot,
        and a set bit on a body outside the frustum is evidence against it.
        Nothing is trusted until the winner has a lead, and the flag keeps
        working until then.
        """
        if self._slot_votes is None:
            return
        self._slot_votes[slot] = self._slot_votes.get(slot, 0) + weight
        self._slot_n += 1
        if self._slot_n < 24:
            return
        leader = max(self._slot_votes, key=self._slot_votes.get)
        score = self._slot_votes[leader]
        if score >= 8 and leader != self.mask_slot:
            self.mask_slot = leader
            self._slot_n = 0
            self._slot_votes = {leader: score}

    def engine_dense(self) -> bool:
        """Has our spotted bit proved it keeps up *and* stays ours? See `spot_dense`."""
        return spot_dense(self.mask_slot, self.bit_in, self.bit_hit,
                          self.bit_out, self.bit_out_hit)

    def vision_reset(self) -> None:
        """Forget everything the gate learned, because the setting changed.

        The counters describe one run of the feature: density and specificity
        measured under some other setting, a mask slot learned while somebody
        else's eyes were in the sample, a frame history from the previous round.
        Carrying them across a toggle means the next run starts by trusting
        numbers that were never about it.
        """
        with self.lock:
            self.spot_seen.clear()
            self.bit_in = self.bit_hit = 0
            self.bit_out = self.bit_out_hit = 0
            self.spot_engine = 0
            self.mask_slot = -1
            self._slot_votes = {}
            self._slot_n = 0

    def on_screen(self, e, cam, w: int, h: int) -> bool:
        """Is any part of this body inside the frame?

        The head alone is the wrong test and it fails on exactly the body that
        matters: an enemy close enough to fill the screen has his head above the
        top edge while his chest fills the middle of it. Refusing him reads as
        "it will not lock even though I can see him", which is a report about
        the test, not about the enemy. So the head is asked first, then the
        pelvis and the origin - the other end of the same body the overlay is
        already reading - and any one of them inside the frame counts.
        """
        points = [e.head]
        # `bones` is a bone-id -> position dict on a real body, and a plain
        # sequence in the tests; both shapes are accepted here.
        bones = getattr(e, "bones", None) or {}
        if isinstance(bones, dict):
            for key in (PELVIS, SPINE2):
                point = bones.get(key)
                if point:
                    points.append(point)
        elif len(bones) > 1 and bones[1]:
            points.append(bones[1])
        origin = getattr(e, "origin", None)
        if origin:
            points.append(origin)
        for point in points:
            p = self.world_to_screen(cam[0], cam[1], point, w, h)
            if p and 0 <= p[0] <= w and 0 <= p[1] <= h:
                return True
        return False

    def apply_vision(self, ents, cam, w: int, h: int,
                     hold: float | None = None, me: int = 0) -> None:
        """Set `spotted` from evidence that is actually there.

        The engine's `bSpotted` / `m_bSpottedByMask` is the real answer to "can
        we see him", but it is an offset like every other one: after a patch it
        can read cleanly and still be somebody else's field, and the symptom is
        vicious - every body reads 0 forever, so `only when spotted` silently
        becomes an aimbot that never fires. So the engine flag is only trusted
        when it is *our* learned bit *and* it is dense enough to keep up
        (see `engine_dense`), and our own frame is the fallback: a body inside
        the screen is spotted, and stays spotted for `hold` seconds after it
        leaves, the way the radar keeps it painted.

        `hold` is the caller's answer to "does a body that just left the screen
        still count". ESP wants the tail - it keeps the box painted while the
        body steps behind cover. The aim must not: a 1.2 s tail means it can
        fire at a body that is already behind the player, which is worse than
        refusing him. So the aim passes 0.0 and gets today's frame, exactly.

        Never refuses a body that is on screen, which is the property that made
        the pure-flag gate useless when the flag went quiet.
        """
        now = time.monotonic()
        tail = self.spot_hold if hold is None else hold
        strict = self.engine_dense()
        # Whether the PVS fact is about *us*. While dead it is not: the camera is
        # the spectator camera and our own visibility set says nothing about the
        # frame being drawn. See the dormant branch below.
        alive = True
        if me:
            alive = self.p.i32(me + self.off.m_iHealth) > 0
        for e in ents:
            inside = False
            if cam is not None:
                inside = self.on_screen(e, cam, w, h)
            if inside:
                with self.lock:
                    if len(self.spot_seen) > 256:
                        self.spot_seen.clear()
                    self.spot_seen[e.pawn] = now
            # Measure the engine bit against our own eyes whenever we have both.
            # Both halves matter: how often it fires while we are looking at the
            # body, and how often it fires while we are not. A bit that fires off
            # screen is not our vision, however dense it is.
            raw = getattr(e, "mask", (0, 0))
            if self.mask_slot >= 0 and (raw[0] or raw[1]):
                word = raw[1] if self.mask_slot >= 32 else raw[0]
                hit = bool(word & (1 << (self.mask_slot % 32)))
                if inside:
                    self.bit_in += 1
                    if hit:
                        self.bit_hit += 1
                else:
                    self.bit_out += 1
                    if hit:
                        self.bit_out_hit += 1
            if strict and e.spotted in (0, 1):
                # Our own bit, and it has proved it keeps up, so this is
                # "can *we* see him" - walls included. Believe it even when it
                # says no.
                self.spot_engine += 1 if e.spotted == 1 else 0
                e.why = "engine bit"
                continue
            if e.dormant and alive:
                # Dormant is the one visibility fact this build still tells us:
                # the server has stopped updating the body because it is outside
                # our PVS, so it is behind geometry or on the far side of the
                # map. It cannot be on screen, whatever the frustum says.
                #
                # But that reasoning is about *our own* eyes, and while we are
                # dead the camera is the spectator camera - somebody else's
                # eyes entirely. Then dormancy says nothing about what is on
                # screen, and refusing on it means the gate refuses the enemy
                # you are watching die, which reads as "it will not lock even
                # though I can see them" until the round restarts and you are
                # alive again.
                e.spotted = 0
                e.why = "dormant"
                continue
            with self.lock:
                seen = self.spot_seen.get(e.pawn, 0.0)
            e.spotted = 1 if (inside or now - seen <= tail) else 0
            # The reason is recorded, not re-derived by the caller: the caller
            # would have to project again, and a projection taken a millisecond
            # later can disagree with the one the decision used.
            e.why = ("on screen" if inside
                     else "holding" if e.spotted else "off screen")

    def local_slot(self) -> int:
        """Which mask bit is us, or -1 until it is learned. See `vote_slot`."""
        return self.mask_slot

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
            # A wrong name offset does not fail - it decodes whatever wide bytes
            # sit there, which is how the boxes ended up labelled with CJK soup
            # after a patch. A real sanitised name is ASCII, so anything else is
            # dropped and the label simply stays blank.
            if text and text.isprintable() and text.isascii():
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

        Cached for 4 ms: the aim thread asks 250 times a second and the renderer
        as fast as the loop allows, and both would otherwise pay for the same
        reads twice."""
        key = (team, me, include_team, need_spotted, need_weapon, need_armour)
        now = time.monotonic()
        with self.lock:
            hit = self.snap_cache.get(key)
            if hit and now - hit[0] < 0.004:
                return hit[1], hit[2]

        if not self.cands or now - self.cands_at > 0.25:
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
                e.spotted, e.mask = self.spotted(c.pawn)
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

    def camera(self, pawn: int, recoil_scale: float = 1.0):
        eye = self.eye_position(pawn)
        if eye is None:
            return None
        ang = self.eye_angles(pawn)
        if recoil_scale:
            punch = self.read_punch(pawn)
            if punch:
                ang = (ang[0] - punch[0] * recoil_scale,
                       ang[1] - punch[1] * recoil_scale, 0.0)
        return eye, ang

    def _matrix_candidates(self):
        """Every (source, offset, 16 floats) that reads as a live matrix.

        Loose on purpose. A matrix can look perfectly sane and still be the
        wrong one, so the decision is made by testing it further down, not by
        inspecting numbers here. Only NaN and all-zero reads are refused.

        Three sources, in order: a matrix this process already found by scanning
        the module, the `offsets.cfg` anchors, and those anchors read as a
        pointer rather than inline. Scoping does not have to depend on an offset
        being right if the scan can find the matrix itself."""
        if self.vmatrix:
            off = int(self.vmatrix)
            raw = self.p.read(self.p.client + off, 64)
            if raw:
                m = struct.unpack("<16f", raw)
                if not any(v != v for v in m) and any(m):
                    yield "found", off, m
        for name in MATRIX_SOURCES:
            for off in self.off.candidates(name):
                raw = self.p.read(self.p.client + off, 64)
                if raw:
                    m = struct.unpack("<16f", raw)
                    if not any(v != v for v in m) and any(m):
                        yield name, off, m
                target = self.p.u64(self.p.client + off)
                if HEAP_LO <= target < HEAP_HI:
                    raw = self.p.read(target, 64)
                    if raw:
                        m = struct.unpack("<16f", raw)
                        if not any(v != v for v in m) and any(m):
                            yield name, target, m

    def find_matrix(self, deep: bool = False, limit: int = 8):
        """Scan client.dll for the live view-projection matrix.

        This exists because an offset can be wrong while the matrix is right
        there in the module, and rebuilding around a bad number is a waste of a
        session. The signature is narrow enough to be decisive:

        * the third row is the view normal, so it is unit length;
        * the first two rows are orthogonal to it and to each other;
        * the recovered lens lands between 20 and 160 degrees horizontal;
        * the recovered camera is a plausible world position.

        Survivors are then ranked by the same test the anchors get: our own feet
        must project below the crosshair.

        Alignment 16 first, then every 4 bytes if that finds nothing - a matrix
        is essentially always 16-byte aligned, and the second pass costs four
        times as much."""
        raw = self.p.read(self.p.client, self.p.client_size)
        if not raw:
            return []
        floats = array.array("f")
        floats.frombytes(raw[: len(raw) // 4 * 4])
        n = len(floats)
        step = 1 if deep else 4
        # The unit-length row-3 check is four in five of the rejections, so it
        # runs inline over every window and the full shape test only sees the
        # survivors. Ten million windows then cost a second instead of a minute.
        hits = []
        for i in range(0, n - 16, step):
            x, y, z = floats[i + 12], floats[i + 13], floats[i + 14]
            if 0.81 <= x * x + y * y + z * z <= 1.21 \
                    and matrix_window_ok(floats, i):
                hits.append((i, tuple(floats[i:i + 16])))
        pawn_eye, pawn_origin = self._pawn_probe()
        scored = []
        for off, m in hits:
            for flip in (False, True):
                tier, _reasons = self._candidate_verdict(m, flip, pawn_eye,
                                                         pawn_origin)
                if tier == "strong":
                    scored.append((0, off, flip, m))
                    break
                if tier == "weak":
                    scored.append((1, off, flip, m))
                    break
        scored.sort(key=lambda row: row[0])
        return [(off, flip, m) for _t, off, flip, m in scored[:limit]]

    def start_matrix_scan(self):
        """Look for the matrix in the background, once, when the anchors fail.

        Ten to thirty seconds of scanning is not something to do on the render
        thread, and it is only worth doing when nothing in `offsets.cfg` is the
        live camera. When it finds one the next frame uses it."""
        if self._scan_thread is not None and self._scan_thread.is_alive():
            return
        if self._scan_done:
            return

        def work():
            try:
                hits = self.find_matrix()
            except Exception:
                hits = []
            if hits:
                off, flip, _m = hits[0]
                self.vmatrix = off
                with self.lock:
                    self._layout = None
                    self._vp = None
                    self._cam = None
            self._scan_done = True

        self._scan_thread = threading.Thread(target=work, daemon=True)
        self._scan_thread.start()

    def _candidate_verdict(self, m, flip, pawn_eye, pawn_origin):
        """(tier, reasons) for one candidate matrix.

        `strong` means every check passed. `weak` means it recovers a plausible
        camera and a sane field of view but our own body did not confirm it -
        used when the eye or origin offsets are the ones that are wrong, because
        a slightly wrong confirmation is better than no projection at all.
        None means refused."""
        cam = camera_from_matrix(m, flip)
        if cam is None:
            return None, ["rows are singular"]
        eye = cam[0]
        if not plausible(eye):
            return None, [f"eye {eye[0]:.0f} {eye[1]:.0f} {eye[2]:.0f} is not "
                          f"a plausible world position"]
        if not tans_from_matrix(m, flip):
            return None, ["rows give no field of view"]
        loose = []
        gap = dist3(eye, pawn_eye) if pawn_eye else 0.0
        if pawn_eye and gap > 120.0:
            loose.append(f"eye is {gap:.0f}u from our pawn")
        if pawn_origin:
            p = project_matrix(pawn_origin, m, 1920, 1080, flip)
            if p is None:
                loose.append("our own body is behind the camera")
            elif abs(p[0] / 1920 - 0.5) > 0.25:
                loose.append(f"our own body lands at x {p[0] / 1920:.2f}")
            elif p[1] / 1080 < 0.52:
                loose.append(f"our own body lands at y {p[1] / 1080:.2f}, above "
                             f"the crosshair")
        if not loose:
            return "strong", []
        if pawn_eye and gap > 400.0:
            return None, loose + ["too far from our pawn to be the camera"]
        return "weak", loose

    def _pawn_probe(self):
        """(pawn eye, pawn origin) while alive, else (None, None).

        After death neither is the camera - the corpse is not what the frame
        was drawn from - so the checks that need them are skipped and the
        decision made while alive stands."""
        me, _team = self.local_player()
        if not me:
            return None, None
        scalars = self.read_pawn(me)
        if not scalars or scalars[1] <= 0 or scalars[2] != 0:
            return None, None
        return self.eye_position(me), self.origin_of(me)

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
            _name, off, _flip = hit[1]
            raw = self.p.read(self.p.client + off, 64)
            if raw and any(struct.unpack("<16f", raw)):
                return hit[1]
        if hit and not hit[1] and now - hit[0] < 1.0:
            return None
        pawn_eye, pawn_origin = self._pawn_probe()
        found, weak, tier_used = None, None, None
        for name, off, m in self._matrix_candidates():
            for flip in (False, True):
                tier, _reasons = self._candidate_verdict(m, flip, pawn_eye,
                                                         pawn_origin)
                if tier == "strong":
                    found, tier_used = (name, off, flip), "strong"
                    break
                if tier == "weak" and weak is None:
                    weak = (name, off, flip)
            if found:
                break
        if found is None and weak:
            found, tier_used = weak, "weak"
        if found is None and not self._scan_done:
            self.start_matrix_scan()
        with self.lock:
            self._layout = (now, found)
            self._layout_tier = tier_used or "none"
        return found

    def layout_tier(self) -> str:
        """strong, weak or none - how much proof the live matrix came with."""
        return self._layout_tier

    def layout_report(self):
        """Every candidate, the camera it recovers, and why it was refused.

        This is the `--fov` answer: a build where the matrix is not found needs
        to say *which* check failed, not just that nothing worked."""
        pawn_eye, pawn_origin = self._pawn_probe()
        rows = []
        for name, off, m in self._matrix_candidates():
            for flip in (False, True):
                tier, reasons = self._candidate_verdict(m, flip, pawn_eye,
                                                        pawn_origin)
                rows.append((name, off, flip, camera_from_matrix(m, flip),
                             tier, reasons))
        return rows

    def view_proj(self):
        """(matrix, flip, source, offset) as of this frame, or None.

        Cached for 30 ms: the matrix changes with the camera, so a stale one is
        a drifting box, and reading it once per bone per body would be absurd."""
        now = time.monotonic()
        with self.lock:
            hit = self._vp
            if hit and now - hit[0] < 0.004:
                return hit[1]
        vp = None
        layout = self._view_layout()
        if layout:
            name, off, flip = layout
            raw = self.p.read(self.p.client + off, 64)
            if raw:
                m = struct.unpack("<16f", raw)
                if not any(v != v for v in m):
                    vp = (m, flip, name, off)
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
            cam = self.camera(me, -1.0) if me else None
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
        if self.fov_override > 1.0:
            # A manual lens, for a build where no matrix validates. The vertical
            # angle keeps the engine's Hor+ ratio so the overlay is not stretched.
            th = math.tan(math.radians(min(179.0, self.fov_override)) * 0.5)
            tans = (th, th * 0.75)
            self._fov_src = f"manual {self.fov_override:.0f} deg"
            with self.lock:
                self._tans = (now, tans)
            return tans
        tans = None
        for _name, _off, m in self._matrix_candidates():
            got = tans_from_matrix(m)
            if got:
                tans = got
                break
        if tans is None:
            for _name, _off, m in self._matrix_candidates():
                got = project_tans(m)
                if got:
                    tans = got
                    break
        if tans is None:
            tans = (1.0 / 0.75, 0.75)      # 106 deg horizontal at 16:9
            self._fov_src = "fallback constant"
        else:
            self._fov_src = "view matrix"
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
