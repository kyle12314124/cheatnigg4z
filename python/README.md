# plate — Python edition

A read-only external overlay for CS2, written in plain Python. No compiler, no
pip, no Visual C++ runtime, no DLL to drop next to the game.

```
python run.bat            (or: py -3 plate.py)
```

What it does is what the C++ build does: opens `cs2.exe` with
`PROCESS_VM_READ`, reads the entity list and the bone arrays, and draws boxes,
skeletons and health bars on a transparent, click-through window. It never
writes to the game, never injects, never loads a driver, never creates a thread
inside the process.

## Requirements

- Windows 10/11, 64-bit.
- **CPython 3.9 or newer, 64-bit** from python.org. Tick *Add python.exe to
  PATH* during setup, or `run.bat` will find it in
  `%LOCALAPPDATA%\Programs\Python\Python3xx`.
- Zero packages. `ctypes` and `tkinter` ship with CPython. If `tkinter` is
  missing, re-run the installer and enable *tcl/tk and IDLE*.
- CS2 in **fullscreen-windowed**. Exclusive fullscreen hides any overlay.
- `offsets.cfg` — the same file the C++ build reads. The copy next to this
  script is used first, then `..\offsets.cfg`.

## Keys

| key | action |
|---|---|
| F1 | show / hide the menu |
| x or ESC | close the menu |
| F2 | save `plate.ini` and exit |
| aim bind (default mouse 5) | hold to aim |
| trigger bind (default mouse 4) | hold to auto-fire when on target |

Mouse virtual-key codes for `aim.bind` / `trigger.bind` in `plate.ini`:
`0x01` left, `0x02` right, `0x04` middle, `0x05` X1, `0x06` X2. Any keyboard
VK works too (`0x10` shift, `0x12` alt, `0x41` A …).

## Commands

```
python plate.py             overlay + aim
python plate.py --selftest  maths, config and offset parsing - no game needed
python plate.py --demo      synthetic bodies on the real overlay - no game needed
python plate.py --verify    offsets against the live process, one line each
python plate.py --scan      raw entity-list walk, chunk by chunk
python plate.py --why       every candidate with the reason it was dropped
python plate.py --dump      every non-null slot, nothing filtered - the list itself
```

`--selftest` is the first thing to run after installing Python. If it passes,
the machine is fine and any remaining problem is offsets or a game state.

`--dump` is the one to reach for when bodies are missing. `--why` only shows what
survived the filters; `--dump` shows whether the player was in the entity list at
all:

```
   idx  pointer        vt     hp  tm life  scene          dorm  origin
    68  0x49673163000  yes   100   0    2 0x49632C78C80  no    1320   -640    44
  2130  0x4969933B200  yes    94   3    2 0x495BA44EFC0  no    -880    210     0
```

`vt` is whether the object's vtable is inside `client.dll`, `hp`/`tm` are the
pawn's own health and team, `dorm` is the scene node's dormancy flag, and
`origin` is the world position if it resolves. A missing player is either absent
from the list (engine: outside your PVS) or present with `hp 0` (dead) or `vt no`
(not a client entity at all).

`--demo` is the other one to keep: four synthetic bodies walk around the real
overlay with boxes, skeletons, health bars and a blinking one that leaves a grey
ghost box. If those move smoothly over the desktop, the drawing half is proven
and anything wrong later is a read.

## How it reads the game

| step | how |
|---|---|
| process | Toolhelp snapshot → pid, then `client.dll` base and size |
| entity list | `client.dll + dwEntityList` → chunk table → 512-slot chunks |
| slot pitch | **detected at runtime** by finding our own pawn (0x78/0x70/0x80/0x68/0x88); with no pawn to anchor on (dead, spectating, not spawned) it scores each candidate by how many plausible pawns - scene node plus health - it yields, and remembers the answer in `esp.pitch` |
| which objects count as a body | any client-class object with `0 < health <= 100`. Controllers share every other field including team and scene node but carry health 0, which is what keeps them out without needing to match our own class |
| pawn scalars | one bulk read spanning `m_pGameSceneNode` … `m_iTeamNum` |
| origin | `scene node + snAbsOrigin` |
| bones | the skeleton pointer is located by shape (pelvis on the origin, head 40–120 units up), then a 0x20-stride array |
| camera | eye position + `m_angEyeAngles`; the ESP subtracts aim punch while firing |
| projection | world → screen with the engine's Hor+ layout (vertical fov = ¾ horizontal) |

The pitch detection exists because it is the one offset that cannot be
configured safely: read a 0x78 chunk at 0x70 and every entry is eight bytes off,
so offset 0 — the entity — is never touched, and the list looks empty while a
match is running.

## How the overlay works

| piece | how |
|---|---|
| window | `tkinter` toplevel, `overrideredirect`, `-topmost`, `-transparentcolor` for the background key |
| click-through | `WM_NCHITTEST` answered with `HTTRANSPARENT`, **not** `WS_EX_TRANSPARENT` |
| focus | `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`, and focus handed back to the game |
| drawing | canvas items recreated each frame (boxes, skeletons, health bars, ghost boxes) |
| aim input | `SendInput` with `MOUSEEVENTF_MOVE`, relative counts |

Three details here are the difference between working and unusable, and all
three were found the hard way:

- **Tk wraps a toplevel.** `winfo_id()` returns the child that paints; the
  wrapper above it owns the extended styles, the layered colour key, and the
  incoming `WM_NCHITTEST`. Styles and hooks applied to the child fix nothing and
  can kill painting. Everything targets the wrapper.
- **Setting `WS_EX_TRANSPARENT` breaks the colour key**, so the window paints
  nothing at all. Answering `WM_NCHITTEST` with `HTTRANSPARENT` gets the same
  mouse pass-through without touching the layered attributes.
