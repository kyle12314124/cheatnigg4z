# plate — CS2 external ESP + aimbot (Source 2, x64)

Read-only external: `ReadProcessMemory` on `cs2.exe`, click-through D3D11 overlay
for drawing, `SendInput` relative mouse for the aim. No DLL, no injection — nothing
of ours is ever loaded into the game process.

Two builds, same offsets, same walk, same projection:

| build | needs | run |
|---|---|---|
| C++ (`src/`) | VS2022 + C++ workload | `build.bat`, then `plate.exe` |
| Python (`python/`) | CPython 3.9+ 64-bit, nothing else | `python\run.bat` |

The Python build exists so the tool runs on a machine with no compiler: plain
stdlib `ctypes` for `ReadProcessMemory` and `tkinter` for the overlay. See
[`python/README.md`](python/README.md).

## Build

Needs VS2022 with the C++ workload. ImGui is vendored in `third_party/imgui`.

```
build.bat
```

or

```
cmake -B build -A x64
cmake --build build --config Release
```

Output: `plate.exe` next to `offsets.cfg`.

For a build you can hand to someone else:

```
make_dist.bat
```

Static CRT (`/MT`), so no Visual C++ redistributable on their machine:

```
dist\plate\plate.exe    self-contained
dist\plate\offsets.cfg  same build's offsets, plain text
dist\plate\run.bat      double-click launcher
dist\plate\README.txt   what to do when it draws nothing
dist\plate.zip          the whole folder, ~570 KB
```

The only thing a friend needs on their side is CS2 with the same build these
offsets came from, and the game in **Fullscreen Windowed** — a colour-keyed
layered window cannot draw over exclusive fullscreen. After a CS2 patch the
offsets are stale and the ESP draws zero bodies; refresh `offsets.cfg` from a
new dump, or `plate.exe --redump` while in a round.

Two things that catch people:

- **Unsigned exe reading another process looks like a cheat to Defender,
  because it is one.** The folder usually needs an exclusion. Nothing in the
  binary writes to the game, but no heuristic can tell that.
- **Architecture matters both ways.** If CS2 runs elevated, `plate.exe` must too,
  or the handle open fails and the panel says `no cs2`.

## Repository

Everything a friend needs to *read* is the source; everything they need to
*run* is the zip. Both are worth publishing, separately.

```
git init
git add .
git commit -m "plate: read-only external ESP + aim overlay for CS2"
git branch -M main
git remote add origin https://github.com/<you>/plate.git
git push -u origin main
```

`.gitignore` keeps the repo at roughly 400 KB: no `plate.exe`, no `*.out`
captures, no screenshots, no `plate.cfg`, no `third_party/imgui`. ImGui is a
dependency, not source you own — clone it at the pinned tag instead of
committing 4 MB of it:

```
git clone --depth 1 --branch v1.91.5 https://github.com/ocornut/imgui third_party/imgui
```

or pin it properly:

```
git submodule add https://github.com/ocornut/imgui third_party/imgui
git -C third_party/imgui checkout v1.91.5
git add .gitmodules third_party/imgui && git commit -m "pin imgui 1.91.5"
```

**Private vs public, and what actually differs.** The code is a read-handle
overlay; publishing it is not the risk people assume. The real differences:

- **Public** means someone else has your source on a clock. Offsets get read,
  mirrored, and the whole thing gets rebuilt with a signature your build does not
  carry — that is good for nobody except the people selling it. It also means
  any future patch you ship is public on day one.
- **Private** with your friends as **collaborators** (repo → Settings →
  Collaborators → add their GitHub username) gets you the same convenience
  without the megaphone.
- The part that costs you an account is not the repository, it is running the
  thing on an account you care about. Nothing about hosting changes that.

**Ship the binary separately as a Release.** Build artifacts do not belong in
git — but a Release asset is exactly the right place for one, and it gives your
friends a download that needs no VS2022:

```
make_dist.bat
gh release create v0.1 dist\plate.zip --title "plate 0.1" --notes "offsets: build 2000943, 2026-11-11"
```

or drag `dist\plate.zip` into GitHub → Releases → Draft a new release. Name the
tag after the offsets stamp (the header of `offsets.cfg`), because the one thing
that will confuse your friends is a build that silently draws nothing after a
CS2 patch.

Note: on a **private** repo, Release assets need the friend signed in as a
collaborator too. If you want a no-account download, a public repo with only
the built zip attached (source stays private) is the usual compromise — git has
one repo, but the thing people actually run does not have to live in it.

## Run

```
plate.exe              # overlay opens immediately, attaches to cs2.exe when it appears
plate.exe --verify     # live audit of the whole chain: entities, player, projection, bones
plate.exe --redump     # re-derive dwEntityList + dwViewMatrix from a live pawn
plate.exe --layout 21BD9A0   # try chunk bases x entry strides, report what reads as entities
plate.exe --bones 0x4456E5D4800   # scene-node field dump + skeleton score per pointer
plate.exe --fields 0x4452C100800 300 400   # int/float view of an object window
plate.exe --demo       # fake scene through the real renderer, cs2 not needed
plate.exe --demoaim    # aim solver on a moving target, prints counts, sends nothing
plate.exe --selftest   # maths, projection, draw path - no overlay, no game needed
plate.exe --sweep 21BD9A0    # walk every entity index and name what it finds
plate.exe --list       # every entity in the list with the reason it is kept/dropped
plate.exe --bonemap 0x4456CC78000   # bone index -> height above origin, head/feet by position
plate.exe --watch      # poll anchors live until the local player resolves
plate.exe --punch 12   # spray a mag: punch field, its per-sample step, eye angles
plate.exe --bench 5    # microseconds per call for every hot path, against the live process
plate.exe --vis        # controller index, our observer bit, per-enemy mask + our verdict
plate.exe --playerslot # low entity indices: which controller is local, with names
plate.exe --bitcheck 30 # score every mask bit against where you were looking (live)
plate.exe --fovprobe 20 # scope fov: raw sensitivity factor vs derived degrees, live
plate.exe --slots      # where the local controller actually sits in the entity list
plate.exe --uibench    # microseconds per frame for the ESP draw path, no game needed
plate.exe --espshot esp.raw  # render the demo scene to raw BGRA - see the skeleton offline
```

`--espshot` writes `W*H*4` BGRA; one PowerShell call turns it into a PNG:

```powershell
$b=[IO.File]::ReadAllBytes("$env:TEMP\esp.raw")
$bmp=New-Object Drawing.Bitmap 1000,640,([Drawing.Imaging.PixelFormat]::Format32bppArgb)
$d=$bmp.LockBits((New-Object Drawing.Rectangle 0,0,1000,640),[Drawing.Imaging.ImageLockMode]::WriteOnly,$bmp.PixelFormat)
[Runtime.InteropServices.Marshal]::Copy($b,0,$d.Scan0,$b.Length); $bmp.UnlockBits($d)
$bmp.Save("$env:TEMP\esp_shot.png",[Drawing.Imaging.ImageFormat]::Png)
```

- **`F1`** opens the panel (also `INSERT` if your board has it). It takes focus
  from the game and frees the cursor, because CS2 clips the pointer to its own
  window while focused — that is why the panel used to be visible but unclickable.
- **`x`** in the panel header, or **`ESC`**, closes it again — panel gone, ESP stays,
  focus handed back to the game.
- **`F2`** exits (also `END`). 75% and TKL boards have neither Insert nor End, so
  the function keys are the ones that always exist.
- **Settings persist.** Every panel control is written to `plate.cfg` on `F2` and
  read back on the next launch — `#` comments allowed, delete the file for
  defaults. Forty controls re-tuned every launch is how a build gets abandoned.
- Panel tabs: **esp**, **aim**, **trigger**, **colors**, **info**. The info tab prints
  the live solve (locked target, pixel distance, counts emitted, measured degrees
  per count) so "is it working" is readable without a debugger.
- Aimbot is enabled in the panel by default and only moves the mouse while its
  bind is active and CS2 owns the foreground window.
- **Aim and trigger binds take any key or mouse button.** Click the bind button,
  then press the key you want - letters, digits, F1-F24, arrows, numpad,
  mouse1-mouse5, anything Windows reports as a virtual key. `ESC` cancels a
  capture instead of binding escape. Each bind has its own `hold / toggle` mode:
  hold aims while the key is down, toggle latches on the first press and releases
  on the next. `0` still means "either side button" so an old default keeps
  working.
