"""The OS layer: process handle, memory reads, input, window focus.

Everything above this module talks in ints and tuples; everything Windows-shaped
stops here.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import struct
import time

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
MAX_PATH = 260

GAME_EXE = "cs2.exe"
GAME_MODULE = "client.dll"

# Click-through is done in the window procedure, not with extended styles: see
# ui.Overlay.click_through for why the style route is a trap.
GWLP_WNDPROC = -4
WM_NCHITTEST = 0x0084
HTTRANSPARENT = -1
SW_RESTORE = 9
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM,
                             wt.LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_WND_HOOKS = []                  # callbacks must outlive the call that made them

k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.CloseHandle.argtypes = [wt.HANDLE]
k32.ReadProcessMemory.restype = wt.BOOL
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]

u32.GetForegroundWindow.restype = wt.HWND
u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
u32.IsWindowVisible.argtypes = [wt.HWND]
u32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
u32.GetWindowTextW.argtypes = [wt.HWND, wt.WCHAR * 512, ctypes.c_int]
u32.SwitchToThisWindow.argtypes = [wt.HWND, wt.BOOL]
u32.SetForegroundWindow.argtypes = [wt.HWND]
u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
u32.SendInput.argtypes = [wt.UINT, ctypes.c_void_p, ctypes.c_int]
u32.SendInput.restype = wt.UINT
u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
u32.GetAsyncKeyState.restype = ctypes.c_short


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
    """(base, size) of a module in a process, (0, 0) if it is not loaded yet."""
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32,
                                        pid)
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
        self.handle = k32.OpenProcess(
            PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, self.pid)
        if not self.handle:
            raise RuntimeError(
                f"OpenProcess failed (error {ctypes.get_last_error()}) - "
                "run as admin if CS2 runs as admin")
        self.client, self.client_size = find_module(self.pid, module)
        if not self.client:
            raise RuntimeError(f"{module} not found in pid {self.pid}")
        self.end = self.client + self.client_size
        self.reads = 0
        self.failed = 0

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
            self.failed += 1
            return None
        if got.value != size:
            self.failed += 1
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

    def f32(self, addr: int, default: float = 0.0) -> float:
        raw = self.read(addr, 4)
        return struct.unpack("<f", raw)[0] if raw else default

    def u8(self, addr: int, default: int = 0) -> int:
        raw = self.read(addr, 1)
        return raw[0] if raw else default

    def wstr(self, addr: int, chars: int = 32) -> str:
        raw = self.read(addr, chars * 2)
        if not raw:
            return ""
        try:
            text = raw.decode("utf-16-le", "ignore")
        except Exception:
            return ""
        return text.split("\x00", 1)[0].strip()

    def vec3(self, addr: int, default=(0.0, 0.0, 0.0)):
        raw = self.read(addr, 12)
        return struct.unpack("<3f", raw) if raw else default

    def module_ptr(self, offset: int) -> int:
        return self.u64(self.client + offset)

    def in_module(self, addr: int) -> bool:
        return self.client <= addr < self.end


# ------------------------------------------------------------------- windows

def find_game_window(pid: int) -> int:
    """The widest visible top-level window that belongs to the game.

    Its only use is handing focus back: CS2 hides the hardware cursor only while
    its own window is active, so the moment one of ours takes focus the cursor
    appears, the game stops reading raw mouse, and the aim drags that arrow
    around the desktop."""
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
    best, best_area = 0, 0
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


def foreground_is(pid: int) -> bool:
    hwnd = u32.GetForegroundWindow()
    if not hwnd:
        return False
    owner = wt.DWORD()
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    return owner.value == pid


# --------------------------------------------------------------- the cursor

u32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
u32.GetClientRect.restype = wt.BOOL
u32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
u32.ClientToScreen.restype = wt.BOOL
u32.SetCursorPos.argtypes = [wt.INT, wt.INT]
u32.SetCursorPos.restype = wt.BOOL
u32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
u32.GetCursorPos.restype = wt.BOOL


def cursor_pos():
    """(x, y) of the hardware pointer in screen coordinates, or None.

    Free to ask: `GetCursorPos` posts no messages, so the overlay can check where
    the pointer actually is on every aim tick and only correct it when it has
    drifted. That is the difference between 250 corrections a second and four."""
    pt = wt.POINT()
    if not u32.GetCursorPos(ctypes.byref(pt)):
        return None
    return (int(pt.x), int(pt.y))


def client_centre(hwnd: int):
    """Screen coordinates of the middle of the window's client area."""
    if not hwnd:
        return None
    rect = wt.RECT()
    if not u32.GetClientRect(wt.HWND(hwnd), ctypes.byref(rect)):
        return None
    pt = wt.POINT((rect.right - rect.left) // 2, (rect.bottom - rect.top) // 2)
    if not u32.ClientToScreen(wt.HWND(hwnd), ctypes.byref(pt)):
        return None
    return (int(pt.x), int(pt.y))


CURSOR_MODES = ("lock", "pin", "off")


class CURSORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD),
                ("hCursor", wt.HANDLE), ("ptScreenPos", wt.POINT)]


