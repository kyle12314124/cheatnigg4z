# ELYYYKKK — Python edition

A read-only external overlay for CS2, written in plain Python. No compiler, no
pip, no runtime to install, no DLL to drop next to the game. The files keep their
old `plate` names so every existing shortcut, batch file and offset config still
works; only the product name changed.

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
python plate.py --spotted   the visibility read: learns which mask bit is you
python plate.py --doctor    every stage the aim needs, live, with a verdict
python plate.py --hunt      find the spotted flag on this build by watching it change
python plate.py --gate      per body: why the gate refused a man you can see
python plate.py --aim       the aim's own pick, live, without moving the mouse
```

`--selftest` is the first thing to run after installing Python. 94 checks, no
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

`--spotted` samples for three seconds, learns which bit of `m_bSpottedByMask` is
you, then prints the flag and both mask words for every body with your bit
marked. It is the check for the **only when spotted** switch — see *When nothing
shows up*, item 11.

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
| camera | `view_camera()` — the eye position and angles are **recovered from the view-projection matrix**, not read from our own pawn. Same camera while alive, while scoped, and while dead or spectating, when the view belongs to a corpse or to whoever you are watching |
| matrix proof | the matrix carries its own camera axes, and our own feet sit directly under our own eye and below it. A candidate that proves both is used outright; one that only recovers a plausible camera and a sane field of view is used anyway rather than leaving the overlay with nothing. Once chosen it stands for the life of the process, so death changes nothing |
| fallback finder | if no offset in `offsets.cfg` is the live camera, the overlay **scans client.dll for it in the background**: unit-length third row, orthogonal first two rows, a 20–160° lens, a plausible eye — then ranks survivors by whether our own feet project below the crosshair. `--findmatrix` runs the same scan and writes `esp.vmatrix` |
| field of view | the ratio of the matrix row lengths — `|row3| / |row0|` and `|row3| / |row1|` — is `tan(hfov/2)` and `tan(vfov/2)`. No camera, no validation, no eye read, so scoping is corrected even on a build where the camera cannot be recovered. `esp.fov` overrides it by hand |
| projection | through that matrix — the one the frame was drawn with, so scope zoom, viewmodel scale and recoil are exact by construction. Falls back to the angle projection only when no candidate proves itself |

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

F1 opens the panel: a rail down the left, cards on the right, dark to match the
overlay, resizable, and every page scrolls, so nothing is ever cut off. It opens
landscape — `594x406` — and the header is the title bar, so the whole window has
the same soft corner on all four sides.

| page | holds |
|---|---|
| ESP | draw, info and filter — every box, bar, label and ray |
| RADAR | radar on/off, corner, size, zoom, rotation |
| AIM | aimbot, bind, bone, fov, smooth, settle, step, lead, humanise, rcs |
| TRIGGER | triggerbot, bind, on-target px, gap, burst |
| COLOURS | enemy, teammate, target, skeleton, text — six hex digits each |
| MISC | watermark, crosshair, hit marker, sensitivity, flips |
| STATUS | four live tiles, then fps, pitch, candidates, drawn, visible, error |

- **Navigation is a rail, not a tab row.** Seven pills in a row compete with the
  switches underneath — the eye cannot tell which of them is a button and which
  is state. Down the side, navigation has an axis of its own; the active entry
  gets a violet bar and the accent glyph.
- **Scrolling.** The mouse wheel scrolls the current page three rows per notch,
  `PageUp`/`PageDown` scroll five, `Home`/`End` jump to the ends. The thin pill on
  the right is drawn only when the page actually overflows, and it can be
  dragged. Tk has no scrollable frame, so each page is a canvas holding a frame
  that is stretched to the panel's width — which is why rows stay full-width
  when the window is resized instead of shrinking to the left edge.
- **Everything is a custom widget.** `tk.Scale`, `ttk.Scrollbar` and `ttk.Notebook`
  all take their colours from the native Windows theme, which ignores custom
  colours and leaves a themed panel half grey. So: a `round_rect` helper, and on
  top of it a switch (stadium plus knob), a chip (rounded pill sized to its
  text), a slider (thin track, filled portion, white knob) and a rail entry.
  Toggles show state as a shape, not as the word "on" — position first, colour
  second.
- **Sections are rounded cards, two to a row.** Each card is a canvas: a rounded
  rectangle drawn edge to edge with its content placed inside the radius, so the
  corners stay clean and every card gets padding for free. Sections are dealt to
  whichever column is currently shorter, which is what makes the wide window
  worth having instead of one column stretched across 600 pixels.
- **The window itself has no caption.** The header is drawn by the panel and
  doubles as the drag handle — drag it to move the window, the `×` at the right
  closes it. The corners come from the window region (`CreateRoundRectRgn`), a
  soft 9 px, not from paint, so the desktop shows through instead of a light
  square.
- **Fonts are picked at startup.** `Segoe UI Variable` on Windows 11, plain
  `Segoe UI` before it, `Bahnschrift` for the display faces (brand, page titles,
  section captions) and `Cascadia Mono` for every number. Each name falls back to
  one that ships with every Windows, so a machine without the modern faces still
  lays out correctly.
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
The scrollbar is a canvas for the same reason.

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

### Dead, spectating, and the round boundary

Two refusals are not about visibility, and both look exactly like the gate being
broken:

- **Dead.** `tick` returns before picking while `m_iHealth <= 0`, so nothing
  locks while you are spectating, however clearly you can see the enemy. The
  corpse keeps an eye position and an eye angle, so without that guard the solver
  would drag the mouse around while a teammate plays.
- **Dormant, but only while alive.** `e.dormant` means the server stopped
  updating the body because it left *our* PVS. While we are dead the camera is the
  spectator camera — somebody else's eyes — so dormancy says nothing about what is
  on screen. It used to refuse anyway, which meant that watching an enemy die
  showed his box with no lock, and the lock came back the moment you respawned or
  the round restarted. It is now refused only while we are alive, where it is a
  real fact about our own view.

Toggling **only when spotted** now also clears what the last run measured — the
density and specificity counters, the learned mask slot, the frame history. Those
numbers described the previous setting, and a mask slot learned while the gate was
off may have been taught by somebody else's bit.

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
| `aim.max_step` | ceiling on one correction, in mouse counts (default 160) |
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

### Lock speed, and why the slider lied

A correction happens once per rendered frame, and `aim.smooth` divides each one.
That makes it a *per-frame* fraction, which is a unit error: smooth 4 removes a
quarter of the remaining error every frame, so on a 300 fps client the same
setting converges five times faster than on a 60 fps one, and a lock time tuned
on one machine is wrong on the next. `frame_smooth` now scales the divisor by the
measured frame time against a 60 Hz baseline, so a setting means one speed
everywhere. At 60 fps nothing changed.

If locking is slow, three settings decide it, in this order:

```
aim.smooth     1 is a lock. 2-3 is a visible pull. 4+ is a deliberate drag,
               and at 4 a 10 degree error needs about a second to close.
