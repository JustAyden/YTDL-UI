"""The desktop app: YTDL-UI in its own window, for one person on one computer.

It runs the same Flask app as the server edition, but only on 127.0.0.1 and only for its
own window: each launch makes up a secret, and requests without it are refused. There's no
password or 2FA, finished downloads go straight to the Downloads folder, and closing the
window quits. The window is the web view that ships with the OS, so no browser is bundled.

    python -m ytdlui.desktop         # run from source (needs requirements-desktop.txt)
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Any

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
FROZEN = bool(getattr(sys, "frozen", False))
# Kept the same between launches where possible: the UI's preferences are stored per origin.
PORT = 47817
WEBVIEW2_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"

log = logging.getLogger("ytdlui")
_hang_log: Any = None      # kept open for the whole run

# Fixed for the desktop app. These protect shared servers and only get in the way here.
OVERRIDES: dict[str, Any] = {
    "host": "127.0.0.1", "trust_proxy": "0", "threads": 6, "admin_enabled": False, "password": "",
    "processing_mode": "server", "bandwidth_limit": 0, "max_jobs_per_client": 100,
    "rate_limit": 1000, "download_rate_limit": 1000, "allow_web_update": True,
}
# Settings that make no sense with a single local user.
HIDDEN_SETTINGS = {"processing_default", "fallback_to_server", "relay", "browser_max_mb", "max_queue",
                   "allowed_sites", "login_max_attempts", "login_lockout_minutes", "allow_private_urls",
                   "ui_accent", "ui_style", "privacy_contact"} | set(OVERRIDES)


def downloads_dir() -> str:
    if IS_WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                value = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")[0]
            return os.path.expandvars(value)
        except OSError:
            pass
    elif not IS_MAC and shutil.which("xdg-user-dir"):
        try:
            out = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True, text=True, timeout=5).stdout.strip()
            if out and out != os.path.expanduser("~"):
                return out
        except (OSError, subprocess.TimeoutExpired):
            pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


def unique_path(folder: str, name: str) -> str:
    """``name`` inside ``folder``, or "name (2)" and so on if that's taken."""
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 2
    while os.path.exists(path):
        path, n = os.path.join(folder, f"{stem} ({n}){ext}"), n + 1
    return path


class Desktop:
    """What the web app needs to know about the window it's running in."""

    def __init__(self, save_dir: str | None = None):
        self.token = secrets.token_urlsafe(32)
        self.save_dir = save_dir or downloads_dir()
        self.window: Any = None
        self.relaunch = False
        self._save_lock = threading.Lock()

    def save(self, title: str, files: list[dict[str, Any]]) -> str:
        """Copy a finished download out of the temp folder. Playlists get their own folder."""
        from .ytdlp import safe_filename
        with self._save_lock:
            os.makedirs(self.save_dir, exist_ok=True)
            if len(files) == 1:
                dest = unique_path(self.save_dir, files[0]["name"])
                self._copy(files[0]["path"], dest)
                return dest
            folder = unique_path(self.save_dir, safe_filename(title or "playlist"))
            os.makedirs(folder)
            for f in files:
                self._copy(f["path"], unique_path(folder, f["name"]))
            return folder

    @staticmethod
    def _copy(src: str, dest: str) -> None:
        part = dest + ".part"
        try:
            shutil.copyfile(src, part)
            os.replace(part, dest)
        except OSError:
            if os.path.exists(part):
                os.remove(part)
            raise

    def open_folder(self) -> None:
        os.makedirs(self.save_dir, exist_ok=True)
        if IS_WINDOWS:
            os.startfile(self.save_dir)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if IS_MAC else "xdg-open", self.save_dir],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def show(self) -> None:
        if self.window:
            self.window.restore()
            self.window.show()

    def restart(self, delay: float = 1.0, before: Any = None) -> None:
        """Close the window; main() starts the new copy once everything has shut down."""
        def go() -> None:
            time.sleep(delay)
            self.relaunch = True
            if self.window:
                self.window.confirm_close = False
                self.window.destroy()
        threading.Thread(target=go, name="restart", daemon=True).start()


