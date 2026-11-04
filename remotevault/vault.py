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
import json
import os
import secrets
import tempfile
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

FORMAT = "remotevault"
VERSION = 1
SCRYPT_N = 2 ** 17
SCRYPT_R = 8
SCRYPT_P = 1
MIN_PASSWORD_LEN = 8

DEFAULT_SETTINGS = {
    "auto_lock_minutes": 15,
    "font_family": "Cascadia Mono",
    "font_size": 11,
    "scrollback_lines": 5000,
}


class VaultError(Exception):
    pass


class WrongPassword(VaultError):
    pass


def default_vault_path() -> str:
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "RemoteVault", "vault.rvault")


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
        "settings": dict(DEFAULT_SETTINGS),
    }


class Vault:
    def __init__(self, path: str | None = None):
        self.path = path or default_vault_path()
        self._key: bytes | None = None
        self._header: dict | None = None
        self.data: dict | None = None

    # ------------------------------------------------------------------ state
    def exists(self) -> bool:
        return os.path.isfile(self.path)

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
        return _derive_key(password, _b64d(k["salt"]), int(k["n"]), int(k["r"]), int(k["p"]))

    # ------------------------------------------------------------ lifecycle
    def create(self, password: str) -> None:
        if len(password) < MIN_PASSWORD_LEN:
            raise VaultError(f"Master password must be at least {MIN_PASSWORD_LEN} characters.")
        if self.exists():
            raise VaultError("A vault already exists at this location.")
        header = self._new_header()
        self._key = self._key_from_header(password, header)
        self._header = header
        self.data = _empty_data()
        self.save()

    def unlock(self, password: str) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                blob = json.load(f)
        except (OSError, ValueError) as e:
            raise VaultError(f"Could not read vault: {e}") from e
        if blob.get("format") != FORMAT:
            raise VaultError("Not a RemoteVault file.")
        if blob.get("version") != VERSION:
            raise VaultError(f"Unsupported vault version {blob.get('version')}.")
        header = {k: blob[k] for k in ("format", "version", "kdf", "cipher")}
        key = self._key_from_header(password, header)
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
        nonce = secrets.token_bytes(12)
        plain = json.dumps(self.data, separators=(",", ":")).encode("utf-8")
        ct = AESGCM(self._key).encrypt(nonce, plain, self._aad(self._header))
        blob = dict(self._header, nonce=_b64e(nonce), ciphertext=_b64e(ct))

        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".vault-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(blob, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(self.path):
                # keep one previous copy in case something goes wrong
                bak = self.path + ".bak"
                try:
                    if os.path.exists(bak):
                        os.remove(bak)
                    os.replace(self.path, bak)
                except OSError:
                    pass
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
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
        self._key = self._key_from_header(new, header)
        self._header = header
        self.save()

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
        for i, h in enumerate(self.hosts):
            if h["id"] == host["id"]:
                self.hosts[i] = host
                break
        else:
            self.hosts.append(host)
        self.save()
        return host

    def delete_host(self, host_id: str) -> None:
        self.data["hosts"] = [h for h in self.hosts if h["id"] != host_id]
        self.save()

    def get_credential(self, cred_id: str | None) -> dict | None:
        if not cred_id:
            return None
        return next((c for c in self.credentials if c["id"] == cred_id), None)

    def upsert_credential(self, cred: dict) -> dict:
        cred = copy.deepcopy(cred)
        cred.setdefault("id", new_id())
        for i, c in enumerate(self.credentials):
            if c["id"] == cred["id"]:
                self.credentials[i] = cred
                break
        else:
            self.credentials.append(cred)
        self.save()
        return cred

    def delete_credential(self, cred_id: str) -> None:
        self.data["credentials"] = [c for c in self.credentials if c["id"] != cred_id]
        for h in self.hosts:
            if h.get("credential_id") == cred_id:
                h["credential_id"] = None
        self.save()

    def hosts_using_credential(self, cred_id: str) -> list[dict]:
        return [h for h in self.hosts if h.get("credential_id") == cred_id]

    # ----------------------------------------------------------- known hosts
    @staticmethod
    def known_host_key(host: str, port: int) -> str:
        return host if int(port) == 22 else f"[{host}]:{port}"

    def get_known_host(self, host: str, port: int) -> dict | None:
        return self.data["known_hosts"].get(self.known_host_key(host, port))

    def set_known_host(self, host: str, port: int, key_type: str, key_b64: str) -> None:
        self.data["known_hosts"][self.known_host_key(host, port)] = {"type": key_type, "key": key_b64}
        self.save()

    def forget_known_host(self, host: str, port: int) -> None:
        self.data["known_hosts"].pop(self.known_host_key(host, port), None)
        self.save()