aim.max_step   ceiling per correction, in mouse counts. At aim.m_yaw 0.022,
               50 counts is about 1.1 degrees per frame, so a 10 degree snap
               takes eight frames before smoothing is even considered.
               Default is 160; the panel goes to 400.
aim.fov_px     how far off the crosshair a body can be and still be taken.
               At 110 px the aim only starts moving once the body is inside a
               circle 220 px wide, so most of the travel is yours, not its.
```

`python plate.py --aim` shows that travel as the `px` column: a body 400 px away
is out of a 110 px fov no matter how clearly you can see it.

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

## When nothing shows up
0. `python plate.py --doctor` — one pass over every stage the aim needs, with a
   verdict on each: focus, camera, camera liveness, frame, bodies, bones, gate,
   aim, bind. It names the stage that is failing instead of guessing. The camera
   liveness line is the one that catches the nasty case: if the eye angles stop
   updating, every body projects thousands of pixels off the crosshair and the
   aim looks dead while every anchor still reads PASS.
1. `python plate.py --selftest` — if this fails, it is the install, not the game.
2. `python plate.py --anchors` — read it in a **round**. A stale anchor shows here.
3. `python plate.py --verify` — both lines should PASS. Run it **in a round**:
   on the main menu the engine has not allocated the entity system yet, so every
   world pointer is null and `--verify` says `no world loaded` instead of blaming
   the offsets. A null entity system proves nothing about `offsets.cfg`.
4. `python plate.py --why` — every candidate and every drop reason.
5. `pitch 0x. (not detected)` in the panel is normal in the menu: there is no
   pawn to find. In a round it means `dwEntityList` is wrong for this build.
6. Still nothing: `offsets.cfg` is stale after a CS2 patch. Add the new value to
   the front of the comma-separated list for that anchor and restart.
7. Window visible but no boxes: make sure CS2 is fullscreen-**windowed**, and
   that `esp.on 1` in `plate.ini`.
8. Boxes right at hip fire but tiny the moment you scope: the projection matrix
   is not validating, so the overlay is drawing with the wide-angle fallback.
   Run `--fov` in a round and scope while it prints — the horizontal field of
   view must drop from about 106° to about 40°. Every candidate is printed with
   the reason it was refused.
9. Boxes drawn from your own corpse after you die: same root cause. `--fov`
   shows the distance between the recovered camera and your pawn's eye — while
   spectating it should be large, and the boxes should follow the spectated
   view.
10. **Boxes stutter behind a running body, or shimmer on one standing still.**
    Two separate things, both on the ESP tab and in STATUS:
    - `fps` is the real redraw rate. The loop was capped at a fixed 15 ms — 66
      fps on a 144 Hz monitor, which is a box that stutters along behind a body.
      It now redraws as fast as Tk and the reads allow. If `fps` stays low the
      cost is the snapshot: turn off `skeleton`, `names`, `weapon`, `armour` and
      `flags` until it climbs.
    - **smoothness** blends a box toward its new position while the camera is
      still, and stops blending the instant the view turns. The bones come from
      a running animation, so a walking body moves its head a pixel or two every
      frame; blending removes that shimmer. `0` is raw, `0.5` is the sweet spot,
      above `0.8` starts to feel soft.
11. **The aim only locks once you can see the enemy.** That is the
    **only when spotted** switch on the AIM and TRIGGER tabs. Two signals back
    it, and the one that decides is printed by `--spotted`:

    - `mask bit N` — your own bit in `m_bSpottedByMask`, so a body your
      teammate spotted across the map is **not** targetable. This is the one you
      want, and it is the one that turns on by itself when the field is live.
    - `our own frame` — the fallback, and the only one that can never refuse a
      body you are looking at. A body inside the screen is spotted, and stays
      spotted for 1.2 s after it leaves, the way the radar keeps it painted. It
      kicks in whenever the engine's flag stops updating, which is what happens
      when the patch moves the struct: every body reads 0 forever, and a pure
      flag gate then refuses everybody — the switch looks broken because it is.
    - `dormant` — refused outright, even inside the frame. A dormant body is one
      the server stopped updating because it is outside your PVS: behind
      geometry or across the map. It cannot be on screen, so nothing it says is
      worth aiming at.

    The bit is found by correlation, not from an offset: your bit can only be set
    for a body inside your own view frustum, while a teammate's bit is set for
    bodies anywhere on the map. `python plate.py --spotted` runs the sampler and
    prints the engine value, both mask words, the decided gate value and the
    verdict for every body, so a dead flag is one glance away.

    Both switches default to **off**. The frame fallback cannot tell a body in
    the open from one behind a wall that happens to project on screen — that
    answer costs a map trace, which this build does not do — so treat it as
    "only bodies in front of me", not as "no walls".

    Measured on the 2026-11-18 client, ~4,900 samples over 250 s across seven
    bodies: every byte on the pawn that holds 0/1 and is not constant fails the
    test, either by agreeing with "we see him" no better than chance or by never
    flipping when a body goes behind cover. There is no sparse 64-bit mask
    anywhere in the pawn either. So on this build the field the gate was built
    for is not being written for us at all, and the switch can only mean what
    the fallback does. A real wall test means parsing the map's collision and
    tracing against it, which is a separate build.

    A second run of 2,524 sweeps over 80 s shows the field is not dead, only
    useless for this purpose. `bSpotted` was set 88 times on a body inside our
    frame and 100 times on a body outside it, which is team vision, not ours:
    somebody else's eyes set the flag as readily as ours do, so gating on it
    would lock onto bodies a teammate is watching through a wall. It is also
    sparse, about 3% of the time a body is on screen at all.

    The per-player mask is the half that should disambiguate, and it does respond:
    bits 1 and 2 were set 10 and 9 times, every one of them with the body inside
    our frame and never once outside it. That is the signature of our own bit.
    Ten samples over 80 s is not a gate, though - a bit that is set a tenth of a
    percent of the time cannot decide whether to fire. So the mask is worth
    building on later, and it is not what this build can use now.

    Two things follow from that measurement, and both are in this build:

    - **The engine only decides alone once it has proved it is both dense and
      ours.** Learning which mask bit is ours is not enough. `spot_dense` wants
      150 in-frame samples, our bit set on a third of them, *and* our bit quiet
      on bodies outside our frame (under 2% of at least 100 off-screen samples).
      The second test is the one that matters: `bSpotted` passes the density test
      and fails this one, because a teammate's eyes set it as readily as ours do.
      A gate on that is the reported symptom in one line - **sometimes it locks,
      sometimes it will not, with the enemy plain in front of you**, because it is
      really gating on whether a stranger happens to be watching him. Density
      alone was the bug; specificity is what makes the bit ours.
    - **The aim gets today's frame, the ESP gets the tail.** `apply_vision` takes
      a `hold`: the ESP keeps the 1.2 s tail so a box stays painted while a body
      steps behind cover, and the aim passes `0.0` so it can never fire at a body
      that already left the screen. A tail on the aim is a target behind you.

    The frame test asks the body, not the head: head first, then the pelvis, then
    the origin, and any one of them inside the frame counts. A head-only test
    refuses the enemy close enough to fill the screen - his head is above the top
    edge while his chest covers the crosshair - which reads as "it will not lock
    even though I can see him".

    `--spotted` also reads the game's real client area instead of assuming
    1920x1080. At 1366x768 a body at x=1500 is off screen, and a hard-coded frame
    would have called it visible.

    ### `--hunt`: finding it again after a patch

    `python plate.py --hunt` watches the object every body keeps at
    `m_entitySpottedState`, byte by byte, while bodies go in and out of your view.
    For each offset it counts three rates: set with the body on screen, set with
    the body elsewhere, and set while the body is within 150 px of your
    crosshair - the moment a gate actually has to answer.

    Ranking is by **specificity first**, which is a correction: ranking by "fires
    more often on screen" alone promoted `+0x055`, a byte set 74% of the time on
    screen and 32% of the time off it, and called it ours. 32% is a team-wide
    flag, not a per-player one, and a gate on it is exactly the intermittent
    locking that got reported. A byte that ever holds a value other than 0 or 1 is
    thrown out before ranking - it is not a bool - and a winner must now be set on
    at least half of the aimed-at samples *and* on under 5% of the off-screen ones.

    If a winner shows up it prints the two lines to put in `offsets.cfg`. On the
    2026-11-18 client the best candidate is the low byte of the mask itself,
    quiet off screen and set on 8% of on-screen samples - real, ours, and too
    sparse to gate on - so the gate stays on your own frame.

    ### `--gate`: why a man you can see was refused

    `python plate.py --gate` prints, per body, per half second: on screen or not,
    dormant or not, the engine's flag, our mask bit, the value the gate decided,
    how many pixels the body sits from the crosshair, whether the aim would take
    it, and the reason. It ends with the two numbers the engine decision is made
    from, and with notes naming the two config values that cause most of the rest:
    `esp.ghost_ms` (a box stays painted after the body leaves the entity list,
    and nothing outside the list can be locked) and `esp.vis 0` (the ESP draws
    everything and never asks the gate, so a bright box means nothing).

    The `px` and `lock` columns are the answer to "I can see him and it will not
    lock": the aim takes a target within `aim.fov_px` of the crosshair, which is
    110 px by default, not anywhere on the 1366-wide screen. A box at the edge of
    the screen is 400 px away and will not be taken until the crosshair moves.

    ### `--aim`: what `pick()` decided, per quarter second

    `python plate.py --aim` runs the aim's own selection and prints it — no mouse
    movement, so it is safe while playing:

    ```
    t     hp    held   bodies  near  px     gate  why         picked  px
    0.2   0     False  4       331   524    1     on screen   -       -
    1.3   100   True   4       331   38     1     on screen   331     38
    ```

    `near` / `px` is the closest body to the crosshair and how far it is. `picked`
    is what the aim actually took. `held` is whether the bind read as down at all,
    which is the first thing to check and the cheapest to miss: with `aim.bind 6`
    the button has to be the one Windows calls mouse5. Three failures, three
    shapes — `held False` (the aim was never trying), `px` over the fov (the
    crosshair was not on him), `gate 0` (the gate refused him; `--gate` has the
    reason), and no rows at all (nothing in the entity list).

    ### Where the map trace stands

    A wall test needs the map's own collision geometry and a ray against it. What
    has been mapped so far, all of it measured on the installed client:

    ```
    map archive     game/csgo/maps/de_dust2.vpk, 262,476,433 bytes
    container       VPK v2: 28-byte header, 36,011-byte tree, 632 entries
    payload base    byte 44,197. Entry offsets are contiguous from 0 and their
                    lengths sum to the declared data size exactly, so the base
                    and the walk are both right.
    collision       maps/de_dust2/world_physics.vmdl_c   21,843,224 bytes
    visibility      maps/de_dust2/world_visibility.vvis_c  3,902,072 bytes
    ```

    The collision file is not geometry at the byte level. Its first 523,772
    bytes are raw, the rest is two zstd frames (`28 b5 2f fd`) that expand to
    2,936,294 and 46,593,900 bytes, and the file's tail is an uncompressed
    block dictionary: `PHYS` 1,901, `CTRL` 183, `RED2` 1,000, `DATA` 868 bytes
    at offsets 44 / 1,936 / 2,116 / 3,112, plus a KV3 document that ends in
    `DD EE FF` and carries `m_physInfo`, `m_vHullMin`, `m_nFlags`.

    Inside the 49.5 MB the collision mesh itself is not a plain array. Scanned
    for it directly:

    ```
    float32 triples, 12-byte stride     best 1 MB bucket was 0.092 triangle-like
    float32 planes, 16-byte stride      best bucket 0.043 unit-normal-like
    int16 triples, 6 / 8-byte stride    no scale beat chance (0.55 - 0.66 either way)
    block tags PHYS/CTRL/DATA/MDAT      absent from the expanded bytes
    ```

    So the expanded payload holds further-compressed or quantised sub-resources,
    and reading it means implementing Valve's compiled-resource block layout plus
    whatever the hull stream is — the same ground ValveResourceFormat covers in
    several thousand lines of C#, by hand, in standard-library Python, with no
    network access to the spec. That is a research project, not a patch, and a
    half-correct parser is worse than none: it would call a body behind a wall
    visible and a body in the open blocked.

    Until that changes, **only when spotted** is honest about what it is: the
    body must be awake and in front of you. It is not a wall test.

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
