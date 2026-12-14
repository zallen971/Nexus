"""Serial console connections (COM ports, USB console cables) for switches, routers, firewalls."""
from __future__ import annotations

import os
import re
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)

from .terminal_widget import TerminalWidget
from .platform_utils import IS_WINDOWS, serial_port_example, serial_port_word
from .theme import C, line_icon, set_variant
from .flow import InputWriter, OutputGate
from .vault import VaultError

SERIAL_DEFAULTS = {"baud": 9600, "bytesize": 8, "parity": "N", "stopbits": 1, "flow": "none"}
BAUD_RATES = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600]
PARITIES = [("N", "None"), ("E", "Even"), ("O", "Odd"), ("M", "Mark"), ("S", "Space")]
FLOWS = [("none", "None"), ("rtscts", "Hardware (RTS/CTS)"), ("xonxoff", "Software (XON/XOFF)")]


def serial_config(host: dict) -> dict:
    return dict(SERIAL_DEFAULTS, **(host.get("serial") or {}))


def describe(cfg: dict) -> str:
    """e.g. '9600 8N1'"""
    stop = cfg["stopbits"]
    stop = int(stop) if float(stop).is_integer() else stop
    return f"{cfg['baud']} {cfg['bytesize']}{cfg['parity']}{stop}"


def list_ports() -> list[tuple[str, str]]:
    """[(device, description)] sorted COM1, COM2, ... COM10 (or ttyUSB0, ttyUSB1, ... on Unix)."""
    try:
        from serial.tools import list_ports as lp
        ports = lp.comports()
    except Exception:  # noqa: BLE001
        return []

    def key(p):
        # Bluetooth serial links are almost never console cables: list them last
        bt = "bluetooth" in (p.description or "").lower()
        m = re.match(r"(.*?)(\d+)$", os.path.basename(p.device))
        return (bt,) + ((m.group(1), int(m.group(2))) if m else (p.device, 0))

    return [(p.device, p.description if p.description and p.description != "n/a" else p.device)
            for p in sorted(ports, key=key)]


# ------------------------------------------------------------------ session
class SerialSession(QObject):
    """Serial port I/O on a background thread; same signals as SSHSession."""

    data_received = Signal(bytes)
    connected = Signal()
    closed = Signal(str)

    def __init__(self, port: str, cfg: dict, after: "SerialSession | None" = None):
        super().__init__()
        self.port, self.cfg = port, dict(cfg)
        self._ser = None
        self._closing = False
        self._after = after                  # previous session that must release the port first
        self.finished = threading.Event()    # set once the port is closed again
        self._writer: InputWriter | None = None
        self._gate = OutputGate()
        self.data_received.connect(self._gate.done)  # first receiver: see OutputGate

    def start(self):
        threading.Thread(target=self._run, name=f"serial-{self.port}", daemon=True).start()

    def send(self, data: bytes):
        writer = self._writer
        if writer is not None:
            writer.send(data)  # a write can stall while flow control (RTS/CTS, XON/XOFF) holds it

    def _write(self, data: bytes):
        ser = self._ser
        if ser is not None:
            ser.write(data)  # errors are reported by the reader thread

    def resize(self, cols: int, rows: int):
        pass  # a serial line has no window size

    def send_break(self):
        writer = self._writer
        if writer is not None:  # takes half a second: not on the UI thread
            writer.call(lambda: self._ser is not None and self._ser.send_break(duration=0.5))

    def set_baud(self, baud: int):
        self.cfg["baud"] = int(baud)
        ser = self._ser
        if ser is not None:
            ser.baudrate = int(baud)

    def close(self):
        self._closing = True
        self._gate.close()
        if self._writer is not None:
            self._writer.close()

    def _run(self):
        try:
            self._run_port()
        finally:
            self.finished.set()

    def _run_port(self):
        import serial  # pyserial
        if self._after is not None:
            self._after.finished.wait(3)
            self._after = None
        c = self.cfg
        # Windows opens COM ports exclusively by itself; on macOS / Linux ask for a lock, so a
        # second tab (or another program that locks ports) can't share the cable and split the input
        extra = {"exclusive": True} if not IS_WINDOWS and "://" not in self.port else {}
        try:
            ser = serial.serial_for_url(
                self.port, baudrate=int(c["baud"]), bytesize=int(c["bytesize"]), parity=c["parity"],
                stopbits=float(c["stopbits"]) if float(c["stopbits"]) == 1.5 else int(c["stopbits"]),
                rtscts=c["flow"] == "rtscts", xonxoff=c["flow"] == "xonxoff", timeout=0.1, **extra)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if any(w in msg.lower() for w in ("denied", "busy", "exclusively lock")):
                msg = (f"{self.port} is in use by another program (PuTTY, another tab, "
                       f"a vendor tool...). Close it and reconnect.")
            elif "could not open port" in msg.lower() or "filenotfound" in msg.lower():
                msg = f"{self.port} was not found. Is the console cable plugged in?"
            self.closed.emit(msg)
            return
        self._ser = ser
        self._writer = InputWriter(self._write, name=f"serial-writer-{self.port}")
        if self._closing:
            self._writer.close()
        self.connected.emit()
        reason = "Disconnected."
        try:
            while not self._closing:
                data = ser.read(ser.in_waiting or 1)
                if data and self._gate.wait_turn():
                    self.data_received.emit(data)
        except Exception as e:  # noqa: BLE001
            reason = f"Port error: {e} (was the cable unplugged?)"
        finally:
            self._writer.close()
            self._ser = None
            try:
                ser.close()
            except Exception:  # noqa: BLE001
                pass
        self.closed.emit(reason)


