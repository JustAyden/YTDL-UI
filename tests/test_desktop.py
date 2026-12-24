import json
import os
import time

import pytest

from ytdlui import updater
from ytdlui.config import load_settings
from ytdlui.desktop import HIDDEN_SETTINGS, OVERRIDES, Desktop, Instance, unique_path
from ytdlui.updater import AppUpdater, release_asset_name
from conftest import FAKE


@pytest.fixture
def desk(tmp_path):
    return Desktop(save_dir=str(tmp_path / "Downloads"))


@pytest.fixture
def dapp(tmp_path, desk, monkeypatch):
    import sys
    import ytdlui.security as sec
    from ytdlui.web import create_app
    monkeypatch.setattr(sec, "resolve_host", lambda host, port: ["93.184.216.34"])
    s = load_settings("", {**OVERRIDES, "data_dir": str(tmp_path / "data"), "min_free_space_mb": 0}, environ={})
    app = create_app(s, start_background=False, desktop=desk)
    svc = app.extensions["ytdlui"]
    svc.ytdlp.tools.ytdlp_cmd = [sys.executable, FAKE]
    svc.ytdlp._version = None
    return app


@pytest.fixture
def win(dapp, desk):
    c = dapp.test_client()
    assert c.get(f"/desktop/open?token={desk.token}").status_code == 302
    return c


def test_only_the_window_gets_in(dapp, desk):
    c = dapp.test_client()
    for path in ("/", "/api/config", "/api/health", "/api/admin/status", "/static/js/app.js", "/privacy"):
        assert c.get(path).status_code == 403, path
    assert c.post("/api/jobs", json={"url": "https://example.com"}).status_code == 403
    assert c.get("/desktop/open?token=wrong").status_code == 403
    assert c.get("/desktop/open").status_code == 403
    assert c.post("/desktop/show").status_code == 403
    assert c.get("/").status_code == 403                    # failed attempts leave no session behind


def test_window_is_admin_without_login(win):
    cfg = win.get("/api/config").get_json()
    assert cfg["desktop"] and cfg["auth"]["admin"] and cfg["auth"]["admin_enabled"]
    assert cfg["processing"]["mode"] == "server"
    assert win.get("/api/admin/status").get_json()["security"] is None
    names = {s["name"] for s in win.get("/api/admin/settings").get_json()["settings"]}
    assert "ytdlp_auto_update" in names and not names & HIDDEN_SETTINGS
    assert win.post("/api/admin/settings", json={"changes": {"password": "x"}}).status_code == 400
    assert win.post("/api/admin/settings", json={"changes": {"max_playlist_items": 5}}).status_code == 200
    assert win.post("/api/admin/login", json={"password": "x"}).status_code == 404


def _download(win, **extra):
    job = win.post("/api/jobs", json={"url": "https://example.com/watch?v=1", "format": "mp4", **extra}).get_json()
    for _ in range(100):
        st = win.get(f"/api/jobs/{job['id']}").get_json()
        if st["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert st["status"] == "done", st
    return job["id"]


def test_save_to_downloads(win, desk):
    job = _download(win)
    first = win.post(f"/api/desktop/save/{job}").get_json()["name"]
    second = win.post(f"/api/desktop/save/{job}").get_json()["name"]
    assert first != second and "(2)" in second              # never overwrites
    assert sorted(os.listdir(desk.save_dir)) == sorted([first, second])
    assert win.post("/api/desktop/save/nope").status_code == 404


def test_save_playlist_gets_a_folder(desk, tmp_path):
    files = []
    for n in ("a.mp3", "b.mp3"):
        (tmp_path / n).write_bytes(n.encode())
        files.append({"path": str(tmp_path / n), "name": n})
    folder = desk.save("../My: List", files)
    assert os.path.dirname(folder) == desk.save_dir
    assert sorted(os.listdir(folder)) == ["a.mp3", "b.mp3"]


def test_unique_path(tmp_path):
    (tmp_path / "x.mp4").touch()
    (tmp_path / "x (2).mp4").touch()
    assert os.path.basename(unique_path(str(tmp_path), "x.mp4")) == "x (3).mp4"


def test_single_instance(tmp_path):
    a, b = Instance(str(tmp_path)), Instance(str(tmp_path))
    assert a.acquire()
    assert not b.acquire()
    a.publish(1, "t")
    with open(a.info_path) as fh:
        assert json.load(fh)["token"] == "t"
    if os.name == "posix":
        assert os.stat(a.info_path).st_mode & 0o077 == 0
    assert not b.show_other()                               # nothing listens on port 1
    a.release()
    assert b.acquire()
    b.release()


def test_ignores_server_config_and_environment(tmp_path, monkeypatch):
    (tmp_path / "config.ini").write_text("[server]\nhost = 0.0.0.0\nport = 1234\n")
    monkeypatch.setenv("YTDLUI_CONFIG", str(tmp_path / "config.ini"))
    s = load_settings("", {**OVERRIDES, "data_dir": str(tmp_path / "d")}, environ={})
    assert s.host == "127.0.0.1" and s.port == 5000 and s.config_path is None
    assert load_settings(None, {}, environ={}).port == 1234


def test_editions_update_from_their_own_file(settings, monkeypatch):
    for system, arch, server, desktop in (
            ("Windows", "AMD64", "ytdl-ui-windows-x64.exe", "ytdl-ui-desktop-windows-x64.exe"),
            ("Darwin", "arm64", "ytdl-ui-macos-arm64", "ytdl-ui-desktop-macos-arm64.zip")):
        monkeypatch.setattr(updater.platform, "system", lambda s=system: s)
        monkeypatch.setattr(updater.platform, "machine", lambda a=arch: a)
        assert release_asset_name() == server and release_asset_name(desktop=True) == desktop
    # still "Darwin": the Mac app links to the release page instead of replacing itself
    settings.allow_web_update = True
    assert AppUpdater(settings).status()["can_apply"]
    assert not AppUpdater(settings, desktop=True).status()["can_apply"]
    assert not AppUpdater(settings, desktop=True).apply()["ok"]


def test_exit_does_not_wait_for_a_stuck_window_thread():
    import subprocess
    import sys
    code = ("import threading\n"
            "from ytdlui import desktop\n"
            "def main():\n"
            "    threading.Thread(target=threading.Event().wait).start()\n"
            "    return 3\n"
            "desktop.main = main\n"
            "desktop.run()\n")
    assert subprocess.run([sys.executable, "-c", code], timeout=20).returncode == 3


def test_x64_app_on_an_arm_pc_stays_x64(monkeypatch):
    monkeypatch.setattr(updater.platform, "system", lambda: "Windows")
    monkeypatch.setattr(updater.platform, "machine", lambda: "ARM64")
    for built_for, name in (("win-amd64", "ytdl-ui-desktop-windows-x64.exe"),
                            ("win-arm64", "ytdl-ui-desktop-windows-arm64.exe")):
        monkeypatch.setattr(updater.sysconfig, "get_platform", lambda p=built_for: p)
        assert release_asset_name(desktop=True) == name
