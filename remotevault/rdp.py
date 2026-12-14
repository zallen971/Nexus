"""Launching RDP in a separate window.

Windows: the built-in Remote Desktop client (mstsc.exe). The saved password is handed to it through Windows Credential Manager
(target "TERMSRV/<host>") using the CredWrite API directly - never on a command
line or in the .rdp file. The credential is session-scoped and is deleted again
when the mstsc process exits. If you already had a saved credential for that
target (e.g. from `cmdkey /generic:TERMSRV/host`), it is backed up first and put
back afterwards instead of being deleted.
"""
from __future__ import annotations

import os
import re
import subprocess
import shutil
import tempfile
import threading

from .platform_utils import IS_MAC, IS_WINDOWS, child_environment, rdp_log

MAC_RDP_APPS = ("Windows App", "Microsoft Remote Desktop")
TEMP_COMMENT = "Temporary - Nexus"
# also recognise entries left by builds from before the app was renamed from RemoteVault
TEMP_COMMENTS = {TEMP_COMMENT, "Temporary - RemoteVault"}
_active: dict[str, int] = {}               # target -> number of open mstsc windows using it
_backups: dict[str, dict | None] = {}      # target -> the user's own credential we replaced
_lock = threading.Lock()

DEFAULT_RDP_OPTIONS = {
    "open_in": "tab",            # tab (embedded in Nexus) | window (mstsc)
    "screen_mode": "windowed",   # windowed | fullscreen
    "width": 1600,
    "height": 900,
    "multimon": False,
    "redirect_clipboard": True,
    "redirect_drives": False,
    "redirect_printers": False,
    "admin_session": False,
    "smart_sizing": True,
    "legacy_security": False,    # macOS/Linux: also allow standard RDP security (old servers)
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
            _backups[target] = None if (existing is None or existing["comment"] in TEMP_COMMENTS) else existing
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
               domain: str = "", options: dict | None = None, on_exit=None):
    """Open the host in a separate window with whatever this OS has.

    Returns the Popen object of the client, or the name of the app (a str) when the
    password could not be handed over and the user will have to type it.
    """
    if IS_WINDOWS:
        return launch_rdp_mstsc(host, port, username, password, domain, options, on_exit)
    if freerdp_client():
        return launch_rdp_freerdp(host, port, username, password, domain, options, on_exit)
    if IS_MAC:
        return launch_rdp_mac(host, port, username, domain, options)
    raise RuntimeError("No RDP client found. Install FreeRDP (for example: sudo apt install "
                       "freerdp3-x11, or sudo dnf install freerdp) and try again.")


