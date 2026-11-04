"""RDP launcher for Windows' built-in Remote Desktop client (mstsc.exe).

The saved password is handed to mstsc through Windows Credential Manager
(target "TERMSRV/<host>") using the CredWrite API directly - never on a command
line or in the .rdp file. The credential is session-scoped and is deleted again
when the mstsc process exits. If you already had a saved credential for that
target (e.g. from `cmdkey /generic:TERMSRV/host`), it is backed up first and put
back afterwards instead of being deleted.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading

IS_WINDOWS = sys.platform == "win32"
TEMP_COMMENT = "Temporary - RemoteVault"
_active: dict[str, int] = {}               # target -> number of open mstsc windows using it
_backups: dict[str, dict | None] = {}      # target -> the user's own credential we replaced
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

    _CredReadW = _advapi.CredReadW
    _CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                           ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
    _CredReadW.restype = wintypes.BOOL
    _CredFree = _advapi.CredFree
    _CredFree.argtypes = [ctypes.c_void_p]
    _CredFree.restype = None

    def _cred_write_raw(target: str, username: str, blob: bytes, persist: int,
                        comment: str | None, alias: str | None = None) -> None:
        buf = ctypes.create_string_buffer(blob, max(len(blob), 1))
        cred = CREDENTIALW()
        cred.Type = CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.UserName = username
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
        cred.Persist = persist
        cred.Comment = comment
        cred.TargetAlias = alias
        try:
            if not _CredWriteW(ctypes.byref(cred), 0):
                raise OSError(ctypes.get_last_error(), "CredWrite failed")
        finally:
            ctypes.memset(buf, 0, len(blob))

    def _cred_write(target: str, username: str, password: str) -> None:
        _cred_write_raw(target, username, password.encode("utf-16-le"), CRED_PERSIST_SESSION, TEMP_COMMENT)

    def _cred_read(target: str) -> dict | None:
        ptr = ctypes.POINTER(CREDENTIALW)()
        if not _CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)):
            return None
        try:
            c = ptr.contents
            return {"user": c.UserName or "", "persist": c.Persist, "comment": c.Comment,
                    "alias": c.TargetAlias,
                    "blob": ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize)
                    if c.CredentialBlobSize else b""}
        finally:
            _CredFree(ptr)

    def _cred_delete(target: str) -> None:
        _CredDeleteW(target, CRED_TYPE_GENERIC, 0)


def _acquire_target(target: str, username: str, password: str) -> None:
    """Store our temporary credential, backing up any credential the user already had."""
    with _lock:
        if _active.get(target, 0) == 0:
            existing = _cred_read(target)
            # a leftover temporary credential of ours (e.g. after a crash) isn't worth keeping
            _backups[target] = None if (existing is None or existing["comment"] == TEMP_COMMENT) else existing
        _cred_write(target, username, password)
        _active[target] = _active.get(target, 0) + 1


def _release_target(target: str) -> None:
    """Remove our temporary credential once nothing uses it, restoring the user's own."""
    with _lock:
        n = _active.get(target, 0) - 1
        if n > 0:
            _active[target] = n
            return
        _active.pop(target, None)
        backup = _backups.pop(target, None)
        if backup:
            try:
                _cred_write_raw(target, backup["user"], backup["blob"], backup["persist"],
                                backup["comment"], backup["alias"])
                return
            except OSError:
                pass
        _cred_delete(target)


def mstsc_path() -> str:
    """Full path to the Remote Desktop client, so a stray mstsc.exe in the current
    folder or on PATH is never run instead."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, "System32", "mstsc.exe")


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
        try:
            for t in targets:
                _acquire_target(t, full_user, password)
                stored.append(t)
        except OSError:
            for t in stored:
                _release_target(t)
            raise

    fd, rdp_path = tempfile.mkstemp(prefix="rv-", suffix=".rdp")
    with os.fdopen(fd, "w", encoding="utf-16") as f:
        f.write(build_rdp_file(host, port, full_user, options or {}))

    try:
        exe = mstsc_path()
        if not os.path.isfile(exe):
            raise FileNotFoundError(f"Remote Desktop client not found at {exe}")
        proc = subprocess.Popen([exe, rdp_path])
    except Exception:
        for t in stored:
            _release_target(t)
        os.remove(rdp_path)
        raise

    def cleanup():
        proc.wait()
        for t in stored:
            _release_target(t)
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
        targets = list(_active)
    for t in targets:
        with _lock:
            _active[t] = 1  # force a full release regardless of open windows
        _release_target(t)
