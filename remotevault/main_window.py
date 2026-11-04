"""Main window: host tree, SSH tabs, RDP launching, locking."""
from __future__ import annotations

import copy
import re
import time

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QMainWindow, QMenu, QMessageBox, QPushButton,
                               QSplitter, QStackedWidget, QTabWidget, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from . import rdp
from .dialogs import (AskCredentialsDialog, ChangePasswordDialog, CredentialsDialog, HostDialog,
                      SettingsDialog, UnlockDialog)
from .rdp_tab import RDPTab, ax_available
from .ssh_session import SSHSession
from .terminal_widget import TerminalWidget
from .vault import Vault, new_id

APP_NAME = "RemoteVault"


def badge_icon(letter: str, color: str) -> QIcon:
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 2, 28, 28, 7, 7)
    p.setPen(QColor("white"))
    f = QFont()
    f.setBold(True)
    f.setPixelSize(17)
    p.setFont(f)
    p.drawText(pm.rect(), Qt.AlignCenter, letter)
    p.end()
    return QIcon(pm)


# ----------------------------------------------------------------------- tab
class SSHTab(QWidget):
    def __init__(self, main: "MainWindow", host: dict, creds: dict):
        super().__init__()
        self.main, self.host, self.creds = main, host, creds
        self.session: SSHSession | None = None
        s = main.vault.settings
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.term = TerminalWidget(s["font_family"], s["font_size"], s["scrollback_lines"])
        lay.addWidget(self.term)
        self.term.send_bytes.connect(self._send)
        self.term.size_changed.connect(self._resize)
        self.term.key_when_inactive.connect(self._inactive_key)

    @property
    def is_connected(self) -> bool:
        return self.session is not None and self.term.active

    def connect_session(self):
        h, c = self.host, self.creds
        known = self.main.vault.get_known_host(h["host"], h["port"]) if self.main.vault.is_unlocked else None
        cols, rows = self.term.grid_size()
        self.session = SSHSession(h["host"], h["port"], c["username"], c.get("password"),
                                  c.get("private_key"), c.get("key_passphrase"), known, cols, rows)
        self.session.data_received.connect(self.term.feed)
        self.session.status.connect(lambda m: self.term.write_local(f"\x1b[90m{m}\x1b[0m\n"))
        self.session.connected.connect(self._on_connected)
        self.session.closed.connect(self._on_closed)
        self.session.prompt_request.connect(self._on_prompt)
        self.main.set_tab_state(self, connected=False)
        self.session.start()

    def _send(self, data: bytes):
        if self.session:
            self.session.send(data)

    def _resize(self, cols, rows):
        if self.session:
            self.session.resize(cols, rows)

    def _on_connected(self):
        self.term.active = True
        self.term.setFocus()
        if self.session.accepted_host_key and self.main.vault.is_unlocked:
            kt, kb = self.session.accepted_host_key
            self.main.vault.set_known_host(self.host["host"], self.host["port"], kt, kb)
        cols, rows = self.term.grid_size()
        self.session.resize(cols, rows)
        self.main.set_tab_state(self, connected=True)

    def _on_closed(self, reason: str):
        self.term.active = False
        self.term.write_local(f"\n\x1b[33m[{reason}]\x1b[0m\n\x1b[90mPress Enter to reconnect.\x1b[0m\n")
        self.term.update()
        self.main.set_tab_state(self, connected=False)

    def _inactive_key(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.reconnect()

    def reconnect(self):
        if self.session:
            self.session.close()
        self.term.write_local("\n")
        self.connect_session()

    def _on_prompt(self, kind: str, p: dict):
        sess = self.sender() or self.session
        if kind == "hostkey_new":
            r = QMessageBox.question(
                self, "Unknown host key",
                f"First connection to {p['host']}:{p['port']}.\n\n"
                f"Key type: {p['type']}\nFingerprint: {p['fingerprint']}\n\n"
                "Trust this host and save its key?")
            sess.answer_prompt(r == QMessageBox.Yes)
        elif kind == "hostkey_changed":
            box = QMessageBox(QMessageBox.Warning, "HOST KEY CHANGED",
                              f"The host key for {p['host']}:{p['port']} has CHANGED.\n\n"
                              f"New key: {p['type']}\n{p['fingerprint']}\n\n"
                              "This can mean the server was reinstalled - or that someone is "
                              "intercepting the connection. Only continue if you know why it changed.",
                              QMessageBox.Yes | QMessageBox.No, self)
            box.button(QMessageBox.Yes).setText("Trust new key")
            box.button(QMessageBox.No).setText("Abort")
            box.setDefaultButton(QMessageBox.No)
            sess.answer_prompt(box.exec() == QMessageBox.Yes)
        elif kind == "password":
            pw, ok = QInputDialog.getText(self, "Password", f"Password for {p['user']}@{p['host']}:",
                                          QLineEdit.Password)
            sess.answer_prompt(pw if ok else None)
        elif kind == "interactive":
            val, ok = QInputDialog.getText(self, "Authentication", p["prompt"],
                                           QLineEdit.Normal if p.get("echo") else QLineEdit.Password)
            sess.answer_prompt(val if ok else None)
        else:
            sess.answer_prompt(None)

    def close_session(self):
        if self.session:
            self.session.close()


# --------------------------------------------------------------- idle watcher
class ActivityFilter(QObject):
    def __init__(self):
        super().__init__()
        self.last = time.monotonic()

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.KeyPress, QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.Wheel):
            self.last = time.monotonic()
        return False


