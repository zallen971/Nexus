"""'Stay signed in on this computer': keep the vault KEY (never the master password)
in the operating system's per-user secret store, so the app can open without asking.

    Windows : DPAPI (CryptProtectData) - encrypted to your Windows account; stored in
              '<vault>.remember' next to the vault.
    macOS   : the login Keychain (via /usr/bin/security).
    Linux   : the desktop keyring / Secret Service (via secret-tool, from libsecret).

On macOS and Linux '<vault>.remember' is only a marker (it holds no secret), so the
app doesn't touch the keychain at startup unless this is switched on.
Anyone who can run programs as you while you're signed in can use the saved key -
that is the trade-off for not typing the master password.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile

from .platform_utils import IS_MAC, IS_WINDOWS

# These identifiers predate the rename to Nexus. They stay the same so a key saved by an
# earlier build is still found (changing them would silently turn "stay signed in" off).
SERVICE = "RemoteVault"
_ENTROPY_PREFIX = b"RemoteVault stay-signed-in v1:"


class RememberError(Exception):
    pass


def marker_path(vault_path: str) -> str:
    return vault_path + ".remember"


def _account(vault_path: str) -> str:
    """Stable id for this vault file (no spaces, so it's safe in keychain commands)."""
    p = os.path.normcase(os.path.abspath(vault_path))
    return hashlib.sha256(p.encode("utf-8")).hexdigest()[:32]


# ----------------------------------------------------------------- Windows
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CryptProtectData = _crypt32.CryptProtectData
    _CryptProtectData.argtypes = [ctypes.POINTER(_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_BLOB),
                                  ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    _CryptProtectData.restype = wintypes.BOOL
    _CryptUnprotectData = _crypt32.CryptUnprotectData
    _CryptUnprotectData.argtypes = [ctypes.POINTER(_BLOB), ctypes.c_void_p, ctypes.POINTER(_BLOB),
                                    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    _CryptUnprotectData.restype = wintypes.BOOL
    _LocalFree = _kernel32.LocalFree
    _LocalFree.argtypes = [ctypes.c_void_p]
    _LocalFree.restype = ctypes.c_void_p
    CRYPTPROTECT_UI_FORBIDDEN = 0x1

    def _blob(data: bytes) -> tuple[_BLOB, object]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _dpapi(protect: bool, data: bytes, entropy: bytes) -> bytes:
        inp, keep1 = _blob(data)
        ent, keep2 = _blob(entropy)
        out = _BLOB()
        fn = _CryptProtectData if protect else _CryptUnprotectData
        desc = "RemoteVault" if protect else None
        ok = fn(ctypes.byref(inp), desc, ctypes.byref(ent), None, None,
                CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
        if not ok:
            raise RememberError(f"Windows couldn't {'protect' if protect else 'read'} the saved key "
                                f"(error {ctypes.get_last_error()}).")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def _entropy(vault_path: str) -> bytes:
    return _ENTROPY_PREFIX + _account(vault_path).encode()


# ------------------------------------------------------------- macOS/Linux
def _security_tool() -> str | None:
    return "/usr/bin/security" if os.path.isfile("/usr/bin/security") else None


def _secret_tool() -> str | None:
    return "/usr/bin/secret-tool" if os.path.isfile("/usr/bin/secret-tool") else shutil.which("secret-tool")


def _run(argv: list[str], stdin: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RememberError(str(e)) from e


# ------------------------------------------------------------------ public
def available() -> bool:
    if IS_WINDOWS:
        return True
    if IS_MAC:
        return _security_tool() is not None
    return _secret_tool() is not None


def unavailable_reason() -> str:
    if available():
        return ""
    if IS_MAC:
        return "the macOS 'security' tool wasn't found"
    return "it needs 'secret-tool' (sudo apt install libsecret-tools) and a desktop keyring"


def store_name() -> str:
    if IS_WINDOWS:
        return "Windows (encrypted to your Windows account)"
    if IS_MAC:
        return "your macOS Keychain"
    return "your desktop keyring"


def is_saved(vault_path: str) -> bool:
    return os.path.isfile(marker_path(vault_path))


def _write_marker(vault_path: str, info: dict) -> None:
    path = marker_path(vault_path)
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".remember-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(dict(info, format="remotevault-remember", version=1), f)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def save(vault_path: str, key: bytes) -> None:
    """Remember the vault key for this OS user. Raises RememberError on failure."""
    if not available():
        raise RememberError(f"Stay signed in isn't available here: {unavailable_reason()}.")
    secret = key.hex()
    if IS_WINDOWS:
        blob = _dpapi(True, secret.encode("ascii"), _entropy(vault_path))
        _write_marker(vault_path, {"backend": "dpapi", "blob": base64.b64encode(blob).decode("ascii")})
    elif IS_MAC:
        acct = _account(vault_path)
        # 'security -i' reads the command from stdin, so the key never appears in the process list
        r = _run([_security_tool(), "-i"],
                 stdin=f"add-generic-password -U -s {SERVICE} -a {acct} -l {SERVICE} -w {secret}\n")
        if r.returncode != 0 or "error" in (r.stderr or "").lower():
            raise RememberError(f"Couldn't save to the Keychain: {(r.stderr or '').strip() or r.returncode}")
        _write_marker(vault_path, {"backend": "keychain", "account": acct})
    else:
        acct = _account(vault_path)
        r = _run([_secret_tool(), "store", "--label", "RemoteVault vault key",
                  "service", SERVICE, "account", acct], stdin=secret)
        if r.returncode != 0:
            raise RememberError("Couldn't save to the desktop keyring: "
                                f"{(r.stderr or '').strip() or 'is a keyring (e.g. GNOME Keyring) running?'}")
        _write_marker(vault_path, {"backend": "secret-service", "account": acct})
    if load(vault_path) != key:  # read it back so we never claim success without it working
        forget(vault_path)
        raise RememberError(f"The key couldn't be read back from {store_name()}.")


def load(vault_path: str) -> bytes | None:
    """The saved key, or None if there isn't one (or it can't be read)."""
    path = marker_path(vault_path)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            info = json.load(f)
        backend = info.get("backend")
        if backend == "dpapi" and IS_WINDOWS:
            secret = _dpapi(False, base64.b64decode(info["blob"]), _entropy(vault_path)).decode("ascii")
        elif backend == "keychain" and IS_MAC and _security_tool():
            r = _run([_security_tool(), "find-generic-password", "-s", SERVICE, "-a", info["account"], "-w"])
            secret = r.stdout.strip() if r.returncode == 0 else ""
        elif backend == "secret-service" and not IS_WINDOWS and not IS_MAC and _secret_tool():
            r = _run([_secret_tool(), "lookup", "service", SERVICE, "account", info["account"]])
            secret = r.stdout.strip() if r.returncode == 0 else ""
        else:
            return None
        key = bytes.fromhex(secret)
        return key if len(key) == 32 else None
    except (OSError, ValueError, KeyError, RememberError):
        return None


def forget(vault_path: str) -> None:
    """Remove the saved key (and its marker). Safe to call when nothing is saved."""
    path = marker_path(vault_path)
    acct = _account(vault_path)
    try:
        if IS_MAC and _security_tool():
            _run([_security_tool(), "delete-generic-password", "-s", SERVICE, "-a", acct], timeout=20)
        elif not IS_WINDOWS and _secret_tool():
            _run([_secret_tool(), "clear", "service", SERVICE, "account", acct], timeout=20)
    except RememberError:
        pass
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