CURSOR_SHOWING = 0x00000001
u32.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
u32.GetCursorInfo.restype = wt.BOOL
u32.ClipCursor.argtypes = [ctypes.c_void_p]
u32.ClipCursor.restype = wt.BOOL


def cursor_showing() -> bool:
    """Is the hardware pointer actually visible right now?

    CS2 hides it by clearing the cursor, so the flag is the only honest answer
    to "is there an arrow on the screen" - and it decides whether touching the
    pointer would help or only make things worse."""
    info = CURSORINFO()
    info.cbSize = ctypes.sizeof(info)
    if not u32.GetCursorInfo(ctypes.byref(info)):
        return False
    return bool(info.flags & CURSOR_SHOWING)


def clip_cursor(hwnd: int, on: bool) -> bool:
    """Keep the pointer inside the game's client area, or let it go.

    A clip is the difference between "the arrow is visible but sitting still on
    the crosshair" and "the arrow is visible and travelling across your second
    monitor with the aim". Windows releases the clip on its own when another
    window activates, so this is re-asserted, not installed once.

    Releasing needs no window - the process that holds a clip is the process that
    has to give it back, and it has to give it back even after the game closed."""
    if not on:
        return bool(u32.ClipCursor(None))
    if not hwnd:
        return False
    rect = wt.RECT()
    if not u32.GetClientRect(wt.HWND(hwnd), ctypes.byref(rect)):
        return False
    tl = wt.POINT(rect.left, rect.top)
    br = wt.POINT(rect.right, rect.bottom)
    if not (u32.ClientToScreen(wt.HWND(hwnd), ctypes.byref(tl))
            and u32.ClientToScreen(wt.HWND(hwnd), ctypes.byref(br))):
        return False
    clip = wt.RECT(tl.x, tl.y, br.x, br.y)
    return bool(u32.ClipCursor(ctypes.byref(clip)))


