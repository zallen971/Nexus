"""Embedded RDP session in a tab.

Hosts Microsoft's Remote Desktop ActiveX control (mstscax.dll, built into
Windows) inside a Qt widget via QAxWidget - the same approach used by RDCMan,
mRemoteNG and Royal TS. The password is passed straight to the control in
memory (AdvancedSettings.ClearTextPassword); nothing is written to disk or to
Credential Manager.
"""
from __future__ import annotations

import sys

from PySide6.QtCore import QObject, Qt, QTimer, SIGNAL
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

# Disconnect reason codes that are a normal end of session, not an error.
NORMAL_DISCONNECTS = {0, 1, 2, 3, 0xB08, 0xC08}  # local / remote user / server logoff variants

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


def _scale_factors(dpr: float) -> tuple[int, int]:
    pct = dpr * 100
    desktop = min((100, 125, 150, 175, 200, 250, 300), key=lambda v: abs(v - pct))
    device = 100 if desktop < 125 else 140 if desktop < 175 else 180
    return desktop, device


class RDPTab(QWidget):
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
        bl.addWidget(self.status, 1)
        self.btn_full = QPushButton(line_icon("fullscreen", C["text"], 14), " Full screen")
        self.btn_full.clicked.connect(self.go_fullscreen)
        self.btn_conn = QPushButton(line_icon("power", C["text"], 14), " Disconnect")
        self.btn_conn.clicked.connect(self._toggle_connection)
        for b in (self.btn_full, self.btn_conn):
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
            if adv is not None:
                return adv
        return self.ax.querySubObject("AdvancedSettings")

    def _connect_events(self):
        ax = self.ax

        def guard(fn):
            # ignore late events from a control we've already replaced (reconnect)
            return lambda *a: fn(*a) if ax is self.ax else None

        events = {
            "OnConnecting()": lambda: self._set_state("connecting", f"Connecting to {self.host['host']}..."),
            "OnConnected()": lambda: self._set_state("connecting", "Connected, logging in..."),
            "OnLoginComplete()": self._on_login,
            "OnDisconnected(int)": self._on_disconnected,
            "OnFatalError(int)": lambda code: self._on_disconnected(-1, f"Remote Desktop fatal error {code}."),
            "OnLeaveFullScreenMode()": lambda: self.ax.setFocus(),
        }
        for sig, slot in events.items():
            try:
                QObject.connect(ax, SIGNAL(sig), guard(slot))
            except Exception:  # noqa: BLE001 - event not exposed by this control version
                pass

    def forget_secrets(self):
        for k in ("password", "private_key", "key_passphrase"):
            self.creds.pop(k, None)
        self.creds["_cleared"] = True

    def leave_fullscreen(self):
        if self.ax is not None:
            try:
                if bool(self.ax.property("FullScreen")):
                    self.ax.setProperty("FullScreen", False)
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
        self.hl.addWidget(self.ax)
        self.message.hide()
        self.ax.show()

        o = self.opts
        dpr = self.devicePixelRatioF() or 1.0
        w = max(800, min(8192, self.holder.width()))
        hgt = max(600, min(8192, self.holder.height()))
        username = c.get("username") or ""
        domain = c.get("domain") or ""
        if "\\" in username:
            domain, username = username.split("\\", 1)

        ax = self.ax
        ax.setProperty("Server", h["host"])
        ax.setProperty("UserName", username)
        if domain:
            ax.setProperty("Domain", domain)
        ax.setProperty("DesktopWidth", int(w))
        ax.setProperty("DesktopHeight", int(hgt))
        ax.setProperty("ColorDepth", 32)
        ax.setProperty("FullScreenTitle", f"{h['name']} - RemoteVault")

        adv = self._advanced()
        if adv is not None:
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
                adv.setProperty(k, v)
        password = None  # noqa: F841 - drop our reference

        self._connect_events()
        self._set_state("connecting", f"Connecting to {h['host']}...")
        self._dynamic_ok = True
        self._scale = _scale_factors(dpr)
        try:
            ax.dynamicCall("Connect()")
        except Exception as e:  # noqa: BLE001
            self._on_disconnected(-1, str(e))

    def _on_login(self):
        self._set_state("connected", f"Connected to {self.host['host']}")
        if self.opts.get("screen_mode") == "fullscreen":
            QTimer.singleShot(300, self.go_fullscreen)
        # switch from scaled to a crisp, native-resolution desktop
        QTimer.singleShot(1500, self._apply_resolution)
        if self.ax is not None:
            self.ax.setFocus()

    def _on_disconnected(self, reason: int, text: str | None = None):
        if self._state == "disconnected":
            return
        if text is None:
            text = f"Disconnected (code {reason})."
            if self.ax is not None and reason not in NORMAL_DISCONNECTS:
                try:
                    ext = int(self.ax.property("ExtendedDisconnectReason") or 0)
                    desc = self.ax.dynamicCall("GetErrorDescription(uint,uint)", reason, ext)
                    if desc:
                        text = str(desc)
                except Exception:  # noqa: BLE001
                    pass
            elif reason in NORMAL_DISCONNECTS:
                text = "Session ended."
        self._set_state("disconnected", "Disconnected")
        self._show_message(f"{text}\n\nClick Reconnect to connect again.")

    # ------------------------------------------------------------- resizing
    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._state == "connected":
            self._resize_timer.start()

    def _apply_resolution(self):
        if self._state != "connected" or self.ax is None or not self._dynamic_ok:
            return
        if self.window().isFullScreen() or bool(self.ax.property("FullScreen")):
            return
        dpr = self.devicePixelRatioF() or 1.0
        w = int(self.holder.width() * dpr) & ~1  # width must be even
        hgt = int(self.holder.height() * dpr)
        w, hgt = max(200, min(8192, w)), max(200, min(8192, hgt))
        desk, dev = self._scale
        try:
            self.ax.dynamicCall("UpdateSessionDisplaySettings(uint,uint,uint,uint,uint,uint,uint)",
                                [w, hgt, 0, 0, 0, desk, dev])
        except Exception:  # noqa: BLE001 - older servers: keep smart sizing
            self._dynamic_ok = False

    # ---------------------------------------------------------------- misc
    def go_fullscreen(self):
        if self.ax is not None and self._state == "connected":
            self.ax.setProperty("FullScreen", True)

    def reconnect(self):
        self.close_session(quiet=True)
        self.connect_session()

    def close_session(self, quiet: bool = False):
        if self.ax is not None:
            try:
                if int(self.ax.property("Connected") or 0):
                    self.ax.dynamicCall("Disconnect()")
            except Exception:  # noqa: BLE001
                pass
        if not quiet and self._state != "disconnected":
            self._set_state("disconnected", "Disconnected")
            self._show_message("Disconnected.\n\nClick Reconnect to connect again.")
