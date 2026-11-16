#!/usr/bin/env python3
"""plate - CS2 read-only external overlay, Python edition.

No compiler, no pip, no VC runtime: CPython 3.9+ 64-bit, standard library only.
ctypes talks to kernel32/user32, tkinter draws the overlay, and every read is
ReadProcessMemory with PROCESS_VM_READ. Nothing is written to the game, nothing
is injected, no driver, no hook.

    python plate.py            overlay + aim
    python plate.py --selftest maths, config, offsets - no game needed
    python plate.py --demo     synthetic bodies - no game needed
    python plate.py --verify   offsets against the live process
    python plate.py --scan     raw entity-list walk, chunk by chunk
    python plate.py --why      every candidate, with the reason it was dropped
    python plate.py --dump     every non-null slot, nothing filtered

Files next to this script:
    offsets.cfg      hex offsets, refreshed after a CS2 patch
    plate.ini        settings, created on first run, saved on F2
    plate_trace.txt  one line a second while the overlay runs

Keys: F1 menu on/off, x or ESC closes the menu, F2 exits and saves.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import os
import struct
import sys
import threading
import time

# ---------------------------------------------------------------- win32 layer

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
MAX_PATH = 260

k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.CloseHandle.argtypes = [wt.HANDLE]
k32.ReadProcessMemory.restype = wt.BOOL
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                ("th32ProcessID", wt.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * MAX_PATH)]


class MODULEENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("th32ModuleID", wt.DWORD),
                ("th32ProcessID", wt.DWORD), ("GlblcntUsage", wt.DWORD),
                ("ProccntUsage", wt.DWORD), ("modBaseAddr", ctypes.c_void_p),
                ("modBaseSize", wt.DWORD), ("hModule", wt.HMODULE),
                ("szModule", wt.WCHAR * 256), ("szExePath", wt.WCHAR * MAX_PATH)]


k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Module32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
k32.Module32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(MODULEENTRY32W)]

GAME_EXE = "cs2.exe"
GAME_MODULE = "client.dll"

# Click-through is done in the window procedure, not with extended styles: see
# Overlay._click_through for why the style route is a trap.
GWLP_WNDPROC = -4
WM_NCHITTEST = 0x0084
HTTRANSPARENT = -1
SW_RESTORE = 9
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_WND_HOOKS = []

u32.GetForegroundWindow.restype = wt.HWND
u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
u32.IsWindowVisible.argtypes = [wt.HWND]
u32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
u32.GetWindowTextW.argtypes = [wt.HWND, wt.WCHAR * 512, ctypes.c_int]
u32.SwitchToThisWindow.argtypes = [wt.HWND, wt.BOOL]
u32.SetForegroundWindow.argtypes = [wt.HWND]
u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]


def find_game_window(pid: int) -> int:
    """The widest visible top-level window that belongs to the game.

    Its only use is handing focus back: CS2 only hides the hardware cursor while
    its own window is active, so the moment one of ours takes focus the cursor
    appears, the game stops reading raw mouse, and the aim drags that arrow
    around the desktop."""
    best, best_area = 0, 0
    found = []

    def visit(hwnd, _lp):
        owner = wt.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and u32.IsWindowVisible(hwnd):
            rect = wt.RECT()
            if u32.GetWindowRect(hwnd, ctypes.byref(rect)):
                area = (rect.right - rect.left) * (rect.bottom - rect.top)
                found.append((area, hwnd))
        return True

    cb = WNDENUMPROC(visit)
    _WND_HOOKS.append(cb)
    u32.EnumWindows(cb, 0)
    for area, hwnd in found:
        if area > best_area:
            best, best_area = hwnd, area
    return best


def focus_window(hwnd: int) -> bool:
    """Give the game focus back. SwitchToThisWindow works from a background
    process, which SetForegroundWindow on its own does not."""
    if not hwnd:
        return False
    hwnd = wt.HWND(hwnd)
    if u32.GetForegroundWindow() == hwnd:
        return True
    u32.SwitchToThisWindow(hwnd, True)
    if u32.GetForegroundWindow() == hwnd:
        return True
    u32.SetForegroundWindow(hwnd)
    return u32.GetForegroundWindow() == hwnd


def find_pid(name: str) -> int:
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        return 0
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    pid = 0
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == name.lower():
                pid = entry.th32ProcessID
                break
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return pid


def find_module(pid: int, name: str):
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
    if snap == INVALID_HANDLE_VALUE:
        return 0, 0
    entry = MODULEENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    base = size = 0
    try:
        ok = k32.Module32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szModule.lower() == name.lower():
                base = int(entry.modBaseAddr or 0)
                size = int(entry.modBaseSize)
                break
            ok = k32.Module32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return base, size


class Proc:
    """One handle, one read primitive. Everything else is layered on read()."""

    def __init__(self, exe: str = GAME_EXE, module: str = GAME_MODULE):
        self.pid = find_pid(exe)
        if not self.pid:
            raise RuntimeError(f"{exe} is not running")
        self.handle = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, self.pid)
        if not self.handle:
            raise RuntimeError(f"OpenProcess failed (error {ctypes.get_last_error()}) - "
                               "run as admin if CS2 runs as admin")
        self.client, self.client_size = find_module(self.pid, module)
        if not self.client:
            raise RuntimeError(f"{module} not found in pid {self.pid}")
        self.end = self.client + self.client_size
        self.reads = 0

    def close(self):
        if self.handle:
            k32.CloseHandle(self.handle)
            self.handle = None

    def read(self, addr: int, size: int):
        if not addr or size <= 0 or size > 0x1000000:
            return None
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        self.reads += 1
        if not k32.ReadProcessMemory(self.handle, ctypes.c_void_p(addr), buf,
                                     ctypes.c_size_t(size), ctypes.byref(got)):
            return None
        if got.value != size:
            return None
        return buf.raw

    def u64(self, addr: int, default: int = 0) -> int:
        raw = self.read(addr, 8)
        return struct.unpack("<Q", raw)[0] if raw else default

    def u32(self, addr: int, default: int = 0) -> int:
        raw = self.read(addr, 4)
        return struct.unpack("<I", raw)[0] if raw else default

    def i32(self, addr: int, default: int = 0) -> int:
        raw = self.read(addr, 4)
        return struct.unpack("<i", raw)[0] if raw else default

    def u8(self, addr: int, default: int = 0) -> int:
        raw = self.read(addr, 1)
        return raw[0] if raw else default

    def vec3(self, addr: int, default=(0.0, 0.0, 0.0)):
        raw = self.read(addr, 12)
        return struct.unpack("<3f", raw) if raw else default

    def module_ptr(self, offset: int) -> int:
        return self.u64(self.client + offset)


# ------------------------------------------------------------------- offsets

class Offsets:
    """offsets.cfg, verbatim: hex without 0x, one `key value` per line."""

    def __init__(self, path: str):
        self.path = path
        self.values: dict[str, int] = {}
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                parts = line.split()
                if len(parts) < 2:
                    continue
                try:
                    self.values[parts[0]] = int(parts[1], 16)
                except ValueError:
                    continue

    def __getattr__(self, name: str) -> int:
        try:
            return self.values[name]
        except KeyError:
            raise AttributeError(f"offsets.cfg has no {name}") from None

    def get(self, name: str, default: int = 0) -> int:
        return self.values.get(name, default)


# --------------------------------------------------------------------- maths

CHUNK_COUNT = 32            # 32 chunks x 512 slots = the whole 16384-slot list
PITCH_CANDIDATES = (0x78, 0x70, 0x80, 0x68, 0x88)

def norm_deg(a: float) -> float:
    while a > 180.0:
        a -= 360.0
    while a < -180.0:
        a += 360.0
    return a


def angles_to(eye, target):
    """Aim angles for a direction, in the engine's own convention: pitch is
    negative when looking up, yaw is measured from +X toward +Y."""
    dx = target[0] - eye[0]
    dy = target[1] - eye[1]
    dz = target[2] - eye[2]
    flat = math.hypot(dx, dy)
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = -math.degrees(math.atan2(dz, flat)) if (flat or dz) else 0.0
    return pitch, yaw


def project(eye, ang, point, w: float, h: float, fov: float = 90.0):
    """World -> screen with the engine's Hor+ layout: vertical fov is 3/4 of the
    horizontal reference, and a wider screen widens horizontally."""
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

    f = fov if 1.0 < fov < 179.0 else 90.0
    tan_h = math.tan(math.radians(f) * 0.5)
    tv = tan_h * 0.75
    th = tv * (w / h)

    rx = dx * right[0] + dy * right[1] + dz * right[2]
    ux = dx * up[0] + dy * up[1] + dz * up[2]
    return (w * 0.5 * (1.0 + (rx / depth) / th),
            h * 0.5 * (1.0 - (ux / depth) / tv))


def dist3(a, b) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def plausible(v) -> bool:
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


# ---------------------------------------------------------------------- game

# Bone indices as this build orders them: pelvis, spine chain, legs 17-22.
PELVIS, SPINE1, SPINE2, SPINE3, NECK, HEAD = 0, 2, 3, 4, 5, 6
L_SHLDR, R_SHLDR, L_ELBOW, R_ELBOW, L_HAND, R_HAND = 8, 9, 10, 14, 11, 15
L_HIP, R_HIP, L_KNEE, R_KNEE, L_FOOT, R_FOOT = 17, 20, 18, 21, 19, 22

SKELETON_CHAINS = (
    ((PELVIS, SPINE1, SPINE2, SPINE3, NECK, HEAD), 1.10),
    ((SPINE3, L_SHLDR, L_ELBOW, L_HAND), 0.90),
    ((SPINE3, R_SHLDR, R_ELBOW, R_HAND), 0.90),
    ((PELVIS, L_HIP, L_KNEE, L_FOOT), 0.95),
    ((PELVIS, R_HIP, R_KNEE, R_FOOT), 0.95),
)

CHUNK_COUNT = 32            # 32 chunks x 512 slots = the whole 16384-slot list
PITCH_CANDIDATES = (0x78, 0x70, 0x80, 0x68, 0x88)


class Entity:
    __slots__ = ("index", "pawn", "health", "team", "life", "origin", "head",
                 "bones", "dormant", "friendly", "known_team", "by_class")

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
        self.pitch = 0
        self.pitch_at = 0.0
        self.pawn_locked = False   # pitch confirmed by finding our own pawn
        self.raw_client = 0        # client.dll objects seen, before any filtering
        self.cands: list[Entity] = []
        self.cands_at = 0.0
        self.snap_cache: dict[tuple, tuple[float, list, list]] = {}

    # -- primitives -------------------------------------------------------

    def list_root(self) -> int:
        return self.p.module_ptr(self.off.dwEntityList)

    def chunk_ptr(self, root: int, chunk_i: int) -> int:
        return self.p.u64(root + self.off.entChunkBase +
                          self.off.entChunkStride * chunk_i)

    @staticmethod
    def real_chunk(chunk: int) -> bool:
        return 0x10000 <= chunk < 0x7F0000000000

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
        """The slot pitch.

        A chunk read at the wrong pitch never touches offset 0 of an entry, so
        the list shows unrelated objects and the ESP is empty while the server in
        front of you is full. Two ways to find it:

        1. our own pawn - authoritative, because it is the one entity that must
           be in the list;
        2. no pawn to anchor on (dead, spectating, not spawned)? score every
           candidate by how many client.dll vtable pointers it yields and take a
           clear winner.

        Phase 2 matters: without it the pitch silently falls back to whatever
        offsets.cfg claims, and a player who dies stops seeing bodies - which
        looks exactly like "works on bots, not on a real match".
        """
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
                        vt = self.p.u64(ent)
                        if self.p.client <= vt < self.p.end:
                            hits += 1
                    if hits:
                        with self.lock:
                            self.pitch = pitch
                            self.pawn_locked = True
                            self.chunk_cache.clear()
                        return pitch
                    break                  # our chunk decides this pitch

        if self.pitch:
            return self.pitch              # seeded from plate.ini, nothing better yet

        # Nothing to anchor on. Score each candidate by how many *plausible
        # pawns* it yields, not just how many client.dll pointers: a wrong pitch
        # still hits by coincidence, while a real pawn has health and a scene
        # node that a coincidental hit does not.
        scores = {}
        for pitch in PITCH_CANDIDATES:
            pairs = 0
            clients = 0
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
                    vt = self.p.u64(ent)
                    if not (self.p.client <= vt < self.p.end):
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
        vt = self.p.u64(addr)
        return self.p.client <= vt < self.p.end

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
        direct = self.p.module_ptr(self.off.dwLocalPlayerPawn)
        if self.looks_like_entity(direct):
            s = self.read_pawn(direct)
            if s and s[3] in (2, 3):
                return direct, s[3]

        ctrl = self.p.module_ptr(self.off.dwLocalPlayerController)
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
        pitch = self.pitch_in_use
        raw = self.chunk_bytes(chunk, pitch)
        if raw is None:
            return 0
        off = (idx & self.off.entChunkMask) * pitch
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
        """(array, stride, pos) for this pawn's skeleton. The model-state pointer
        moves between builds, so it is located by shape: pelvis on the origin,
        head 40-120 units above it, the chain within a body's reach."""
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
                    if not (self.p.client <= vt < self.p.end):
                        continue
                    raw_client += 1
                    by_class = bool(ref_vt) and vt == ref_vt
                    scalars = self.read_pawn(pawn)
                    if scalars is None:
                        continue
                    _scene, health, life, team = scalars
                    # A live pawn is health 1..100. Controllers share every other
                    # field - same offsets, team, scene node - but carry health 0,
                    # which is what keeps them out without needing to match our
                    # own class. Depending on `by_class` alone was a trap: while
                    # spectating, our pawn is a different class and every player
                    # in the match was being dropped.
                    if not by_class and not (0 < health <= 100):
                        continue
                    seen.add(pawn)
                    found.append(Entity(base + slot, pawn))
            with self.lock:
                self.cands = found
                self.cands_at = time.monotonic()
                self.raw_client = raw_client
                self.snap_cache.clear()
            return found

    def snapshot(self, team: int, me: int, include_team: bool = True):
        """(entities, drops) - everything the draw and the aim need, plus the
        reason each candidate was left out.

        Cached for 8 ms: the aim thread asks 250 times a second and the renderer
        60, and both would otherwise pay for the same reads twice. Eight
        milliseconds is under one frame at any refresh rate, so nothing on screen
        is ever a frame behind because of it."""
        key = (team, me, include_team)
        now = time.monotonic()
        with self.lock:
            hit = self.snap_cache.get(key)
            if hit and now - hit[0] < 0.008:
                return hit[1], hit[2]

        if not self.cands or now - self.cands_at > 0.40:
            # A cooldown, or an empty list would re-walk 32 chunks on every frame
            # and every aim tick, which is a 60 Hz sweep for nothing.
            if not self.cands and now - self.cands_at < 0.25:
                return [], []
            self.scan()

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
                drops.append((c.index, "dead"))
                continue

            e = Entity(c.index, c.pawn)
            e.health = health
            e.life = life
            e.team = pteam
            e.known_team = pteam in (2, 3)
            e.friendly = e.known_team and pteam == team
            e.by_class = c.by_class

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
            e.bones = self.bones_of(c.pawn, {HEAD, PELVIS, SPINE1, SPINE2, SPINE3, NECK,
                                            L_SHLDR, R_SHLDR, L_ELBOW, R_ELBOW,
                                            L_HAND, R_HAND, L_HIP, R_HIP,
                                            L_KNEE, R_KNEE, L_FOOT, R_FOOT})
            head = e.bones.get(HEAD)
            e.head = head if head else (origin[0], origin[1], origin[2] + 72.0)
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

    def read_punch(self, pawn: int):
        """Aim punch while firing, so the ESP does not climb with recoil. The
        solver deliberately does not use this: it aims with the raw eye angle."""
        if self.p.i32(pawn + self.off.m_iShotsFired) <= 0:
            return None
        base = self.p.u64(pawn + self.off.m_pAimPunchServices)
        if not base:
            return None
        v = self.p.vec3(base + self.off.vecPunchAngle)
        if not v or (v[0] == 0.0 and v[1] == 0.0):
            return None
        return v