def launch_rdp_mstsc(host: str, port: int, username: str = "", password: str = "",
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


# ------------------------------------------------------------ FreeRDP (macOS, Linux)
def freerdp_client() -> tuple[str, str] | None:
    """(path, flavour) of the FreeRDP client to use, or None. flavour is "sdl" or "x11".

    macOS: sdl-freerdp draws with native windows; xfreerdp needs XQuartz, so it comes last.
    Linux: xfreerdp is the mature one (works on Wayland through XWayland); sdl-freerdp is next.
    NEXUS_FREERDP=/path/to/client overrides the search (REMOTEVAULT_FREERDP still works too).
    """
    override = os.environ.get("NEXUS_FREERDP") or os.environ.get("REMOTEVAULT_FREERDP")
    if override and os.path.isfile(override):
        return override, ("x11" if "xfreerdp" in os.path.basename(override) else "sdl")
    names = (["sdl-freerdp3", "sdl-freerdp", "xfreerdp3", "xfreerdp"] if IS_MAC
             else ["xfreerdp3", "xfreerdp", "sdl-freerdp3", "sdl-freerdp"])
    extra = [d for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin") if os.path.isdir(d)]
    path_env = os.pathsep.join([os.environ.get("PATH", "")] + extra)
    for name in names:
        exe = shutil.which(name, path=path_env)
        if not exe:
            continue
        if "xfreerdp" in name and not os.environ.get("DISPLAY"):
            continue  # X11 client without an X server (no XQuartz / no XWayland)
        return exe, ("x11" if "xfreerdp" in name else "sdl")
    return None


_freerdp_majors: dict[str, int | None] = {}


def freerdp_major_version(exe: str) -> int | None:
    """FreeRDP major version of a client (2 or 3), from its /version output; None if unknown."""
    if exe not in _freerdp_majors:
        major = None
        try:
            r = subprocess.run([exe, "/version"], capture_output=True, text=True, timeout=10,
                               env=child_environment())
            m = re.search(r"FreeRDP version (\d+)\.", (r.stdout or "") + (r.stderr or ""))
            major = int(m.group(1)) if m else None
        except (OSError, subprocess.SubprocessError):
            pass
        _freerdp_majors[exe] = major
    return _freerdp_majors[exe]


def freerdp_security_args(exe: str, opts: dict) -> list[str]:
    """Turn off standard RDP security, which never checks the server's certificate (so
    someone in the middle could capture the password), unless the host allows legacy mode."""
    if (opts or {}).get("legacy_security"):
        return []
    major = freerdp_major_version(exe)
    if major is not None and major >= 3:
        return ["/sec:rdp:off"]   # leaves TLS and NLA on
    if major == 2:
        return ["-sec-rdp"]
    return []  # unknown client version: don't risk an option it rejects


def build_freerdp_args(host: str, port: int, username: str, domain: str, opts: dict,
                       with_password: bool) -> list[str]:
    """Command-line options for xfreerdp / sdl-freerdp (the FreeRDP clients share them)."""
    o = dict(DEFAULT_RDP_OPTIONS, **(opts or {}))
    args = [f"/v:{host}:{int(port)}", "/cert:tofu", "+auto-reconnect", f"/t:{host}"]
    if username:
        args.append(f"/u:{username}")
    if domain:
        args.append(f"/d:{domain}")
    if with_password:
        args.append("/from-stdin")  # the password is written to the client's stdin, never argv
    if o["screen_mode"] == "fullscreen":
        args.append("/f")
        if o["multimon"]:
            args.append("/multimon")
    else:
        args.append(f"/size:{int(o['width'])}x{int(o['height'])}")
    args.append("/smart-sizing" if o["smart_sizing"] else "/dynamic-resolution")
    args.append("+clipboard" if o["redirect_clipboard"] else "-clipboard")
    if o["redirect_drives"]:
        args.append(f"/drive:home,{os.path.expanduser('~')}")
    if o["redirect_printers"]:
        args.append("/printer")
    if o["admin_session"]:
        args.append("/admin")
    return args


def launch_rdp_freerdp(host: str, port: int, username: str = "", password: str = "",
                       domain: str = "", options: dict | None = None,
                       on_exit=None) -> subprocess.Popen:
    """Open the host in a separate FreeRDP window.

    With /from-stdin the client reads the password from its stdin (an empty line for the
    domain first, for xfreerdp, if none is given), so the password is never on the command
    line. Unknown server certificates are trusted on first use and remembered by FreeRDP
    (~/.config/freerdp/known_hosts2); a changed certificate makes the connection fail.
    """
    client = freerdp_client()
    if not client:
        raise RuntimeError("FreeRDP isn't installed (brew install freerdp on a Mac; "
                           "freerdp3-x11 / freerdp from your Linux distribution).")
    exe, flavour = client
    if "\\" in username and not domain:
        domain, username = username.split("\\", 1)
    args = build_freerdp_args(host, port, username, domain, options or {}, bool(password))
    args += freerdp_security_args(exe, options or {})
    proc = subprocess.Popen([exe] + args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, env=child_environment(),
                            start_new_session=True)
    rdp_log(f"[{host}] separate window via {os.path.basename(exe)}")
    if password:
        lines = []
        if flavour == "x11":
            # xfreerdp asks for whatever /u and /d didn't give, in this order, one line each
            if not username:
                lines.append("")
            if not domain and "@" not in username:
                lines.append("")
        lines.append(password)
        try:
            proc.stdin.write(("\n".join(lines) + "\n").encode("utf-8"))
            proc.stdin.flush()
        except (OSError, ValueError):
            pass
    try:
        proc.stdin.close()
    except OSError:
        pass

    def waiter():
        # keep the client's last error lines for the RDP log; FreeRDP never prints passwords
        tail: list[str] = []
        try:
            for raw in proc.stderr:
                line = raw.decode("utf-8", errors="replace").rstrip()
                if "[ERROR]" in line or "[WARN]" in line:
                    tail = (tail + [line])[-8:]
        except (OSError, ValueError):
            pass
        code = proc.wait()
        rdp_log(f"[{host}] {os.path.basename(exe)} exited with code {code}" +
                ("".join("\n    " + t for t in tail) if code and tail else ""))
        if on_exit:
            on_exit()

    threading.Thread(target=waiter, name=f"rdp-wait-{host}", daemon=True).start()
    return proc


# --------------------------------------------------------------- Windows App (macOS)
def launch_rdp_mac(host: str, port: int, username: str = "", domain: str = "",
                   options: dict | None = None) -> str:
    """Open the connection in Microsoft's Windows App (formerly Microsoft Remote Desktop).

    The Mac client doesn't take a password from another app, so only the server, username
    and display options go in the .rdp file; the caller can offer the password on the
    clipboard. The temporary .rdp file (no secrets) is deleted after a couple of minutes.
    Returns the name of the app that opened.
    """
    full_user = f"{domain}\\{username}" if domain and username and "\\" not in username \
        and "@" not in username else username
    fd, rdp_path = tempfile.mkstemp(prefix="rv-", suffix=".rdp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(build_rdp_file(host, port, full_user, options or {}))
    for app in MAC_RDP_APPS:
        r = subprocess.run(["open", "-a", app, rdp_path], capture_output=True)
        if r.returncode == 0:
            t = threading.Timer(120, lambda: os.path.exists(rdp_path) and os.remove(rdp_path))
            t.daemon = True  # never keep the app running just to tidy up
            t.start()
            return app
    os.remove(rdp_path)
    raise RuntimeError("No RDP client found. Install FreeRDP (brew install freerdp) or Microsoft's "
                       "Windows App (free on the Mac App Store), then try again.")
