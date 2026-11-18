"""The solver: where to move the mouse, and when to click.

Two details keep it from feeling like it is fighting itself:

* one correction per game frame - the eye angle only changes after the game
  consumes the previous mouse delta, so correcting again against the same stale
  reading stacks moves and overshoots;
* the degrees-per-count ratio is measured from the angle change the move
  actually produced, so a sensitivity that does not match the game corrects
  itself instead of overshooting every frame.
"""

from __future__ import annotations

import math
import random
import threading
import time

from .game import AIM_BONES, HEAD, NECK
from .mathx import angles_to, norm_deg
from .proc import click, key_down, move_mouse


def aim_counts(eye, ang, target, dpp, smooth=1.0, max_step=90.0,
               flip_yaw=False, flip_pitch=False):
    """Mouse counts that bring view angle `ang` onto world point `target`.

    Sign convention, which is the whole point of this function being pure and
    checkable without a game: with the engine's left-handed yaw (forward is
    cos/sin of yaw, the right vector is `(sin yaw, -cos yaw)`), turning **right**
    *decreases* yaw, so a target on the right needs negative dx. Getting this
    backwards is what makes an aimbot turn away from the target it locked.

    Pitch is positive downward and mouse `dy` positive is also downward, so the
    pitch term keeps its sign.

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
    dx, dy, dz = out[0] - head[0], out[1] - head[1], out[2] - head[2]
    return head if math.sqrt(dx * dx + dy * dy + dz * dz) > 64.0 else out


def frame_smooth(smooth: float, frame: float) -> float:
    """`smooth` corrected for the measured frame time, 60 Hz baseline.

    `smooth` divides each correction, and a correction happens once per rendered
    frame: smooth 4 removes a quarter of the error every frame, so the same
    slider converges five times faster at 300 fps than at 60. That is not a
    preference, it is a unit error, and it makes every tuned lock time a lie the
    moment the frame rate changes. Scaling by the frame time keeps one setting
    meaning one speed.
    """
    if smooth <= 1.0:
        return smooth
    speed = min(4.0, max(0.25, frame * 60.0))
    return max(1.0, min(40.0, smooth / speed))


def aim_point_for(entity, level: int):
    """The bone this build aims at, falling back along the chain when a skeleton
    is partial: head, then neck, then chest, then pelvis."""
    chain = AIM_BONES[max(0, min(len(AIM_BONES) - 1, level))]
    for bone in chain:
        point = entity.bones.get(bone)
        if point:
            return point
    return entity.head


def humanise(dx: float, dy: float, amount: float):
    """Hold back a fraction of the correction at random.

    A solver that lands on the same pixel every frame is a solver that reads as a
    machine. `amount` 0 is exact, 1 is sloppy enough to miss."""
    if amount <= 0.0:
        return dx, dy
    keep = 1.0 - random.random() * min(1.0, amount) * 0.5
    jitter = amount * 1.2
    return (dx * keep + random.uniform(-jitter, jitter),
            dy * keep + random.uniform(-jitter, jitter))


class Aim:
    """Target by screen distance to the crosshair, then move by the degree delta
    at the game's own sensitivity."""

    def __init__(self, game, cfg):
        self.g = game
        self.cfg = cfg
        self.stop = threading.Event()
        self.last_px = 0.0
        self.target = -1
        self.list_n = 0
        self.moves = 0
        self.clicks = 0
        self.last_click = 0.0
        self.burst_left = 0
        self.sent_ang = None
        self.sent_dx = 0
        self.sent_at = None           # when the last correction was sent
        self.last_dx = 0
        self.last_dy = 0
        self.dpp = 0.0
        self.focus_hook = None
        self._gate = False            # aim_vis actually in force this tick
        self._gate_prev: bool | None = None   # last value, for toggle detection
        self.seen_n = -1              # bodies passing the gate, -1 when it is off
        self.unknown_n = -1           # bodies whose visibility read was untrusted
        self.lead: dict[int, tuple] = {}
        self.hit_flash = 0.0          # monotonic time of the last trigger click

    def run(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:
                pass
            time.sleep(0.004)

    # -- target selection -------------------------------------------------

    def _learn_mask(self, ents, cam, w, h):
        """Teach the game layer which spotted-mask bit is us.

        `bSpotted` is set when **any** teammate sees a body, which is why a gate
        on it lets you lock someone your teammate found across the map. The
        per-player answer is the mask, and the bit is found by correlation: our
        own bit can only be set for a body inside our own frustum, while a
        teammate's bit is set for bodies anywhere. So a set bit on a body we are
        looking at votes for that slot, a set bit on a body behind us votes
        against it.
        """
        g = self.g
        if not g.off.get("spotted_bSpottedByMask"):
            return
        eye, ang = cam
        for e in ents:
            mask = getattr(e, "mask", (0, 0))
            if e.spotted != 1 or not (mask[0] or mask[1]):
                continue
            inside = g.on_screen(e, (eye, ang), w, h)
            for slot in range(64):
                word = mask[1] if slot >= 32 else mask[0]
                if word & (1 << (slot % 32)):
                    g.vote_slot(slot, 1 if inside else -1)

    def _vision_gated(self) -> bool:
        """Is the aim allowed to refuse a body it cannot see?

        The decision itself lives in `Game.apply_vision`, which trusts the
        engine's per-player spotted bit when it is learned and falls back to our
        own frame when it is not. So the gate is worth having whenever the
        setting is on: it can no longer be a switch that refuses everybody
        because an offset went stale, which is exactly what it was doing - every
        body read 0, so nothing was ever aimable with it on."""
        return bool(self.cfg.aim_vis)

    def pick(self, ents, eye, ang, w, h, fov_px):
        """The enemy closest to the crosshair, in pixels.

        The same projection the ESP draws with, so the fov circle means exactly
        what it looks like: a pixel radius around the crosshair, at whatever
        zoom the camera is at right now."""
        cx, cy = w * 0.5, h * 0.5
        best, best_d = None, max(1.0, fov_px) ** 2
        for e in ents:
            if self._gate and e.spotted == 0:
                continue
            point = aim_point_for(e, self.cfg.aim_bone)
            p = self.g.world_to_screen(eye, ang, point, w, h)
            if p is None:
                continue
            d = (p[0] - cx) ** 2 + (p[1] - cy) ** 2
            if d < best_d:
                best, best_d = e, d
        return best, math.sqrt(best_d) if best else 0.0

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
        # Dead is not aimable. The corpse still has an eye position and an eye
        # angle, so without this the solver keeps pulling the mouse around while
        # spectating - the camera bug's noisy twin.
        if self.g.p.i32(me + self.g.off.m_iHealth) <= 0:
            self.target = -1
            self.last_px = 0.0
            self.sent_ang = None
            self.burst_left = 0
            return
        # The pixel test has to use the same lens the frame was drawn with, or
        # the fov circle and the target it picks disagree while scoped.
        view = self.g.view_camera() or cam
        w, h = cfg.screen_w, cfg.screen_h
        now = time.monotonic()

        self._gate = self._vision_gated()
        # The gate was turned on or off: the measurements were about the other
        # setting, so they are not evidence for this one.
        if self._gate_prev is not None and self._gate != self._gate_prev:
            self.g.vision_reset()
        self._gate_prev = self._gate
        need_vis = self._gate or (cfg.trigger_on and cfg.trigger_vis)
        ents, _drops = self.g.snapshot(team, me, include_team=False,
                                       need_spotted=need_vis)
        self.list_n = len(ents)
        if need_vis:
            # Learn on the engine flag first, then replace it with the decision
            # the gate actually uses: once apply_vision has run, `spotted` is our
            # answer, not the engine's, so it must not be fed back as evidence.
            self._learn_mask(ents, view, w, h)
            # hold=0.0: the aim gets today's frame, not a tail. A body that has
            # left the screen is not a target, however recently it was one.
            self.g.apply_vision(ents, view, w, h, hold=0.0, me=me)
        self.seen_n = sum(1 for e in ents if e.spotted == 1) if self._gate else -1
        self.unknown_n = sum(1 for e in ents if e.spotted < 0) if self._gate else -1

        e, px = self.pick(ents, view[0], view[1], w, h, cfg.aim_fov_px)
        if e is None:
            self.target = -1
            self.last_px = 0.0
            self.sent_ang = None
            self.burst_left = 0
            return
        self.target = e.index
        self.last_px = px

        # Remember when the head actually moved, so lead is measured against the
        # real bone-update gap rather than the polling rate.
        prev = self.lead.get(e.pawn)
        if prev is None or prev[0] != e.head:
            old = prev
            if len(self.lead) > 64:
                self.lead.clear()
            self.lead[e.pawn] = (e.head, now)
            prev = old                 # lead is measured from the previous move
        target = lead_point(prev, aim_point_for(e, cfg.aim_bone), now,
                            cfg.aim_lead_ms)

        self._trigger(e, px, now)

        if not cfg.aim_on or not cfg.bind_down():
            self.sent_ang = None
            return
        if px <= cfg.aim_settle_px:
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
        # multiplies the move and reads as the aim hunting back.
        if self.sent_ang is not None and ang == self.sent_ang:
            return

        # The solver has to aim from the same camera the boxes are drawn with.
        # The view matrix already contains the recoil punch, so adding it again
        # would double it - which is exactly what a spray looked like: boxes
        # tracking the true view, and the aim chasing them from a camera that
        # was a whole punch behind.
        if self.g.view_proj() is not None:
            solve_ang = view[1]
        elif cfg.aim_rcs:
            punch = self.g.read_punch(me)
            solve_ang = ((ang[0] + punch[0], ang[1] + punch[1], 0.0)
                         if punch else ang)
        else:
            solve_ang = ang

        dpp = self.dpp or max(0.0005, cfg.sens * cfg.m_yaw)
        # A per-frame fraction is only the same speed at one frame rate; see
        # frame_smooth. The frame time is the gap since the last correction, not
        # the gap since the last tick, because the ticks in between do nothing.
        frame = 1.0 / 60.0
        if (self.sent_ang is not None and self.sent_at is not None
                and 0.001 < now - self.sent_at < 0.25):
            frame = now - self.sent_at
        smooth = frame_smooth(cfg.aim_smooth, frame)
        dx, dy, d_yaw, d_pitch = aim_counts(eye, solve_ang, target, dpp,
                                            smooth, cfg.aim_max_step,
                                            cfg.aim_flip_yaw, cfg.aim_flip_pitch)
        dx, dy = humanise(dx, dy, cfg.aim_human)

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
        self.sent_at = now
        self.sent_dx = ix
        self.last_dx, self.last_dy = ix, iy

    # -- trigger ----------------------------------------------------------

    def _trigger(self, entity, px, now):
        cfg = self.cfg
        if not cfg.trigger_on or not key_down(cfg.trigger_bind):
            self.burst_left = 0
            return
        if cfg.trigger_vis and entity.spotted == 0:
            return
        if px > cfg.trigger_px:
            return
        if now - self.last_click < cfg.trigger_delay_ms / 1000.0:
            return
        if cfg.trigger_burst:
            if self.burst_left <= 0:
                self.burst_left = int(cfg.trigger_burst)
            if self.burst_left <= 0:
                return
        self.last_click = now
        self.hit_flash = now
        self.clicks += 1
        click()
        if cfg.trigger_burst:
            self.burst_left -= 1
