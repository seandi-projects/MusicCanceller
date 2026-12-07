Music Canceller for Mario Kart World (Switch 2) - shared copy
============================================================

Removes the game's music from the capture-card audio in real time and keeps the
sound effects, so you can play your own music over the game.

Setup (once)
  Double-click Setup.bat. If Python isn't installed it installs Python 3.12 for
  you (with winget, built into Windows 10/11), then the packages. It ends with
  "Done" or "Setup FAILED" - only start the app after "Done".
  If it can't install Python, it opens python.org: install Python 3.12 from there
  (tick "Add python.exe to PATH" on the first screen) and run Setup.bat again.

Run
  Double-click "Start Music Canceller.bat".
  The first time, click "Capture settings" and pick:
    - Input:  your capture card's audio device
    - Output: your headphones / speakers (or a virtual device for streaming)
  Your own music must NOT go into the capture card input.
  The capture card's own "listen"/preview audio should be muted, otherwise you
  hear the game's music twice.

Notes
  - FlacFiles/Tracks holds the reference songs; data/cache holds their analysis,
    so start-up takes a few seconds. If you add or change FLACs they get analyzed
    once (about 1 s each), then cached.
  - FlacFiles/FreeRoam holds free-roam music (searched less often than race music, so
    it's removed ~2-5 s after it starts). If you don't use free roam, untick
    "Free roam music" on the dashboard: start-up is quicker and it uses less memory.
  - data/fir.npy and data/tuning hold the calibrated / learned settings. They keep
    adapting while you play.
  - Swap songs: put your own replacement songs in SwapOuts/ and set them up in
    "Swap songs > Configure...".
    The sped-up final-lap versions are made once at start-up (a few seconds each)
    and then cached; Setup.bat installs the ffmpeg they need.
  - Streaming overlay (optional): Browser Source http://localhost:8765/ shows the
    swap song now playing.
  - CLAUDE.md has the full technical notes (measurements, design decisions).
