"""Embedded RDP session in a tab on macOS and Linux, drawn by FreeRDP.

The Windows tab hosts Microsoft's ActiveX control, which only exists on Windows. Here a
small native helper (native/rvrdp.c, built by build_native.sh against the FreeRDP 3 client
library) runs the RDP connection and decodes the remote desktop into memory; this module
draws it into a Qt widget and sends mouse, keyboard and clipboard back. The password goes
straight to FreeRDP in memory; nothing is written to disk.

If the helper or FreeRDP is missing, available() is False and RDP opens in a separate
window instead (see rdp.py).
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import CFUNCTYPE, POINTER, Structure, c_char_p, c_int, c_uint, c_void_p

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPushButton, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from .platform_utils import IS_MAC, IS_WINDOWS, rdp_log as log, shortcut_label
from .rdp import DEFAULT_RDP_OPTIONS
from .rdp_tab import _scale_factors
from .theme import C, line_icon
from .secure_clipboard import holds_secret

HERE = os.path.dirname(os.path.abspath(__file__))
LIB_PATH = os.path.join(HERE, "native", "librvrdp.dylib" if IS_MAC else "librvrdp.so")
ABI_VERSION = 4
BUILD_HINT = ("run build_native.sh after 'brew install freerdp'" if IS_MAC
              else "install the FreeRDP 3 development package (e.g. freerdp3-dev) and run build_native.sh")

STATE_CONNECTING, STATE_CONNECTED, STATE_RECONNECTING = 1, 2, 3
CURSOR_IMAGE, CURSOR_HIDDEN, CURSOR_DEFAULT = 0, 1, 2
FLAG_CLIPBOARD, FLAG_ADMIN, FLAG_DRIVE, FLAG_AUDIO, FLAG_LEGACY_SECURITY = 1, 2, 4, 8, 16

# RDP mouse flags (MS-RDPBCGR 2.2.8.1.1.3.1.1.3)
PTR_FLAGS_HWHEEL, PTR_FLAGS_WHEEL, PTR_FLAGS_MOVE = 0x0400, 0x0200, 0x0800
PTR_FLAGS_DOWN, PTR_FLAGS_BUTTON1, PTR_FLAGS_BUTTON2, PTR_FLAGS_BUTTON3 = 0x8000, 0x1000, 0x2000, 0x4000
PTR_XFLAGS_DOWN, PTR_XFLAGS_BUTTON1, PTR_XFLAGS_BUTTON2 = 0x8000, 0x0001, 0x0002
BUTTONS = {Qt.LeftButton: (PTR_FLAGS_BUTTON1, False), Qt.RightButton: (PTR_FLAGS_BUTTON2, False),
           Qt.MiddleButton: (PTR_FLAGS_BUTTON3, False), Qt.BackButton: (PTR_XFLAGS_BUTTON1, True),
           Qt.ForwardButton: (PTR_XFLAGS_BUTTON2, True)}

# RDP scan codes (0x100 = extended key)
SC_LCTRL, SC_LSHIFT, SC_LALT, SC_ESC, SC_DELETE, SC_LWIN, SC_R = 0x1D, 0x2A, 0x38, 0x01, 0x153, 0x15B, 0x13
# macOS virtual key codes that are handled specially
KVK_COMMAND, KVK_RIGHT_COMMAND, KVK_CAPS_LOCK, KVK_FUNCTION = 0x37, 0x36, 0x39, 0x3F

KBD_SYNC_NUM_LOCK, KBD_SYNC_CAPS_LOCK = 0x02, 0x04

# Session end codes that just mean "the session ended normally"
# FreeRDP errors meaning the username or password was refused
AUTH_FAILED = ("AUTHENTICATION_FAILED", "LOGON_FAILURE", "WRONG_PASSWORD", "PASSWORD_")
NORMAL_END = {"FREERDP_ERROR_SUCCESS", "FREERDP_ERROR_RPC_INITIATED_DISCONNECT",
              "FREERDP_ERROR_RPC_INITIATED_LOGOFF", "FREERDP_ERROR_RPC_INITIATED_DISCONNECT_BYUSER",
              "FREERDP_ERROR_LOGOFF_BY_USER", "FREERDP_ERROR_CONNECT_CANCELLED"}

PAINT_CB = CFUNCTYPE(None, c_int, c_int, c_int, c_int)
RESIZE_CB = CFUNCTYPE(None, c_int, c_int)
STATE_CB = CFUNCTYPE(None, c_int)
CERT_CHANGED, CERT_MISMATCH = 1, 2  # flags passed to the certificate callback
VERIFY_CB = CFUNCTYPE(c_uint, c_char_p, c_int, c_char_p, c_char_p, c_char_p, c_char_p, c_int)
CURSOR_CB = CFUNCTYPE(None, c_int, c_int, c_int, c_int, c_int, c_void_p)
TEXT_CB = CFUNCTYPE(None, c_char_p)


class _Callbacks(Structure):
    _fields_ = [("on_paint", PAINT_CB), ("on_resize", RESIZE_CB), ("on_state", STATE_CB),
                ("on_verify_cert", VERIFY_CB), ("on_cursor", CURSOR_CB),
                ("on_clipboard", TEXT_CB), ("on_log", TEXT_CB)]


# ------------------------------------------------------------------ library loading
_lib = None
_load_error = ""


def _load():
    global _lib, _load_error
    if _lib is not None or _load_error:
        return _lib
    if IS_WINDOWS:
        _load_error = "only used on macOS and Linux"
        return None
    if not os.path.exists(LIB_PATH):
        _load_error = f"the RDP tab helper isn't built ({BUILD_HINT})"
        return None
    try:
        lib = ctypes.CDLL(LIB_PATH)
    except OSError as e:
        _load_error = f"FreeRDP couldn't be loaded ({e}); {BUILD_HINT}"
        return None
    if lib.rv_abi_version() != ABI_VERSION:
        _load_error = "the RDP tab helper is out of date (run build_native.sh)"
        return None
    sigs = {
        "rv_new": (c_void_p, [POINTER(_Callbacks)]),
        "rv_configure": (c_int, [c_void_p, c_char_p, c_int, c_char_p, c_char_p, c_char_p,
                                 c_int, c_int, c_int, c_int, c_uint, c_char_p]),
        "rv_run": (c_uint, [c_void_p]),
        "rv_stop": (None, [c_void_p]),
        "rv_free": (None, [c_void_p]),
        "rv_frame_lock": (c_void_p, [c_void_p, POINTER(c_int), POINTER(c_int)]),
        "rv_frame_unlock": (None, [c_void_p]),
        "rv_request_resize": (None, [c_void_p, c_int, c_int, c_int, c_int]),
        "rv_set_clipboard": (None, [c_void_p, c_char_p]),
        "rv_mouse": (c_int, [c_void_p, c_uint, c_int, c_int]),
        "rv_mouse_extended": (c_int, [c_void_p, c_uint, c_int, c_int]),
        "rv_wheel": (c_int, [c_void_p, c_uint]),
        "rv_key_mac": (c_int, [c_void_p, c_uint, c_int, c_int]),
        "rv_key_x11": (c_int, [c_void_p, c_uint, c_int, c_int]),
        "rv_key_scancode": (c_int, [c_void_p, c_uint, c_int]),
        "rv_sync_locks": (c_int, [c_void_p, c_uint]),
        "rv_error_string": (c_char_p, [c_uint]),
        "rv_error_name": (c_char_p, [c_uint]),
        "rv_freerdp_versions": (c_char_p, []),
    }
    for name, (res, args) in sigs.items():
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = res, args
    _lib = lib
    return lib


_cg = None


def caps_lock_on() -> bool:
    """The Mac's real Caps Lock state (Qt doesn't report it). Only meaningful on macOS."""
    global _cg
    if not IS_MAC:
        return False
    try:
        if _cg is None:
            _cg = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            _cg.CGEventSourceFlagsState.restype = ctypes.c_uint64
            _cg.CGEventSourceFlagsState.argtypes = [ctypes.c_int32]
        return bool(_cg.CGEventSourceFlagsState(1) & 0x10000)  # HID system state, alpha shift
    except (OSError, AttributeError):
        return False


def available() -> bool:
    return _load() is not None


def unavailable_reason() -> str:
    _load()
    return _load_error


def freerdp_versions() -> tuple[str, str]:
    """(version the helper was built against, version loaded now)."""
    built, _, running = _load().rv_freerdp_versions().decode().partition("/")
    return built, running


def error_text(code: int) -> tuple[str, str]:
    """(name, description) for a FreeRDP error code."""
    lib = _load()
    name = (lib.rv_error_name(code) or b"").decode(errors="replace")
    desc = (lib.rv_error_string(code) or b"").decode(errors="replace")
    return name, desc


# ------------------------------------------------------------------------- session
_live: set["FreeRDPSession"] = set()  # sessions whose RDP thread is still running


def shutdown_all(timeout: float = 3.0):
    """Stop every session and give their threads a moment to disconnect (call on app exit)."""
    sessions = list(_live)
    for s in sessions:
        s.stop()
    for s in sessions:
        if s.thread is not None:
            s.thread.join(timeout / max(1, len(sessions)))
            if not s.thread.is_alive():
                s.release()


class FreeRDPSession(QObject):
    """One connection. Callbacks arrive on the RDP thread and are turned into Qt signals."""

    painted = Signal()
    resized = Signal(int, int)
    state = Signal(int)
    finished = Signal(int)
    cursor = Signal(int, int, int, int, int, bytes)
    clipboard = Signal(str)
    logged = Signal(str)
    cert_prompt = Signal(object)

    def __init__(self):
        super().__init__()  # no parent: it must outlive its tab until the thread ends
        self.lib = _load()
        self._dirty = None  # union of changed rects since the view last repainted
        self._dirty_lock = threading.Lock()
        self._cert_reply = None
        self._cert_lock = threading.Lock()
        self.thread = None
        self.stopping = False
        self._cbs = _Callbacks(PAINT_CB(self._on_paint), RESIZE_CB(self._on_resize),
                               STATE_CB(self._on_state), VERIFY_CB(self._on_verify),
                               CURSOR_CB(self._on_cursor), TEXT_CB(self._on_clipboard),
                               TEXT_CB(self._on_log))
        self.h = self.lib.rv_new(ctypes.byref(self._cbs))
        if not self.h:
            raise RuntimeError("FreeRDP could not create a session")

    # -- RDP thread callbacks (keep them short; never touch widgets here)
    def _on_paint(self, x, y, w, h):
        with self._dirty_lock:
            first = self._dirty is None
            r = QRect(x, y, w, h)
            self._dirty = r if first else self._dirty.united(r)
        if first:
            self.painted.emit()

    def take_dirty(self) -> QRect | None:
        with self._dirty_lock:
            r, self._dirty = self._dirty, None
        return r

    def _on_resize(self, w, h):
        self.resized.emit(w, h)

    def _on_state(self, st):
        self.state.emit(st)

    def _on_verify(self, host, port, cn, subject, issuer, fingerprint, flags):
        reply = {"event": threading.Event(), "result": 0, "host": (host or b"").decode(errors="replace"),
                 "port": port, "common_name": (cn or b"").decode(errors="replace"),
                 "subject": (subject or b"").decode(errors="replace"),
                 "issuer": (issuer or b"").decode(errors="replace"),
                 "fingerprint": (fingerprint or b"").decode(errors="replace"),
                 "changed": bool(flags & CERT_CHANGED), "mismatch": bool(flags & CERT_MISMATCH)}
        with self._cert_lock:
            if self.stopping:
                return 0
            self._cert_reply = reply
        self.cert_prompt.emit(reply)
        # the UI thread answers; stop() cancels. The timeout is a backstop in case the
        # question never gets shown (its tab was closed first).
        while not reply["event"].wait(0.5):
            if self.stopping:
                break
        self._cert_reply = None
        return 0 if self.stopping else int(reply["result"])

    def _on_cursor(self, kind, w, h, hx, hy, data):
        pixels = ctypes.string_at(data, w * h * 4) if (kind == CURSOR_IMAGE and data) else b""
        self.cursor.emit(kind, w, h, hx, hy, pixels)

    def _on_clipboard(self, text):
        self.clipboard.emit((text or b"").decode("utf-8", errors="replace"))

    def _on_log(self, msg):
        self.logged.emit((msg or b"").decode(errors="replace"))

    # -- control (UI thread)
    def configure(self, **kw) -> bool:
        enc = lambda s: (s or "").encode("utf-8")  # noqa: E731
        return self.lib.rv_configure(self.h, enc(kw["host"]), int(kw["port"]), enc(kw["username"]),
                                     enc(kw["domain"]), enc(kw["password"]), int(kw["width"]),
                                     int(kw["height"]), int(kw["desktop_scale"]),
                                     int(kw["device_scale"]), int(kw["flags"]),
                                     enc(kw.get("drive_path"))) == 0

    def start(self):
        _live.add(self)
        self.thread = threading.Thread(target=self._run, name="freerdp", daemon=True)
        self.thread.start()

    def _run(self):
        code = self.lib.rv_run(self.h)
        self.finished.emit(int(code))

    def stop(self):
        with self._cert_lock:
            if self.stopping:
                return
            self.stopping = True
            reply = self._cert_reply
        if reply is not None:
            reply["result"] = 0
            reply["event"].set()
        self.lib.rv_stop(self.h)

    def release(self):
        """Free the native session once the RDP thread has finished."""
        if self.h:
            self.lib.rv_free(self.h)
            self.h = None
        _live.discard(self)

    # input and requests are safe to call from the UI thread
    def mouse(self, flags, x, y, extended=False):
        if self.h and not self.stopping:
            (self.lib.rv_mouse_extended if extended else self.lib.rv_mouse)(self.h, flags, x, y)

    def wheel(self, flags):
        if self.h and not self.stopping:
            self.lib.rv_wheel(self.h, flags)

    def key_mac(self, keycode, down, repeat=False):
        if self.h and not self.stopping:
            self.lib.rv_key_mac(self.h, keycode, int(down), int(repeat))

    def key_native(self, e_code, down, repeat=False):
        """A key as Qt reported it: macOS virtual key code, or X11 keycode on Linux."""
        if self.h and not self.stopping:
            (self.lib.rv_key_mac if IS_MAC else self.lib.rv_key_x11)(self.h, e_code, int(down), int(repeat))

    def key_scancode(self, scancode, down):
        if self.h and not self.stopping:
            self.lib.rv_key_scancode(self.h, scancode, int(down))

    def sync_locks(self):
        """macOS: match the remote Caps Lock to the Mac's; Num Lock stays on (Mac keypads type
        digits). Linux reports Caps Lock as a normal key press, so nothing to do there."""
        if IS_MAC and self.h and not self.stopping:
            self.lib.rv_sync_locks(self.h, KBD_SYNC_NUM_LOCK | (KBD_SYNC_CAPS_LOCK if caps_lock_on() else 0))

    def request_resize(self, w, h, desktop_scale, device_scale):
        if self.h and not self.stopping:
            self.lib.rv_request_resize(self.h, w, h, desktop_scale, device_scale)

    def set_clipboard(self, text: str | None):
        if self.h and not self.stopping:
            self.lib.rv_set_clipboard(self.h, text.encode("utf-8") if text else None)


# ---------------------------------------------------------------------------- view
class RDPView(QWidget):
    """Draws the remote desktop (scaled to fit) and forwards mouse and keyboard input."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.session: FreeRDPSession | None = None
        self.frame_size = (0, 0)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WA_InputMethodEnabled, False)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._pressed_keys: set[int] = set()
        self._wheel = [0.0, 0.0]

    def attach(self, session: FreeRDPSession | None):
        self.release_keys()
        old = self.session
        if old is not None:
            for sig, slot in ((old.painted, self._on_painted), (old.resized, self._on_resized),
                              (old.cursor, self._on_cursor)):
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self.session = session
        self.frame_size = (0, 0)
        self.unsetCursor()
        if session is not None:
            session.painted.connect(self._on_painted)
            session.resized.connect(self._on_resized)
            session.cursor.connect(self._on_cursor)
        self.update()

    # -- geometry
    def view_rect(self) -> QRectF:
        """Where the desktop is drawn: scaled to fit, keeping its aspect ratio, centred."""
        fw, fh = self.frame_size
        if not fw or not fh:
            return QRectF()
        s = min(self.width() / fw, self.height() / fh)
        w, h = fw * s, fh * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _to_remote(self, pos: QPointF) -> tuple[int, int]:
        r = self.view_rect()
        fw, fh = self.frame_size
        if r.isEmpty():
            return 0, 0
        x = (pos.x() - r.x()) * fw / r.width()
        y = (pos.y() - r.y()) * fh / r.height()
        return max(0, min(fw - 1, int(x))), max(0, min(fh - 1, int(y)))

    # -- drawing
    def _on_resized(self, w, h):
        self.frame_size = (w, h)
        self.update()

    def _on_painted(self):
        if self.session is None:
            return
        r = self.session.take_dirty()
        if r is None:
            return
        fw, fh = self.frame_size
        vr = self.view_rect()
        if not fw or vr.isEmpty():
            self.update()
            return
        sx, sy = vr.width() / fw, vr.height() / fh
        self.update(QRectF(vr.x() + r.x() * sx, vr.y() + r.y() * sy,
                           r.width() * sx, r.height() * sy).toAlignedRect().adjusted(-1, -1, 1, 1))

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(e.rect(), Qt.black)
        s = self.session
        if s is None or not s.h:
            return
        w, h = c_int(), c_int()
        ptr = s.lib.rv_frame_lock(s.h, ctypes.byref(w), ctypes.byref(h))
        try:
            if not ptr or not w.value or not h.value:
                return
            fw, fh = w.value, h.value
            if (fw, fh) != self.frame_size:
                self.frame_size = (fw, fh)
            buf = (ctypes.c_ubyte * (fw * fh * 4)).from_address(ptr)
            img = QImage(buf, fw, fh, fw * 4, QImage.Format_RGB32)
            vr = self.view_rect()
            target = vr.intersected(QRectF(e.rect()))
            if target.isEmpty():
                return
            sx, sy = fw / vr.width(), fh / vr.height()
            source = QRectF((target.x() - vr.x()) * sx, (target.y() - vr.y()) * sy,
                            target.width() * sx, target.height() * sy)
            native = abs(vr.width() * self.devicePixelRatioF() - fw) < 1
            p.setRenderHint(QPainter.SmoothPixmapTransform, not native)
            p.drawImage(target, img, source)
        finally:
            s.lib.rv_frame_unlock(s.h)

    def _on_cursor(self, kind, w, h, hx, hy, pixels):
        if kind == CURSOR_HIDDEN:
            self.setCursor(Qt.BlankCursor)
        elif kind == CURSOR_DEFAULT or not pixels:
            self.setCursor(Qt.ArrowCursor)
        else:
            img = QImage(pixels, w, h, w * 4, QImage.Format_ARGB32).copy()
            pm = QPixmap.fromImage(img)
            vr = self.view_rect()
            scale = (self.frame_size[0] / vr.width()) if not vr.isEmpty() else self.devicePixelRatioF()
            scale = max(0.25, scale)
            pm.setDevicePixelRatio(scale)
            self.setCursor(QCursor(pm, int(hx / scale), int(hy / scale)))

    # -- mouse
    def mouseMoveEvent(self, e):
        if self.session is not None:
            x, y = self._to_remote(e.position())
            self.session.mouse(PTR_FLAGS_MOVE, x, y)

    def _button(self, e, down: bool):
        if self.session is None or e.button() not in BUTTONS:
            return
        flag, extended = BUTTONS[e.button()]
        x, y = self._to_remote(e.position())
        if down:
            flag |= PTR_XFLAGS_DOWN if extended else PTR_FLAGS_DOWN
        self.session.mouse(flag, x, y, extended)

    def mousePressEvent(self, e):
        self.setFocus()
        self._button(e, True)

    def mouseReleaseEvent(self, e):
        self._button(e, False)

    def mouseDoubleClickEvent(self, e):
        self._button(e, True)  # the remote side detects double clicks itself

    def wheelEvent(self, e):
        if self.session is None:
            return
        d = e.angleDelta()
        for i, (delta, base) in enumerate(((d.y(), PTR_FLAGS_WHEEL), (-d.x(), PTR_FLAGS_HWHEEL))):
            self._wheel[i] += delta
            while abs(self._wheel[i]) >= 1:
                v = int(max(-255, min(255, self._wheel[i])))
                self._wheel[i] -= v
                self.session.wheel(base | (v & 0x1FF))  # 9-bit two's complement rotation
        e.accept()

    # -- keyboard
    @staticmethod
    def _native_code(e) -> int:
        return e.nativeVirtualKey() if IS_MAC else e.nativeScanCode()

    def event(self, e):
        if e.type() == e.Type.ShortcutOverride:
            mods = e.modifiers()
            if IS_MAC:
                # keys without Cmd belong to the remote PC; Cmd combinations stay with
                # Nexus's shortcuts first, and are sent as Ctrl+key if no shortcut uses them
                app_key = bool(mods & Qt.ControlModifier)
            else:
                # everything goes to the remote PC except Ctrl+Shift+<key> (Nexus's shortcuts)
                app_key = bool(mods & Qt.ControlModifier) and bool(mods & Qt.ShiftModifier)
            if not app_key:
                e.accept()
                return True
        return super().event(e)

    def focusNextPrevChild(self, _next):
        return False  # Tab goes to the remote PC

    def keyPressEvent(self, e):
        s = self.session
        if s is None:
            return
        code = self._native_code(e)
        if IS_MAC:
            if code in (KVK_COMMAND, KVK_RIGHT_COMMAND, KVK_FUNCTION):
                return
            if code == KVK_CAPS_LOCK:  # macOS reports Caps Lock as on/off, so sync the state instead
                s.sync_locks()
                return
            if e.modifiers() & Qt.ControlModifier:  # Cmd+key -> Ctrl+key, like Windows App
                s.key_scancode(SC_LCTRL, True)
                s.key_native(code, True)
                s.key_native(code, False)
                s.key_scancode(SC_LCTRL, False)
                return
        if not e.isAutoRepeat():
            self._pressed_keys.add(code)
        s.key_native(code, True, e.isAutoRepeat())

    def keyReleaseEvent(self, e):
        s = self.session
        code = self._native_code(e)
        if s is None or e.isAutoRepeat():
            return
        if IS_MAC and code == KVK_CAPS_LOCK:
            s.sync_locks()
            return
        if code in self._pressed_keys:
            self._pressed_keys.discard(code)
            s.key_native(code, False)
        elif not IS_MAC or (code not in (KVK_COMMAND, KVK_RIGHT_COMMAND, KVK_FUNCTION) and not (
                e.modifiers() & Qt.ControlModifier)):
            s.key_native(code, False)  # e.g. a modifier pressed before the view had focus

    def release_keys(self):
        """Let go of any keys still held on the remote side (focus moved away mid-press)."""
        if self.session is not None:
            for code in self._pressed_keys:
                self.session.key_native(code, False)
        self._pressed_keys.clear()

    def focusOutEvent(self, e):
        self.release_keys()
        super().focusOutEvent(e)

    def focusInEvent(self, e):
        if self.session is not None:
            self.session.sync_locks()  # Caps Lock may have changed while another app had focus
        super().focusInEvent(e)

    def send_keys(self, *scancodes):
        """Press the given scan codes in order, then release them in reverse."""
        if self.session is None:
            return
        for sc in scancodes:
            self.session.key_scancode(sc, True)
        for sc in reversed(scancodes):
            self.session.key_scancode(sc, False)
        self.setFocus()


