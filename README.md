# ELYYYKKK — CS2 external ESP + aimbot (Source 2, x64)

Read-only external overlay written in plain Python. It opens `cs2.exe` with
`PROCESS_VM_READ`, walks the entity list and the bone arrays, and draws onto a
transparent click-through window. `SendInput` moves the mouse for the aimbot.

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
python plate.py --selftest  maths, config, offsets - no game needed
python plate.py --demo      synthetic bodies on the real overlay - no game needed
python plate.py --verify    anchors against the live process
python plate.py --anchors   every anchor candidate and which one won
python plate.py --fov       which matrix is the live camera, and the live field of view
python plate.py --findmatrix scan client.dll for the view matrix, and keep the winner
python plate.py --ceiling   how long one read frame actually takes
python plate.py --scan      raw entity-list walk, chunk by chunk
python plate.py --why       every candidate with the reason it was dropped
python plate.py --dump      every non-null slot, nothing filtered
python plate.py --update    fetch the current dump and rewrite offsets.cfg
python plate.py --no-update skip the automatic refresh for this run
```

Run `--selftest` first after installing Python. If it passes, the machine is
fine and anything left is offsets or game state.

## Sharing it

```
make_dist_python.bat
```

writes `dist\plate_python\` and `dist\plate_python.zip`. Send the zip: they
install Python 3, extract it, start CS2 in fullscreen-windowed, run `run.bat`.

## Offsets

`offsets.cfg` accepts **several values per anchor**, comma separated. The build
validates each against the live process and keeps the one that produces a
coherent chunk table, so a CS2 patch costs a new number in a list rather than a
new build:

```
dwEntityList 27130E8, 21BD9A0
```

`python plate.py --anchors` prints the winner next to every candidate, and lists
the optional feature fields still unset. Fill those from a dump of your own build
and armour, gear flags, weapon names and the bomb timer light up without touching
code.

### They refresh themselves

On startup the overlay asks
[a2x/cs2-dumper](https://github.com/a2x/cs2-dumper) for the current
`client_dll.json` and `offsets.json`, maps the schema fields onto the keys this
build reads, and prepends the fresh values to `offsets.cfg`. Old values stay
behind as fallbacks, so a stale file still works. The fetch is ETag-revalidated,
cached for 30 minutes in `python/_offsets_cache/`, and an offline launch keeps
the last good dump. `python plate.py --update` forces it and prints the diff;
`--no-update` skips it for one run. The previous file is kept as
`_offsets_cache/offsets.cfg.bak`.

## Docs

[`python/README.md`](python/README.md) — the read walk, anchor resolution, the
projection, the overlay plumbing (`WM_NCHITTEST`, `WS_EX_NOACTIVATE`, the layered
colour key), the aim solver, the menu, and what every trace field means.