# ------------------------------------------------------------------- colours

BOX_COLOUR = (0.16, 0.95, 0.45)
TEAM_COLOUR = (0.45, 0.72, 1.00)
TARGET_COLOUR = (1.00, 0.28, 0.35)
SKEL_COLOUR = (0.92, 0.92, 0.98)
HEALTH_COLOUR = (0.20, 0.90, 0.30)


def rgb(c) -> str:
    r, g, b = (max(0, min(255, int(v * 255))) for v in c[:3])
    return f"#{r:02x}{g:02x}{b:02x}"


# ------------------------------------------------------------------- overlay

class Overlay:
    """Transparent, click-through, always-on-top canvas the size of the screen."""
    def __init__(self, tk):
        self.tk = tk
        self.root = tk.Tk()
        self.root.title("plate")
        self.root.attributes("-topmost", True)
        self.root.overrideredirect(True)
        self.w = self.root.winfo_screenwidth()
        self.h = self.root.winfo_screenheight()
        self.root.geometry(f"{self.w}x{self.h}+0+0")
        self.bg = "#010203"
        self.root.configure(bg=self.bg)
        try:
            self.root.attributes("-transparentcolor", self.bg)
        except Exception:
            pass
        self.canvas = tk.Canvas(self.root, bg=self.bg, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self._no_activate()
        self._click_through()

    def _top_hwnd(self) -> int:
        """The wrapper above the Tk toplevel - see top_hwnd()."""
        self.root.update_idletasks()
        return top_hwnd(self.root)

    def _no_activate(self):
        """Never take focus, and stay out of alt-tab.

        A topmost window that activates is what makes the hardware cursor appear
        over a fullscreen-windowed game: CS2 only hides it while its own window
        is foreground, so the instant an overlay steals focus the game stops
        reading raw mouse and the aim starts dragging the visible arrow around.
        """
        GWL_EXSTYLE = -20
        WS_EX_NOACTIVATE = 0x08000000
        WS_EX_TOOLWINDOW = 0x00000080
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
        hwnd = wt.HWND(self._top_hwnd())
        style = u32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        u32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE,
                              style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        if not self._key_intact():
            # One retry: the layered key is the only thing making the window
            # transparent, and a lost key means an opaque fullscreen panel.
            try:
                self.root.attributes("-transparentcolor", "")
                self.root.attributes("-transparentcolor", self.bg)
            except Exception:
                pass
            self.root.update_idletasks()

    def _key_intact(self) -> bool:
        """True when the layered colour key is still installed on the wrapper."""
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        u32.GetLayeredWindowAttributes.argtypes = [
            wt.HWND, ctypes.POINTER(wt.DWORD), ctypes.POINTER(ctypes.c_ubyte),
            ctypes.POINTER(wt.DWORD)]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
        hwnd = wt.HWND(self._top_hwnd())
        if not (u32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE) & WS_EX_LAYERED):
            return False
        key = wt.DWORD(0)
        alpha = ctypes.c_ubyte(0)
        flags = wt.DWORD(0)
        if not u32.GetLayeredWindowAttributes(hwnd, ctypes.byref(key),
                                              ctypes.byref(alpha), ctypes.byref(flags)):
            return False
        # COLORREF order is 0x00BBGGRR, not RGB - compare like for like.
        want = (int(self.bg[5:7], 16) << 16) | (int(self.bg[3:5], 16) << 8) \
            | int(self.bg[1:3], 16)
        return key.value == want

    def _click_through(self):
        """Click-through without touching the extended styles.

        Setting WS_EX_TRANSPARENT with SetWindowLongPtr destroys the layered
        colour key that `-transparentcolor` installs, and the whole window stops
        painting - it becomes a hole you cannot see or click. Subclassing the
        window procedure and answering WM_NCHITTEST with HTTRANSPARENT does the
        same job for the mouse and leaves painting alone."""
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.CallWindowProcW.restype = ctypes.c_ssize_t
        u32.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT,
                                        wt.WPARAM, wt.LPARAM]

        self.root.update()
        hwnd = wt.HWND(self._top_hwnd())
        old = u32.GetWindowLongPtrW(hwnd, GWLP_WNDPROC)

        def handler(h, msg, wp, lp):
            if msg == WM_NCHITTEST:
                return HTTRANSPARENT
            return u32.CallWindowProcW(ctypes.c_void_p(old), h, msg, wp, lp)

        proc = WNDPROC(handler)
        u32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC,
                              ctypes.cast(proc, ctypes.c_void_p).value or 0)
        _WND_HOOKS.append(proc)          # the callback must outlive this call

    def clear(self):
        self.canvas.delete("all")

    def rect(self, x0, y0, x1, y1, colour, width=1):
        self.canvas.create_rectangle(x0, y0, x1, y1, outline=colour, width=width)

    def dashed(self, x0, y0, x1, y1, colour):
        self.canvas.create_rectangle(x0, y0, x1, y1, outline=colour, width=1, dash=(3, 4))

    def line(self, x0, y0, x1, y1, colour, width=1):
        self.canvas.create_line(x0, y0, x1, y1, fill=colour, width=width)

    def text(self, x, y, s, colour):
        self.canvas.create_text(x, y, text=s, fill=colour, anchor="w",
                                font=("Consolas", 10))


