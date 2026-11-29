# KlikFix

Make old Clickteam games start the way you want: in a window instead of full
screen, with or without the title bar or menu bar, and scaled up with sharp
pixels.

Works with games made in:

- Multimedia Fusion 1.0 and 1.5
- The Games Factory, Click & Create and MMF Express (32-bit runtimes)

## What's new in 1.1

- **Make it bigger**: sharp, whole-number scaling in a window, for every
  supported kind of game.
- Games Factory and Click & Create games that check their own files can now
  be changed safely (KlikFix 1.0 could leave them refusing to start).
- KlikFix shows each game's own name and size, can't start a second copy
  while one is playing, and offers sizes for the monitor it's on.

## Use it

1. Drop a game's `.exe` on the window, or click the box / **Browse…**, or pick
   from **Recent games**. You can also drop a game onto `KlikFix.exe`.
2. Choose how it should start.
3. Press:
   - **Play**: runs the game with your choices. The game's files are not
     changed. A temporary copy runs from the game's folder and is deleted when
     the game closes.
   - **Patch**: saves your choices into the game so it always starts that
     way. The original is kept beside it as `<file>.original`, and
     **Restore the original** puts it back.

For Multimedia Fusion games, Patch changes the `.exe`. For Games Factory and
Click & Create games it changes the `.gam` / `.cca` beside it, and the `.exe`
too when the game checks its own files (below); both originals are kept.

## Make it bigger

Tick **Scale up with sharp pixels** and pick a size. KlikFix offers only
whole-number sizes (2×, 3×, 4×…) that fit your screen, so every pixel of the
game becomes an exact square block with no blur. The game plays in a window
and the screen resolution is never changed.

How it works: it turns on the game engine's own "resize display to fill the
window" option, keeps the game windowed, and sizes the window to an exact
multiple. With **Play** it also tells Windows not to blur the game when your
display is set above 100%. While the game runs, KlikFix keeps the window at a
whole multiple: drag it bigger or smaller and it snaps to the nearest one.

- **Play** remembers your choice for each game.
- **Patch** saves the scaled size into the game, so it opens at it even
  without KlikFix. It also turns on the game's Windows
  compatibility setting "Override high DPI scaling behavior: Application"
  (for your user account only), so a display set above 100% doesn't blur it.
  **Restore the original** turns that setting off again, but only if KlikFix
  was the one that turned it on.

## Games that check their own files

Most Games Factory and Click & Create games check their own files when they
start. A changed game file shows "This game has been modified since it was
saved as a stand-alone game"; a changed `.exe` shows the Games Factory
freeware notice and quits. KlikFix knows both checks and updates them
whenever it changes a game, so these games play and patch like any other.
(Earlier versions of KlikFix didn't, and could leave such a game refusing to
start: **Restore the original** fixes one.)

KlikFix first makes sure it can reproduce a game's checks exactly. If it
can't, it leaves that game alone and says so.

## Good to know

- Some games switch to full screen from their own events. KlikFix changes how
  a game *starts*, so those may still go full screen later.
- Games in Program Files can't be patched in place. For a Multimedia Fusion
  game KlikFix offers to save a patched copy elsewhere; for the others, copy
  the game's folder somewhere else first.
- Multimedia Fusion 2 and Klik & Play games aren't supported yet.
- Settings (the recent list, each game's scale, and which games KlikFix set
  the high-DPI option for) live in `%APPDATA%\KlikFix`.
- 16-bit games (an old Games Factory runtime using `cncs.dll`) don't run on
  64-bit Windows at all. KlikFix says so when you open one.

## Antivirus warnings

`KlikFix.exe` is an unsigned PyInstaller build, so Windows SmartScreen and
some antivirus programs may warn about it. That's common for PyInstaller apps.
KlikFix makes no network connections, needs no admin rights, and only writes
the files described above, plus the per-user high-DPI compatibility setting
for games you Patch with scaling. You can run it from source instead (below).

## Run or build from source

Needs Python 3.10+ on Windows. No other packages are needed to run it.

```bat
py -3 klikfix.pyw
```

To build `dist\KlikFix.exe`:

```bat
py -3 -m pip install pyinstaller
build.bat
```

`make_icon.py` redraws `icon.ico` (needs `pip install pillow`).

## Credits

The 1996 file layout follows Valley Bell's CExtract format notes. The two
checks a Games Factory / Click & Create runtime makes of its own files were
read from that runtime's code (KlikFix 1.1) and confirmed against more than
two hundred games.

## Licence

KlikFix is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free
Software Foundation, either version 3 of the Licence, or (at your option)
any later version. It comes with **no warranty**. The full text is in
[LICENSE](LICENSE).
