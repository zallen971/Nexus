"""Small helpers so the same code runs well on Windows, macOS and Linux."""
from __future__ import annotations

import os
import sys
from datetime import datetime

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = not IS_WINDOWS and not IS_MAC
IS_FROZEN = bool(getattr(sys, "frozen", False))  # running from a PyInstaller build


def app_data_dir() -> str:
    """Where the vault, its backup and the RDP log live.

    Windows: %APPDATA%\\Nexus
    macOS:   ~/Library/Application Support/Nexus
    Linux:   $XDG_CONFIG_HOME/Nexus (usually ~/.config/Nexus)

    The app was called RemoteVault before. If a vault is still in an older RemoteVault
    folder (and there isn't one in the Nexus folder), that folder keeps being used, so
    an existing vault opens as before.
    """
    home = os.path.expanduser("~")
    if IS_WINDOWS:
        base = os.environ.get("APPDATA") or home
    elif IS_MAC:
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    path = os.path.join(base, "Nexus")
    if os.path.isfile(os.path.join(path, "vault.rvault")):
        return path
    legacy = [os.path.join(base, "RemoteVault")]
    if IS_MAC:
        # earlier macOS builds kept the vault under ~/.config
        legacy.append(os.path.join(home, ".config", "RemoteVault"))
    for old in legacy:
        if os.path.isfile(os.path.join(old, "vault.rvault")):
            return old
    return path


def make_private_dir(path: str) -> None:
    """Create a folder only you can open (macOS / Linux: mode 700). Nexus's own data folder
    is also tightened if it already exists; a folder you chose yourself (--vault, maybe a
    synced folder) is left as it is. Windows already keeps %APPDATA% per user."""
    path = os.path.abspath(path)
    if IS_WINDOWS:
        os.makedirs(path, exist_ok=True)
        return
    if not os.path.isdir(path):
        os.makedirs(path, mode=0o700, exist_ok=True)
        os.chmod(path, 0o700)  # makedirs' mode is reduced by the umask; be sure
    elif path == os.path.abspath(app_data_dir()):
        try:
            if os.stat(path).st_mode & 0o077:
                os.chmod(path, 0o700)
        except OSError:
            pass


def open_private(path: str, mode: str = "a"):
    """open() for a file only you can read (mode 600 on macOS / Linux), even if it already existed."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if "a" in mode else os.O_TRUNC)
    fd = os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)
    if not IS_WINDOWS:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
    return os.fdopen(fd, mode, encoding=None if "b" in mode else "utf-8")


# ------------------------------------------------------------------------ fonts
def default_mono_font() -> str:
    if IS_WINDOWS:
        return "Cascadia Mono"
    if IS_MAC:
        return "Menlo"
    return "DejaVu Sans Mono"


# Tried in order when the chosen font isn't installed (e.g. a vault copied between OSes)
MONO_FALLBACKS = ["Cascadia Mono", "Consolas", "Menlo", "SF Mono", "Monaco",
                  "DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono", "Courier New"]

if IS_WINDOWS:
    UI_FONT_FAMILIES = ["Segoe UI Variable Text", "Segoe UI", "Inter", "Arial"]
elif IS_MAC:
    UI_FONT_FAMILIES = [".AppleSystemUIFont", "SF Pro Text", "Helvetica Neue", "Inter", "Arial"]
else:
    UI_FONT_FAMILIES = ["Inter", "Noto Sans", "Cantarell", "Ubuntu", "DejaVu Sans", "Liberation Sans", "Arial"]


# -------------------------------------------------------------------- shortcuts
def mod_name() -> str:
    """Label of the key that app shortcuts use ('Ctrl' on Windows/Linux, 'Cmd' on a Mac)."""
    return "Cmd" if IS_MAC else "Ctrl"


def shortcut_label(seq: str) -> str:
    """Turn 'Ctrl+Shift+N' into the right label for this OS (Qt maps Ctrl to Cmd on macOS)."""
    return seq.replace("Ctrl", mod_name())


# ----------------------------------------------------------------------- serial
def serial_port_word() -> str:
    return "COM port" if IS_WINDOWS else "serial port"


def serial_port_example() -> str:
    if IS_WINDOWS:
        return "COM3"
    if IS_MAC:
        return "/dev/cu.usbserial-1420"
    return "/dev/ttyUSB0"


# ------------------------------------------------------------------------- misc
def open_file(path: str) -> None:
    """Open a file in the system's default app (Notepad / TextEdit / etc.)."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def rdp_log_path() -> str:
    return os.path.join(app_data_dir(), "rdp-debug.log")


def rdp_log(msg: str) -> None:
    """Append a line to the RDP diagnostics log (no passwords are ever written)."""
    try:
        p = rdp_log_path()
        make_private_dir(os.path.dirname(p))
        if os.path.exists(p) and os.path.getsize(p) > 512_000:
            os.replace(p, p + ".old")
        with open_private(p, "a") as f:  # host names and users: not for other accounts
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except OSError:
        pass


def child_environment() -> dict[str, str]:
    """Environment for programs we start (shells, FreeRDP): the user's own, without the
    library-path variables a PyInstaller build sets for itself."""
    env = dict(os.environ)
    if IS_FROZEN:
        for var in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH"):
            orig = env.pop(var + "_ORIG", None)
            if orig is not None:
                env[var] = orig
            else:
                env.pop(var, None)
        for k in [k for k in env if k.startswith("_PYI_") or k == "_MEIPASS2"]:
            env.pop(k, None)
    return env


def foreground_input_idle_seconds() -> float | None:
    """Windows only: seconds since the last keyboard or mouse input, if a window of this
    process is in front. Input to the Remote Desktop control (RDP tabs) never reaches Qt,
    so auto-lock checks this too. None elsewhere, or when another app is in front."""
    if not IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != os.getpid():
            return None
        info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        kernel32.GetTickCount.restype = wintypes.DWORD
        return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0
    except Exception:  # noqa: BLE001
        return None
