"""Drawing.

Everything here is a pure function of a snapshot: the renderer holds no game
state, so a frame that looks wrong is a read that is wrong, never a stale copy.

Two rules run through the whole file:

* colour comes from the config, never from a constant in here;
* every optional feature is drawn only when its data exists, so a build with no
  armour offset shows a clean box instead of an empty bar.
"""

from __future__ import annotations

import math
import time

from .game import HEAD, SKELETON_CHAINS
from .mathx import dist3, health_colour, norm_deg


def rgb(c) -> str:
    r, g, b = (max(0, min(255, int(v * 255))) for v in c[:3])
    return f"#{r:02x}{g:02x}{b:02x}"


def shade(c, k: float):
    """Scale a 0..1 colour; k < 1 darkens, k > 1 lightens toward white."""
    return tuple(min(1.0, max(0.0, v * k)) for v in c[:3])


class Renderer:
    def __init__(self, game, cfg, overlay, aim, trace=None):
        self.g = game
        self.cfg = cfg
        self.ov = overlay
        self.aim = aim
        self.ghosts: dict[int, tuple] = {}
        self.trace = trace
        self.trace_at = 0.0
        self.t0 = time.monotonic()
        self.fps = 0.0
        self.last_frame = 0.0
        self.drawn = 0
        self.visible = 0
        # Screen-space easing, so animation jitter in the bone reads does not
        # reach the box. Keyed per pawn and reset the moment the view moves,
        # because a box must never lag behind the body it is drawn on.
        self.smooth: dict[int, tuple] = {}
        self.smooth_ok = False
        self._last_cam = None
        self.frame_no = 0
        self.dt = 0.0

    # -- easing -----------------------------------------------------------

    def _ease(self, pawn: int, x0, y0, x1, y1):
        """Ease a box toward its body, but only while the camera is still.

        The bones are read from a running animation, so a head that is bobbing
        moves a box a pixel or two every frame - nothing wrong with the read,
        everything wrong with how it looks. Blending toward the new rectangle
        removes that.

        The moment the view turns, though, the box has to land exactly where the
        body is, so the blend is skipped and the box snaps. That is the whole
        difference between "smooth" and "laggy": smooth where the world is still,
        exact where it is not.
        """
        prev = self.smooth.get(pawn)
        self.smooth[pawn] = (x0, y0, x1, y1, self.frame_no)
        cfg = self.cfg
        weight = float(getattr(cfg, "esp_smooth", 0.0) or 0.0)
        if prev is None or not self.smooth_ok or weight <= 0.0 or self.dt <= 0.0:
            return x0, y0, x1, y1
        px0, py0, px1, py1, _seen = prev
        # A jump this size is a spawn, a teleport or a wide target swap; blending
        # it would drag a box across the whole screen for a tenth of a second.
        if max(abs(x0 - px0), abs(y0 - py0),
               abs(x1 - px1), abs(y1 - py1)) > 90.0:
            return x0, y0, x1, y1
        tau = 0.004 + 0.040 * min(1.0, weight)
        k = 1.0 - math.exp(-self.dt / tau)
        k = min(1.0, max(0.0, k))
        return (px0 + (x0 - px0) * k, py0 + (y0 - py0) * k,
                px1 + (x1 - px1) * k, py1 + (y1 - py1) * k)

    def _view_still(self, eye, ang) -> bool:
        """Did the camera hold still since the last frame?"""
        last = self._last_cam
        self._last_cam = (eye, ang)
        if last is None:
            return False
        pe, pa = last
        dp = abs(ang[0] - pa[0])
        dy = abs(norm_deg(ang[1] - pa[1]))
        return dp < 0.30 and dy < 0.30 and dist3(eye, pe) < 3.0

    def _prune_smooth(self):
        """Forget bodies that have not been drawn for a while."""
        if len(self.smooth) < 32:
            return
        cut = self.frame_no - 120
        for pawn in [p for p, v in self.smooth.items() if v[4] < cut]:
            del self.smooth[pawn]
    def _p(self, eye, ang, point, w, h):
        """Project through whatever camera the game is actually rendering with.

        One call for all 200-odd projections a frame, because the matrix is read
        once per frame inside `world_to_screen` and every bone after that is
        arithmetic. This is also why scoping stopped shrinking the boxes."""
        return self.g.world_to_screen(eye, ang, point, w, h)

    # -- frame ------------------------------------------------------------

    def draw(self):
        cfg, ov, g = self.cfg, self.ov, self.g
        stamp = time.monotonic()
        self.dt = (stamp - self.last_frame) if self.last_frame else 0.0
        if self.dt > 0:
            self.fps = 0.85 * self.fps + 0.15 * (1.0 / self.dt)
        self.last_frame = stamp
        self.frame_no += 1
        ov.clear()
        self.drawn = self.visible = 0
        g.frame_start()          # fresh camera for this frame, recoil included

        me, team = g.local_player()
        if not me:
            self._trace_line("no local player - menu, team select, or loading")
            return
        # The camera the frame was drawn with - from the view matrix, so it is
        # right while alive, while scoped, and while dead or spectating, when it
        # belongs to something that is not our pawn at all.
        cam = g.view_camera()
        if cam is None:
            self._trace_line(f"pawn 0x{me:X} but no camera - view matrix unreadable "
                             "and the scene node gave nothing")
            return
        eye, ang = cam
        w, h = ov.w, ov.h
        self.smooth_ok = self._view_still(eye, ang)
        self._prune_smooth()

        need_vis = cfg.vis_mode != 0
        ents, drops = g.snapshot(team, me, include_team=cfg.teammates,
                                 need_spotted=need_vis,
                                 need_weapon=cfg.weapon,
                                 need_armour=cfg.armour)
        live = set()
        now = time.monotonic()
        if need_vis:
            # One decision, shared with the aim: engine bit when it is ours,
            # our own frame when it is not. See Game.apply_vision.
            g.apply_vision(ents, cam, w, h, me=me)

        for e in ents:
            live.add(e.pawn)
            self.ghosts[e.pawn] = (e.origin, e.head, now)
            e.dist = dist3(eye, e.origin)
            if cfg.max_dist_m > 0 and e.dist * 0.01905 > cfg.max_dist_m:
                continue
            if cfg.vis_mode == 2 and not e.spotted:
                continue
            if self._body(e, eye, ang, w, h, now):
                self.drawn += 1

        self._ghosts(eye, ang, w, h, live, now)
        self._bomb(w, h)
        if cfg.crosshair:
            self._crosshair(w, h)
        if cfg.aim_on and cfg.aim_fov_draw:
            self._fov_circle(w, h)
        if cfg.hit_marker:
            self._hit_marker(w, h)
        if cfg.radar:
            self._radar(me, team, ents, eye, ang)
        if cfg.watermark:
            self._watermark(w, h)
        self._trace(me, team, ents, drops)

    # -- one body ---------------------------------------------------------

    def _body(self, e, eye, ang, w, h, now) -> bool:
        cfg, ov = self.cfg, self.ov
        ph = self._p(eye, ang, e.head, w, h)
        pf = self._p(eye, ang, e.origin, w, h)
        if ph is None or pf is None:
            if cfg.offscreen:
                self._arrow(e, eye, ang, w, h)
            return False
        height = abs(pf[1] - ph[1])
        if height < 3.0:
            return False

        box_w = max(3.0, min(height * 0.46, w * 0.6))
        cx = (ph[0] + pf[0]) * 0.5
        x0, x1 = cx - box_w * 0.5, cx + box_w * 0.5
        y0, y1 = min(ph[1], pf[1]), max(ph[1], pf[1])
        x0, y0, x1, y1 = self._ease(e.pawn, x0, y0, x1, y1)

        locked = e.index == self.aim.target
        base = (cfg.colour("col_target") if locked else
                cfg.colour("col_team") if (e.friendly or not e.known_team) else
                cfg.colour("col_enemy"))
        alpha = 1.0
        if cfg.vis_mode == 1 and not e.spotted:
            alpha = 0.45
            base = shade(base, 0.55)
        colour = rgb(base)
        if e.spotted:
            self.visible += 1

        if cfg.box_fill:
            ov.fill(x0, y0, x1, y1, rgb(shade(base, 0.22)))
        if cfg.box:
            self._box(x0, y0, x1, y1, colour, cfg.box_outline)
        if cfg.skeleton and e.bones:
            self._skeleton(e, eye, ang, w, h,
                           rgb(shade(cfg.colour("col_skeleton"), alpha)))
        if cfg.head_dot:
            r = max(1.5, min(4.0, height * 0.035))
            ov.oval(ph[0] - r, ph[1] - r, ph[0] + r, ph[1] + r, colour, 1)
        if cfg.eye_ray:
            self._eye_ray(e, eye, ang, w, h, colour)
        if cfg.health:
            self._health(e, x0, y0, y1, height, colour)
        if cfg.armour and e.armour >= 0:
            self._armour(e, x0, y0, y1, height)
        if cfg.names:
            self._label(e, x0, y0, x1, y1, height, colour)
        if cfg.distance:
            ov.text(x1 + 4, y1, f"{e.dist * 0.01905:.0f}m",
                    rgb(cfg.colour("col_text")), anchor="w", shadow=True)
        if cfg.weapon and e.weapon:
            ov.text(x0, y1 + 2, e.weapon, rgb(cfg.colour("col_text")),
                    anchor="w", shadow=True)
        return True

    def _box(self, x0, y0, x1, y1, colour, outline: bool):
        ov = self.ov
        style = self.cfg.box_style
        if outline:
            ov.rect(x0 - 1, y0 - 1, x1 + 1, y1 + 1, "#08090b", 1)
        if style in (0, 2):
            ov.rect(x0, y0, x1, y1, colour, 1)
        if style in (1, 2):
            bw = max(2.0, min((x1 - x0) * 0.28, (y1 - y0) * 0.22, 9.0))
            for sx, sy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
                dx = bw if sx == x0 else -bw
                dy = bw if sy == y0 else -bw
                ov.line(sx, sy, sx + dx, sy, colour, 2)
                ov.line(sx, sy, sx, sy + dy, colour, 2)

    def _skeleton(self, e, eye, ang, w, h, colour):
        pts = {}
        for b, v in e.bones.items():
            p = self._p(eye, ang, v, w, h)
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
                                 max(1, int(round(1.5 * weight))))
                prev = p

    def _eye_ray(self, e, eye, ang, w, h, colour):
        """A short line out of the head along the body's own view angle."""
        if e.eye is None:
            e.eye = (e.head[0], e.head[1], e.head[2])
            e.eye_ang = self.g.eye_angles(e.pawn) if e.pawn else None
        if not e.eye_ang:
            return
        pr = math.radians(e.eye_ang[0])
        yr = math.radians(e.eye_ang[1])
        dist = 60.0
        tip = (e.eye[0] + math.cos(pr) * math.cos(yr) * dist,
               e.eye[1] + math.cos(pr) * math.sin(yr) * dist,
               e.eye[2] - math.sin(pr) * dist)
        a = self._p(eye, ang, e.eye, w, h)
        b = self._p(eye, ang, tip, w, h)
        if a and b:
            self.ov.line(a[0], a[1], b[0], b[1], rgb(shade((0.9, 0.9, 0.95), 0.7)), 1)

    def _health(self, e, x0, y0, y1, height, colour):
        ov = self.ov
        frac = max(0.0, min(1.0, e.health / 100.0))
        bar_w = max(2.0, min(4.0, height * 0.045))
        hx = x0 - bar_w - 3
        ov.fill(hx, y0, hx + bar_w, y1, "#0b0d10")
        top = y1 - (y1 - y0) * frac
        ov.fill(hx, top, hx + bar_w, y1, rgb(health_colour(frac)))
        if self.cfg.health_num and height > 26:
            ov.text(x0 - 4, y1, str(e.health), rgb(self.cfg.colour("col_text")),
                    anchor="e", shadow=True)

    def _armour(self, e, x0, y0, y1, height):
        ov = self.ov
        frac = max(0.0, min(1.0, e.armour / 100.0))
        bar_w = max(1.5, min(2.5, height * 0.028))
        hx = x0 - bar_w - 3
        ov.fill(hx, y0, hx + bar_w, y1, "#0b0d10")
        top = y1 - (y1 - y0) * frac
        ov.fill(hx, top, hx + bar_w, y1, "#5fa8ff")

    def _label(self, e, x0, y0, x1, y1, height, colour):
        ov = self.ov
        text_col = rgb(self.cfg.colour("col_text"))
        name = e.name or f"#{e.index}"
        ov.text(x0, y0 - 11, name, text_col, anchor="w", shadow=True)
        if height > 40:
            bits = []
            if e.friendly:
                bits.append("TM")
            if e.spotted:
                bits.append("V")
            if e.dormant:
                bits.append("D")
            if bits:
                ov.text(x0, y0 - 22, " ".join(bits), colour, anchor="w",
                        shadow=True)

    # -- extras -----------------------------------------------------------

    def _ghosts(self, eye, ang, w, h, live, now):
        cfg = self.cfg
        if not cfg.box or cfg.ghost_ms <= 0:
            return
        window = cfg.ghost_ms / 1000.0
        for pawn, (origin, head, at) in list(self.ghosts.items()):
            if pawn in live:
                continue
            if now - at > window:
                del self.ghosts[pawn]
                continue
            ph = self._p(eye, ang, head, w, h)
            pf = self._p(eye, ang, origin, w, h)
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
                           cx + box_w * 0.5, max(ph[1], pf[1]), "#7d8188")

    def _arrow(self, e, eye, ang, w, h):
        """A chevron on the screen edge pointing at a body behind the camera."""
        dx = e.origin[0] - eye[0]
        dy = e.origin[1] - eye[1]
        want_yaw = math.degrees(math.atan2(dy, dx))
        rel = norm_deg(want_yaw - ang[1])
        cx, cy = w * 0.5, h * 0.5
        radius = min(w, h) * 0.42
        rad = math.radians(rel)
        px = cx + math.sin(rad) * radius
        py = cy - math.cos(rad) * radius * 0.55
        colour = rgb(self.cfg.colour("col_target" if e.index == self.aim.target
                                     else "col_enemy"))
        size = 7.0
        self.ov.poly([(px, py - size), (px - size * 0.7, py + size * 0.6),
                      (px + size * 0.7, py + size * 0.6)], colour)

    def _bomb(self, w, h):
        bomb = None
        try:
            bomb = self.g.read_bomb()
        except Exception:
            bomb = None
        if not bomb:
            return
        left = bomb[0]
        self.ov.text(w * 0.5, 26, f"C4  {left:0.0f}s",
                     rgb(self.cfg.colour("col_target")), anchor="center",
                     shadow=True, size=12)

    def _crosshair(self, w, h):
        ov = self.ov
        cx, cy = w * 0.5, h * 0.5
        col = rgb(self.cfg.colour("col_text"))
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ov.line(cx + dx * 3, cy + dy * 3, cx + dx * 9, cy + dy * 9, col, 1)

    def _fov_circle(self, w, h):
        r = self.cfg.aim_fov_px
        cx, cy = w * 0.5, h * 0.5
        self.ov.oval(cx - r, cy - r, cx + r, cy + r,
                     rgb(shade(self.cfg.colour("col_target"), 0.75)), 1,
                     dash=(2, 6))

    def _hit_marker(self, w, h):
        age = time.monotonic() - getattr(self.aim, "hit_flash", 0.0)
        if age > 0.14:
            return
        cx, cy = w * 0.5, h * 0.5
        col = rgb(self.cfg.colour("col_target"))
        s = 6 + age * 40
        for dx, dy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            self.ov.line(cx + dx * 3, cy + dy * 3, cx + dx * s, cy + dy * s,
                         col, 1)

    def _radar(self, me, team, ents, eye, ang):
        cfg = self.cfg
        size = max(80.0, cfg.radar_size)
        r = size * 0.5
        margin = 20.0
        corner = cfg.radar_corner
        cx = margin + r if corner in (0, 2) else self.ov.w - margin - r
        cy = margin + r if corner in (0, 1) else self.ov.h - margin - r

        ov = self.ov
        ov.oval(cx - r, cy - r, cx + r, cy + r, "#1b2029", 1, fill="#0b0e12")
        ov.line(cx - r, cy, cx + r, cy, "#161a21", 1)
        ov.line(cx, cy - r, cx, cy + r, "#161a21", 1)

        yaw = ang[1] if cfg.radar_rotate else 0.0
        cy_, sy_ = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
        scale = max(0.3, cfg.radar_zoom)       # pixels per metre

        for e in ents:
            if e.origin is None:
                continue
            dx = e.origin[0] - eye[0]
            dy = e.origin[1] - eye[1]
            fwd = (dx * cy_ + dy * sy_) * 0.01905
            right = (dx * sy_ - dy * cy_) * 0.01905
            px = cx + right * scale
            py = cy - fwd * scale
            if (px - cx) ** 2 + (py - cy) ** 2 > (r - 3) ** 2:
                continue
            col = (cfg.colour("col_target") if e.index == self.aim.target
                   else cfg.colour("col_team") if e.friendly
                   else cfg.colour("col_enemy"))
            ov.oval(px - 2.5, py - 2.5, px + 2.5, py + 2.5, "", 0,
                    fill=rgb(col))
        ov.text(cx, cy - r - 10, "radar", rgb(cfg.colour("col_text")),
                anchor="center", shadow=True)

    def _watermark(self, w, h):
        text = (f"ELYYYKKK  {self.fps:4.0f}fps  {self.drawn} bodies  "
                f"{self.visible} vis")
        self.ov.text(w - 18, h - 18, text, "#8e97a6", anchor="e", shadow=True)

    # -- trace ------------------------------------------------------------

    def _trace_line(self, body: str):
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

    def _trace(self, me, team, ents, drops):
        counts = {}
        for _i, why in drops:
            counts[why] = counts.get(why, 0) + 1
        summary = ", ".join(f"{k} x{v}" for k, v in counts.items()) or "-"
        enemies = sum(1 for e in ents if not e.friendly)
        self._trace_line(
            f"pawn {me:X} team {team}  pitch {self.g.pitch_in_use:X}"
            f"{'' if self.g.pitch else '!'}  cand {len(self.g.cands)}  "
            f"drawn {len(ents)}  en {enemies} tm {len(ents) - enemies}  "
            f"raw {self.g.raw_client}  "
            f"aim idx {self.aim.target} px {self.aim.last_px:.1f}  "
            f"aimable {self.aim.list_n}  "
            f"dx {self.aim.last_dx:+d},{self.aim.last_dy:+d}  "
            f"dpp {self.aim.dpp:.4f}  "
            f"fov {self.g.fov_source()} {self.g.layout_tier()}  "
            f"hfov {2.0 * math.degrees(math.atan(self.g.view_tans()[0])):.0f}  "
            f"drops [{summary}]")
