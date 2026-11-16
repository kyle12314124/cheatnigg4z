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
    python plate.py --scan     raw entity-list walk, chunk by chunk
    python plate.py --why      every candidate, with the reason it was dropped
    python plate.py --dump     every non-null slot, nothing filtered

Files next to this script:
    offsets.cfg      hex offsets, refreshed after a CS2 patch
    plate.ini        settings, created on first run, saved on F2
    plate_trace.txt  one line a second while the overlay runs

Keys: F1 menu on/off, x or ESC closes the menu, F2 exits and saves.
"""

from __future__ import annotations

import math
import os
import struct
import sys
import time

from platecore import __version__
from platecore.aim import Aim, aim_counts, aim_point_for, humanise, lead_point
from platecore.config import BY_ATTR, FIELDS, Config
from platecore.demo import DemoGame
from platecore.esp import Renderer
from platecore.game import AIM_BONES, BODY_BONES, Game
from platecore.mathx import (CHUNK_COUNT, PITCH_CANDIDATES, angles_to, clamp,
                             dist3, health_colour, norm_deg, pitch_for,
                             plausible, project)
from platecore.offsets import Offsets
from platecore.proc import Proc, find_game_window, focus_window, key_down
from platecore.ui import (VK_ESC, VK_F1, VK_F2, VK_X, Menu, Overlay, key_name)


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
    if me:
        eye = game.eye_position(me)
        print(f"  team {team}   eye "
              f"{' '.join(f'{v:.0f}' for v in eye) if eye else 'unreadable'}")
        game.probe_pitch()
        print(f"  pitch 0x{game.pitch_in_use:X}"
              f"{'' if game.pitch else ' (not detected - check dwEntityList)'}")
        names = game.controller_names()
        print(f"  controllers with a name: {len(names)}")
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
    # Two things have to hold - a narrower view projects a body further from the
    # centre, and the tans recovered from the view matrix agree with the
    # fallback layout at the default aspect, or the reciprocal is backwards.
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

    print(f"\n  {'OK' if fails == 0 else 'PROBLEMS'} ({fails} failed)")
    return 0 if fails == 0 else 1


# ------------------------------------------------------------------- overlay

def run_overlay(cfg: Config, game):
    import tkinter as tk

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
        overlay.root.after(15, tick)

    overlay.root.after(60, tick)
    overlay.root.mainloop()
    return 0


# ---------------------------------------------------------------------- main

def main(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    os.chdir(here)
    if "--version" in argv:
        print(f"plate {__version__}")
        return 0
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
        print(f"plate: {exc}")
        print("       (python plate.py --demo runs the drawing half without CS2)")
        return 1
    print(f"plate {__version__}: cs2.exe pid {proc.pid}  client.dll 0x{proc.client:X} "
          f"({proc.client_size / 1048576:.1f} MB)")
    game = Game(proc, off)
    try:
        if "--anchors" in argv:
            return run_anchors(game)
        if "--verify" in argv:
            return run_verify(game)
        if "--scan" in argv:
            return run_scan(game)
        if "--why" in argv:
            return run_why(game)
        if "--dump" in argv:
            return run_dump(game)
        return run_overlay(cfg, game)
    finally:
        proc.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
