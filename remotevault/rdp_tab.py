"""Embedded RDP session in a tab.

Hosts Microsoft's Remote Desktop ActiveX control (mstscax.dll, built into
Windows) inside a Qt widget via QAxWidget - the same approach used by RDCMan,
mRemoteNG and Royal TS. The password is passed straight to the control in
memory (AdvancedSettings.ClearTextPassword); nothing is written to disk or to
Credential Manager.

PySide6 notes (verified against PySide6 6.12):
- QObject.setProperty()/property() do NOT reach ActiveX properties (PySide's
  meta-object bypasses QAxBase's dynamic one). Properties are set with
  dynamicCall("Name", [value]) and read with dynamicCall("Name").
- ActiveX events (OnConnected, OnDisconnected...) are never delivered, so the
  tab polls the control's Connected property (0 = no, 1 = yes, 2 = connecting).
- COM errors are reported through the control's `exception` signal, emitted
  synchronously during dynamicCall(), not as Python exceptions.
"""
from __future__ import annotations

import sys
import time

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (QHBoxLayout, QInputDialog, QLabel, QLineEdit, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from .rdp import DEFAULT_RDP_OPTIONS
from .theme import C, line_icon

IS_WINDOWS = sys.platform == "win32"

# Newest first. "NotSafeForScripting" variants are needed so the control
# accepts a password set from code. The ProgID at the end is a last resort.
RDP_CONTROLS = [
    "{8B918B82-7985-4C24-89DF-C33AD2BBFBCD}",  # MsRdpClient9NotSafeForScripting
    "{A0C63C30-F08D-4AB4-907C-34905D770C7D}",  # MsRdpClient8/10NotSafeForScripting
    "{A3BC03A0-041D-42E3-AD22-882B7865C9C5}",  # MsRdpClient7NotSafeForScripting
    "{D2EA46A7-C2BF-426B-AF24-E19C44456399}",  # MsRdpClient6NotSafeForScripting
    "{4EB2F086-C818-447E-B32C-C51CE2B30D31}",  # MsRdpClient5NotSafeForScripting
    "MsTscAx.MsTscAx",
]

# ExtendedDisconnectReason codes worth explaining (others fall back to a generic message).
EXTENDED_REASONS = {
    3: "The session was disconnected because it was idle too long.",
    4: "The server timed out waiting for the logon to finish.",
    5: "Someone else connected to this session, so you were disconnected.",
    6: "The server ran out of memory.",
    7: "The server refused the connection.",
    9: "Your account doesn't have permission to log on to this server remotely.",
    10: "The server requires you to enter your credentials again.",
    11: "The session was disconnected by an administrator or another user.",
    12: "You were logged off.",
}
CONNECT_HINT_SECONDS = 25

_ax_class = None


def ax_available() -> bool:
    return _get_ax_class() is not None


def _get_ax_class():
    """Return QAxWidget (or a test double set via set_ax_class), or None."""
    global _ax_class
    if _ax_class is None and IS_WINDOWS:
        try:
            from PySide6.QtAxContainer import QAxWidget
            _ax_class = QAxWidget
        except ImportError:
            _ax_class = None
    return _ax_class


def set_ax_class(cls):  # for tests
    global _ax_class
    _ax_class = cls


def ax_set(obj, name: str, value) -> None:
    """Set an ActiveX property (the list form is the one PySide passes through correctly)."""
    obj.dynamicCall(name, [value])


def ax_get(obj, name: str, default=None):
    try:
        v = obj.dynamicCall(name)
    except Exception:  # noqa: BLE001
        return default
    return default if v is None else v


def _scale_factors(dpr: float) -> tuple[int, int]:
    pct = dpr * 100
    desktop = min((100, 125, 150, 175, 200, 250, 300), key=lambda v: abs(v - pct))
    device = 100 if desktop < 125 else 140 if desktop < 175 else 180
    return desktop, device


class RDPTab(QWidget):
    protocol = "rdp"

    def __init__(self, main, host: dict, creds: dict):
        super().__init__()
        self.main, self.host, self.creds = main, host, creds
        self.opts = dict(DEFAULT_RDP_OPTIONS, **(host.get("rdp") or {}))
        self.ax = None
        self._state = "idle"  # idle | connecting | connected | disconnected
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(600)
        self._resize_timer.timeout.connect(self._apply_resolution)
        self._dynamic_ok = True
        self._last_error: str | None = None
        self._connect_started = 0.0
        self._was_connected = False
        self._hinted = False
        self._resolution_tries = 0
        self._fullscreen = False
        self._applied = None
        self._seen_dpr = 1.0
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(300)
        self._poll_timer.timeout.connect(self._poll)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        bar = QWidget()
        bar.setObjectName("rdpbar")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 5, 8, 5)
        bl.setSpacing(6)
        self.status = QLabel()
        self.status.setWordWrap(True)
        bl.addWidget(self.status, 1)
        self.btn_window = QPushButton("Open in separate window")
        self.btn_window.setToolTip("Connect with the standard Remote Desktop app instead of this tab")
        self.btn_window.clicked.connect(self._open_external)
        self.btn_window.hide()
        self.btn_full = QPushButton(line_icon("fullscreen", C["text"], 14), " Full screen")
        self.btn_full.clicked.connect(self.go_fullscreen)
        self.btn_conn = QPushButton(line_icon("power", C["text"], 14), " Disconnect")
        self.btn_conn.clicked.connect(self._toggle_connection)
        for b in (self.btn_window, self.btn_full, self.btn_conn):
            b.setFocusPolicy(Qt.NoFocus)
            bl.addWidget(b)
        lay.addWidget(bar)

        self.holder = QWidget()
        self.holder.setStyleSheet("background: #000;")
        self.holder.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.hl = QVBoxLayout(self.holder)
        self.hl.setContentsMargins(0, 0, 0, 0)
        self.message = QLabel()
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setObjectName("rdpMessage")
        self.hl.addWidget(self.message)
        lay.addWidget(self.holder, 1)
        self._set_state("idle", "")

    # ------------------------------------------------------------ state/UI
    @property
    def is_connected(self) -> bool:
        return self._state in ("connecting", "connected")

    def _set_state(self, state: str, text: str):
        self._state = state
        self.status.setText(text)
        live = state in ("connecting", "connected")
        self.btn_conn.setText(" Disconnect" if live else " Reconnect")
        self.btn_conn.setIcon(line_icon("power" if live else "refresh", C["text"], 14))
        self.btn_full.setEnabled(state == "connected")
        if state == "connected":
            self.btn_window.hide()
        if self.main is not None:
            self.main.set_tab_state(self, connected=(state == "connected"))

    def _show_message(self, text: str):
        if self.ax is not None:
            self.ax.hide()
        self.message.setText(text)
        self.message.show()

    def _toggle_connection(self):
        if self.is_connected:
            self.close_session()
        else:
            self.reconnect()

    def _open_external(self):
        if self.main is None:
            return
        self.close_session(quiet=True)
        self._set_state("disconnected", "Opened in a separate Remote Desktop window")
        self._show_message("This host was opened in a separate Remote Desktop window.\n\n"
                           "Click Reconnect to try the tab again.")
        creds = self.creds
        if creds.get("_cleared") or not creds.get("password"):
            creds = self.main._resolve_creds(self.host) or creds
        self.main.launch_rdp_external(self.host, creds)

    # --------------------------------------------------------- connecting
    def _create_control(self):
        cls = _get_ax_class()
        if cls is None:
            raise RuntimeError("The embedded Remote Desktop control is only available on Windows.")
        for ctl in RDP_CONTROLS:
            ax = cls(self.holder)
            if ax.setControl(ctl) and not ax.isNull():
                self.control_id = ctl
                return ax
            ax.deleteLater()
        raise RuntimeError("Could not load the Windows Remote Desktop control (mstscax.dll).")

    def _advanced(self):
        for n in range(9, 1, -1):
            adv = self.ax.querySubObject(f"AdvancedSettings{n}")
            if adv is not None and not adv.isNull():
                return adv
        return self.ax.querySubObject("AdvancedSettings")

    def _on_ax_exception(self, code, source, desc, _help):
        self._last_error = (desc or source or f"error 0x{code & 0xFFFFFFFF:08X}").strip()

    def _call(self, obj, name: str, args=None) -> str | None:
        """dynamicCall that returns the COM error text (or None on success)."""
        self._last_error = None
        if args is None:
            obj.dynamicCall(name)
        else:
            obj.dynamicCall(name, args)
        return self._last_error

    def forget_secrets(self):
        for k in ("password", "private_key", "key_passphrase"):
            self.creds.pop(k, None)
        self.creds["_cleared"] = True

    def leave_fullscreen(self):
        if self.ax is not None:
            try:
                if bool(ax_get(self.ax, "FullScreen", False)):
                    ax_set(self.ax, "FullScreen", False)
            except Exception:  # noqa: BLE001
                pass

    def connect_session(self):
        if self.creds.get("_cleared") and self.main is not None:
            fresh = self.main._resolve_creds(self.host)
            if fresh is None:
                self._set_state("disconnected", "Not connected")
                self._show_message("Reconnect cancelled.\n\nClick Reconnect to try again.")
                return
            self.creds = fresh
        h, c = self.host, self.creds
        password = c.get("password") or ""
        if not password:
            pw, ok = QInputDialog.getText(self, "Password",
                                          f"Password for {c.get('username') or 'user'} @ {h['name']}:",
                                          QLineEdit.Password)
            if not ok:
                self._set_state("disconnected", "Not connected")
                self._show_message("Connection cancelled.\n\nClick Reconnect to try again.")
                return
            password = pw

        self._poll_timer.stop()
        old = self.ax
        self.ax = None
        if old is not None:
            old.hide()
            old.deleteLater()
        try:
            self.ax = self._create_control()
        except RuntimeError as e:
            self._set_state("disconnected", "Not connected")
            self._show_message(f"{e}\n\nOpened in a separate Remote Desktop window instead.")
            if self.main is not None:
                self.main.launch_rdp_external(h, dict(c, password=password))
            return
        self.ax.exception.connect(self._on_ax_exception)
        self.hl.addWidget(self.ax)
        self.message.hide()
        self.ax.show()

        o = self.opts
        w = max(800, min(8192, self.holder.width()))
        hgt = max(600, min(8192, self.holder.height()))
        username = c.get("username") or ""
        domain = c.get("domain") or ""
        if "\\" in username:
            domain, username = username.split("\\", 1)

        ax = self.ax
        ax_set(ax, "Server", h["host"])
        ax_set(ax, "UserName", username)
        if domain:
            ax_set(ax, "Domain", domain)
        ax_set(ax, "DesktopWidth", int(w))
        ax_set(ax, "DesktopHeight", int(hgt))
        ax_set(ax, "ColorDepth", 32)
        ax_set(ax, "FullScreenTitle", f"{h['name']} - Nexus")

        adv = self._advanced()
        if adv is not None:
            adv.exception.connect(self._on_ax_exception)
            settings = {
                "RDPPort": int(h.get("port", 3389)),
                "ClearTextPassword": password,
                "EnableCredSspSupport": True,
                "AuthenticationLevel": 2,          # warn on certificate problems
                "SmartSizing": True,               # scale to the tab until the size is updated
                "RedirectClipboard": bool(o["redirect_clipboard"]),
                "RedirectDrives": bool(o["redirect_drives"]),
                "RedirectPrinters": bool(o["redirect_printers"]),
                "ConnectToAdministerServer": bool(o["admin_session"]),
                "EnableAutoReconnect": True,
                "ContainerHandledFullScreen": 0,
                "BitmapPersistence": 1,
                "Compress": 1,
            }
            for k, v in settings.items():
                ax_set(adv, k, v)
        password = None  # noqa: F841 - drop our reference

        self._set_state("connecting", f"Connecting to {h['host']}...")
        self._dynamic_ok = True
        self._was_connected = False
        self._hinted = False
        self._resolution_tries = 0
        self._fullscreen = False
        self._applied = None  # (width, height, scale) last sent to the server
        self._seen_dpr = self.devicePixelRatioF() or 1.0
        self._connect_started = time.monotonic()
        err = self._call(ax, "Connect()")
        if err:
            self._on_disconnected(f"Could not start the connection: {err}")
            return
        self._poll_timer.start()

    # ---------------------------------------------------------------- polling
    def _poll(self):
        ax = self.ax
        if ax is None:
            self._poll_timer.stop()
            return
        state = int(ax_get(ax, "Connected", 0) or 0)
        if state == 1 and self._state == "connected" and self._dpr_changed():
            self._resize_timer.start()
        if self._fullscreen and state == 1 and not bool(ax_get(ax, "FullScreen", False)):
            # left full screen (connection bar's restore button): fit the desktop to the tab again
            self._fullscreen = False
            self._resolution_tries = 0
            QTimer.singleShot(300, self._apply_resolution)
            ax.setFocus()
        if state == 1 and self._state != "connected":
            self._on_login()
        elif state == 2 and self._state == "connecting" and not self._hinted \
                and time.monotonic() - self._connect_started > CONNECT_HINT_SECONDS:
            self._hinted = True
            self.status.setText(f"Still connecting to {self.host['host']}... If a Remote Desktop "
                                "security or sign-in prompt opened, it may be behind this window.")
            self.btn_window.show()
        elif state == 0 and time.monotonic() - self._connect_started > 1.0:
            self._on_disconnected()

    def _on_login(self):
        self._was_connected = True
        self._set_state("connected", f"Connected to {self.host['host']}")
        # A tab always opens inside the tab ("Display: Full screen" is for separate windows only);
        # the Full screen button is there when wanted.
        # switch from scaled to a crisp, native-resolution desktop once the logon has settled
        QTimer.singleShot(2500, self._apply_resolution)
        if self.ax is not None:
            self.ax.setFocus()

    def _on_disconnected(self, text: str | None = None):
        if self._state == "disconnected":
            return
        self._poll_timer.stop()
        if text is None:
            ext = int(ax_get(self.ax, "ExtendedDisconnectReason", 0) or 0) if self.ax is not None else 0
            if ext in EXTENDED_REASONS:
                text = EXTENDED_REASONS[ext]
            elif self._was_connected:
                text = "Session ended."
            else:
                text = (f"Could not connect to {self.host['host']}.\n\nCheck the address and port, that "
                        "Remote Desktop is enabled on that computer, and your username and password.")
        self._set_state("disconnected", "Disconnected")
        self.btn_window.setVisible(not self._was_connected)
        self._show_message(f"{text}\n\nClick Reconnect to connect again.")

    # ------------------------------------------------------------- resizing
    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._state == "connected":
            self._resize_timer.start()

    def event(self, e):
        # Qt tells every widget when the window lands on a screen with another scale
        if e.type() == QEvent.Type.DevicePixelRatioChange and self._state == "connected":
            self._dpr_changed()
            self._resize_timer.start()
        return super().event(e)

    def _dpr_changed(self) -> bool:
        dpr = self.devicePixelRatioF() or 1.0
        if abs(dpr - self._seen_dpr) < 0.01:
            return False
        self._seen_dpr = dpr
        self._resolution_tries = 0
        self._dynamic_ok = True  # worth trying again on the new screen
        return True

    def _send_display(self, w: int, hgt: int, dpr: float) -> str | None:
        """Ask the server for a w x hgt desktop (device pixels) at the scale that suits dpr.
        The scale is worked out each time, so moving to a screen with other scaling (or
        changing it in Windows Settings) keeps text the right size."""
        w, hgt = max(200, min(8192, int(w) & ~1)), max(200, min(8192, int(hgt)))  # even width
        desk, dev = _scale_factors(dpr)
        if (w, hgt, desk) == self._applied:
            return None
        err = self._call(self.ax, "UpdateSessionDisplaySettings(uint,uint,uint,uint,uint,uint,uint)",
                         [w, hgt, 0, 0, 0, desk, dev])
        if not err:
            self._applied = (w, hgt, desk)
        return err

    def _apply_resolution(self):
        if self._state != "connected" or self.ax is None or not self._dynamic_ok:
            return
        if self.window().isFullScreen() or bool(ax_get(self.ax, "FullScreen", False)):
            return
        dpr = self.devicePixelRatioF() or 1.0
        err = self._send_display(self.holder.width() * dpr, self.holder.height() * dpr, dpr)
        if err:
            # Fails until the logon has finished, and always on old servers: retry a few
            # times, then stay with smart sizing (scaled) for this session.
            self._resolution_tries += 1
            if self._resolution_tries < 6:
                QTimer.singleShot(2000, self._apply_resolution)
            else:
                self._dynamic_ok = False

    # ---------------------------------------------------------------- misc
    def go_fullscreen(self):
        if self.ax is None or self._state != "connected":
            return
        # match the monitor's resolution so the desktop fills the screen instead of
        # sitting in the middle at the tab's size
        screen = (self.window().windowHandle().screen() if self.window().windowHandle() else None) \
            or self.screen()
        if screen is not None and self._dynamic_ok:
            # that screen's own scale, which may differ from the one the tab connected on
            dpr = screen.devicePixelRatio() or 1.0
            size = screen.geometry().size()
            self._send_display(size.width() * dpr, size.height() * dpr, dpr)
        self._fullscreen = True
        ax_set(self.ax, "FullScreen", True)

    def reconnect(self):
        self.close_session(quiet=True)
        self.connect_session()

    def close_session(self, quiet: bool = False):
        self._poll_timer.stop()
        if self.ax is not None:
            try:
                if int(ax_get(self.ax, "Connected", 0) or 0):
                    self._call(self.ax, "Disconnect()")
            except Exception:  # noqa: BLE001
                pass
        if not quiet and self._state != "disconnected":
            self._set_state("disconnected", "Disconnected")
            self._show_message("Disconnected.\n\nClick Reconnect to connect again.")