# ---------------------------------------------------------------------- input

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT)]

    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _U)]


def _send(mi: MOUSEINPUT):
    inp = INPUT(type=0, u=INPUT._U(mi=mi))
    u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))


def move_mouse(dx: int, dy: int):
    _send(MOUSEINPUT(dx=dx, dy=dy, dwFlags=MOUSEEVENTF_MOVE))


def click():
    _send(MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTDOWN))
    time.sleep(0.012)
    _send(MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTUP))


def key_down(vk: int) -> bool:
    return bool(u32.GetAsyncKeyState(vk) & 0x8000)


# ---------------------------------------------------------------------- demo

BONE_SHAPE = {
    PELVIS: (0.0, 0.0, 40.0), SPINE1: (0.0, 0.0, 48.0), SPINE2: (0.0, 0.0, 56.0),
    SPINE3: (0.0, 0.0, 64.0), NECK: (0.0, 0.0, 68.0), HEAD: (0.0, 0.0, 72.0),
    L_SHLDR: (0.0, 6.0, 64.0), R_SHLDR: (0.0, -6.0, 64.0),
    L_ELBOW: (0.0, 12.0, 52.0), R_ELBOW: (0.0, -12.0, 52.0),
    L_HAND: (0.0, 16.0, 40.0), R_HAND: (0.0, -16.0, 40.0),
    L_HIP: (0.0, 4.0, 38.0), R_HIP: (0.0, -4.0, 38.0),
    L_KNEE: (0.0, 5.0, 20.0), R_KNEE: (0.0, -5.0, 20.0),
    L_FOOT: (0.0, 6.0, 2.0), R_FOOT: (0.0, -6.0, 2.0),
}


class DemoGame:
    """A synthetic match. Same interface as Game, no process.

    It exists so the overlay, the projection, the skeleton and the ghost boxes
    can be checked on a machine with no CS2 running - if the boxes drift across
    the screen here, the drawing half is fine and anything wrong later is a
    read."""

    def __init__(self):
        self.t0 = time.monotonic()
        self.pitch = 0x70
        self.p = type("Proc", (), {"reads": 0})()
        self.cands = [Entity(200 + i, 0x1000 + i) for i in range(4)]

    @property
    def pitch_in_use(self) -> int:
        return 0x70

    def local_player(self):
        return 0x1000, 2

    def camera(self, me: int, recoil_scale: float = 1.0):
        t = time.monotonic() - self.t0
        return (0.0, 0.0, 64.0), (0.0, 22.0 * math.sin(t * 0.35), 0.0)

    def snapshot(self, team: int, me: int, include_team: bool = True):
        t = time.monotonic() - self.t0
        out = []
        for i in range(4):
            # One body blinks out on a cycle, so the ghost box is visible.
            if i == 2 and (t % 6.0) > 4.0:
                continue
            e = Entity(200 + i, 0x1000 + i)
            e.health = 100 - i * 18
            e.team = 3 if i % 2 else 2
            e.known_team = True
            e.friendly = e.team == team
            e.by_class = True
            origin = (500.0 + i * 140.0, -260.0 + i * 150.0 + 40.0 * math.sin(t + i),
                      0.0)
            e.origin = origin
            e.head = (origin[0], origin[1], origin[2] + 72.0)
            e.bones = {b: (origin[0] + o[0], origin[1] + o[1], origin[2] + o[2])
                       for b, o in BONE_SHAPE.items()}
            out.append(e)
        if not include_team:
            out = [e for e in out if not e.friendly]
        return out, []


# ---------------------------------------------------------------------- aim

def aim_counts(eye, ang, target, dpp, smooth=1.0, max_step=90.0,
               flip_yaw=False, flip_pitch=False):
    """Mouse counts that bring view angle `ang` onto world point `target`.

    Sign convention, which is the whole point of this function being pure and
    unit-tested: with the engine's left-handed yaw (forward = cos/sin of yaw, the
    right vector is `(sin yaw, -cos yaw)`), turning **right** *decreases* yaw.
    So a target to the right needs negative dx. Getting this backwards is what
    makes an aimbot turn away from the target it locked.

    Pitch is positive downward, and mouse `dy` positive is also downward, so the
    pitch term keeps its sign.

    `flip_yaw` / `flip_pitch` exist for the case where a build reports the angle
    with the opposite handedness - flipping two settings beats re-deriving
    angles inside the loop.

    Returns (dx, dy, d_yaw, d_pitch) - the raw deltas are returned for callers
    that want to sanity-check or calibrate.
    """
    want_pitch, want_yaw = angles_to(eye, target)
    d_yaw = norm_deg(want_yaw - ang[1])
    d_pitch = want_pitch - ang[0]

    dx = (-d_yaw if not flip_yaw else d_yaw) / dpp
    dy = (d_pitch if not flip_pitch else -d_pitch) / dpp
    if smooth > 1.0:
        dx /= smooth
        dy /= smooth
    dx = max(-max_step, min(max_step, dx))
    dy = max(-max_step, min(max_step, dy))
    return dx, dy, d_yaw, d_pitch


def lead_point(prev, head, at, lead_ms):
    """Where a moving head will be in `lead_ms`, from two observed samples.

    Bots walk in straight lines; people strafe, stop, and jiggle. Optional, off
    by default (`aim.lead_ms 0`), because the client already interpolates and
    over-predicting an interpolated position is how an aim starts missing.

    Speed is capped at 500 units/s and the prediction at one body length: a
    respawned player reusing a slot teleports a bone, and predicting a teleport
    is worse than ignoring it.
    """
    if not prev or lead_ms <= 0.0:
        return head
    pos, was = prev
    dt = at - was
    if not 0.004 < dt < 0.30:
        return head
    vx = (head[0] - pos[0]) / dt
    vy = (head[1] - pos[1]) / dt
    vz = (head[2] - pos[2]) / dt
    speed = math.sqrt(vx * vx + vy * vy + vz * vz)
    if speed > 500.0 or speed < 1.0:
        return head
    k = lead_ms / 1000.0
    out = (head[0] + vx * k, head[1] + vy * k, head[2] + vz * k)
    return head if dist3(out, head) > 64.0 else out


