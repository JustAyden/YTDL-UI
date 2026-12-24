"""Smoke-test a built desktop app: bundled yt-dlp, then the real window loading the real UI.

    python packaging/smoke_test_desktop.py dist/ytdl-ui-desktop-windows-x64.exe
    python packaging/smoke_test_desktop.py dist/ytdl-ui-desktop-macos-arm64.zip
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile


def main(path: str) -> int:
    path = os.path.abspath(path)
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
        print("desktop smoke test passed")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
