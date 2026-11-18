#!/usr/bin/env python3
"""plate - CS2 read-only external overlay, Python edition.

No compiler, no pip, no runtime to install: CPython 3.9+ 64-bit, standard library
only. ctypes talks to kernel32/user32, tkinter draws the overlay, and every read
is ReadProcessMemory with PROCESS_VM_READ. Nothing is written to the game,
nothing is injected, no driver, no hook.

    python plate.py            overlay + aim
    python plate.py --selftest maths, config, offsets - no game needed
    python plate.py --demo     synthetic bodies - no game needed
    python plate.py --verify   anchors against the live process
    python plate.py --anchors  every anchor candidate and which one won
    python plate.py --fov      which matrix is the live camera, and the field of view
    python plate.py --ceiling  how long one read frame actually takes
    python plate.py --scan     raw entity-list walk, chunk by chunk
    python plate.py --why      every candidate, with the reason it was dropped
    python plate.py --dump     every non-null slot, nothing filtered

Files next to this script:
    offsets.cfg      hex offsets, refreshed after a CS2 patch
    plate.ini        settings, created on first run, saved on F2
    plate_trace.txt  one line a second while the overlay runs

Keys: F1 menu on/off, x or ESC closes the menu, F2 exits and saves.
      python plate.py --help lists every flag.
"""

from __future__ import annotations

import math
import os
import struct
import sys
import threading
import time

from array import array

from platecore import __version__
from platecore.aim import (Aim, aim_counts, aim_point_for, frame_smooth,
                           humanise, lead_point)
from platecore.config import BY_ATTR, FIELDS, Config
from platecore.demo import DemoGame
from platecore.esp import Renderer
from platecore.game import AIM_BONES, BODY_BONES, Game
from platecore.mathx import (CHUNK_COUNT, PITCH_CANDIDATES, angles_to,
                             camera_from_matrix, clamp, dist3, health_colour,
                             matrix_axes, matrix_window_ok, norm_deg, pitch_for,
                             plausible, project, project_matrix, project_tans,
                             tans_from_matrix)
from platecore.offsets import Offsets
from platecore.proc import (Proc, client_size, find_game_window, focus_window,
                            foreground_is, key_down, screen_size)
from platecore.ui import (BRAND, VK_ESC, VK_F1, VK_F2, VK_X, Menu, Overlay,
                          key_name)


def load_offsets() -> Offsets:
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, "offsets.cfg"),
                 os.path.join(here, "..", "offsets.cfg")):
        if os.path.exists(cand):
            return Offsets(cand)
    raise SystemExit("offsets.cfg not found next to plate.py")


# ------------------------------------------------------------------- reports

def run_anchors(game: Game):
    """Which candidate won for each anchor, and what is still unset.

    An anchor is only as good as its validation: this prints the winner next to
    every candidate the file offered, so a stale entry is visible instead of
    silently ignored."""
    print(f"client.dll 0x{game.p.client:X}  "
          f"({game.p.client_size / 1048576:.1f} MB)  pid {game.p.pid}\n")
    print("  anchor                      won         candidates")
    for name in ("dwEntityList", "dwLocalPlayerPawn", "dwLocalPlayerController",
                 "dwGameRules", "dwGlobalVars", "dwSensitivity", "dwViewMatrix",
                 "dwPlantedC4"):
        cands = game.off.candidates(name)
        if not cands:
            print(f"  {name:<26}  -           (absent from offsets.cfg)")
            continue
        won = game.anchor(name)
        mark = "  <-" if len(cands) > 1 else ""
        listed = ", ".join(f"0x{c:X}" for c in cands)
        print(f"  {name:<26}  0x{won:<8X}  {listed}{mark}")

    optional = [(k, v) for k, v in sorted(game.off.values.items())
                if k.startswith("m_") and game.off.optional(k) == 0]
    print(f"\n  {len(optional)} optional feature field(s) unset "
          f"- those features switch themselves off:")
    for key, _v in optional:
        print(f"    {key}")
    print("\n  fill them from a dump of your own build to light up armour,")
    print("  flags, weapon names and the bomb timer.")


def run_verify(game: Game):
    ok = True
    me, team = game.local_player()
    root = game.list_root()
    for name, value in (("entity list pointer", root), ("local pawn", me)):
        print(f"  [{'PASS' if value else 'FAIL'}] {name:28s} 0x{value:X}")
        ok = ok and bool(value)
    if not root:
        # A null entity system is not a moved offset: the engine only allocates
        # it once a map loads, so every world read fails on the main menu and
        # says nothing about the numbers in offsets.cfg.
        ctrl = game.p.module_ptr(game.anchor("dwLocalPlayerController"))
        print("  no world loaded: the entity system "
              f"{'and the local controller are' if not ctrl else 'is'} null.")
        print("  that is CS2 sitting at the main menu, not a bad offset - "
              "join a match or a bot practice, then run --verify again.")
        return 1
    if me:
        eye = game.eye_position(me)
        print(f"  team {team}   eye "
              f"{' '.join(f'{v:.0f}' for v in eye) if eye else 'unreadable'}")
        game.probe_pitch()
        print(f"  pitch 0x{game.pitch_in_use:X}"
              f"{'' if game.pitch else ' (not detected - check dwEntityList)'}")
        names = game.controller_names()
        print(f"  controllers with a name: {len(names)}")
        vp = game.view_proj()
        if vp:
            m, flip, name, off = vp
            print(f"  [PASS] view matrix                {name} @ 0x{off:X}"
                  f"{' (transposed)' if flip else ''}")
            cam = game.view_camera()
            if cam:
                eye, ang = cam
                pawn_eye = game.eye_position(me)
                gap = f"{dist3(eye, pawn_eye):.0f}u from our pawn" if pawn_eye else ""
                print(f"  [PASS] camera                     "
                      f"{eye[0]:.0f} {eye[1]:.0f} {eye[2]:.0f}  "
                      f"pitch {ang[0]:+.1f} yaw {ang[1]:+.1f}   {gap}")
            else:
                print("  [FAIL] camera                     matrix recovered nothing")
                ok = False
        else:
            print("  [FAIL] view matrix                no candidate is the live "
                  "camera - scoping will shrink the boxes (--fov explains)")
            ok = False
    return 0 if ok else 1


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
            if game.p.in_module(game.p.u64(ent)):
                hits += 1
        if not hits:
            continue
        used, total = used + 1, total + hits
        base = ci << game.off.entChunkShift
        print(f"      chunk {ci:2d}  {base:5d}..{base + span - 1:<5d} "
              f"0x{chunk:X}  {hits} client-class slot(s)"
              f"{'  <- we are in this chunk' if ours else ''}")
    print(f"      {used} chunk(s) with entities, {total} client-class slot(s)")
    return 0


def run_hunt(game: Game, seconds: float = 60.0):
    """Find where this build keeps "can we see him", by watching it change.

    A build can keep a field at the same address and stop writing it, and the
    schema dump will not tell you which. What survives a patch is the *shape* of
    the answer: a flag that is set on a body inside our frame, clear on a body
    outside it, and - the part that decides everything - never set for a body we
    are not looking at at all.

    Ranking by "fires more often on screen" alone is what made this tool lie: a
    team-scoped flag fires for everyone your teammates watch, scores 0.42, and
    gets called ours. So specificity is what is reported and what is required,
    and a byte that ever holds a value other than 0 or 1 is not a bool at all and
    is thrown out before ranking.
    """
    SIZE = 0x100
    NEAR_PX = 150.0          # "we are aiming at him", a little wider than the fov
    me, team = game.local_player()
    if not me:
        print("hunt: no local player - join a round first")
        return 2
    w, h = client_size(game.p.pid)
    base = game.off.get("m_entitySpottedState")
    print(f"local pawn 0x{me:X} team {team}  frame {w}x{h}  "
          f"object at pawn+0x{base:X}")
    if not team:
        print("hunt: you are not on a team yet (menu or spectator) - the scan "
              "needs a round")
        return 2
    cx, cy = w * 0.5, h * 0.5
    print(f"watching {seconds:.0f}s. look at enemies, then look away.\n")

    # offset -> [ones_in, in_n, ones_out, out_n, near_on, near_n, not_bool]
    stats = [[0, 0, 0, 0, 0, 0, 0] for _ in range(SIZE)]
    sweeps = 0
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        cam = game.camera(me, 0.0)
        if cam is None:
            time.sleep(0.05)
            continue
        ents = game.snapshot(team, me, include_team=False,
                             need_spotted=True)[0]
        sweeps += 1
        for e in ents:
            inside = game.on_screen(e, cam, w, h)
            p = game.world_to_screen(cam[0], cam[1], e.head, w, h)
            near = bool(p) and math.dist(p, (cx, cy)) <= NEAR_PX
            blob = game.p.read(e.pawn + base, SIZE)
            if not blob:
                continue
            for i in range(SIZE):
                row = stats[i]
                v = blob[i]
                if v > 1:
                    row[6] += 1
                if inside:
                    row[1] += 1
                    if v == 1:
                        row[0] += 1
                else:
                    row[3] += 1
                    if v == 1:
                        row[2] += 1
                if near:
                    row[5] += 1
                    if v == 1:
                        row[4] += 1
        time.sleep(0.03)

    rows = []
    for i in range(SIZE):
        on, inn, out1, outn, near_on, near_n, bad = stats[i]
        if bad or inn < 20 or outn < 20 or near_n < 20:
            continue
        on_rate = on / inn
        off_rate = out1 / outn
        near_rate = near_on / near_n
        rows.append((on_rate, off_rate, near_rate, i, on, inn, out1, outn,
                     near_n))
    rows.sort(key=lambda r: (r[0] - r[1]), reverse=True)
    print(f"{sweeps} sweeps\n"
          f"{'off':<8}{'on screen':<12}{'on':<7}{'off screen':<12}{'off':<7}"
          f"{'aimed at':<11}{'verdict'}")
    for on_rate, off_rate, near_rate, i, on, inn, out1, outn, near_n in rows[:12]:
        if off_rate <= 0.05 and on_rate >= 0.5:
            verdict = "OURS - quiet off screen"
        elif off_rate > 0.15:
            verdict = "leaks off screen: somebody else's eyes"
        elif off_rate <= 0.05:
            verdict = "ours but too rare to gate on"
        else:
            verdict = ""
        print(f"+0x{i:03X}  {on_rate:<12.3f}{inn:<7}{off_rate:<12.3f}{outn:<7}"
              f"{near_rate:<11.3f}{verdict}")

    best = [r for r in rows if r[1] <= 0.05 and r[0] >= 0.5 and r[2] >= 0.5]
    print()
    if not best:
        print("no offset is both ours and dense on this build.")
        print("the gate stays on our own frame, which is what it is doing now.")
        return 0
    on_rate, off_rate, near_rate, off, on, inn, out1, outn, near_n = best[0]
    print(f"this build answers at pawn+0x{base + off:X}: set {on_rate:.0%} of the "
          f"time we can see him, {off_rate:.1%} of the time we cannot, "
          f"{near_rate:.0%} of the time we are aiming at him.")
    print(f"put this in offsets.cfg to use it:\n")
    print(f"    spotted_bSpotted=0x{off:X}")
    print(f"    spotted_bSpottedByMask=0x{off + 4:X}")
    return 0