# ── one copy at a time ───────────────────────────────────────────────────────
class Instance:
    """Two copies would clear each other's temp files, so the second one shows the first instead."""

    def __init__(self, data_path: str):
        self.lock_path = os.path.join(data_path, "app.lock")
        self.info_path = os.path.join(data_path, "app.json")
        self._fh: Any = None

    def acquire(self, wait: float = 0) -> bool:
        deadline = time.monotonic() + wait
        while True:
            fh = open(self.lock_path, "a+b")
            try:
                if IS_WINDOWS:
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fh = fh
                return True
            except OSError:
                fh.close()
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)

    def publish(self, port: int, token: str) -> None:
        try:
            os.remove(self.info_path)
        except OSError:
            pass
        fd = os.open(self.info_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"port": port, "token": token}, fh)

    def show_other(self) -> bool:
        try:
            with open(self.info_path, encoding="utf-8") as fh:
                info = json.load(fh)
            req = urllib.request.Request(f"http://127.0.0.1:{int(info['port'])}/desktop/show", method="POST",
                                         headers={"X-Desktop-Token": info["token"]})
            with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310 (loopback only)
                return r.status == 200
        except (OSError, ValueError, KeyError):
            return False

    def release(self) -> None:
        if self._fh:
            try:
                os.remove(self.info_path)
            except OSError:
                pass
            self._fh.close()
            self._fh = None


# ── startup ──────────────────────────────────────────────────────────────────
def _listen() -> socket.socket:
    for port in (PORT, 0):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if not IS_WINDOWS:      # on Windows this would allow sharing a port that's in use
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return s
        except OSError:
            s.close()
    raise OSError("No free port on 127.0.0.1")


def _setup_logging(data_path: str) -> None:
    handler = logging.handlers.RotatingFileHandler(os.path.join(data_path, "app.log"), maxBytes=512 * 1024,
                                                   backupCount=1, encoding="utf-8")
    handlers: list[logging.Handler] = [handler]
    if sys.stderr is not None and not FROZEN:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s  %(levelname)-7s  %(message)s")
    logging.getLogger("waitress.queue").setLevel(logging.WARNING)


def _message(text: str, dialog: bool = True) -> None:
    log.error(text)
    if IS_WINDOWS and dialog:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "YTDL-UI", 0x10)
    elif sys.stderr is not None:
        print(text, file=sys.stderr)


def _mac_quit_properly(window: Any, finish: Any) -> None:
    """Two ways the Mac app wouldn't quit cleanly on its own."""
    import AppKit
    from PyObjCTools import AppHelper

    # Cmd+Q ends the process without ever returning from webview.start(), so clean up from here.
    AppKit.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
        AppKit.NSApplicationWillTerminateNotification, None, None, lambda _note: finish())

    # When the app closes its own window (restarting), AppKit only notices it was told to stop once
    # another event arrives, which may be never. Send one.
    def nudge() -> None:
        event = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            AppKit.NSEventTypeApplicationDefined, (0, 0), 0, 0, 0, None, 0, 0, 0)
        AppKit.NSApplication.sharedApplication().postEvent_atStart_(event, True)

    def closed() -> None:
        AppHelper.callAfter(nudge)
    window.events.closed += closed


def _data_path(override: str | None) -> str:
    from .config import user_data_dir
    return os.path.abspath(override or os.path.join(user_data_dir(), "desktop"))


