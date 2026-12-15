# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Windows (single Nexus.exe), macOS (Nexus.app) and Linux
# (dist/Nexus/ folder). Used by build.bat and build.sh.
import json
import os
import subprocess
import sys
from datetime import datetime

is_win = sys.platform == "win32"
is_mac = sys.platform == "darwin"


def _git(*args):
    try:
        r = subprocess.run(["git", *args], cwd=SPECPATH, capture_output=True, text=True, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


# Which commit this build is, and where its source folder is: Help > Check for updates
# compares it with the main branch on GitHub, and updates by running update.bat / update.sh there.
# Release builds (NEXUS_RELEASE=v1.2.3, set by .github/workflows/release.yml) record the version
# and repository instead: they check GitHub Releases, as there's no source folder on the user's PC.
release = os.environ.get("NEXUS_RELEASE", "").strip()
os.makedirs("build", exist_ok=True)
build_info = os.path.join("build", "build_info.json")
info = {"commit": _git("rev-parse", "HEAD"), "built": datetime.now().isoformat(timespec="seconds")}
if release:
    info.update(release=release, repo=os.environ.get("GITHUB_REPOSITORY") or "zallen971/Nexus")
else:
    info["repo_dir"] = os.path.abspath(SPECPATH)
with open(build_info, "w", encoding="utf-8") as f:
    json.dump(info, f)
version = release.lstrip("v") if release else "1.0.0"

binaries = []
hiddenimports = []
if is_win:
    hiddenimports += ["PySide6.QtAxContainer", "serial.tools.list_ports_windows"]
    icon = ["icon.ico"]
else:
    # the RDP tab helper, if build_native.sh built it (PyInstaller also copies the FreeRDP
    # libraries it links to, so the installed app doesn't depend on Homebrew / distro packages)
    native = os.path.join("remotevault", "native", "librvrdp.dylib" if is_mac else "librvrdp.so")
    if os.path.exists(native):
        binaries.append((native, os.path.join("remotevault", "native")))
    hiddenimports += ["serial.tools.list_ports_posix",
                      "serial.tools.list_ports_osx" if is_mac else "serial.tools.list_ports_linux"]
    icon = ["icon.icns"] if is_mac else None

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=[(os.path.join("remotevault", "assets", "app_icon.png"), os.path.join("remotevault", "assets")),
           (build_info, "remotevault")],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

common = dict(
    name="Nexus",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX-packed executables are a common antivirus false positive
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)

if is_win:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], runtime_tmpdir=None, upx_exclude=[], **common)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **common)
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, upx_exclude=[], name="Nexus")
    if is_mac:
        app = BUNDLE(
            coll,
            name="Nexus.app",
            icon="icon.icns",
            bundle_identifier="com.nexus.app",
            info_plist={
                "CFBundleName": "Nexus",
                "CFBundleDisplayName": "Nexus",
                "CFBundleShortVersionString": version,
                "NSHighResolutionCapable": True,
                "LSMinimumSystemVersion": "12.0",
                "NSHumanReadableCopyright": "",
            },
        )
