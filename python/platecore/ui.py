"""The two windows: the transparent overlay the ESP draws on, and the settings
panel.

Both are plain tk. ttk is avoided on purpose - its native Windows theme ignores
custom colours, so a themed panel ends up half grey and looks like a 2009
installer.

Three details here are the difference between working and unusable, and all
three were found the hard way:

* **Tk wraps a toplevel.** `winfo_id()` returns the child that paints; the
  wrapper above it owns the extended styles, the layered colour key and the
  incoming `WM_NCHITTEST`. Styles applied to the child fix nothing and can kill
  painting outright.
* **Setting `WS_EX_TRANSPARENT` breaks the colour key**, so the window paints
  nothing at all. Answering `WM_NCHITTEST` with `HTTRANSPARENT` gets the same
  mouse pass-through without touching the layered attributes.
* **A focused overlay shows the mouse cursor.** CS2 hides the hardware cursor
  only while its own window is active, so one activating window means the game
  stops reading raw mouse and every aim correction drags a visible arrow across
  the desktop.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import time

from . import __version__
from .proc import (GWLP_WNDPROC, HTTRANSPARENT, WM_NCHITTEST, WNDPROC,
                   _WND_HOOKS, key_down, u32)

UI = {
    "bg": "#0d0f13",
    "head": "#0a0b0e",
    "head2": "#171b22",
    "nav": "#0a0b0e",
    "navhi": "#161a22",
    "panel": "#14171d",
    "panel2": "#1b1f27",
    "line": "#23282f",
    "line2": "#39404d",
    "off": "#2c333f",
    "off2": "#3b4453",
    "row": "#191d24",
    "text": "#e8ecf2",
    "dim": "#6f7787",
    "accent": "#7c6cff",
    "accent2": "#a3acff",
    "warn": "#ff5a6e",
    "font": ("Segoe UI", 9),
    "small": ("Segoe UI", 9),
    "tiny": ("Segoe UI", 8),
    "mono": ("Consolas", 9),
    "mono_s": ("Consolas", 8),
    "title": ("Segoe UI Semibold", 15),
    "brand": ("Segoe UI Semibold", 15),
    "caps": ("Segoe UI Semibold", 8),
    "navfont": ("Segoe UI", 9),
    "navon": ("Segoe UI Semibold", 9),
    "headfont": ("Segoe UI Semibold", 13),
    "mono_l": ("Consolas", 15, "bold"),
}


_FONTS_APPLIED = False


def _family(tk, *names):
    """The first of `names` this machine actually has installed."""
    try:
        import tkinter.font as tkfont
        have = {name.lower() for name in tkfont.families(tk)}
    except Exception:
        return names[-1]
    for name in names:
        if name.lower() in have:
            return name
    return names[-1]


def apply_fonts(tk):
    """Swap in the cleanest family the machine has, once per process.

    Segoe UI Variable is the Windows 11 display face and is noticeably crisper
    than the older Segoe UI at 8-9 px, which is where this panel lives; Cascadia
    Mono is the modern terminal face and gives the readout even column widths.
    Every name has a fallback that ships with every Windows since 7, so this
    cannot produce a missing-font panel.
    """
    global _FONTS_APPLIED
    if _FONTS_APPLIED:
        return
    text = _family(tk, "Segoe UI Variable Text", "Segoe UI", "Tahoma")
    head = _family(tk, "Segoe UI Variable Display", "Bahnschrift SemiBold",
                   "Segoe UI Semibold", "Segoe UI", "Tahoma")
    light = _family(tk, "Segoe UI Variable Display", "Bahnschrift Light",
                    head, "Segoe UI", "Tahoma")
    mono = _family(tk, "Cascadia Mono", "Cascadia Code", "Consolas",
                   "Courier New")
    UI.update({
        "font": (text, 8),
        "small": (text, 8),
        "tiny": (text, 7),
        "navfont": (text, 8),
        "navon": (head, 8, "bold"),
        "caps": (head, 7, "bold"),
        "title": (head, 12),
        "brand": (head, 13),
        "headfont": (head, 11),
        "sub": (light, 8),
        "mono": (mono, 8),
        "mono_s": (mono, 7),
        "mono_l": (mono, 12, "bold"),
    })
    _FONTS_APPLIED = True


def mix(colour_a, colour_b, t):
    """Blend two `#rrggbb` strings. Tk has no gradients, so a header is a stack
    of one-pixel lines between these - cheap, and the only way a plain-tk window
    gets depth without a background image."""
    t = max(0.0, min(1.0, t))
    a = colour_a.lstrip("#")
    b = colour_b.lstrip("#")
    parts = []
    for i in (0, 2, 4):
        lo = int(a[i:i + 2], 16)
        hi = int(b[i:i + 2], 16)
        parts.append(int(round(lo + (hi - lo) * t)))
    return "#%02x%02x%02x" % tuple(parts)

BRAND = "ELYYYKKK"

VK_F1, VK_F2, VK_X, VK_ESC = 0x70, 0x71, 0x58, 0x1B

KEY_NAMES = {
    0x01: "LMB", 0x02: "RMB", 0x04: "MMB", 0x05: "M4", 0x06: "M5",
    0x09: "TAB", 0x0D: "ENTER", 0x10: "SHIFT", 0x11: "CTRL", 0x12: "ALT",
    0x14: "CAPS", 0x1B: "ESC", 0x20: "SPACE", 0x25: "LEFT", 0x26: "UP",
    0x27: "RIGHT", 0x28: "DOWN", 0xA0: "LSHIFT", 0xA2: "LCTRL", 0xA4: "LALT",
}


def key_name(vk: int) -> str:
    if vk <= 0:
        return "none"
    if vk in KEY_NAMES:
        return KEY_NAMES[vk]
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return f"NUM{vk - 0x60}"
    if 0x70 <= vk <= 0x7B:
        return f"F{vk - 0x6F}"
    return f"0x{vk:02X}"


MOUSE_KEYS = (0x01, 0x02, 0x04, 0x05, 0x06)      # L, R, M, X1, X2
RESERVED_KEYS = {VK_F1, VK_F2, VK_X, VK_ESC, 0x00}


def scan_order():
    """Virtual keys in the order a fresh press should win.

    Mouse first, then the keys a person is most likely to reach for. Without an
    order, a capture scan that walks 0x01 upward hands the bind to whichever
    button happens to be lowest - which is the left mouse button, always.

    Reserved keys are filtered at the end rather than at each range, because the
    ranges themselves contain them: X is 0x58 and lives inside the letters, F1
    and F2 are 0x70 and 0x71 inside the function keys."""
    wanted = list(MOUSE_KEYS)
    wanted += list(range(0x30, 0x3A))          # digits
    wanted += list(range(0x41, 0x5B))          # letters
    wanted += list(range(0x60, 0x6A))          # numpad
    wanted += list(range(0x70, 0x7C))          # F1-F12
    wanted += list(range(0x08, 0xFE))          # everything else
    order, seen = [], set()
    for vk in wanted:
        if vk in RESERVED_KEYS or vk in seen:
            continue
        seen.add(vk)
        order.append(vk)
    return order


def top_hwnd(widget) -> int:
    """The real top-level handle for a Tk widget - the wrapper, not the child."""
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


def round_window(widget, radius: int = 16) -> bool:
    """Cut the toplevel's own corners, the way a modern window is framed.

    A tk toplevel is a rectangle; the rounded shape is the window *region*, not
    paint, so the desktop behind it shows through instead of a light square.
    Windows takes ownership of the region, so it is never deleted here.
    """
    try:
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        hwnd = wt.HWND(top_hwnd(widget))
        u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
        u32.GetWindowRect.restype = wt.BOOL
        rect = wt.RECT()
        if not u32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 2 or h <= 2:
            return False
        gdi.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
        gdi.CreateRoundRectRgn.restype = wt.HRGN
        rgn = gdi.CreateRoundRectRgn(0, 0, w + 1, h + 1,
                                     radius * 2, radius * 2)
        if not rgn:
            return False
        u32.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
        u32.SetWindowRgn.restype = ctypes.c_int
        return bool(u32.SetWindowRgn(hwnd, rgn, True))
    except Exception:
        return False


# ------------------------------------------------------------------- overlay

class Overlay:
    """Transparent, click-through, always-on-top canvas the size of the screen."""

    def __init__(self, tk):
        self.tk = tk
        self.root = tk.Tk()
        apply_fonts(tk)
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
        self.canvas = tk.Canvas(self.root, bg=self.bg, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.no_activate()
        self.click_through()

    # -- window plumbing --------------------------------------------------

    def _top_hwnd(self) -> int:
        self.root.update_idletasks()
        return top_hwnd(self.root)

    def no_activate(self):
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
        if not self.key_intact():
            try:
                self.root.attributes("-transparentcolor", "")
                self.root.attributes("-transparentcolor", self.bg)
            except Exception:
                pass
            self.root.update_idletasks()

    def key_intact(self) -> bool:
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
                                              ctypes.byref(alpha),
                                              ctypes.byref(flags)):
            return False
        # COLORREF order is 0x00BBGGRR, not RGB - compare like for like.
        want = ((int(self.bg[5:7], 16) << 16) | (int(self.bg[3:5], 16) << 8)
                | int(self.bg[1:3], 16))
        return key.value == want

    def click_through(self):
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
        _WND_HOOKS.append(proc)      # the callback must outlive this call

    # -- primitives -------------------------------------------------------

    def clear(self):
        self.canvas.delete("all")

    def line(self, x0, y0, x1, y1, colour, width=1, dash=None):
        self.canvas.create_line(x0, y0, x1, y1, fill=colour, width=width,
                                dash=dash, capstyle="butt")

    def rect(self, x0, y0, x1, y1, colour, width=1, dash=None):
        self.canvas.create_rectangle(x0, y0, x1, y1, outline=colour,
                                     width=width, dash=dash)

    def dashed(self, x0, y0, x1, y1, colour):
        self.canvas.create_rectangle(x0, y0, x1, y1, outline=colour, width=1,
                                     dash=(3, 4))

    def fill(self, x0, y0, x1, y1, colour, stipple="gray50"):
        if x1 - x0 < 0.5 or y1 - y0 < 0.5:
            return
        self.canvas.create_rectangle(x0, y0, x1, y1, fill=colour, outline="",
                                     stipple=stipple)

    def solid(self, x0, y0, x1, y1, colour):
        """An opaque rectangle: name plates need a background that reads over
        any wall, which the stippled fill does not give."""
        if x1 - x0 < 0.5 or y1 - y0 < 0.5:
            return
        self.canvas.create_rectangle(x0, y0, x1, y1, fill=colour, outline="")

    def oval(self, x0, y0, x1, y1, outline="", width=1, fill="", dash=None):
        self.canvas.create_oval(x0, y0, x1, y1, outline=outline, width=width,
                                fill=fill, dash=dash)

    def poly(self, points, fill):
        flat = []
        for p in points:
            flat.extend(p)
        self.canvas.create_polygon(flat, fill=fill, outline="")

    def text(self, x, y, s, colour, anchor="w", shadow=True, size=None):
        font = (UI["mono"][0], size) if size else UI["mono_s"]
        if shadow:
            self.canvas.create_text(x + 1, y + 1, text=s, fill="#05060a",
                                    anchor=anchor, font=font)
        self.canvas.create_text(x, y, text=s, fill=colour, anchor=anchor,
                                font=font)


# -------------------------------------------------------------------- slider

class Slider:
    """A canvas slider.

    `tk.Scale` cannot be themed: its thumb is drawn in the widget's background
    colour, so on a dark panel the knob is invisible and there is nothing to
    grab. Four canvas items cost less than fighting that."""

    PAD = 7

    def __init__(self, tk, parent, lo, hi, step, value, on_change):
        self.tk = tk
        self.lo, self.hi = float(lo), float(hi)
        self.step = step if step else 1e-9
        self.on_change = on_change
        self.value = float(value)
        self.dragging = False
        self.canvas = tk.Canvas(parent, height=15, bg=UI["panel"],
                                highlightthickness=0, bd=0, cursor="hand2")
        self.canvas.pack(fill="x")
        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<Button-1>", self._down)
        self.canvas.bind("<B1-Motion>", self._move)
        self.canvas.bind("<ButtonRelease-1>", self._up)
        self.redraw()

    def _range(self):
        width = self.canvas.winfo_width() or 1
        return self.PAD, max(self.PAD + 1, width - self.PAD)

    def redraw(self):
        c = self.canvas
        c.delete("all")
        height = self.canvas.winfo_height() or 18
        x0, x1 = self._range()
        y = height // 2
        span = self.hi - self.lo
        frac = 0.0 if span <= 0 else (self.value - self.lo) / span
        frac = max(0.0, min(1.0, frac))
        knob = x0 + frac * (x1 - x0)
        round_rect(c, x0, y - 2, x1, y + 2, 2, fill=UI["off"], outline="")
        if knob > x0 + 1:
            round_rect(c, x0, y - 2, knob, y + 2, 2, fill=UI["accent"],
                       outline="")
        r = 4.0 if not self.dragging else 5.0
        c.create_oval(knob - r, y - r, knob + r, y + r,
                      fill="#f4f7ff", outline="")

    def _from_event(self, event):
        x0, x1 = self._range()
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


# ---------------------------------------------------------------------- menu

ENUMS = {
    "box_style": ["full", "corners", "both"],
    "vis_mode": ["all", "fade", "seen only"],
    "aim_bone": ["head", "neck", "chest", "pelvis"],
    "radar_corner": ["top-left", "top-right", "bottom-left", "bottom-right"],
    "snapline_from": ["bottom", "crosshair"],
}

SLIDERS = {
    "max_dist_m": (0, 300, 5, "{:.0f} m"),    "ghost_ms": (0, 8000, 100, "{:.0f} ms"),
    "fov_override": (0, 140, 1, "{:.0f} deg"),
    "esp_smooth": (0, 1, 0.05, "{:.2f}"),
    "radar_size": (100, 380, 10, "{:.0f} px"),
    "radar_zoom": (0.4, 4.0, 0.1, "{:.1f} px/m"),
    "aim_fov_px": (20, 900, 10, "{:.0f} px"),
    "aim_smooth": (1, 6, 0.1, "{:.1f}"),
    "aim_settle_px": (0, 8, 0.1, "{:.1f} px"),
    "aim_max_step": (5, 400, 5, "{:.0f}"),
    "aim_human": (0, 1, 0.05, "{:.2f}"),
    "aim_lead_ms": (0, 120, 5, "{:.0f} ms"),
    "sens": (0.1, 6, 0.05, "{:.2f}"),
    "m_yaw": (0.005, 0.05, 0.001, "{:.3f}"),
    "trigger_px": (1, 40, 1, "{:.0f} px"),
    "trigger_delay_ms": (0, 500, 5, "{:.0f} ms"),
    "trigger_burst": (0, 8, 1, "{:.0f}"),
}

NOTES = {
    "max_dist_m": "0 draws every distance.",
    "ghost_ms": "faint box on the last known spot of a body the server stopped\nsending. 0 turns it off.",
    "vis_mode": "all ignores visibility. fade dims unseen bodies, seen only\nhides them - both need the spotted offset.",
    "radar_zoom": "pixels per metre on the radar.",
    "aim_fov_px": "how far off the crosshair a body can be and still be taken.",
    "aim_smooth": "1 locks. higher divides every correction.",
    "aim_settle_px": "stop correcting inside this error.",
    "aim_max_step": "ceiling on one correction, in mouse counts.",
    "aim_human": "hold back a random fraction of each correction.",
    "aim_lead_ms": "0 aims at the model. raise it if shots land behind strafing\nplayers.",
    "aim_bone": "which bone the solver goes for. falls back down the chain when\nthe skeleton is partial.",
    "trigger_burst": "0 is a plain held trigger. above 0 fires that many clicks\nper press.",
    "sens": "the real ratio is measured at runtime, so these only seed it.",
    "dist_fade": "dims a box as it approaches the max distance instead of\npopping it off at the line.",
    "flags": "short tags above the name: S scoped, DF defusing, K defuser,\nH helmet, F flashed. each needs its offset in offsets.cfg.",
    "ammo": "rounds in the magazine, read from the active weapon. needs\nm_iClip1 in offsets.cfg.",
    "spectators": "names of players currently watching you. needs\nm_hObserverTarget or m_hObserverPawn.",
    "radar_bomb": "marks the planted C4 on the radar when one is down.",
    "radar_cone": "draws the live view wedge on the radar.",
    "snaplines": "a line from the screen edge to each body's feet.",
    "name_bg": "a solid plate behind each name so it reads over bright walls.",
    "skeleton_health": "tint the skeleton by health instead of one colour.",
}


def round_rect(canvas, x0, y0, x1, y1, r, **kw):
    """A rounded rectangle on a Tk canvas.

    Tk has no rounded shape, so this is the usual trick: a polygon through the
    eight edge points, smoothed. `r` is clamped so a short pill does not fold in
    on itself."""
    r = max(0, min(r, (x1 - x0) * 0.5, (y1 - y0) * 0.5))
    points = (x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r,
              x1, y1 - r, x1, y1, x1 - r, y1,
              x0 + r, y1, x0, y1, x0, y1 - r,
              x0, y0 + r, x0, y0)
    return canvas.create_polygon(points, smooth=True, **kw)


class Card:
    """A rounded card that sizes itself to its contents.

    Tk cannot round a frame, so the card *is* a canvas: a rounded rectangle
    drawn edge to edge, with the content frame placed inside it by the radius.
    The inset is what makes the corners work - content never reaches them, so
    nothing square paints over the arc. It also gives every card the padding a
    modern panel wants anyway, so the constraint costs nothing.
    """

    PAD = 9

    def __init__(self, tk, parent, bg, radius=8):
        self.tk = tk
        self.bg = bg
        self.radius = radius
        self.outer = tk.Frame(parent, bg=bg)
        self.canvas = tk.Canvas(self.outer, bg=bg, highlightthickness=0, bd=0,
                                width=1, height=1)
        self.canvas.pack(fill="x")
        self.inner = tk.Frame(self.canvas, bg=UI["panel"])
        self.win = self.canvas.create_window(self.PAD, self.PAD,
                                             window=self.inner, anchor="nw")
        self._height = 0
        self.inner.bind("<Configure>", lambda _e: self._fit())
        self.canvas.bind("<Configure>", lambda _e: self._fit())

    def _fit(self):
        want = self.inner.winfo_reqheight() + self.PAD * 2
        width = self.canvas.winfo_width() or 1
        if want != self._height:
            self._height = want
            self.canvas.configure(height=want)
        self.canvas.itemconfigure(self.win, width=max(1, width - self.PAD * 2))
        self.canvas.delete("card")
        round_rect(self.canvas, 1, 1, width - 1, want - 1, self.radius,
                   fill=UI["panel"], outline=UI["line"], width=1,
                   tags="card")
        self.canvas.tag_lower("card")


class Switch:
    """An on/off switch drawn as a stadium with a knob.

    The word "on" in a coloured label is accurate and looks like a config file. A
    switch is the same information in the shape people already read as state, and
    the knob position says it before the colour does."""

    W, H = 32, 17

    def __init__(self, tk, parent, value, on_change, bg):
        self.value = bool(value)
        self.on_change = on_change
        self.bg = bg
        self.c = tk.Canvas(parent, width=self.W, height=self.H, bg=bg,
                           highlightthickness=0, bd=0, cursor="hand2")
        self._hover = False
        self.c.bind("<Button-1>", self._click)
        self.c.bind("<Enter>", lambda _e: self._set_hover(True))
        self.c.bind("<Leave>", lambda _e: self._set_hover(False))
        self.paint()

    def _set_hover(self, on):
        self._hover = on
        self.paint()

    def _click(self, _event=None):
        self.value = not self.value
        self.paint()
        self.on_change(self.value)

    def set_value(self, value):
        if bool(value) != self.value:
            self.value = bool(value)
            self.paint()

    def paint(self):
        c = self.c
        c.delete("all")
        height = self.H
        if self.value:
            track = UI["accent2"] if self._hover else UI["accent"]
        else:
            track = UI["off2"] if self._hover else UI["off"]
        # A stadium with a knob: the knob is the light circle, and where it sits
        # says the state before the colour does. Drawn on the canvas rather than
        # composed from frames because a frame stack cannot be elliptical.
        round_rect(c, 1, 3, self.W - 1, height - 3, (height - 6) // 2,
                   fill=track, outline="")
        r = 6
        cy = height // 2
        cx = (self.W - 2 - r - 2) if self.value else (2 + r + 2)
        c.create_oval(cx - r + 1, cy - r + 1, cx + r - 1, cy + r - 1,
                      fill="#f4f7ff", outline="")


class Chip:
    """A rounded label that behaves like a button: enums, binds, status values.

    Sized to its text, recoloured on hover, and it answers `cget`/`config` for
    `text` and `fg` so the sync loop can keep treating it like the label it
    replaced."""

    H = 18

    def __init__(self, tk, parent, text, on_click=None, bg=None, fg=None,
                 chevron=False):
        self.tk = tk
        self.text = text
        self.fg = fg or UI["accent2"]
        self.bg = bg or UI["bg"]
        self.on_click = on_click
        self.chevron = chevron
        self._hover = False
        self._active = False
        self.c = tk.Canvas(parent, height=self.H, bg=self.bg,
                           highlightthickness=0, bd=0,
                           cursor="hand2" if on_click else "")
        if on_click is not None:
            self.c.bind("<Button-1>", lambda _e: on_click())
            self.c.bind("<Enter>", lambda _e: self._set_hover(True))
            self.c.bind("<Leave>", lambda _e: self._set_hover(False))
        self.paint()

    def set_active(self, on: bool):
        self._active = bool(on)
        self.paint()

    # label compatibility, so sync() did not have to be rewritten
    def cget(self, key):
        if key == "text":
            return self.text
        if key == "fg":
            return self.fg
        return ""

    def config(self, **kw):
        if "text" in kw and kw["text"] != self.text:
            self.text = kw["text"]
            self.paint()
        if "fg" in kw and kw["fg"] != self.fg:
            self.fg = kw["fg"]
            self.paint()

    def _set_hover(self, on):
        self._hover = on
        self.paint()

    def _measure(self):
        try:
            font = self.tk.font.Font(font=UI["small"])
            base = font.measure(self.text) + 18
        except Exception:
            base = 7 * len(self.text) + 18
        return base + (12 if self.chevron else 0)

    def paint(self):
        c = self.c
        width = max(28, self._measure())
        c.configure(width=width)
        c.delete("all")
        if self._active:
            fill, edge, ink = UI["accent"], "", "#06120c"
        else:
            fill = UI["panel2"] if self._hover else UI["panel"]
            edge = UI["accent2"] if self._hover else UI["line"]
            ink = self.fg
        round_rect(c, 0, 1, width - 1, self.H - 1, (self.H - 2) // 2,
                   fill=fill, outline=edge)
        mid = self.H // 2
        if self.chevron:
            c.create_text((width - 10) // 2, mid, text=self.text, fill=ink,
                          font=UI["small"])
            x = width - 17
            c.create_line(x, mid - 2, x + 3, mid + 1, x + 6, mid - 2,
                          fill=ink, width=1, capstyle="round",
                          joinstyle="round")
        else:
            c.create_text(width // 2, mid, text=self.text, fill=ink,
                          font=UI["small"])


class NavItem:
    """One entry in the side rail: a glyph, a label, and a bar that lights up.

    A rail beats a row of seven tabs because it does not compete with the
    switches below it - navigation lives on one axis, controls on the other, so
    the eye never has to work out which pills are clickable and which are state.
    """

    HEIGHT = 26

    def __init__(self, tk, parent, glyph, text, on_click, width):
        self.tk = tk
        self.hold = tk.Frame(parent, bg=UI["nav"], width=width,
                             height=self.HEIGHT)
        self.hold.pack_propagate(False)
        self.bar = tk.Frame(self.hold, bg=UI["nav"], width=2)
        self.bar.pack(side="left", fill="y")
        self.glyph = tk.Label(self.hold, text=glyph, bg=UI["nav"],
                              fg=UI["dim"], font=UI["small"], width=2)
        self.glyph.pack(side="left", padx=(6, 0))
        self.lbl = tk.Label(self.hold, text=text, bg=UI["nav"], fg=UI["dim"],
                            font=UI["navfont"], anchor="w")
        self.lbl.pack(side="left", fill="x", expand=True, padx=(5, 4))
        for widget in (self.hold, self.bar, self.glyph, self.lbl):
            widget.bind("<Button-1>", lambda _e: on_click())
        for widget in (self.hold, self.glyph, self.lbl):
            widget.bind("<Enter>", lambda _e: self._hover(True))
            widget.bind("<Leave>", lambda _e: self._hover(False))
            widget.configure(cursor="hand2")
        self.active = False
        self._over = False
        self.paint()

    def _hover(self, on):
        self._over = on
        self.paint()

    def set_active(self, on):
        self.active = bool(on)
        self.paint()

    def paint(self):
        back = UI["navhi"] if (self.active or self._over) else UI["nav"]
        self.hold.configure(bg=back)
        self.glyph.configure(bg=back,
                             fg=UI["accent"] if self.active else UI["dim"])
        self.lbl.configure(bg=back,
                           fg=UI["text"] if self.active else UI["dim"],
                           font=UI["navon"] if self.active
                           else UI["navfont"])
        self.bar.configure(bg=UI["accent"] if self.active else back)


class ScrollPage:
    """A page that scrolls when it does not fit.

    Tk has no scrollable frame, so this is the standard trick - a canvas with a
    frame inside it - plus the three details that make it behave: the inner frame
    reports its height, the canvas stretches the inner frame to its own width so
    rows fill the panel instead of hugging the left edge, and the scrollbar hides
    itself when the content already fits, because a bar that never moves is how a
    panel looks unfinished.

    The bar is a canvas, not `ttk.Scrollbar`: the native one is the grey Windows
    scrollbar and it cannot be recoloured, which is exactly the "2009 installer"
    look this file exists to avoid.
    """

    BAR = 8

    def __init__(self, tk, parent, bg):
        self.tk = tk
        self._over = False
        self.outer = tk.Frame(parent, bg=bg)
        self.canvas = tk.Canvas(self.outer, bg=bg, highlightthickness=0, bd=0,
                                yscrollincrement=12)
        self.bar = tk.Canvas(self.outer, width=self.BAR, bg=bg,
                             highlightthickness=0, bd=0)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.win = self.canvas.create_window((0, 0), window=self.inner,
                                             anchor="nw")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.bar.pack(side="right", fill="y", padx=(1, 2), pady=4)
        self.inner.bind("<Configure>", lambda _e: self._content())
        self.canvas.bind("<Configure>", lambda _e: self._width())
        self.bar.bind("<Button-1>", self._jump)
        self.bar.bind("<B1-Motion>", self._jump)
        self.bar.bind("<Enter>", lambda _e: self._hover(True))
        self.bar.bind("<Leave>", lambda _e: self._hover(False))

    def _hover(self, on):
        self._over = on
        self._paint()

    def _content(self):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._paint()

    def _width(self):
        self.canvas.itemconfigure(self.win, width=self.canvas.winfo_width())
        self._paint()

    def _span(self):
        try:
            top, bottom = self.canvas.yview()
        except Exception:
            return 0.0, 1.0
        return top, bottom

    def _paint(self):
        self.bar.delete("all")
        top, bottom = self._span()
        if bottom - top >= 0.999:
            return                       # everything fits; no bar to show
        height = self.bar.winfo_height() or 1
        y0 = int(top * height)
        y1 = max(y0 + 24, int(bottom * height))
        inset = 2
        round_rect(self.bar, inset, y0 + 1, self.BAR - inset,
                   min(height - 1, y1) - 1, (self.BAR - 2 * inset) // 2,
                   fill=UI["accent2"] if self._over else UI["line2"],
                   outline="")

    def _jump(self, event):
        height = self.bar.winfo_height() or 1
        top, bottom = self._span()
        self.canvas.yview_moveto(max(0.0, min(1.0,
                                             event.y / height - (bottom - top) * 0.5)))
        self._paint()

    def wheel(self, delta: int):
        if abs(delta) < 1:
            return
        self.canvas.yview_scroll(-3 if delta > 0 else 3, "units")
        self._paint()
        return "break"


class Menu:
    """The panel: dark rail on the left, cards on the right, plain tk."""

    TABS = (("esp", "ESP"), ("radar", "RADAR"), ("aim", "AIM"),
            ("trig", "TRIGGER"), ("col", "COLOURS"), ("misc", "MISC"),
            ("status", "STATUS"))

    # Geometric glyphs only - every one of these exists in Segoe UI, so the rail
    # renders the same on a machine with no icon font installed.
    GLYPHS = {"esp": "◆", "radar": "▲", "aim": "◎", "trig": "⌖",
              "col": "◈", "misc": "≡", "status": "▤"}

    RAIL = 104

    def __init__(self, tk, cfg, aim, game):
        apply_fonts(tk)
        self.tk = tk
        self.cfg = cfg
        self.aim = aim
        self.game = game
        self.vars = {}
        self.sliders = {}
        self.bind_labels = {}
        self.enum_labels = {}
        self.colour_labels = {}
        self.pages = {}
        self.tabs = {}
        self.current = "esp"
        self.capture = None
        self.visible = False
        self.on_hide = None
        self.on_exit = None
        self.renderer = None
        self._last_status = 0.0
        self._head_fps = None

        self.win = tk.Toplevel()
        self.win.title(BRAND)
        self.win.attributes("-topmost", True)
        self.win.geometry("594x406+28+28")
        self.win.minsize(470, 330)
        self.win.configure(bg=UI["bg"])
        self.win.withdraw()
        self.win.protocol("WM_DELETE_WINDOW", self.toggle)
        self.win.update_idletasks()
        # No OS caption: the header is the title bar. That is what lets the
        # panel have four rounded corners instead of a rectangle with a strip of
        # system grey bolted to the top.
        self.win.overrideredirect(True)
        self._drag = None
        self._round_to = 0
        self.win.bind("<Configure>", self._round_win, add="+")

        self._header()
        self._footer()
        self.shell = tk.Frame(self.win, bg=UI["bg"])
        self.shell.pack(fill="both", expand=True)
        self._rail()
        self.body = tk.Frame(self.shell, bg=UI["bg"])
        self.body.pack(side="left", fill="both", expand=True)

        self.win.bind("<MouseWheel>", self._wheel)
        self.win.bind("<Prior>", lambda _e: self._key_scroll(-5))
        self.win.bind("<Next>", lambda _e: self._key_scroll(5))
        self.win.bind("<Home>", lambda _e: self._key_scroll(-1000))
        self.win.bind("<End>", lambda _e: self._key_scroll(1000))

        self._page_esp()
        self._page_radar()
        self._page_aim()
        self._page_trig()
        self._page_col()
        self._page_misc()
        self._page_status()
        self.show("esp")
        # The cards have no width until the toplevel is laid out, so the notes
        # get their real wrap length here rather than at the moment they are
        # built. Both paths are needed: this one for the first frame, the
        # <Configure> binding for every resize after it.
        self.body.bind("<Configure>", lambda _e: self._rewrap_all(), add="+")
        self.win.after(60, self._rewrap_all)

    def _rewrap_all(self):
        for key, labels in list(getattr(self, "_wraps", {}).items()):
            for lbl in labels:
                width = lbl.master.winfo_width()
                if width > 40:
                    self._rewrap(key, width)
                    break

    def _round_win(self, _event=None):
        """Re-cut the corners when the panel changes size, and only then."""
        size = (self.win.winfo_width(), self.win.winfo_height())
        if size == self._round_to or size[0] <= 2:
            return
        self._round_to = size
        round_window(self.win, 9)

    def _drag_start(self, event):
        self._drag = (event.x_root, event.y_root,
                      self.win.winfo_x(), self.win.winfo_y())

    def _drag_move(self, event):
        if not self._drag:
            return
        x0, y0, wx, wy = self._drag
        self.win.geometry(f"+{wx + event.x_root - x0}+{wy + event.y_root - y0}")

    # -- chrome -----------------------------------------------------------

    def _header(self):
        """A canvas, because a gradient is the only depth a plain-tk window can
        get: sixty-four one-pixel lines, drawn once, cheap enough to redraw on
        every resize."""
        self.head = self.tk.Canvas(self.win, height=48, bg=UI["head2"],
                                   highlightthickness=0, bd=0)
        self.head.pack(fill="x")
        self.head.bind("<Configure>", lambda _e: self._paint_head())
        # The header is the title bar now, so it has to move the window.
        self.head.bind("<Button-1>", self._drag_start)
        self.head.bind("<B1-Motion>", self._drag_move)

    def _paint_head(self):
        c = self.head
        c.delete("all")
        width = c.winfo_width() or 1
        height = 48
        top = "#1e2431"
        for y in range(height):
            c.create_line(0, y, width, y, fill=mix(top, UI["head"],
                                                   y / (height - 1)))
        c.create_line(0, height - 1, width, height - 1, fill=UI["line"])
        c.create_line(0, height - 2, 86, height - 2, fill=UI["accent"],
                      width=2)
        c.create_text(13, 21, text=BRAND, anchor="w", fill=UI["text"],
                      font=UI["brand"])
        c.create_text(14, 37, text="cs2 external · read only", anchor="w",
                      fill=UI["dim"], font=UI["sub"])
        c.create_text(width - 30, 21, text="F1 open · x close · F2 exit",
                      anchor="e", fill=UI["dim"], font=UI["tiny"])
        self._head_fps = c.create_text(width - 30, 37, text="", anchor="e",
                                       fill=UI["accent2"], font=UI["mono_s"])
        close = c.create_text(width - 12, 20, text="×", anchor="e",
                              fill=UI["dim"], font=(UI["brand"][0], 12))
        c.tag_bind(close, "<Button-1>", lambda _e: self.toggle())
        c.tag_bind(close, "<Enter>",
                   lambda _e: c.itemconfigure(close, fill=UI["text"]))
        c.tag_bind(close, "<Leave>",
                   lambda _e: c.itemconfigure(close, fill=UI["dim"]))

    def _rail(self):
        rail = self.tk.Frame(self.shell, bg=UI["nav"], width=self.RAIL)
        rail.pack(side="left", fill="y")
        rail.pack_propagate(False)
        self.tk.Label(rail, text="PANEL", bg=UI["nav"], fg=UI["dim"],
                      font=UI["caps"], anchor="w").pack(fill="x", padx=14,
                                                        pady=(10, 4))
        for key, title in self.TABS:
            item = NavItem(self.tk, rail, self.GLYPHS.get(key, "·"), title,
                           lambda k=key: self.show(k), self.RAIL)
            item.hold.pack(fill="x")
            self.tabs[key] = item
        self.tk.Frame(rail, bg=UI["line"], height=1).pack(
            fill="x", padx=12, pady=(10, 0), side="bottom")
        self.tk.Label(rail, text=f"v{__version__}", bg=UI["nav"], fg=UI["dim"],
                      font=UI["tiny"], anchor="w").pack(
            fill="x", padx=14, pady=(6, 10), side="bottom")

    def _footer(self):
        self.tk.Frame(self.win, bg=UI["line"], height=1).pack(
            fill="x", side="bottom")
        foot = self.tk.Frame(self.win, bg=UI["head"])
        foot.pack(fill="x", side="bottom")
        inner = self.tk.Frame(foot, bg=UI["head"])
        inner.pack(fill="x", padx=12, pady=7)
        self.tk.Label(inner, text="saved on F2 or exit", bg=UI["head"],
                      fg=UI["dim"], font=UI["tiny"]).pack(side="left")
        Chip(self.tk, inner, "exit", self._exit, bg=UI["head"],
             fg=UI["dim"]).c.pack(side="right")
        Chip(self.tk, inner, "defaults", self.reset, bg=UI["head"],
             fg=UI["text"]).c.pack(side="right", padx=5)
        save = Chip(self.tk, inner, "save", self._save, bg=UI["head"],
                    fg=UI["text"])
        save.set_active(True)
        save.c.pack(side="right")

    # -- plumbing ---------------------------------------------------------

    def _page(self, key, columns=2):
        page = ScrollPage(self.tk, self.body, UI["bg"])
        self.pages[key] = page
        self.tk.Frame(page.inner, bg=UI["bg"], height=4).pack(fill="x")
        wrap = self.tk.Frame(page.inner, bg=UI["bg"])
        wrap.pack(fill="x", padx=6)
        cols = []
        for i in range(columns):
            col = self.tk.Frame(wrap, bg=UI["bg"])
            col.grid(row=0, column=i, sticky="new",
                     padx=(0 if i == 0 else 5, 0))
            wrap.columnconfigure(i, weight=1, uniform="cardcol")
            cols.append(col)
        self._cols = tuple(cols)
        self._col_i = 0
        self._wrap = wrap
        if not hasattr(self, "_wraps"):
            # One registry for the whole panel: a per-page reset drops the pages
            # built earlier, and their notes then never re-wrap.
            self._wraps = {}
        self._card = page.inner
        return page.inner

    def _wheel(self, event):
        page = self.pages.get(self.current)
        if page is not None:
            return page.wheel(getattr(event, "delta", 0))
        return None

    def _key_scroll(self, units):
        """PageUp / PageDown / Home / End, for a panel used with no free hand."""
        page = self.pages.get(self.current)
        if page is not None:
            page.canvas.yview_scroll(units, "units")
            page._paint()
        return "break"

    def show(self, key):
        for k, page in self.pages.items():
            if k == key:
                page.outer.pack(fill="both", expand=True)
            else:
                page.outer.pack_forget()
        for k, tab in self.tabs.items():
            tab.set_active(k == key)
        self.current = key

    def _section(self, parent, text):
        """Open a card. Every row until the next `_section` lives inside it.

        Cards alternate between the page's columns, which is what makes a
        landscape window worth being wide: two settings groups side by side
        instead of one column stretched across 600 pixels."""
        if len(self._cols) > 1:
            # Balance by what is actually laid out, not by a counter: cards are
            # sized by their rows, so alternating leaves a tall silent gap at the
            # bottom of whichever column drew the short straw.
            self._cols[0].update_idletasks()
            heights = [c.winfo_reqheight() for c in self._cols]
            self._col_i = heights.index(min(heights))
        host = self._cols[self._col_i]
        self._col_i += 1
        card = Card(self.tk, host, UI["bg"])
        card.outer.pack(fill="x", pady=(0, 5))
        body = card.inner
        head = self.tk.Frame(body, bg=UI["panel"])
        head.pack(fill="x")
        self.tk.Label(head, text=text.upper(), bg=UI["panel"], fg=UI["dim"],
                      font=UI["caps"]).pack(side="left")
        self.tk.Frame(body, bg=UI["line"], height=1).pack(
            fill="x", pady=(6, 2))
        self._card = body
        self._row_n = 0
        return body

    def _host(self, parent):
        return getattr(self, "_card", parent) or parent

    def _row(self, parent, text="", top=1):
        host = self._host(parent)
        if getattr(self, "_row_n", 0):
            self.tk.Frame(host, bg=UI["line"], height=1).pack(fill="x")
        self._row_n = getattr(self, "_row_n", 0) + 1
        row = self.tk.Frame(host, bg=UI["panel"])
        row.pack(fill="x", pady=(top, top + 1))
        row.columnconfigure(1, weight=1)
        if text:
            self.tk.Label(row, text=text, bg=UI["panel"], fg=UI["text"],
                          font=UI["font"], anchor="w", padx=5,
                          pady=3).grid(row=0, column=0, sticky="w")
        row.bind("<Enter>", lambda _e: self._tint(row, UI["row"]))
        row.bind("<Leave>", lambda _e: self._tint(row, UI["panel"]))
        return row

    def _tint(self, row, colour):
        """Recolour a row and its labels for hover.

        The children are looked up when the event fires, not when the row is
        built, so a control added a moment later is tinted too."""
        try:
            row.configure(bg=colour)
        except Exception:
            return
        for child in row.winfo_children():
            if isinstance(child, self.tk.Label):
                try:
                    child.configure(bg=colour)
                except Exception:
                    pass

    def _note(self, parent, text):
        """A small grey paragraph under a control.

        `wraplength` is a pixel count, so a fixed one is wrong the moment the
        panel is resized or the cards go two-up. Each note registers with its
        card and the card's `<Configure>` re-wraps every note in it.
        """
        host = self._host(parent)
        lbl = self.tk.Label(host, text=text, bg=host.cget("bg"), fg=UI["dim"],
                            font=UI["tiny"], anchor="w", justify="left",
                            wraplength=150)
        lbl.pack(fill="x", pady=(0, 6))
        key = id(host)
        notes = getattr(self, "_wraps", None)
        if notes is None:
            return
        if key not in notes:
            notes[key] = []
            host.bind("<Configure>",
                      lambda e, k=key: self._rewrap(k, e.width), add="+")
        notes[key].append(lbl)
        if host.winfo_width() > 40:
            self._rewrap(key, host.winfo_width())

    def _rewrap(self, key, width):
        for lbl in getattr(self, "_wraps", {}).get(key, ()):
            try:
                lbl.configure(wraplength=max(90, width - 6))
            except Exception:
                pass

    # -- controls ---------------------------------------------------------

    def _toggle(self, parent, attr, text):
        row = self._row(parent, text)
        var = self.tk.BooleanVar(value=bool(getattr(self.cfg, attr)))

        def flip(value):
            var.set(bool(value))
            setattr(self.cfg, attr, bool(value))

        switch = Switch(self.tk, row, bool(var.get()), flip, UI["panel"])
        switch.c.grid(row=0, column=2, sticky="e")
        var.trace_add("write", lambda *_: switch.set_value(bool(var.get())))
        self.vars[attr] = var
        self.switches = getattr(self, "switches", {})
        self.switches[attr] = switch
        note = NOTES.get(attr)
        if note:
            self._note(parent, note)

    def _enum(self, parent, attr, text):
        row = self._row(parent, text)
        values = ENUMS[attr]

        def cycle():
            idx = (int(getattr(self.cfg, attr)) + 1) % len(values)
            setattr(self.cfg, attr, idx)
            chip.config(text=values[idx])
            note = NOTES.get(attr)
            if note:
                pass

        chip = Chip(self.tk, row, values[int(getattr(self.cfg, attr))
                                        % len(values)], cycle, bg=UI["panel"],
                    chevron=True)
        chip.c.grid(row=0, column=2, sticky="e")
        self.enum_labels[attr] = chip
        note = NOTES.get(attr)
        if note:
            self._note(parent, note)

    def _slider(self, parent, attr, text):
        lo, hi, step, fmt = SLIDERS[attr]
        row = self._row(parent, text, top=3)
        holder = self.tk.Frame(row, bg=UI["panel"])
        holder.grid(row=0, column=1, sticky="ew", padx=(12, 6))
        val = self.tk.Label(row, width=8, anchor="e", bg=UI["panel"],
                            fg=UI["accent2"], font=UI["mono_s"])
        val.grid(row=0, column=2, sticky="e", padx=(0, 6))

        def changed(v):
            setattr(self.cfg, attr, v)
            now = fmt.format(v)
            if val.cget("text") != now:
                val.config(text=now)

        slider = Slider(self.tk, holder, lo, hi, step,
                        float(getattr(self.cfg, attr)), changed)
        changed(float(getattr(self.cfg, attr)))
        self.sliders[attr] = slider
        note = NOTES.get(attr)
        if note:
            self._note(parent, note)

    def _bind(self, parent, attr, text):
        row = self._row(parent, text, top=3)
        chip = Chip(self.tk, row, key_name(int(getattr(self.cfg, attr))),
                    self._noop, bg=UI["panel"], fg=UI["dim"])
        chip.c.grid(row=0, column=2, sticky="e")
        # The whole row is the target, not a three-character chip: aiming a
        # click at twenty pixels of text while a game is running is a losing game.
        for widget in (row,) + tuple(row.winfo_children()):
            widget.bind("<Button-1>", lambda _e: self._capture(attr, chip))
            widget.configure(cursor="hand2")
        chip.c.bind("<Button-1>", lambda _e: self._capture(attr, chip))
        chip.c.bind("<Button-3>", lambda _e: self._clear_bind(attr, chip))
        self.bind_labels[attr] = chip
        self._note(parent, "click, release everything, then press the key you "
                           "want. esc cancels, delete clears.")

    def _noop(self):
        pass

    def _clear_bind(self, attr, chip):
        setattr(self.cfg, attr, 0)
        chip.config(text="none", fg=UI["dim"])

    def _capture(self, attr, lbl):
        """Click a row, release everything, press the key you want.

        Three things make this behave, and the old version had none of them:

        * **A clean state first.** The opening click and anything else already
          held is waited out, so a resting hand never wins the capture. Only
          once everything is up does a press count.
        * **Press order.** Fresh presses are scanned mouse-first, then digits and
          letters. Walking virtual-key codes upward hands the bind to the lowest
          number that is down, which is always the left mouse button.
        * **An exit.** esc cancels, delete clears, right-click on the row clears
          it too, and the window reverts after eight seconds.
        """
        if self.capture:
            return
        self.capture = attr
        started = time.monotonic()
        order = scan_order()
        armed = {"ready": False}
        lbl.config(text="release, then press", fg=UI["warn"])

        def restore():
            self.capture = None
            value = int(getattr(self.cfg, attr))
            lbl.config(text=key_name(value),
                       fg=UI["dim"] if value <= 0 else UI["accent2"])

        def poll():
            if self.capture != attr:
                return                       # another row took over
            if time.monotonic() - started > 8.0:
                restore()
                return
            if key_down(VK_ESC):
                restore()
                return
            if key_down(0x2E):               # delete
                setattr(self.cfg, attr, 0)
                restore()
                return
            if not armed["ready"]:
                # Wait for a genuinely quiet keyboard and mouse. The click that
                # opened this row is still down on the first poll.
                if time.monotonic() - started < 0.12:
                    self.win.after(30, poll)
                    return
                if any(key_down(vk) for vk in MOUSE_KEYS):
                    self.win.after(30, poll)
                    return
                armed["ready"] = True
                lbl.config(text="press a key", fg=UI["warn"])
                self.win.after(30, poll)
                return
            for vk in order:
                if key_down(vk):
                    setattr(self.cfg, attr, vk)
                    restore()
                    return
            self.win.after(30, poll)

        self.win.after(30, poll)

    def _colour(self, parent, attr, text):
        row = self._row(parent, text)
        swatch = self.tk.Canvas(row, width=24, height=11, bg=UI["panel"],
                                highlightthickness=0, bd=0, cursor="hand2")
        swatch.grid(row=0, column=2, sticky="e")
        entry = self.tk.Entry(row, width=7, bg=UI["panel"], fg=UI["text"],
                              insertbackground=UI["text"], relief="flat",
                              font=UI["mono_s"], justify="center")
        entry.insert(0, getattr(self.cfg, attr))
        entry.grid(row=0, column=3, sticky="e", padx=(6, 0))

        def paint(*_a):
            colour = f"#{getattr(self.cfg, attr)}"
            try:
                swatch.winfo_rgb(colour)
            except Exception:
                colour = UI["panel2"]
            swatch.delete("all")
            round_rect(swatch, 1, 1, 23, 10, 3, fill=colour,
                       outline=UI["line"])

        def commit(_event=None):
            raw = entry.get().strip().lstrip("#").lower()
            if len(raw) == 6:
                try:
                    int(raw, 16)
                except ValueError:
                    return
                setattr(self.cfg, attr, raw)
                paint()

        entry.bind("<Return>", commit)
        entry.bind("<FocusOut>", commit)
        swatch.bind("<Button-1>", lambda _e: entry.focus_set())
        paint()
        self.colour_labels[attr] = (swatch, entry, paint)

    # -- pages ------------------------------------------------------------

    def _page_head(self, page, title, subtitle):
        """The page's own heading. Without it every tab starts cold on a card
        header and the eye has no idea which page it just landed on."""
        head = self.tk.Frame(page, bg=UI["bg"])
        wrap = getattr(self, "_wrap", None)
        if wrap is not None:
            head.pack(fill="x", padx=12, pady=(2, 8), before=wrap)
        else:
            head.pack(fill="x", padx=12, pady=(2, 8))
        self.tk.Label(head, text=title, bg=UI["bg"], fg=UI["text"],
                      font=UI["headfont"], anchor="w").pack(
            fill="x")
        self.tk.Label(head, text=subtitle, bg=UI["bg"], fg=UI["dim"],
                      font=UI["sub"], anchor="w").pack(fill="x")

    def _page_esp(self):
        page = self._page("esp")
        self._page_head(page, "ESP",
                         "what gets drawn on every body")
        self._section(page, "Draw")
        self._toggle(page, "esp_on", "overlay")
        self._toggle(page, "box", "boxes")
        self._enum(page, "box_style", "box style")
        self._toggle(page, "box_outline", "outline")
        self._toggle(page, "box_fill", "fill")
        self._toggle(page, "skeleton", "skeleton")
        self._toggle(page, "head_dot", "head dot")
        self._toggle(page, "eye_ray", "eye ray")
        self._toggle(page, "snaplines", "snaplines")
        self._enum(page, "snapline_from", "snapline from")
        self._toggle(page, "target_line", "target line")

        self._section(page, "Info")
        self._toggle(page, "health", "health bar")
        self._toggle(page, "health_num", "health number")
        self._toggle(page, "armour", "armour bar")
        self._toggle(page, "names", "names")
        self._toggle(page, "name_bg", "name plate")
        self._toggle(page, "distance", "distance")
        self._toggle(page, "weapon", "weapon")
        self._toggle(page, "ammo", "ammo")
        self._toggle(page, "flags", "flags")
        self._toggle(page, "skeleton_health", "health skeleton")

        self._section(page, "Filter")
        self._toggle(page, "teammates", "draw teammates")
        self._enum(page, "vis_mode", "visibility")
        self._toggle(page, "offscreen", "offscreen arrows")
        self._toggle(page, "dist_fade", "fade with distance")
        self._slider(page, "max_dist_m", "max distance")
        self._slider(page, "ghost_ms", "ghost box")
        self._slider(page, "fov_override", "fov override")
        self._slider(page, "esp_smooth", "smoothness")
        self._note(page, "fov override 0 = read the field of view from the view "
                         "matrix, which follows the scope by itself. set it to a "
                         "number only if the matrix will not validate: 106 hip "
                         "fire, 40 scoped, 15 awp.\n"
                         "smoothness 0 = every box exactly on the bone read, "
                         "which follows the walking animation frame for frame and "
                         "shimmers. higher blends toward the new position while "
                         "the view is still, and stops blending the instant you "
                         "turn, so a box never lags behind a body. 0.5 is the "
                         "sweet spot; above 0.8 it starts to feel soft.")

    def _page_radar(self):
        page = self._page("radar", columns=1)
        self._page_head(page, "Radar", "the corner map")
        self._section(page, "Radar")
        self._toggle(page, "radar", "radar")
        self._enum(page, "radar_corner", "corner")
        self._slider(page, "radar_size", "size")
        self._slider(page, "radar_zoom", "zoom")
        self._toggle(page, "radar_rotate", "rotate with view")
        self._toggle(page, "radar_cone", "view cone")
        self._toggle(page, "radar_bomb", "bomb marker")
        self._note(page, "rotate keeps your facing up, like the game's own radar.\n"
                         "without it, north is up.")

    def _page_aim(self):
        page = self._page("aim")
        self._page_head(page, "Aim",
                         "who gets picked, and how the mouse moves")
        self._section(page, "Aim")
        self._toggle(page, "aim_on", "aimbot")
        self._bind(page, "aim_bind", "hold to aim")
        self._toggle(page, "aim_fov_draw", "draw fov circle")

        self._section(page, "Shape")
        self._enum(page, "aim_bone", "target bone")
        self._slider(page, "aim_fov_px", "fov")
        self._slider(page, "aim_smooth", "smooth")
        self._slider(page, "aim_settle_px", "settle")
        self._slider(page, "aim_max_step", "max step")
        self._slider(page, "aim_lead_ms", "lead")
        self._slider(page, "aim_human", "humanise")

        self._section(page, "Behaviour")
        self._toggle(page, "aim_vis", "only when spotted")
        self._note(page, "off by default. on, the aim refuses any body the "
                         "game has not marked as seen by YOU. the per-player "
                         "mask bit is learned while you play - STATUS shows "
                         "'mask bit N', or 'learn' for the first few seconds, "
                         "during which the coarser team flag is used. run "
                         "python plate.py --spotted to watch it learn.")
        self._toggle(page, "aim_rcs", "recoil compensation")
        self._toggle(page, "aim_refocus", "grab focus while aiming")

    def _page_trig(self):
        page = self._page("trig")
        self._page_head(page, "Trigger",
                         "fire when the crosshair is on him")
        self._section(page, "Triggerbot")
        self._toggle(page, "trigger_on", "triggerbot")
        self._bind(page, "trigger_bind", "hold to fire")
        self._toggle(page, "trigger_vis", "only when spotted")
        self._note(page, "same flag as the aim's. off by default so the trigger "
                         "does not silently require the enemy to be already "
                         "visible.")
        self._section(page, "Timing")
        self._slider(page, "trigger_px", "on target")
        self._slider(page, "trigger_delay_ms", "min gap")
        self._slider(page, "trigger_burst", "burst")

    def _page_col(self):
        page = self._page("col", columns=1)
        self._page_head(page, "Colours", "six hex digits, no #")
        self._section(page, "Palette")
        self._colour(page, "col_enemy", "enemy")
        self._colour(page, "col_team", "teammate")
        self._colour(page, "col_target", "locked target")
        self._colour(page, "col_skeleton", "skeleton")
        self._colour(page, "col_text", "text")
        self._note(page, "six hex digits, no #. press enter to apply.")

    def _page_misc(self):
        page = self._page("misc")
        self._page_head(page, "Misc", "hud, sensitivity, flips")
        self._section(page, "Hud")
        self._toggle(page, "watermark", "watermark")
        self._toggle(page, "crosshair", "crosshair")
        self._toggle(page, "hit_marker", "hit marker")
        self._toggle(page, "spectators", "spectator list")

        self._section(page, "Sensitivity")
        self._slider(page, "sens", "game sens")
        self._slider(page, "m_yaw", "m_yaw")

        self._section(page, "Switches")
        self._toggle(page, "aim_flip_yaw", "flip yaw")
        self._toggle(page, "aim_flip_pitch", "flip pitch")
        self._note(page, "flip only if the aim pulls the wrong way.")

    def _page_status(self):
        page = self._page("status", columns=1)
        self._page_head(page, "Status", "live readout, at a glance")

        tiles = self.tk.Frame(page, bg=UI["bg"])
        wrap = getattr(self, "_wrap", None)
        if wrap is not None:
            tiles.pack(fill="x", padx=8, pady=(0, 6), before=wrap)
        else:
            tiles.pack(fill="x", padx=8, pady=(0, 6))
        self.tiles = {}
        for i, (key, caption) in enumerate((("fps", "fps"), ("bodies", "bodies"),
                                            ("visible", "visible"),
                                            ("aim", "aimed"))):
            tiles.columnconfigure(i, weight=1, uniform="tile")
            card = Card(self.tk, tiles, UI["bg"], radius=10)
            card.outer.grid(row=0, column=i, sticky="ew",
                            padx=(0 if i == 0 else 5, 0))
            cell = card.inner
            value = self.tk.Label(cell, text="-", bg=UI["panel"], fg=UI["text"],
                                  font=UI["mono_l"])
            value.pack(pady=(6, 0))
            self.tk.Label(cell, text=caption, bg=UI["panel"], fg=UI["dim"],
                          font=UI["caps"]).pack(pady=(0, 6))
            self.tiles[key] = value

        card = self._section(page, "Readout")
        self.status = self.tk.Label(card, text="", anchor="nw", justify="left",
                                    bg=UI["panel"], fg=UI["text"],
                                    font=UI["mono"], padx=10, pady=7)
        self.status.pack(fill="x")
        self.notes = self.tk.Label(page, text="", anchor="nw", justify="left",
                                   bg=UI["bg"], fg=UI["warn"], font=UI["small"],
                                   wraplength=300)
        self.notes.pack(fill="x", padx=16, pady=(2, 10))
        self._wraps[id(page)] = [self.notes]
        page.bind("<Configure>",
                  lambda e: self._rewrap(id(page), e.width - 32), add="+")

    # -- actions ----------------------------------------------------------

    def toggle(self):
        if self.visible:
            self.win.withdraw()
        else:
            self._open()
        self.visible = not self.visible
        if not self.visible and self.on_hide:
            self.on_hide()      # closing the panel hands focus back to the game

    def _open(self):
        """Show the panel without the white flash.

        `deiconify` maps the window before Tk has painted it, so the first
        composited frame is the toplevel's default light background - a white
        rectangle that snaps to the dark panel a frame later. Mapping it at zero
        opacity and only raising it once the widgets have been laid out means
        the user never sees that frame exist.
        """
        try:
            self.win.attributes("-alpha", 0.0)
        except Exception:
            pass
        self.win.deiconify()
        self.win.update_idletasks()
        self._round_to = 0
        self._round_win()
        self.win.lift()
        try:
            self.win.attributes("-alpha", 1.0)
        except Exception:
            pass

    def _save(self):
        self.cfg.save()

    def _exit(self):
        if self.on_exit:
            self.on_exit()

    def reset(self):
        self.cfg.reset()
        self.sync(force=True)

    def sync(self, force: bool = False):
        for attr, var in self.vars.items():
            value = getattr(self.cfg, attr)
            if force or bool(var.get()) != bool(value):
                var.set(bool(value))
        for attr, slider in self.sliders.items():
            slider.set_value(float(getattr(self.cfg, attr)))
        for attr, lbl in self.bind_labels.items():
            if self.capture == attr:
                continue
            value = int(getattr(self.cfg, attr))
            text = key_name(value)
            if lbl.cget("text") != text:
                lbl.config(text=text)
            want_fg = UI["dim"] if value <= 0 else UI["accent2"]
            if lbl.cget("fg") != want_fg:
                lbl.config(fg=want_fg)
        for attr, lbl in self.enum_labels.items():
            values = ENUMS[attr]
            text = values[int(getattr(self.cfg, attr)) % len(values)]
            if lbl.cget("text") != text:
                lbl.config(text=text)

    def tick_status(self):
        g, aim = self.game, self.aim
        r = self.renderer
        now = time.monotonic()
        if not self.visible or now - self._last_status < 0.1:
            return
        self._last_status = now
        ghosts = len(r.ghosts) if r else 0
        fps = f"{r.fps:.0f}" if r else "-"
        pitch = f"0x{g.pitch_in_use:X}" + (
            "" if g.pawn_locked else ("  guessed" if g.pitch else "  not detected"))
        dpp = f"{aim.dpp:.4f}" if aim.dpp else "- (seeding)"
        rows = (
            ("fps", fps, "bodies", len(g.cands)),
            ("pitch", pitch, "", ""),
            ("raw", g.raw_client, "ghosts", ghosts),
            ("drawn", r.drawn if r else 0, "visible", r.visible if r else 0),
            ("fov", g.fov_source(), "matrix", g.layout_tier()),
            ("hfov", f"{2.0 * math.degrees(math.atan(g.view_tans()[0])):.1f}",
             "", ""),
            ("", "", "", ""),
            ("aim idx", aim.target, "aimable", aim.list_n),
            ("error", f"{aim.last_px:.1f} px", "moves", aim.moves),
            ("dx,dy", f"{aim.last_dx:+d},{aim.last_dy:+d}", "clicks", aim.clicks),
            ("dpp", dpp, "", ""),
            ("gate", ("off" if getattr(aim, "seen_n", -1) < 0
                      else f"{aim.seen_n} seen"), "mask",
             "off" if not getattr(g, "off", None)
             or not g.off.get("spotted_bSpottedByMask")
             else ("learn" if getattr(g, "mask_slot", -1) < 0
                   else f"bit {g.mask_slot}")),
        )
        text = "\n".join(
            f"{a:<9}{str(b):<11}{c:<9}{d}" if c else f"{a:<9}{b}"
            for a, b, c, d in rows)
        self.status.config(text=text)
        for key, value in (("fps", fps), ("bodies", len(g.cands)),
                           ("visible", r.visible if r else 0),
                           ("aim", aim.target if aim.list_n else "-")):
            lbl = self.tiles.get(key)
            if lbl is not None and lbl.cget("text") != str(value):
                lbl.config(text=str(value))
        if self._head_fps is not None:
            try:
                self.head.itemconfigure(
                    self._head_fps,
                    text=f"{fps} fps  ·  {len(g.cands)} bodies",
                    fill=UI["accent2"] if r is not None else UI["dim"])
            except Exception:
                self._head_fps = None      # the canvas was repainted under us

        if not g.pitch:
            note = ("slot pitch not detected. in a round that means dwEntityList "
                    "is stale for this build.")
        elif aim.list_n == 0 and self.cfg.aim_on:
            note = ("aim has no bodies: nothing inside the fov, or every "
                    "candidate is dead, a teammate, or behind you.")
        else:
            note = ""
        if self.notes.cget("text") != note:
            self.notes.config(text=note)