class Aim:
    """Angle solver. Target by screen distance to the crosshair, then the mouse
    moves by the degree delta at the game's own sensitivity.

    Two details keep it from feeling like it is fighting itself:

    * one correction per game frame - the eye angle only changes after the game
      consumes the previous mouse delta, so correcting again against the same
      stale reading stacks moves and overshoots;
    * the degrees-per-count ratio is measured from the angle change it actually
      produced, so a sensitivity that does not match `aim.sens` corrects itself
      instead of overshooting every frame.
    """

    def __init__(self, game: Game, cfg: "Config"):
        self.g = game
        self.cfg = cfg
        self.stop = threading.Event()
        self.last_px = 0.0
        self.target = -1
        self.list_n = 0
        self.moves = 0
        self.last_click = 0.0
        self.sent_ang = None          # eye angle the last correction was based on
        self.sent_dx = 0              # and the yaw counts it asked for
        self.last_dx = 0              # last correction actually sent
        self.last_dy = 0
        self.dpp = 0.0                # measured degrees per count, 0 = use cfg
        self.focus_hook = None        # called while a bind is held, to keep the game focused
        self.lead: dict[int, tuple] = {}   # pawn -> (last head, when it changed)

    def run(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:
                pass
            time.sleep(0.004)

    def tick(self):
        cfg = self.cfg
        me, team = self.g.local_player()
        if not me:
            self.target = -1
            self.list_n = 0
            return
        cam = self.g.camera(me, 0.0)          # raw eye angle, no recoil filter
        if cam is None:
            return
        eye, ang = cam
        w, h = cfg.screen_w, cfg.screen_h
        cx, cy = w * 0.5, h * 0.5

        ents, _drops = self.g.snapshot(team, me, include_team=False)
        self.list_n = len(ents)

        best, best_d = None, max(1.0, cfg.aim_fov_px) ** 2
        for e in ents:
            p = project(eye, ang, e.head, w, h)
            if p is None:
                continue
            d = (p[0] - cx) ** 2 + (p[1] - cy) ** 2
            if d < best_d:
                best, best_d = (e, p), d

        if best is None:
            self.target = -1
            self.last_px = 0.0
            self.sent_ang = None
            return
        e, p = best
        self.target = e.index
        self.last_px = math.sqrt(best_d)

        # Remember when the head actually moved, so lead is measured against the
        # real bone-update gap rather than the polling rate.
        now = time.monotonic()
        prev = self.lead.get(e.pawn)
        if prev is None or prev[0] != e.head:
            old = prev
            if len(self.lead) > 64:
                self.lead.clear()
            self.lead[e.pawn] = (e.head, now)
            prev = old                 # lead is measured from the previous move
        aim_point = lead_point(prev, e.head, now, cfg.aim_lead_ms)

        if cfg.trigger_on and key_down(cfg.trigger_bind):
            if self.last_px <= cfg.trigger_px:
                now = time.monotonic()
                if now - self.last_click > cfg.trigger_delay_ms / 1000.0:
                    self.last_click = now
                    click()

        if not cfg.aim_on or not cfg.bind_down():
            self.sent_ang = None
            return
        if self.last_px <= cfg.aim_settle_px:
            self.sent_ang = None
            return

        # While a bind is held the game must own the mouse. If another window
        # took focus, CS2 stops hiding the hardware cursor and stops reading raw
        # mouse, and every correction then drags a visible arrow across the
        # desktop instead of turning the view.
        if self.focus_hook and (key_down(cfg.aim_bind) or key_down(cfg.trigger_bind)):
            self.focus_hook()

        # Learn the real degrees-per-count from the move we last asked for: the
        # game applied it, so the angle difference is the measurable truth.
        # Anything larger than a couple of degrees, or the wrong sign, is the
        # player moving the mouse and gets ignored.
        if self.sent_ang is not None and ang != self.sent_ang:
            obs = norm_deg(ang[1] - self.sent_ang[1])
            if abs(self.sent_dx) >= 3 and 0.0 < abs(obs) <= 3.0:
                est = -obs / self.sent_dx
                if 0.001 <= est <= 0.2:
                    base = self.dpp or max(0.0005, cfg.sens * cfg.m_yaw)
                    self.dpp = min(0.2, max(0.001, 0.75 * base + 0.25 * est))

        # One correction per game frame. If the angle has not moved since the
        # last correction, the game has not consumed it yet - adding another
        # multiplies the move, the crosshair overshoots, and it reads as the aim
        # turning away and then hunting back.
        if self.sent_ang is not None and ang == self.sent_ang:
            return

        dpp = self.dpp or max(0.0005, cfg.sens * cfg.m_yaw)
        dx, dy, d_yaw, d_pitch = aim_counts(eye, ang, aim_point, dpp,
                                            cfg.aim_smooth, cfg.aim_max_step,
                                            cfg.aim_flip_yaw, cfg.aim_flip_pitch)

        # A target behind the shoulder is not a target. Refuse instead of
        # spinning the view around to something the player never saw.
        if abs(d_yaw) > 90.0 or abs(d_pitch) > 75.0:
            self.sent_ang = None
            return

        if abs(dx) < 1 and abs(dy) < 1:
            self.sent_ang = None
            return

        ix, iy = int(round(dx)), int(round(dy))
        move_mouse(ix, iy)
        self.moves += 1
        self.sent_ang = ang
        self.sent_dx = ix
        self.last_dx, self.last_dy = ix, iy


# -------------------------------------------------------------------- config

DEFAULT_INI = """# plate.ini - written on exit (F2)
esp.on 1
esp.box 1
esp.skeleton 1
esp.health 1
esp.names 0
esp.teammates 1
esp.max_dist_m 0
esp.ghost_ms 3000
esp.pitch 0
aim.on 0
aim.bind 0x06
aim.fov_px 280
aim.smooth 1
aim.settle_px 0.6
aim.max_step 90
aim.sens 1.0
aim.m_yaw 0.022
aim.flip_yaw 0
aim.flip_pitch 0
aim.refocus 1
aim.lead_ms 0
trigger.on 0
trigger.bind 0x05
trigger.px 6
trigger.delay_ms 25
"""

VK_F1, VK_F2, VK_X, VK_ESC = 0x70, 0x71, 0x58, 0x1B

BOOL_FIELDS = {"esp_on": "esp.on", "box": "esp.box", "skeleton": "esp.skeleton",
               "health": "esp.health", "names": "esp.names",
               "teammates": "esp.teammates", "aim_on": "aim.on",
               "trigger_on": "trigger.on", "aim_flip_yaw": "aim.flip_yaw",
               "aim_flip_pitch": "aim.flip_pitch", "aim_refocus": "aim.refocus",
               "aim_lead_ms": "aim.lead_ms"}

NUM_FIELDS = {"aim_bind": "aim.bind", "trigger_bind": "trigger.bind",
              "max_dist_m": "esp.max_dist_m", "ghost_ms": "esp.ghost_ms",
              "ent_pitch": "esp.pitch",
              "aim_fov_px": "aim.fov_px", "aim_smooth": "aim.smooth",
              "aim_settle_px": "aim.settle_px", "aim_max_step": "aim.max_step",
              "sens": "aim.sens", "m_yaw": "aim.m_yaw",
              "trigger_px": "trigger.px", "trigger_delay_ms": "trigger.delay_ms"}


class Config:
    def __init__(self, path: str):
        self.path = path
        self.esp_on = True
        self.box = True
        self.skeleton = True
        self.health = True
        self.names = False
        self.teammates = True
        self.max_dist_m = 0.0
        self.ghost_ms = 3000.0
        self.ent_pitch = 0.0
        self.aim_on = False
        self.aim_bind = 0x06
        self.aim_fov_px = 280.0
        self.aim_smooth = 1.0
        self.aim_settle_px = 0.6
        self.aim_max_step = 90.0
        self.sens = 1.0
        self.m_yaw = 0.022
        self.aim_flip_yaw = False
        self.aim_flip_pitch = False
        self.aim_refocus = True
        self.aim_lead_ms = 0.0
        self.trigger_on = False
        self.trigger_bind = 0x05
        self.trigger_px = 6.0
        self.trigger_delay_ms = 25.0
        self.screen_w = 1920
        self.screen_h = 1080
        self.load()

    def load(self):
        if not os.path.exists(self.path):
            with open(self.path, "w", encoding="utf-8") as handle:
                handle.write(DEFAULT_INI)
            return
        by_key = {v: k for k, v in BOOL_FIELDS.items()}
        by_key.update({v: k for k, v in NUM_FIELDS.items()})
        with open(self.path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                parts = line.split()
                if len(parts) < 2 or parts[0] not in by_key:
                    continue
                attr = by_key[parts[0]]
                try:
                    value = float(parts[1]) if "." in parts[1] else int(parts[1], 0)
                except ValueError:
                    continue
                setattr(self, attr, bool(value) if attr in BOOL_FIELDS else value)

    def save(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("# plate.ini - written on exit (F2)\n")
            for attr, key in BOOL_FIELDS.items():
                handle.write(f"{key} {int(bool(getattr(self, attr)))}\n")
            for attr, key in NUM_FIELDS.items():
                handle.write(f"{key} {getattr(self, attr)}\n")

    def bind_down(self) -> bool:
        return key_down(self.aim_bind)


# ---------------------------------------------------------------------- menu

UI = {
    "bg": "#14161a",
    "panel": "#1c2027",
    "line": "#2a2f38",
    "text": "#e7eaf0",
    "dim": "#8b93a1",
    "accent": "#29f373",
    "accent2": "#73b8ff",
    "warn": "#ff4859",
    "font": ("Segoe UI", 9),
    "small": ("Segoe UI", 8),
    "mono": ("Consolas", 9),
}

KEY_NAMES = {
    0x01: "LMB", 0x02: "RMB", 0x04: "MMB", 0x05: "M4", 0x06: "M5",
    0x09: "TAB", 0x0D: "ENTER", 0x10: "SHIFT", 0x11: "CTRL", 0x12: "ALT",
    0x14: "CAPS", 0x1B: "ESC", 0x20: "SPACE", 0x25: "LEFT", 0x26: "UP",
    0x27: "RIGHT", 0x28: "DOWN", 0xA0: "LSHIFT", 0xA2: "LCTRL", 0xA4: "LALT",
}


def key_name(vk: int) -> str:
    if vk in KEY_NAMES:
        return KEY_NAMES[vk]
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return f"NUM{vk - 0x60}"
    if 0x70 <= vk <= 0x7B:
        return f"F{vk - 0x6F}"
    return f"0x{vk:02X}"


def top_hwnd(widget) -> int:
    """The real top-level handle for a Tk widget.

    Tk wraps a toplevel: `winfo_id()` is the child that paints, the wrapper above
    it owns the extended styles, the layered colour key and WM_NCHITTEST."""
    u32.GetParent.argtypes = [wt.HWND]
    u32.GetParent.restype = wt.HWND
    child = wt.HWND(int(widget.winfo_id()))
    parent = u32.GetParent(child)
    return int(parent or child)


def dark_titlebar(widget) -> None:
    """Ask DWM for a dark title bar so the panel's frame matches its body."""
    try:
        dwm = ctypes.WinDLL("dwmapi")
        hwnd = wt.HWND(top_hwnd(widget))
        on = ctypes.c_int(1)
        for attribute in (20, 19):
            if dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(on),
                                         ctypes.sizeof(on)) == 0:
                break
    except Exception:
        pass


class Slider:
    """A canvas slider.

    `tk.Scale` cannot be themed: its thumb is drawn in the widget's background
    colour, so on a dark panel the knob is invisible and there is nothing to
    grab. Four canvas items cost less than fighting that."""

    PAD = 7

    def __init__(self, tk, parent, lo: float, hi: float, step: float,
                 value: float, fmt: str, on_change):
        self.tk = tk
        self.lo, self.hi = float(lo), float(hi)
        self.step = step if step else 1e-9
        self.fmt = fmt
        self.on_change = on_change
        self.value = float(value)
        self.dragging = False
        self.canvas = tk.Canvas(parent, height=20, bg=UI["bg"],
                                highlightthickness=0, bd=0, cursor="hand2")
        self.canvas.pack(fill="x", pady=(0, 1))
        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<Button-1>", self._down)
        self.canvas.bind("<B1-Motion>", self._move)
        self.canvas.bind("<ButtonRelease-1>", self._up)
        self.redraw()

    def _x_range(self):
        width = self.canvas.winfo_width() or 1
        return self.PAD, max(self.PAD + 1, width - self.PAD)

    def redraw(self):
        c = self.canvas
        c.delete("all")
        height = self.canvas.winfo_height() or 20
        x0, x1 = self._x_range()
        y = height // 2
        span = self.hi - self.lo
        frac = 0.0 if span <= 0 else (self.value - self.lo) / span
        frac = max(0.0, min(1.0, frac))
        knob = x0 + frac * (x1 - x0)
        c.create_line(x0, y, x1, y, fill=UI["line"], width=4)
        if knob > x0:
            c.create_line(x0, y, knob, y, fill=UI["accent2"], width=4)
        c.create_oval(knob - 5, y - 5, knob + 5, y + 5,
                      fill=UI["text"] if not self.dragging else UI["accent"],
                      outline="")

    def _from_event(self, event):
        x0, x1 = self._x_range()
        frac = (event.x - x0) / max(1, (x1 - x0))
        frac = max(0.0, min(1.0, frac))
        value = self.lo + frac * (self.hi - self.lo)
        value = round(value / self.step) * self.step
        return min(self.hi, max(self.lo, value))

    def _down(self, event):
        self.dragging = True
        self._apply(self._from_event(event))

    def _move(self, event):
        if self.dragging:
            self._apply(self._from_event(event))

    def _up(self, _event):
        self.dragging = False
        self.redraw()

    def _apply(self, value):
        if abs(value - self.value) < 1e-12:
            return
        self.value = value
        self.redraw()
        self.on_change(value)

    def set_value(self, value):
        value = float(value)
        if abs(value - self.value) > 1e-12:
            self.value = value
            self.redraw()


class Menu:
    """The panel: dark, tabbed, plain tk widgets.

    ttk is avoided on purpose - its native Windows theme ignores custom colours,
    so a themed panel ends up half grey and looks like a 2009 installer. Every
    control here is a tk widget with its colours set, which is the only way to
    get the overlay's palette into the menu.
    """

    def __init__(self, tk, cfg: Config, aim: Aim, game: Game):
        self.tk = tk
        self.cfg = cfg
        self.aim = aim
        self.game = game
        self.vars = {}
        self.sliders = {}
        self.bind_labels = {}
        self.pages = {}
        self.tabs = {}
        self.current = "esp"
        self.capture = None
        self.visible = False           # starts hidden: focus belongs to the game
        self.on_hide = None
        self.on_exit = None
        self.renderer = None

        self.win = tk.Toplevel()
        self.win.title("plate")
        self.win.attributes("-topmost", True)
        self.win.geometry("408x530+28+28")
        self.win.minsize(392, 470)
        self.win.configure(bg=UI["bg"])
        self.win.withdraw()
        self.win.protocol("WM_DELETE_WINDOW", self.toggle)
        self.win.update_idletasks()
        dark_titlebar(self.win)

        self._header()
        self._tabstrip()
        self._footer()

        self.body = tk.Frame(self.win, bg=UI["bg"])
        self.body.pack(fill="both", expand=True)

        self._page_esp()
        self._page_aim()
        self._page_trig()
        self._page_misc()
        self._page_status()
        self.show("esp")

    # -- chrome -----------------------------------------------------------

    def _header(self):
        head = self.tk.Frame(self.win, bg=UI["bg"])
        head.pack(fill="x", padx=14, pady=(12, 4))
        dot = self.tk.Canvas(head, width=10, height=10, bg=UI["bg"],
                             highlightthickness=0, bd=0)
        dot.create_oval(1, 1, 9, 9, fill=UI["accent"], outline="")
        dot.pack(side="left", padx=(0, 8))
        self.tk.Label(head, text="plate", bg=UI["bg"], fg=UI["text"],
                      font=("Consolas", 13, "bold")).pack(side="left")
        self.tk.Label(head, text="F1 hide    x close    F2 exit", bg=UI["bg"],
                      fg=UI["dim"], font=UI["small"]).pack(side="right")

    def _tabstrip(self):
        strip = self.tk.Frame(self.win, bg=UI["bg"])
        strip.pack(fill="x", padx=10, pady=(6, 0))
        for key, title in (("esp", "ESP"), ("aim", "AIM"), ("trig", "TRIGGER"),
                           ("misc", "MISC"), ("status", "STATUS")):
            lbl = self.tk.Label(strip, text=title, bg=UI["bg"], fg=UI["dim"],
                                font=UI["font"], padx=12, pady=6, cursor="hand2")
            lbl.bind("<Button-1>", lambda _e, k=key: self.show(k))
            lbl.pack(side="left")
            self.tabs[key] = lbl
        self.tk.Frame(self.win, bg=UI["line"], height=1).pack(
            fill="x", padx=12, pady=(0, 2))

    def _footer(self):
        foot = self.tk.Frame(self.win, bg=UI["bg"])
        foot.pack(fill="x", padx=14, pady=(4, 12), side="bottom")
        self.tk.Label(foot, text="settings save on F2 or exit", bg=UI["bg"],
                      fg=UI["dim"], font=UI["small"]).pack(side="left")
        self._button(foot, "exit", self._exit).pack(side="right")
        self._button(foot, "defaults", self.reset).pack(side="right", padx=6)
        self._button(foot, "save", self._save, accent=True).pack(side="right")

    def _button(self, parent, text, cmd, accent=False):
        return self.tk.Button(
            parent, text=text, command=cmd, relief="flat", bd=0,
            bg=UI["accent"] if accent else UI["panel"],
            fg="#0a1410" if accent else UI["text"],
            activebackground=UI["accent2"], activeforeground="#0a1410",
            font=("Segoe UI", 9, "bold" if accent else "normal"),
            padx=12, pady=4, cursor="hand2", highlightthickness=0)

    # -- page plumbing ----------------------------------------------------

    def _page(self, key):
        page = self.tk.Frame(self.body, bg=UI["bg"])
        self.pages[key] = page
        return page

    def show(self, key):
        for k, page in self.pages.items():
            if k == key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        for k, lbl in self.tabs.items():
            on = k == key
            lbl.config(fg=UI["accent"] if on else UI["dim"],
                       font=("Segoe UI", 9, "bold") if on else UI["font"])
        self.current = key

    def _section(self, parent, text):
        self.tk.Label(parent, text=text.upper(), bg=UI["bg"], fg=UI["dim"],
                      font=("Segoe UI", 8, "bold"), anchor="w").pack(
                          fill="x", padx=14, pady=(12, 3))

    def _row(self, parent, text="", top=2):
        row = self.tk.Frame(parent, bg=UI["bg"])
        row.pack(fill="x", padx=14, pady=top)
        row.columnconfigure(1, weight=1)
        if text:
            self.tk.Label(row, text=text, bg=UI["bg"], fg=UI["text"],
                          font=UI["font"], anchor="w").grid(row=0, column=0,
                                                            sticky="w")
        return row

    def _note(self, parent, text):
        self.tk.Label(parent, text=text, bg=UI["bg"], fg=UI["dim"],
                      font=UI["small"], anchor="w", justify="left",
                      wraplength=372).pack(fill="x", padx=14, pady=(0, 2))

    # -- controls ---------------------------------------------------------

    def _toggle(self, parent, attr, text):
        row = self._row(parent, text)
        var = self.tk.BooleanVar(value=bool(getattr(self.cfg, attr)))
        lbl = self.tk.Label(row, font=("Segoe UI", 8, "bold"), padx=6,
                            cursor="hand2")

        def paint():
            on = bool(var.get())
            lbl.config(text="on" if on else "off",
                       bg=UI["accent"] if on else UI["panel"],
                       fg="#0a1410" if on else UI["dim"])

        def flip(_event=None):
            var.set(not bool(var.get()))
            setattr(self.cfg, attr, bool(var.get()))
            paint()

        lbl.grid(row=0, column=2, sticky="e")
        lbl.bind("<Button-1>", flip)
        var.trace_add("write", lambda *_: paint())
        paint()
        self.vars[attr] = var

    def _slider(self, parent, attr, text, lo, hi, step, fmt="{:.2f}"):
        row = self._row(parent, text, top=1)
        holder = self.tk.Frame(row, bg=UI["bg"])
        holder.grid(row=0, column=1, sticky="ew", padx=(12, 8))
        val = self.tk.Label(row, width=6, anchor="e", bg=UI["bg"],
                            fg=UI["dim"], font=UI["mono"])
        val.grid(row=0, column=2, sticky="e")

        def changed(v):
            setattr(self.cfg, attr, v)
            text_now = fmt.format(v)
            if val.cget("text") != text_now:
                val.config(text=text_now)

        slider = Slider(self.tk, holder, lo, hi, step,
                        float(getattr(self.cfg, attr)), fmt, changed)
        changed(float(getattr(self.cfg, attr)))
        self.sliders[attr] = slider

    def _bind(self, parent, attr, text, note):
        row = self._row(parent, text)
        lbl = self.tk.Label(row, text=key_name(int(getattr(self.cfg, attr))),
                            bg=UI["panel"], fg=UI["accent2"], font=UI["mono"],
                            padx=10, pady=2, cursor="hand2")
        lbl.grid(row=0, column=2, sticky="e")
        lbl.bind("<Button-1>", lambda _e: self._capture(attr, lbl))
        self.bind_labels[attr] = lbl
        if attr in NUM_FIELDS:
            self.vars[attr] = self.tk.DoubleVar(
                value=float(getattr(self.cfg, attr)))
        self._note(parent, note)

    def _capture(self, attr, lbl):
        """Click a bind, press a key. Polls GetAsyncKeyState so it works while
        the panel is not focused, and waits for the opening click to be released
        first or it would capture itself."""
        if self.capture:
            return
        self.capture = attr
        lbl.config(text="press a key", fg=UI["warn"])
        started = time.monotonic()

        def restore():
            self.capture = None
            lbl.config(text=key_name(int(getattr(self.cfg, attr))),
                       fg=UI["accent2"])

        def poll():
            elapsed = time.monotonic() - started
            if elapsed > 6.0:
                restore()
                return
            mouse_down = any(key_down(v) for v in (0x01, 0x02, 0x04, 0x05, 0x06))
            if elapsed < 0.25 or mouse_down:
                self.win.after(40, poll)
                return
            for vk in list(range(0x01, 0x07)) + list(range(0x08, 0xFE)):
                if vk in (VK_F1, VK_F2, VK_X, VK_ESC):
                    continue
                if key_down(vk):
                    setattr(self.cfg, attr, vk)
                    if attr in self.vars:
                        self.vars[attr].set(float(vk))
                    restore()
                    return
            self.win.after(40, poll)

        self.win.after(40, poll)

    # -- pages ------------------------------------------------------------

    def _page_esp(self):
        page = self._page("esp")
        self._section(page, "Draw")
        self._toggle(page, "esp_on", "overlay")
        self._toggle(page, "box", "boxes")
        self._toggle(page, "skeleton", "skeleton")
        self._toggle(page, "health", "health bar")
        self._toggle(page, "names", "index + hp label")
        self._toggle(page, "teammates", "draw teammates")

        self._section(page, "Range and ghosts")
        self._slider(page, "max_dist_m", "max distance m", 0, 300, 5, "{:.0f}")
        self._note(page, "0 draws every distance.")
        self._slider(page, "ghost_ms", "ghost box ms", 0, 8000, 100, "{:.0f}")
        self._note(page, "faint box on the last known spot of a body the server\n"
                        "stopped sending. 0 turns it off.")

    def _page_aim(self):
        page = self._page("aim")
        self._section(page, "Aim")
        self._toggle(page, "aim_on", "aimbot")
        self._bind(page, "aim_bind", "hold to aim", "click the key, then press")

        self._section(page, "Shape")
        self._slider(page, "aim_fov_px", "fov px", 20, 900, 10, "{:.0f}")
        self._note(page, "how far off the crosshair a body can be and still be taken.")
        self._slider(page, "aim_smooth", "smooth", 1, 6, 0.1, "{:.1f}")
        self._note(page, "1 locks. higher divides every correction.")
        self._slider(page, "aim_settle_px", "settle px", 0, 8, 0.1, "{:.1f}")
        self._note(page, "stop correcting inside this error.")
        self._slider(page, "aim_max_step", "max step", 5, 400, 5, "{:.0f}")
        self._note(page, "ceiling on one correction, in mouse counts.")
        self._slider(page, "aim_lead_ms", "lead ms", 0, 120, 5, "{:.0f}")
        self._note(page, "0 aims at the model. raise it if shots land behind "
                         "strafing players.")

    def _page_misc(self):
        page = self._page("misc")
        self._section(page, "Sensitivity")
        self._slider(page, "sens", "game sens", 0.1, 6, 0.05, "{:.2f}")
        self._slider(page, "m_yaw", "m_yaw", 0.005, 0.05, 0.001, "{:.3f}")
        self._note(page, "the real ratio is measured at runtime, so these only seed it.")

        self._section(page, "Switches")
        self._toggle(page, "aim_flip_yaw", "flip yaw")
        self._toggle(page, "aim_flip_pitch", "flip pitch")
        self._toggle(page, "aim_refocus", "grab focus while aiming")
        self._note(page, "flip only if the aim pulls the wrong way. focus handles "
                         "the cursor appearing.")

    def _page_trig(self):
        page = self._page("trig")
        self._section(page, "Triggerbot")
        self._toggle(page, "trigger_on", "triggerbot")
        self._bind(page, "trigger_bind", "hold to fire", "click the key, then press")
        self._section(page, "Timing")
        self._slider(page, "trigger_px", "on target px", 1, 40, 1, "{:.0f}")
        self._note(page, "how close to the head counts as on target.")
        self._slider(page, "trigger_delay_ms", "min gap ms", 0, 500, 5, "{:.0f}")

    def _page_status(self):
        page = self._page("status")
        self.status = self.tk.Label(page, text="", anchor="nw", justify="left",
                                    bg=UI["bg"], fg=UI["text"], font=UI["mono"])
        self.status.pack(fill="both", expand=True, padx=14, pady=(10, 4))
        self.notes = self.tk.Label(page, text="", anchor="nw", justify="left",
                                   bg=UI["bg"], fg=UI["warn"], font=UI["small"],
                                   wraplength=370)
        self.notes.pack(fill="x", padx=14, pady=(0, 8))

    # -- actions ----------------------------------------------------------

    def toggle(self):
        if self.visible:
            self.win.withdraw()
        else:
            self.win.deiconify()
            self.win.lift()
        self.visible = not self.visible
        if not self.visible and self.on_hide:
            self.on_hide()      # closing the panel hands focus back to the game

    def _save(self):
        self.cfg.save()

    def _exit(self):
        if self.on_exit:
            self.on_exit()

    def reset(self):
        """Back to the defaults in DEFAULT_INI, without touching plate.ini on
        disk until the next save."""
        import tempfile
        path = os.path.join(tempfile.gettempdir(), "_plate_defaults.ini")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(DEFAULT_INI)
        ref = Config(path)
        try:
            os.remove(path)
        except OSError:
            pass
        for attr in list(BOOL_FIELDS) + list(NUM_FIELDS):
            setattr(self.cfg, attr, getattr(ref, attr))
        self.sync()

    def sync(self):
        for attr, var in self.vars.items():
            value = getattr(self.cfg, attr)
            if attr in BOOL_FIELDS:
                if bool(var.get()) != bool(value):
                    var.set(bool(value))
            elif abs(float(var.get()) - float(value)) > 1e-9:
                var.set(float(value))
        for attr, slider in self.sliders.items():
            slider.set_value(float(getattr(self.cfg, attr)))
        for attr, lbl in self.bind_labels.items():
            if self.capture == attr:
                continue
            text = key_name(int(getattr(self.cfg, attr)))
            if lbl.cget("text") != text:
                lbl.config(text=text)

    def tick_status(self):
        g, aim, cfg = self.game, self.aim, self.cfg
        r = self.renderer
        ghosts = len(r.ghosts) if r else 0
        fps = f"{r.fps:.1f}" if r else "-"
        pitch = f"0x{g.pitch_in_use:X}" + (
            "" if g.pawn_locked else ("  guessed" if g.pitch else "  not detected"))
        dpp = f"{aim.dpp:.4f}" if aim.dpp else "-  (seeding)"

        def pair(k1, v1, k2="", v2=""):
            left = f"{k1:<10}{str(v1):<10}"
            return left + (f"{k2:<8}{v2}" if k2 else "")

        self.status.config(text="\n".join((
            pair("fps", fps, "reads", g.p.reads),
            pair("pitch", pitch),
            pair("cand", len(g.cands), "raw", g.raw_client),
            pair("ghosts", ghosts),
            "",
            pair("target", aim.target),
            pair("error", f"{aim.last_px:.1f} px"),
            pair("aimable", aim.list_n),
            pair("dx,dy", f"{aim.last_dx:+d},{aim.last_dy:+d}"),
            pair("dpp", dpp),
            pair("moves", aim.moves),
        )))

        if not g.pitch:
            note = ("slot pitch not detected. In a round that means dwEntityList "
                    "is stale for this build.")
        elif aim.list_n == 0 and cfg.aim_on:
            note = ("aim has no bodies: nothing inside the fov, or every candidate "
                    "is dead, a teammate, or behind you.")
        else:
            note = ""
        if self.notes.cget("text") != note:
            self.notes.config(text=note)



# ---------------------------------------------------------------------- draw

class Renderer:
    def __init__(self, game: Game, cfg: Config, overlay: Overlay, aim: Aim, trace=None):
        self.g = game
        self.cfg = cfg
        self.ov = overlay
        self.aim = aim
        self.ghosts: dict[int, tuple] = {}    # pawn -> (origin, head, last seen)
        self.trace = trace
        self.trace_at = 0.0
        self.t0 = time.monotonic()
        self.fps = 0.0
        self.last_frame = 0.0

    def draw(self):
        cfg, ov, g = self.cfg, self.ov, self.g
        stamp = time.monotonic()
        if self.last_frame:
            dt = stamp - self.last_frame
            if dt > 0:
                self.fps = 0.85 * self.fps + 0.15 * (1.0 / dt)
        self.last_frame = stamp
        ov.clear()
        me, team = g.local_player()
        if not me:
            self._trace_text("no local player - menu, team select, or loading")
            return
        cam = g.camera(me, 1.0)               # ESP: recoil-filtered camera
        if cam is None:
            self._trace_text(f"pawn 0x{me:X} but no eye position - scene node unreadable")
            return
        eye, ang = cam
        w, h = ov.w, ov.h
        ents, drops = g.snapshot(team, me, include_team=cfg.teammates)
        live = set()
        now = time.monotonic()

        for e in ents:
            live.add(e.pawn)
            self.ghosts[e.pawn] = (e.origin, e.head, now)

            if cfg.max_dist_m > 0 and dist3(eye, e.origin) * 0.01905 > cfg.max_dist_m:
                continue
            ph = project(eye, ang, e.head, w, h)
            pf = project(eye, ang, e.origin, w, h)
            if ph is None or pf is None:
                continue
            height = abs(pf[1] - ph[1])
            if height < 3.0:
                continue
            box_w = max(3.0, min(height * 0.46, w * 0.6))
            cx = (ph[0] + pf[0]) * 0.5
            x0, x1 = cx - box_w * 0.5, cx + box_w * 0.5
            y0, y1 = min(ph[1], pf[1]), max(ph[1], pf[1])

            locked = e.index == self.aim.target
            colour = TARGET_COLOUR if locked else (
                TEAM_COLOUR if (e.friendly or not e.known_team) else BOX_COLOUR)
            hexcol = rgb(colour)

            if cfg.box:
                ov.rect(x0 - 1, y0 - 1, x1 + 1, y1 + 1, "#000000", 3)
                ov.rect(x0, y0, x1, y1, hexcol, 2)
            if cfg.skeleton and e.bones:
                self._skeleton(e, eye, ang, w, h,
                               rgb(TARGET_COLOUR if locked else SKEL_COLOUR))
            if cfg.health:
                hx = x0 - 6
                ov.line(hx, y0, hx, y1, "#102010", 4)
                frac = max(0.0, min(1.0, e.health / 100.0))
                ov.line(hx, y1 - (y1 - y0) * frac, hx, y1, rgb(HEALTH_COLOUR), 3)
            if cfg.names:
                ov.text(x0, y0 - 12, f"{e.index}  {e.health}hp", hexcol)

        self._draw_ghosts(eye, ang, w, h, live, now)
        self._trace(me, team, ents, drops, now)

    def _skeleton(self, e: Entity, eye, ang, w, h, colour):
        pts = {}
        for b, v in e.bones.items():
            p = project(eye, ang, v, w, h)
            if p is not None:
                pts[b] = p
        for chain, weight in SKELETON_CHAINS:
            prev = None
            for b in chain:
                p = pts.get(b)
                if p is None:
                    prev = None
                    continue
                if prev is not None:
                    self.ov.line(prev[0], prev[1], p[0], p[1], colour,
                                 max(1, int(round(1.6 * weight))))
                prev = p

    def _draw_ghosts(self, eye, ang, w, h, live, now):
        if not self.cfg.box or self.cfg.ghost_ms <= 0:
            return
        window = self.cfg.ghost_ms / 1000.0
        for pawn, (origin, head, at) in list(self.ghosts.items()):
            if pawn in live:
                continue
            age = now - at
            if age > window:
                del self.ghosts[pawn]
                continue
            ph = project(eye, ang, head, w, h)
            pf = project(eye, ang, origin, w, h)
            if ph is None or pf is None:
                continue
            height = abs(pf[1] - ph[1])
            if height < 3.0:
                continue
            box_w = max(3.0, min(height * 0.46, w * 0.6))
            cx = (ph[0] + pf[0]) * 0.5
            # Grey, not the entity colour: this is "last known", and painting it
            # green would read as a player standing there.
            self.ov.dashed(cx - box_w * 0.5, min(ph[1], pf[1]),
                           cx + box_w * 0.5, max(ph[1], pf[1]), "#8a8a8a")

    def _trace_text(self, body: str):
        """One line a second, whatever the state. A trace that stops writing when
        nothing is drawable is indistinguishable from a crashed overlay."""
        if self.trace is None:
            return
        now = time.monotonic()
        if now - self.trace_at < 1.0:
            return
        self.trace_at = now
        self.trace.write(f"t {int((now - self.t0) * 1000):7d}  {body}\n")
        self.trace.flush()

    def _trace(self, me, team, ents, drops, now):
        counts = {}
        for _i, why in drops:
            counts[why] = counts.get(why, 0) + 1
        summary = ", ".join(f"{k} x{v}" for k, v in counts.items()) or "-"
        enemies = sum(1 for e in ents if not e.friendly)
        self._trace_text(
            f"pawn {me:X} team {team}  pitch {self.g.pitch_in_use:X}"
            f"{'' if self.g.pitch else '!'}  cand {len(self.g.cands)}  "
            f"drawn {len(ents)}  en {enemies} tm {len(ents) - enemies}  "
            f"raw {self.g.raw_client}  "
            f"aim idx {self.aim.target} px {self.aim.last_px:.1f}  "
            f"aimable {self.aim.list_n}  "
            f"dx {self.aim.last_dx:+d},{self.aim.last_dy:+d}  "
            f"dpp {self.aim.dpp:.4f}  "
            f"drops [{summary}]")


# ---------------------------------------------------------------------- runs

def load_offsets() -> Offsets:
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, "offsets.cfg"),
                 os.path.join(here, "..", "offsets.cfg")):
        if os.path.exists(cand):
            return Offsets(cand)
    raise SystemExit("offsets.cfg not found next to plate.py")


