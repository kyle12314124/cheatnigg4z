"""A synthetic match: same interface as Game, no process.

It exists so the overlay, the projection, the skeleton, the radar, the ghost
boxes and the panel can all be checked on a machine with no CS2 running. If the
boxes drift across the screen here, the drawing half is fine and anything wrong
later is a read.
"""

from __future__ import annotations

import math
import time

from .game import Entity, HEAD, L_ELBOW, L_FOOT, L_HAND, L_HIP, L_KNEE, L_SHLDR, \
    NECK, PELVIS, R_ELBOW, R_FOOT, R_HAND, R_HIP, R_KNEE, R_SHLDR, SPINE1, \
    SPINE2, SPINE3
from .mathx import project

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

DEMO_WEAPONS = ("ak47", "awp", "m4a4", "deagle")
DEMO_NAMES = ("vitaliy", "s1mple", "ropz", "niKo")


class _Reads:
    def __init__(self):
        self.reads = 0
        self.failed = 0


class DemoGame:
    def __init__(self):
        self.t0 = time.monotonic()
        self.pitch = 0x70
        self.pawn_locked = True
        self.p = _Reads()
        self.cands = [Entity(200 + i, 0x1000 + i) for i in range(4)]
        self.ctrls = []
        self.raw_client = 4
        self.names = {}

    @property
    def pitch_in_use(self) -> int:
        return 0x70

    def list_root(self):
        return 0x7FF000000000

    def entity(self, _idx: int) -> int:
        return 0

    def local_player(self):
        return 0x1000, 2

    def camera(self, me: int, recoil_scale: float = 1.0):
        t = time.monotonic() - self.t0
        return (0.0, 0.0, 64.0), (0.0, 22.0 * math.sin(t * 0.35), 0.0)

    def eye_angles(self, _pawn: int):
        return (0.0, 0.0, 0.0)

    def view_tans(self):
        return (1.0 / 0.75, 0.75)

    def frame_start(self):
        pass

    def view_proj(self):
        return None

    def layout_tier(self):
        return "demo"

    def fov_source(self):
        return "demo"

    def view_camera(self):
        me, _team = self.local_player()
        return self.camera(me, 0.0) if me else None

    def world_to_screen(self, eye, ang, point, w, h):
        return project(eye, ang, point, w, h, tans=self.view_tans())

    def read_punch(self, _pawn: int):
        return None

    def read_bomb(self):
        return None

    def apply_vision(self, ents, cam, w: int, h: int,
                     hold: float | None = None, me: int = 0) -> None:
        """The real gate's contract, minus the memory: a body on screen is
        spotted. The demo already cycles `spotted` itself, so it only has to
        keep anything inside the frame aimable. `hold` and `me` are accepted and
        ignored: the demo has no PVS and nobody is ever dead in it."""
        for e in ents:
            p = self.world_to_screen(cam[0], cam[1], e.head, w, h) if cam else None
            if p and 0 <= p[0] <= w and 0 <= p[1] <= h:
                e.spotted = 1

    def snapshot(self, team: int, me: int, include_team: bool = True,
                 need_spotted: bool = False, need_weapon: bool = False,
                 need_armour: bool = False):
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
            e.name = DEMO_NAMES[i]
            e.spotted = 1 if (i % 2 == 0) else int(t % 3.0) > 1
            origin = (500.0 + i * 140.0,
                      -260.0 + i * 150.0 + 40.0 * math.sin(t + i), 0.0)
            e.origin = origin
            e.head = (origin[0], origin[1], origin[2] + 72.0)
            e.bones = {b: (origin[0] + o[0], origin[1] + o[1], origin[2] + o[2])
                       for b, o in BONE_SHAPE.items()}
            e.eye = e.head
            e.eye_ang = (0.0, 30.0 * math.sin(t * 0.7 + i), 0.0)
            e.armour = 100 - i * 20
            e.weapon = DEMO_WEAPONS[i]
            out.append(e)
        if not include_team:
            out = [e for e in out if not e.friendly]
        return out, []
