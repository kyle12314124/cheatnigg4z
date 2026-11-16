# plate — Python edition

A read-only external overlay for CS2, written in plain Python. No compiler, no
pip, no runtime to install, no DLL to drop next to the game.

```
run.bat            (or: py -3 plate.py)
```

It opens `cs2.exe` with `PROCESS_VM_READ`, reads the entity list and the bone
arrays, and draws onto a transparent, click-through window. `SendInput` moves the
mouse for the aimbot. It never writes to the game, never injects, never loads a
driver, never creates a thread inside the process.

## Requirements

- Windows 10/11, 64-bit.
- **CPython 3.9 or newer, 64-bit** from python.org. Tick *Add python.exe to
  PATH* during setup, or `run.bat` will find it in
  `%LOCALAPPDATA%\Programs\Python\Python3xx`.
- Zero packages. `ctypes` and `tkinter` ship with CPython. If `tkinter` is
  missing, re-run the installer and enable *tcl/tk and IDLE*.
- CS2 in **fullscreen-windowed**. Exclusive fullscreen hides any overlay.
- `offsets.cfg` — hex offsets, refreshed after a CS2 patch.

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
VK works too (`0x10` shift, `0x12` alt, `0x41` A .).

## Commands

```
python plate.py             overlay + aim
python plate.py --selftest  maths, config, offsets - no game needed
python plate.py --demo      synthetic bodies on the real overlay - no game needed
python plate.py --verify    anchors against the live process, one line each
python plate.py --anchors   every anchor candidate and which one won
python plate.py --fov       which matrix is the live camera, and the live field of view
python plate.py --findmatrix scan client.dll for the view matrix, and keep the winner
python plate.py --ceiling   how long one read frame actually takes
python plate.py --scan      raw entity-list walk, chunk by chunk
python plate.py --why       every candidate with the reason it was dropped
python plate.py --dump      every non-null slot, nothing filtered
```

`--selftest` is the first thing to run after installing Python. 59 checks, no
game required: the projection, the aim sign against the projection, the config
round-trip, the anchor parser, the pitch detector, that every module imports, and
that every internal call matches its definition.

`--demo` puts four synthetic bodies on the real overlay — boxes, skeletons,
health bars, eye rays, a radar, one that blinks out and leaves a ghost box. If
those move smoothly over the desktop, the drawing half is proven and anything
wrong later is a read.

`--anchors` is the one to run after a CS2 patch:

```
  anchor                      won         candidates
  dwEntityList                0x27130E8   0x27130E8, 0x21BD9A0  <-
  dwLocalPlayerPawn           0x255E658   0x255E658, 0x2553D38  <-
```

`--dump` is the one to reach for when bodies are missing. `--why` only shows what
survived the filters; `--dump` shows whether the player was in the entity list at
all.

## Features

**ESP**

| feature | setting |
|---|---|
| boxes — full, corner brackets, or both | `esp.box`, `esp.box_style` |
| dark outline, stippled fill | `esp.outline`, `esp.fill` |
| skeleton, 5 chains, tapered | `esp.skeleton` |
| health bar with gradient and number | `esp.health`, `esp.health_num` |
| armour bar | `esp.armour` * |
| head dot | `esp.head_dot` |
| eye ray out of the head | `esp.eye_ray` |
| names from the controller | `esp.names` |
| distance in metres | `esp.distance` |
| weapon name | `esp.weapon` * |
| teammate colouring | `esp.teammates` |
| visibility — ignore, fade, or hide | `esp.vis` |
| offscreen chevrons for bodies behind you | `esp.offscreen` |
| ghost box on the last known spot | `esp.ghost_ms` |
| max distance filter | `esp.max_dist_m` |

**Radar** — circular, rotates with the view or stays north-up, one dot per body,
placed in any corner (`radar.*`).

**Aim & recoil** — the solver aims from the **same camera the boxes are drawn
with**. When the view matrix is live that camera already contains the spray
punch, so nothing is added twice; the correction becomes zero where the box is,
which is why a spray stops climbing. The matrix is re-read every frame, because
a 30 ms cache at 144 fps is four frames of stale camera and looks like boxes
detaching from bodies. Kinematics: head / neck / chest / pelvis, fov circle,
smooth, settle, step ceiling, lead, humanise, spotted-only.

**Triggerbot** — on-target px, minimum gap, burst count, spotted-only.

**Hud** — watermark with fps and body counts, crosshair, hit marker, and a C4
timer once the bomb offsets are filled in.

Fields marked `*` need an optional offset from your own build — see below.

## How it reads the game

