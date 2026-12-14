"""Encrypted credential/host vault.

File format (JSON):
    {
      "format": "remotevault", "version": 1,
      "kdf": {"name": "scrypt", "salt": b64, "n": 131072, "r": 8, "p": 1},
      "cipher": "aes-256-gcm", "nonce": b64, "ciphertext": b64
    }

The key is derived from the master password with scrypt. The header (everything
except nonce/ciphertext) is bound to the ciphertext as AES-GCM associated data,
so tampering with KDF parameters is detected.
"""
from __future__ import annotations

import base64
import copy
from contextlib import contextmanager
import json
import os
import secrets
import shutil
import sys
import tempfile
import time
import uuid

from .platform_utils import app_data_dir, default_mono_font, make_private_dir

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

FORMAT = "remotevault"
VERSION = 1
SCRYPT_N = 2 ** 17
SCRYPT_R = 8
SCRYPT_P = 1
MIN_PASSWORD_LEN = 12

# Accepted range for KDF settings read from a vault file. A tampered or corrupted
# header could otherwise ask scrypt for gigabytes of memory, or weaken the KDF.
SCRYPT_N_RANGE = (2 ** 14, 2 ** 20)
SCRYPT_R_RANGE = (1, 32)
SCRYPT_P_RANGE = (1, 16)
MIN_SALT_LEN = 16

DEFAULT_SETTINGS = {
    "auto_lock_minutes": 15,
    "font_family": default_mono_font(),
    "font_size": 11,
    "scrollback_lines": 5000,
    "check_updates": True,
}


class VaultError(Exception):
    pass


class WrongPassword(VaultError):
    pass


class VaultSaveError(VaultError):
    """The vault file couldn't be written (disk full, no permission, file locked...).
    The change that was being saved has been undone in memory."""


def default_vault_path() -> str:
    return os.path.join(app_data_dir(), "vault.rvault")


def new_id() -> str:
    return uuid.uuid4().hex


