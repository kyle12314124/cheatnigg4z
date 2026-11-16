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

from .proc import (GWLP_WNDPROC, HTTRANSPARENT, WM_NCHITTEST, WNDPROC,
                   _WND_HOOKS, key_down, u32)

UI = {
    "bg": "#0a0c11",
    "panel": "#12161e",
    "panel2": "#1a202b",
    "line": "#232b38",
    "line2": "#35405a",
    "row": "#0f131a",
    "text": "#eaf0fa",
    "dim": "#78829a",
    "accent": "#3ef08d",
    "accent2": "#7db4ff",
    "warn": "#ff5a6e",
    "font": ("Segoe UI", 9),
    "small": ("Segoe UI", 8),
    "tiny": ("Segoe UI", 7),
    "mono": ("Consolas", 9),
    "mono_s": ("Consolas", 8),
    "title": ("Segoe UI Semibold", 15),
    "brand": ("Consolas", 15, "bold"),
}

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

    def oval(self, x0, y0, x1, y1, outline="", width=1, fill="", dash=None):
        self.canvas.create_oval(x0, y0, x1, y1, outline=outline, width=width,
                                fill=fill, dash=dash)

    def poly(self, points, fill):
        flat = []
        for p in points:
            flat.extend(p)
        self.canvas.create_polygon(flat, fill=fill, outline="")

    def text(self, x, y, s, colour, anchor="w", shadow=True, size=None):
        font = ("Consolas", size) if size else UI["mono_s"]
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
        self.canvas = tk.Canvas(parent, height=18, bg=UI["bg"],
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
        round_rect(c, x0, y - 1, x1, y + 2, 2, fill=UI["panel2"], outline="")
        if knob > x0 + 1:
            round_rect(c, x0, y - 1, knob, y + 2, 2, fill=UI["accent"],
                       outline="")
        r = 5.0 if not self.dragging else 6.0
        c.create_oval(knob - r, y - r, knob + r, y + r,
                      fill=UI["bg"], outline=UI["accent"], width=2)
        if self.dragging:
            c.create_oval(knob - 2.0, y - 2.0, knob + 2.0, y + 2.0,
                          fill=UI["accent"], outline="")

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


class Switch:
    """An on/off switch drawn as a stadium with a knob.

    The word "on" in a coloured label is accurate and looks like a config file. A
    switch is the same information in the shape people already read as state, and
    the knob position says it before the colour does."""

    W, H = 40, 20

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
        track = UI["accent"] if self.value else (
            UI["line2"] if self._hover else UI["panel2"])
        round_rect(c, 1, 3, self.W - 1, height - 3, (height - 6) // 2,
                   fill=track, outline="")
        r = (height - 10) // 2 + 2
        cy = height // 2
        cx = (self.W - 5 - r) if self.value else (5 + r)
        c.create_oval(cx - r, cy - r, cx + r, cy + r,
                      fill="#06120c" if self.value else UI["dim"], outline="")


class Chip:
    """A rounded label that behaves like a button: enums, binds, status values.

    Sized to its text, recoloured on hover, and it answers `cget`/`config` for
    `text` and `fg` so the sync loop can keep treating it like the label it
    replaced."""

    H = 22

    def __init__(self, tk, parent, text, on_click=None, bg=None, fg=None):
        self.tk = tk
        self.text = text
        self.fg = fg or UI["accent2"]
        self.bg = bg or UI["bg"]
        self.on_click = on_click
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
            return font.measure(self.text) + 24
        except Exception:
            return 9 * len(self.text) + 24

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
        c.create_text(width // 2, self.H // 2, text=self.text, fill=ink,
                      font=UI["small"])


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

    BAR = 7

    def __init__(self, tk, parent, bg):
        self.tk = tk
        self.outer = tk.Frame(parent, bg=bg)
        self.canvas = tk.Canvas(self.outer, bg=bg, highlightthickness=0, bd=0,
                                yscrollincrement=16)
        self.bar = tk.Canvas(self.outer, width=self.BAR, bg=bg,
                             highlightthickness=0, bd=0)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.win = self.canvas.create_window((0, 0), window=self.inner,
                                             anchor="nw")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.bar.pack(side="right", fill="y", padx=(2, 4), pady=6)
        self.inner.bind("<Configure>", lambda _e: self._content())
        self.canvas.bind("<Configure>", lambda _e: self._width())
        self.bar.bind("<Button-1>", self._jump)
        self.bar.bind("<B1-Motion>", self._jump)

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
        y1 = max(y0 + 20, int(bottom * height))
        self.bar.create_rectangle(1, y0, self.BAR - 1, min(height, y1),
                                  fill=UI["line2"], outline="")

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
    """The panel: dark, tabbed, plain tk widgets."""

    TABS = (("esp", "ESP"), ("radar", "RADAR"), ("aim", "AIM"),
            ("trig", "TRIGGER"), ("col", "COLOURS"), ("misc", "MISC"),
            ("status", "STATUS"))

    def __init__(self, tk, cfg, aim, game):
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

        self.win = tk.Toplevel()
        self.win.title(BRAND)
        self.win.attributes("-topmost", True)
        self.win.geometry("424x604+28+28")
        self.win.minsize(392, 420)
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

    # -- chrome -----------------------------------------------------------

    def _header(self):
        head = self.tk.Frame(self.win, bg=UI["bg"])
        head.pack(fill="x", padx=14, pady=(13, 3))
        self.tk.Label(head, text=BRAND, bg=UI["bg"], fg=UI["text"],
                      font=UI["brand"]).pack(side="left")
        self.tk.Label(head, text="  cs2 external", bg=UI["bg"], fg=UI["accent"],
                      font=("Segoe UI", 7, "bold")).pack(side="left",
                                                         pady=(5, 0))
        self.tk.Label(head, text="F1 · x · F2", bg=UI["bg"],
                      fg=UI["dim"], font=UI["tiny"]).pack(side="right",
                                                          pady=(5, 0))

    def _tabstrip(self):
        strip = self.tk.Frame(self.win, bg=UI["bg"])
        strip.pack(fill="x", padx=10, pady=(8, 6))
        for key, title in self.TABS:
            chip = Chip(self.tk, strip, title, lambda k=key: self.show(k),
                        fg=UI["dim"])
            chip.c.pack(side="left", padx=1)
            self.tabs[key] = chip

    def _footer(self):
        self.tk.Frame(self.win, bg=UI["line"], height=1).pack(
            fill="x", padx=14, pady=(0, 7), side="bottom")
        foot = self.tk.Frame(self.win, bg=UI["bg"])
        foot.pack(fill="x", padx=14, pady=(0, 12), side="bottom")
        self.tk.Label(foot, text="saved on F2 or exit", bg=UI["bg"],
                      fg=UI["dim"], font=UI["tiny"]).pack(side="left")
        Chip(self.tk, foot, "exit", self._exit, fg=UI["dim"]).c.pack(
            side="right")
        Chip(self.tk, foot, "defaults", self.reset, fg=UI["text"]).c.pack(
            side="right", padx=6)
        save = Chip(self.tk, foot, "save", self._save, fg=UI["text"])
        save.set_active(True)
        save.c.pack(side="right")

    def _button(self, parent, text, cmd, accent=False):
        return self.tk.Button(
            parent, text=text, command=cmd, relief="flat", bd=0,
            bg=UI["accent"] if accent else UI["panel"],
            fg="#07130c" if accent else UI["text"],
            activebackground=UI["accent2"],
            activeforeground="#07130c",
            font=("Segoe UI", 8, "bold" if accent else "normal"),
            padx=13, pady=4, cursor="hand2", highlightthickness=0)

    # -- plumbing ---------------------------------------------------------

    def _page(self, key):
        page = ScrollPage(self.tk, self.body, UI["bg"])
        self.pages[key] = page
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
        for k, chip in self.tabs.items():
            chip.set_active(k == key)
        self.current = key

    def _section(self, parent, text):
        bar = self.tk.Frame(parent, bg=UI["bg"])
        bar.pack(fill="x", padx=14, pady=(15, 5))
        dot = self.tk.Canvas(bar, width=8, height=8, bg=UI["bg"],
                             highlightthickness=0, bd=0)
        dot.create_oval(1, 1, 7, 7, fill=UI["accent"], outline="")
        dot.pack(side="left", padx=(0, 8))
        self.tk.Label(bar, text=text.upper(), bg=UI["bg"], fg=UI["text"],
                      font=("Segoe UI", 7, "bold")).pack(side="left")
        self.tk.Frame(bar, bg=UI["line"], height=1).pack(
            side="left", fill="x", expand=True, padx=(10, 0))

    def _row(self, parent, text="", top=3):
        row = self.tk.Frame(parent, bg=UI["bg"])
        row.pack(fill="x", padx=9, pady=(top, 0))
        row.columnconfigure(1, weight=1)
        if text:
            self.tk.Label(row, text=text, bg=UI["bg"], fg=UI["text"],
                          font=UI["font"], anchor="w", padx=5,
                          pady=3).grid(row=0, column=0, sticky="w")
        row.bind("<Enter>", lambda _e: self._tint(row, UI["row"]))
        row.bind("<Leave>", lambda _e: self._tint(row, UI["bg"]))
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
        self.tk.Label(parent, text=text, bg=UI["bg"], fg=UI["dim"],
                      font=UI["tiny"], anchor="w", justify="left",
                      wraplength=366).pack(fill="x", padx=14, pady=(2, 0))

    # -- controls ---------------------------------------------------------

    def _toggle(self, parent, attr, text):
        row = self._row(parent, text)
        var = self.tk.BooleanVar(value=bool(getattr(self.cfg, attr)))

        def flip(value):
            var.set(bool(value))
            setattr(self.cfg, attr, bool(value))

        switch = Switch(self.tk, row, bool(var.get()), flip, UI["bg"])
        switch.c.grid(row=0, column=2, sticky="e")
        var.trace_add("write", lambda *_: switch.set_value(bool(var.get())))
        self.vars[attr] = var
        self.switches = getattr(self, "switches", {})
        self.switches[attr] = switch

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
                                        % len(values)], cycle)
        chip.c.grid(row=0, column=2, sticky="e")
        self.enum_labels[attr] = chip
        note = NOTES.get(attr)
        if note:
            self._note(parent, note)

    def _slider(self, parent, attr, text):
        lo, hi, step, fmt = SLIDERS[attr]
        row = self._row(parent, text, top=3)
        holder = self.tk.Frame(row, bg=UI["bg"])
        holder.grid(row=0, column=1, sticky="ew", padx=(12, 6))
        val = self.tk.Label(row, width=8, anchor="e", bg=UI["bg"],
                            fg=UI["dim"], font=UI["mono_s"])
        val.grid(row=0, column=2, sticky="e")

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
                    self._noop, fg=UI["dim"])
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
        swatch = self.tk.Canvas(row, width=30, height=13, bg=UI["bg"],
                                highlightthickness=1, bd=0,
                                highlightbackground=UI["line"], cursor="hand2")
        swatch.grid(row=0, column=2, sticky="e")
        entry = self.tk.Entry(row, width=7, bg=UI["panel"], fg=UI["text"],
                              insertbackground=UI["text"], relief="flat",
                              font=UI["mono_s"], justify="center")
        entry.insert(0, getattr(self.cfg, attr))
        entry.grid(row=0, column=3, sticky="e", padx=(6, 0))

        def paint(*_a):
            raw = getattr(self.cfg, attr)
            try:
                swatch.configure(bg=f"#{raw}")
            except Exception:
                swatch.configure(bg=UI["panel2"])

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

    def _page_esp(self):
        page = self._page("esp")
        self._section(page, "Draw")
        self._toggle(page, "esp_on", "overlay")
        self._toggle(page, "box", "boxes")
        self._enum(page, "box_style", "box style")
        self._toggle(page, "box_outline", "outline")
        self._toggle(page, "box_fill", "fill")
        self._toggle(page, "skeleton", "skeleton")
        self._toggle(page, "head_dot", "head dot")
        self._toggle(page, "eye_ray", "eye ray")

        self._section(page, "Info")
        self._toggle(page, "health", "health bar")
        self._toggle(page, "health_num", "health number")
        self._toggle(page, "armour", "armour bar")
        self._toggle(page, "names", "names")
        self._toggle(page, "distance", "distance")
        self._toggle(page, "weapon", "weapon")

        self._section(page, "Filter")
        self._toggle(page, "teammates", "draw teammates")
        self._enum(page, "vis_mode", "visibility")
        self._toggle(page, "offscreen", "offscreen arrows")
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
        page = self._page("radar")
        self._section(page, "Radar")
        self._toggle(page, "radar", "radar")
        self._enum(page, "radar_corner", "corner")
        self._slider(page, "radar_size", "size")
        self._slider(page, "radar_zoom", "zoom")
        self._toggle(page, "radar_rotate", "rotate with view")
        self._note(page, "rotate keeps your facing up, like the game's own radar.\n"
                         "without it, north is up.")

    def _page_aim(self):
        page = self._page("aim")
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
        self._note(page, "off by default. on, the aim refuses every body the "
                         "server has not marked spotted for your team - the flag "
                         "is team visibility, not your line of sight, so the lock "
                         "looks like it only works when the enemy is already in "
                         "front of you. ignored automatically on a build with no "
                         "spotted offset, because then it would refuse everybody.")
        self._toggle(page, "aim_rcs", "recoil compensation")
        self._toggle(page, "aim_refocus", "grab focus while aiming")

    def _page_trig(self):
        page = self._page("trig")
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
        page = self._page("col")
        self._section(page, "Palette")
        self._colour(page, "col_enemy", "enemy")
        self._colour(page, "col_team", "teammate")
        self._colour(page, "col_target", "locked target")
        self._colour(page, "col_skeleton", "skeleton")
        self._colour(page, "col_text", "text")
        self._note(page, "six hex digits, no #. press enter to apply.")

    def _page_misc(self):
        page = self._page("misc")
        self._section(page, "Hud")
        self._toggle(page, "watermark", "watermark")
        self._toggle(page, "crosshair", "crosshair")
        self._toggle(page, "hit_marker", "hit marker")

        self._section(page, "Sensitivity")
        self._slider(page, "sens", "game sens")
        self._slider(page, "m_yaw", "m_yaw")

        self._section(page, "Switches")
        self._toggle(page, "aim_flip_yaw", "flip yaw")
        self._toggle(page, "aim_flip_pitch", "flip pitch")
        self._note(page, "flip only if the aim pulls the wrong way.")

    def _page_status(self):
        page = self._page("status")
        self._section(page, "Live")
        card = self.tk.Frame(page, bg=UI["panel"])
        card.pack(fill="x", padx=14, pady=(2, 0))
        self.status = self.tk.Label(card, text="", anchor="nw", justify="left",
                                    bg=UI["panel"], fg=UI["text"],
                                    font=UI["mono"], padx=10, pady=8)
        self.status.pack(fill="x")
        self.notes = self.tk.Label(page, text="", anchor="nw", justify="left",
                                   bg=UI["bg"], fg=UI["warn"], font=UI["small"],
                                   wraplength=366)
        self.notes.pack(fill="x", padx=14, pady=(8, 8))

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
        )
        text = "\n".join(
            f"{a:<9}{str(b):<11}{c:<9}{d}" if c else f"{a:<9}{b}"
            for a, b, c, d in rows)
        self.status.config(text=text)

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