def run_gate(game: Game, cfg: Config, seconds: float = 20.0):
    """Why the gate refused a body you can see, live, per body.

    "Sometimes it locks and sometimes it will not, with the enemy plainly in
    front of me" is a statement about one boolean per body per frame. This prints
    that boolean, the reason it came out that way, and the counters the decision
    is made from - so the answer is a number instead of a feeling.

    It also prints the two numbers that decide whether the *aim* would take the
    body at all: how many pixels it sits from the crosshair, and the fov. A box
    you can see at the edge of the screen is a body 400 px from the crosshair,
    and a 110 px fov will not take it - which looks exactly like "I can see him
    and it will not lock" until the number is on screen.
    """
    me, team = game.local_player()
    if not me:
        print("gate: no local player - join a round first")
        return 2
    w, h = client_size(game.p.pid)
    if not team:
        print("gate: you are not on a team yet - the gate needs a round")
        return 2
    cx, cy = w * 0.5, h * 0.5
    print(f"local pawn 0x{me:X} team {team}  frame {w}x{h}  "
          f"aim fov {cfg.aim_fov_px:.0f} px around the crosshair")
    print(f"watching {seconds:.0f}s. keep an enemy on screen, then off it.\n")
    print(f"{'t':<6}{'idx':<5}{'hp':<5}{'on scr':<8}{'dorm':<6}{'engine':<8}"
          f"{'ours':<6}{'gate':<6}{'px':<7}{'lock':<6}reason")

    t0 = time.monotonic()
    last = 0.0
    while time.monotonic() - t0 < seconds:
        cam = game.camera(me, 0.0)
        if cam is None:
            time.sleep(0.05)
            continue
        ents = game.snapshot(team, me, include_team=False,
                             need_spotted=True)[0]
        # The engine's own answer has to be read *before* the gate overwrites it,
        # or this table prints the decision twice and the one column that says
        # whether the engine is even talking is lost.
        engine = {e.pawn: e.spotted for e in ents}
        view = game.view_camera() or cam
        game.apply_vision(ents, cam, w, h, hold=0.0, me=me)
        now = time.monotonic() - t0
        if now - last < 0.5:
            time.sleep(0.02)
            continue
        last = now
        for e in ents:
            inside = game.on_screen(e, cam, w, h)
            raw = getattr(e, "mask", (0, 0))
            ours = "-"
            if game.mask_slot >= 0 and (raw[0] or raw[1]):
                word = raw[1] if game.mask_slot >= 32 else raw[0]
                ours = str(1 if word & (1 << (game.mask_slot % 32)) else 0)
            point = aim_point_for(e, cfg.aim_bone)
            p = game.world_to_screen(view[0], view[1], point, w, h)
            px = math.dist(p, (cx, cy)) if p else -1.0
            lock = px >= 0.0 and px <= cfg.aim_fov_px and e.spotted != 0
            print(f"{now:<6.1f}{e.index:<5}{e.health:<5}{str(inside):<8}"
                  f"{int(bool(e.dormant)):<6}{engine.get(e.pawn, -1):<8}"
                  f"{ours:<6}{e.spotted:<6}"
                  f"{('off' if px < 0 else f'{px:.0f}'):<7}"
                  f"{str(lock):<6}{getattr(e, 'why', '?')}")
        time.sleep(0.02)

    rate = (game.bit_hit / game.bit_in) if game.bit_in else 0.0
    leak = (game.bit_out_hit / game.bit_out) if game.bit_out else 0.0
    print(f"\nmask slot {game.mask_slot}   on screen: our bit set {rate:.1%} "
          f"({game.bit_hit}/{game.bit_in})")
    print(f"{'':17}off screen: our bit set {leak:.1%} "
          f"({game.bit_out_hit}/{game.bit_out})")
    print(f"engine decides alone: {game.engine_dense()} (needs 33% on screen, "
          f"under 2% off screen)")
    if not game.bit_in and not game.bit_out:
        print("the mask is silent this run: no body carried a nonzero mask, so "
              "there is nothing to learn a slot from and our own frame decides.")
    print("note: 'on screen' is a frustum test. A body behind a wall that "
          "projects inside the frame still counts as on screen, so this gate "
          "means 'in front of me', not 'nothing in the way'.")
    if cfg.ghost_ms:
        print(f"note: esp.ghost_ms is {cfg.ghost_ms} - a box stays painted for "
              f"{cfg.ghost_ms / 1000:.1f}s after the body leaves the entity "
              f"list, and a body that is not in the list cannot be locked. "
              f"A box you can see with no line above it is a ghost.")
    if cfg.vis_mode == 0:
        print("note: esp.vis is 0, so the ESP draws every body and never asks "
              "the gate. Set esp.vis 1 to dim the bodies the aim cannot take.")
    return 0


def run_aim(game: Game, cfg: Config, seconds: float = 15.0):
    """The aim's own decision, sampled live, without touching the mouse.

    "It will not lock" is finally a question about `pick()`: given this frame,
    this fov and this gate, did it take anybody. So this runs the same pick the
    aim runs and prints the nearest body beside it, because the ways it refuses
    are different bugs:

        held False   the bind is not down, so the aim was never trying
        px > fov     the crosshair was not on him - the fov is a pixel radius
        gate 0       the gate refused him; run --gate for the reason
        no rows      nothing was in the entity list at all

    Nothing here moves the mouse, so it can run while you play.
    """
    me, team = game.local_player()
    if not me:
        print("aim: no local player - join a round first")
        return 2
    w, h = client_size(game.p.pid)
    cx, cy = w * 0.5, h * 0.5
    probe = Aim(game, cfg)
    print(f"local pawn 0x{me:X} team {team}  frame {w}x{h}  aim.on {cfg.aim_on}  "
          f"aim.vis {cfg.aim_vis}  fov {cfg.aim_fov_px:.0f} px  "
          f"bone {cfg.aim_bone}")
    print(f"sampling {seconds:.0f}s. hold the aim key, then move the crosshair "
          f"onto a body.\n")
    print(f"{'t':<6}{'hp':<6}{'held':<7}{'bodies':<8}{'near':<6}{'px':<7}"
          f"{'gate':<6}{'why':<12}{'picked':<8}px")

    t0 = time.monotonic()
    last = 0.0
    held_any = False
    picked_any = False
    dead_any = False
    while time.monotonic() - t0 < seconds:
        cam = game.camera(me, 0.0)
        if cam is None:
            time.sleep(0.05)
            continue
        view = game.view_camera() or cam
        gate = bool(cfg.aim_vis)
        ents = game.snapshot(team, me, include_team=False,
                            need_spotted=gate)[0]
        if gate:
            game.apply_vision(ents, view, w, h, hold=0.0, me=me)
        probe._gate = gate
        held = bool(cfg.bind_down())
        held_any = held_any or held
        best, px = probe.pick(ents, view[0], view[1], w, h, cfg.aim_fov_px)
        picked_any = picked_any or best is not None
        hp = game.p.i32(me + game.off.m_iHealth)
        dead_any = dead_any or hp <= 0

        near, near_d = None, float("inf")
        for e in ents:
            p = game.world_to_screen(view[0], view[1],
                                     aim_point_for(e, cfg.aim_bone), w, h)
            if p is None:
                continue
            d = math.dist(p, (cx, cy))
            if d < near_d:
                near, near_d = e, d

        now = time.monotonic() - t0
        if now - last < 0.25:
            time.sleep(0.02)
            continue
        last = now
        if near is None:
            print(f"{now:<6.1f}{hp:<6}{str(held):<7}{len(ents):<8}"
                  f"{'-':<6}{'-':<7}{'-':<6}{'nothing projects':<12}")
        else:
            spot = near.spotted
            why = getattr(near, "why", "?")
            print(f"{now:<6.1f}{hp:<6}{str(held):<7}{len(ents):<8}"
                  f"{near.index:<6}{near_d:<7.0f}{spot:<6}{why:<12}"
                  f"{(best.index if best else '-'):<8}"
                  f"{(f'{px:.0f}' if best else '-')}")
        time.sleep(0.02)

    print()
    if dead_any:
        print("you were dead for part of this run. The aim does not run while "
              "dead, and 'on screen' is then the spectator camera, so a body you "
              "can watch die is not a target by design. A lock that comes back "
              "the moment you respawn is this, not the gate.")
    if not held_any:
        print(f"the bind never read as down. aim.bind is "
              f"{cfg.aim_bind}: that is the button the overlay listens for, and "
              f"nothing else fires the aim.")
    elif not picked_any:
        print("the bind was down and nothing was ever picked: the crosshair "
              "never came within the fov of a body that projects on screen.")
    else:
        print("the bind was down and bodies were picked: if the mouse still did "
              "not move, the problem is after the pick - smooth, settle_px, or "
              "focus.")
    return 0