# ------------------------------------------------------------ settings widget
class SerialSettings(QWidget):
    """Port picker + line settings, shared by the host editor and Console dialog."""

    def __init__(self, cfg: dict | None = None, port: str = "", parent=None):
        super().__init__(parent)
        cfg = dict(SERIAL_DEFAULTS, **(cfg or {}))
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(8)
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setMinimumWidth(260)
        self.port.lineEdit().setPlaceholderText(f"e.g. {serial_port_example()}")
        refresh = QPushButton()
        refresh.setIcon(line_icon("refresh", C["text"], 14))
        refresh.setToolTip(f"Rescan {serial_port_word()}s (after plugging in a cable)")
        refresh.setFixedWidth(36)
        refresh.clicked.connect(lambda: self.fill_ports(self.port_name()))
        row = QHBoxLayout()
        row.addWidget(self.port, 1)
        row.addWidget(refresh)
        self.baud = QComboBox()
        self.baud.setEditable(True)
        for b in BAUD_RATES:
            self.baud.addItem(str(b))
        self.baud.setCurrentText(str(cfg["baud"]))
        self.bytesize = QComboBox()
        for b in (8, 7, 6, 5):
            self.bytesize.addItem(str(b), b)
        self.bytesize.setCurrentIndex(max(0, self.bytesize.findData(int(cfg["bytesize"]))))
        self.parity = QComboBox()
        for k, label in PARITIES:
            self.parity.addItem(label, k)
        self.parity.setCurrentIndex(max(0, self.parity.findData(cfg["parity"])))
        self.stopbits = QComboBox()
        for s in (1, 1.5, 2):
            self.stopbits.addItem(str(s), s)
        self.stopbits.setCurrentIndex(max(0, self.stopbits.findData(cfg["stopbits"])))
        self.flow = QComboBox()
        for k, label in FLOWS:
            self.flow.addItem(label, k)
        self.flow.setCurrentIndex(max(0, self.flow.findData(cfg["flow"])))
        line = QHBoxLayout()
        line.setSpacing(6)
        for i, (lbl, w) in enumerate((("Data bits", self.bytesize), ("Parity", self.parity),
                                      ("Stop bits", self.stopbits))):
            if i:
                line.addSpacing(14)
            line.addWidget(QLabel(lbl))
            line.addWidget(w)
        line.addStretch()
        form.addRow(f"{serial_port_word().capitalize()}:", row)
        form.addRow("Speed (baud):", self.baud)
        form.addRow("Line:", line)
        form.addRow("Flow control:", self.flow)
        hint = QLabel("Most Cisco, Aruba, Juniper and HP gear uses 9600 8N1, no flow control.")
        hint.setObjectName("hint")
        form.addRow(hint)
        self.fill_ports(port)

    def fill_ports(self, select: str = ""):
        self.port.clear()
        for dev, desc in list_ports():
            self.port.addItem(f"{dev}  -  {desc}" if desc != dev else dev, dev)
        if select:
            idx = self.port.findData(select)
            if idx >= 0:
                self.port.setCurrentIndex(idx)
            else:
                self.port.setEditText(select)
        elif self.port.count() == 0:
            self.port.setEditText("")

    def port_name(self) -> str:
        text = self.port.currentText().strip()
        data = self.port.currentData()
        if data and text.startswith(data):
            return data
        return text.split()[0] if text else ""

    def config(self) -> dict:
        try:
            baud = int(self.baud.currentText().strip())
        except ValueError:
            baud = SERIAL_DEFAULTS["baud"]
        return {"baud": baud, "bytesize": self.bytesize.currentData(), "parity": self.parity.currentData(),
                "stopbits": self.stopbits.currentData(), "flow": self.flow.currentData()}