def _self_test(desktop: Desktop, app: Any, ui_started: threading.Event, result: dict[str, Any],
               started: float) -> None:
    """Packaging check: the real window must load the page, run its scripts and find yt-dlp."""
    try:
        if not ui_started.wait(60):
            raise RuntimeError("the UI never started")
        result["ready_seconds"] = round(time.monotonic() - started, 2)
        tools = app.extensions["ytdlui"].ytdlp
        if not tools.version():
            raise RuntimeError("yt-dlp doesn't run")
        result.update(ok=True, ytdlp=tools.version(), kind=tools.tools.ytdlp_kind)
    except Exception as exc:
        result.update(ok=False, error=str(exc))
    time.sleep(float(os.environ.get("YTDLUI_SELF_TEST_HOLD") or 0))     # time to measure memory
    if IS_MAC and os.environ.get("YTDLUI_SELF_TEST_CMDQ"):
        import AppKit
        from PyObjCTools import AppHelper
        AppHelper.callAfter(AppKit.NSApplication.sharedApplication().terminate_, None)
    else:
        desktop.window.destroy()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--run-ytdlp"]:        # before the heavy imports: this runs for every download
        from .cli import _run_ytdlp, make_output_safe
        make_output_safe()
        return _run_ytdlp(argv[1:])

    import argparse
    p = argparse.ArgumentParser(prog="ytdl-ui-desktop")
    p.add_argument("--data-dir")
    p.add_argument("--self-test", metavar="RESULT.json", help=argparse.SUPPRESS)
    p.add_argument("--relaunched", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    started = time.monotonic()

    data_path = _data_path(args.data_dir)
    os.makedirs(data_path, exist_ok=True)
    _setup_logging(data_path)
    if args.self_test:      # if anything hangs from here until the process is gone, say where
        import faulthandler
        global _hang_log
        _hang_log = open(os.path.join(data_path, "hang.log"), "w", encoding="utf-8")
        faulthandler.dump_traceback_later(60, exit=False, file=_hang_log)
        log.info("Self-test starting")
    instance = Instance(data_path)
    if not instance.acquire(wait=30 if args.relaunched else 0):
        if instance.show_other():
            return 0
        _message("YTDL-UI is already running.")
        return 1
    try:
        return _run(args, data_path, instance, started)
    except Exception as exc:
        log.exception("Startup failed")
        _message(f"YTDL-UI couldn't start: {exc}\n\nDetails are in {os.path.join(data_path, 'app.log')}",
                 dialog=not args.self_test)
        return 1
    finally:
        instance.release()


def _run(args: Any, data_path: str, instance: Instance, started: float) -> int:
    if IS_MAC:      # apps started from Finder don't get Homebrew's folders, where ffmpeg usually is
        os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin"])

    import webview
    if IS_WINDOWS:
        import sysconfig
        if sysconfig.get_platform() == "win-arm64":
            from . import netfx_arm64
            try:
                netfx_arm64.use()
            except netfx_arm64.NotAvailable:
                log.exception("No native .NET")
                _message("The ARM version of YTDL-UI needs Windows 11 22H2 or newer.\n\n"
                         "On this PC, use the Windows x64 version instead.", dialog=not args.self_test)
                return 1
        from webview.platforms import winforms
        if winforms.renderer != "edgechromium":     # the fallback is Internet Explorer, which can't run the UI
            _message("YTDL-UI needs Microsoft Edge WebView2, which this PC doesn't have.\n\n"
                     f"Install the Evergreen runtime from {WEBVIEW2_URL} and start YTDL-UI again.",
                     dialog=not args.self_test)
            return 1

    from waitress.server import create_server
    from .config import load_settings
    from .web import create_app

    # "" = no config.ini: one lying next to the executable belongs to the server edition.
    settings = load_settings("", {**OVERRIDES, "data_dir": data_path}, environ={})
    desktop = Desktop()
    app = create_app(settings, start_background=not args.self_test, desktop=desktop)
    svc = app.extensions["ytdlui"]

    ui_started = threading.Event()
    if args.self_test:
        @app.after_request
        def watch(resp: Any) -> Any:
            from flask import request
            if request.path == "/api/config" and resp.status_code == 200:   # the UI's scripts ask for this
                ui_started.set()
            return resp

    sock = _listen()
    port = sock.getsockname()[1]
    server = create_server(app, sockets=[sock], threads=settings.threads, ident="YTDL-UI",
                           connection_limit=50, channel_timeout=300)
    threading.Thread(target=server.run, name="http", daemon=True).start()
    instance.publish(port, desktop.token)

    window = webview.create_window("YTDL-UI", f"http://127.0.0.1:{port}/desktop/open?token={desktop.token}",
                                   width=1080, height=780, min_size=(380, 480), background_color="#0E1415",
                                   text_select=True)
    desktop.window = window

    def closing() -> None:
        window.confirm_close = not desktop.relaunch and not args.self_test and not svc.jobs.idle()
    window.events.closing += closing

    result: dict[str, Any] = {}
    finished = threading.Event()

    def finish() -> None:
        if finished.is_set():
            return
        finished.set()
        svc.stop.set()
        svc.jobs.shutdown()
        if args.self_test:
            with open(args.self_test, "w", encoding="utf-8") as fh:
                json.dump(result, fh)
        log.info("Quit")

    if IS_MAC:
        _mac_quit_properly(window, finish)
    webview.start(_self_test if args.self_test else None,
                  (desktop, app, ui_started, result, started) if args.self_test else None,
                  localization={"global.quitConfirmation": "Downloads are still running. Quit anyway?"},
                  private_mode=False, storage_path=os.path.join(data_path, "webview"),
                  gui="edgechromium" if IS_WINDOWS else None if IS_MAC else "gtk")

    finish()
    if args.self_test:
        return 0 if result.get("ok") else 1
    if desktop.relaunch:
        instance.release()
        cmd = [sys.executable] if FROZEN else [sys.executable, "-m", "ytdlui.desktop"]
        if args.data_dir:
            cmd += ["--data-dir", args.data_dir]
        # Without this, PyInstaller would reuse this process's unpacked files, which are about to go.
        subprocess.Popen(cmd + ["--relaunched"], close_fds=True,
                         env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    return 0


def run() -> None:
    """main(), then end the process.

    If the window closes just as its page finishes loading, pywebview leaves a thread waiting for an
    answer that never comes, and a normal exit would wait for that thread forever. main() has already
    stopped downloads and released the lock by now, so nothing is lost by not waiting.
    """
    if sys.argv[1:2] == ["--run-ytdlp"]:
        sys.exit(main())
    code = main()
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        if stream:      # None in windowed builds
            stream.flush()
    os._exit(code)


if __name__ == "__main__":
    run()