- **Triggerbot** (its own tab) clicks the left button on its own delay/hold cadence
  when the crosshair is inside `on target` pixels of the chosen bone. It has its
  own bind and its own hold/toggle mode, so it can run without the aim bind.
- **Wall check** (`esp` and `aim` tabs) reads `m_entitySpottedState`:
  `m_bSpottedByMask` is a 64-bit mask with one bit per observer that currently has
  line of sight, cleared the moment they lose it. The bits are *player slots*
  (0-63), and our own slot is derived from the local controller's entity index:
  controllers occupy chunk slots 1..64, so `slot = (index & 0x1FF) - 1`. Only that
  bit is read, so a body a teammate is watching through a wall is **not** visible
  to you. `--vis` prints the controller index, the derived bit and the mask;
  `--bitcheck 30` scores every bit against where you were actually looking to
  confirm the derivation live.
  If the controller is not in the entity list (menu, connecting) the slot cannot be
  resolved and the check falls back to `m_bSpotted`. Unseen targets fade (`fade`
  slider) rather than vanish. The aimbot's wall check defaults **off** - it locks
  through walls unless you turn it on.
- The ESP camera compensates for recoil punch (`recoil cam`, 0-2). `m_angEyeAngles`
  is the angle the mouse controls; the engine adds the spray punch on top of it for
  the rendered view. Without the correction every box slides upward as you spray.
  Set the slider to `0` to see the uncorrected drift, `2` if it still rides up
  (the engine's scale factor varies with `weapon_recoil_scale`).
- **The boxes used to shake on every shot, and both causes were about *when* the
  correction was allowed to move:**
  - The resting punch baseline was re-anchored on any single read of
    `m_iShotsFired == 0`. That happens between two taps and on the last tick of a
    spray while the punch is still up, so the correction collapsed to zero for one
    frame and came back on the next — a box that steps down and back up once per
    shot. It only ever appeared while firing, which is exactly how it was reported.
  - The raw punch was applied instantly, while the engine ramps the rendered view
    into a new punch over a few ticks, so the correction led the view by one
    impulse per shot.
  - Now the baseline only follows after 400 ms of rest *and* a punch under 2°, and
    it follows slowly (2 s tau) rather than being set. The applied correction is
    smoothed over ~32 ms in the same direction the engine smooths it, with a 12°
    hard jump allowed so a respawn or weapon switch is not smeared into a slide.
    A 0.02° deadband stops sub-degree twitch entirely.
  - `--punch 12` now prints a `step.x / step.y` column: the change in the punch
    field since the last sample. While spraying, an *angle* ramps smoothly and
    decays; a *velocity* flips sign every sample. If the field ever turns out to
    be velocity, that column says so immediately instead of being guessed at.
- **Zoom follows the scope.** Projection is `tan(fov/2)`, so the fov has to be the
  one the game is rendering with or a scoped body keeps its unscoped size - that
  was the "box is tiny when zoomed" bug. The client schema has no fov number, so it
  comes from `m_flFOVSensitivityAdjust` (`0x149C`) with `m_bIsScoped` (`0x1ED0`)
  deciding when to use it. That field is *not* in degrees: it read `0.6667`
  unscoped on this build (fov 90), so the degrees-per-unit scale is learned from
  that anchor while standing and applied while scoped - AWP first zoom lands near
  40 degrees, second near 10. `--fovprobe 20` prints the raw factor, the derived
  fov and any neighbouring fov-shaped floats, unscoped then scoped. The panel's
  `info` tab shows the live `fov` value.
  Set the slider to `0` to see the uncorrected drift, `2` if it still rides up
  (the engine's scale factor varies with `weapon_recoil_scale`).
- The aim scale calibrates itself: the first few ticks send counts, read back how
  far the view turned, and use that ratio (signed, so direction too) instead of
  the `sens` slider. The slider is only a fallback for the very first move.
- **Aim step shaping — responsive *and* smooth, which were fighting each other.**
  The old law was `error / smooth` per tick: a fixed fraction of the remaining
  error, three times a second per frame's worth of ticks. Three separate feels
  came out of it:
  - *The tail crawled.* A 1.5-count error became 0.5, rounded to 0, and stayed
    there forever — the crosshair arrives *near* the head and then noses in.
  - *The speed was per tick, not per millisecond.* The entity scan runs on the
    same thread, so a delayed tick silently slowed the aim in real time.
  - *A standing target got a 1-count correction every 4 ms.* A lock that buzzes.
  Now it is a first-order lag in real time, plus a floor and a rest radius:
  ```cpp
  const float tau  = (smooth - 1.f) * tick_ms;          // smooth 3 -> 8 ms
  const float gain = aimx::ease_gain(dt_ms, tau);        // 1 - exp(-dt/tau), clamped
  const Vec2  step = aimx::shape_step(ex, ey, gain, fov_px, settle_px);
  ```
  - `settle_px` (default 1.0): inside one pixel of the bone, zero counts. No buzz.
  - anything under a count that is still more than a pixel off is pushed **up** to
    a full count, so the last pixel lands instead of crawling.
  - `ease_gain` is clamped to `[0.15, 1.0]`: a stalled tick cannot become a jump,
    and a very short tick cannot stall the correction.
  - the sub-count remainder is dropped when the target changes — inheriting it
    lands the first correction a fraction of a pixel off the new head.
  - the sparse snapshot is rebuilt every **8 ms** instead of 12, which is inside
    half a server tick; that removed a visible beat between body and crosshair.
  Closed-loop test in `--selftest`: camera 20° off, 4 ms ticks, counts fed back
  into the angles the way the game does. `smooth 1` arrives in ≤8 ticks,
  `smooth 3` in ≤20 ticks (≤80 ms), and neither overshoots — which is the only
  test that can catch a gain that oscillates or one that never arrives.
- Overlay window is `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST`; black is
  the colour key, so never draw in pure black.
- Run CS2 in **borderless fullscreen** — the overlay cannot draw over an
  exclusive-fullscreen swapchain.
- `--diag` is the fastest "why is nothing on screen" check: it prints each enemy's
  head/feet pixel, how many land on screen, and how many are at *distinct*
  positions. One shared pixel for every enemy means the projection is degenerate,
  not the entity walk.

## ESP

**The skeleton is five polylines, not seventeen segments.** The chain table is
spine (pelvis→spine1→spine2→spine3→neck→head), two arms and two legs. Drawing
each chain as one `AddPolyline` instead of N independent `AddLine` calls fixes
three things at once: ImGui joins the vertices so there is no notch at a knee,
the anti-aliased outline is built once per chain instead of once per segment,
and the rim can be drawn as a second pass of the same shape at +1.5 px.

- **Joints** are dots on every bone. At 80 m a 1 px line has no shape left; the
  dots keep the body readable when the stroke is at its floor.
- **Stroke width follows the body.** `stroke_for()` clamps
  `body_px * 0.010` to `[0.85, 2.30]` px, so distance stops changing what the
  skeleton looks like — a fixed 1.4 px line is a hair up close and a blob far
  away. `skeleton width` multiplies the whole thing.
- **A joint that projects absurdly is dropped, not drawn.** A bone behind the
  near plane flips through the projection and lands thousands of pixels away;
  one such point used to put a line across the monitor. Points more than
  `0.4 w / 0.6 h` outside the frame are rejected, and any segment longer than
  `2.5 x body height` is treated as the same artefact. Chains split into
  contiguous runs rather than bridging the gap.
- **The box width comes from the shoulders, in world space.** `|shoulderL -
  shoulderR|` (about 17 units on a CS2 body) times the pixels-per-unit the body
  itself is giving us, clamped to `[0.26, 0.78] x height`. The first version used
  the *screen-space* distance between the two shoulder joints, which is not a body
  width — it is a body width times the cosine of how far the target is turned, so
  turning, strafing or animating arms swung the box edges sideways. That read as
  shaking too. The centre is the projected world midpoint of the shoulders for the
  same reason.
- **Health ramps** green → yellow → red by fraction (`hp ramp`), and the bar
  width scales with the body, so it is neither invisible at 60 m nor 3 px wide
  at 5 m.
- **Edge arrows** (`edge arrows`, off by default) point at targets that are
  behind the camera or fully off screen. Direction comes from the view basis,
  not from the projection, because the projection mirrors anything behind the
  near plane.
- Unseen bodies fade to `fade` alpha instead of disappearing, so a wrong wall
  check looks wrong instead of erasing someone.
- Bodies are drawn far to near, so a box belonging to someone behind cannot land
  on top of the body in front of him.

Measured with `--uibench` (3 bodies, close range, 1366x768):

```
draw_esp full          63.8 us/frame   (was 84.6 before smoothing, 35.7 before joints)
draw_esp no skeleton   20.9 us/frame
draw_esp nothing on     0.7 us/frame
```

Heavier than the old line-per-segment path, and still 0.5% of a 16.6 ms frame.
The joint dots are most of the difference: 18 filled circles per body, each 12
segments.

## "It misses enemies" and "the aimbot is ass" — two commands, two answers

Both complaints were answered by instrumentation instead of another guess.

### `--why` — every pawn accounted for, by name of the reason

```bash
plate.exe --why
```

```
local pawn 0x42B2617C800 team 3   10 candidate(s), 2 drawn

  idx   verdict
    24  dropped: teammate
    95  dropped: life state: dead
  2085  dropped: health out of range
  2385  dropped: this is us

  drawn: 114(hp 100) 2473(hp 100)

  every candidate is accounted for
```

The drop reasons come from the **same** `snapshot()` the overlay calls — not a
parallel copy of the filter that can drift away from it. Anything in the list that
is neither drawn nor explained is printed as `UNEXPLAINED`, because that is the
only output that means the ESP is actually missing someone.

In that run every enemy who was alive had a box. The ones without one were
teammates, corpses, and us.

### `--aimprobe` — the acquisition radius was the whole problem

```bash
plate.exe --aimprobe
```

```
aimprobe: 5 enemy pawn(s), fov cap 160 px
  idx   95  pixel 467,360  fovdist 217  OUTSIDE fov
  idx  110  pixel 427,361  fovdist 257  OUTSIDE fov
  idx  114  pixel 189,352  fovdist 495  OUTSIDE fov
  idx 2197  pixel -865,273  fovdist 1552  OUTSIDE fov
  idx 2473  pixel 364,377  fovdist 319  OUTSIDE fov

  tick   fovdist   dx   dy   hit
     0      0.0     0    0   NO
```

**Five live enemies, all outside the cap, so the solver never lifted a finger.**
160 px on a 768p screen is a ~12° cone — you had to already be on the head for it
to help, which reads exactly like "the aimbot is ass".

- default acquisition radius is now **280 px**, and the slider goes to 900
- a saved `aim.fov_px` of exactly `160` (the old default, i.e. never touched) is
  migrated once to 280 on load. Anyone who chose their own value keeps it.

Pointed at a body with 12° of yaw error to work off, the solver then lands:

```
  simulated camera -> idx 2197 head, +12 deg yaw error
     0    108.7   114    0   yes
     3     31.8    34    0   yes
     6      9.4    10    0   yes
     9      2.8     3    0   yes
```

0.66 of the remaining error per tick, 250 Hz — 12° to under 3 px in 40 ms.

### the gate no longer applies to a big flick

The input-consumed gate stopped corrections stacking inside one game frame. That is
right for the last few pixels and wrong for a 100 px approach, where every
correction points the same way and waiting only makes the swing late:

```cpp
if (st.sent_ok && st.last_px <= 40.f) { /* wait for the game to apply it */ }
```

Far corrections go out every tick; near ones are paced.

## Aim — rebuilt: gain 1, one send per frame, and lead

Three separate faults made the aim feel broken, and only the third one was in the
solver.

### 1. gain 0.33 cannot track anything

The shipped law was `error / smooth` with `smooth = 3`. That is a proportional
controller with gain 0.33, and its standing error against a moving target is
`(1/gain - 1) x target speed`: a strafing player at 400 px/s leaves a **800 px
trail** the crosshair never closes. On a still target it needed ~8 frames just to
arrive, which reads as being dragged rather than pulled.

`smooth` is now **frames to converge** and ships at **1** - the whole error, every
frame. A saved `aim.smooth` of exactly `3` (the old default, i.e. never touched) is
migrated to 1 on load, the same once-only migration used for the dead `fov_px 160`.

### 2. the settle radius was measuring the wrong point

The dead band that stops a lock from buzzing was measured to the point in the
snapshot. With lead on, the crosshair is deliberately *ahead* of that point, so
every frame looked "already on target" and the dead band suppressed exactly the
correction that would have kept up. The crosshair then alternated between dead on
and one frame behind: a 6 px shake at half the frame rate.

```cpp
float aim_d = best_d;
if (in.cam.project(aim_pt, px, w, h)) {        // aim_pt, not best_pt
    aim_d = hypot(px.x - halfw, px.y - halfh);
}
if (settle > 0.f && aim_d <= settle) { /* hold */ }
```

### 3. no lead, so a strafing body always had one frame of escape

Counts are rendered after they are computed. A player at 250 u/s covers ~2 units
in a 7 ms frame, and at 40 m that is more than a head width. Velocity is a finite
difference against the same point last frame - no history buffer, no smearing
across a target switch - clamped to 900 u/s because a respawn is a teleport:

```cpp
Vec3 v = (best_pt - in.last_point) / fs;          // units per second
if (len > 900.f) v = v * (900.f / len);
aim_pt = best_pt + v * (fs * cfg.lead);           // cfg.lead defaults to 1 frame
```

### the numbers

Closed loop, 144 Hz, a body strafing at ~400 px/s, measuring the residual *after*
the correction and *after* the body has moved on:

```
smooth 3, no lead   18.9 px   <- the old shipped law
smooth 1, no lead    6.0 px   <- gain fixed alone
smooth 1, lead 1     0.0 px   <- locks
```

```
[PASS] gain 1 tracks a strafing target closer than gain 1/3
[PASS] lead removes the frame of target motion
[PASS] lead holds a strafing target inside a head
```

### pacing, unchanged: one correction per rendered frame

The loop runs at 250 Hz; the engine consumes counts at 60-240 Hz. Two corrections
inside one frame are both solved from angles that do not include the other, and
that is overshoot-and-return - the shudder. The gate is unconditional, and its
timeout comes from the measured frame:

```cpp
if (st.sent_ok) {
    const float frame = clamp(st.frame_ms, 4.f, 30.f);
    if (!aimx::input_consumed(raw.yaw, raw.pitch, st.sent_yaw, st.sent_pitch,
                              since, 0.0008f, (std::uint64_t)(frame * 1.25f + 0.5f)))
        return false;
}
```

`frame_ms` is measured, not assumed: a frame is any tick where the raw view angle
changed, EMA'd and clamped to 2..60 ms.

```
[PASS] aim gate holds while the view has not moved
[PASS] aim gate releases on the frame timeout
[PASS] aim gate releases as soon as the view moves
[PASS] aim gate ignores sub epsilon noise
```

### the dials, in the order they matter

```
converge  1.0    frames to reach the target; 1 = lock, 3+ = a soft pull
lead      1.0    frames of target motion; 0 turns prediction off
settle    0.6    px dead band; raise it if a still target twitches
fov       280    acquisition radius in px
```

### dead is dead only when both signals agree

The overlay went blank twice because one field lied and the filter believed it:

- `m_iHealth` reads 0 for a live player during a teardown, and for the preview
  pawns that exist in team select;
- the life-state byte reads "dead" for **everyone** in a lobby and in team
  select, and drifts after a patch.

Gating on either one alone is enough to erase the entire screen. The rule is now
a single testable function:

```cpp
inline bool body_is_dead(int health, int life, bool class_confirmed) {
    if (health > 0) return false;        // any health at all wins
    if (!class_confirmed) return true;   // nothing to stand on
    return life > 1;                     // dead, not dying
}
```

```
[PASS] full health beats a dead life byte
[PASS] live body is not dead
[PASS] zero health while dying is still drawn
[PASS] zero health and life gone is dead
[PASS] zero health with no class proof is dead
```

A bad byte now costs you a box on a corpse, not the whole overlay.

### `--live` — the timeline, not a snapshot

```bash
plate.exe --live 15
```

```
live: build Nov 15 2026 21:37:22   15 s   esp.vis_mode 0   teammates 1   fov 280

   t   pawn        team  cand  drawn  en  tm   aim: target  px    note
   0   0000042B53D73800  2      7     4   2   2   none in fov, no enemy on screen
   1   0000042B53D73800  2      7     4   2   2   none in fov, nearest 118 px
```

Distinct pawns, drawn, per side, and the same solve the aim thread runs - once a
second for as long as you ask. `--why` says what a single frame looks like;
this says whether it changes.

The panel header carries the build stamp for the same reason:

```
build Nov 15 2026 21:37:22    filter all pawns    teammates on
```

### the default bind now includes left alt

`key 0` meant "either side button". On a mouse without thumb buttons that is a
bind the hardware cannot produce, which reads as "the aimbot is not locking". It
now accepts the two side buttons **or** left alt, and the panel label says so.

### counting the lobby, not guessing at it

`--why` now prints the server against itself:

```
local pawn 0x42B4713C000 team 3   6 candidate(s), 5 drawn

  5 distinct pawn(s) -> 4 enemy alive, 1 teammate alive, 0 dead
  (a full casual holds 10 pawns: 5 enemies, 4 teammates, you)

  drawn: 7(enemy hp 100) 50(TEAM hp 74) 2069(enemy hp 87) 2233(enemy hp 100) 2245(enemy hp 100)

  every candidate is accounted for
```

Teammates are tagged `TEAM` and drawn in their own colour. If `distinct pawn(s)`
is lower than the scoreboard, the match really is that small; if it is higher than
`drawn`, something was dropped and the reason is on the next line.

## The scan is now stateless - it cannot lose a pawn

Two structural changes, because both remaining "missing enemy" paths were in the
overlay's bookkeeping rather than in the data.

**1. No cross-chunk dedupe.** The same pawn legitimately appears at several
indices. Keeping the copy with the lowest index meant that when the low slot was
recycled, the entry was erased and the pawn stayed missing until its high slot came
round again in the rotation - a missing enemy for part of a second, on maps where
slots churn. The candidate list is now the plain union of every chunk, and
`snapshot()` keeps one body per pawn pointer. One place decides, and it cannot
lose a pawn by erasing the wrong copy.

`--why` prints that case as `dropped: same pawn at a higher index`.

**2. The overlay scans for itself.** It used to borrow the aim thread's scan, and
that thread stops working when the game momentarily stops looking alive. The render
path now does a full `scan_world()` on its own 250 ms timer:

```
scan_world (16 chunks)   1161 us   -> 4x a second = 0.5% of one core
```

An incremental rotation mutating a shared cache is a class of bug that only exists
while it is running; a periodic full sweep has no state to corrupt. If the list is
wrong now, it is wrong at the source, and `--why` will say so.
## The trace — stop guessing, write the evidence

Two rounds of "it only breaks on real players" were answered with theory and both
times the theory was cheap to check and expensive to be wrong about. Every session
now writes `plate_trace.txt` next to the exe, one line a second, overwritten per
launch. No flags, no console, nothing to remember:

```
t    3110  pawn 42B27307000 team 3  pitch 78 cand 4  drawn 3  en 1 tm 2 unk 0
dead 1 dorm 0 stale 0 bones 3 seen 0  aim idx 20 px 128.7  frame 6.9
bind 1  aiments 2  drops [dead: zero health, life state gone x1]
```

| field | what it settles |
|---|---|
| `pitch` | the entity slot pitch in use; `78!` means detection failed and everything after it is suspect |
| `cand` | what the entity list offered - compare with the scoreboard |
| `drawn` | how many got a box |
| `en/tm/unk` | side of every drawn body, including the unreadable-team case |
| `dorm` | bodies the network stopped refreshing, drawn dim at the last known spot |
| `stale` | of those, how many are on a cached position |
| `bones` | bodies with a resolved head bone |
| `aim ... px ... bind` | if the solver had a target and how far off it was |
| `aiments` | bodies the solver *received* - teammates and stale positions are not in it |
| `aimview` | what it would receive right now, bind up or down |
| `drops` | why every other candidate was not drawn |

`aiments` is the number that decides the aim argument. If `bind 1` and `aiments 0`
in a round with enemies in front of you, the solver is being handed an empty list
and the maths is irrelevant. If `aiments 2` and `px` stays at 200 with the bind
down, it is receiving targets and failing to converge, and that is a different
file.

`--notrace` turns it off.

### the same numbers are in the panel — `why` tab

Nobody should have to open a file mid-round. The panel has a `why` tab that shows
the live sample: candidates, drawn, the enemy/team/unknown split, dormant and stale
counts, the aim target and how many bodies the solver received, then every dropped
candidate with its reason.

That tab is the answer to "how do we fix this": it names the missing player. Three
readings, three different files:

```
cand 10  drawn 4   (5 dead, 1 teammate)      -> complete. the scoreboard's "alive"
                                                count is the number to compare
cand  6  drawn 5   (1 dormant, never seen)   -> a player the network never sent us a
                                                position for; nothing external can
                                                invent one
aiments 0          while enemies are in front -> the solver is being handed an empty
                                                list; the maths is irrelevant
```

### two settings that could only ever remove targets

Both were defaults nobody chose, and both are now forced off on load:

```cpp
a.visible_only = false;              // the aim had its own wall check
if (a.max_dist_m == 200.f) a.max_dist_m = 0.f;   // anything past 200 m was ignored
```

`aim.visible_only` gated the solver on **your own observer bit**. When that bit is
wrong - a slot derivation that drifts, a spectator frame, a build where the mask
moves - the ESP still draws everything (it reads no mask by default) while the aim
finds nothing. That is precisely "the ESP works and the aimbot is dead", and it is
a wall check, which is not something anybody ever asked the aim for.

## The flick that only happens against real players — the lead was reading a stair as a speed

Bots were fine. Real players flicked. That is not a tuning difference, it is a
**tick rate** difference, and it lands squarely on the one input the solver takes
from the world.

Your own view angle is written by the mouse, every frame. An enemy's bones are
written by the **server snapshot** - 64 times a second online, 128 on a faceit
server - while the solver ticks at 250 Hz and the game renders faster than both.

```
t=0     bones update ─┐
t=4     same point    │  3 ticks see no movement at all
t=8     same point    │
t=12    same point   ─┘
t=16    bones update ── 16 ms of movement arrives at once
```

The old lead divided that 16 ms delta by **one 7 ms frame** and reported 570 u/s
for a body doing 250, then the next three ticks divided zero by 7 ms and reported
nothing. Predict twice as far, then not at all - sixty-four times a second, in the
same direction every time. A bot on a listen server moves on every frame, which is
exactly why the same code felt clean there.

The velocity is now measured against the gap between two **different** points, and
held while the bones sit still:

```cpp
if (step > 0.02f) {
    if (step < 40.f && gap > 0.5f && gap < 150.f) {
        const float gs = gap / 1000.f;         // the real gap, not the frame
        Vec3 v = d / gs;
        if (step / gs > 900.f) v = v * (900.f / (step / gs));
        L.vel = v;
    } else {
        L.vel = {};                            // teleport, or a stalled read
    }
    L.pt = best_pt; L.at = now;
} else if (gap > 60.f) {
    L.vel = {};                                // four missed snapshots: it stopped
}
```

A stair becomes a ramp: the prediction is continuous between updates, and 60 ms of
silence means the body stopped rather than that the estimate is 60 ms old.

```
[PASS] a 64 Hz update is not read as double speed    held 250.0  peak 250.0  true 250.0
[PASS] the lead velocity is held between server updates
[PASS] a body that stops stops being predicted       velocity 0.0 after 120 ms still
```

`held 250.0 peak 250.0` is the whole point: the estimator returns the body's real
speed on **every** tick, the ones with an update and the ones without.

## "It still flicks" — three causes, none of them the step law

The gain and the direction were both correct by this point, so the flick had to be
in the inputs or the pacing. It was in both.

### 1. the solver was aiming at a filtered camera

`camera(pawn, recoil_scale)` returns the angle the engine **renders** with: raw eye
angle minus the recoil punch, with the punch smoothed over ~32 ms and a hard-jump
bypass. That is exactly right for boxes - they stop climbing with the spray - and
exactly wrong for a solver. A controller fed a filtered reference chases the filter:
during a spray the reference ramps independently of the mouse, and every ramp step
becomes a correction nobody asked for.

```cpp
in.cam = g.camera(pawn, 0.f);          // raw eye angles: what the mouse controls
in.punch = cfg.rcs ? g.aim_punch(pawn) : Vec3{};
```

Recoil compensation, if you want it, is now a rotation of the **target**
(`cfg.rcs`, off by default) - not a moving reference angle.
`aim.recoil_cam` is unused by the solver and `--cfg` says so; `esp.recoil_cam`
still drives the boxes.

### 2. the gate could be opened by your own mouse

"Has the view moved since I sent?" is not proof the game applied anything. When the
player is moving the mouse the view moves for **their** reason, the gate opens
early, and a second full-error correction goes out inside the same frame. Two of
those is a 2x move: past the head, then back. That is a flick with a cause, and it
only happens while you are actively aiming.

```cpp
inline bool send_too_soon(std::uint64_t since_ms, float frame_ms) {
    const float f = frame_ms < 4.f ? 4.f : (frame_ms > 30.f ? 30.f : frame_ms);
    return since_ms * 2 < static_cast<std::uint64_t>(f + 0.5f);
}
```

Half a frame of silence, unconditionally, on top of the consumed test. No mouse
input can shorten it.

```
[PASS] a correction is refused in the same instant
[PASS] a correction is refused two ms later
[PASS] a correction is allowed after half a frame
[PASS] 60 Hz is paced at 60 Hz too
[PASS] a broken frame estimate cannot disable pacing
```

### 3. an entity slot is not an identity

The lead is a finite difference against the point that belonged to the same index
last frame. Indices get reused, so after a death the "same index" can be a different
body on the other side of the map, and the difference is a teleport dressed as
velocity.

```cpp
if (step < 40.f) { /* it is the same body: predict */ }
```

40 units in one frame is past any player and short of any teleport. Above it the
lead is skipped for that frame and the aim is simply raw.

## if it still shows

`aim.smooth 1` is a **one-frame snap** by design - that is what a lock looks like,
and it is the setting that was asked for. If the motion reads as too abrupt rather
than wrong, that is the dial, not the maths:

```
smooth   2.0    two frames to arrive - visibly softer, still closes a strafe
lead     0.0    disables prediction entirely (try this if a *stationary* target flickers)
max turn 900    deg/s ceiling, if you want it to look like a wrist
```

And `--aimprobe` still prints the pixel distance for every enemy plus a simulated
converge, so "it flicks" can be told apart from "it picks the wrong target" in one
run.

## "It flicks away" — the direction was being learned, and learning is the bug

The solver used to discover the degrees-per-count **including its sign** from what
the game did with the counts it sent. That sounds clever and it is a trap: the
sample window includes the player's own mouse movement, and while you are holding
the bind you are usually moving too. Their delta dwarfed ours, so the ratio carried
their direction - and a sample with the wrong sign flips the scale, after which
every correction pulls **away** from the head. No amount of tuning recovers that;
the direction is simply inverted.

The direction is now fixed. The engine's convention is not a matter of opinion:

```cpp
const float want_kx = -std::fabs(base);                              // mouse right = yaw down
const float want_ky = cfg.invert_y ? -std::fabs(base) : std::fabs(base);
```

Only the **magnitude** is measured, and only when the sample proves it is ours:

```cpp
inline bool scale_sample_ok(float v, float fallback, bool positive) {
    if (v == 0.f) return false;
    if ((v > 0.f) != positive) return false;      // wrong direction: not our counts
    const float m = std::fabs(v), fb = std::fabs(fallback);
    return m > fb * 0.35f && m < fb * 3.0f;       // wrong size: not our sensitivity
}
```

and the measured value is not used at all until **three** samples pass that gate -
before that the configured sensitivity drives the solve. A wrong-direction sample
is now impossible to adopt, and `aim.invert_y` covers the one legitimate way to
want the other vertical direction.

```
[PASS] a good yaw sample is accepted
[PASS] a flipped yaw sample is rejected
[PASS] a wildly wrong magnitude is rejected
[PASS] a near-zero magnitude is rejected
[PASS] no sample is not a sample
```

There is a **reset scale** button at the top of the aim tab: one click throws the
learned value away and the fallback takes over again, without restarting.

## "Not all players seen" — two silent filters

Neither was a detection bug. Both were filters that quietly removed players.

```cpp
float max_dist_m = 300.f;   // old: nobody past 300 m was drawn at all
float max_dist_m = 0.f;     // now: 0 = unlimited
```

A saved `esp.max_dist_m` of exactly `300` is migrated to `0` on load - that was the
shipped default, so anyone still carrying it never chose it. Distance is not a
visibility question on an open map.

```cpp
if (!(height > 4.f)) continue;   // old: a 100 m body is ~5 px tall
if (!(height > 1.5f)) continue;  // now
```

A distant player is a sliver, and the old floor threw slivers away. With the width
floor dropped from 6 px to 3 px, a far body now gets a thin box rather than nothing.

Live, from the running process:

```
local pawn 0x42B38013800 team 2   10 candidate(s), 4 drawn
  4 distinct pawn(s) -> 3 enemy alive, 1 teammate alive, 5 dead
  every candidate is accounted for
```

Ten candidates in, ten accounted for - four alive and drawn, five corpses, one is
us. That is the shape to check against the scoreboard.

## ESP — rebuilt for a steady box

The draw path was not wrong, it was **unstable**, and instability is what makes an
ESP feel cheap: a box that breathes, edges that swing, a body that blinks.

### the bottom edge was following the stride

```cpp
const Vec3 raw_feet = e.body_ok ? e.foot : e.origin;   // old
const Vec3 raw_feet = e.origin;                        // now
```

`e.foot` is the lowest **bone**, and a foot bone leaves the ground every step. The
bottom edge rose and fell with the walk cycle, and the box height - which drives
the width, the health bar and the stroke weight - breathed with it. The origin is
the ground position the server actually moves, and it is always present.

### the width was measuring how the body was turned

Shoulders are a lateral extent, so their world span **shrinks as a player faces
away from you**. Every mouse movement the enemy made swung both box edges inward.

```cpp
const float box_w = std::clamp(height * 0.46f, 6.f, w * 0.6f);
```

A fixed fraction of the body's own height. Height is already the most reliable
number on screen, and it cannot be rotated away from you.

### a body that missed one read blinked out

A single failed scalar read, one bone that did not resolve, a slot caught
mid-recycle - and the box vanished for a frame. That is flicker, and it is not the
body leaving.

```cpp
// body drawn on frame N-1 but not N, and within 120 ms
dl->AddRect(s.lo, s.hi, col(s.box_col, s.box_alpha * (0.20f + 0.45f * fade)), 0.f, 0, 1.4f);
```

The last corners are kept per body and bridged for up to 120 ms at reduced alpha.
Invisible when the body is really gone, and it stops the blink when it isn't.

### and boxes no longer pop in

A box arriving at full alpha reads as the cheat reacting. It now ramps over 90 ms:

```cpp
const float appear = std::min(1.f, (now - sm.first_at) / 90.f);
```

### what is unchanged, deliberately

- **world-space smoothing**, `smooth_ms` 45 default, `tau_for(speed)` so a sprinting
  body loses the filter and a standing one keeps it. Bone and box are filtered in
  the same pass, so they cannot drift apart.
- **universal draw** - `vis_mode 0` reads no observer bit at all.
- teammates in their own colour, aim target in `target_color`.
- skeleton as five polylines with joints, not 20 segments; stroke scales with the
  body's screen height.
- health bar with a black backing, distance under the box, head dot, optional
  snapline, optional off-screen arrows.

Verified headless, so the draw path is exercised without a game:

```
espshot: ...esp.bin  1000x640 BGRA  3 bodies, 1526 triangles
```

## "Detected but not all" — three ways a networked player has no box

The aim flick was a tick-rate bug. This one is a **dormancy** bug, and it is the
same bot-versus-player split from the other side: a bot on a listen server is
always networked, so none of these paths ever fire in a bot match.

### 1. a dormant body whose scene node stops reading

Dormant means "not networked to you". Nothing refreshes that entity, so its scene
node origin can read zero or stale junk for as long as the player stays out of the
PVS - which on a live server is most of the match, not a frame. The old code kept a
dormant body only if its origin still parsed, and **dropped it otherwise**, so a
player could be missing for a whole round while the list still held their pawn.

```cpp
Vec3 cached{};
if (cached_origin(e.pawn, cached)) e.origin = cached;      // where they were last seen
else { drop(is_dormant ? "dormant, never seen" : "origin implausible"); continue; }
```

A stale box beats no box. `last_origin_` is keyed by pawn pointer and cleared past
256 entries, so a new match or slot churn cannot grow it.

Dormant bodies are drawn **dimmed** (`0.62`) so a frozen box does not read as a bug,
and they are excluded from the aim snapshot - the engine is not drawing them, so
shooting at one is shooting at a memory.

### 2. a real player whose team byte reads zero

```cpp
if (e.team != 2 && e.team != 3) { drop("no team"); continue; }        // old
```

A pawn that has just spawned, or whose controller has not replicated yet, reads
`m_iTeamNum == 0` on a live server. That is a player - class-confirmed - thrown
away for a scalar that is not about them. They are drawn now, in the teammate
colour, and kept out of the aim by the same path that keeps teammates out: an
unknown side is not a safe side to shoot.

```
5 candidate(s), 5 drawn
  5 distinct pawn(s) -> 2 enemy alive, 2 teammate alive, 1 unknown side, 0 dead
  drawn: 10(enemy hp 100) 16(TEAM hp 100) 21(TEAM hp 100) 44(enemy hp 100) 2105(side? hp 100)
```

### 3. the dropout bridge only covered one frame

The bridge that keeps the last drawn corners alive required the body to have been
drawn on the *immediately preceding* frame, so it survived a one-frame gap and
blinked on a two-frame one. Against real players on a 64 Hz server that is
constant - the snapshot the overlay builds is not the one the aim thread just
built. Four missing frames, 160 ms, is what a live server actually produces.

```cpp
if (s.box_frame >= ss.frame || ss.frame - s.box_frame > 4) continue;
```

## Universal ESP — the draw no longer depends on your eyes

The ESP used to consult `m_entitySpottedState` for every pawn before deciding
whether to draw it. That is one bit, indexed by your own observer slot, and when it
is wrong — a map where it never lights, a build where the slot derivation drifts,
spectating after a death — the boxes simply do not appear, and nothing says why.

The draw is now independent of it by default:

```
all pawns     every pawn the entity list offers, full alpha, no mask read at all
fade unseen   every pawn; the ones your bit does not mark are drawn at `fade`
only seen     the old wall check
```

- **Mode 0 does not read the spotted mask at all.** No observer bit, no team union,
  no derivation — so no wrong bit can empty the screen. It is also the cheapest of
  the three, because the per-pawn mask read is skipped.
- The choice persists as `esp.vis_mode` in `plate.cfg`. Old files that stored
  `esp.visible_only` / `esp.dim_hidden` are read and mapped, so upgrading does not
  silently reset the filter.
- The aimbot keeps its own `visible_only` — that one stays a choice, because aiming
  through walls is a different risk from drawing through them.

Selftest, with three bodies all marked **not visible**:

```
[PASS] ESP is universal unless a wall check is asked for
       all 3, faded 3, seen-only 0 (3 bodies, none visible)
```

## Universal ESP — the draw no longer depends on your eyes

Every pawn used to be checked against `m_entitySpottedState` before it got a box.
That is one bit, indexed by *your* slot, so a map where the bit never lights, a
slot derivation that drifts, or spectating after a death all blanked the screen
with no explanation.

It is a choice now, and the default does not read the mask at all:

```
all pawns     every pawn the entity list offers, full alpha, no mask read   <- default
fade unseen   every pawn; unseen ones drawn at `hidden_alpha`
only seen     the old wall check
```

Persisted as `esp.vis_mode`. The legacy `esp.visible_only` / `esp.dim_hidden` keys
are **ignored on load** rather than migrated: they could silently re-arm the wall
check, which is the single setting that can make the ESP look blind. The aimbot
keeps its own `visible_only` - aiming through walls is a different decision from
drawing through them.

```
[PASS] ESP is universal unless a wall check is asked for
       all 3, faded 3, seen-only 0 (3 bodies, none visible)
```

## Entity range — why one map worked and the other did not

The scan walked 16 chunks (8192 indices). That is not the whole list on this build:
a busy map puts entities past it, and a pawn whose only slot is above 8192 is
invisible for the entire match, on that map only.

It now walks **32 chunks — 16384 indices**, and rejects any chunk pointer that is
not a heap address:

```cpp
static bool real_chunk(std::uintptr_t chunk) {
    return chunk >= 0x10000ull && chunk < 0x00007F0000000000ull;
}
```

The chunk *table* is shorter than the range (six usable slots on this build), so
indices past the end read whatever follows it in engine memory — non-null module
addresses, which used to cost a 57 KB bulk read each, every sweep, to find nothing.
The pointer range test makes those free.

## "The ESP stopped seeing players" — the three ways it can go dark

All three are the same class of bug: one failed read somewhere turns the whole
overlay off, and nothing on screen says which one. Each is now closed
independently.

### 1. The class filter could reject the entire lobby

The scan kept an entity only if its vtable equalled **the local pawn's** vtable.
That is cheap and correct — until `local_player()` hands back a stale pointer, at
which point the reference vtable is garbage and every real player is filed under
"other class". The list empties and the ESP draws nothing.

It is now an accept, not the only accept: an entity whose own health and team read
like a player is kept regardless of class.

```cpp
if (ref_vt && vt == ref_vt) { /* same class as us */ }
else { if (hp <= 0 || hp > 100 || (tm != 2 && tm != 3)) { ++junk; continue; } }
```

The `rejected as other class` counter was also being overwritten by whichever
chunk ran last — usually an empty one, so it always read 0. It accumulates across
a sweep now, which is what makes it worth printing.

### 2. Being dead turned the overlay off

`local_player()` required `health > 0` on the two static paths. A corpse has health
0, so for the length of every death, respawn and team-select the render path took
its `else` branch and drew nothing at all.

Health is no longer part of the test. A pawn is validated by shape instead:

```cpp
bool looks_like_entity(std::uintptr_t p) const;   // first qword is a client.dll vtable
```

Team comes from the **controller**, which keeps `m_iTeamNum` through death,
spectating and a half-loaded round, and `m_hPlayerPawn` is followed as a second
route to the same pawn.

### 3. One failed read cost a frame of the whole overlay

The render path now carries the last good `(pawn, team)` for 2 seconds. A round
transition or a single dropped read can no longer blank the ESP.

### `--chunks` — which of the three is it

```bash
plate.exe --chunks
```

Prints, per chunk, how many slots hold a client.dll-vtable entity at three
candidate strides; then the RTTI class name of every vtable in the list; then
every entity with hp/max, life, team and origin. RTTI is read from the
`RTTICompleteObjectLocator` behind the vtable, so the names are the engine's, not
guesses:

```
0x00007FFF04BB2368  x11  .?AVC_BaseModelEntity@@
0x00007FFF04C21D58  x1   .?AVC_CSPlayerPawn@@        <- ours
0x00007FFF04C23A10  x1   .?AVC_CSObserverPawn@@
0x00007FFF04B59CF0  x2   .?AVC_CSGO_TeamSelectCounterTerroristPosition@@
```

That is the difference between "the ESP is broken" and "there is one player-pawn
in this world and you are in team select", and it took one command to tell them
apart.

## Late joiners — the bug where only the starting players showed

Reported from a live casual match: everyone present when the overlay started was
drawn, and anyone who joined afterwards never appeared. Two separate causes.

**1. The scan had a ceiling at index 1024.** The list was walked 256 indices at a
time, rotating, and it never went above 1024. The engine hands out whatever slot
is free, so a late joiner regularly lands past that line — and nothing there was
ever read. Verified live: one pawn existed only at index **2093**, with no copy
at any low index. Under the old scan it was invisible for the entire match.

Now the scan walks **chunks, not index ranges**: chunk `i` owns
`[i<<9, (i<<9)+512)`, and each chunk is a single 57 KB bulk read instead of 512
single-slot reads. Sixteen chunks is 8192 indices — the whole list.

```cpp
void scan_chunk(int chunk_i) const;              // one 57 KB read, 512 slots
void scan_world() const;                          // all 16 chunks, ~1.3 ms
void scan_step(int chunks = 4) const;             // 4 chunks, ~0.3 ms
```

The aim thread calls `scan_step(4)` every 100 ms, so a full sweep lands every
400 ms and no single call stalls a tick. A joiner is on screen inside 400 ms.

**2. One pawn lives at several indices.** With the full range finally being read,
the candidate list went from 25 entries to 25 entries — with the same pawn
appearing 3–4 times (for example `2065/2066/2067`, `220`, all `0x042B53825800`).
That is the player entity plus its controller-side handles. Drawing all of them
means four identical boxes and four bone reads per frame for one player.

Deduplication keeps the **lowest** index for a pawn, across chunks as well as
within one, so a body never hops between slots between sweeps — its smoothing
state is keyed on the index, and a hop would reset it once per sweep.

```
before  25 candidates, 9 unique pawns, ceiling 1024
after   14 candidates, 14 unique pawns, range 0..8191
```

`--list` now prints the deduplicated set with a verdict per pawn, which is how
both of these were found.

## Aim — smooth and responsive, the second pass: it was the clock

The first pass changed the step law and made it worse. Reverted, still jittery. The
law was never the problem — **the clock was**.

### 1. `GetTickCount64` has a 15.6 ms tick; the aim loop runs at 4 ms

Every timing decision in the loop read that clock: the input-consumed gate,
`max_turn_dps`, the reaction delay, the snapshot refresh. So three ticks out of
four read the *same* timestamp and the fourth jumped 16 ms. Corrections arrived in
clumps separated by dead ticks. That is stutter, self-inflicted, and it moved into
any law built on top of it.

```cpp
inline std::uint64_t now_ms();   // QueryPerformanceCounter -> ms
```

Free read, monotonic, real resolution. All aim timing uses it now.

### 2. Corrections were stacked inside one game frame

The game consumes mouse input on **its** frame (~7–16 ms). The solver ran at 4 ms.
Three corrections could land in one game frame, each computed from angles that did
not yet contain the previous ones — so it repeatedly asked for the same movement.
`input_consumed` gates the next batch until the view angle actually moves, with an
**8 ms** timeout so a game that clamps tiny counts cannot deadlock the aim.

### 3. The tail buzzed — and that buzz *was* the jitter

With `error / smooth`, a 2 px error sends 1 count (0.6 px), which leaves 1.4 px,
which rounds to 0 — but the sub-count remainder carries, so it crosses another
count every third tick and fires again. On a still target that is a vibration; on a
moving one it is overshoot-and-return. Both read as "jitter".

`settle_px` (default **0.6**) is now applied to **both** laws: inside the radius the
answer is zero counts *and the carried remainder is dropped*, so nothing
accumulates. It is 0.6 px, not 1.0 — a fifth of a head at 40 m is a miss, and a
lock that stops 1 px short is worse than the buzz.

### 4. Deadline pacing instead of "work, then sleep"

```cpp
deadline += tick;
const std::uint64_t t = now_ms();
if (deadline <= t) deadline = t + 1;    // overran: restart from now
if (deadline - t > 1) Sleep(deadline - t - 1);
```

A fixed `Sleep(4)` on top of variable work made the tick period wander with whatever
the process reads cost that round, and overruns accumulated as debt. The deadline
absorbs the work. `timeBeginPeriod(1)` makes `Sleep` mean what it says; the aim
thread runs at `THREAD_PRIORITY_HIGHEST` so a render hiccup is not an aim hiccup.

### 5. The bone was stale for two corrections out of three

The sparse snapshot refreshed every 12 ms while the loop ran at 4 ms. A correction
aimed at where the body *was* is a correction the next tick has to undo — that is
oscillation on a strafing target. A sparse snapshot is ~75 µs, so it is refreshed
**every tick** now: about 2% of one core at 250 Hz.

```
snapshot (cold, sparse)      75 us   -> paid every tick, 2% of one core
scan_chunk (57 KB bulk)      69 us
scan_world (16 chunks)     1161 us   -> never paid in one go
```

### proven

```
[PASS] aim clock never goes backwards
[PASS] sitting on the bone means rest
[PASS] rest sends no counts at all
[PASS] outside the radius still corrects
[PASS] original step law stops buzzing once on target
[PASS] aim waits while its batch is unapplied
[PASS] the wait ends within two frames
[PASS] original step law still converges
```

## Smoothing — why the boxes shook, and what actually stops it

Nothing was wrong with the projection. Screen coordinates were computed from a
camera read this millisecond and world positions the server last moved up to a
tick ago, with animation (idle sway, weapon bob, an arm crossing the shoulder
span) on top. Two independently noisy inputs, compared every frame.

**The recoil part was real and was a timing bug**, fixed in `Game::camera()`:

- The resting punch baseline was re-anchored on any single read of
  `m_iShotsFired == 0`. That reads zero between two taps and on the last tick of
  a spray while the punch is still up, so the correction collapsed to zero for one
  frame and came back the next: a box that stepped down and back up once per
  shot, only while firing. The baseline now only follows after 400 ms of rest
  *and* a punch under 2°, and then follows with a 2 s tau instead of being set.
- The raw punch was applied instantly while the engine ramps the rendered view in
  over a few ticks. The applied correction is now smoothed over ~32 ms in the
  same direction, with a 12° hard jump allowed so a respawn is not smeared.

**The rest is jitter, and jitter is what `smooth` is for.** Per body, in world
space, one EMA over the head, the feet and all 18 bones — so the skeleton cannot
average into a different pose than the box:

```cpp
const float tau = espx::tau_for(sm.speed, cfg.smooth_ms);   // 45 ms standing, 5 ms sprinting
const float k   = espx::blend_alpha(dt, tau);               // dt / (tau + dt)
sm.head = snap ? raw_head : sm.head + (raw_head - sm.head) * k;
```

`dt / (tau + dt)` means one tau behaves the same at 30 fps and at 240 fps; a
fixed per-frame lerp does not. `smooth` is a 0–200 ms tau, default 45, `0` is
exactly the raw read.

**And the tau is not constant, because a fixed one is a bad trade in both
directions.** 60 ms is calm on a standing target and a visible lag on a moving
one: 60 ms × 6 m/s is 36 cm of error, most of a shoulder. So the tau collapses
as speed rises —

```cpp
inline float tau_for(float speed_units, float tau_max) {
    if (tau_max <= 0.f) return 0.f;
    const float moving = std::clamp(speed_units / kSprintUnits, 0.f, 1.f);  // 320 u/s
    return std::max(4.f, tau_max * (1.f - 0.88f * moving));
}
```

standing gets the whole filter (45 ms), a sprint gets 12% of it (5.4 ms — under
one frame at 60 fps, so it is not visible as lag at all), and speed comes from
the *raw* reads, because filtering a velocity and then filtering position with it
is how a filter talks itself into lag. Steady-state error is `speed × tau`, which
simulated at 320 u/s is 1.7 units for the adaptive filter against 19.2 units for
a fixed 60 ms — that is the assert `adaptive filter tracks a sprint without lag`.

Anything further than 150 units in one frame is not walking — respawn, teleport,
slot reuse — and snaps instead of sliding.

The panel prints what it is doing, so the setting can be judged instead of
guessed:

```
box motion 2.31 px/frame raw, 0.48 drawn
```

That is `|delta|` of the box's head position, EMA'd, raw versus drawn. The
selftest pins the same property numerically: i.i.d. per-frame noise in, the
output moves **under half** as far per frame (`smoothing halves frame-to-frame
motion`), converges without overshoot, and the state is per entity index.

## Performance

Measured, not guessed:

```
--bench 5     local_player 1.6 us | camera 7.2 us | snapshot cached 0.2 us
              scan_slice 272 us (was 10.4 ms, then 484 us) | snapshot cold 34 us
              snapshot cold+sparse 32 us   <- the aim thread's path
--uibench     draw_esp full 64 us/frame | no skeleton 21 us | idle 0.7 us
```

- The entity walk runs on the aim thread in 256-slot slices every 200 ms; the
  render thread never walks the list, so a frame cannot stall behind it.
- `module_size()` is cached at construction - it used to enumerate every loaded
  module per scan (`GetModuleBaseNameW` x ~200) and cost **10.4 ms per slice**.
- **The entity list root is cached** for a second. It only moves on map load, and
  it was being re-read once per entity - 256 syscalls per slice, the single
  biggest remaining cost in the scan.
- **One batched read per pawn.** Scene node, max health, health, life state and
  team all sit inside `0xC0` bytes at `0x330`; reading them separately was four
  `ReadProcessMemory` syscalls per body per pass. Snapshot went 59 us -> 34 us.
- **The aim solver takes a sparse snapshot**: pelvis..head (7 bones, one `0xE0`
  read) instead of all 32 (one `0x400` read), because it never draws. It also
  rebuilds at most every 12 ms - the server moves bodies at ~15.6 ms per tick, so
  250 rebuilds a second were paying for numbers that had not changed.
- `snapshot()` is shared for 8 ms between the render and aim threads, and the
  cache is keyed on sparse/full so the ESP never receives a bones-less list.
- The skeleton projects each bone once per body instead of once per segment.
- The panel is only built while the menu is open; closed means no ImGui work.
- The header's `ms` is the overlay's own work per frame - it stops the clock
  *before* `Present`/`DwmFlush`, which wait for the compositor. Measured live with
  five enemies on screen: **0.22 ms/frame at 74 fps**, i.e. ~1.3% of a 16.6 ms
  frame. (It used to read ~13 ms because it timed the compositor wait.)
- With nothing to draw (menu, between rounds) the overlay drops to one probe
  frame every 80 ms instead of compositing a full-screen layered surface at
  refresh rate. The panel shows `fps` and `ms` per frame in the header.

## Ban surface

What this program actually is, in the terms that decide detection: **a separate
process with a read-only handle on `cs2.exe`, no injected code, no writes, no
driver, no hooks, and a window that never touches the game.** `OpenProcess` asks
for `PROCESS_QUERY_INFORMATION | PROCESS_VM_READ` only - never `VM_WRITE`,
never `ALL_ACCESS`. Nothing is ever written into the game, so in-process code
scans (module list, `.text` hashes, vtable integrity) have nothing of ours to
find.

The vectors that do exist, ranked by how much they actually matter:

| vector | who sees it | real risk |
|---|---|---|
| **aimbot behaviour in a demo** | server, forever (GOTV) | **the whole risk.** Instant acquisition, sub-frame 180s, perfect pre-aim, machine cadence |
| report -> manual review | players + reviewers | high if the demo is obviously machine-driven |
| handle enumeration to `cs2.exe` | client-side anti-cheat | low, and it comes and goes in waves |
| window class / title | any process | trivial, and now randomised per run |
| `SendInput` synthetic input | local input stack | inherent - cannot be removed in user mode, only hidden by shape |

**ESP cannot be seen server-side, at all.** It draws in our own overlay process
from data the game already sent to that client. Nothing about a box on your
screen leaves your machine.

**Aim can always be seen.** Every shot you take is in the demo, and the demo
keeps the crosshair path. That is the file a reviewer watches. So the honest
answer to "what are the odds": they are almost entirely a function of how the
aim looks, not of the software being detected.

Shipped to shape it (`aim` tab, `human (demo shape)`):

- **`reaction`** - a fresh target starts a clock and nothing moves until it
  expires. 150-250 ms is a wrist; 0 ms is a program. Same target does not
  restart it, so tracking stays smooth.
- **`max turn`** - caps crosshair speed in **degrees per second**, converted
  through the same measured degrees-per-count the solver uses, so it is a real
  angular ceiling and not a mouse-count hack. ~700 deg/s beats any human wrist
  and kills the "180 degrees between two frames" signature.
- **trigger `jitter`** - random extra wait per click. A machine-perfect 25.0 ms
  cadence is as readable as an instant snap.

And the settings, not the code, that decide your odds:

- `wall check` **on** for aim from `filters` - it aims only at bodies your own
  observer bit sees. Off is the strongest behavioural tell there is: killing
  through a wall is undeniable in a demo.
- big `smooth`, small `fov`, `max turn` around 600-800, `reaction` 180-220.
- This is an external that talks to a game over a read handle. Do not run it on
  an account you would miss.

## Offsets

`offsets.cfg`, hex without `0x`. Patch-bound to the client.dll build it was dumped
from — after any CS2 update, re-dump and edit the text file. No rebuild.

Two things are **not** taken from the dump any more, because the live process and
the published dump disagreed on this build:

1. **Entity stride.** This build is `entStride 70`, not the usual `78`. A wrong
   stride reads shifted slots: you get a handful of "players" with health 0 and
   no bones, which is worse than an obvious failure. `--layout <anchor>` prints a
   grid of chunk-base × stride with how many entries have a client.dll vtable and
   sane hp/team — the right stride is the row that spikes.
2. **The skeleton.** `snBoneArray` stays `0` and is resolved per pawn at runtime:
   pointer at scene node `+0x1C0`, `stride 0x20`, position at `+0x0` on this
   build (other builds put the position at `0xC`/`0x10`, so all three are tried
   and scored geometrically — pelvis on the origin, head 40–120 units above it).

`dwViewMatrix` is optional. The overlay projects from the pawn's own eye + eye
angles (`project_euler`) unless the matrix validates by putting the camera's eye
at screen centre. That means a stale `dwViewMatrix` no longer blanks the ESP.

Order to re-derive after a patch:

1. `--verify` — says which link broke.
2. `--redump` — re-derives `dwEntityList` and `dwViewMatrix` from a live pawn.
3. `--layout <anchor>` — if entities appear without health, the stride moved.
4. `--bones <pawn>` — if health is right but there is no skeleton, the bone
   pointer moved; it prints a score for every field so the winner is obvious.
5. `--fields <addr> <lo> <hi>` — for a single netvar that reads wrong.

## Layout

```
src/offsets.hpp   all volatile numbers, hot-reloadable from offsets.cfg
src/mem.hpp       process attach, module base, bounds-checked rpm
src/math.hpp      vec/mat, world-to-screen, world-to-angle
src/game.hpp      entity walk, local player, snapshot with bones
src/esp.hpp       box / skeleton / health / distance, temporal smoothing
src/aim.hpp       target pick by screen fov, rcs, smoothing, SendInput
src/cfgfile.hpp   settings round-trip: plate.cfg in, plate.cfg out
src/overlay.hpp   D3D11 + ImGui transparent window
src/main.cpp      attach loop, threads, panel
src/selftest.hpp  maths + projection + draw-path assertions, live chain probe
src/verify.hpp    live audit of every offset in the chain
src/redump.hpp    re-derive dwEntityList / dwViewMatrix from a live pawn
src/layout.hpp    chunk-base x entity-stride grid
src/bones.hpp     scene-node field dump with a skeleton score per pointer
src/fields.hpp    int/float window scanner for one object
build.bat         dev build, /MD, plate.exe in the project root
make_dist.bat     self-contained /MT release + zip into dist\plate.zip
dist_readme.txt   becomes README.txt inside the zip
dist_run.bat      becomes run.bat inside the zip
```

## The slot pitch — the one offset that is now detected, not configured

Every number in `offsets.cfg` is a value somebody read out of a build. One of them
cannot be read reliably and does not fail loudly when it is wrong: the **slot
pitch**, the byte distance between two entries in an entity-list chunk.

```c
// 512 slots per chunk, each slot 0x70 bytes on the build this file was written for
entStride 0x70
```

If the running build uses `0x78`, every slot is read eight bytes off. The pointer
at offset 0 — the entity itself — is never touched, so the scan hands back a
handful of objects whose first eight bytes happen to point into `client.dll`.
They pass the "is this a client object" test, fail the class test, occasionally
pass the health/team test with garbage, and the panel shows something like
`cand 4` while the scoreboard has fourteen players. The ESP is not ignoring
anyone; it is not looking at anyone.

There is exactly one entity in that list whose address we know for certain: our
own pawn. So the pitch is found by finding ourselves, once, at startup:

```cpp
static constexpr std::uint32_t kPitchCandidates[] = { 0x78, 0x70, 0x80, 0x68, 0x88 };
bool probe_stride() const;
```

For each candidate pitch: read a chunk, check whether any slot boundary lands
exactly on the local pawn pointer, and count how many client-class pointers that
pitch yields. The correct alignment wins by a wide margin — a wrong pitch can hit
a duplicate pointer by luck, but it cannot produce a chunk full of correctly
aligned client objects.

The detected pitch then replaces `entStride` for the scan *and* for
`entity(idx)`, so a stale `offsets.cfg` no longer makes the list unreadable. It is
retried every two seconds until it succeeds, and the panel says so:

```
slot pitch 0x78 detected (cfg 0x70 stale)      <- worked, file is out of date
slot pitch not detected: our own pawn is in no chunk the walk can read
```

The second line is the one that matters. It means the scan is reading memory that
does not contain us — no round loaded, or `dwEntityList` / `entChunkBase` is
wrong — and no amount of ESP work can be correct until it clears.

`plate.exe --why` prints the same detection plus every chunk it can read, so the
question "is it the offsets or the filter" is answered by looking.

## Not done

- Nothing draws until CS2 is in a match with enemies alive.
- The wall check is your own observer bit of the engine spotted mask, so it is
  "do *I* have line of sight", not the team union. It cannot see through smoke
  any more than you can, and it needs the controller in the entity list to derive
  the bit - in menu the check falls back to `m_bSpotted`.
- Weapon name is not wired; player name reads the local controller only.
- Aim is mouse-delta, not a write to view angles: it inherits whatever the OS
  does to `SendInput` under raw input, so `sens` in the panel has to match the
  game or the correction lands short (under 2x) or past (over 2x).