def _b64e(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _b64d(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"))


def _derive_key(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(password.encode("utf-8"))


def _empty_data() -> dict:
    return {
        "hosts": [],
        "credentials": [],
        "known_hosts": {},
        "notes": [],
        "settings": dict(DEFAULT_SETTINGS),
    }


class Vault:
    def __init__(self, path: str | None = None):
        self.path = path or default_vault_path()
        self._key: bytes | None = None
        self._header: dict | None = None
        self.data: dict | None = None
        self.short_master_password = False  # set at unlock; used to nudge the user to change it
        self.signed_in_automatically = False  # opened with the saved key ('stay signed in')

    # ------------------------------------------------------------------ state
    def exists(self) -> bool:
        return os.path.isfile(self.path)

    @property
    def backup_path(self) -> str:
        return self.path + ".bak"

    def backup_exists(self) -> bool:
        return os.path.isfile(self.backup_path)

    def restore_backup(self) -> None:
        """Put the .bak copy back as the vault (used when the main file is missing)."""
        if self.exists():
            raise VaultError("The vault file exists; refusing to overwrite it with the backup.")
        shutil.copy2(self.backup_path, self.path)

    @property
    def is_unlocked(self) -> bool:
        return self._key is not None and self.data is not None

    def _new_header(self) -> dict:
        return {
            "format": FORMAT,
            "version": VERSION,
            "kdf": {"name": "scrypt", "salt": _b64e(secrets.token_bytes(16)),
                    "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P},
            "cipher": "aes-256-gcm",
        }

    @staticmethod
    def _aad(header: dict) -> bytes:
        return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")

    @staticmethod
    def _key_from_header(password: str, header: dict) -> bytes:
        k = header["kdf"]
        if k.get("name") != "scrypt":
            raise VaultError("Unsupported KDF")
        try:
            salt = _b64d(k["salt"])
            n, r, p = int(k["n"]), int(k["r"]), int(k["p"])
        except (KeyError, TypeError, ValueError) as e:
            raise VaultError("The vault file's encryption settings are damaged.") from e
        ok = (SCRYPT_N_RANGE[0] <= n <= SCRYPT_N_RANGE[1] and n & (n - 1) == 0
              and SCRYPT_R_RANGE[0] <= r <= SCRYPT_R_RANGE[1]
              and SCRYPT_P_RANGE[0] <= p <= SCRYPT_P_RANGE[1]
              and len(salt) >= MIN_SALT_LEN)
        if not ok:
            raise VaultError("The vault file has unexpected encryption settings, so it was not opened. "
                             "It may be damaged or have been tampered with.")
        return _derive_key(password, salt, n, r, p)

    # ------------------------------------------------------------ lifecycle
    def create(self, password: str) -> None:
        if len(password) < MIN_PASSWORD_LEN:
            raise VaultError(f"Master password must be at least {MIN_PASSWORD_LEN} characters.")
        if self.exists():
            raise VaultError("A vault already exists at this location.")
        if self.backup_exists():
            # never let a new, empty vault's first backup overwrite an old vault's backup
            os.replace(self.backup_path, f"{self.backup_path}.{time.strftime('%Y%m%d-%H%M%S')}")
        header = self._new_header()
        self._key = self._key_from_header(password, header)
        self._header = header
        self.data = _empty_data()
        try:
            self.save()
        except BaseException:
            self._key = self._header = self.data = None  # still no vault: stay locked
            raise

    def _read_file(self) -> tuple[dict, dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                blob = json.load(f)
        except (OSError, ValueError) as e:
            raise VaultError(f"Could not read vault: {e}") from e
        if blob.get("format") != FORMAT:
            raise VaultError("Not a Nexus vault file.")
        if blob.get("version") != VERSION:
            raise VaultError(f"Unsupported vault version {blob.get('version')}.")
        header = {k: blob[k] for k in ("format", "version", "kdf", "cipher")}
        return blob, header

    def unlock(self, password: str) -> None:
        blob, header = self._read_file()
        self._open(self._key_from_header(password, header), blob, header)
        self.signed_in_automatically = False

    def unlock_with_saved_key(self) -> bool:
        """'Stay signed in': open with the key saved in the OS secret store, if any.

        Returns False (and discards the saved key) if there isn't one or it no longer
        fits this vault, e.g. the master password was changed on another computer.
        """
        from . import remember
        key = remember.load(self.path)
        if key is None:
            if remember.is_saved(self.path):
                remember.forget(self.path)  # marker without a readable key: clean it up
            return False
        try:
            blob, header = self._read_file()
            self._open(key, blob, header)
        except VaultError:
            remember.forget(self.path)
            return False
        self.signed_in_automatically = True
        return True

    def _open(self, key: bytes, blob: dict, header: dict) -> None:
        try:
            plain = AESGCM(key).decrypt(_b64d(blob["nonce"]), _b64d(blob["ciphertext"]), self._aad(header))
        except InvalidTag:
            raise WrongPassword("Wrong master password (or the vault file is corrupted).")
        data = json.loads(plain.decode("utf-8"))
        # forward-fill any missing sections/settings
        base = _empty_data()
        for k, v in base.items():
            data.setdefault(k, v)
        for k, v in DEFAULT_SETTINGS.items():
            data["settings"].setdefault(k, v)
        self._key, self._header, self.data = key, header, data

    def lock(self) -> None:
        self._key = None
        self._header = None
        self.data = None

    def save(self) -> None:
        if not self.is_unlocked:
            raise VaultError("Vault is locked.")
        try:
            self._write()
        except OSError as e:
            raise VaultSaveError(f"Couldn't save the vault file:\n{e}") from e

    @contextmanager
    def _change(self):
        """Apply a change and save it. If saving fails, the change is undone in memory too,
        so the app never shows (or saves later) something that isn't in the file, and
        trying again can't add a second copy."""
        before = copy.deepcopy(self.data)
        try:
            yield
            self.save()
        except BaseException:
            self.data = before
            raise

    def _write(self) -> None:
        nonce = secrets.token_bytes(12)
        plain = json.dumps(self.data, separators=(",", ":")).encode("utf-8")
        ct = AESGCM(self._key).encrypt(nonce, plain, self._aad(self._header))
        blob = dict(self._header, nonce=_b64e(nonce), ciphertext=_b64e(ct))

        folder = os.path.dirname(os.path.abspath(self.path))
        make_private_dir(folder)
        fd, tmp = tempfile.mkstemp(prefix=".vault-", suffix=".tmp", dir=folder)  # mode 600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(blob, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(self.path):
                # Keep one previous copy. Copy (not move) so the vault file itself is
                # never missing, even if we crash part-way through a save.
                fd2, bak_tmp = tempfile.mkstemp(prefix=".vault-", suffix=".baktmp", dir=folder)
                os.close(fd2)
                try:
                    shutil.copy2(self.path, bak_tmp)
                    os.replace(bak_tmp, self.backup_path)
                except OSError:
                    pass
                finally:
                    if os.path.exists(bak_tmp):
                        os.remove(bak_tmp)
            os.replace(tmp, self.path)  # atomic swap to the new contents
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def _replace_backup(self) -> None:
        """After a password change the .bak still holds the previous save, which the old
        password opens. Replace it with a copy of the re-encrypted vault (or remove it)."""
        folder = os.path.dirname(os.path.abspath(self.path))
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=".vault-", suffix=".baktmp", dir=folder)
            os.close(fd)
            shutil.copy2(self.path, tmp)
            os.replace(tmp, self.backup_path)
            tmp = None
        except OSError:
            try:
                os.remove(self.backup_path)
            except OSError:
                pass
        finally:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)

    def verify_password(self, password: str) -> bool:
        if not self._header:
            return False
        return secrets.compare_digest(self._key_from_header(password, self._header), self._key)

    def change_password(self, old: str, new: str) -> None:
        if not self.verify_password(old):
            raise WrongPassword("Current master password is incorrect.")
        if len(new) < MIN_PASSWORD_LEN:
            raise VaultError(f"Master password must be at least {MIN_PASSWORD_LEN} characters.")
        header = self._new_header()
        old_key, old_header = self._key, self._header
        self._key = self._key_from_header(new, header)
        self._header = header
        try:
            self.save()
        except BaseException:
            # nothing was written: keep using the old password
            self._key, self._header = old_key, old_header
            raise
        self.short_master_password = False
        self._replace_backup()
        from . import remember
        if remember.is_saved(self.path):
            # the key changed with the password: keep 'stay signed in' working
            try:
                remember.save(self.path, self._key)
            except remember.RememberError:
                remember.forget(self.path)

    # ------------------------------------------------------- stay signed in
    @property
    def stays_signed_in(self) -> bool:
        from . import remember
        return remember.is_saved(self.path)

    def set_stay_signed_in(self, enabled: bool) -> None:
        """Save (or remove) this vault's key in the OS secret store. Raises RememberError."""
        from . import remember
        if not enabled:
            remember.forget(self.path)
            return
        if not self.is_unlocked:
            raise VaultError("Vault is locked.")
        remember.save(self.path, self._key)

    # ---------------------------------------------------------------- hosts
    @property
    def hosts(self) -> list[dict]:
        return self.data["hosts"]

    @property
    def credentials(self) -> list[dict]:
        return self.data["credentials"]

    @property
    def settings(self) -> dict:
        return self.data["settings"]

    def get_host(self, host_id: str) -> dict | None:
        return next((h for h in self.hosts if h["id"] == host_id), None)

    def upsert_host(self, host: dict) -> dict:
        host = copy.deepcopy(host)
        host.setdefault("id", new_id())
        with self._change():
            for i, h in enumerate(self.hosts):
                if h["id"] == host["id"]:
                    self.hosts[i] = host
                    break
            else:
                self.hosts.append(host)
        return host

    def delete_host(self, host_id: str) -> None:
        with self._change():
            self.data["hosts"] = [h for h in self.hosts if h["id"] != host_id]

    def get_credential(self, cred_id: str | None) -> dict | None:
        if not cred_id:
            return None
        return next((c for c in self.credentials if c["id"] == cred_id), None)

    def upsert_credential(self, cred: dict) -> dict:
        cred = copy.deepcopy(cred)
        cred.setdefault("id", new_id())
        with self._change():
            for i, c in enumerate(self.credentials):
                if c["id"] == cred["id"]:
                    self.credentials[i] = cred
                    break
            else:
                self.credentials.append(cred)
        return cred

    def delete_credential(self, cred_id: str) -> None:
        with self._change():
            self.data["credentials"] = [c for c in self.credentials if c["id"] != cred_id]
            for h in self.hosts:
                if h.get("credential_id") == cred_id:
                    h["credential_id"] = None

    def hosts_using_credential(self, cred_id: str) -> list[dict]:
        return [h for h in self.hosts if h.get("credential_id") == cred_id]

    # ----------------------------------------------------------------- notes
    # Same format as earlier builds: {id, title, body, created, updated}
    # with Unix timestamps, so notes written by those builds show up unchanged.
    @property
    def notes(self) -> list[dict]:
        return self.data["notes"]

    def get_note(self, note_id: str | None) -> dict | None:
        return next((n for n in self.notes if n["id"] == note_id), None) if note_id else None

    def upsert_note(self, note: dict) -> dict:
        note = copy.deepcopy(note)
        now = time.time()
        note.setdefault("id", new_id())
        note.setdefault("created", now)
        note["updated"] = now
        with self._change():
            for i, n in enumerate(self.notes):
                if n["id"] == note["id"]:
                    self.notes[i] = note
                    break
            else:
                self.notes.append(note)
        return note

    def delete_note(self, note_id: str) -> None:
        with self._change():
            self.data["notes"] = [n for n in self.notes if n["id"] != note_id]

    # ----------------------------------------------------------- known hosts
    @staticmethod
    def known_host_key(host: str, port: int) -> str:
        return host if int(port) == 22 else f"[{host}]:{port}"

    def get_known_host(self, host: str, port: int) -> dict | None:
        return self.data["known_hosts"].get(self.known_host_key(host, port))

    def set_known_host(self, host: str, port: int, key_type: str, key_b64: str) -> None:
        with self._change():
            self.data["known_hosts"][self.known_host_key(host, port)] = {"type": key_type, "key": key_b64}

    def forget_known_host(self, host: str, port: int) -> None:
        with self._change():
            self.data["known_hosts"].pop(self.known_host_key(host, port), None)


# ------------------------------------------------------------ single instance
class InstanceLock:
    """Exclusive lock on '<vault>.lock' while the app has the vault open.

    Two copies of the app writing the same vault would silently overwrite each
    other's changes. The OS releases the lock if the process dies, so a crash
    never leaves the vault stuck.
    """

    def __init__(self, vault_path: str):
        self.path = vault_path + ".lock"
        self._f = None

    def acquire(self) -> bool:
        make_private_dir(os.path.dirname(os.path.abspath(self.path)))
        f = os.fdopen(os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600), "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._f = f
        return True

    def release(self) -> None:
        if self._f is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    self._f.seek(0)
                    msvcrt.locking(self._f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self._f.close()
            self._f = None