def run_scan(game: Game):
    root = game.list_root()
    me, _team = game.local_player()
    game.scan()
    print(f"scan: client 0x{game.p.client:X}  entlist 0x{root:X}  chunks {CHUNK_COUNT}")
    if not root:
        print("      entity list pointer is NULL - dwEntityList is wrong for this build")
        return 1
    print(f"      local pawn 0x{me:X}  pitch 0x{game.pitch_in_use:X}"
          f"{'' if game.pitch else '  (NOT DETECTED)'}")
    pitch, span = game.pitch_in_use, game.off.entChunkMask + 1
    used = total = 0
    for ci in range(CHUNK_COUNT):
        chunk = game.chunk_ptr(root, ci)
        if not game.real_chunk(chunk):
            continue
        raw = game.p.read(chunk, span * pitch)
        if raw is None:
            print(f"      chunk {ci:2d}  0x{chunk:X}  read failed")
            continue
        hits, ours = 0, False
        for slot in range(span):
            ent = struct.unpack_from("<Q", raw, slot * pitch)[0]
            if not ent:
                continue
            if ent == me:
                ours = True
            if game.p.client <= game.p.u64(ent) < game.p.end:
                hits += 1
        if not hits:
            continue
        used, total = used + 1, total + hits
        base = ci << game.off.entChunkShift
        print(f"      chunk {ci:2d}  {base:5d}..{base + span - 1:<5d} 0x{chunk:X}  "
              f"{hits} client-class slot(s){'  <- we are in this chunk' if ours else ''}")
    print(f"      {used} chunk(s) with entities, {total} client-class slot(s)")
    return 0


