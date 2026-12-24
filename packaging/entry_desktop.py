"""Entry point for the desktop app (PyInstaller) builds."""

import multiprocessing

from ytdlui.desktop import run

if __name__ == "__main__":
    multiprocessing.freeze_support()
    run()
