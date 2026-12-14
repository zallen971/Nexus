"""SSH session running on a background thread, talking to the UI via Qt signals."""
from __future__ import annotations

import base64
import hashlib
import io
import re
import socket
import threading

import paramiko
from PySide6.QtCore import QObject, Signal

from .flow import InputWriter, OutputGate


# Weak algorithms turned off unless a host opts in to "legacy" mode for old gear.
# Names a given paramiko version doesn't know are simply ignored.
DISABLED_ALGORITHMS = {
    "kex": ["diffie-hellman-group1-sha1", "diffie-hellman-group14-sha1",
            "diffie-hellman-group-exchange-sha1"],
    "ciphers": ["3des-cbc", "blowfish-cbc", "aes128-cbc", "aes192-cbc", "aes256-cbc"],
    "macs": ["hmac-md5", "hmac-md5-96", "hmac-sha1-96", "hmac-sha1"],
    "keys": ["ssh-rsa", "ssh-dss"],
    "pubkeys": ["ssh-rsa", "ssh-dss"],
}

# Keyboard-interactive prompts we may answer with the saved password: a plain
# login prompt only ("Password:", "bob's password:", "Password for bob@host:").
# Anything else - one-time codes, "New password", "Verification code" - goes to the user.
_LOGIN_PROMPT = re.compile(r"^\s*(?:\S+'s\s+)?password(?:\s+for\s+\S+)?\s*:?\s*$", re.IGNORECASE)


def is_login_password_prompt(text: str) -> bool:
    return bool(_LOGIN_PROMPT.match(text or ""))


def load_private_key(text: str, passphrase: str | None) -> paramiko.PKey:
    """Parse an OpenSSH/PEM private key from text, trying each key type."""
    text = text.strip() + "\n"
    errors = []
    for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return cls.from_private_key(io.StringIO(text), password=passphrase or None)
        except paramiko.PasswordRequiredException:
            raise ValueError("This private key is encrypted - add its passphrase to the credential.")
        except (paramiko.SSHException, ValueError) as e:
            errors.append(f"{cls.__name__}: {e}")
    raise ValueError("Could not read private key (supported: Ed25519, ECDSA, RSA). "
                     "If it is a PuTTY .ppk file, export it to OpenSSH format in PuTTYgen first.")


def fingerprint(key: paramiko.PKey) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