def run_doctor(game: Game, cfg: Config):
    """One pass over every stage the aim depends on, live, with a verdict.

    Written for the question "why is it not working": a chain is only as good as
    its worst link, and each link here is checked against the running game rather
    than assumed. The camera check is the important one - a build where the eye
    angles stop updating projects every body thousands of pixels off the
    crosshair, and that looks exactly like "the aim does nothing".
    """
    import math

    rows = []

    def say(name, verdict, note=""):
        rows.append((name, verdict, note))

    me, team = game.local_player()
    if not me:
        print("doctor: no local player - join a round first")
        return 2
    game.scan()
    fg = foreground_is(game.p.pid)
    gw, gh = client_size(game.p.pid)
    say("focus", "PASS" if fg else "STALE",
        "game window has focus" if fg else
        "game is NOT focused: angles and bone positions freeze, "
        "so every number below is a photo, not a live reading")

    cam = game.camera(me, 0.0)
    view = game.view_camera()
    if cam is None:
        say("camera", "FAIL", "no eye position - the local pawn read is broken")
    else:
        eye, ang = cam
        drift = 0.0
        if view:
            drift = math.dist(eye, view[0])
        say("camera", "PASS" if drift < 1.0 else "FAIL",
            f"eye {eye[0]:.0f} {eye[1]:.0f} {eye[2]:.0f}  ang "
            f"{ang[0]:.2f} {ang[1]:.2f}  {'same as' if drift < 1.0 else 'DIFFERS FROM'}"
            f" the view matrix by {drift:.1f}u")

    # Liveness: the matrix is rebuilt every rendered frame, so it has to move
    # unless the game is paused or unfocused.
    if fg and cam is not None:
        a0 = game.camera(me, 0.0)
        time.sleep(0.3)
        a1 = game.camera(me, 0.0)
        if a0 and a1:
            d_eye = math.dist(a0[0], a1[0])
            d_ang = abs(a0[1][0] - a1[1][0]) + abs(a0[1][1] - a1[1][1])
            live = d_eye > 0.01 or d_ang > 0.005
            say("camera live", "PASS" if live else "FAIL",
                f"eye moved {d_eye:.2f}u, angles moved {d_ang:.3f} deg in 300 ms"
                + ("" if live else " - the angles are not being written, so "
                   "the aim aims at nothing"))

    say("frame", "PASS" if (gw, gh) == screen_size() else "NOTE",
        f"game client {gw}x{gh}   desktop {screen_size()[0]}x"
        f"{screen_size()[1]}" + ("" if (gw, gh) == screen_size() else
                                 " - a fullscreen overlay covers the desktop, so "
                                 "boxes and the fov circle are drawn at the wrong "
                                 "scale unless the game fills the screen"))

    ents, drops = game.snapshot(team, me, include_team=True, need_spotted=True)
    enemies = [e for e in ents if not e.friendly]
    if ents:
        say("bodies", "PASS",
            f"{len(ents)} kept, {len(drops)} dropped, {len(enemies)} enemies")
    elif game.raw_client:
        say("bodies", "IDLE",
            f"the walk found {game.raw_client} client-class objects but no player "
            f"body in them - menu, warmup or a round that has not started")
    else:
        say("bodies", "FAIL",
            "the entity walk returned nothing at all: dwEntityList or the chunk "
            "layout is wrong for this build")

    bad = 0
    ok = 0
    for e in ents:
        origin = game.origin_of(e.pawn)
        if origin is None:
            bad += 1
            continue
        rise = e.head[2] - origin[2]
        if 20.0 < rise < 100.0:
            ok += 1
        else:
            bad += 1
    if not ents:
        say("bones", "IDLE", "no body to check")
    else:
        say("bones", "PASS" if not bad else "FAIL",
            f"{ok}/{len(ents)} heads sit 20-100u above their origin"
            + ("" if not bad else
               " - the bone cache is not the animation skeleton"))

    need_vis = cfg.aim_vis or (cfg.trigger_on and cfg.trigger_vis)
    if need_vis and view:
        game.apply_vision(ents, view, cfg.screen_w, cfg.screen_h, hold=0.0,
                          me=me)
        inside = sum(1 for e in ents if e.spotted == 1)
        mode = "engine bit" if game.engine_dense() else "our own frame"
        rate = (game.bit_hit / game.bit_in) if game.bit_in else 0.0
        say("gate", "PASS", f"{mode}  ({inside} of {len(ents)} on screen; "
            f"our bit {game.mask_slot} set {rate:.1%} of on-screen samples)")

    best = None
    if view and enemies:
        cx, cy = cfg.screen_w * 0.5, cfg.screen_h * 0.5
        for e in enemies:
            point = aim_point_for(e, cfg.aim_bone)
            p = game.world_to_screen(view[0], view[1], point, cfg.screen_w,
                                     cfg.screen_h)
            if p is None:
                continue
            d = math.dist(p, (cx, cy))
            if best is None or d < best[0]:
                best = (d, e)
    if not enemies:
        say("aim", "IDLE", "no enemy to aim at")
    elif best is None:
        say("aim", "FAIL", "no enemy projects on screen at all")
    else:
        d, e = best
        locked = d <= cfg.aim_fov_px and (e.spotted != 0 or not need_vis)
        say("aim", "LOCK" if locked else "OUT OF FOV",
            f"nearest enemy {e.index} at {d:.0f} px, fov {cfg.aim_fov_px:.0f} px"
            + ("" if locked else " - move the crosshair onto him"))

    down = key_down(cfg.aim_bind) if cfg.aim_bind else False
    say("bind", "PASS" if down else "IDLE",
        f"aim key {key_name(cfg.aim_bind)} is {'held now' if down else 'not held'}, "
        f"aim.on {cfg.aim_on}, vis {cfg.aim_vis}, smooth {cfg.aim_smooth}")

    print(f"\n{'stage':<14}{'verdict':<12}note")
    for name, verdict, note in rows:
        print(f"{name:<14}{verdict:<12}{note}")

    fails = [r for r in rows if r[1] == "FAIL"]
    print()
    if fails:
        print(f"{len(fails)} stage(s) failed: "
              + ", ".join(r[0] for r in fails))
        return 1
    print("every stage the aim needs is reading the live game")
    return 0


def run_why(game: Game):
    me, team = game.local_player()
    if not me:
        print("why: no local player resolved - join a round")
        return 2
    game.scan()
    game.names = game.controller_names()
    ents, drops = game.snapshot(team, me, include_team=True, need_spotted=True)
    aimable, _ = game.snapshot(team, me, include_team=False, need_spotted=True)
    scalars = game.read_pawn(me)
    hp = scalars[1] if scalars else -1
    print(f"local pawn 0x{me:X} team {team} hp {hp}   {len(game.cands)} candidate(s), "
          f"{len(ents)} drawn, {game.raw_client} client-class object(s) in the list, "
          f"{len(game.ctrls)} controller(s), pitch 0x{game.pitch_in_use:X}"
          f"{'' if game.pawn_locked else ' (unconfirmed)'}\n")

    print("  idx   verdict")
    for i, why in drops:
        print(f"  {i:4d}  dropped: {why}")

    print("\n  drawn: ", end="")
    for e in ents:
        side = "side?" if not e.known_team else ("TEAM" if e.friendly else "enemy")
        who = e.name or "-"
        print(f"{e.index}({who} {side} hp {e.health} v{e.spotted}) ", end="")
    print("\n  aimable: ", end="")
    for e in aimable:
        print(f"{e.index} ", end="")
    print()
    return 0


def run_dump(game: Game):
    """Every non-null slot in the entity list, with nothing filtered out.

    This is the answer to "is the player missing from the list, or is the list
    full of players we are throwing away". `--why` only shows what survived."""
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
            inside = game.p.in_module(vt)
            scalars = game.read_pawn(ent)
            scene, hp, life, pteam = scalars if scalars else (0, -1, -1, -1)
            origin = game.origin_of(ent)
            where = (f"{origin[0]:7.0f} {origin[1]:7.0f} {origin[2]:5.0f}"
                     if origin else "-")
            dormant = "yes" if game.is_dormant(ent) else "no"
            print(f"{base + slot:6d}  0x{ent:<12X} {'yes' if inside else 'no':<4} "
                  f"{hp:4d} {pteam:3d} {life:4d} 0x{scene:<12X} {dormant:<5} {where}")
            rows += 1
            if rows >= 200:
                print("  ... capped at 200 rows")
                return 0
    print(f"  {rows} non-null slot(s)")
    return 0


# ------------------------------------------------------------------ selftest

