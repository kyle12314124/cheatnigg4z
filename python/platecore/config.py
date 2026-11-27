"""plate.ini: one generic table, so adding a setting is one line.

`FIELDS` is the only place a setting exists. Load, save, defaults, the menu and
the reset button all read it, which is why the panel can never drift out of sync
with the file.
"""

from __future__ import annotations

import os

from .proc import key_down

# (attribute, ini key, kind, default)
FIELDS = [
    # -- esp -------------------------------------------------------------
    ("esp_on", "esp.on", "bool", True),
    ("box", "esp.box", "bool", True),
    ("box_style", "esp.box_style", "int", 1),        # 0 full, 1 corners, 2 both
    ("box_fill", "esp.fill", "bool", False),
    ("box_outline", "esp.outline", "bool", True),
    ("skeleton", "esp.skeleton", "bool", True),
    ("health", "esp.health", "bool", True),
    ("health_num", "esp.health_num", "bool", True),
    ("names", "esp.names", "bool", False),
    ("distance", "esp.distance", "bool", True),
    ("weapon", "esp.weapon", "bool", False),
    ("armour", "esp.armour", "bool", False),
    ("flags", "esp.flags", "bool", False),
    ("head_dot", "esp.head_dot", "bool", True),
    ("eye_ray", "esp.eye_ray", "bool", False),
    ("snaplines", "esp.snaplines", "bool", False),
    ("snapline_from", "esp.snapline_from", "int", 0),   # 0 bottom, 1 crosshair
    ("target_line", "esp.target_line", "bool", False),
    ("name_bg", "esp.name_bg", "bool", False),
    ("skeleton_health", "esp.skeleton_health", "bool", False),
    ("ammo", "esp.ammo", "bool", False),
    ("dist_fade", "esp.dist_fade", "bool", True),
    ("teammates", "esp.teammates", "bool", True),
    ("max_dist_m", "esp.max_dist_m", "float", 0.0),
    ("ghost_ms", "esp.ghost_ms", "float", 3000.0),
    ("vis_mode", "esp.vis", "int", 0),               # 0 all, 1 fade, 2 seen only
    ("offscreen", "esp.offscreen", "bool", False),
    ("ent_pitch", "esp.pitch", "float", 0.0),
    ("fov_override", "esp.fov", "float", 0.0),      # 0 = read it from the matrix
    ("esp_smooth", "esp.smooth", "float", 0.5),     # 0 = raw, 1 = heaviest ease
    ("vmatrix", "esp.vmatrix", "float", 0.0),       # offset the scan proved

    # -- radar -----------------------------------------------------------
    ("radar", "radar.on", "bool", False),
    ("radar_corner", "radar.corner", "int", 0),      # 0 tl 1 tr 2 bl 3 br
    ("radar_size", "radar.size", "float", 190.0),
    ("radar_zoom", "radar.zoom", "float", 1.6),
    ("radar_rotate", "radar.rotate", "bool", True),
    ("radar_bomb", "radar.bomb", "bool", True),
    ("radar_cone", "radar.cone", "bool", True),

    # -- aim -------------------------------------------------------------
    ("aim_on", "aim.on", "bool", False),
    ("aim_bind", "aim.bind", "int", 0x06),
    ("aim_fov_px", "aim.fov_px", "float", 280.0),
    ("aim_fov_draw", "aim.fov_draw", "bool", True),
    ("aim_smooth", "aim.smooth", "float", 1.0),
    ("aim_settle_px", "aim.settle_px", "float", 0.6),
    ("aim_max_step", "aim.max_step", "float", 90.0),
    ("aim_bone", "aim.bone", "int", 0),              # 0 head 1 neck 2 chest 3 pelvis
    ("aim_vis", "aim.vis", "bool", False),
    ("aim_rcs", "aim.rcs", "bool", True),
    ("aim_human", "aim.human", "float", 0.0),
    ("aim_lead_ms", "aim.lead_ms", "float", 0.0),
    ("aim_refocus", "aim.refocus", "bool", True),
    ("aim_flip_yaw", "aim.flip_yaw", "bool", False),
    ("aim_flip_pitch", "aim.flip_pitch", "bool", False),
    ("sens", "aim.sens", "float", 1.0),
    ("m_yaw", "aim.m_yaw", "float", 0.022),

    # -- trigger ---------------------------------------------------------
    ("trigger_on", "trigger.on", "bool", False),
    ("trigger_bind", "trigger.bind", "int", 0x05),
    ("trigger_px", "trigger.px", "float", 6.0),
    ("trigger_delay_ms", "trigger.delay_ms", "float", 25.0),
    ("trigger_burst", "trigger.burst", "int", 0),
    ("trigger_vis", "trigger.vis", "bool", False),

    # -- colours (rrggbb) -------------------------------------------------
    ("col_enemy", "col.enemy", "colour", "2ff375"),
    ("col_team", "col.team", "colour", "73b8ff"),
    ("col_target", "col.target", "colour", "ff4859"),
    ("col_skeleton", "col.skeleton", "colour", "e6e9f0"),
    ("col_text", "col.text", "colour", "f2f5fa"),

    # -- misc -------------------------------------------------------------
    ("crosshair", "misc.crosshair", "bool", False),
    ("watermark", "misc.watermark", "bool", True),
    ("hit_marker", "misc.hit_marker", "bool", True),
    ("spectators", "misc.spectators", "bool", False),
    ("stream_key", "misc.stream_key", "int", 0),
]

