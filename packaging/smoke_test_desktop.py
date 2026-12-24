"""Smoke-test a built desktop app: bundled yt-dlp, then the real window loading the real UI.

    python packaging/smoke_test_desktop.py dist/ytdl-ui-desktop-windows-x64.exe
    python packaging/smoke_test_desktop.py dist/ytdl-ui-desktop-macos-arm64.zip
"""

import http.cookiejar
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request


VIDEO = "https://media.w3.org/2010/05/sintel/trailer.mp4"      # small, public, openly licensed


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def memory_mb(pid: int) -> str:
    """Memory of the app and its web view processes (private to them, so nothing is counted twice)."""
    try:
        import psutil
    except ImportError:
        return "unknown (psutil isn't installed)"
    root = psutil.Process(pid)
    total, parts = 0.0, []
    for p in [root, *root.children(recursive=True)]:
        try:
            mb = p.memory_full_info().uss / 1e6
            parts.append(f"{p.name()} {mb:.0f}")
            total += mb
        except psutil.Error:
            pass
    if not parts:       # macOS doesn't let us look, and its web view runs outside our process tree
        return "unknown (not allowed to measure it here)"
    return f"{total:.0f} MB ({', '.join(parts)})"


def real_use(exe: str, work: str) -> None:
    """Start the app normally, then download a real video into the Downloads folder."""
    data = os.path.join(work, "real")
    info = os.path.join(data, "app.json")
    proc = subprocess.Popen([exe, "--data-dir", data])
    saved = None
    try:
        for _ in range(240):
            if os.path.exists(info):
                break
            time.sleep(0.25)
        with open(info, encoding="utf-8") as fh:
            app = json.load(fh)
        base = f"http://127.0.0.1:{app['port']}"
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        opener.open(f"{base}/desktop/open?token={app['token']}", timeout=30).read()

        def call(route: str, body: dict | None = None) -> dict:
            req = urllib.request.Request(base + route, method="GET" if body is None else "POST",
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            with opener.open(req, timeout=60) as r:
                return json.load(r)

        time.sleep(15)
        print("idle memory:", memory_mb(proc.pid))
        for _ in range(90):                     # Windows and Linux fetch ffmpeg on first start
            if call("/api/config")["ffmpeg_ok"]:
                break
            if sys.platform == "darwin":
                print("no ffmpeg on this Mac: skipping the real download")
                return
            time.sleep(1)
        job = call("/api/jobs", {"url": VIDEO, "format": "mp4"})
        for _ in range(120):
            job = call(f"/api/jobs/{job['id']}")
            if job["status"] not in ("queued", "running"):
                break
            time.sleep(1)
        assert job["status"] == "done", job
        from ytdlui.desktop import downloads_dir
        saved = os.path.join(downloads_dir(), call(f"/api/desktop/save/{job['id']}", {})["name"])
        size = os.path.getsize(saved)
        assert size > 1_000_000, f"{saved} is only {size} bytes"
        print(f"real download: {saved} ({size / 1e6:.1f} MB)")
    finally:
        if saved and os.path.exists(saved):
            os.remove(saved)
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            proc.terminate()
        proc.wait(timeout=30)


def check_native(exe: str) -> None:
    """A Windows .exe must be built for the CPU in its name, not run under emulation."""
    with open(exe, "rb") as fh:
        head = fh.read(4096)
    pe = int.from_bytes(head[0x3C:0x40], "little")
    cpu = {0x8664: "x64", 0xAA64: "arm64"}.get(int.from_bytes(head[pe + 4:pe + 6], "little"))
    print("built for:", cpu)
    assert f"-{cpu}." in os.path.basename(exe), f"{os.path.basename(exe)} is built for {cpu}"


def main(path: str) -> int:
    path = os.path.abspath(path)
    if path.endswith(".exe"):
        check_native(path)
    size = os.path.getsize(path) / 1e6
    work = tempfile.mkdtemp(prefix="ytdlui-desktop-smoke-")
    try:
        if path.endswith(".zip"):
            subprocess.check_call(["ditto", "-x", "-k", path, work])
            exe = os.path.join(work, "YTDL-UI.app", "Contents", "MacOS", "YTDL-UI")
        else:
            exe = shutil.copy2(path, work)
            os.chmod(exe, 0o755)

        yt = subprocess.run([exe, "--run-ytdlp", "--version"], capture_output=True, text=True, timeout=120)
        print("bundled yt-dlp:", yt.stdout.strip(), yt.stderr.strip())
        assert yt.returncode == 0 and yt.stdout.strip()[:4].isdigit(), "bundled yt-dlp failed"

        data, result = os.path.join(work, "data"), os.path.join(work, "result.json")
        try:
            code = subprocess.run([exe, "--data-dir", data, "--self-test", result], timeout=120).returncode
        except subprocess.TimeoutExpired:
            code = "none, it hung"
        log = os.path.join(data, "app.log")
        if os.path.exists(log):
            with open(log, encoding="utf-8") as fh:
                print(fh.read())
        assert os.path.exists(result), f"no result (exit code: {code})"
        with open(result, encoding="utf-8") as fh:
            res = json.load(fh)
        print(f"{size:.1f} MB", res)
        assert code == 0 and res["ok"], "self-test failed"
        # Several times, as hangs can be intermittent. Times include unpacking and quitting.
        for n in range(2, 12):
            cmd_q = sys.platform == "darwin" and n % 2 == 0
            os.remove(result)
            t = time.monotonic()
            proc = subprocess.Popen([exe, "--data-dir", data, "--self-test", result],
                                    env={**os.environ, **({"YTDLUI_SELF_TEST_CMDQ": "1"} if cmd_q else {})})
            try:
                code = proc.wait(timeout=75)
            except subprocess.TimeoutExpired:
                code = "none, it hung"
                if sys.platform == "darwin":        # what every thread is doing, native code included
                    out = subprocess.run(["sample", str(proc.pid), "2", "-mayDie"], capture_output=True, text=True)
                    print("--- sample\n" + out.stdout[:14000], out.stderr[-500:], flush=True)
                proc.kill()
            took = time.monotonic() - t
            if code != 0 or not os.path.exists(result):
                for name in ("app.log", "hang.log"):
                    with open(os.path.join(data, name), encoding="utf-8") as fh:
                        print(f"--- {name}\n{fh.read()[-6000:]}")
                raise AssertionError(f"launch {n} failed (exit code {code}, Cmd+Q: {cmd_q})")
            with open(result, encoding="utf-8") as fh:
                res = json.load(fh)
            assert res["ok"], res
            print(f"launch {n}: {took:.1f}s start to quit, UI ready in {res['ready_seconds']} s"
                  + (" (quit with Cmd+Q)" if cmd_q else ""))
        real_use(exe, work)
        print("desktop smoke test passed")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
