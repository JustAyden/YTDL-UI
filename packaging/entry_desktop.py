"""Entry point for the desktop app (PyInstaller) builds."""

import multiprocessing
import sys

from ytdlui.desktop import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