BY_KEY = {key: (attr, kind) for attr, key, kind, _d in FIELDS}
BY_ATTR = {attr: (key, kind) for attr, key, kind, _d in FIELDS}
DEFAULTS = {attr: default for attr, _k, _kind, default in FIELDS}

HEADER = "# plate.ini - written on exit (F2)\n"


class Config:
    def __init__(self, path: str):
        self.path = path
        for attr, _key, _kind, default in FIELDS:
            setattr(self, attr, default)
        self.screen_w = 1920
        self.screen_h = 1080
        self.load()

    # -- disk -------------------------------------------------------------

    def load(self):
        if not os.path.exists(self.path):
            self.save()
            return
        with open(self.path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                parts = line.split(None, 1)
                if len(parts) < 2 or parts[0] not in BY_KEY:
                    continue
                attr, kind = BY_KEY[parts[0]]
                raw = parts[1].strip()
                try:
                    if kind == "bool":
                        setattr(self, attr, bool(int(raw, 0)))
                    elif kind == "int":
                        setattr(self, attr, int(raw, 0))
                    elif kind == "float":
                        setattr(self, attr, float(raw))
                    else:
                        setattr(self, attr, raw.strip('"').lstrip("#")[:6].lower())
                except ValueError:
                    continue
        # A 200 m ceiling is a real position, 200 is not: the old build wrote
        # this as a plain number and an aim range of 0 means "unlimited".
        self.aim_fov_px = max(1.0, self.aim_fov_px)

    def save(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(HEADER)
            for attr, key, kind, _default in FIELDS:
                value = getattr(self, attr)
                if kind == "bool":
                    handle.write(f"{key} {int(bool(value))}\n")
                elif kind == "int":
                    handle.write(f"{key} {int(value)}\n")
                elif kind == "float":
                    handle.write(f"{key} {float(value):.4g}\n")
                else:
                    handle.write(f"{key} {value}\n")

    # -- helpers ----------------------------------------------------------

    def reset(self):
        for attr, value in DEFAULTS.items():
            setattr(self, attr, value)

    def colour(self, attr: str):
        """An 'rrggbb' string as a 0..1 tuple."""
        raw = getattr(self, attr, "ffffff")
        try:
            return (int(raw[0:2], 16) / 255.0, int(raw[2:4], 16) / 255.0,
                    int(raw[4:6], 16) / 255.0)
        except (ValueError, IndexError):
            return (1.0, 1.0, 1.0)

    def bind_down(self) -> bool:
        return key_down(self.aim_bind)