class ConsoleConnectDialog(QDialog):
    """Quick console connection, optionally saved as a host."""

    def __init__(self, groups: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Console connect")
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 14)
        lay.setSpacing(10)
        self.settings = SerialSettings()
        lay.addWidget(self.settings)
        self.save = QCheckBox("Save as a console host")
        self.name = QLineEdit()
        self.name.setPlaceholderText("Name, e.g. Core switch console")
        self.name.setEnabled(False)
        self.save.toggled.connect(self.name.setEnabled)
        lay.addWidget(self.save)
        lay.addWidget(self.name)
        if not self.settings.port.count():
            note = QLabel(f"No {serial_port_word()}s found. Plug in the console cable, then click the rescan button.")
            note.setObjectName("errorLabel")
            note.setWordWrap(True)
            lay.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Connect")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _accept(self):
        if not self.settings.port_name():
            QMessageBox.warning(self, "Console", f"Choose a {serial_port_word()}.")
            return
        self.accept()

    def host(self) -> dict:
        port = self.settings.port_name()
        return {"name": self.name.text().strip() or port, "protocol": "serial", "host": port, "port": 0,
                "group": "Console", "credential_id": None, "serial": self.settings.config()}


# ---------------------------------------------------------------------- tab
class SerialTab(QWidget):
    protocol = "serial"

    def __init__(self, main, host: dict):
        super().__init__()
        self.main, self.host = main, host
        self.session: SerialSession | None = None
        self.cfg = serial_config(host)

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
        bl.addWidget(self.status)
        bl.addSpacing(8)
        bl.addWidget(QLabel("Baud:"))
        self.baud = QComboBox()
        self.baud.setEditable(True)
        self.baud.setFocusPolicy(Qt.ClickFocus)
        for b in BAUD_RATES:
            self.baud.addItem(str(b))
        self.baud.setCurrentText(str(self.cfg["baud"]))
        self.baud.setToolTip("Change speed on the fly (e.g. 9600 for a switch, 115200 for some firewalls)")
        self.baud.activated.connect(self._baud_changed)
        self.baud.lineEdit().returnPressed.connect(self._baud_changed)
        bl.addWidget(self.baud)
        bl.addStretch()
        self.btn_user = QPushButton("Type username")
        self.btn_pass = QPushButton("Type password")
        for b, slot, tip in ((self.btn_user, self._type_username, "Send the saved credential's username + Enter"),
                             (self.btn_pass, self._type_password, "Send the saved credential's password + Enter")):
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            b.setVisible(bool(host.get("credential_id")))
            bl.addWidget(b)
        self.btn_break = QPushButton("Send break")
        self.btn_break.setFocusPolicy(Qt.NoFocus)
        self.btn_break.setToolTip("Send a serial BREAK (e.g. ROMMON / password recovery during boot)")
        self.btn_break.clicked.connect(self._send_break)
        bl.addWidget(self.btn_break)
        self.btn_conn = QPushButton()
        self.btn_conn.setFocusPolicy(Qt.NoFocus)
        self.btn_conn.clicked.connect(lambda: self.close_session() if self.is_connected else self.reconnect())
        bl.addWidget(self.btn_conn)
        lay.addWidget(bar)

        s = main.vault.settings
        self.term = TerminalWidget(s["font_family"], s["font_size"], s["scrollback_lines"])
        lay.addWidget(self.term, 1)
        self.term.send_bytes.connect(self._send)
        self.term.key_when_inactive.connect(self._inactive_key)
        self._update_bar(False)

    # ------------------------------------------------------------- state
    @property
    def is_connected(self) -> bool:
        return self.session is not None and self.term.active

    @property
    def port(self) -> str:
        return self.host["host"]

    def forget_secrets(self):
        pass  # credentials are read from the vault only at the moment they're typed

    def _update_bar(self, live: bool):
        self.status.setText(f"{self.port}  ·  {describe(self.cfg)}" + ("" if live else "  ·  not connected"))
        self.btn_conn.setText(" Disconnect" if live else " Reconnect")
        self.btn_conn.setIcon(line_icon("power" if live else "refresh", C["text"], 14))
        for b in (self.btn_break, self.btn_user, self.btn_pass):
            b.setEnabled(live)

    def connect_session(self):
        if "://" not in self.port and not self._ensure_port():
            return
        self.term.reset_modes()  # don't inherit modes from the last session
        sess = SerialSession(self.port, self.cfg, after=self.session)
        self.session = sess
        # bound methods (not lambdas), so Qt disconnects them when the tab is deleted and a
        # closed tab's terminal and scrollback can be freed
        sess.data_received.connect(self._session_data)
        sess.connected.connect(self._session_connected)
        sess.closed.connect(self._session_closed)
        scr = self.term.screen
        row = scr.buffer[scr.cursor.y]
        busy = scr.cursor.x or any(row[x].data.strip() for x in range(scr.columns))
        lead = "\n" if busy else ""  # start on a fresh line
        self.term.write_local(f"{lead}\x1b[90mOpening {self.port} at {describe(self.cfg)}...\x1b[0m\n")
        self.main.set_tab_state(self, connected=False)
        sess.start()

    def _ensure_port(self) -> bool:
        """USB console cables often get a new COM number; offer the ports that exist now."""
        ports = list_ports()
        if any(dev == self.port for dev, _ in ports):
            return True
        if not ports:
            self._on_closed(f"{self.port} not found and no {serial_port_word()}s are present. "
                            f"Plug in the console cable and press Enter.")
            return False
        items = [f"{dev}  -  {desc}" for dev, desc in ports]
        choice, ok = QInputDialog.getItem(self, "Choose COM port",
                                          f"{self.port} isn't available. Which port is the console cable on?",
                                          items, 0, False)
        if not ok:
            self._on_closed("Not connected.")
            return False
        self.host["host"] = choice.split()[0]
        hid = self.host.get("id")
        stored = self.main.vault.get_host(hid) if hid and self.main.vault.is_unlocked else None
        if stored is not None:  # remember the new port for next time
            try:
                self.main.vault.upsert_host(dict(stored, host=self.host["host"]))
                self.main.refresh_tree()
            except VaultError:
                pass  # not remembered; this connection still uses the chosen port
        return True

    # signals from the session; ignore ones from a session this tab has already replaced
    def _session_data(self, data: bytes):
        if self.sender() is self.session:
            self.term.feed(data)

    def _session_connected(self):
        if self.sender() is self.session:
            self._on_connected()

    def _session_closed(self, reason: str):
        if self.sender() is self.session:
            self._on_closed(reason)

    def _on_connected(self):
        self.term.active = True
        self.term.setFocus()
        self._update_bar(True)
        self.term.write_local("\x1b[90mConnected. Press Enter to wake the console.\x1b[0m\n")
        self.main.set_tab_state(self, connected=True)

    def _on_closed(self, reason: str):
        self.term.active = False
        self._update_bar(False)
        self.term.write_local(f"\n\x1b[33m[{reason}]\x1b[0m\n\x1b[90mPress Enter to reconnect.\x1b[0m\n")
        self.term.update()
        self.main.set_tab_state(self, connected=False)

    def _inactive_key(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.reconnect()

    # ------------------------------------------------------------ actions
    def _send(self, data: bytes):
        if self.session:
            self.session.send(data)

    def _baud_changed(self, *_a):
        try:
            baud = int(self.baud.currentText().strip())
        except ValueError:
            self.baud.setCurrentText(str(self.cfg["baud"]))
            return
        if baud == self.cfg["baud"]:
            return
        self.cfg["baud"] = baud
        if self.session:
            try:
                self.session.set_baud(baud)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Baud rate", f"Could not change speed: {e}")
        self._update_bar(self.is_connected)
        self.term.setFocus()

    def _send_break(self):
        if self.session:
            try:
                self.session.send_break()
                self.main.statusBar().showMessage(f"BREAK sent on {self.port}", 3000)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Send break", str(e))
        self.term.setFocus()

    def _credential(self) -> dict | None:
        vault = self.main.vault
        cred = vault.get_credential(self.host.get("credential_id")) if vault.is_unlocked else None
        if cred is None:
            QMessageBox.information(self, "Console", "This host has no saved credential.")
        return cred

    def _type_username(self):
        cred = self._credential()
        if cred and self.session:
            self.session.send(((self.host.get("username") or cred.get("username", "")) + "\r").encode())
        self.term.setFocus()

    def _type_password(self):
        cred = self._credential()
        if cred and self.session:
            self.session.send((cred.get("password", "") + "\r").encode())
        self.term.setFocus()

    def reconnect(self):
        if self.session:
            self.session.close()
        self.connect_session()

    def close_session(self):
        if self.session:
            self.session.close()
