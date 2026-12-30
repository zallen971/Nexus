"""VNC (Screen Sharing) in a tab, on Windows, macOS and Linux.

A small RFB client (RFC 6143) in Python: no extra software is needed on any OS. It signs in
with Apple's username + password method (Macs with Screen Sharing on) or the standard VNC
password, decodes the screen into memory, and the tab draws it scaled to fit. The tab is the
RDP tab (rdp_native.NativeRDPTab) with a different view and connection, so the bar, full
screen, clipboard sharing and reconnecting work the same way.

VNC encrypts only the sign-in, not the screen or keystrokes.
"""
from __future__ import annotations

import hashlib
import os
import socket
import struct
import threading
import zlib

from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from PySide6.QtCore import QObject, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QInputDialog, QLineEdit

from .platform_utils import IS_MAC
from .rdp_native import (CURSOR_HIDDEN, CURSOR_IMAGE, SC_DELETE, SC_ESC, SC_LALT, SC_LCTRL,
                         SC_LSHIFT, SC_LWIN, SC_R, STATE_CONNECTED, NativeRDPTab, RDPView)

DEFAULT_PORT = 5900
SEC_NONE, SEC_VNC, SEC_ARD = 1, 2, 30
ENC_RAW, ENC_COPYRECT, ENC_ZRLE, ENC_CURSOR, ENC_DESKTOP_SIZE = 0, 1, 16, -239, -223
MAX_SIDE = 16384  # larger screens or rectangles than this are treated as a broken server
MAX_TEXT = 16 << 20
ENCODINGS = (ENC_ZRLE, ENC_COPYRECT, ENC_RAW, ENC_CURSOR, ENC_DESKTOP_SIZE)  # preferred first


class VNCError(Exception):
    pass


# ------------------------------------------------------------------ sign-in
def vnc_auth_response(password: str, challenge: bytes) -> bytes:
    """Standard VNC password: DES-encrypt the 16-byte challenge with the password (first
    8 characters) as the key, each key byte's bits reversed (a quirk of the original VNC)."""
    key = password.encode("latin-1", "replace")[:8].ljust(8, b"\0")
    key = bytes(int(f"{b:08b}"[::-1], 2) for b in key)
    enc = Cipher(TripleDES(key * 3), modes.ECB()).encryptor()  # the same key 3 times = single DES
    return enc.update(challenge) + enc.finalize()


def ard_auth_response(username: str, password: str, generator: int, prime: bytes,
                      server_key: bytes) -> bytes:
    """Apple Remote Desktop sign-in (security type 30): Diffie-Hellman with the server's
    numbers, then the username and password AES-encrypted with the MD5 of the shared key."""
    n = len(prime)
    p = int.from_bytes(prime, "big")
    private = int.from_bytes(os.urandom(n), "big") % (p - 2) + 1
    public = pow(generator, private, p).to_bytes(n, "big")
    shared = pow(int.from_bytes(server_key, "big"), private, p).to_bytes(n, "big")
    block = bytearray(os.urandom(128))  # each field is NUL-terminated, the rest random
    for offset, text in ((0, username), (64, password)):
        raw = text.encode("utf-8")[:63] + b"\0"
        block[offset:offset + len(raw)] = raw
    enc = Cipher(algorithms.AES(hashlib.md5(shared).digest()), modes.ECB()).encryptor()
    return enc.update(bytes(block)) + enc.finalize() + public


# ------------------------------------------------------------------ ZRLE
def _cpixels(data, pos: int, n: int) -> tuple[bytearray, int]:
    """n 3-byte ZRLE pixels (B, G, R) to 4-byte RGB32 pixels."""
    raw = data[pos:pos + 3 * n]
    if len(raw) != 3 * n:
        raise VNCError("The server sent a damaged screen update.")
    out = bytearray(b"\xff" * (4 * n))
    out[0::4], out[1::4], out[2::4] = raw[0::3], raw[1::3], raw[2::3]
    return out, pos + 3 * n


def _run_length(data, pos: int) -> tuple[int, int]:
    run = 1
    while True:
        b = data[pos]
        pos += 1
        run += b
        if b != 255:
            return run, pos


