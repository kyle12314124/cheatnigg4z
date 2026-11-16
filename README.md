# plate — CS2 external ESP + aimbot (Source 2, x64)

Read-only external overlay written in plain Python. It opens `cs2.exe` with
`PROCESS_VM_READ`, walks the entity list and the bone arrays, and draws boxes,
skeletons and health bars on a transparent click-through window. `SendInput`
moves the mouse for the aimbot.

No DLL, no injection, no driver, no thread inside the process — nothing of ours
is ever loaded into the game.

## Requirements

- Windows 10/11, 64-bit.
- **CPython 3.9 or newer, 64-bit** from python.org. Tick *Add python.exe to
  PATH* during setup. `run.bat` also looks in `%LOCALAPPDATA%\Programs\Python\Python3xx`.
- Zero packages. `ctypes` and `tkinter` ship with CPython. If `tkinter` is
  missing, re-run the installer and enable *tcl/tk and IDLE*.
- CS2 in **fullscreen-windowed**. Exclusive fullscreen hides any overlay.
- `offsets.cfg` — the file next to the script is used first, then `..\offsets.cfg`.

## Run

```
python\run.bat
```

or

```
py -3 python\plate.py
```

| key | action |
|---|---|
| F1 | show / hide the menu |
| x or ESC | close the menu |
| F2 | save `plate.ini` and exit |
| aim bind (default mouse 5) | hold to aim |
| trigger bind (default mouse 4) | hold to auto-fire when on target |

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

Run `--selftest` first after installing Python. If it passes, the machine is
fine and anything left is offsets or game state.

## Sharing it

```
make_dist_python.bat
```

writes `dist\plate_python\` and `dist\plate_python.zip`. Send the zip: they
install Python 3, extract it, start CS2 in fullscreen-windowed, run `run.bat`.

## Docs

[`python/README.md`](python/README.md) — the read walk, the projection, the
overlay plumbing (`WM_NCHITTEST`, `WS_EX_NOACTIVATE`, the layered colour key),
the aim solver, the menu, and what every trace field means.