class SSHSession(QObject):
    """Signals are emitted from the worker thread; Qt queues them to the UI thread."""

    data_received = Signal(bytes)
    status = Signal(str)
    connected = Signal()
    closed = Signal(str)  # reason
    # kind, payload dict -> UI must call answer_prompt()
    prompt_request = Signal(str, dict)

    def __init__(self, host: str, port: int, username: str, password: str | None = None,
                 private_key: str | None = None, key_passphrase: str | None = None,
                 known_host: dict | None = None, cols: int = 80, rows: int = 24,
                 legacy_algorithms: bool = False):
        super().__init__()
        self.legacy_algorithms = legacy_algorithms
        self.host, self.port, self.username = host, int(port), username
        self.password, self.private_key, self.key_passphrase = password, private_key, key_passphrase
        self.known_host = known_host
        self.cols, self.rows = cols, rows
        self._transport: paramiko.Transport | None = None
        self._chan: paramiko.Channel | None = None
        self._answer = None
        self._answer_event = threading.Event()
        self._closing = False
        self._writer: InputWriter | None = None
        self._gate = OutputGate()
        self.data_received.connect(self._gate.done)  # first receiver: see OutputGate
        self.accepted_host_key: tuple[str, str] | None = None  # (type, b64) if user accepted a new key

    # ----------------------------------------------------------- UI → worker
    def start(self):
        threading.Thread(target=self._run, name=f"ssh-{self.host}", daemon=True).start()

    def answer_prompt(self, value):
        self._answer = value
        self._answer_event.set()

    def send(self, data: bytes):
        writer = self._writer
        if writer is not None:
            writer.send(data)  # sendall can block while the server isn't reading

    def _write(self, data: bytes):
        chan = self._chan
        if chan is not None and not chan.closed:
            chan.sendall(data)

    def resize(self, cols: int, rows: int):
        self.cols, self.rows = cols, rows
        chan = self._chan
        if chan is not None and not chan.closed:
            try:
                chan.resize_pty(width=cols, height=rows)
            except Exception:
                pass

    def close(self):
        self._closing = True
        self._answer_event.set()
        self._gate.close()
        if self._writer is not None:
            self._writer.close()
        try:
            if self._chan is not None:
                self._chan.close()
            if self._transport is not None:
                self._transport.close()
        except Exception:
            pass

    # --------------------------------------------------------------- worker
    def _ask(self, kind: str, payload: dict):
        self._answer_event.clear()
        self._answer = None
        if self._closing:  # close() may have run just before clear(); don't wait forever
            return None
        self.prompt_request.emit(kind, payload)
        self._answer_event.wait()
        return None if self._closing else self._answer

    def _verify_host_key(self, key: paramiko.PKey) -> bool:
        key_type, key_b64 = key.get_name(), key.get_base64()
        fp = fingerprint(key)
        known = self.known_host
        if known and known.get("type") == key_type and known.get("key") == key_b64:
            return True
        kind = "hostkey_changed" if known else "hostkey_new"
        ok = self._ask(kind, {"host": self.host, "port": self.port, "type": key_type, "fingerprint": fp})
        if ok:
            self.accepted_host_key = (key_type, key_b64)
        return bool(ok)

    def _authenticate(self, t: paramiko.Transport):
        user = self.username
        if self.private_key:
            pkey = load_private_key(self.private_key, self.key_passphrase)
            try:
                t.auth_publickey(user, pkey)
                if t.is_authenticated():
                    return
            except paramiko.AuthenticationException as e:
                if not self.password:
                    raise paramiko.AuthenticationException(f"Public key rejected: {e}")

        password = self.password
        if not password:
            password = self._ask("password", {"host": self.host, "user": user})
            if password is None:
                raise paramiko.AuthenticationException("Authentication cancelled.")

        try:
            # fallback=False: paramiko's own fallback answers ANY single keyboard-interactive
            # prompt (even "Verification code:") with the password. Our handler below decides.
            t.auth_password(user, password, fallback=False)
        except paramiko.BadAuthenticationType as e:
            if "keyboard-interactive" not in e.allowed_types:
                raise

            used = [False]  # auto-answer at most once; a repeat means the password was wrong

            def handler(title, instructions, prompts):
                answers = []
                for text, echo in prompts:
                    if not echo and not used[0] and is_login_password_prompt(text):
                        used[0] = True
                        answers.append(password)
                    else:
                        a = self._ask("interactive", {"prompt": text, "echo": echo})
                        if a is None:
                            raise paramiko.AuthenticationException("Authentication cancelled.")
                        answers.append(a)
                return answers

            t.auth_interactive(user, handler)

    def _run(self):
        reason = "Connection closed."
        try:
            self.status.emit(f"Connecting to {self.host}:{self.port}...")
            sock = socket.create_connection((self.host, self.port), timeout=15)
            t = paramiko.Transport(
                sock, disabled_algorithms=None if self.legacy_algorithms else DISABLED_ALGORITHMS)
            self._transport = t
            t.start_client(timeout=15)
            if not self._verify_host_key(t.get_remote_server_key()):
                raise ConnectionAbortedError("Host key not accepted - connection aborted.")
            self.status.emit("Authenticating...")
            try:
                self._authenticate(t)
            finally:
                # secrets aren't needed once login is done; don't keep them for the session's life
                self.password = self.private_key = self.key_passphrase = None
            if not t.is_authenticated():
                raise paramiko.AuthenticationException("Authentication failed.")
            t.set_keepalive(30)
            chan = t.open_session()
            chan.get_pty(term="xterm-256color", width=self.cols, height=self.rows)
            chan.invoke_shell()
            chan.settimeout(None)
            self._chan = chan
            self._writer = InputWriter(self._write, name=f"ssh-writer-{self.host}")
            if self._closing:
                self._writer.close()
            self.connected.emit()
            while True:
                data = chan.recv(16384)  # small chunks keep the UI responsive (see OutputGate)
                if not data or not self._gate.wait_turn():
                    break
                self.data_received.emit(data)
            if chan.exit_status_ready():
                reason = f"Session ended (exit status {chan.recv_exit_status()})."
        except paramiko.AuthenticationException as e:
            reason = f"Authentication failed: {e}"
        except (socket.timeout, TimeoutError):
            reason = "Connection timed out."
        except socket.gaierror:
            reason = f"Could not resolve host '{self.host}'."
        except ConnectionRefusedError:
            reason = f"Connection refused by {self.host}:{self.port}."
        except paramiko.SSHException as e:
            reason = str(e) or e.__class__.__name__
            if "incompatible" in reason.lower() or "no acceptable" in reason.lower():
                reason += (" - this server only offers older algorithms. If it's old hardware you "
                           "trust, edit the host and tick 'Allow legacy SSH algorithms'.")
        except Exception as e:  # noqa: BLE001
            reason = str(e) or e.__class__.__name__
        finally:
            if self._closing:
                reason = "Disconnected."
            if self._writer is not None:
                self._writer.close()
            try:
                if self._transport is not None:
                    self._transport.close()
            except Exception:
                pass
            self.closed.emit(reason)