def decode_zrle(data: bytes, w: int, h: int) -> bytearray:
    """Decode one ZRLE rectangle (already inflated) into w*h RGB32 pixels."""
    out = bytearray(w * h * 4)
    pos = 0
    try:
        for ty in range(0, h, 64):
            th = min(64, h - ty)
            for tx in range(0, w, 64):
                tw = min(64, w - tx)
                n = tw * th
                sub = data[pos]
                pos += 1
                if sub == 0:
                    tile, pos = _cpixels(data, pos, n)
                elif sub == 1:
                    px, pos = _cpixels(data, pos, 1)
                    tile = px * n
                elif sub <= 16:
                    pal, pos = _cpixels(data, pos, sub)
                    pal = [bytes(pal[i:i + 4]) for i in range(0, len(pal), 4)]
                    bits = 1 if sub == 2 else 2 if sub <= 4 else 4
                    per, mask = 8 // bits, (1 << bits) - 1
                    row_bytes = (tw * bits + 7) // 8
                    parts = []
                    for _ in range(th):
                        idx = [(byte >> (8 - bits * (k + 1))) & mask
                               for byte in data[pos:pos + row_bytes] for k in range(per)][:tw]
                        pos += row_bytes
                        parts.append(b"".join(pal[i] for i in idx))
                    tile = b"".join(parts)
                elif sub == 128:
                    parts, left = [], n
                    while left > 0:
                        px, pos = _cpixels(data, pos, 1)
                        run, pos = _run_length(data, pos)
                        run = min(run, left)
                        parts.append(bytes(px) * run)
                        left -= run
                    tile = b"".join(parts)
                elif sub >= 130:
                    pal, pos = _cpixels(data, pos, sub - 128)
                    pal = [bytes(pal[i:i + 4]) for i in range(0, len(pal), 4)]
                    parts, left = [], n
                    while left > 0:
                        b = data[pos]
                        pos += 1
                        run = 1
                        if b & 128:
                            run, pos = _run_length(data, pos)
                        run = min(run, left)
                        parts.append(pal[b & 127] * run)
                        left -= run
                    tile = b"".join(parts)
                else:
                    raise VNCError("The server sent a damaged screen update.")
                if len(tile) != n * 4:
                    raise VNCError("The server sent a damaged screen update.")
                row = tw * 4
                for r in range(th):
                    o = ((ty + r) * w + tx) * 4
                    out[o:o + row] = tile[r * row:(r + 1) * row]
    except IndexError:
        raise VNCError("The server sent a damaged screen update.") from None
    return out


