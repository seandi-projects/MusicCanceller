"""Start the Music Canceller window (dashboard + track map). See musiccancel/ui.py."""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
os.chdir(ROOT)                        # data/, game-music/, Icons/ are relative to the project
sys.path.insert(0, ROOT)

from musiccancel.ui import main  # noqa: E402

if __name__ == "__main__":
    main()