def run_why(game: Game):
    me, team = game.local_player()
    if not me:
        print("why: no local player resolved - join a round")
        return 2
    game.scan()
    ents, drops = game.snapshot(team, me, include_team=True)
    aimable, _ = game.snapshot(team, me, include_team=False)
    scalars = game.read_pawn(me)
    hp = scalars[1] if scalars else -1
    print(f"local pawn 0x{me:X} team {team} hp {hp}   {len(game.cands)} candidate(s), "
          f"{len(ents)} drawn, {game.raw_client} client-class object(s) in the list, "
          f"pitch 0x{game.pitch_in_use:X}"
          f"{'' if game.pawn_locked else ' (unconfirmed)'}\n")

    print("  idx   verdict")
    for i, why in drops:
        print(f"  {i:4d}  dropped: {why}")

    print("\n  drawn: ", end="")
    for e in ents:
        side = "side?" if not e.known_team else ("TEAM" if e.friendly else "enemy")
        print(f"{e.index}({side} hp {e.health}) ", end="")
    print("\n  aimable: ", end="")
    for e in aimable:
        print(f"{e.index} ", end="")
    print()
    return 0


def run_selftest() -> int:
    """No game required. Proves the maths, the config and the pitch detector on
    this machine, so a broken install is not mistaken for a broken offset."""
    fails = 0
    checks = []

    def check(ok: bool, name: str, detail: str = ""):
        nonlocal fails
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:34s} {detail}")
        if not ok:
            fails += 1

    # projection: forward, and behind the camera
    p = project((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (250.0, 0.0, 0.0), 1920, 1080)
    check(p is not None and abs(p[0] - 960) < 1 and abs(p[1] - 540) < 1,
          "project centre forward", f"{p[0]:.1f} {p[1]:.1f}" if p else "-")
    check(project((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (-250.0, 0.0, 0.0), 1920, 1080) is None,
          "project rejects behind", "")

    # a body above the crosshair lands above the centre
    p = project((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (250.0, 0.0, 60.0), 1920, 1080)
    check(p is not None and p[1] < 540, "project up is up", f"y {p[1]:.1f}" if p else "-")

    # angles: +X is zero, +Y is 90, up is negative pitch
    check(abs(angles_to((0, 0, 0), (10, 0, 0))[1]) < 0.01, "angles +X yaw 0", "")
    check(abs(angles_to((0, 0, 0), (0, 10, 0))[1] - 90) < 0.01, "angles +Y yaw 90", "")
    check(angles_to((0, 0, 0), (0, 0, 10))[0] < -89.9, "angles up is negative pitch", "")
    check(project((0, 0, 0), (0, 0, 0), (100, 100, 0), 1920, 1080) is not None,
          "angles round trip projects", "")

    # The aim sign must agree with the projection. The ESP draws a target on the
    # right of the screen; the aim has to move the mouse right to reach it. When
    # these two disagree the box sits on the body and the crosshair runs away
    # from it, which is exactly the bug this check exists to catch.
    eye0, ang0 = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    right_pt, left_pt = (10.0, -10.0, 0.0), (10.0, 10.0, 0.0)
    pr = project(eye0, ang0, right_pt, 1920, 1080)
    pl = project(eye0, ang0, left_pt, 1920, 1080)
    dxr, dyr, _, _ = aim_counts(eye0, ang0, right_pt, 0.022)
    dxl, dyl, _, _ = aim_counts(eye0, ang0, left_pt, 0.022)
    check(pr is not None and pr[0] > 960 and dxr > 0,
          "aim agrees with projection: right", f"px {pr[0]:.0f} dx {dxr:.0f}")
    check(pl is not None and pl[0] < 960 and dxl < 0,
          "aim agrees with projection: left", f"px {pl[0]:.0f} dx {dxl:.0f}")

    dxu, dyu, _, _ = aim_counts(eye0, ang0, (10.0, 0.0, 10.0), 0.022)
    check(dyu < 0 and abs(dyl) < 1e-6, "aim up moves the mouse up",
          f"dy {dyu:.0f}")

    # centred target: nothing to do, and the step ceiling holds
    dxc, dyc, _, _ = aim_counts(eye0, (0.0, -45.0, 0.0), right_pt, 0.022,
                                smooth=1.0, max_step=90.0)
    check(abs(dxc) < 1e-6 and abs(dyc) < 1e-6, "aim on target is a no-op", "")
    dxbig, _, _, _ = aim_counts(eye0, ang0, right_pt, 0.022, max_step=90.0)
    check(abs(dxbig) <= 90.0 + 1e-9, "aim step ceiling holds", f"dx {dxbig:.0f}")

    # the step is exactly the degree delta at 0.022 deg/count, before clamping
    dx45, _, _, _ = aim_counts(eye0, ang0, (10.0, -10.0, 0.0), 0.022,
                               max_step=10000.0)
    check(abs(abs(dx45) - 45.0 / 0.022) < 1.0, "counts = degrees / m_yaw",
          f"{abs(dx45):.0f} vs {45.0 / 0.022:.0f}")

    # the flip settings must actually flip, or the escape hatch is a lie
    dxf, dyf, _, _ = aim_counts(eye0, ang0, right_pt, 0.022, max_step=10000.0,
                                flip_yaw=True)
    check(dxf < 0, "flip_yaw inverts the yaw term", f"dx {dxf:.0f}")
    _, dyfp, _, _ = aim_counts(eye0, (0.0, 0.0, 0.0), (10.0, 0.0, 10.0), 0.022,
                               max_step=10000.0, flip_pitch=True)
    check(dyfp > 0, "flip_pitch inverts the pitch term", f"dy {dyfp:.0f}")

    # lead: a head moving 300 u/s for 30 ms is 9 units further on
    lp = lead_point(((110.0, 0.0, 0.0), 0.0), (113.0, 0.0, 0.0), 0.01, 30.0)
    check(abs(lp[0] - 122.0) < 0.5, "lead projects a moving head", f"x {lp[0]:.1f}")
    check(lead_point(None, (113.0, 0.0, 0.0), 0.01, 30.0) == (113.0, 0.0, 0.0),
          "lead needs two samples", "")
    check(lead_point(((110.0, 0.0, 0.0), 0.0), (113.0, 0.0, 0.0), 0.01, 0.0)
          == (113.0, 0.0, 0.0), "lead off is a no-op", "")
    jump = lead_point(((0.0, 0.0, 0.0), 0.0), (900.0, 0.0, 0.0), 0.01, 30.0)
    check(jump == (900.0, 0.0, 0.0), "lead ignores a teleport", "")

    check(abs(norm_deg(190) - (-170)) < 0.01, "norm_deg wraps", "")
    check(abs(dist3((0, 0, 0), (3, 4, 0)) - 5) < 1e-6, "dist3", "")

    # the pitch detector, on a synthetic chunk
    span, pitch = 512, 0x78
    want = 0x1234ABCD000
    raw = bytearray(span * pitch)
    struct.pack_into("<Q", raw, 300 * pitch, want)
    check(pitch_for(bytes(raw), want) == pitch, "pitch detected 0x78",
          hex(pitch_for(bytes(raw), want)))
    check(pitch_for(bytes(raw), 0xDEAD000) == 0, "pitch 0 when absent", "")

    # offsets and config
    off = load_offsets()
    check(off.get("dwEntityList") > 0, "offsets.cfg parsed",
          hex(off.get("dwEntityList")))
    cfg = Config(os.path.join(os.path.dirname(os.path.abspath(__file__)), "_test.ini"))
    cfg.aim_on = True
    cfg.aim_fov_px = 333.0
    cfg.save()
    again = Config(cfg.path)
    check(again.aim_on is True and abs(again.aim_fov_px - 333.0) < 1e-6,
          "settings survive save and load", "")
    try:
        os.remove(cfg.path)
    except OSError:
        pass

    # Every call to one of our own module-level functions must match its
    # definition. This is the bug class that hides in the live path only: the
    # overlay entry point can be changed for --demo and left broken for a real
    # game, and nothing that runs without CS2 will notice.
    bad = []
    try:
        import ast
        with open(os.path.abspath(__file__), encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        arity = {}
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                params = len(node.args.args)
                arity[node.name] = (params - len(node.args.defaults), params)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id not in arity:
                continue
            low, high = arity[node.func.id]
            got = len(node.args) + len(node.keywords)
            if not low <= got <= high:
                bad.append(f"{node.func.id}() line {node.lineno}: {got} args, "
                           f"wants {low}-{high}")
    except SyntaxError as exc:
        bad.append(f"source will not parse: {exc}")
    check(not bad, "every internal call matches its def", "; ".join(bad) or "")

    print(f"\n  {'OK' if fails == 0 else 'PROBLEMS'} ({fails} failed)")
    return 0 if fails == 0 else 1


def run_dump(game: Game):
    """Every non-null slot in the entity list, with nothing filtered out.

    This is the answer to "is the player missing from the list, or is the list
    full of players we are throwing away". `--why` only shows what survived.
    """
    root = game.list_root()
    me, team = game.local_player()
    game.probe_pitch()
    source = "found by our own pawn" if game.pawn_locked else "unconfirmed"
    print(f"local pawn 0x{me:X} team {team}  entlist 0x{root:X}  "
          f"pitch 0x{game.pitch_in_use:X} ({source})")
    if not root:
        print("entity list pointer is NULL - dwEntityList is wrong for this build")
        return 1

    pitch = game.pitch_in_use
    span = game.off.entChunkMask + 1
    print(f"{'idx':>6}  {'pointer':<14} {'vt':<4} {'hp':>4} {'tm':>3} {'life':>4}  "
          f"{'scene':<14} {'dorm':<5} origin")
    rows = 0
    for ci in range(CHUNK_COUNT):
        chunk = game.chunk_ptr(root, ci)
        if not game.real_chunk(chunk):
            continue
        raw = game.p.read(chunk, span * pitch)
        if raw is None:
            continue
        base = ci << game.off.entChunkShift
        for slot in range(span):
            ent = struct.unpack_from("<Q", raw, slot * pitch)[0]
            if not ent:
                continue
            vt = game.p.u64(ent)
            inside = game.p.client <= vt < game.p.end
            scalars = game.read_pawn(ent)
            scene, hp, life, pteam = scalars if scalars else (0, -1, -1, -1)
            origin = game.origin_of(ent)
            where = f"{origin[0]:7.0f} {origin[1]:7.0f} {origin[2]:5.0f}" if origin else "-"
            dormant = "yes" if game.is_dormant(ent) else "no"
            print(f"{base + slot:6d}  0x{ent:<12X} {'yes' if inside else 'no':<4} "
                  f"{hp:4d} {pteam:3d} {life:4d} 0x{scene:<12X} {dormant:<5} {where}")
            rows += 1
            if rows >= 200:
                print("  ... capped at 200 rows")
                return 0
    print(f"  {rows} non-null slot(s)")
    return 0


def run_verify(game: Game):
    ok = True
    me, team = game.local_player()
    root = game.list_root()
    for name, value in (("entity list pointer", root), ("local pawn", me)):
        print(f"  [{'PASS' if value else 'FAIL'}] {name:28s} 0x{value:X}")
        ok = ok and bool(value)
    if me:
        eye = game.eye_position(me)
        print(f"  team {team}   eye "
              f"{' '.join(f'{v:.0f}' for v in eye) if eye else 'unreadable'}")
        game.probe_pitch()     # verify reports the pitch, so it has to detect it
        print(f"  pitch 0x{game.pitch_in_use:X}"
              f"{'' if game.pitch else ' (not detected - check dwEntityList)'}")
    return 0 if ok else 1


def run_overlay(cfg: Config, game):
    import tkinter as tk

    if getattr(cfg, "ent_pitch", 0):
        # A pitch confirmed in an earlier session: use it until our own pawn
        # proves otherwise, so dying or loading does not blind the overlay.
        game.pitch = int(cfg.ent_pitch)

    aim = Aim(game, cfg)
    overlay = Overlay(tk)
    cfg.screen_w, cfg.screen_h = overlay.w, overlay.h
    menu = Menu(tk, cfg, aim, game)
    trace = None
    if not isinstance(game, DemoGame):
        try:
            trace = open("plate_trace.txt", "w", encoding="utf-8")
            trace.write(f"plate (python)  {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            trace.flush()
        except OSError:
            trace = None
    renderer = Renderer(game, cfg, overlay, aim, trace)

    # Hand focus back to the game: at launch (run.bat was started from Explorer),
    # when the menu closes, and while an aim/trigger bind is held.
    pid = getattr(game.p, "pid", 0)
    game_hwnd = find_game_window(pid) if pid else 0
    focus_state = {"at": 0.0}

    def ensure_focus(force: bool = False) -> None:
        if not cfg.aim_refocus or not game_hwnd or menu.visible:
            return
        now = time.monotonic()
        if not force and now - focus_state["at"] < 0.5:
            return
        focus_state["at"] = now
        focus_window(game_hwnd)

    menu.on_hide = lambda: ensure_focus(True)
    menu.renderer = renderer
    aim.focus_hook = ensure_focus
    overlay.root.after(300, lambda: ensure_focus(True))

    threading.Thread(target=aim.run, daemon=True).start()

    state = {"f1": False, "f2": False, "x": False, "esc": False}

    def edge(vk: int, name: str) -> bool:
        now = key_down(vk)
        fired = now and not state[name]
        state[name] = now
        return fired

    def shutdown():
        cfg.save()
        aim.stop.set()
        if trace:
            trace.close()
        overlay.root.destroy()

    menu.on_exit = shutdown     # the panel's exit button does the same as F2

    def tick():
        try:
            if edge(VK_F1, "f1"):
                menu.toggle()
            if edge(VK_X, "x") and menu.visible:
                menu.toggle()
            if edge(VK_ESC, "esc") and menu.visible:
                menu.toggle()
            if edge(VK_F2, "f2"):
                shutdown()
                return
            if cfg.esp_on:
                renderer.draw()
            else:
                overlay.clear()
            if getattr(game, "pawn_locked", False) and game.pitch \
                    and int(cfg.ent_pitch) != game.pitch:
                cfg.ent_pitch = float(game.pitch)     # remember it for next run
            menu.tick_status()
            menu.sync()
        except Exception as exc:               # one bad frame must not kill the loop
            try:
                menu.status.config(text=f"frame error: {exc}")
            except Exception:
                pass
        overlay.root.after(15, tick)

    overlay.root.after(60, tick)
    overlay.root.mainloop()
    return 0


def main(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    os.chdir(here)
    off = load_offsets()
    if "--selftest" in argv:
        return run_selftest()
    cfg = Config(os.path.join(here, "plate.ini"))
    if "--demo" in argv:
        # No game, no process: synthetic bodies on the real overlay.
        return run_overlay(cfg, DemoGame())
    try:
        proc = Proc()
    except RuntimeError as exc:
        print(f"plate: {exc}")
        print("       (python plate.py --demo runs the drawing half without CS2)")
        return 1
    print(f"plate: cs2.exe pid {proc.pid}  client.dll 0x{proc.client:X} "
          f"({proc.client_size / 1048576:.1f} MB)")
    game = Game(proc, off)
    try:
        if "--verify" in argv:
            return run_verify(game)
        if "--scan" in argv:
            return run_scan(game)
        if "--why" in argv:
            return run_why(game)
        if "--dump" in argv:
            return run_dump(game)
        return run_overlay(cfg, game)
    finally:
        proc.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