# ----------------------------------------------------------------------------- tab
FULLSCREEN_KEY = "Ctrl+Shift+Return"  # Cmd+Shift+Return on a Mac (Qt maps Ctrl to Cmd)


class FullScreenBar(QWidget):
    """A small bar that drops down from the top edge in full screen (like the Remote Desktop
    connection bar): the host name, Exit full screen and Disconnect. It floats over the
    remote desktop, so showing it doesn't resize the desktop."""

    def __init__(self, tab: "NativeRDPTab", parent: QWidget):
        super().__init__(parent)
        self.setObjectName("fsBar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(f"#fsBar {{ background: {C['surface']}; border: 1px solid {C['border']};"
                           " border-top: none; border-bottom-left-radius: 8px;"
                           " border-bottom-right-radius: 8px; }")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 4, 6, 6)
        lay.setSpacing(6)
        self.title = QLabel(tab.host.get("name", ""))
        self.title.setStyleSheet("font-weight: 600;")
        lay.addWidget(self.title)
        self.hint = QLabel(shortcut_label(FULLSCREEN_KEY.replace("Return", "Enter")))
        self.hint.setStyleSheet(f"color: {C['muted']};")
        lay.addWidget(self.hint)
        keys = QToolButton()
        keys.setText("Send keys")
        keys.setPopupMode(QToolButton.InstantPopup)
        keys.setMenu(tab.btn_keys.menu())
        exit_btn = QPushButton(line_icon("fullscreen", C["text"], 14), " Exit full screen")
        exit_btn.clicked.connect(tab.leave_fullscreen)
        disc = QPushButton(line_icon("power", C["text"], 14), " Disconnect")
        disc.clicked.connect(tab.close_session)
        for b in (keys, exit_btn, disc):
            b.setFocusPolicy(Qt.NoFocus)  # keyboard stays with the remote desktop
            lay.addWidget(b)
        self.hide()

    def place(self):
        self.adjustSize()
        p = self.parentWidget()
        self.move(max(0, (p.width() - self.width()) // 2), 0)
        self.raise_()


class NativeRDPTab(QWidget):
    """Same interface as rdp_tab.RDPTab, used by the main window on macOS and Linux."""

    protocol = "rdp"
    view_class = RDPView  # vnc.VNCTab draws with its own view

    def __init__(self, main, host: dict, creds: dict):
        super().__init__()
        self.main, self.host, self.creds = main, host, creds
        self._typed_pw: str | None = None
        self._fullscreen = False
        self._fs_reveal_until = 0.0  # show the full-screen bar until then, wherever the mouse is
        self._fs_away_since = None
        self.opts = dict(DEFAULT_RDP_OPTIONS, **(host.get("rdp") or {}))
        self.session: FreeRDPSession | None = None
        self._state = "idle"  # idle | connecting | connected | disconnected
        self._user_stopped = False
        self._last_remote_clip = None
        self._sent_size = None
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(400)
        self._resize_timer.timeout.connect(self._apply_resolution)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.bar = bar = QWidget()
        bar.setObjectName("rdpbar")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 5, 8, 5)
        bl.setSpacing(6)
        self.status = QLabel()
        self.status.setWordWrap(True)
        bl.addWidget(self.status, 1)
        self.btn_keys = QToolButton()
        self.btn_keys.setText("Send keys")
        self.btn_keys.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_keys.setIcon(line_icon("prompt", C["text"], 14))
        self.btn_keys.setPopupMode(QToolButton.InstantPopup)
        keys = QMenu(self.btn_keys)
        keys.addAction("Ctrl+Alt+Del", lambda: self.view.send_keys(SC_LCTRL, SC_LALT, SC_DELETE))
        keys.addAction("Windows key (Start menu)", lambda: self.view.send_keys(SC_LWIN))
        keys.addAction("Windows+R (Run)", lambda: self.view.send_keys(SC_LWIN, SC_R))
        keys.addAction("Task Manager (Ctrl+Shift+Esc)",
                       lambda: self.view.send_keys(SC_LCTRL, SC_LSHIFT, SC_ESC))
        self.btn_keys.setMenu(keys)
        self.btn_full = QPushButton(line_icon("fullscreen", C["text"], 14), " Full screen")
        self.btn_full.setToolTip(shortcut_label(f"Show only the remote desktop ({FULLSCREEN_KEY.replace('Return', 'Enter')})"))
        self.btn_full.clicked.connect(self.go_fullscreen)
        self.btn_conn = QPushButton(line_icon("power", C["text"], 14), " Disconnect")
        self.btn_conn.clicked.connect(self._toggle_connection)
        for b in (self.btn_keys, self.btn_full, self.btn_conn):
            b.setFocusPolicy(Qt.NoFocus)
            bl.addWidget(b)
        lay.addWidget(bar)

        self.holder = QWidget()
        self.holder.setObjectName("rdpHolder")
        self.holder.setStyleSheet("#rdpHolder { background: #000; }")  # not its children (the full-screen bar)
        self.holder.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.hl = QVBoxLayout(self.holder)
        self.hl.setContentsMargins(0, 0, 0, 0)
        self.view = self.view_class()
        self.view.hide()
        self.hl.addWidget(self.view)
        self.message = QLabel()
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setObjectName("rdpMessage")
        self.hl.addWidget(self.message)
        lay.addWidget(self.holder, 1)
        self.fs_bar = FullScreenBar(self, self.holder)
        self._fs_timer = QTimer(self)
        self._fs_timer.setInterval(150)
        self._fs_timer.timeout.connect(self._fs_track_mouse)

        QApplication.clipboard().dataChanged.connect(self._local_clipboard_changed)
        self._set_state("idle", "")

    # ------------------------------------------------------------ state/UI
    @property
    def is_connected(self) -> bool:
        return self._state in ("connecting", "connected")

    @property
    def ax(self):  # the widget that takes keyboard focus (name kept from the Windows tab)
        return self.view

    def _log(self, msg: str):
        log(f"[{self.host.get('name')}] {msg}")

    def _set_state(self, state: str, text: str):
        self._state = state
        self.status.setText(text)
        self.btn_conn.setText(" Disconnect" if state in ("connecting", "connected") else " Reconnect")
        self.btn_full.setEnabled(state == "connected")
        self.btn_keys.setEnabled(state == "connected")
        if state != "connected" and self._fullscreen:
            self.leave_fullscreen()  # show the message (and Reconnect) in the normal window
        if self.main is not None:
            self.main.set_tab_state(self, connected=(state == "connected"))

    def _show_message(self, text: str):
        self.view.hide()
        self.message.setText(text)
        self.message.show()

    def _toggle_connection(self):
        if self.is_connected:
            self.close_session()
        else:
            self.reconnect()

    def _desktop_size(self) -> tuple[int, int]:
        dpr = self.devicePixelRatioF() or 1.0
        w = int(self.holder.width() * dpr) & ~1  # width must be even
        h = int(self.holder.height() * dpr)
        return max(640, min(8192, w)), max(480, min(8192, h))

    # ----------------------------------------------------------- connecting
    def connect_session(self):
        if self.creds.get("_cleared") and self.main is not None and self.main.vault.is_unlocked:
            # after a lock, or a rejected password: fetch the credential from the vault again
            # (it may have been edited), or ask if the host has none saved
            fresh = self.main._resolve_creds(self.host)
            if fresh is None:
                self._set_state("disconnected", "Not connected")
                self._show_message("Reconnect cancelled.\n\nClick Reconnect to try again.")
                return
            self.creds = fresh
        h, c, o = self.host, self.creds, self.opts
        password = c.get("password") or self._typed_pw or ""
        if not password:
            pw, ok = QInputDialog.getText(self, "Password",
                                          f"Password for {c.get('username') or 'user'} @ {h['name']}:",
                                          QLineEdit.Password)
            if not ok:
                self._set_state("disconnected", "Not connected")
                self._show_message("Connection cancelled.\n\nClick Reconnect to try again.")
                return
            self._typed_pw = password = pw  # kept only for this tab's lifetime
        username = c.get("username") or ""
        domain = c.get("domain") or ""
        if "\\" in username:
            domain, username = username.split("\\", 1)

        try:
            s = FreeRDPSession()
        except RuntimeError as e:
            self._set_state("disconnected", "Not connected")
            self._show_message(str(e))
            return
        dpr = self.devicePixelRatioF() or 1.0
        desk, dev = _scale_factors(dpr)
        w, hh = self._desktop_size()
        flags = (FLAG_CLIPBOARD if o["redirect_clipboard"] else 0) | \
                (FLAG_ADMIN if o["admin_session"] else 0) | \
                (FLAG_DRIVE if o["redirect_drives"] else 0) | FLAG_AUDIO | \
                (FLAG_LEGACY_SECURITY if o.get("legacy_security") else 0)
        if not s.configure(host=h["host"], port=h.get("port", 3389), username=username, domain=domain,
                           password=password, width=w, height=hh, desktop_scale=desk,
                           device_scale=dev, flags=flags, drive_path=os.path.expanduser("~")):
            s.release()
            self._set_state("disconnected", "Not connected")
            self._show_message("FreeRDP rejected the connection settings.")
            return

        self.session = s
        self._user_stopped = False
        self._sent_size = ((w, hh), desk)
        s.state.connect(self._on_state)
        s.finished.connect(lambda code, sess=s: self._on_finished(sess, code))
        s.cert_prompt.connect(self._on_cert_prompt)
        s.clipboard.connect(self._on_remote_clipboard)
        s.logged.connect(self._log)
        self.view.attach(s)
        if o["redirect_clipboard"] and not holds_secret():
            text = QApplication.clipboard().text()
            if text:
                s.set_clipboard(text.replace("\r\n", "\n").replace("\n", "\r\n"))
        self._set_state("connecting", f"Connecting to {h['host']}...")
        self._show_message(f"Connecting to {h['host']}...")
        built, running = freerdp_versions()
        self._log(f"=== connecting to {h['host']}:{h.get('port', 3389)} via FreeRDP {running} "
                  f"(dpr {dpr:.2f}, desktop {w}x{hh} @ {desk}%)")
        if built.split(".")[:2] != running.split(".")[:2]:
            self._log(f"note: helper was built for FreeRDP {built}; if tabs misbehave, run build_native.sh")
        s.start()

    def _on_state(self, st):
        if st == STATE_RECONNECTING and self._state == "connected":
            self._log("connection dropped, reconnecting")
            self.status.setText(f"Connection to {self.host['host']} lost - reconnecting...")
        elif st == STATE_CONNECTED and self._state == "connected":
            self._log("reconnected")
            self.status.setText(f"Connected to {self.host['host']}")
        elif st == STATE_CONNECTED and self._state == "connecting":
            self._log("connected")
            self._set_state("connected", f"Connected to {self.host['host']}")
            self.message.hide()
            self.view.show()
            self.view.setFocus()
            QTimer.singleShot(1500, self._apply_resolution)

    def _on_finished(self, sess: FreeRDPSession, code: int):
        sess.release()
        if sess is not self.session:
            return  # an older session that was replaced by Reconnect
        self.session = None
        self.view.attach(None)
        name, desc = error_text(code) if code else ("FREERDP_ERROR_SUCCESS", "")
        self._log(f"session ended: {code:#x} {name} {desc}")
        if any(k in name for k in AUTH_FAILED):
            # don't try the same password again on Reconnect
            self._typed_pw = None
            self.forget_secrets()
        if self._user_stopped:
            text = "Disconnected."
        elif name in NORMAL_END:
            text = "Session ended."
        else:
            text = f"Could not connect to {self.host['host']}." if self._state == "connecting" \
                else "The connection was lost."
            if desc:
                text += f"\n{desc}"
            if "SECURITY_NEGO" in name and not self.opts.get("legacy_security"):
                text += ("\n\nIf this is a very old server, or one set to use 'RDP' security, edit "
                         "the host and tick 'Allow legacy RDP security'.")
        self._set_state("disconnected", "Disconnected")
        self._show_message(f"{text}\n\nClick Reconnect to connect again.")

    def _on_cert_prompt(self, reply: dict):
        if reply["event"].is_set():
            return  # its session was stopped (tab closed, Reconnect) before this could be asked
        if reply["changed"]:
            icon, title = QMessageBox.Warning, "Server certificate has CHANGED"
            intro = (f"The certificate of {reply['host']} is different from the one you accepted "
                     "before. This can happen after the server is rebuilt or renewed, but it can "
                     "also mean someone is intercepting the connection.")
        elif reply["mismatch"]:
            icon, title = QMessageBox.Warning, "Certificate is for a different name"
            intro = (f"{reply['host']} sent a certificate issued to a different name "
                     f"({reply['common_name'] or 'unknown'}). This is common when you connect by IP "
                     "address or a short name, but it can also mean you've reached a different "
                     "computer than you meant to.")
        else:
            icon, title = QMessageBox.Question, "Unverified server certificate"
            intro = (f"{reply['host']} sent a certificate that this computer can't verify. This is "
                     "normal for most internal servers with self-signed certificates.")
        box = QMessageBox(icon, title, intro, parent=self)
        box.setInformativeText(f"Common name: {reply['common_name']}\nSubject: {reply['subject']}\n"
                               f"Issuer: {reply['issuer']}\nFingerprint: {reply['fingerprint']}")
        remember = box.addButton("Connect and remember", QMessageBox.AcceptRole)
        once = box.addButton("Connect once", QMessageBox.AcceptRole)
        cancel = box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(cancel if reply["changed"] or reply["mismatch"] else remember)
        box.exec()
        clicked = box.clickedButton()
        reply["result"] = 1 if clicked is remember else 2 if clicked is once else 0
        what = "changed " if reply["changed"] else "name mismatch " if reply["mismatch"] else ""
        self._log(f"certificate {what}for {reply['host']}: "
                  f"{['rejected', 'accepted and remembered', 'accepted once'][reply['result']]}")
        reply["event"].set()

    # ------------------------------------------------------------- clipboard
    def _on_remote_clipboard(self, text: str):
        if not self.opts["redirect_clipboard"]:
            return
        text = text.replace("\r\n", "\n")
        self._last_remote_clip = text
        QApplication.clipboard().setText(text)

    def _local_clipboard_changed(self):
        if self.session is None or not self.opts["redirect_clipboard"]:
            return
        if holds_secret():
            return  # a password Nexus copied for another app: never send it to a server
        text = QApplication.clipboard().text()
        if text == self._last_remote_clip:
            return  # we just put it there from the remote side
        self._last_remote_clip = None
        self.session.set_clipboard(text.replace("\r\n", "\n").replace("\n", "\r\n") if text else None)

    # ------------------------------------------------------------- resizing
    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._state == "connected":
            self._resize_timer.start()
        if self.fs_bar.isVisible():
            self.fs_bar.place()

    def event(self, e):
        # the window moved to a screen with other scaling: same size in points, but a
        # different number of pixels and a different text size for the remote desktop
        if e.type() == QEvent.Type.DevicePixelRatioChange and self._state == "connected":
            self._resize_timer.start()
        return super().event(e)

    def showEvent(self, e):
        super().showEvent(e)
        # backup for the event above: also follow the window to another screen
        handle = self.window().windowHandle()
        if handle is not None and handle is not getattr(self, "_watched_window", None):
            self._watched_window = handle
            handle.screenChanged.connect(self._screen_changed)

    def _screen_changed(self, _screen):
        if self._state == "connected":
            self._resize_timer.start()

    def _apply_resolution(self):
        if self._state != "connected" or self.session is None:
            return
        size = self._desktop_size()
        desk, dev = _scale_factors(self.devicePixelRatioF() or 1.0)
        if (size, desk) == self._sent_size and size == self.view.frame_size:
            return
        self._sent_size = (size, desk)
        self.session.request_resize(size[0], size[1], desk, dev)
        self._log(f"resolution -> {size[0]}x{size[1]} @ {desk}%")

    # ---------------------------------------------------------------- misc
    def go_fullscreen(self):
        """Show only the remote desktop, filling the screen: the main window hides its
        sidebar, toolbar, tabs and status bar, and this tab hides its own bar. Move the
        mouse to the top edge for a bar with Exit full screen, or press Ctrl+Shift+Enter
        (Cmd+Shift+Enter on a Mac)."""
        if self._fullscreen:
            self.leave_fullscreen()
            return
        if self._state != "connected":
            return
        self._fullscreen = True
        if self.main is not None and hasattr(self.main, "enter_tab_fullscreen"):
            self.main.enter_tab_fullscreen(self)
        else:
            self.window().showFullScreen()
        self.bar.hide()
        self.btn_full.setText(" Exit full screen")
        self._fs_reveal_until = time.monotonic() + 3.0  # show how to get out, briefly
        self._fs_away_since = None
        self.fs_bar.place()
        self.fs_bar.show()
        self._fs_timer.start()
        self.view.setFocus()

    def leave_fullscreen(self):
        if not self._fullscreen:
            return
        if self.main is not None and getattr(self.main, "_fs_tab", None) is self:
            self.main.exit_tab_fullscreen()  # calls fullscreen_ended()
        else:
            if self.main is None or not hasattr(self.main, "exit_tab_fullscreen"):
                self.window().showNormal()
            self.fullscreen_ended()

    def fullscreen_ended(self):
        """The main window is back to normal: put this tab's own bar back."""
        self._fullscreen = False
        self._fs_timer.stop()
        self.fs_bar.hide()
        self.bar.show()
        self.btn_full.setText(" Full screen")
        if self._state == "connected":
            self.view.setFocus()

    def _fs_track_mouse(self):
        """Drop the bar down while the mouse is at the top edge or over the bar."""
        if not self._fullscreen:
            self._fs_timer.stop()
            return
        pos = self.holder.mapFromGlobal(QCursor.pos())
        inside = 0 <= pos.x() < self.holder.width()
        bar = self.fs_bar
        near_bar = bar.isVisible() and bar.geometry().adjusted(-40, 0, 40, 40).contains(pos)
        if (inside and 0 <= pos.y() <= 2) or near_bar or time.monotonic() < self._fs_reveal_until:
            self._fs_away_since = None
            if not bar.isVisible():
                bar.place()
                bar.show()
        elif bar.isVisible():
            # hide once the mouse has been away for a moment, so it doesn't flicker
            now = time.monotonic()
            if self._fs_away_since is None:
                self._fs_away_since = now
            elif now - self._fs_away_since > 0.6:
                bar.hide()
                self._fs_away_since = None

    def forget_secrets(self):
        """Called before the vault locks: drop the password this tab holds in memory.
        Reconnecting fetches it from the vault again."""
        self.creds = {k: v for k, v in self.creds.items()
                      if k not in ("password", "key_passphrase", "private_key")}
        self.creds["_cleared"] = True
        self._typed_pw = None

    def reconnect(self):
        self.close_session(quiet=True)
        self.connect_session()

    def close_session(self, quiet: bool = False):
        s, self.session = self.session, None
        if s is not None:
            self._user_stopped = True
            self.view.attach(None)
            s.stop()  # the thread finishes on its own; _on_finished frees it
        if not quiet and self._state != "disconnected":
            self._set_state("disconnected", "Disconnected")
            self._show_message("Disconnected.\n\nClick Reconnect to connect again.")