| step | how |
|---|---|
| process | Toolhelp snapshot → pid, then `client.dll` base and size |
| anchors | every value in `offsets.cfg` for an anchor is validated against the live process; the first that produces a coherent chunk table wins, and the winner is cached |
| entity list | `client.dll + dwEntityList` → chunk table → 512-slot chunks |
| slot pitch | **measured at runtime**: find our own pawn (0x78/0x70/0x80/0x68/0x88); with no pawn to anchor on, score each candidate by how many plausible bodies it yields and take a clear winner, then remember it in `esp.pitch` |
| which objects are bodies | any client-class object with `0 < health <= 100`. Controllers carry the same team and scene node but health 0, which keeps them out without matching our own class |
| names | controllers are kept aside and their `m_hPlayerPawn` handle is followed back to a pawn |
| pawn scalars | one bulk read spanning `m_pGameSceneNode` .. `m_iTeamNum` |
| origin | `scene node + snAbsOrigin` |
| bones | the skeleton pointer is found by shape (pelvis on the origin, head 40–120 units up), then a 0x20-stride array |
| camera | `view_camera()` — the eye and the eye angle of **our own pawn**, plus the recoil punch. That is the only camera this overlay draws from by default: it is the one that can be verified, and a matrix that is not ours cannot move a box out of place. `esp.matrix_cam` hands the camera to the matrix as well, which is what follows your spectate view after you die |
| matrix proof | two rays along **our own** eye angle: one 500 units straight ahead, which must land near the centre column, and one 120 units to the right of it, which must land somewhere else. That second ray is what tells a real lens from a collapsed one — a bogus matrix puts every bone on the same pixel and the whole overlay becomes a dot at the crosshair. Field-of-view independent, so it passes through a scope. The chosen matrix is **re-proved every frame**; one that fails is blacklisted for five seconds and the overlay draws from our own pawn instead |
| fallback finder | if no offset in `offsets.cfg` is the live camera, the overlay **scans `client.dll` and the rendering modules** (`engine2.dll`, `scenesystem.dll`, `materialsystem2.dll`, `rendersystemdx11.dll`) in readable slices: unit-length third row, orthogonal first two rows, a 20–160° lens, both storage orders — then takes a **second snapshot 120 ms later**, because a live matrix follows the camera and a constant table does not. `--findmatrix` runs the same scan and writes `esp.vmatrix` |
| recoil punch | `m_angEyeAngles` is the **un-punched** aim; the frame is drawn from those angles **plus** the punch. So `view_camera()` adds it, and both the boxes and the solver read that one camera — no second place can disagree about the recoil. `PunchCal` watches the deltas while you spray and flips itself to "already in the angles" if that is what your build does. `esp.punch` forces either |
| field of view | the ratio of the matrix row lengths — `|row3| / |row0|` and `|row3| / |row1|` — is `tan(hfov/2)` and `tan(vfov/2)`. No camera, no validation, no eye read, so scoping is corrected even on a build where the camera cannot be recovered. `esp.fov` overrides it by hand |
| projection | angle projection from our own pawn, with the **lens taken from the matrix rows**. A wrong matrix can then only be wrong about the zoom, never about where a body is |
| lens choice | the world is drawn with the **widest** matrix on the card, so of every matrix-shaped window the widest one wins. A viewmodel or scope-render pass shares our eye and our direction and differs only in being tighter, and anything below a 25&deg; horizontal lens is refused outright — that is how a 17.5&deg; impostor turned 13 bodies into zero boxes |

Two things exist because they were the failure mode:

- **The slot pitch is measured, never trusted.** Read a 0x78 chunk at 0x70 and
  every entry is eight bytes off, so offset 0 — the entity — is never touched,
  the list looks empty, and the ESP is blank while the match is full.
- **Body acceptance is decoupled from our own class.** While spectating, our pawn
  is a different class; matching it dropped every player in the match.

## Optional offsets

`offsets.cfg` ships with a block of fields set to `0`. A `0` means the feature
that needs it switches itself off — no wrong bar, no invented name:

```
m_ArmorValue 0
m_bHasHelmet 0
m_bIsScoped 0
m_flFlashDuration 0
m_pWeaponServices 0
m_hActiveWeapon 0
m_iItemDefinitionIndex 0
m_flC4Blow 0
...
```

Fill them from a dump of your own build (`--anchors` lists what is still unset)
and armour, gear flags, weapon names and the bomb timer light up without touching
a line of code.

## How the overlay works

