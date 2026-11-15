plate - external ESP + aim overlay for CS2
================================================================

  WHAT THIS IS
  ------------
  A read-only external overlay. It opens a handle to cs2.exe with
  PROCESS_QUERY_INFORMATION | PROCESS_VM_READ and nothing else: no write, no
  injection, no driver, no hook, no thread inside the game. It reads the entity
  list and the bone arrays and draws boxes, skeletons and health bars on a
  transparent window on top of the game.

  WHICH MEANS: it works on whatever CS2 build these offsets were dumped for.
  After a CS2 update the offsets go stale and the ESP draws nothing - see
  "when nothing shows up" below.


  RUNNING IT
  ----------
  1. Start CS2 first. Video mode must be "Fullscreen Windowed" (borderless).
     Exclusive fullscreen hides the overlay completely - that is the number one
     reason "it doesn't work".
  2. Run run.bat (or plate.exe).
  3. F1 opens / closes the panel. F2 quits.

  Panel keys: F1 panel, x or ESC close panel, F2 exit.

  No admin needed if CS2 is not running as admin. If you launch CS2 elevated,
  launch this elevated too - otherwise the handle open fails and the panel shows
  "no cs2".


  FIRST-TIME CHECKS
  -----------------
  Open a cmd in this folder and run:

      plate.exe --verify

  It prints the whole chain: client.dll base, entity list, your pawn, team, eye
  position, and how many enemies it can see with bones. If every line is PASS,
  the overlay will draw. If "local player resolved" fails you are in the menu /
  spectator, not in a round.

      plate.exe --vis

  Prints one line per enemy: distance, whether the engine says you can see them,
  and the spotted-mask bits. Good for confirming the wall check is reading your
  own eyes and not the team's.


  WHEN NOTHING SHOWS UP
  ---------------------
  Almost always one of four things:

  - Not fullscreen-windowed. Fix the video mode.
  - Offsets stale after a CS2 patch. The ESP draws zero bodies and --verify
    fails early. Refresh offsets.cfg from a new dump (see the comments at the
    top of that file) or run plate.exe --redump while in a round.
  - Anti-cheat / anti-virus blocked the handle open. Add the folder as an
    exclusion; an unsigned exe that reads another process looks like a cheat to
    Defender, because it is one.
  - The slot pitch is not what offsets.cfg claims. This one is handled: the
    overlay finds its own pawn in the entity list and works out the pitch itself
    (0x70 / 0x78 / 0x80 / 0x68 / 0x88), then uses that instead of the file. The
    panel shows "slot pitch 0x78 detected (cfg 0x70 stale)" when it corrects the
    file, and "slot pitch not detected" when it cannot see you in the list at
    all - which means no round, or the entity list offset is wrong.


  A DIM BOX THAT IS NOT ON A PLAYER
  ---------------------------------
  A faint thin box, fading out over three seconds, is a "last known" mark: the
  network stopped sending that body, so the overlay remembers where it was and
  reprojects it as you move. It is not a player standing there, and it is not a
  bug. A body outside your PVS is not in the entity list at all, so a remembered
  position is the only honest thing that can be drawn for it. Set
  esp.ghost_ms 0 to turn it off.


  THE TRACE (read this before reporting anything)
  ----------------------------------------------
  Every session writes plate_trace.txt next to the exe, one line a second,
  overwritten each launch:

    t    3110  pawn 42B27307000 team 3  pitch 78 cand 4  drawn 3  en 1 tm 2
    unk 0  dead 1 dorm 0 stale 0 bones 3 seen 0  aim idx 20 px 128.7
    frame 6.9  bind 1  aiments 2  aimview 3  drops [dead: zero health x1]

  pitch  the entity slot pitch in use; a "!" after it means it was not detected
         and everything below is suspect

  cand   entities the entity list offered
  drawn  bodies that got a box
  en/tm  enemy / teammate / unknown side
  dorm   bodies the network stopped refreshing (drawn dim, last known spot)
  bones  bodies with a resolved head bone
  aim    the solver's target index and its pixel error, and whether the bind was down
  aiments the bodies the aim solver actually received (teammates and stale
          positions are not in that list)
  aimview what it would receive right now, whether or not the bind is held - this
          is the number that tells you if the aim list is empty for a real reason
  drops  why each remaining candidate was not drawn

  Compare "cand" with the scoreboard's live player count. If they agree, the ESP
  is complete and anyone without a box is outside your PVS - the server never
  sent them, and no read-only external can invent them.

  SETTINGS
  --------
  Everything in the panel is saved to plate.cfg next to the exe when you exit
  with F2, and read back on the next launch. Delete plate.cfg for defaults.

  - `recoil cam` 2.0: how much spray punch is compensated. Set it to 0 to see
    the uncorrected boxes climb while you spray.
  - `smooth` (ms): the *maximum* filter time, used while the body is standing
    still. It drops to about 12% as the target moves, so a running player is
    never lagged. 0 = raw, 45 is the default, 150+ is very still.
  - `wall check - my eyes only`: hides boxes for pawns YOU cannot see. Uses your
    own bit of the spotted mask, never the team's.
  - `aim bind` / `trigger bind`: click the row, then press any key or mouse
    button. `0` means either side button. ESC cancels.

  The overlay reads; it never writes. What it draws is client-side only and
  invisible to the server. The aimbot, if you turn it on, is not: your view
  angles change, and that shows up in a demo or a spectator.


  LICENSING
  ---------
  plate is MIT (LICENSE.txt). It links Dear ImGui 1.91.5, also MIT
  (LICENSE-imgui.txt) - keep both files if you pass the zip on.