# -------------------------------------------------------------------- window
class MainWindow(QMainWindow):
    def __init__(self, vault: Vault):
        super().__init__()
        self.vault = vault
        self.setWindowTitle(APP_NAME)
        self.resize(1300, 800)
        self.icon_ssh = badge_icon("S", "#13a10e")
        self.icon_rdp = badge_icon("R", "#0078d4")
        self.setWindowIcon(badge_icon("RV", "#5c2d91"))

        # left: hosts
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(6, 6, 6, 6)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search hosts...  (Ctrl+Shift+F)")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh_tree)
        self.search.returnPressed.connect(self._connect_first_match)
        ll.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Address"])
        self.tree.setIconSize(QSize(18, 18))
        self.tree.setColumnWidth(0, 190)
        self.tree.itemActivated.connect(self._item_activated)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        ll.addWidget(self.tree)
        row = QHBoxLayout()
        for text, slot in (("New", self.new_host), ("Edit", self.edit_selected),
                           ("Delete", self.delete_selected), ("Connect", self.connect_selected)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        ll.addLayout(row)

        # right: tabs or welcome
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)
        welcome = QLabel("<h2>RemoteVault</h2>"
                         "<p>Double-click a host to connect.<br>"
                         "SSH and RDP sessions open in tabs here.</p>"
                         "<p style='color:#888'>Ctrl+Shift+N new host &nbsp;·&nbsp; Ctrl+Shift+T quick SSH "
                         "&nbsp;·&nbsp; Ctrl+Shift+L lock</p>")
        welcome.setAlignment(Qt.AlignCenter)
        self.stack = QStackedWidget()
        self.stack.addWidget(welcome)
        self.stack.addWidget(self.tabs)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(self.stack)
        split.setStretchFactor(1, 1)
        split.setSizes([320, 980])
        self.setCentralWidget(split)
        self._build_menus()
        self.statusBar().showMessage("Vault unlocked")

        # auto-lock
        self.activity = ActivityFilter()
        QApplication.instance().installEventFilter(self.activity)
        self.lock_timer = QTimer(self)
        self.lock_timer.timeout.connect(self._check_idle)
        self.lock_timer.start(10_000)
        self._locking = False

        self.refresh_tree()

    # ----------------------------------------------------------------- menus
    def _build_menus(self):
        def act(menu, text, slot, shortcut=None):
            a = QAction(text, self)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            a.triggered.connect(slot)
            menu.addAction(a)
            return a

        m = self.menuBar().addMenu("&Vault")
        act(m, "New host...", self.new_host, "Ctrl+Shift+N")
        act(m, "Quick SSH connect...", self.quick_connect, "Ctrl+Shift+T")
        act(m, "Credentials...", self.open_credentials, "Ctrl+Shift+K")
        m.addSeparator()
        act(m, "Settings...", self.open_settings)
        act(m, "Change master password...", lambda: ChangePasswordDialog(self.vault, self).exec())
        act(m, "Lock", self.lock, "Ctrl+Shift+L")
        m.addSeparator()
        act(m, "Exit", self.close)

        s = self.menuBar().addMenu("&Session")
        act(s, "Reconnect", self._reconnect_current, "Ctrl+Shift+R")
        act(s, "Duplicate session", self._duplicate_current, "Ctrl+Shift+D")
        act(s, "Close tab", lambda: self.close_tab(self.tabs.currentIndex()), "Ctrl+Shift+W")
        act(s, "Next tab", lambda: self._cycle_tab(1), "Ctrl+Tab")
        act(s, "Previous tab", lambda: self._cycle_tab(-1), "Ctrl+Shift+Tab")

        h = self.menuBar().addMenu("&Help")
        act(h, "Keyboard shortcuts", self._show_shortcuts)
        act(h, "About", lambda: QMessageBox.about(
            self, APP_NAME, f"<b>{APP_NAME}</b><br>SSH + RDP connection manager with an "
            f"encrypted credential vault.<br><br>Vault file:<br><small>{self.vault.path}</small>"))

        focus_search = QAction(self)
        focus_search.setShortcut(QKeySequence("Ctrl+Shift+F"))
        focus_search.triggered.connect(lambda: (self.search.setFocus(), self.search.selectAll()))
        self.addAction(focus_search)

    def _show_shortcuts(self):
        QMessageBox.information(self, "Shortcuts", (
            "Ctrl+Shift+N\tNew host\nCtrl+Shift+T\tQuick SSH connect\nCtrl+Shift+F\tSearch hosts\n"
            "Ctrl+Shift+L\tLock vault\nCtrl+Shift+K\tCredentials\n\n"
            "In a terminal:\nCtrl+Shift+C / V\tCopy / paste\nRight-click\tMenu\n"
            "Shift+PgUp/PgDn\tScroll back\nCtrl+Wheel\tFont size\n"
            "Ctrl+Shift+R\tReconnect\nCtrl+Shift+D\tDuplicate session\nCtrl+Shift+W\tClose tab"))

    # ------------------------------------------------------------------ tree
    def refresh_tree(self):
        if not self.vault.is_unlocked:
            self.tree.clear()
            return
        q = self.search.text().strip().lower()
        expanded = {self.tree.topLevelItem(i).text(0) for i in range(self.tree.topLevelItemCount())
                    if self.tree.topLevelItem(i).isExpanded()}
        first_fill = self.tree.topLevelItemCount() == 0
        self.tree.clear()
        groups: dict[str, QTreeWidgetItem] = {}
        hosts = sorted(self.vault.hosts, key=lambda h: (h.get("group", "").lower(), h["name"].lower()))
        for h in hosts:
            hay = " ".join([h["name"], h["host"], h.get("group", ""), h["protocol"],
                            h.get("notes", "")]).lower()
            if q and q not in hay:
                continue
            g = h.get("group") or ""
            parent = self.tree
            if g:
                if g not in groups:
                    gi = QTreeWidgetItem([g])
                    f = gi.font(0)
                    f.setBold(True)
                    gi.setFont(0, f)
                    gi.setFlags(Qt.ItemIsEnabled)
                    self.tree.addTopLevelItem(gi)
                    gi.setExpanded(bool(q) or first_fill or g in expanded)
                    groups[g] = gi
                parent = groups[g]
            default_port = 22 if h["protocol"] == "ssh" else 3389
            addr = h["host"] + ("" if int(h["port"]) == default_port else f":{h['port']}")
            it = QTreeWidgetItem([h["name"], addr])
            it.setIcon(0, self.icon_ssh if h["protocol"] == "ssh" else self.icon_rdp)
            it.setData(0, Qt.UserRole, h["id"])
            it.setToolTip(0, f"{h['protocol'].upper()}  {addr}\n{h.get('notes', '')}".strip())
            if parent is self.tree:
                self.tree.addTopLevelItem(it)
            else:
                parent.addChild(it)

    def _selected_host(self) -> dict | None:
        it = self.tree.currentItem()
        if not it or not it.data(0, Qt.UserRole):
            return None
        return self.vault.get_host(it.data(0, Qt.UserRole))

    def _item_activated(self, item, _col):
        hid = item.data(0, Qt.UserRole)
        if hid:
            self.connect_host(self.vault.get_host(hid))

    def _connect_first_match(self):
        def first(item):
            if item.data(0, Qt.UserRole):
                return item
            for i in range(item.childCount()):
                r = first(item.child(i))
                if r:
                    return r
            return None
        for i in range(self.tree.topLevelItemCount()):
            it = first(self.tree.topLevelItem(i))
            if it:
                self.connect_host(self.vault.get_host(it.data(0, Qt.UserRole)))
                return

    def _tree_menu(self, pos):
        h = self._selected_host()
        m = QMenu(self)
        if h:
            m.addAction("Connect", lambda: self.connect_host(h))
            m.addAction("Edit...", self.edit_selected)
            m.addAction("Duplicate", lambda: self._duplicate_host(h))
            m.addAction("Copy address", lambda: QApplication.clipboard().setText(h["host"]))
            if h["protocol"] == "ssh" and self.vault.get_known_host(h["host"], h["port"]):
                m.addAction("Forget saved host key", lambda: (
                    self.vault.forget_known_host(h["host"], h["port"]),
                    self.statusBar().showMessage(f"Host key for {h['host']} forgotten", 4000)))
            m.addSeparator()
            m.addAction("Delete", self.delete_selected)
            m.addSeparator()
        m.addAction("New host...", self.new_host)
        m.exec(self.tree.viewport().mapToGlobal(pos))

    # -------------------------------------------------------------- host CRUD
    def new_host(self):
        if HostDialog(self.vault, None, self).exec() == QDialog.Accepted:
            self.refresh_tree()

    def edit_selected(self):
        h = self._selected_host()
        if h and HostDialog(self.vault, h, self).exec() == QDialog.Accepted:
            self.refresh_tree()

    def _duplicate_host(self, h):
        d = copy.deepcopy(h)
        d["id"] = new_id()
        d["name"] = h["name"] + " (copy)"
        self.vault.upsert_host(d)
        self.refresh_tree()

    def delete_selected(self):
        h = self._selected_host()
        if h and QMessageBox.question(self, "Delete host", f"Delete '{h['name']}'?") == QMessageBox.Yes:
            self.vault.delete_host(h["id"])
            self.refresh_tree()

    def connect_selected(self):
        h = self._selected_host()
        if h:
            self.connect_host(h)

    def open_credentials(self):
        CredentialsDialog(self.vault, self).exec()

    def open_settings(self):
        SettingsDialog(self.vault, self).exec()

    # ------------------------------------------------------------ connecting
    def _resolve_creds(self, h: dict) -> dict | None:
        """Return {'username','password','private_key','key_passphrase','domain'} or None if cancelled."""
        c = self.vault.get_credential(h.get("credential_id")) or {}
        out = {
            "username": h.get("username") or c.get("username", ""),
            "password": c.get("password", ""),
            "private_key": c.get("private_key", ""),
            "key_passphrase": c.get("key_passphrase", ""),
            "domain": c.get("domain", ""),
        }
        if c:
            return out
        # No saved credential: ask (SSH needs at least a username)
        dlg = AskCredentialsDialog(f"Log in to {h['name']}", out["username"], parent=self)
        if dlg.exec() != QDialog.Accepted:
            return None
        out["username"] = dlg.username.text().strip()
        out["password"] = dlg.password.text()
        if not out["username"]:
            return None
        if dlg.save.isChecked() and h.get("id") and self.vault.get_host(h["id"]):
            cred = self.vault.upsert_credential({"name": f"{out['username']} @ {h['name']}",
                                                 "username": out["username"], "password": out["password"]})
            stored = self.vault.get_host(h["id"])
            stored["credential_id"] = cred["id"]
            self.vault.upsert_host(stored)
        return out

    def connect_host(self, h: dict | None):
        if not h:
            return
        creds = self._resolve_creds(h)
        if creds is None:
            return
        if h["protocol"] == "rdp":
            in_tab = (h.get("rdp") or {}).get("open_in", "tab") == "tab"
            if in_tab and ax_available():
                self._open_rdp_tab(h, creds)
            else:
                self.launch_rdp_external(h, creds)
        else:
            self._open_ssh(h, creds)

    def launch_rdp_external(self, h, creds):
        try:
            rdp.launch_rdp(h["host"], h["port"], creds["username"], creds["password"],
                           creds["domain"], h.get("rdp"))
            self.statusBar().showMessage(f"Launched Remote Desktop to {h['name']}", 6000)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "RDP", f"Could not start Remote Desktop:\n{e}")

    def _open_rdp_tab(self, h, creds):
        tab = RDPTab(self, copy.deepcopy(h), creds)
        idx = self.tabs.addTab(tab, self.icon_rdp, h["name"])
        self.tabs.setCurrentIndex(idx)
        self.stack.setCurrentIndex(1)
        QTimer.singleShot(0, tab.connect_session)  # after layout so the desktop size is right

    def _open_ssh(self, h, creds):
        tab = SSHTab(self, copy.deepcopy(h), creds)
        idx = self.tabs.addTab(tab, self.icon_ssh, h["name"])
        self.tabs.setCurrentIndex(idx)
        self.stack.setCurrentIndex(1)
        tab.term.setFocus()
        QTimer.singleShot(0, tab.connect_session)  # after layout so the PTY size is right

    def quick_connect(self):
        text, ok = QInputDialog.getText(self, "Quick SSH connect", "user@host[:port]")
        if not ok or not text.strip():
            return
        m = re.fullmatch(r"\s*(?:([^@\s]+)@)?([^:\s]+)(?::(\d+))?\s*", text)
        if not m:
            QMessageBox.warning(self, "Quick connect", "Use the form user@host or user@host:port")
            return
        user, host, port = m.group(1) or "", m.group(2), int(m.group(3) or 22)
        h = {"name": f"{user + '@' if user else ''}{host}", "host": host, "port": port,
             "protocol": "ssh", "username": user, "credential_id": None}
        self.connect_host(h)

    def set_tab_state(self, tab, connected: bool):
        i = self.tabs.indexOf(tab)
        if i < 0:
            return
        letter, icon = ("R", self.icon_rdp) if isinstance(tab, RDPTab) else ("S", self.icon_ssh)
        self.tabs.setTabIcon(i, icon if connected else badge_icon(letter, "#767676"))

    def _tab_changed(self, idx):
        if idx < 0:
            self.stack.setCurrentIndex(0)
            return
        w = self.tabs.widget(idx)
        if isinstance(w, SSHTab):
            w.term.setFocus()
        elif isinstance(w, RDPTab) and w.ax is not None:
            w.ax.setFocus()

    def close_tab(self, idx):
        if idx < 0:
            return
        w = self.tabs.widget(idx)
        if isinstance(w, (SSHTab, RDPTab)):
            if w.is_connected and QMessageBox.question(
                    self, "Close session", f"Disconnect from {w.host['name']}?") != QMessageBox.Yes:
                return
            w.close_session()
        self.tabs.removeTab(idx)
        w.deleteLater()
        if self.tabs.count() == 0:
            self.stack.setCurrentIndex(0)

    def _reconnect_current(self):
        w = self.tabs.currentWidget()
        if isinstance(w, (SSHTab, RDPTab)):
            w.reconnect()

    def _duplicate_current(self):
        w = self.tabs.currentWidget()
        if isinstance(w, SSHTab):
            self._open_ssh(w.host, dict(w.creds))
        elif isinstance(w, RDPTab):
            self._open_rdp_tab(w.host, dict(w.creds))

    def _cycle_tab(self, d):
        n = self.tabs.count()
        if n:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + d) % n)

    # --------------------------------------------------------------- locking
    def _check_idle(self):
        if not self.vault.is_unlocked or self._locking:
            return
        mins = int(self.vault.settings.get("auto_lock_minutes", 0) or 0)
        if mins and time.monotonic() - self.activity.last > mins * 60:
            self.lock()

    def lock(self):
        if self._locking:
            return
        self._locking = True
        self.vault.lock()
        self.tree.clear()
        self.hide()
        dlg = UnlockDialog(self.vault)
        dlg.setWindowIcon(self.windowIcon())
        ok = dlg.exec() == QDialog.Accepted
        self._locking = False
        if not ok:
            self._shutdown()
            QApplication.instance().quit()
            return
        self.activity.last = time.monotonic()
        self.refresh_tree()
        self.show()
        self.raise_()
        self.activateWindow()

    # -------------------------------------------------------------- shutdown
    def _shutdown(self):
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, (SSHTab, RDPTab)):
                w.close_session()
        rdp.cleanup_all()

    def closeEvent(self, e):
        live = sum(1 for i in range(self.tabs.count())
                   if isinstance(self.tabs.widget(i), (SSHTab, RDPTab)) and self.tabs.widget(i).is_connected)
        if live and QMessageBox.question(self, "Quit", f"{live} session(s) are open. Quit anyway?") \
                != QMessageBox.Yes:
            e.ignore()
            return
        self._shutdown()
        self.vault.lock()
        e.accept()
