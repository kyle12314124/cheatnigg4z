"""Headless smoke: build the real overlay, the real renderer and the real panel,
draw a few frames against the demo game, then tear it all down.

This is the check a human would otherwise do by eye. If a canvas primitive is
misspelled, a colour string malformed or a menu page parented wrong, it throws
here instead of on a live match.
"""

import os
import sys
import time
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from platecore.config import Config
from platecore.demo import DemoGame
from platecore.esp import Renderer
from platecore.aim import Aim
from platecore.ui import Menu, Overlay, UI

cfg = Config(os.path.join(os.environ["TEMP"], "_smoke.ini"))

# every feature on at once: the widest path through the renderer
cfg.esp_on = True
cfg.box = True
cfg.box_style = 2
cfg.box_fill = True
cfg.skeleton = True
cfg.health = True
cfg.health_num = True
cfg.armour = True
cfg.names = True
cfg.distance = True
cfg.weapon = True
cfg.head_dot = True
cfg.eye_ray = True
cfg.vis_mode = 1
cfg.offscreen = True
cfg.radar = True
cfg.radar_rotate = True
cfg.crosshair = True
cfg.watermark = True
cfg.hit_marker = True
cfg.aim_on = True
cfg.aim_fov_draw = True

game = DemoGame()
aim = Aim(game, cfg)
overlay = Overlay(tk)
cfg.screen_w, cfg.screen_h = overlay.w, overlay.h
print(f"overlay {overlay.w}x{overlay.h}  key intact: {overlay.key_intact()}")

menu = Menu(tk, cfg, aim, game)
r = Renderer(game, cfg, overlay, aim, None)
menu.renderer = r

for tab, _title in menu.TABS:
    menu.show(tab)
    overlay.root.update()
print(f"tabs: {len(menu.TABS)}  pages: {len(menu.pages)}  "
      f"fields bound: {len(menu.vars) + len(menu.sliders) + len(menu.bind_labels)}")

for i in range(6):
    r.draw()
    overlay.root.update()
    time.sleep(0.02)
items = len(overlay.canvas.find_all())
print(f"frames drawn: 6  canvas items on the last one: {items}  bodies {r.drawn}")

# every style and visibility mode, then every colour, must survive a frame
for style in range(3):
    for vis in range(3):
        cfg.box_style, cfg.vis_mode = style, vis
        r.draw()
overlay.root.update()
print("all box styles x visibility modes: drawn")

for attr in ("col_enemy", "col_team", "col_target", "col_skeleton", "col_text"):
    setattr(cfg, attr, "ff00ff")
r.draw()
overlay.root.update()
print("palette override: drawn")

menu.tick_status()
print(f"status tab wrote {len(menu.status.cget('text'))} chars")

menu.sync(force=True)
menu.reset()
print("sync and reset: ok")

overlay.root.destroy()
try:
    os.remove(cfg.path)
except OSError:
    pass
print("SMOKE OK")
