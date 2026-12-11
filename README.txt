Music Canceller for Mario Kart World

This app removed the game's music from your capture card's audio in real time, but keeps the sound efffect and little jingles. This allows you to either play your own music over the game, or you can use the app to swap out specific track music.

I can confirm this works for devices that run on Windows 11.
I can't confirm for any other operating systems

THE CANCELLER WILL NOT WORK UNLESS YOU HAVE HIGH DEF MUSIC FILES INSTALLED.
Refer to notes on instuctions for getting this set up

Setup (once)
  Double-click Setup.bat. If Python isn't installed it installs Python 3.12 for
  you (with winget, built into Windows 10/11), then the packages. It ends with
  "Done" or "Setup FAILED" - only start the app after "Done".
  If it can't install Python, it opens python.org: install Python 3.12 from there
  (tick "Add python.exe to PATH" on the first screen) and run Setup.bat again.

Run
  Double-click "Start Music Canceller.bat".
  The first time, the Setup Guide opens and asks for:
    - Capture card: your capture card's audio device
    - Output: your headphones / speakers (or a virtual device for streaming)
  (Change them later with the Devices button.)
  Your own music must NOT go into the capture card input.
  The capture card's own "listen"/preview audio should be muted, otherwise you
  hear the game's music twice.

Notes
  - game-music/tracks holds the reference songs; data/cache holds their analysis,
    so start-up takes a few seconds. If you add or change FLACs they get analyzed
    once (about 1 s each), then cached.
  - You need to install .flac files, (.flac don't lose any quality, mp3 files are lossy and don't
    cancel the music consitently)
  - Join the discord for help on getting the music files set up.
  - game-music/free-roam holds free-roam music (searched less often than race music, so
    it's removed ~2-5 s after it starts). If you don't use free roam, untick
    "Free roam music" in Config > Misc: start-up is quicker and it uses less memory.
  - Custom music: put your own replacement songs in custom-music/, set the Mode to
    "Custom Music" and pick them in the Custom Music window (click a track on the map).
    The sped-up final-lap versions are made once at start-up (a few seconds each)
    and then cached; Setup.bat installs the ffmpeg they need.
  - Folders from older versions (FlacFiles, SwapOuts, Jingles) are renamed to
    game-music, custom-music and game-jingles automatically on the first start.
