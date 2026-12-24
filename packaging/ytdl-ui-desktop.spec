# PyInstaller spec for the desktop app: a single file on Windows, a .app on macOS.
# Build with:  python packaging/build.py --desktop
# -*- mode: python ; coding: utf-8 -*-
import os
import sys
import sysconfig

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 (SPECPATH is injected)
NAME = os.environ.get("YTDLUI_EXE_NAME", "ytdl-ui-desktop")
VERSION = os.environ.get("YTDLUI_VERSION", "0.0.0")
WIN, MAC = sys.platform == "win32", sys.platform == "darwin"

datas = [(os.path.join(ROOT, "static"), "static")]
hiddenimports = collect_submodules("ytdlui")
if sysconfig.get_platform() == "win-arm64":
    datas.append((os.path.join(SPECPATH, "ClrHost.dll"), "ytdlui"))  # noqa: F821
    hiddenimports += ["clr_loader.types", "clr_loader.ffi"]
for pkg in ("yt_dlp_ejs", "certifi"):
    try:
        datas += collect_data_files(pkg)
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

# Only the window toolkit this OS uses, and nothing that's just for development.
unused_gui = {"qt", "cef", "mshtml", "android"} | (set() if WIN else {"winforms", "edgechromium", "win32"}) \
    | (set() if MAC else {"cocoa"}) | ({"gtk"} if WIN or MAC else set())
excludes = [f"webview.platforms.{m}" for m in sorted(unused_gui)] + [
    "tkinter", "pytest", "_pytest", "PIL", "IPython", "matplotlib", "numpy", "pip", "setuptools", "wheel",
    "PyInstaller", "pydoc", "pydoc_data", "doctest", "lib2to3", "ensurepip", "idlelib", "test",
    "qtpy", "PyQt5", "PyQt6", "PySide2", "PySide6", "cefpython3", "jnius"]
if WIN:     # pywebview's Windows module imports its own Internet Explorer fallback
    excludes.remove("webview.platforms.mshtml")

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "packaging", "entry_desktop.py")],
    pathex=[ROOT], datas=datas, hiddenimports=hiddenimports, excludes=excludes, noarchive=False)


def wanted(dest):
    d = dest.replace("\\", "/").lower()
    # pywebview ships every platform's libraries together. On Windows keep runtimes/ for all three
    # architectures: it looks each one up at startup and fails if any is missing.
    return "webview/lib/" not in d or (WIN and not d.endswith(".jar"))


a.datas = [x for x in a.datas if wanted(x[0])]
a.binaries = [x for x in a.binaries if wanted(x[0])]
pyz = PYZ(a.pure)  # noqa: F821

if MAC:
    # Unpacked inside the .app, so there's nothing to extract at each start.
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="YTDL-UI", console=False,  # noqa: F821
              upx=False, icon=os.path.join(SPECPATH, "icon.png"))  # noqa: F821
    coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="YTDL-UI")  # noqa: F821
    app = BUNDLE(coll, name="YTDL-UI.app", icon=os.path.join(SPECPATH, "icon.png"),  # noqa: F821
                 bundle_identifier="io.github.justayden.ytdl-ui", version=VERSION,
                 info_plist={"NSHighResolutionCapable": True,
                             "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True}})
else:
    vfile = os.path.join(SPECPATH, "version_info.txt")  # noqa: F821
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name=NAME, console=False, upx=False,  # noqa: F821
              icon=os.path.join(SPECPATH, "icon.ico") if WIN else None,  # noqa: F821
              version=vfile if WIN and os.path.exists(vfile) else None)