# ------------------------------------------------------------------ connection
class VNCSession(QObject):
    """One connection, read on its own thread. Same signals as rdp_native.FreeRDPSession,
    so RDPView can attach to it; finished carries an error text ("" = ended normally)."""

    painted = Signal()
    resized = Signal(int, int)
    state = Signal(int)
    finished = Signal(str)
    cursor = Signal(int, int, int, int, int, bytes)
    clipboard = Signal(str)
    logged = Signal(str)

    def __init__(self, host: str, port: int, username: str, password: str):
        super().__init__()  # no parent: it must outlive its tab until the thread ends
        self.host, self.port, self.username, self.password = host, port, username, password
        self.sock: socket.socket | None = None
        self.lock = threading.Lock()  # guards fb / w / h, shared with the view's paintEvent
        self.fb = bytearray()
        self.w = self.h = 0
        self._dirty: QRect | None = None
        self._send_lock = threading.Lock()
        self._zlib = zlib.decompressobj()
        self.connected = False
        self.stopping = False
        self.auth_failed = False

    # -- thread
    def start(self):
        threading.Thread(target=self._run, daemon=True, name=f"vnc-{self.host}").start()

    def _run(self):
        err = ""
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=15)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._handshake()
            self.sock.settimeout(None)
            self.connected = True
            self.state.emit(STATE_CONNECTED)
            while True:
                self._message()
        except VNCError as e:
            err = str(e)
        except (OSError, EOFError) as e:
            err = "" if self.stopping else (str(e) or e.__class__.__name__)
        finally:
            self.connected = False
            if self.sock is not None:
                try:
                    self.sock.close()
                except OSError:
                    pass
            self.password = ""
            self.finished.emit("" if self.stopping else err)

    def stop(self):
        self.stopping = True
        s = self.sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)  # unblocks the reading thread
            except OSError:
                pass

    def release(self):
        pass

    # -- reading
    def _read(self, n: int) -> bytearray:
        buf = bytearray(n)
        view, got = memoryview(buf), 0
        while got < n:
            k = self.sock.recv_into(view[got:])
            if not k:
                raise EOFError("The server closed the connection.")
            got += k
        return buf

    def _u8(self) -> int:
        return self._read(1)[0]

    def _u32(self) -> int:
        return struct.unpack(">I", self._read(4))[0]

    def _reason(self) -> str:
        n = self._u32()
        if n > 4096:
            raise VNCError("The server refused the connection.")
        return self._read(n).decode("utf-8", "replace")

    def _send(self, data: bytes):
        with self._send_lock:
            if self.sock is not None:
                self.sock.sendall(data)

    # -- handshake
    def _handshake(self):
        ver = bytes(self._read(12))
        if not ver.startswith(b"RFB ") or not ver[4:7].isdigit():
            raise VNCError("This isn't a VNC server (check the port: usually 5900).")
        major, minor = int(ver[4:7]), int(ver[8:11])
        minor = 8 if (major, minor) >= (3, 8) else 7 if (major, minor) >= (3, 7) else 3
        self._send(b"RFB 003.%03d\n" % minor)
        if minor == 3:
            types = [self._u32()]
            if types == [0]:
                raise VNCError(f"The server refused the connection: {self._reason()}")
        else:
            count = self._u8()
            if not count:
                raise VNCError(f"The server refused the connection: {self._reason()}")
            types = list(self._read(count))
        self.logged.emit(f"server RFB {major}.{int(ver[8:11])}, sign-in methods {types}")
        if SEC_ARD in types and self.username:
            sec = SEC_ARD  # a Mac account (Screen Sharing)
        elif SEC_VNC in types:
            sec = SEC_VNC
        elif SEC_NONE in types:
            sec = SEC_NONE
        elif SEC_ARD in types:
            raise VNCError("This server (a Mac) needs a username: use your Mac account name "
                           "and password.")
        else:
            raise VNCError(f"The server asks for a sign-in method Nexus doesn't support {types}.")
        if minor >= 7:
            self._send(bytes([sec]))
        if sec == SEC_VNC:
            self._send(vnc_auth_response(self.password, bytes(self._read(16))))
        elif sec == SEC_ARD:
            generator, key_len = struct.unpack(">HH", self._read(4))
            if not 16 <= key_len <= 1024:
                raise VNCError("The server sent an invalid sign-in request.")
            prime, server_key = bytes(self._read(key_len)), bytes(self._read(key_len))
            self._send(ard_auth_response(self.username, self.password, generator, prime, server_key))
        if sec != SEC_NONE or minor == 8:
            if self._u32() != 0:
                self.auth_failed = True
                reason = self._reason() if minor == 8 else ""
                raise VNCError("Sign-in failed: wrong username or password." +
                               (f" ({reason})" if reason else ""))
        self.password = ""  # not needed any more
        self._send(b"\x01")  # ClientInit: share the screen with other viewers
        w, h = struct.unpack(">HH", self._read(4))
        self._read(16)  # the server's pixel format; we ask for our own below
        name = self._read(min(self._u32(), 4096)).decode("utf-8", "replace")
        self.logged.emit(f"connected to '{name}', screen {w}x{h}")
        self._set_size(w, h)
        # 32-bit little-endian true colour = QImage.Format_RGB32 in memory (B, G, R, x)
        self._send(struct.pack(">B3xBBBBHHHBBB3x", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
        self._send(struct.pack(f">BxH{len(ENCODINGS)}i", 2, len(ENCODINGS), *ENCODINGS))
        self._request(incremental=False)

    def _set_size(self, w: int, h: int):
        if not (0 < w <= MAX_SIDE and 0 < h <= MAX_SIDE):
            raise VNCError(f"The server reported an invalid screen size ({w}x{h}).")
        with self.lock:
            self.w, self.h = w, h
            self.fb = bytearray(w * h * 4)
        self.resized.emit(w, h)

    def _request(self, incremental: bool):
        self._send(struct.pack(">BBHHHH", 3, int(incremental), 0, 0, self.w, self.h))

    # -- server messages
    def _message(self):
        kind = self._u8()
        if kind == 0:  # FramebufferUpdate
            self._read(1)
            count = struct.unpack(">H", self._read(2))[0]
            for _ in range(count):
                x, y, w, h, enc = struct.unpack(">HHHHi", self._read(12))
                self._rect(x, y, w, h, enc)
            self._request(incremental=True)
        elif kind == 1:  # SetColourMapEntries (not used with true colour): skip
            self._read(3)
            n = struct.unpack(">H", self._read(2))[0]
            self._read(n * 6)
        elif kind == 2:  # Bell
            pass
        elif kind == 3:  # ServerCutText
            self._read(3)
            n = self._u32()
            if n > MAX_TEXT:
                raise VNCError("The server sent too much clipboard text.")
            self.clipboard.emit(self._read(n).decode("latin-1"))
        else:
            raise VNCError(f"The server sent a message Nexus doesn't understand ({kind}).")

    def _rect(self, x, y, w, h, enc):
        if enc == ENC_DESKTOP_SIZE:
            self._set_size(w, h)
            self._request(incremental=False)
            return
        if enc == ENC_CURSOR:
            self._cursor(x, y, w, h)
            return
        if x + w > self.w or y + h > self.h:
            raise VNCError("The server sent a screen update outside the screen.")
        if enc == ENC_RAW:
            self._put(x, y, w, h, self._read(w * h * 4))
        elif enc == ENC_COPYRECT:
            sx, sy = struct.unpack(">HH", self._read(4))
            if sx + w > self.w or sy + h > self.h:
                raise VNCError("The server sent a screen update outside the screen.")
            with self.lock:
                stride, row = self.w * 4, w * 4
                rows = [bytes(self.fb[(sy + r) * stride + sx * 4:][:row]) for r in range(h)]
            self._put(x, y, w, h, b"".join(rows))
        elif enc == ENC_ZRLE:
            data = self._zlib.decompress(self._read(self._u32()))
            if w and h:
                self._put(x, y, w, h, decode_zrle(data, w, h))
        else:
            raise VNCError(f"The server sent a screen encoding Nexus didn't ask for ({enc}).")

    def _put(self, x, y, w, h, data):
        if not w or not h:
            return
        with self.lock:
            stride, row = self.w * 4, w * 4
            if x == 0 and w == self.w:
                self.fb[y * stride:(y + h) * stride] = data
            else:
                for r in range(h):
                    o = (y + r) * stride + x * 4
                    self.fb[o:o + row] = data[r * row:(r + 1) * row]
            r = QRect(x, y, w, h)
            first = self._dirty is None
            self._dirty = r if first else self._dirty.united(r)
        if first:
            self.painted.emit()

    def take_dirty(self) -> QRect | None:
        with self.lock:
            r, self._dirty = self._dirty, None
        return r

    def _cursor(self, hx, hy, w, h):
        pixels = self._read(w * h * 4)
        mask_row = (w + 7) // 8
        mask = self._read(mask_row * h)
        if not w or not h:
            self.cursor.emit(CURSOR_HIDDEN, 0, 0, 0, 0, b"")
            return
        if w > 512 or h > 512:
            return
        for yy in range(h):  # alpha from the mask (RGB32 -> ARGB32)
            for xx in range(w):
                on = mask[yy * mask_row + xx // 8] & (0x80 >> (xx % 8))
                pixels[(yy * w + xx) * 4 + 3] = 255 if on else 0
        self.cursor.emit(CURSOR_IMAGE, w, h, hx, hy, bytes(pixels))

    # -- input (GUI thread)
    def pointer(self, buttons: int, x: int, y: int):
        self._safe_send(struct.pack(">BBHH", 5, buttons, x, y))

    def key(self, keysym: int, down: bool):
        self._safe_send(struct.pack(">BBxxI", 4, int(down), keysym))

    def set_clipboard(self, text: str | None):
        if text:
            # shortcut: plain RFB clipboard is Latin-1 only; other characters arrive as '?'
            raw = text.replace("\r\n", "\n").encode("latin-1", "replace")
            self._safe_send(struct.pack(">B3xI", 6, len(raw)) + raw)

    def sync_locks(self):
        pass

    def _safe_send(self, data: bytes):
        if self.connected:
            try:
                self._send(data)
            except OSError:
                pass  # the reading thread notices the dropped connection and reports it


# ------------------------------------------------------------------ keyboard
XK_CONTROL, XK_SHIFT, XK_ALT, XK_SUPER = 0xFFE3, 0xFFE1, 0xFFE9, 0xFFEB
KEYSYMS = {
    Qt.Key_Escape: 0xFF1B, Qt.Key_Tab: 0xFF09, Qt.Key_Backtab: 0xFF09, Qt.Key_Backspace: 0xFF08,
    Qt.Key_Return: 0xFF0D, Qt.Key_Enter: 0xFF8D, Qt.Key_Insert: 0xFF63, Qt.Key_Delete: 0xFFFF,
    Qt.Key_Pause: 0xFF13, Qt.Key_Print: 0xFF61, Qt.Key_Home: 0xFF50, Qt.Key_End: 0xFF57,
    Qt.Key_Left: 0xFF51, Qt.Key_Up: 0xFF52, Qt.Key_Right: 0xFF53, Qt.Key_Down: 0xFF54,
    Qt.Key_PageUp: 0xFF55, Qt.Key_PageDown: 0xFF56, Qt.Key_Shift: XK_SHIFT,
    Qt.Key_CapsLock: 0xFFE5, Qt.Key_NumLock: 0xFF7F, Qt.Key_ScrollLock: 0xFF14,
    Qt.Key_Menu: 0xFF67, Qt.Key_Alt: XK_ALT, Qt.Key_AltGr: 0xFE03, Qt.Key_Super_L: XK_SUPER,
    Qt.Key_Super_R: 0xFFEC,
    # Qt calls the Mac's Command key Control, and its Control key Meta; Super is Command on a Mac
    Qt.Key_Control: XK_SUPER if IS_MAC else XK_CONTROL,
    Qt.Key_Meta: XK_CONTROL if IS_MAC else XK_SUPER,
}
SCANCODE_KEYSYMS = {SC_LCTRL: XK_CONTROL, SC_LALT: XK_ALT, SC_DELETE: 0xFFFF, SC_LWIN: XK_SUPER,
                    SC_R: ord("r"), SC_LSHIFT: XK_SHIFT, SC_ESC: 0xFF1B}


def keysym_for(key: int, text: str, shift: bool) -> int:
    """X keysym for a Qt key event (what VNC sends), or 0 if there isn't one."""
    if key in KEYSYMS:
        return KEYSYMS[key]
    if Qt.Key_F1 <= key <= Qt.Key_F35:
        return 0xFFBE + (key - Qt.Key_F1)
    if len(text) == 1 and text.isprintable():
        cp = ord(text)
        return cp if cp < 0x100 else 0x01000000 | cp
    if 0x20 <= key <= 0x7E:  # e.g. Ctrl+C, where the text is a control character
        ch = chr(key)
        return ord(ch if shift else ch.lower())
    return 0


class VNCView(RDPView):
    """RDPView drawing a VNC screen, with VNC mouse buttons and keysyms."""

    BUTTON_BITS = {Qt.LeftButton: 1, Qt.MiddleButton: 2, Qt.RightButton: 4}

    def __init__(self, parent=None):
        super().__init__(parent)
        self._keys: dict[int, int] = {}  # native key code -> keysym sent for it

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(e.rect(), Qt.black)
        s = self.session
        if s is None:
            return
        with s.lock:
            if not s.w:
                return
            img = QImage(s.fb, s.w, s.h, s.w * 4, QImage.Format_RGB32)
            if (s.w, s.h) != self.frame_size:
                self.frame_size = (s.w, s.h)
            vr = self.view_rect()
            target = vr.intersected(QRectF(e.rect()))
            if target.isEmpty():
                return
            sx, sy = s.w / vr.width(), s.h / vr.height()
            source = QRectF((target.x() - vr.x()) * sx, (target.y() - vr.y()) * sy,
                            target.width() * sx, target.height() * sy)
            p.setRenderHint(QPainter.SmoothPixmapTransform,
                            abs(vr.width() * self.devicePixelRatioF() - s.w) >= 1)
            p.drawImage(target, img, source)

    # -- mouse
    def _buttons(self, buttons) -> int:
        return sum(bit for b, bit in self.BUTTON_BITS.items() if buttons & b)

    def mouseMoveEvent(self, e):
        if self.session is not None:
            self.session.pointer(self._buttons(e.buttons()), *self._to_remote(e.position()))

    def _button(self, e, down: bool):
        if self.session is not None:
            self.session.pointer(self._buttons(e.buttons()), *self._to_remote(e.position()))

    def wheelEvent(self, e):
        if self.session is None:
            return
        d = e.angleDelta()
        x, y = self._to_remote(e.position())
        held = self._buttons(e.buttons())
        for i, (delta, up_bit, down_bit) in enumerate(((d.y(), 8, 16), (-d.x(), 32, 64))):
            self._wheel[i] += delta
            while abs(self._wheel[i]) >= 120:  # one notch of a mouse wheel = one VNC click
                bit = up_bit if self._wheel[i] > 0 else down_bit
                self._wheel[i] -= 120 if self._wheel[i] > 0 else -120
                self.session.pointer(held | bit, x, y)
                self.session.pointer(held, x, y)
        e.accept()

    # -- keyboard
    def keyPressEvent(self, e):
        if self.session is None:
            return
        sym = keysym_for(e.key(), e.text(), bool(e.modifiers() & Qt.ShiftModifier))
        if not sym:
            return
        code = self._native_code(e)
        if not e.isAutoRepeat():
            self._keys[code] = sym
        self.session.key(self._keys.get(code, sym), True)

    def keyReleaseEvent(self, e):
        if self.session is None or e.isAutoRepeat():
            return
        sym = self._keys.pop(self._native_code(e), 0) or \
            keysym_for(e.key(), e.text(), bool(e.modifiers() & Qt.ShiftModifier))
        if sym:
            self.session.key(sym, False)

    def release_keys(self):
        if self.session is not None:
            for sym in self._keys.values():
                self.session.key(sym, False)
        self._keys.clear()

    def send_keys(self, *scancodes):
        if self.session is None:
            return
        syms = [SCANCODE_KEYSYMS[sc] for sc in scancodes]
        for sym in syms:
            self.session.key(sym, True)
        for sym in reversed(syms):
            self.session.key(sym, False)
        self.setFocus()


# ------------------------------------------------------------------ tab
class VNCTab(NativeRDPTab):
    """A VNC screen in a tab: the RDP tab's bar, full screen and clipboard, VNC connection."""

    protocol = "vnc"
    view_class = VNCView

    def __init__(self, main, host: dict, creds: dict):
        super().__init__(main, host, creds)
        self.opts["redirect_clipboard"] = True
        self.btn_full.setToolTip(self.btn_full.toolTip().replace("remote desktop", "remote screen"))

    def connect_session(self):
        if self.creds.get("_cleared") and self.main is not None and self.main.vault.is_unlocked:
            fresh = self.main._resolve_creds(self.host)  # after a lock or a refused password
            if fresh is None:
                self._set_state("disconnected", "Not connected")
                self._show_message("Reconnect cancelled.\n\nClick Reconnect to try again.")
                return
            self.creds = fresh
        h, c = self.host, self.creds
        username = c.get("username") or ""
        password = c.get("password") or self._typed_pw or ""
        if not password:
            pw, ok = QInputDialog.getText(self, "Password", f"VNC password for {h['name']}:",
                                          QLineEdit.Password)
            if not ok:
                self._set_state("disconnected", "Not connected")
                self._show_message("Connection cancelled.\n\nClick Reconnect to try again.")
                return
            self._typed_pw = password = pw  # kept only for this tab's lifetime
        port = int(h.get("port") or DEFAULT_PORT)
        s = VNCSession(h["host"], port, username, password)
        self.session = s
        self._user_stopped = False
        s.state.connect(self._on_state)
        s.finished.connect(lambda err, sess=s: self._on_vnc_finished(sess, err))
        s.clipboard.connect(self._on_remote_clipboard)
        s.logged.connect(self._log)
        self.view.attach(s)
        self._set_state("connecting", f"Connecting to {h['host']}...")
        self._show_message(f"Connecting to {h['host']}...")
        self._log(f"=== VNC to {h['host']}:{port}")
        s.start()

    def _on_state(self, st):
        super()._on_state(st)
        if st == STATE_CONNECTED:
            QTimer.singleShot(0, self._send_clipboard_now)

    def _send_clipboard_now(self):
        self._local_clipboard_changed()  # what's on the clipboard now, like the RDP tab

    def _on_vnc_finished(self, sess: VNCSession, err: str):
        if sess is not self.session:
            return  # an older session that was replaced by Reconnect
        self.session = None
        self.view.attach(None)
        self._log(f"session ended{': ' + err if err else ''}")
        if sess.auth_failed:
            self._typed_pw = None  # don't try the same password again on Reconnect
            self.forget_secrets()
        if self._user_stopped:
            text = "Disconnected."
        elif self._state == "connecting":
            text = f"Could not connect to {self.host['host']}." + (f"\n{err}" if err else "")
        else:
            text = f"The connection was lost.\n{err}" if err else "Session ended."
        self._set_state("disconnected", "Disconnected")
        self._show_message(f"{text}\n\nClick Reconnect to connect again.")

    def _apply_resolution(self):
        pass  # VNC can't resize the remote screen; the view scales it to fit instead