| piece | how |
|---|---|
| window | `tkinter` toplevel, `overrideredirect`, `-topmost`, `-transparentcolor` for the background key |
| click-through | `WM_NCHITTEST` answered with `HTTRANSPARENT`, **not** `WS_EX_TRANSPARENT` |
| focus | `WS_EX_NOACTIVATE \| WS_EX_TOOLWINDOW`, and focus handed back to the game |
| drawing | canvas items recreated each frame |

Three details here are the difference between working and unusable, and all
three were found the hard way:

- **Tk wraps a toplevel.** `winfo_id()` returns the child that paints; the
  wrapper above it owns the extended styles, the layered colour key, and the
  incoming `WM_NCHITTEST`. Styles and hooks applied to the child fix nothing and
  can kill painting.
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

F1 opens the panel: seven tabs, dark to match the overlay, everything on one
screen at 412×560.

| tab | holds |
|---|---|
| ESP | draw, info and filter — every box, bar, label and ray |
| RADAR | radar on/off, corner, size, zoom, rotation |
| AIM | aimbot, bind, bone, fov, smooth, settle, step, lead, humanise, rcs |
| TRIGGER | triggerbot, bind, on-target px, gap, burst |
| COLOURS | enemy, teammate, target, skeleton, text — six hex digits each |
| MISC | watermark, crosshair, hit marker, sensitivity, flips |
| STATUS | live fps, pitch, candidates, drawn, visible, aim error, dx/dy, dpp |

- A **bind row** captures by itself: click the row, release everything, then
  press the key or mouse button you want. It polls `GetAsyncKeyState`, so it
  works while the panel is not focused. Three details make it behave:

  - it waits for a genuinely quiet keyboard and mouse before arming, so the
    click that opened the row — and any key you were already resting on — can
    never win the capture;
  - it scans mouse buttons first, then digits and letters. Walking virtual-key
    codes upward hands the bind to the lowest number that is down, which is
    always the left mouse button;
  - it has exits. `esc` cancels, `delete` clears, right-click on the row clears
    it, and the row reverts after eight seconds untouched.

  A bind of `none` means that feature never fires — which is also how you turn
  the aimbot's mouse button off without turning the aimbot off.
- **sliders** are canvas widgets, not `tk.Scale`. `tk.Scale` draws its thumb in
  the widget background colour, so on a dark panel the knob is invisible and
  there is nothing to grab.
- **save** writes `plate.ini`, **defaults** reloads the built-in values into the
  panel without touching the file until the next save, **exit** is the same as
  F2.

ttk is deliberately not used anywhere: its native Windows theme ignores custom
colours, so a themed panel ends up half grey and looks like a 2009 installer.

## Aim

The solver aims the **raw eye angle** and converts the degree delta to mouse
counts:

```
counts = degrees / (sens * m_yaw)
```

Yaw is left-handed: the right vector is `(sin yaw, -cos yaw)`, so turning right
*decreases* yaw and a target on the right needs negative `dx`. Pitch is positive
downward and `dy` positive is downward too. If a build ever reports the opposite
handedness, `aim.flip_yaw 1` / `aim.flip_pitch 1` flips it without touching code.

Three things keep the lock stable:

- **One correction per game frame.** The eye angle only changes after the game
  consumes the previous mouse delta. Correcting again against the same stale
  reading stacks moves, the crosshair overshoots, and it looks like the aim is
  turning away and then hunting back.
- **Self-calibration.** Every correction is a measurement: the angle changed by
  some amount, and `degrees / counts` is the real ratio. That ratio is learned
  with an exponential average, so an `aim.sens` that does not match the game
  corrects itself. A target behind the shoulder (over 90° of yaw) is refused
  rather than spun to.
- **Recoil compensation is optional and off the ESP path.** The ESP subtracts aim
  punch so boxes do not climb with a spray; the solver adds it back so bullets
  land on the body instead of over the head.

| setting | meaning |
|---|---|
| `aim.fov_px` | how far from the crosshair a target can be, in pixels |
| `aim.smooth` | divide each correction by this; 1 = lock, 2-3 = a visible pull |
| `aim.settle_px` | stop correcting inside this error |
| `aim.max_step` | ceiling on one correction, in mouse counts |
| `aim.bone` | 0 head, 1 neck, 2 chest, 3 pelvis — falls back down the chain |
| `aim.human` | hold back a random fraction of each correction |
| `aim.vis` | only take bodies the server says you can see |
| `aim.rcs` | compensate the spray pattern |
| `aim.lead_ms` | predict a moving head this far ahead; 0 = aim at the model |
| `aim.refocus` | hand focus back to the game while a bind is held |
| `trigger.px` | how close to the head counts as "on target" |
| `trigger.burst` | 0 = held trigger, above 0 = that many clicks per press |

