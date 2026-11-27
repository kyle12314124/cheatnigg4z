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
        self._spec_at = 0.0
        self._spec: list[str] = []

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
                                 need_weapon=cfg.weapon or cfg.ammo,
                                 need_armour=cfg.armour or cfg.flags,
                                 need_flags=cfg.flags,
                                 need_ammo=cfg.ammo)
        live = set()
        now = time.monotonic()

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
        if cfg.spectators:
            self._spectators(w, h)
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
        if cfg.dist_fade and cfg.max_dist_m > 0:
            # Fade toward the cutoff instead of popping a box off at the line.
            dm = e.dist * 0.01905
            near = cfg.max_dist_m * 0.8
            if dm > near:
                span = max(1.0, cfg.max_dist_m - near)
                alpha *= max(0.12, 1.0 - (dm - near) / span)
        colour = rgb(shade(base, alpha))
        if e.spotted:
            self.visible += 1

        if cfg.snaplines:
            self._snapline(pf, w, h, colour)
        if locked and cfg.target_line:
            ov.line(w * 0.5, h * 0.5, ph[0], ph[1],
                    rgb(cfg.colour("col_target")), 1, dash=(2, 5))
        if cfg.box_fill:
            ov.fill(x0, y0, x1, y1, rgb(shade(base, 0.22)))
        if cfg.box:
            self._box(x0, y0, x1, y1, colour, cfg.box_outline)
        if cfg.skeleton and e.bones:
            skel = (rgb(health_colour(max(0.0, min(1.0, e.health / 100.0))))
                    if cfg.skeleton_health
                    else rgb(shade(cfg.colour("col_skeleton"), alpha)))
            self._skeleton(e, eye, ang, w, h, skel)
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
        if cfg.ammo and e.ammo >= 0:
            ov.text(x0, y1 + (13 if cfg.weapon and e.weapon else 2),
                    f"ammo {e.ammo}", rgb(cfg.colour("col_text")),
                    anchor="w", shadow=True)
        return True

    def _snapline(self, foot, w, h, colour):
        """A thin line from the screen edge to the body's feet.

        Bottom-centre or crosshair, per config. It is the cheapest way to keep
        track of a body at the edge of vision without moving the view."""
        if self.cfg.snapline_from == 1:
            ox, oy = w * 0.5, h * 0.5
        else:
            ox, oy = w * 0.5, h
        self.ov.line(ox, oy, foot[0], foot[1], colour, 1)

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
        # Quarter ticks: the bar reads at a glance, the ticks read exactly.
        if height > 34:
            for q in (0.25, 0.5, 0.75):
                ty = y1 - (y1 - y0) * q
                ov.line(hx, ty, hx + bar_w, ty, "#05070a", 1)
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
        if self.cfg.name_bg:
            # A solid pill keeps a bright name legible over a bright wall. The
            # width is estimated from the mono font, which is close enough that
            # the pill never trails a long name.
            tw = max(26.0, len(name) * 6.2 + 8.0)
            ov.solid(x0 - 2, y0 - 20, x0 + tw, y0 - 3, "#0b0e12")
        ov.text(x0, y0 - 11, name, text_col, anchor="w", shadow=True)
        bits = self._bits(e)
        if bits and height > 34:
            ov.text(x0, y0 - (33 if self.cfg.name_bg else 22), " ".join(bits),
                    colour, anchor="w", shadow=True)

    def _bits(self, e):
        """Short flags, only for data that exists this frame."""
        bits = []
        if e.friendly:
            bits.append("TM")
        if e.spotted == 1:
            bits.append("V")
        if e.dormant:
            bits.append("D")
        flags = e.flags or {}
        if flags.get("scoped"):
            bits.append("S")
        if flags.get("defusing"):
            bits.append("DF")
        if flags.get("defuser"):
            bits.append("K")
        if flags.get("helmet"):
            bits.append("H")
        if flags.get("flashed"):
            bits.append("F")
        return bits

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
        """A chevron clamped to the screen edge, pointing at a body behind."""
        dx = e.origin[0] - eye[0]
        dy = e.origin[1] - eye[1]
        want_yaw = math.degrees(math.atan2(dy, dx))
        rel = math.radians(norm_deg(want_yaw - ang[1]))
        # Direction on screen: sin(rel) right, -cos(rel) up, so the arrow sits
        # where the body would be if the frustum wrapped around the screen.
        ux, uy = math.sin(rel), -math.cos(rel)
        cx, cy = w * 0.5, h * 0.5
        mx, my = w * 0.5 - 26.0, h * 0.5 - 26.0
        scale = min(mx / abs(ux) if abs(ux) > 1e-6 else 1e9,
                    my / abs(uy) if abs(uy) > 1e-6 else 1e9)
        px, py = cx + ux * scale, cy + uy * scale
        colour = rgb(self.cfg.colour("col_target" if e.index == self.aim.target
                                     else "col_enemy"))
        size = 7.0
        # Triangle points along the screen direction, not always straight up.
        tipx, tipy = px + ux * size, py + uy * size
        bx, by = px - ux * size * 0.6, py - uy * size * 0.6
        nx, ny = -uy * size * 0.6, ux * size * 0.6
        self.ov.poly([(tipx, tipy), (bx + nx, by + ny), (bx - nx, by - ny)],
                     colour)

    def _bomb(self, w, h):
        bomb = None
        try:
            bomb = self.g.read_bomb()
        except Exception:
            bomb = None
        if not bomb:
            return
        left, defuse_left, defused, being = bomb
        ov = self.ov
        col = rgb(self.cfg.colour("col_target"))
        if defused:
            ov.text(w * 0.5, 26, "C4  DEFUSED", col, anchor="center",
                    shadow=True, size=12)
            return
        text = f"C4  {left:0.0f}s"
        if being:
            text += f"   defuse {defuse_left:0.1f}s"
        ov.text(w * 0.5, 26, text, col, anchor="center", shadow=True, size=12)
        if being and defuse_left > 0.0:
            # A five-second defuse is the common case; without the kit it is
            # ten, so the bar is an estimate and labelled by the countdown.
            frac = max(0.0, min(1.0, 1.0 - defuse_left / 10.0))
            bw = 120.0
            bx = w * 0.5 - bw * 0.5
            ov.fill(bx, 34, bx + bw, 38, "#0b0d10")
            ov.fill(bx, 34, bx + bw * frac, 38, "#5fa8ff")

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

        def plot(wx, wy):
            dx = wx - eye[0]
            dy = wy - eye[1]
            fwd = (dx * cy_ + dy * sy_) * 0.01905
            right = (dx * sy_ - dy * cy_) * 0.01905
            return cx + right * scale, cy - fwd * scale

        if cfg.radar_cone:
            # The view wedge, from the live lens rather than a fixed guess.
            if cfg.radar_rotate:
                vx, vy = 0.0, -1.0
            else:
                yr = math.radians(ang[1])
                vx, vy = -math.sin(yr), -math.cos(yr)
            base = math.atan2(vy, vx)
            half = math.radians(min(80.0,
                                    math.degrees(math.atan(self.g.view_tans()[0]))))
            for side in (-1, 1):
                a = base + side * half
                ov.line(cx, cy, cx + math.cos(a) * (r - 5),
                        cy + math.sin(a) * (r - 5), "#202733", 1)

        for e in ents:
            if e.origin is None:
                continue
            px, py = plot(e.origin[0], e.origin[1])
            if (px - cx) ** 2 + (py - cy) ** 2 > (r - 3) ** 2:
                continue
            col = (cfg.colour("col_target") if e.index == self.aim.target
                   else cfg.colour("col_team") if e.friendly
                   else cfg.colour("col_enemy"))
            ov.oval(px - 2.5, py - 2.5, px + 2.5, py + 2.5, "", 0,
                    fill=rgb(col))
            # Height: a short tick up for above us, down for below. The radar is
            # top-down, so without it a body on a different floor reads as a
            # body around the corner.
            dz = e.origin[2] - eye[2]
            if abs(dz) > 80.0:
                tick = -3.0 if dz > 0 else 3.0
                ov.line(px, py, px, py + tick, rgb(col), 1)

        if cfg.radar_bomb:
            bpos = getattr(self.g, "bomb_pos", None)
            if bpos:
                px, py = plot(bpos[0], bpos[1])
                d = math.hypot(px - cx, py - cy)
                if d > r - 6:
                    px = cx + (px - cx) * (r - 6) / d
                    py = cy + (py - cy) * (r - 6) / d
                pulse = 0.5 + 0.5 * math.sin(time.monotonic() * 6.0)
                col = rgb(cfg.colour("col_target"))
                ov.oval(px - 4, py - 4, px + 4, py + 4, col, 1,
                        fill=col if pulse > 0.5 else "")
                ov.text(px, py - 9, "C4", col, anchor="center", shadow=True)

        ov.oval(cx - 3, cy - 3, cx + 3, cy + 3, "", 0, fill="#dfe6f2")
        ov.text(cx, cy - r - 10, "radar", rgb(cfg.colour("col_text")),
                anchor="center", shadow=True)

    def _spectators(self, w, h):
        """Who is watching us, refreshed twice a second."""
        now = time.monotonic()
        if now - self._spec_at > 0.5:
            self._spec_at = now
            try:
                me, _team = self.g.local_player()
                self._spec = self.g.spectators(me) if me else []
            except Exception:
                self._spec = []
        if not self._spec:
            return
        ov = self.ov
        shown = self._spec[:6]
        x = 18.0
        y = h - 20.0 - len(shown) * 13.0
        ov.text(x, y - 4, f"spectators {len(self._spec)}",
                rgb(self.cfg.colour("col_target")), shadow=True)
        for i, name in enumerate(shown):
            ov.text(x, y + i * 13, name,
                    rgb(self.cfg.colour("col_text")), shadow=True)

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