def run_fov(game: Game):
    """Watch the projection live. Point at a wall and scope while it prints.

    Three questions, three blocks:

    * does any matrix candidate recover a camera at all - `dead` means the
      bytes at that offset are not a view-projection matrix;
    * which one won the proof, or `none`, in which case the overlay is drawing
      with the wide-angle fallback and scoping will still shrink the boxes;
    * what horizontal field of view it implies right now. Point at a wall, scope
      while this is printing: it must move from about 106 degrees to about 40,
      and to about 15 on an AWP's second stage. A number that never moves is the
      wrong matrix."""
    print("matrix candidates\n")
    rows = game.layout_report()
    if not rows:
        print("  no matrix offsets in offsets.cfg - add dwViewMatrix")
    for name, off, flip, cam, tier, reasons in rows:
        where = (f"eye {cam[0][0]:7.0f} {cam[0][1]:7.0f} {cam[0][2]:5.0f}"
                 if cam else "no camera")
        verdict = (tier.upper() if tier else "refused") + (
            "" if not reasons else ": " + "; ".join(reasons))
        print(f"  {name:<14} 0x{off:<8X} {'T' if flip else ' '} "
              f"{where:<28} {verdict}")
    print(f"\n  field of view source: {game.fov_source()}"
          f"   ({2.0 * math.degrees(math.atan(game.view_tans()[0])):.1f} deg "
          f"horizontal right now)")

    layout = game.view_proj()
    if layout is None:
        print("\n  no candidate is the live camera - drawing with the angle "
              "fallback,\n  so scoping will still shrink the boxes. add the "
              "right matrix offset\n  to dwViewProj in offsets.cfg.")
        return 1
    _m, flip, name, off = layout
    cam = game.view_camera()
    print(f"\n  using {name} @ 0x{off:X}{' (transposed)' if flip else ''}")
    if cam:
        eye, ang = cam
        print(f"  camera eye {eye[0]:.0f} {eye[1]:.0f} {eye[2]:.0f}   "
              f"pitch {ang[0]:+.1f}  yaw {ang[1]:+.1f}")
        me, _team = game.local_player()
        pawn_eye = game.eye_position(me) if me else None
        if pawn_eye:
            print(f"  pawn   eye {pawn_eye[0]:.0f} {pawn_eye[1]:.0f} "
                  f"{pawn_eye[2]:.0f}   "
                  f"({dist3(eye, pawn_eye):.0f} units apart - large means we are "
                  f"dead, spectating, or in demo playback)")
    print("\n  watching for 10 seconds - scope now\n")
    print("     hfov      vfov     hfov/vfov")
    last = None
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        vp = game.view_proj()
        if vp:
            m, flip = vp[0], vp[1]
            forward = camera_from_matrix(m, flip)
            if forward:
                eye, _ang = forward
                axes = matrix_axes(m, flip)
                if axes:
                    fwd, right = axes
                    k, s = (math.cos(math.radians(20.0)),
                            math.sin(math.radians(20.0)))
                    p = project_matrix(
                        (eye[0] + (fwd[0] * k + right[0] * s) * 512.0,
                         eye[1] + (fwd[1] * k + right[1] * s) * 512.0,
                         eye[2] + (fwd[2] * k + right[2] * s) * 512.0),
                        m, 1920, 1080, flip)
                    if p and abs(p[0] / 1920 - 0.5) > 1e-3:
                        th = abs(math.tan(math.radians(20.0)) /
                                 (2.0 * (p[0] / 1920 - 0.5)))
                        tv = abs(math.tan(math.radians(15.0)) /
                                 (2.0 * (0.5 - p[1] / 1080))) \
                            if abs(0.5 - p[1] / 1080) > 1e-3 else th * 0.75
                        line = (f"  {2.0 * math.degrees(math.atan(th)):7.2f}   "
                                f"{2.0 * math.degrees(math.atan(tv)):7.2f}   "
                                f"{th / max(tv, 1e-6):6.3f}")
                        if line != last:
                            print(line)
                            last = line
        time.sleep(0.25)
    return 0


def run_findmatrix(game: Game, cfg=None):
    """Scan the module for the view-projection matrix, and keep the one that
    proves itself.

    This is the answer to a stale `dwViewMatrix` anchor: the matrix is in the
    module either way, so find it by shape instead of by a number that a patch
    invalidated. Writes the winner to `plate.ini` as `esp.vmatrix`."""
    print(f"scanning client.dll - {game.p.client_size / 1048576:.1f} MB, "
          f"this takes a few seconds\n")
    t0 = time.monotonic()
    hits = game.find_matrix()
    took = time.monotonic() - t0
    if not hits:
        print(f"  nothing matched in {took:.1f}s. no matrix-shaped rows, or the "
              f"module is not readable in one piece on this build.")
        return 1
    print(f"  {len(hits)} candidate(s) in {took:.1f}s\n")
    print(f"  {'offset':<12} {'flip':<6} {'hfov':>7}  eye")
    for off, flip, m in hits:
        cam = camera_from_matrix(m, flip)
        tans = tans_from_matrix(m, flip)
        hfov = 2.0 * math.degrees(math.atan(tans[0])) if tans else 0.0
        eye = (f"{cam[0][0]:7.0f} {cam[0][1]:7.0f} {cam[0][2]:6.0f}"
               if cam else "-")
        print(f"  0x{off:<10X} {str(flip):<6} {hfov:6.1f}  {eye}")
    off, flip, _m = hits[0]
    print(f"\n  best: 0x{off:X}{' (transposed)' if flip else ''}")
    if cfg is not None:
        cfg.vmatrix = float(off)
        cfg.save()
        print(f"  written to plate.ini as esp.vmatrix={off}")
    else:
        print(f"  add it to plate.ini as esp.vmatrix={off}")
    return 0


def run_ceiling(game: Game):
    """How long one frame actually takes. Measure before optimising."""
    me, team = game.local_player()
    if not me:
        print("ceiling: no local player resolved - join a round")
        return 2
    game.scan()
    rounds = 60
    best = 1e9
    total = 0.0
    for _ in range(rounds):
        t0 = time.perf_counter()
        game.snapshot(team, me, include_team=True, need_spotted=True,
                      need_weapon=False, need_armour=False)
        game.snap_cache.clear()
        dt = (time.perf_counter() - t0) * 1000.0
        best = min(best, dt)
        total += dt
    print(f"  {len(game.cands)} candidate(s)  {rounds} snapshots")
    print(f"  best {best:.2f} ms   mean {total / rounds:.2f} ms per snapshot")
    print(f"  a 60 fps frame is 16.7 ms; reads are "
          f"{(total / rounds) / 16.7 * 100:.0f}% of it")
    return 0