class CursorKeeper:
    """Keeps the white arrow off the screen while the aim is moving.

    Four attempts, four lessons, one arrow.

    One: `SetCursorPos` after every correction. 250 a second, and each one posts
    WM_SETCURSOR - which is exactly how a game that cleared its cursor gets the
    arrow back. The thing meant to hide the pointer was repainting it.

    Two: leave it alone while hidden. Better, but it misses the trigger.

    Three: chase the drift. Close - the arrow appears when the pointer leaves the
    window - but chasing is still writing the pointer constantly, and every write
    is a repaint.

    Four, this: don't let it move. `ClipCursor` to a **single pixel** at the
    crosshair while aiming. A clipped pointer cannot travel, so it can never
    leave the client area, so CS2 never decides the mouse was lost, so the arrow
    never appears. The game still turns, because it reads raw input and a
    relative move is delivered before the cursor is clamped.

    Re-asserted four times a second rather than once, because Windows drops a
    clip on every activation. Released automatically when the aim goes quiet, on
    the panel, on exit - a clip outlives the process otherwise - and the game's
    own `ClipCursor` call overrides ours anyway, which is what keeps the buy menu
    usable.

    `mode` is `lock` (clamp to a pixel), `pin` (chase the drift, the fallback if
    a clamped pointer fights something in the game) or `off`."""

    MIN_DRIFT = 6.0        # px from the crosshair before it is put back
    CLIP_EVERY = 0.25      # s between clip re-assertions
    IDLE_AFTER = 1.5       # s without a correction before the clip is released

    def __init__(self):
        self.mode = "lock"
        self.pins = 0
        self.skips = 0
        self.locks = 0
        self.drift = 0.0
        self._last_clip = 0.0
        self._last_tick = 0.0
        self._clipped = False

    def tick(self, hwnd: int) -> bool:
        if not hwnd or self.mode == "off":
            return False
        now = time.monotonic()
        self._last_tick = now
        if now - self._last_clip >= self.CLIP_EVERY:
            self._last_clip = now
            if self.mode == "lock":
                if lock_cursor(hwnd, True):
                    self.locks += 1
                    self._clipped = True
                    return True
            else:
                self._clipped = bool(clip_cursor(hwnd, True))
        # Drift is the fallback path: in `pin` it is the whole mechanism, and in
        # `lock` it catches the case where the clamp was refused.
        centre = client_centre(hwnd)
        pos = cursor_pos()
        if centre is None or pos is None:
            return False
        self.drift = math.hypot(pos[0] - centre[0], pos[1] - centre[1])
        if self.drift < self.MIN_DRIFT:
            self.skips += 1
            return False
        self.pins += 1
        return pin_cursor(hwnd)

    def watch(self) -> None:
        """Release the clip once the aim has stopped touching the pointer.

        A clip belongs to the process that set it and it outlives the bind, the
        panel and a crash. Called from the overlay tick, not the aim thread."""
        if not self._clipped:
            return
        if time.monotonic() - self._last_tick < self.IDLE_AFTER:
            return
        self.release()

    def release(self) -> None:
        self._clipped = False
        clip_cursor(0, False)


def lock_cursor(hwnd: int, on: bool) -> bool:
    """Clamp the pointer to one pixel at the crosshair, or let it go.

    One pixel is enough: the arrow cannot be seen moving because it cannot move,
    and it cannot leave the window, which is the only thing that makes a windowed
    game show its cursor at all. The clamp is the whole trick - chasing a drifting
    pointer always loses, because every correction is another repaint."""
    if not on:
        return bool(u32.ClipCursor(None))
    if not hwnd:
        return False
    centre = client_centre(hwnd)
    if centre is None:
        return False
    one = wt.RECT(centre[0], centre[1], centre[0] + 1, centre[1] + 1)
    return bool(u32.ClipCursor(ctypes.byref(one)))


def pin_cursor(hwnd: int) -> bool:
    """Park the hardware pointer back on the crosshair.

    A relative SendInput move turns the view **and** walks the system cursor: it
    is one input stream, and Windows moves the arrow along with it. CS2 keeps
    that arrow invisible only while it owns the mouse, so the moment anything
    touches focus - the panel, an alt-tab, another overlay activating - the
    pointer is sitting on the desktop and every correction drags it visibly
    across the screen.

    Parking it on the client centre after each move means the worst case is a
    stationary arrow under the crosshair instead of one flying around, and it is
    the same place CS2 re-centres the pointer itself."""
    pos = client_centre(hwnd)
    if pos is None:
        return False
    return bool(u32.SetCursorPos(pos[0], pos[1]))



# --------------------------------------------------------------------- input

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
INPUT_MOUSE = 0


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
    inp = INPUT(type=INPUT_MOUSE, u=INPUT._U(mi=mi))
    u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))


def move_mouse(dx: int, dy: int):
    if dx or dy:
        _send(MOUSEINPUT(dx=int(dx), dy=int(dy), dwFlags=MOUSEEVENTF_MOVE))


def mouse_down():
    _send(MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTDOWN))


def mouse_up():
    _send(MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTUP))


def click(hold_ms: float = 12.0):
    mouse_down()
    time.sleep(hold_ms / 1000.0)
    mouse_up()


def key_down(vk: int) -> bool:
    # GetAsyncKeyState(0) reads the left mouse button on some builds, so a bind
    # of 0 ("none") has to be refused here rather than trusted upstream.
    if vk <= 0:
        return False
    return bool(u32.GetAsyncKeyState(int(vk)) & 0x8000)