The STATUS tab shows `dx` (last correction sent) and `dpp` (learned degrees per
count). If `dpp` settles near your real `sens * m_yaw`, calibration has converged.

## Files it writes

```
plate.ini         settings, created on first run, saved on F2
plate_trace.txt   one line a second while the overlay runs
```

```
t    3110  pawn 42B27307000 team 3  pitch 70  cand 9  drawn 9  en 5 tm 4
raw 11  aim idx 20 px 12.4  aimable 5  dx +4,-1  dpp 0.0220  drops [dead x1]
```

| field | meaning |
|---|---|
| `pitch` | slot pitch in use; a `!` after it means detection failed |
| `cand` | bodies the list offered — compare with the scoreboard |
| `drawn` | bodies that got a box |
| `en` / `tm` | enemy / teammate |
| `raw` | client-class objects seen, before any filtering |
| `aimable` | bodies the aim solver would receive right now |
| `drops` | why the rest were not drawn |
| `fov` | where the field of view came from — `view matrix` means the scope is tracked, `fallback constant` means it is not, `manual` means `esp.fov` is set |
| `hfov` | the horizontal field of view in use right now; it must drop when you scope |
| `punch` | what the camera does with the recoil: `in` (already in the eye angles), `+punch` (added), `auto, n sample(s)` while it has not seen a spray yet |
| `matrix` | `strong` proved by our own view, `weak` recovered but unconfirmed, `scanning`, `none`, or `fault: <why>` |
| `scan` / `faults` | the module scan's state, and how many times a matrix was thrown out for not being the camera |

## When nothing shows up

1. `python plate.py --selftest` — if this fails, it is the install, not the game.
2. `python plate.py --anchors` — read it in a **round**. A stale anchor shows here.
3. `python plate.py --verify` — both lines should PASS.
4. `python plate.py --why` — every candidate and every drop reason.
5. `pitch 0x. (not detected)` in the panel is normal in the menu: there is no
   pawn to find. In a round it means `dwEntityList` is wrong for this build.
6. Still nothing: `offsets.cfg` is stale after a CS2 patch. Add the new value to
   the front of the comma-separated list for that anchor and restart.
7. Window visible but no boxes: make sure CS2 is fullscreen-**windowed**, and
   that `esp.on 1` in `plate.ini`.
8. Boxes right at hip fire but tiny the moment you scope: the field of view is
   coming from the fallback constant, so the overlay is drawing with the
   wide-angle lens. F1 &rarr; STATUS reads `fov <source> matrix <state>`:
   `fallback constant` means no lens was found. The scan starts on its own and
   walks `client.dll` plus the rendering modules — `scan` should read
   `scanning`, then `found N`. If it reads `no match`, the matrix is not a plain
   float array on your build: run `python plate.py --findmatrix` and send the
   output, and meanwhile set `esp.fov` (106 hip fire, 40 scoped, 15 AWP) which
   fixes the boxes immediately.
9. Boxes drawn from your own corpse after you die: `--fov` prints the distance
   between the recovered camera and your pawn's eye — while spectating it should
   be large, and the boxes should follow the spectated view.
10. **Boxes climb off the bodies during a spray, and the aim follows them:** the
    punch convention is wrong for your build. `m_angEyeAngles` is the
    un-punched aim, so the overlay adds `m_aimPunchAngle`; if your build already
    writes the punched view into the eye angles that addition lifts every box by
    the punch. F1 &rarr; STATUS shows `punch in` or `punch +punch`. Set
    **recoil punch** on the ESP tab to force the other one.
11. Boxes in the wrong place, or **no boxes at all while bodies are listed**:
    turn **matrix camera** off (it is off by default). The lens still comes from
    the matrix, so the scope still tracks, but the camera is your own pawn and
    cannot be wrong. `faults` in STATUS counts the times a matrix was thrown out
    for not being the camera.

## Layout

```
plate.py            entry point, CLI, selftest, overlay loop
platecore/
  proc.py           ctypes: process handle, reads, input, window focus
  mathx.py          angles, projection, distance, colour ramp
  offsets.py        the config file parser, with candidate lists
  config.py         the settings table - load, save, defaults
  game.py           anchors, entity walk, pitch detection, bones, snapshots
  esp.py            every pixel the overlay draws
  aim.py            the solver, the trigger, humanise, lead
  ui.py             the overlay window and the settings panel
  demo.py           a synthetic match for --demo
```

`_smoke.py` is a developer check: it builds the real overlay, the real renderer
and the real panel, draws frames against the demo game, cycles every box style
and visibility mode, then tears down. Run it after changing anything visual —
it throws instead of letting a typo reach a live match.
