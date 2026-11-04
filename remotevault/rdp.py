"""RDP launcher for Windows' built-in Remote Desktop client (mstsc.exe).

The saved password is handed to mstsc through Windows Credential Manager
(target "TERMSRV/<host>") using the CredWrite API directly - never on a command
line or in the .rdp file. The credential is session-scoped and is deleted again
when the mstsc process exits.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading

IS_WINDOWS = sys.platform == "win32"
_active_targets: set[str] = set()
_lock = threading.Lock()

DEFAULT_RDP_OPTIONS = {
    "open_in": "tab",            # tab (embedded in RemoteVault) | window (mstsc)
    "screen_mode": "windowed",   # windowed | fullscreen
    "width": 1600,
    "height": 900,
    "multimon": False,
    "redirect_clipboard": True,
    "redirect_drives": False,
    "redirect_printers": False,
    "admin_session": False,
    "smart_sizing": True,
}


# ------------------------------------------------------------- Credential API
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_SESSION = 1

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    _CredWriteW = _advapi.CredWriteW
    _CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
    _CredWriteW.restype = wintypes.BOOL
    _CredDeleteW = _advapi.CredDeleteW
    _CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _CredDeleteW.restype = wintypes.BOOL

    def _cred_write(target: str, username: str, password: str) -> None:
        blob = password.encode("utf-16-le")
        buf = ctypes.create_string_buffer(blob, len(blob))
        cred = CREDENTIALW()
        cred.Type = CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.UserName = username
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
        cred.Persist = CRED_PERSIST_SESSION
        cred.Comment = "Temporary - RemoteVault"
        if not _CredWriteW(ctypes.byref(cred), 0):
            raise OSError(ctypes.get_last_error(), "CredWrite failed")
        ctypes.memset(buf, 0, len(blob))

    def _cred_delete(target: str) -> None:
        _CredDeleteW(target, CRED_TYPE_GENERIC, 0)


# --------------------------------------------------------------- .rdp builder
def build_rdp_file(host: str, port: int, username: str, opts: dict) -> str:
    o = dict(DEFAULT_RDP_OPTIONS, **(opts or {}))
    address = host if int(port) == 3389 else f"{host}:{port}"
    lines = [
        f"full address:s:{address}",
        f"username:s:{username}" if username else None,
        "prompt for credentials:i:0",
        "promptcredentialonce:i:1",
        "enablecredsspsupport:i:1",
        "authentication level:i:2",
        f"screen mode id:i:{2 if o['screen_mode'] == 'fullscreen' else 1}",
        f"use multimon:i:{1 if o['multimon'] else 0}",
        f"redirectclipboard:i:{1 if o['redirect_clipboard'] else 0}",
        f"drivestoredirect:s:{'*' if o['redirect_drives'] else ''}",
        f"redirectprinters:i:{1 if o['redirect_printers'] else 0}",
        f"administrative session:i:{1 if o['admin_session'] else 0}",
        f"smart sizing:i:{1 if o['smart_sizing'] else 0}",
        "autoreconnection enabled:i:1",
        "session bpp:i:32",
    ]
    if o["screen_mode"] != "fullscreen":
        lines += [f"desktopwidth:i:{int(o['width'])}", f"desktopheight:i:{int(o['height'])}"]
    return "\r\n".join(l for l in lines if l) + "\r\n"


def launch_rdp(host: str, port: int, username: str = "", password: str = "",
               domain: str = "", options: dict | None = None,
               on_exit=None) -> subprocess.Popen:
    """Start mstsc for the given host. Returns the Popen object."""
    if not IS_WINDOWS:
        raise RuntimeError("RDP launching uses the Windows Remote Desktop client (mstsc.exe) "
                           "and is only available on Windows.")
    full_user = f"{domain}\\{username}" if domain and username and "\\" not in username \
        and "@" not in username else username

    targets = [f"TERMSRV/{host}"]
    if int(port) != 3389:
        targets.append(f"TERMSRV/{host}:{port}")
    stored = []
    if full_user and password:
        for t in targets:
            _cred_write(t, full_user, password)
            stored.append(t)
        with _lock:
            _active_targets.update(stored)

    fd, rdp_path = tempfile.mkstemp(prefix="rv-", suffix=".rdp")
    with os.fdopen(fd, "w", encoding="utf-16") as f:
        f.write(build_rdp_file(host, port, full_user, options or {}))

    try:
        proc = subprocess.Popen(["mstsc.exe", rdp_path])
    except Exception:
        for t in stored:
            _cred_delete(t)
        os.remove(rdp_path)
        raise

    def cleanup():
        proc.wait()
        for t in stored:
            _cred_delete(t)
        with _lock:
            _active_targets.difference_update(stored)
        try:
            os.remove(rdp_path)
        except OSError:
            pass
        if on_exit:
            on_exit()

    threading.Thread(target=cleanup, name=f"rdp-cleanup-{host}", daemon=True).start()
    return proc


def cleanup_all() -> None:
    """Remove any temporary RDP credentials still in Credential Manager (call on app exit)."""
    if not IS_WINDOWS:
        return
    with _lock:
        for t in list(_active_targets):
            _cred_delete(t)
        _active_targets.clear()
