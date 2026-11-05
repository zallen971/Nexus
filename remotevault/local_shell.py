"""Local terminal tab: Command Prompt / Windows PowerShell / PowerShell 7 via ConPTY."""
from __future__ import annotations

import os
import shutil
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from .conpty import PseudoConsoleProcess
from .terminal_widget import TerminalWidget
from .theme import C, line_icon

DEFAULT_SHELL = "powershell"


def available_shells() -> list[dict]:
    """Shells installed on this PC. System shells use full System32 paths (never PATH)."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    sys32 = os.path.join(root, "System32")
    found = []
    cmd = os.path.join(sys32, "cmd.exe")
    if os.path.isfile(cmd):
        found.append({"key": "cmd", "label": "Command Prompt", "cmd": f'"{cmd}"'})
    ps = os.path.join(sys32, "WindowsPowerShell", "v1.0", "powershell.exe")
    if os.path.isfile(ps):
        found.append({"key": "powershell", "label": "Windows PowerShell", "cmd": f'"{ps}" -NoLogo'})
    pwsh = None
    for base in filter(None, (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"))):
        for sub in ("7", "7-preview"):
            cand = os.path.join(base, "PowerShell", sub, "pwsh.exe")
            if os.path.isfile(cand):
                pwsh = cand
                break
        if pwsh:
            break
    pwsh = pwsh or shutil.which("pwsh")
    if pwsh:
        found.append({"key": "pwsh", "label": "PowerShell 7", "cmd": f'"{pwsh}" -NoLogo'})
    return found


def find_shell(key: str | None) -> dict | None:
    shells = available_shells()
    return next((s for s in shells if s["key"] == key), None) or \
        next((s for s in shells if s["key"] == DEFAULT_SHELL), None) or (shells[0] if shells else None)


class LocalSession(QObject):
    """A shell running on a pseudo console; same signals as SSHSession."""

    data_received = Signal(bytes)
    connected = Signal()
    closed = Signal(str)

    def __init__(self, shell: dict, cols: int, rows: int):
        super().__init__()
        self.shell, self.cols, self.rows = shell, cols, rows
        self._pty: PseudoConsoleProcess | None = None
        self._closing = False

    def start(self):
        threading.Thread(target=self._run, name=f"shell-{self.shell['key']}", daemon=True).start()

    def send(self, data: bytes):
        pty = self._pty
        if pty is not None:
            pty.write(data)

    def resize(self, cols: int, rows: int):
        self.cols, self.rows = cols, rows
        pty = self._pty
        if pty is not None:
            pty.resize(cols, rows)

    def close(self):
        self._closing = True
        pty = self._pty
        if pty is not None:
            pty.terminate()

    def _run(self):
        label = self.shell["label"]
        try:
            pty = PseudoConsoleProcess(self.shell["cmd"], self.cols, self.rows, cwd=os.path.expanduser("~"))
        except Exception as e:  # noqa: BLE001
            self.closed.emit(f"Could not start {label}: {e}")
            return
        self._pty = pty
        if self._closing:  # closed while starting
            pty.terminate()
        reader_done = threading.Event()

        def reader():
            while True:
                data = pty.read()
                if not data:
                    break
                self.data_received.emit(data)
            pty.close_output()
            reader_done.set()

        threading.Thread(target=reader, name="shell-reader", daemon=True).start()
        self.connected.emit()
        code = pty.wait()
        pty.close_console()          # lets the reader drain the last output and finish
        reader_done.wait(5)
        self._pty = None
        self.closed.emit("Closed." if self._closing else f"{label} exited (code {code}).")


class LocalTab(QWidget):
    protocol = "local"

    def __init__(self, main, shell_key: str | None = None):
        super().__init__()
        self.main = main
        self.session: LocalSession | None = None
        self.shells = available_shells()
        shell = find_shell(shell_key or main.vault.settings.get("local_shell"))
        self.shell_key = shell["key"] if shell else None
        self.host = {"name": shell["label"] if shell else "Terminal"}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        bar = QWidget()
        bar.setObjectName("rdpbar")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 5, 8, 5)
        bl.setSpacing(6)
        bl.addWidget(QLabel("Shell:"))
        self.shell_box = QComboBox()
        self.shell_box.setFocusPolicy(Qt.NoFocus)
        for s in self.shells:
            self.shell_box.addItem(s["label"], s["key"])
        self.shell_box.setCurrentIndex(max(0, self.shell_box.findData(self.shell_key)))
        self.shell_box.activated.connect(self._shell_chosen)
        bl.addWidget(self.shell_box)
        bl.addStretch()
        self.btn_restart = QPushButton(line_icon("refresh", C["text"], 14), " Restart")
        self.btn_restart.setFocusPolicy(Qt.NoFocus)
        self.btn_restart.setToolTip("Start a fresh shell in this tab (Ctrl+Shift+R)")
        self.btn_restart.clicked.connect(self.reconnect)
        bl.addWidget(self.btn_restart)
        lay.addWidget(bar)

        s = main.vault.settings
        self.term = TerminalWidget(s["font_family"], s["font_size"], s["scrollback_lines"])
        lay.addWidget(self.term, 1)
        self.term.send_bytes.connect(self._send)
        self.term.size_changed.connect(self._resize)
        self.term.key_when_inactive.connect(self._inactive_key)

    @property
    def is_connected(self) -> bool:
        return self.session is not None and self.term.active

    def forget_secrets(self):
        pass  # a local shell holds no saved credentials

    def connect_session(self):
        shell = next((s for s in self.shells if s["key"] == self.shell_key), None)
        if shell is None:
            self.term.write_local("\x1b[31mNo shell found (cmd.exe / powershell.exe).\x1b[0m\n")
            return
        cols, rows = self.term.grid_size()
        sess = LocalSession(shell, cols, rows)
        self.session = sess
        # ignore signals from a shell this tab has already replaced
        sess.data_received.connect(lambda d: self.term.feed(d) if sess is self.session else None)
        sess.connected.connect(lambda: self._on_connected() if sess is self.session else None)
        sess.closed.connect(lambda r: self._on_closed(r) if sess is self.session else None)
        self.main.set_tab_state(self, connected=False)
        sess.start()

    def _send(self, data: bytes):
        if self.session:
            self.session.send(data)

    def _resize(self, cols, rows):
        if self.session:
            self.session.resize(cols, rows)

    def _on_connected(self):
        self.term.active = True
        self.term.setFocus()
        self.main.set_tab_state(self, connected=True)

    def _on_closed(self, reason: str):
        self.term.active = False
        self.term.write_local(f"\n\x1b[33m[{reason}]\x1b[0m\n\x1b[90mPress Enter to start a new shell.\x1b[0m\n")
        self.term.update()
        self.main.set_tab_state(self, connected=False)

    def _inactive_key(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.reconnect()

    def _shell_chosen(self, idx: int):
        key = self.shell_box.itemData(idx)
        if key == self.shell_key:
            return
        label = self.shell_box.itemText(idx)
        if self.is_connected and QMessageBox.question(
                self, "Switch shell", f"Switch this tab to {label}?\n\nThe current "
                f"{self.host['name']} session will be closed.") != QMessageBox.Yes:
            self.shell_box.setCurrentIndex(self.shell_box.findData(self.shell_key))
            return
        self.shell_key = key
        self.host["name"] = label
        i = self.main.tabs.indexOf(self)
        if i >= 0:
            self.main.tabs.setTabText(i, label)
        if self.main.vault.is_unlocked and self.main.vault.settings.get("local_shell") != key:
            self.main.vault.settings["local_shell"] = key  # remembered as the default shell
            try:
                self.main.vault.save()
            except Exception:  # noqa: BLE001
                pass
        self.term.write_local(f"\n\x1b[90m--- {label} ---\x1b[0m\n")
        self.reconnect()

    def reconnect(self):
        if self.session:
            self.session.close()
        self.connect_session()

    def close_session(self):
        if self.session:
            self.session.close()