- **A focused overlay shows the mouse cursor.** CS2 hides the hardware cursor
  only while its own window is active, so one activating window means the game
  stops reading raw mouse and every aim correction drags a visible arrow across
  the desktop. The overlay is `WS_EX_NOACTIVATE`, the menu starts hidden, and
  closing the menu — or holding an aim/trigger bind while something else has
  focus — hands focus back to CS2 (`aim.refocus 0` disables that).

## Menu

F1 opens the panel: five tabs, dark to match the overlay, everything on one
screen at 408×530.

| tab | holds |
|---|---|
| ESP | overlay, boxes, skeleton, health bar, labels, teammates, max distance, ghost ms |
| AIM | aimbot, hold-to-aim bind, fov, smooth, settle, max step, lead |
| TRIGGER | triggerbot, bind, on-target px, minimum gap |
| MISC | game sens, m_yaw, flip yaw, flip pitch, grab focus |
| STATUS | live fps, reads, pitch, candidates, target, error, dx, dpp, moves |

- A **bind row** captures by itself: click it, press the key or mouse button.
  It polls `GetAsyncKeyState`, so it works while the panel is not focused, and it
  ignores the click that started it.
- **sliders** are canvas widgets, not `tk.Scale`. `tk.Scale` draws its thumb in
  the widget background colour, so on a dark panel the knob is invisible and
  there is nothing to grab.
- **save** writes `plate.ini`, **defaults** reloads the built-in values into the
  panel without touching the file, **exit** is the same as F2.
- The window title bar is dark via `DwmSetWindowAttribute`; without that, a black
  panel floats inside a bright Windows frame.

ttk is deliberately not used anywhere: its native Windows theme ignores custom
colours, so a themed panel ends up half grey and looks like a 2009 installer.
Every control is a plain tk widget with its colours set.

## Aim

The solver aims the **raw eye angle** (no recoil filter, so it does not chase a
climbing crosshair) and converts the degree delta to mouse counts:

```
counts = degrees / (sens * m_yaw)
```

Yaw is left-handed: the right vector is `(sin yaw, -cos yaw)`, so turning right
*decreases* yaw and a target on the right needs negative `dx`. Pitch is positive
downward and `dy` positive is downward too. If a build ever reports the opposite
handedness, `aim.flip_yaw 1` / `aim.flip_pitch 1` in `plate.ini` flips it without
touching the code.

Two things keep the lock stable:

- **One correction per game frame.** The eye angle only changes after the game
  consumes the previous mouse delta. Correcting again against the same stale
  reading stacks moves, the crosshair overshoots, and it looks like the aim is
  turning away and then hunting back. The solver skips until the angle moves.
- **Self-calibration.** Every correction is a measurement: the angle changed by
  some amount, and `degrees / counts` is the real ratio. That ratio is learned
  with an exponential average, so an `aim.sens` that does not match the game
  corrects itself instead of overshooting every frame. A target behind the
  shoulder (over 90° of yaw) is refused rather than spun to.

| setting | meaning |
|---|---|
| `aim.fov_px` | how far from the crosshair a target can be, in pixels |
| `aim.smooth` | divide each correction by this; 1 = lock, 2–3 = a visible pull |
| `aim.settle_px` | stop correcting inside this error |
| `aim.max_step` | ceiling on one correction, in mouse counts (90 ≈ 2° at 0.022) |
| `aim.flip_yaw` / `aim.flip_pitch` | invert a term if a build's handedness differs |
| `aim.lead_ms` | predict a moving head this far ahead; 0 (default) = aim at the model |
| `aim.refocus` | hand focus back to the game while a bind is held |
| `trigger.px` | how close to the head counts as "on target" for the triggerbot |
| `trigger.delay_ms` | minimum gap between trigger clicks |

The menu shows `dx` (last correction sent) and `dpp` (learned degrees per count).
If `dpp` settles near your real `sens * m_yaw`, calibration has converged.

## Files it writes

```
plate.ini         settings, created on first run, saved on F2
plate_trace.txt   one line a second while the overlay runs
```

The trace line:

```
t    3110  pawn 42B27307000 team 3  pitch 70  cand 9  drawn 9  en 5 tm 4
aim idx 20 px 12.4  aimable 5  drops [dead x1]
```

| field | meaning |
|---|---|
| `pitch` | slot pitch in use; a `!` after it means detection failed |
| `cand` | entities the list offered — compare with the scoreboard's alive count |
| `drawn` | bodies that got a box |
| `en` / `tm` | enemy / teammate |
| `aimable` | bodies the aim solver would receive right now (teammates excluded) |
| `drops` | why the rest were not drawn |

## When nothing shows up

1. `python plate.py --selftest` — if this fails, it is the install, not the game.
2. `python plate.py --verify` — read it in a **round**, not the menu. Both lines
   should PASS.
3. `python plate.py --why` — prints every candidate and every drop reason.
4. `pitch 0x… (not detected)` in the menu is normal: there is no pawn to find.
   In a round it means `dwEntityList` is wrong for this build.
5. Still nothing: `offsets.cfg` is stale after a CS2 patch. Refresh it from a
   new dump.
6. Window visible but no boxes: make sure CS2 is fullscreen-**windowed**, and
   that `esp.on 1` in `plate.ini`.

## Differences from the C++ build

- Same offsets, same walk, same projection, same colours.
- Reads are batched per chunk and cached for 100 ms; a full sweep is 32 bulk
  reads. Drawing is tkinter canvas items, recreated each frame.
- The Python build ships no offset dumper and no live calibration; the C++
  `plate.exe` remains the tool for finding new offsets.
- Performance: fine at 60 fps with ~10 bodies. Python cannot match the C++
  build's read throughput, and does not need to at this scale.