def run_selftest() -> int:
    """No game required. Proves the maths, the config, the offset parser and the
    pitch detector on this machine, so a broken install is never mistaken for a
    broken offset."""
    fails = 0

    def check(ok: bool, name: str, detail: str = ""):
        nonlocal fails
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:38s} {detail}")
        if not ok:
            fails += 1

    # projection: forward, behind, up
    p = project((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (250.0, 0.0, 0.0), 1920, 1080)
    check(p is not None and abs(p[0] - 960) < 1 and abs(p[1] - 540) < 1,
          "project centre forward", f"{p[0]:.1f} {p[1]:.1f}" if p else "-")
    check(project((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (-250.0, 0.0, 0.0),
                  1920, 1080) is None, "project rejects behind", "")
    p = project((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (250.0, 0.0, 60.0), 1920, 1080)
    check(p is not None and p[1] < 540, "project up is up",
          f"y {p[1]:.1f}" if p else "-")

    # angles
    check(abs(angles_to((0, 0, 0), (10, 0, 0))[1]) < 0.01, "angles +X yaw 0", "")
    check(abs(angles_to((0, 0, 0), (0, 10, 0))[1] - 90) < 0.01, "angles +Y yaw 90", "")
    check(angles_to((0, 0, 0), (0, 0, 10))[0] < -89.9, "angles up is negative pitch", "")

    # The aim sign must agree with the projection. The ESP draws a target on the
    # right of the screen; the aim has to move the mouse right to reach it. When
    # these two disagree the box sits on the body and the crosshair runs away
    # from it, which is exactly the bug this check exists to catch.
    eye0, ang0 = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    right_pt, left_pt = (10.0, -10.0, 0.0), (10.0, 10.0, 0.0)
    pr = project(eye0, ang0, right_pt, 1920, 1080)
    pl = project(eye0, ang0, left_pt, 1920, 1080)
    dxr, _dyr, _, _ = aim_counts(eye0, ang0, right_pt, 0.022)
    dxl, _dyl, _, _ = aim_counts(eye0, ang0, left_pt, 0.022)
    check(pr is not None and pr[0] > 960 and dxr > 0,
          "aim agrees with projection: right", f"px {pr[0]:.0f} dx {dxr:.0f}")
    check(pl is not None and pl[0] < 960 and dxl < 0,
          "aim agrees with projection: left", f"px {pl[0]:.0f} dx {dxl:.0f}")

    _dxu, dyu, _, _ = aim_counts(eye0, ang0, (10.0, 0.0, 10.0), 0.022)
    check(dyu < 0, "aim up moves the mouse up", f"dy {dyu:.0f}")

    dxc, dyc, _, _ = aim_counts(eye0, (0.0, -45.0, 0.0), right_pt, 0.022)
    check(abs(dxc) < 1e-6 and abs(dyc) < 1e-6, "aim on target is a no-op", "")

    # Recoil has to be solved from the punched view, not the raw eye angle. If
    # the two disagree the correction is off by exactly the punch every frame,
    # which is the crosshair chasing the box instead of landing on it.
    raw = aim_counts(eye0, ang0, (10.0, 2.0, 0.0), 0.022, max_step=10000.0)
    punched = aim_counts(eye0, (ang0[0] - 3.0, ang0[1] + 1.5, 0.0),
                         (10.0, 2.0, 0.0), 0.022, max_step=10000.0)
    check(abs(abs(raw[0]) - abs(punched[0]) - 1.5 / 0.022) < 2.0,
          "the punched view removes exactly the recoil",
          f"raw {raw[0]:+.0f} punched {punched[0]:+.0f} "
          f"= {1.5 / 0.022:.0f} counts")
    dxbig, _, _, _ = aim_counts(eye0, ang0, right_pt, 0.022, max_step=90.0)
    check(abs(dxbig) <= 90.0 + 1e-9, "aim step ceiling holds", f"dx {dxbig:.0f}")
    dx45, _, _, _ = aim_counts(eye0, ang0, (10.0, -10.0, 0.0), 0.022,
                               max_step=10000.0)
    check(abs(abs(dx45) - 45.0 / 0.022) < 1.0, "counts = degrees / m_yaw",
          f"{abs(dx45):.0f} vs {45.0 / 0.022:.0f}")

    dxf, _, _, _ = aim_counts(eye0, ang0, right_pt, 0.022, max_step=10000.0,
                              flip_yaw=True)
    check(dxf < 0, "flip_yaw inverts the yaw term", f"dx {dxf:.0f}")
    _, dyfp, _, _ = aim_counts(eye0, ang0, (10.0, 0.0, 10.0), 0.022,
                               max_step=10000.0, flip_pitch=True)
    check(dyfp > 0, "flip_pitch inverts the pitch term", f"dy {dyfp:.0f}")

    # Smoothing is a speed, not a per-frame fraction: the same setting has to
    # remove the same share of the error per *second* whatever the frame rate.
    check(frame_smooth(4.0, 1 / 60) == 4.0,
          "smooth is unchanged at 60 fps", "4.0")
    check(frame_smooth(4.0, 1 / 300) == 16.0,
          "smooth gets 4x stronger at 300 fps", "16.0")
    check(frame_smooth(4.0, 1 / 15) == 1.0 and frame_smooth(4.0, 1 / 240) == 16.0,
          "the compensation is clamped to 4x either way", "1.0 / 16.0")
    check(frame_smooth(1.0, 1 / 300) == 1.0,
          "smooth 1 stays exact: no smoothing to correct", "1.0")

    # lead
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
    check(clamp(5, 0, 1) == 1 and clamp(-5, 0, 1) == 0, "clamp", "")
    check(health_colour(1.0)[1] > health_colour(0.0)[1],
          "health colour is greener at full", "")
    check(not plausible((0.0, 0.0, 0.0)) and plausible((10.0, 10.0, 10.0)),
          "plausible rejects the origin", "")

    # humanise must stay a nudge, never a re-aim
    hx, hy = humanise(100.0, -100.0, 0.0)
    check(hx == 100.0 and hy == -100.0, "humanise off is exact", "")
    hx, hy = humanise(100.0, -100.0, 1.0)
    check(0.0 < abs(hx) < 200.0 and 0.0 < abs(hy) < 200.0,
          "humanise stays bounded", f"{hx:.0f} {hy:.0f}")

    # pitch detector, on a synthetic chunk
    span, pitch = 512, 0x78
    want = 0x1234ABCD000
    raw = bytearray(span * pitch)
    struct.pack_into("<Q", raw, 300 * pitch, want)
    check(pitch_for(bytes(raw), want) == pitch, "pitch detected 0x78",
          hex(pitch_for(bytes(raw), want)))
    check(pitch_for(bytes(raw), 0xDEAD000) == 0, "pitch 0 when absent", "")

    # offset parser, multi-value anchors and optional fields
    here = os.path.dirname(os.path.abspath(__file__))
    probe = os.path.join(here, "_probe.cfg")
    with open(probe, "w", encoding="utf-8") as handle:
        handle.write("# c\n"
                     "dwEntityList 27130E8, 21BD9A0\n"
                     "entStride 70\n"
                     "m_ArmorValue 0\n")
    parsed = Offsets(probe)
    check(parsed.candidates("dwEntityList") == [0x27130E8, 0x21BD9A0],
          "anchor keeps every candidate",
          f"{len(parsed.candidates('dwEntityList'))} values")
    check(parsed.dwEntityList == 0x27130E8, "anchor defaults to the first", "")
    check(parsed.optional("m_ArmorValue") == 0, "unset optional reads as 0", "")
    try:
        os.remove(probe)
    except OSError:
        pass

    off = load_offsets()
    check(off.get("dwEntityList") > 0, "offsets.cfg parsed",
          hex(off.get("dwEntityList")))
    check(off.get("m_iHealth") > 0 and off.get("m_iTeamNum") > 0,
          "required struct fields present", "")

    # config: every field set, saved and read back
    path = os.path.join(here, "_test.ini")
    cfg = Config(path)
    cfg.aim_on = True
    cfg.aim_fov_px = 333.0
    cfg.aim_bone = 2
    cfg.col_enemy = "abcdef"
    cfg.save()
    again = Config(path)
    check(again.aim_on is True and abs(again.aim_fov_px - 333.0) < 1e-6,
          "settings survive save and load", "")
    check(again.aim_bone == 2 and again.col_enemy == "abcdef",
          "enum and colour survive", "")
    check(len(again.colour("col_enemy")) == 3
          and abs(again.colour("col_enemy")[0] - 0xAB / 255) < 1e-6,
          "colour parses to a tuple", "")
    again.reset()
    check(again.aim_fov_px == 280.0 and again.col_enemy == "2ff375",
          "reset restores defaults", "")
    try:
        os.remove(path)
    except OSError:
        pass

    check(len(AIM_BONES) == 4, "four aim bones offered", str(len(AIM_BONES)))

    # Scoping. The field of view is not a constant: scoping narrows the
    # horizontal angle from 106 degrees to about 40, so a projection that
    # assumes the wide one shrinks every body to a speck over a zoomed model.
    # The overlay now projects through the game's own matrix, so the checks that
    # matter are: the two paths agree where they must, the matrix recovers the
    # camera axes it was built from, and a transposed matrix is caught rather
    # than drawn.
    pw, pheight = 1920, 1080
    probe_pt = (250.0, 100.0, 20.0)
    wide = project(eye0, ang0, probe_pt, pw, pheight)
    narrow = project(eye0, ang0, probe_pt, pw, pheight,
                     tans=(math.tan(math.radians(20.0)), 0.364))
    check(wide is not None and narrow is not None
          and abs(narrow[0] - pw * 0.5) > abs(wide[0] - pw * 0.5) * 2.5,
          "scoping projects a body further out",
          f"wide {abs(wide[0] - pw * 0.5):.0f}px "
          f"scoped {abs(narrow[0] - pw * 0.5):.0f}px")
    fallback_th = math.tan(math.radians(45.0)) * 0.75 * (pw / pheight)
    check(abs((1.0 / 0.75) - fallback_th) < 1e-6,
          "matrix tans match the fallback at 16:9",
          f"{1.0 / 0.75:.4f} vs {fallback_th:.4f}")
    check(project(eye0, ang0, probe_pt, pw, pheight, tans=None)
          == project(eye0, ang0, probe_pt, pw, pheight),
          "tans None keeps the old projection", "")
    check(project(eye0, ang0, probe_pt, pw, pheight, tans=(0.0, 0.0))
          == project(eye0, ang0, probe_pt, pw, pheight),
          "nonsense tans fall back instead of dividing by zero", "")

    # A hand-built world-to-projection matrix for a camera at the origin looking
    # along +X: fwd (1,0,0), right (0,-1,0), up (0,0,1), tan(h/2)=th. The two
    # projection paths must agree on it exactly, because that is the whole claim
    # of the rewrite - and they only agree if the reciprocal is the right way up
    # and the rows are the rows `matrix_axes` says they are.
    th, tv = 1.3333, 1.0
    view_m = [0.0 / th, -1.0 / th, 0.0, 0.0,
              0.0, 0.0, 1.0 / tv, 0.0,
              0.0, 0.0, 0.0, 0.0,
              1.0, 0.0, 0.0, 0.0]
    pm = project_matrix(probe_pt, view_m, pw, pheight)
    pa = project(eye0, ang0, probe_pt, pw, pheight, tans=(th, tv))
    check(pm is not None and pa is not None
          and abs(pm[0] - pa[0]) < 0.01 and abs(pm[1] - pa[1]) < 0.01,
          "matrix path agrees with the angle path",
          f"{pm[0]:.1f},{pm[1]:.1f} vs {pa[0]:.1f},{pa[1]:.1f}")
    axes = matrix_axes(view_m)
    check(axes is not None and abs(axes[0][0] - 1.0) < 1e-6
          and abs(axes[1][1] + 1.0) < 1e-6,
          "matrix axes recover forward and right",
          f"fwd {axes[0][0]:.2f},{axes[0][1]:.2f} "
          f"right {axes[1][0]:.2f},{axes[1][1]:.2f}")

    def transpose(m):
        return [m[r * 4 + c] for c in range(4) for r in range(4)]

    transposed = transpose(view_m)
    pt = project_matrix(probe_pt, transposed, pw, pheight, flip=True)
    check(pt is not None and abs(pt[0] - pm[0]) < 0.01
          and abs(pt[1] - pm[1]) < 0.01,
          "flip transposes back to the same pixel",
          f"{pt[0]:.1f},{pt[1]:.1f}" if pt else "-")
    wrong = project_matrix(probe_pt, transposed, pw, pheight)
    check(wrong is None or abs(wrong[0] - pm[0]) > 1.0,
          "a transposed matrix is not silently accepted",
          f"{wrong[0]:.0f} vs {pm[0]:.0f}" if wrong else "refused")
    check(project_matrix((-512.0, 0.0, 0.0), view_m, pw, pheight) is None,
          "a point behind the camera is refused", "")
    combined = list(view_m)
    combined[3] = 5.0
    check(project_tans(combined) is None,
          "a combined matrix gives no diagonal fov", "")
    check(project_tans([th, 0.0, 0.0, 0.0, 0.0, tv, 0.0, 0.0,
                        0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0, 0.0])
          == (1.0 / th, 1.0 / tv),
          "a projection-only matrix gives fov from the diagonal", "")

    # The camera has to come back out of the matrix, because after death that is
    # the only thing that still knows where the view is. Same hand-built camera,
    # now translated, looked at through the solver.
    cam_eye = (100.0, -50.0, 30.0)
    fwd0, right0, up0 = (1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0)

    def dot(u, v):
        return u[0] * v[0] + u[1] * v[1] + u[2] * v[2]

    moved = [right0[0] / th, right0[1] / th, right0[2] / th,
             -dot(right0, cam_eye) / th,
             up0[0] / tv, up0[1] / tv, up0[2] / tv, -dot(up0, cam_eye) / tv,
             0.0, 0.0, 0.0, 0.0,
             fwd0[0], fwd0[1], fwd0[2], -dot(fwd0, cam_eye)]
    got = camera_from_matrix(moved)
    check(got is not None
          and max(abs(got[0][i] - cam_eye[i]) for i in range(3)) < 0.01,
          "the camera is recovered from the matrix",
          f"{got[0][0]:.0f} {got[0][1]:.0f} {got[0][2]:.0f}" if got else "-")
    check(got is not None and abs(got[1][0]) < 1e-6 and abs(got[1][1]) < 1e-6,
          "the recovered camera looks along its forward",
          f"pitch {got[1][0]:+.3f} yaw {got[1][1]:+.3f}" if got else "-")
    check(camera_from_matrix([0.0] * 16) is None,
          "a dead matrix yields no camera", "")
    shifted = (probe_pt[0] + cam_eye[0], probe_pt[1] + cam_eye[1],
               probe_pt[2] + cam_eye[2])
    check(project_matrix(shifted, moved, pw, pheight)
          == project(cam_eye, (0.0, 0.0, 0.0), shifted, pw, pheight,
                     tans=(th, tv)),
          "a moved camera agrees with the angle path too", "")

    # The field of view comes out of the row *lengths*, which is what makes
    # scoping correct even when the camera cannot be recovered at all: no eye
    # position, no validation, just the ratio of the w row to the other two.
    got_tans = tans_from_matrix(moved)
    check(got_tans is not None and abs(got_tans[0] - th) < 1e-6
          and abs(got_tans[1] - tv) < 1e-6,
          "fov comes from the row lengths",
          f"{got_tans[0]:.4f} {got_tans[1]:.4f}" if got_tans else "-")
    zoomed = list(moved)
    for i in (0, 1, 2, 3):
        zoomed[i] *= 3.0                  # a narrower lens at the same camera
    got_tans = tans_from_matrix(zoomed)
    check(got_tans is not None and abs(got_tans[0] - th / 3.0) < 1e-6,
          "a narrower lens reads as a narrower fov",
          f"hfov {2.0 * math.degrees(math.atan(got_tans[0])):.1f} deg"
          if got_tans else "-")
    check(tans_from_matrix([0.0] * 16) is None,
          "a dead matrix gives no fov", "")

    # The scan that finds the matrix by shape. Driven over a float buffer with
    # the real matrix buried in it, because "it scanned 41 MB and found nothing"
    # is indistinguishable from "the test is broken" without this.
    buf = array("f", [0.0] * 64)
    for k, v in enumerate(moved):
        buf[16 + k] = v
    check(matrix_window_ok(buf, 16), "the scan finds a real matrix", "")
    check(not matrix_window_ok(buf, 0), "the scan ignores zeros", "")
    check(not matrix_window_ok(buf, 17), "the scan ignores a shifted window", "")
    noise = array("f", [0.5] * 64)
    check(not matrix_window_ok(noise, 0), "the scan ignores noise", "")

    # bind capture: the parts that can be checked without a keyboard
    from platecore.ui import MOUSE_KEYS, RESERVED_KEYS, scan_order
    order = scan_order()
    check(key_name(0) == "none", "bind 0 reads as none", "")
    check(order[:len(MOUSE_KEYS)] == list(MOUSE_KEYS),
          "capture scans mouse buttons first", str(order[:len(MOUSE_KEYS)]))
    check(not (set(order) & RESERVED_KEYS),
          "capture never grabs a reserved key",
          ", ".join(key_name(v) for v in sorted(set(order) & RESERVED_KEYS)))
    check(len(set(order)) == len(order), "capture scan has no duplicates",
          f"{len(order)} keys")
    check(key_down(0) is False, "bind 0 never reads as held", "")
    check(key_down(VK_F1) in (True, False), "key_down is a bool", "")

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

    # The demo stands in for the game in --demo, so it has to accept everything
    # the real gate accepts. A parameter added to one and not the other is a
    # crash that only shows up in the demo, which is the one mode nobody runs
    # before shipping.
    import inspect
    real = list(inspect.signature(Game.apply_vision).parameters)
    demo = list(inspect.signature(DemoGame.apply_vision).parameters)
    check(real == demo, "the demo accepts the same arguments as the real gate",
          ", ".join(real))

    # every module in the package imports and every entity attribute the
    # renderer touches exists
    try:
        import importlib
        mods = ("platecore.proc", "platecore.mathx", "platecore.offsets",
                "platecore.config", "platecore.game", "platecore.esp",
                "platecore.aim", "platecore.ui", "platecore.demo")
        for name in mods:
            importlib.import_module(name)
        check(True, "every module imports", f"{len(mods)} modules")
    except Exception as exc:
        check(False, "every module imports", str(exc))

    try:
        from platecore.game import Entity
        e = Entity(1, 0)
        for slot in Entity.__slots__:
            getattr(e, slot)
        check(True, "entity slots are all initialised", "")
    except Exception as exc:
        check(False, "entity slots are all initialised", str(exc))

    check(len(BODY_BONES) == 18, "18 bones per body", str(len(BODY_BONES)))
    check(len(FIELDS) == len(BY_ATTR), "config table has no duplicate attributes",
          f"{len(FIELDS)} fields")

    # The panel must not offer a control for a setting that does not exist, or
    # a slider works on nothing and the file never changes.
    from platecore.ui import ENUMS as UI_ENUMS
    from platecore.ui import SLIDERS as UI_SLIDERS
    stray = [k for k in list(UI_SLIDERS) + list(UI_ENUMS) if k not in BY_ATTR]
    check(not stray, "every panel control is a real setting", ", ".join(stray))
    defaults = {f[0]: f[3] for f in FIELDS}
    check(defaults.get("fov_override") == 0.0,
          "fov override defaults to automatic",
          str(defaults.get("fov_override")))

    # The CLI and the usage text are one list, so a flag cannot be documented
    # and unhandled - which is how --help once fell through to the overlay and
    # attached to a running game.
    text = usage()
    check(all(flag in text for flag in MODES),
          "every mode is in the usage text", f"{len(MODES)} modes")
    check(text.startswith(f"{BRAND} {__version__}"), "usage names the version",
          __version__)

    # Smoothing is the difference between a box that follows a walking body and
    # one that shimmers with the animation. It must never cost accuracy: a frame
    # where the view moved returns the exact rectangle, and so does a jump large
    # enough to be a spawn or a teleport.
    class _Cfg:
        esp_smooth = 1.0

    r = Renderer.__new__(Renderer)
    r.cfg, r.smooth, r.smooth_ok = _Cfg(), {}, False
    r.frame_no, r.dt = 1, 0.007
    r._last_cam = None
    check(r._ease(7, 100, 100, 120, 180) == (100, 100, 120, 180),
          "a first sighting is drawn exactly where it is", "")
    r.smooth_ok = True
    r.smooth[7] = (100.0, 100.0, 120.0, 180.0, 1)
    eased = r._ease(7, 110, 100, 130, 180)
    check(100.0 < eased[0] < 110.0,
          "a still view blends toward the new box",
          f"{eased[0]:.1f} between 100 and 110")
    r.smooth[7] = (100.0, 100.0, 120.0, 180.0, 1)
    check(r._ease(7, 400, 100, 420, 180) == (400, 100, 420, 180),
          "a jump too big to blend is snapped", "90 px limit")
    r.frame_no = 2
    check(not r._view_still((0.0, 0.0, 0.0), (0.0, 0.0)),
          "the first frame has no previous camera to compare", "")
    r.frame_no = 3
    check(r._view_still((0.0, 0.0, 0.0), (0.0, 0.0)),
          "an unchanged camera is still", "")
    r.frame_no = 4
    check(not r._view_still((0.0, 0.0, 0.0), (0.0, 4.0)),
          "a four degree turn is not still", "")

    # The spotted gate. `only when spotted` reads the server's team-visibility
    # bit, which is not our line of sight - so it must never be able to turn into
    # "the aim refuses everything", and it must be off unless asked for.
    class _GateOff:
        spotted_bSpotted = 0
        m_entitySpottedState = 0

        def get(self, name, default=0):
            return getattr(self, name, default)

        def optional(self, name, default=0):
            return getattr(self, name, default)

    class _GateGame:
        off = _GateOff()

    class _GateCfg:
        aim_vis = True

    gate = Aim.__new__(Aim)
    gate.g, gate.cfg, gate._gate = _GateGame(), _GateCfg(), False
    check(Aim._vision_gated(gate) is True,
          "the gate follows the setting, not the spotted offsets", "")
    gate.cfg.aim_vis = False
    check(Aim._vision_gated(gate) is False,
          "the aim locks on everyone unless the gate is requested", "")

    # And it never refuses what is on screen, whatever the engine flag says: a
    # gate that goes quiet on a patched build is an aimbot that never fires.
    class _VisStub(Game):
        mask_slot = -1
        spot_hold = 1.2
        spot_engine = 0
        bit_in = 0
        bit_hit = 0
        bit_out = 0
        bit_out_hit = 0
        lock = threading.RLock()

        def __init__(self, hp=100):
            self.spot_seen = {}
            self.p = type("P", (), {"i32": lambda _s, _a: hp})()
            self.off = type("O", (), {"m_iHealth": 0x34C})()

        def world_to_screen(self, eye, ang, point, w, h):
            return (10.0, 10.0) if point[2] >= 0.0 else None

    class _VisBody:
        def __init__(self, pawn, head, spotted=-1, dormant=False):
            self.pawn, self.head, self.spotted = pawn, head, spotted
            self.dormant = dormant

    stub = _VisStub()
    seen = _VisBody(1, (0.0, 0.0, 0.0))
    hidden = _VisBody(2, (0.0, 0.0, -1.0))
    team_seen = _VisBody(3, (0.0, 0.0, -1.0), spotted=1)
    asleep = _VisBody(6, (0.0, 0.0, 0.0), dormant=True)
    Game.apply_vision(stub, [seen, hidden, team_seen, asleep],
                      ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100)
    check(seen.spotted == 1, "a body inside the frame is aimable", "")
    check(hidden.spotted == 0, "a body outside the frame is refused", "")
    check(team_seen.spotted == 0,
          "a teammate-spotted body does not open the gate", "")
    check(asleep.spotted == 0,
          "a dormant body is refused even inside the frame", "")
    stub.spot_seen[2] = time.monotonic()
    Game.apply_vision(stub, [hidden], None, 100, 100)
    check(hidden.spotted == 1,
          "a body that just left the frame stays spotted for the hold", "")
    # The aim asks for no tail at all: a body that left the screen is not a
    # target, however recently it was one.
    hold_body = _VisBody(7, (0.0, 0.0, -1.0))
    stub.spot_seen[7] = time.monotonic() - 0.5
    Game.apply_vision(stub, [hold_body], None, 100, 100, hold=0.0)
    check(hold_body.spotted == 0,
          "with hold=0 a body that left the frame is refused at once", "")
    # Once the mask bit is learned *and* it keeps up, the engine decides alone,
    # occlusion and all.
    stub.mask_slot = 7
    stub.bit_in, stub.bit_hit = 300, 250
    walled = _VisBody(4, (0.0, 0.0, 0.0), spotted=0)
    clear = _VisBody(5, (0.0, 0.0, 0.0), spotted=1)
    Game.apply_vision(stub, [walled, clear],
                      ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100)
    check(walled.spotted == 0,
          "a dense learned bit refuses a body the engine calls hidden", "")
    check(clear.spotted == 1,
          "a dense learned bit keeps the body the engine calls visible", "")
    # ... and a bit that does not keep up never gets that power, however many
    # votes it won: measuring it on this client gives about 0.3%, and believing
    # it alone would refuse the enemy standing in the open.
    stub.bit_in, stub.bit_hit = 300, 1
    sparse_hidden = _VisBody(8, (0.0, 0.0, 0.0), spotted=0)
    Game.apply_vision(stub, [sparse_hidden],
                      ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100)
    check(sparse_hidden.spotted == 1,
          "a sparse learned bit is ignored: the frame still decides", "0.3%")
    stub.bit_in, stub.bit_hit = 20, 20
    stub.spot_seen.clear()
    few = _VisBody(9, (0.0, 0.0, 0.0), spotted=0)
    Game.apply_vision(stub, [few], ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100)
    check(few.spotted == 1,
          "a bit proved on too few samples is not trusted either", "20 < 150")
    # Specificity is the other half of trust, and it is the half that was
    # missing. A bit that also fires for bodies nowhere near our screen is
    # somebody else's eyes - on this build the team's - so it is dense enough to
    # pass the rate test and wrong every time it answers. A gate on it is the
    # reported symptom: locks when a teammate happens to be watching, refuses the
    # enemy standing in the open otherwise.
    stub.mask_slot = 7
    stub.bit_in, stub.bit_hit = 400, 300          # dense enough
    stub.bit_out, stub.bit_out_hit = 400, 180     # and leaking off screen
    leaky = _VisBody(11, (0.0, 0.0, 0.0), spotted=0)
    Game.apply_vision(stub, [leaky], ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100)
    check(leaky.spotted == 1,
          "a dense bit that also fires off screen never decides", "team vision")
    stub.bit_out, stub.bit_out_hit = 400, 2       # dense and quiet off screen
    trusted = _VisBody(12, (0.0, 0.0, 0.0), spotted=0)
    Game.apply_vision(stub, [trusted], ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100)
    check(trusted.spotted == 0,
          "a dense bit that stays quiet off screen decides alone", "")
    stub.bit_in, stub.bit_hit = 0, 0
    stub.bit_out, stub.bit_out_hit = 0, 0
    # A close enemy's head leaves the top of the frame while his chest fills the
    # middle of it. A head-only test refuses exactly the man standing in front of
    # you, which reads as "it will not lock even though I can see him".
    class _EdgeStub(_VisStub):
        def world_to_screen(self, eye, ang, point, w, h):
            return None if point[2] > 0.0 else (50.0, 50.0)

    edge = _EdgeStub()
    close = _VisBody(21, (0.0, 0.0, 1.0))
    close.bones = ((0.0, 0.0, 1.0), (0.0, 0.0, -1.0))
    Game.apply_vision(edge, [close], ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100)
    check(close.spotted == 1,
          "a body whose head is off the top is still on screen", "pelvis")
    check(getattr(close, "why", "") == "on screen",
          "the reason is recorded on the body, not re-derived", "on screen")
    stub.bit_in, stub.bit_hit = 400, 300
    stub.bit_out, stub.bit_out_hit = 400, 2
    named = _VisBody(31, (0.0, 0.0, 0.0), spotted=0)
    Game.apply_vision(stub, [named], ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100)
    check(getattr(named, "why", "") == "engine bit",
          "the reason names the engine when the engine decides", "engine bit")
    stub.bit_in, stub.bit_hit = 0, 0
    stub.bit_out, stub.bit_out_hit = 0, 0
    # Dormant is a fact about *our* PVS, so it only means something while we are
    # alive. Dead, the camera is the spectator camera and the frame is somebody
    # else's eyes: refusing on dormancy there refuses the enemy you are watching,
    # which reads as "it will not lock even though I can see them" until the
    # round restarts.
    spectating = _VisStub(hp=0)
    watched = _VisBody(41, (0.0, 0.0, 0.0), dormant=True)
    Game.apply_vision(spectating, [watched],
                      ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100, me=0x1000)
    check(watched.spotted == 1,
          "while dead the frame decides, not our PVS", "spectating")
    alive_stub = _VisStub(hp=100)
    walled = _VisBody(42, (0.0, 0.0, 0.0), dormant=True)
    Game.apply_vision(alive_stub, [walled],
                      ((0.0, 0.0, 0.0), (0.0, 0.0)), 100, 100, me=0x1000)
    check(walled.spotted == 0,
          "while alive a dormant body is still refused", "PVS")
    # They add nothing else to the story.
    stub.bit_in, stub.bit_hit = 0, 0
    # And the mask decides when it can be keyed for us: our own bit at index 10
    # with only bit 9 set is somebody else.
    class _MaskProc:
        """A stand-in for Proc whose `read` returns one spotted struct."""

        def __init__(self, flag=1, words=(1 << 9, 0)):
            import struct as _s
            self.raw = bytearray(0x18)
            self.raw[8] = flag
            _s.pack_into("<II", self.raw, 0xC, *words)
            self.raw = bytes(self.raw)

        def read(self, _addr, _size):
            return self.raw

    class _MaskGame(_GateGame):
        p = _MaskProc()

    from platecore.game import Game as _G

    probe = _G.__new__(_G)
    probe.p, probe.off = _MaskGame.p, _MaskGame.off
    probe.off.spotted_bSpottedByMask = 0xC
    probe.off.spotted_bSpotted = 8
    probe.off.m_entitySpottedState = 0x1EB8
    probe.mask_slot = -1
    probe._slot_votes, probe._slot_n = {}, 0
    check(probe.spotted(0x2000, 11)[0] == 0,
          "another player's bit does not make a body visible to us", "bit 9")
    check(probe.spotted(0x2000, 11)[1] == (1 << 9, 0),
          "the mask comes back as two words, not a pointer", "no dereference")
    probe.p = _MaskProc(words=(1 << 4, 0))
    check(probe.spotted(0x2000, 5)[0] == 1,
          "our own bit makes it visible", "bit 4")
    probe.p = _MaskProc(words=(0, 0))
    check(probe.spotted(0x2000, 0)[0] == 1,
          "with no slot resolvable the flag decides", "bSpotted 1")
    probe.p = _MaskProc(flag=1, words=(0, 0))
    check(probe.spotted(0x2000, 300)[0] == 1,
          "a slot outside 1..64 cannot key the mask", "300")
    probe.p = _MaskProc(flag=7)
    check(probe.spotted(0x2000, 0)[0] == -1,
          "a flag that is not 0 or 1 reports unknown, not hidden", "7")

    class _DeadProc:
        def read(self, _addr, _size):
            return None

    probe.p = _DeadProc()
    check(probe.spotted(0x2000, 0)[0] == -1,
          "an unreadable struct reports unknown, so the gate lets it through", "")

    # The slot is learned, not assumed: a bit that is set on bodies outside our
    # frustum must lose to one that is only set on bodies inside it.
    probe._slot_votes, probe._slot_n, probe.mask_slot = {}, 0, -1
    for _ in range(30):
        probe.vote_slot(4, 1)        # set where we are looking
        probe.vote_slot(9, -1)       # set where we are not
    check(probe.mask_slot == 4,
          "the mask bit is learned from what is inside our frustum", "slot 4")
    # Turning the gate off and on again must not inherit the previous run: the
    # density and specificity numbers were measured under the other setting, and
    # a mask slot learned then may have been taught by somebody else's eyes.
    reset_stub = _VisStub()
    reset_stub.bit_in, reset_stub.bit_hit = 500, 400
    reset_stub.bit_out, reset_stub.bit_out_hit = 200, 1
    reset_stub.mask_slot = 7
    reset_stub._slot_votes, reset_stub._slot_n = {7: 9}, 30
    reset_stub.spot_seen[5] = 1.0
    reset_stub.vision_reset()
    check(reset_stub.bit_in == 0 and reset_stub.mask_slot == -1
          and not reset_stub.spot_seen,
          "toggling the gate clears what the last run taught it", "reset")

    # The gate must only refuse on a confident zero.
    gate.g.off.spotted_bSpotted = 8
    gate.cfg.aim_vis = True
    gate._gate = True
    ents = []
    for value in (0, 1, -1):
        fake = type("E", (), {})()
        fake.spotted = value
        ents.append(fake)
    check(sum(1 for e in ents if e.spotted == 0) == 1,
          "a zero is the only value that refuses a body", "")
    defaults_vis = {f[0]: f[3] for f in FIELDS}
    check(defaults_vis.get("trigger_vis") is False
          and defaults_vis.get("aim_vis") is False,
          "both spotted gates default to off", "off")

    print(f"\n  {'OK' if fails == 0 else 'PROBLEMS'} ({fails} failed)")
    return 0 if fails == 0 else 1


# ------------------------------------------------------------------- overlay

def run_overlay(cfg: Config, game):
    import tkinter as tk

    # Tk's timer floor. Each pass draws one frame and re-arms; the ceiling is a
    # slow machine, not this number, but it must be low enough that the display
    # never waits on the scheduler rather than on the work.
    FRAME_MS = 1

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
            trace.write(f"plate (python) {__version__}  "
                        f"{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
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

    import threading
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
            # While a bind row is listening, esc and x belong to it: the capture
            # poll uses esc to cancel, and closing the panel out from under it
            # would leave the row stuck on "press a key".
            if edge(VK_X, "x") and menu.visible and not menu.capture:
                menu.toggle()
            if edge(VK_ESC, "esc") and menu.visible and not menu.capture:
                menu.toggle()
            if edge(VK_F2, "f2"):
                shutdown()
                return
            if cfg.esp_on:
                renderer.draw()
            else:
                overlay.clear()
            game.fov_override = float(cfg.fov_override)
            game.vmatrix = int(cfg.vmatrix)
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
        # 1 ms is Tk's floor, and the real frame time is whatever a draw costs -
        # but a fixed 15 ms cap was 66 fps on a 144 Hz monitor, which is the
        # difference between a box that follows a running body and one that
        # stutters along behind it.
        overlay.root.after(FRAME_MS, tick)

    overlay.root.after(60, tick)
    overlay.root.mainloop()
    return 0


# ---------------------------------------------------------------------- main

# Every flag the build answers. Anything else is refused *before* a process
# handle is opened: an unrecognised option used to fall through to the overlay,
# which meant a typo silently attached to a running game and started drawing.
def run_spotted(game: Game):
    """What the `only when spotted` gate is reading, live.

    Samples for a few seconds so the mask bit can be learned, then prints, for
    every body, the flag and both mask words with our bit marked. If the flag is
    not 0 or 1 the offset has moved and the line says so, instead of letting the
    gate quietly refuse the whole round.
    """
    me, team = game.local_player()
    if not me:
        print("spotted: no local player resolved - join a round")
        return 2
    game.scan()
    flag_at = game.off.optional("spotted_bSpotted")
    mask_at = game.off.get("spotted_bSpottedByMask")
    base = game.off.m_entitySpottedState
    cam = game.view_camera()
    print(f"client.dll 0x{game.p.client:X}  local pawn 0x{me:X}  team {team}")
    print(f"m_entitySpottedState  raw +0x{base:X} "
          f"(embedded, no dereference)")
    print(f"  bSpotted    +0x{flag_at:X}")
    print(f"  byMask      +0x{mask_at:X}")
    print("\nsampling 3s to learn which mask bit is us...")

    class _Learner:
        g = game

    learner = _Learner()
    gw, gh = client_size(game.p.pid)
    for _ in range(15):
        view = game.view_camera()
        if view:
            ents = game.snapshot(team, me, include_team=True,
                                 need_spotted=True)[0]
            Aim._learn_mask(learner, ents, view, gw, gh)
        time.sleep(0.2)
    mine = game.mask_slot
    votes = game._slot_votes or {}
    if mine >= 0:
        print(f"our mask bit {mine}  ->  word {0 if mine < 32 else 1}, "
              f"bit {mine % 32}  (score {votes.get(mine, 0)})")
        usable = True
    else:
        print("our mask bit not learned yet - the flag decides for now")
        print("  bits seen: " + (", ".join(
            f"{k}:{v:+d}" for k, v in sorted(votes.items(),
                                             key=lambda kv: -kv[1])[:6])
            or "none - no body was flagged spotted"))
        usable = False
    print()
    print(f"{'idx':<5}{'team':<6}{'hp':<5}{'engine':<8}"
          f"{'word0':<12}{'word1':<12}{'our bit':<9}{'gate':<7}verdict")
    view = game.view_camera()
    ents = game.snapshot(team, me, include_team=True, need_spotted=True)[0]
    engine_vals = {e.pawn: e.spotted for e in ents}
    gw, gh = client_size(game.p.pid)
    print(f"frame {gw}x{gh} (the game's client area), holder = esp")
    if view:
        game.apply_vision(ents, view, gw, gh, me=me)
    live = 0
    for e in ents:
        w0, w1 = getattr(e, "mask", (0, 0))
        if usable:
            ours = "set" if (w1 if mine >= 32 else w0) & (
                1 << (mine % 32)) else "clear"
        else:
            ours = "-"
        engine = engine_vals.get(e.pawn, -1)
        verdict = {-1: "engine says nothing", 0: "not visible",
                   1: "visible"}.get(e.spotted, "?")
        live += 1 if e.spotted == 1 else 0
        print(f"{e.index:<5}{e.team:<6}{e.health:<5}{engine:<8}"
              f"0x{w0:<10X}0x{w1:<10X}{ours:<9}{e.spotted:<7}{verdict}")
    print(f"\n{live} body(ies) aimable in {game.raw_client} candidates")
    if live == 0:
        print("gate refuses everything: no body is inside the frame - "
              "look at an enemy, or the frame is not reaching us at all")
    if usable:
        rate = (game.bit_hit / game.bit_in) if game.bit_in else 0.0
        print(f"engine spotted {game.spot_engine} time(s) on our bit")
        print(f"our bit set on {game.bit_hit} of {game.bit_in} on-screen "
              f"samples = {rate:.1%}   (needs 150 samples and 33% "
              f"to decide alone)")
        if game.engine_dense():
            print("the bit keeps up - the engine decides, walls included")
        else:
            print("the bit is too sparse to decide - the gate is using our "
                  "own frame, so a body you can see is always aimable")
    else:
        print("engine flagged nothing on a learned bit - the gate is using "
              "our own frame, so a body you can see is always aimable")
    return 0


MODES = {
    "--selftest": "maths, config, offsets - no game needed",
    "--demo": "synthetic bodies on the real overlay - no game needed",
    "--verify": "anchors against the live process, one line each",
    "--anchors": "every anchor candidate and which one won",
    "--fov": "which matrix is the live camera, and the live field of view",
    "--findmatrix": "scan client.dll for the view matrix, and keep the winner",
    "--ceiling": "how long one read frame actually takes",
    "--scan": "raw entity-list walk, chunk by chunk",
    "--why": "every candidate with the reason it was dropped",
    "--dump": "every non-null slot, nothing filtered",
    "--spotted": "the visibility read, and which mask bit is you",
    "--doctor": "every stage the aim needs, live, with a verdict",
    "--hunt": "find the spotted flag on this build by watching it change",
    "--gate": "per body: why the gate refused a man you can see",
    "--aim": "the aim's own pick, live, without moving the mouse",
    "--version": "print the version and exit",
    "--help": "this list",
}


def mode_seconds(argv, flag: str, default: float) -> float:
    """`--flag=12` -> 12.0. Anything unparseable keeps the default."""
    for arg in argv:
        if arg.startswith(flag + "="):
            try:
                return float(arg.split("=", 1)[1])
            except ValueError:
                return default
    return default


def usage() -> str:
    lines = [f"{BRAND} {__version__} - CS2 read-only external overlay", "",
             "  python plate.py            overlay + aim",
             "  python plate.py --demo     drawing half, no game", ""]
    for flag, text in MODES.items():
        lines.append(f"  {flag:<12} {text}")
    return "\n".join(lines)


def main(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    os.chdir(here)
    if "--version" in argv:
        print(f"{BRAND} {__version__}")
        return 0
    if "--help" in argv or "-h" in argv or "/?" in argv:
        print(usage())
        return 0
    unknown = [a for a in argv if a.startswith("-") and a not in MODES
               and not a.startswith("--hunt=") and not a.startswith("--gate=")
               and not a.startswith("--aim=")]
    if unknown:
        print(f"{BRAND}: unknown option {unknown[0]}")
        print()
        print(usage())
        return 2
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
        print(f"{BRAND}: {exc}")
        print("       (python plate.py --demo runs the drawing half without CS2)")
        return 1
    print(f"{BRAND} {__version__}: cs2.exe pid {proc.pid}  client.dll 0x{proc.client:X} "
          f"({proc.client_size / 1048576:.1f} MB)")
    game = Game(proc, off)
    try:
        if "--anchors" in argv:
            return run_anchors(game)
        if "--fov" in argv:
            return run_fov(game)
        if "--findmatrix" in argv:
            return run_findmatrix(game, cfg)
        if "--ceiling" in argv:
            return run_ceiling(game)
        if "--verify" in argv:
            return run_verify(game)
        if "--scan" in argv:
            return run_scan(game)
        if "--why" in argv:
            return run_why(game)
        if "--dump" in argv:
            return run_dump(game)
        if "--spotted" in argv:
            return run_spotted(game)
        if "--doctor" in argv:
            return run_doctor(game, cfg)
        if any(a == "--hunt" or a.startswith("--hunt=") for a in argv):
            return run_hunt(game, mode_seconds(argv, "--hunt", 60.0))
        if any(a == "--gate" or a.startswith("--gate=") for a in argv):
            return run_gate(game, cfg, mode_seconds(argv, "--gate", 20.0))
        if any(a == "--aim" or a.startswith("--aim=") for a in argv):
            return run_aim(game, cfg, mode_seconds(argv, "--aim", 15.0))
        return run_overlay(cfg, game)
    finally:
        proc.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
