"""Main window: host tree, SSH tabs, RDP launching, locking."""
from __future__ import annotations

import copy
import re
import threading
import time

import os

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (QApplication, QDialog, QGridLayout, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
                               QPushButton, QSizePolicy, QSplitter, QStackedWidget, QStyledItemDelegate, QTabBar,
                               QTabWidget, QToolBar, QToolButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from . import rdp, rdp_native, updates
from .dialogs import (AskCredentialsDialog, ChangePasswordDialog, CredentialsDialog, HostDialog,
                      SettingsDialog, UnlockDialog)
from .local_shell import TERMINAL_TOOLTIP, LocalTab, available_shells
from .platform_utils import (IS_MAC, IS_WINDOWS, foreground_input_idle_seconds, open_file, rdp_log_path,
                             serial_port_word, shortcut_label)
from .rdp_native import NativeRDPTab
from .vnc import VNCTab
from .notes_panel import NotesPanel
from .rdp_tab import RDPTab, ax_available
from .secure_clipboard import clear_secret, copy_secret
from .serial_console import ConsoleConnectDialog, SerialTab, describe, serial_config
from .ssh_session import SSHSession
from .terminal_widget import TerminalWidget
from .theme import C, app_icon, app_logo, line_icon, protocol_icon, set_variant
from .vault import Vault, VaultError, new_id

APP_NAME = "Nexus"


SECRET_FIELDS = ("password", "private_key", "key_passphrase")


def forget_secrets(creds: dict) -> None:
    """Drop secrets held by an open tab (on lock). Reconnecting fetches them again."""
    for k in SECRET_FIELDS:
        creds.pop(k, None)
    creds["_cleared"] = True


# ----------------------------------------------------------------------- tab
class SSHTab(QWidget):
    protocol = "ssh"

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

    def forget_secrets(self):
        forget_secrets(self.creds)

    def connect_session(self):
        if not self.main.vault.is_unlocked:
            return  # never connect without the saved host keys to check against
        if self.creds.get("_cleared"):
            fresh = self.main._resolve_creds(self.host)
            if fresh is None:
                self.term.write_local("\x1b[33m[Reconnect cancelled.]\x1b[0m\n")
                self.main.set_tab_state(self, connected=False)
                return
            self.creds = fresh
        h, c = self.host, self.creds
        known = self.main.vault.get_known_host(h["host"], h["port"])
        cols, rows = self.term.grid_size()
        self.term.reset_modes()  # don't inherit modes from the last session
        self.session = SSHSession(h["host"], h["port"], c["username"], c.get("password"),
                                  c.get("private_key"), c.get("key_passphrase"), known, cols, rows,
                                  legacy_algorithms=bool(h.get("ssh_legacy")))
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
        if self.sender() is not self.session:
            return  # a session this tab already replaced (reconnect)
        self.term.active = True
        self.term.setFocus()
        if self.session.accepted_host_key and self.main.vault.is_unlocked:
            kt, kb = self.session.accepted_host_key
            try:
                self.main.vault.set_known_host(self.host["host"], self.host["port"], kt, kb)
            except VaultError as e:
                msg = str(e).replace("\n", " ")
                self.term.write_local(f"\x1b[33m[The host key couldn't be saved, so you'll be asked "
                                      f"again next time. {msg}]\x1b[0m\n")
        cols, rows = self.term.grid_size()
        self.session.resize(cols, rows)
        self.main.set_tab_state(self, connected=True)

    def _on_closed(self, reason: str):
        if self.sender() is not self.session:
            return  # a session this tab already replaced (reconnect)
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


RDP_TABS = (RDPTab, NativeRDPTab)
SESSION_TABS = (SSHTab, RDPTab, NativeRDPTab, LocalTab, SerialTab)


# --------------------------------------------------------------- idle watcher
class MiddleElideDelegate(QStyledItemDelegate):
    """Shorten long addresses in the middle so both the start and the domain stay visible."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.textElideMode = Qt.ElideMiddle


class HostTree(QTreeWidget):
    """Host list that reports resizes, so the columns can be refitted."""

    resized = Signal()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.resized.emit()


class ActivityFilter(QObject):
    def __init__(self):
        super().__init__()
        self.last = time.monotonic()

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.KeyPress, QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.Wheel):
            self.last = time.monotonic()
        return False


class UpdateChecker(QObject):
    """Runs updates.check() on a background thread and reports back on the UI thread."""
    done = Signal(object, bool)  # UpdateStatus, manual

    def __init__(self):
        super().__init__()
        self.running = False

    def start(self, manual: bool):
        if self.running:
            return
        self.running = True

        def run():
            try:
                status = updates.check()
            except Exception as e:  # noqa: BLE001
                status = updates.UpdateStatus("error", str(e))
            self.running = False
            self.done.emit(status, manual)

        threading.Thread(target=run, name="update-check", daemon=True).start()


# -------------------------------------------------------------------- window
class MainWindow(QMainWindow):
    def __init__(self, vault: Vault):
        super().__init__()
        self.vault = vault
        self.setWindowTitle(APP_NAME)
        self.resize(1320, 820)
        self.setWindowIcon(app_icon())
        self.icons = {p: protocol_icon(p) for p in ("ssh", "rdp", "vnc", "serial", "local")}
        self.icon_ssh, self.icon_rdp = self.icons["ssh"], self.icons["rdp"]

        # left: hosts
        left = QWidget()
        left.setObjectName("sidebar")
        left.setAttribute(Qt.WA_StyledBackground, True)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(10, 12, 10, 10)
        ll.setSpacing(8)
        head = QHBoxLayout()
        title = QLabel("HOSTS")
        title.setObjectName("sidebarTitle")
        self.count_badge = QLabel("0")
        self.count_badge.setObjectName("countBadge")
        head.addWidget(title, 0, Qt.AlignVCenter)
        head.addWidget(self.count_badge, 0, Qt.AlignVCenter)
        head.addStretch()
        add_btn = QPushButton()
        add_btn.setIcon(line_icon("plus", C["muted"], 16))
        add_btn.setToolTip(shortcut_label("New host (Ctrl+Shift+N)"))
        add_btn.setFixedSize(28, 26)
        set_variant(add_btn, "ghost")
        add_btn.clicked.connect(self.new_host)
        head.addWidget(add_btn)
        ll.addLayout(head)

        self.search = QLineEdit()
        self.search.setObjectName("searchBox")
        self.search.setPlaceholderText(shortcut_label("Search hosts   Ctrl+Shift+F"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(line_icon("search", C["dim"], 16), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self.refresh_tree)
        self.search.returnPressed.connect(self._connect_first_match)
        ll.addWidget(self.search)

        self.tree = HostTree()
        self.tree.setHeaderLabels(["Name", "Address"])
        self.tree.setHeaderHidden(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        # address column is sized by _fit_columns (capped), never by its longest entry,
        # so a long hostname can't squeeze the name column to nothing
        self.tree.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self.tree.setTextElideMode(Qt.ElideRight)            # names: "Domain contr..."
        self.tree.setItemDelegateForColumn(1, MiddleElideDelegate(self.tree))  # "ec2-52...aws.com"
        self.tree.resized.connect(self._fit_columns)
        self.tree.setIconSize(QSize(20, 20))
        self.tree.setIndentation(14)
        self.tree.setRootIsDecorated(True)
        self.tree.itemActivated.connect(self._item_activated)
        # folders the user left open, restored on next launch (stored in the encrypted vault)
        self._expanded = set(vault.settings.get("expanded_groups") or [])
        self._filling = False
        self.tree.itemExpanded.connect(lambda it: self._group_toggled(it, True))
        self.tree.itemCollapsed.connect(lambda it: self._group_toggled(it, False))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        self.empty = QLabel()
        self.empty.setObjectName("emptyState")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        self.tree_stack = QStackedWidget()
        self.tree_stack.addWidget(self.tree)
        self.tree_stack.addWidget(self.empty)
        ll.addWidget(self.tree_stack, 1)

        row = QHBoxLayout()
        row.setSpacing(6)
        for text, slot, variant in (("Edit", self.edit_selected, None),
                                    ("Delete", self.delete_selected, "danger"),
                                    ("Connect", self.connect_selected, "primary")):
            b = QPushButton(text)
            b.clicked.connect(slot)
            if variant:
                set_variant(b, variant)
            row.addWidget(b, 2 if variant == "primary" else 1)
        ll.addLayout(row)

        # right: tabs or welcome
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.setIconSize(QSize(16, 16))
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_welcome())
        self.stack.addWidget(self.tabs)

        self.split = split = QSplitter()
        split.setHandleWidth(1)
        self.notes = NotesPanel(self.vault, self.vault.settings.get("font_family"))
        self.notes.setObjectName("sidebar")
        self.notes.setAttribute(Qt.WA_StyledBackground, True)
        self.side = QTabWidget()
        self.side.setObjectName("sideTabs")
        self.side.setDocumentMode(True)
        self.side.tabBar().setExpanding(True)
        self.side.tabBar().setDrawBase(False)
        self.side.addTab(left, "Hosts")
        self.side.addTab(self.notes, "Notes")
        self.side.setCurrentIndex(1 if self.vault.settings.get("side_tab") == "notes" else 0)
        split.addWidget(self.side)
        split.addWidget(self.stack)
        split.setStretchFactor(1, 1)
        split.setCollapsible(0, False)
        split.setSizes([300, 1020])
        self.setCentralWidget(split)
        self._side_width = 300  # width to bring the sidebar back at
        self._fs_tab = None       # an RDP tab shown full screen (macOS / Linux)
        self._fs_restore = None   # what to put back when it leaves full screen
        self._build_toolbar()
        self._build_menus()
        self._build_statusbar()

        # auto-lock
        self.activity = ActivityFilter()
        QApplication.instance().installEventFilter(self.activity)
        self.lock_timer = QTimer(self)
        self.lock_timer.timeout.connect(self._check_idle)
        self.lock_timer.start(10_000)

        # update check: shortly after starting, then twice a day (Settings can turn it off)
        self._update_status_found = None
        self._update_on_quit = False
        self.update_checker = UpdateChecker()
        self.update_checker.done.connect(self._update_checked)
        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(lambda: self._check_for_updates(manual=False))
        self.update_timer.start(12 * 3600 * 1000)
        QTimer.singleShot(15_000, lambda: self._check_for_updates(manual=False))
        self._locking = False

        self.refresh_tree()
        self.set_sidebar_visible(bool(self.vault.settings.get("sidebar_visible", True)))

    # ------------------------------------------------------------ chrome
    def _build_toolbar(self):
        tb = QToolBar("Main")
        tb.setObjectName("mainToolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setIconSize(QSize(17, 17))
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        tb.toggleViewAction().setVisible(False)
        self.addToolBar(Qt.TopToolBarArea, tb)

        def add(icon, text, slot, tip):
            a = tb.addAction(line_icon(icon, C["text"]), text)
            a.setToolTip(tip)
            a.triggered.connect(slot)
            return a

        # sidebar toggle first, so it's always in the same place (also View > Show sidebar)
        self.side_btn = QToolButton()
        self.side_btn.setIcon(line_icon("sidebar", C["text"]))
        self.side_btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.side_btn.setCheckable(True)
        self.side_btn.setChecked(True)
        self.side_btn.setFocusPolicy(Qt.NoFocus)
        self.side_btn.clicked.connect(lambda on: self.set_sidebar_visible(on))
        tb.addWidget(self.side_btn)
        add("plus", "New host", self.new_host, shortcut_label("Add a saved host (Ctrl+Shift+N)"))
        add("terminal", "Quick SSH", self.quick_connect, shortcut_label("Connect to user@host without saving (Ctrl+Shift+T)"))
        # Terminal: click opens the default shell, the arrow picks a specific one
        term_btn = QToolButton()
        term_btn.setText("Terminal")
        term_btn.setIcon(line_icon("prompt", C["text"]))
        term_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        term_btn.setToolTip(shortcut_label(f"{TERMINAL_TOOLTIP} (Ctrl+Shift+E)"))
        term_btn.setPopupMode(QToolButton.MenuButtonPopup)
        term_menu = QMenu(term_btn)
        for sh in available_shells():
            term_menu.addAction(sh["label"], lambda k=sh["key"]: self.open_local_terminal(k))
        term_btn.setMenu(term_menu)
        term_btn.clicked.connect(lambda: self.open_local_terminal())
        tb.addWidget(term_btn)
        add("plug", "Console", self.console_connect, shortcut_label(f"Connect to a serial console / {serial_port_word()} (Ctrl+Shift+S)"))
        add("key", "Credentials", self.open_credentials, shortcut_label("Manage saved credentials (Ctrl+Shift+K)"))
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        add("gear", "Settings", self.open_settings, "Auto-lock, terminal font, scrollback")
        add("lock", "Lock", self.lock, shortcut_label("Lock the vault now (Ctrl+Shift+L)"))

    def _build_welcome(self) -> QWidget:
        page = QWidget()
        page.setObjectName("welcome")
        page.setAttribute(Qt.WA_StyledBackground, True)
        outer = QVBoxLayout(page)
        outer.addStretch(3)
        col = QVBoxLayout()
        col.setSpacing(8)
        logo = QLabel()
        logo.setPixmap(app_logo(64))
        logo.setAlignment(Qt.AlignCenter)
        col.addWidget(logo)
        col.addSpacing(6)
        title = QLabel(APP_NAME)
        title.setObjectName("welcomeTitle")
        title.setAlignment(Qt.AlignCenter)
        col.addWidget(title)
        sub = QLabel("Double-click a host to connect. SSH, RDP, console and local terminal "
                     "sessions open in tabs here.")
        sub.setObjectName("welcomeSub")
        sub.setAlignment(Qt.AlignCenter)
        col.addWidget(sub)
        col.addSpacing(18)

        cards = QGridLayout()
        cards.setHorizontalSpacing(12)
        cards.setVerticalSpacing(12)
        for i, (icon, color, head, desc, slot) in enumerate((
                ("plus", C["accent"], "New host", "Save an SSH, RDP or console host", self.new_host),
                ("terminal", C["ssh"], "Quick SSH", "Connect to user@host once", self.quick_connect),
                ("plug", C["serial"], "Console", f"Serial / {serial_port_word()} connection", self.console_connect),
                ("prompt", C["local"], "Terminal", "Command Prompt or PowerShell",
                 lambda: self.open_local_terminal()),
                ("key", C["warn"], "Credentials", "Passwords and SSH keys", self.open_credentials),
                ("gear", C["muted"], "Settings", "Auto-lock, font, scrollback", self.open_settings))):
            b = QPushButton(f"{head}\n{desc}")
            set_variant(b, "card")
            b.setIcon(line_icon(icon, color, 22))
            b.setIconSize(QSize(22, 22))
            b.setMinimumSize(200, 64)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(slot)
            cards.addWidget(b, i // 3, i % 3)
        wrap = QHBoxLayout()
        wrap.addStretch()
        wrap.addLayout(cards)
        wrap.addStretch()
        col.addLayout(wrap)
        col.addSpacing(18)
        keys = QLabel(shortcut_label("Ctrl+Shift+N  new host   ·   Ctrl+Shift+T  quick SSH   ·   Ctrl+Shift+S  console   ·   "
                                     "Ctrl+Shift+E  terminal   ·   Ctrl+Shift+L  lock"))
        keys.setObjectName("hint")
        keys.setAlignment(Qt.AlignCenter)
        col.addWidget(keys)
        outer.addLayout(col)
        outer.addStretch(4)
        return page

    def _build_statusbar(self):
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        self.lock_status = QLabel()
        self.vault_status = QLabel()
        self.update_btn = QPushButton("Update available")
        set_variant(self.update_btn, "primary")
        self.update_btn.setCursor(Qt.PointingHandCursor)
        self.update_btn.setToolTip("A newer version of Nexus is on GitHub")
        self.update_btn.clicked.connect(lambda: self._show_update(self._update_status_found))
        self.update_btn.hide()
        sb.addPermanentWidget(self.update_btn)
        sb.addPermanentWidget(self.vault_status)
        sb.addPermanentWidget(self.lock_status)
        self._update_status()

    def _update_status(self):
        if not self.vault.is_unlocked:
            return
        mins = int(self.vault.settings.get("auto_lock_minutes", 0) or 0)
        self.lock_status.setText(f"Auto-lock: {mins} min" if mins else "Auto-lock: off")
        self.vault_status.setText(f"Vault: {os.path.basename(self.vault.path)}"
                                  + ("  ·  Stays signed in" if self.vault.stays_signed_in else ""))
        self.vault_status.setToolTip(self.vault.path)
        if self.vault.signed_in_automatically:
            self.vault.signed_in_automatically = False  # say it once per launch
            self.statusBar().showMessage("Signed in automatically (Stay signed in is on - see Settings).", 8000)
        elif self.vault.short_master_password:
            self.statusBar().showMessage(
                "Your master password is shorter than 12 characters. Consider changing it: "
                "Vault > Change master password.", 20000)
        else:
            self.statusBar().showMessage("Vault unlocked", 4000)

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
        act(m, "Console connect...", self.console_connect, "Ctrl+Shift+S")
        act(m, "Local terminal", lambda: self.open_local_terminal(), "Ctrl+Shift+E")
        act(m, "Credentials...", self.open_credentials, "Ctrl+Shift+K")
        act(m, "New note", self._new_note, "Ctrl+Shift+J")
        m.addSeparator()
        act(m, "Settings...", self.open_settings, "Ctrl+,")
        act(m, "Change master password...", lambda: ChangePasswordDialog(self.vault, self).exec())
        act(m, "Lock", self.lock, "Ctrl+Shift+L")
        m.addSeparator()
        act(m, "Exit", self.close)

        s = self.menuBar().addMenu("&Session")
        act(s, "Reconnect", self._reconnect_current, "Ctrl+Shift+R")
        act(s, "Duplicate session", self._duplicate_current, "Ctrl+Shift+D")
        act(s, "Close tab", lambda: self.close_tab(self.tabs.currentIndex()), "Ctrl+Shift+W")
        full = act(s, "Full screen (RDP)", self._toggle_fullscreen_current)
        full.setShortcuts([QKeySequence("Ctrl+Shift+Return"), QKeySequence("Ctrl+Shift+Enter")])
        self.addAction(full)  # still works while the menu bar is hidden in full screen
        # Cmd+Tab is the Mac's app switcher, so tabs cycle with Cmd+Shift+] / [ there
        act(s, "Next tab", lambda: self._cycle_tab(1), "Ctrl+Shift+]" if IS_MAC else "Ctrl+Tab")
        act(s, "Previous tab", lambda: self._cycle_tab(-1), "Ctrl+Shift+[" if IS_MAC else "Ctrl+Shift+Tab")

        view = self.menuBar().addMenu("V&iew")
        self.side_action = act(view, "Show sidebar", lambda: self.set_sidebar_visible(self.side_action.isChecked()),
                               "Ctrl+Shift+B")
        self.side_action.setCheckable(True)
        self.side_action.setChecked(True)

        h = self.menuBar().addMenu("&Help")
        act(h, "Keyboard shortcuts", self._show_shortcuts)
        act(h, "RDP log...", self._open_rdp_log)
        act(h, "Check for updates...", lambda: self._check_for_updates(manual=True))
        act(h, "About", lambda: QMessageBox.about(
            self, APP_NAME, f"<b>{APP_NAME}</b><br>SSH + RDP connection manager with an "
            f"encrypted credential vault.<br><br>Version: {updates.version_text()}"
            f"<br><br>Vault file:<br><small>{self.vault.path}</small>"))

        focus_search = QAction(self)
        focus_search.setShortcut(QKeySequence("Ctrl+Shift+F"))
        focus_search.triggered.connect(self._focus_search)
        self.addAction(focus_search)

    def _show_shortcuts(self):
        L = shortcut_label
        copy_paste = "Cmd+C / Cmd+V" if IS_MAC else "Ctrl+Shift+C / V"
        tabs = "Cmd+Shift+] / [" if IS_MAC else "Ctrl+Tab / Ctrl+Shift+Tab"
        QMessageBox.information(self, "Shortcuts", (
            f"{L('Ctrl+Shift+N')}\tNew host\n{L('Ctrl+Shift+T')}\tQuick SSH connect\n{L('Ctrl+Shift+S')}\tConsole connect\n"
            f"{L('Ctrl+Shift+E')}\tLocal terminal\n{L('Ctrl+Shift+F')}\tSearch hosts\n{L('Ctrl+Shift+B')}\tShow / hide sidebar\n"
            f"{L('Ctrl+Shift+L')}\tLock vault\n{L('Ctrl+Shift+K')}\tCredentials\n{L('Ctrl+Shift+J')}\tNew note\n"
            f"{tabs}\tNext / previous tab\n\n"
            f"In a terminal:\n{copy_paste}\tCopy / paste\nRight-click\tMenu\n"
            f"Shift+PgUp/PgDn\tScroll back\n{L('Ctrl')}+Wheel\tFont size\n"
            f"{L('Ctrl+Shift+R')}\tReconnect\n{L('Ctrl+Shift+D')}\tDuplicate session\n{L('Ctrl+Shift+W')}\tClose tab\n"
            f"{L('Ctrl+Shift+Enter')}\tRDP full screen / exit"
            + ("\n\nThe Control key goes to the shell (Control+C, Control+R...)." if IS_MAC else "")))

    def _open_rdp_log(self):
        p = rdp_log_path()
        if not os.path.exists(p):
            QMessageBox.information(self, "RDP log", "No RDP log yet. It's written by RDP tabs on macOS and Linux.")
            return
        open_file(p)

    # ------------------------------------------------------------------ tree
    def refresh_tree(self):
        if not self.vault.is_unlocked:
            self.tree.clear()
            return
        total = len(self.vault.hosts)
        self.count_badge.setText(str(total))
        q = self.search.text().strip().lower()
        self._filling = True  # expand/collapse signals during a rebuild aren't user actions
        self.tree.clear()
        groups: dict[str, QTreeWidgetItem] = {}
        hosts = sorted(self.vault.hosts, key=lambda h: (h.get("group", "").lower(), h["name"].lower()))
        for h in hosts:
            hay = " ".join([h["name"], h["host"], h.get("group", ""), h["protocol"],
                            "console" if h["protocol"] == "serial" else "", h.get("notes", "")]).lower()
            if q and q not in hay:
                continue
            g = h.get("group") or ""
            parent = self.tree
            if g:
                if g not in groups:
                    gi = QTreeWidgetItem([g.upper()])
                    f = gi.font(0)
                    f.setBold(True)
                    f.setPointSizeF(f.pointSizeF() * 0.85)
                    gi.setFont(0, f)
                    gi.setForeground(0, QColor(C["muted"]))
                    gi.setFlags(Qt.ItemIsEnabled)
                    gi.setData(0, Qt.UserRole + 1, g)
                    self.tree.addTopLevelItem(gi)
                    gi.setFirstColumnSpanned(True)  # folder names use the full row width
                    gi.setExpanded(bool(q) or g in self._expanded)
                    groups[g] = gi
                parent = groups[g]
            if h["protocol"] == "serial":
                addr = f"{h['host']}  {serial_config(h)['baud']}"
            else:
                default_port = {"ssh": 22, "rdp": 3389, "vnc": 5900}.get(h["protocol"])
                addr = h["host"] + ("" if int(h["port"]) == default_port else f":{h['port']}")
            it = QTreeWidgetItem([h["name"], addr])
            it.setForeground(1, QColor(C["dim"]))
            it.setToolTip(1, addr)
            it.setIcon(0, self.icons.get(h["protocol"], self.icon_ssh))
            it.setData(0, Qt.UserRole, h["id"])
            kind = ("CONSOLE  " + describe(serial_config(h))) if h["protocol"] == "serial" else h["protocol"].upper()
            it.setToolTip(0, f"{kind}  {h['host'] if h['protocol'] == 'serial' else addr}\n"
                             f"{h.get('notes', '')}".strip())
            if parent is self.tree:
                self.tree.addTopLevelItem(it)
            else:
                parent.addChild(it)
        if total == 0:
            self.empty.setText(shortcut_label("No hosts yet.\n\nClick  +  or press Ctrl+Shift+N\nto add your first server."))
            self.tree_stack.setCurrentIndex(1)
        elif self.tree.topLevelItemCount() == 0:
            self.empty.setText(f"No hosts match \u201c{self.search.text().strip()}\u201d.")
            self.tree_stack.setCurrentIndex(1)
        else:
            self.tree_stack.setCurrentIndex(0)
        self._filling = False
        self._fit_columns()

    def _fit_columns(self):
        """Address column: as wide as the longest address, but at most ~45% of the
        sidebar, so host names always keep most of the room (long ones are elided)."""
        fm = self.tree.fontMetrics()
        widest = 0
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for it in [top] + [top.child(j) for j in range(top.childCount())]:
                if it.data(0, Qt.UserRole):
                    widest = max(widest, fm.horizontalAdvance(it.text(1)))
        cap = max(70, int(self.tree.viewport().width() * 0.45))
        self.tree.header().resizeSection(1, min(widest + 18, cap))

    def _group_toggled(self, item: QTreeWidgetItem, expanded: bool):
        group = item.data(0, Qt.UserRole + 1)
        # ignore rebuilds and search results (search temporarily opens every matching folder)
        if not group or self._filling or self.search.text().strip():
            return
        if expanded:
            self._expanded.add(group)
        else:
            self._expanded.discard(group)

    def _save_ui_state(self):
        """Remember open folders in the vault. Called on lock and exit, not on every click."""
        if not self.vault.is_unlocked:
            return
        groups = {h.get("group") for h in self.vault.hosts if h.get("group")}
        state = sorted(self._expanded & groups)
        side = "notes" if self.side.currentIndex() == 1 else "hosts"
        shown = self.side_action.isChecked()
        s = self.vault.settings
        if s.get("expanded_groups") != state or s.get("side_tab", "hosts") != side \
                or s.get("sidebar_visible", True) != shown:
            s["expanded_groups"] = state
            s["side_tab"] = side
            s["sidebar_visible"] = shown
            try:
                self.vault.save()
            except Exception:  # noqa: BLE001 - never block lock/exit over a UI preference
                pass

    def _new_note(self):
        self.set_sidebar_visible(True)
        self.side.setCurrentIndex(1)
        self.notes.new_note()

    def _focus_search(self):
        self.set_sidebar_visible(True)
        self.side.setCurrentIndex(0)
        self.search.setFocus()
        self.search.selectAll()

    def set_sidebar_visible(self, visible: bool):
        """Show or hide the Hosts / Notes sidebar, so a session (an RDP desktop especially)
        gets the whole width. Remembered between launches (saved with the other UI state)."""
        if self._fs_tab is not None:
            self.exit_tab_fullscreen()  # full screen hides it anyway: come back to the normal window
        if visible == self.side.isHidden():  # (isHidden: works before the window is shown, too)
            if not visible:
                self._side_width = max(180, self.split.sizes()[0])
            self.side.setVisible(visible)
            if visible:
                total = sum(self.split.sizes()) or self.split.width()
                self.split.setSizes([self._side_width, max(200, total - self._side_width)])
        for w in (self.side_action, self.side_btn):
            w.blockSignals(True)
            w.setChecked(visible)
            w.blockSignals(False)
        tip = "Hide the sidebar for more room" if visible else "Show the sidebar (hosts and notes)"
        self.side_btn.setToolTip(shortcut_label(f"{tip} (Ctrl+Shift+B)"))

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
                m.addAction("Forget saved host key", lambda: self._forget_host_key(h))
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

    def _vault_change(self, fn, *args) -> bool:
        """Run a vault change; if it can't be saved, say so (the change is undone)."""
        try:
            fn(*args)
            return True
        except VaultError as e:
            QMessageBox.warning(self, "Not saved", f"{e}\n\nNothing was changed.")
            return False

    def _forget_host_key(self, h):
        if self._vault_change(self.vault.forget_known_host, h["host"], h["port"]):
            self.statusBar().showMessage(f"Host key for {h['host']} forgotten", 4000)

    def _duplicate_host(self, h):
        d = copy.deepcopy(h)
        d["id"] = new_id()
        d["name"] = h["name"] + " (copy)"
        if self._vault_change(self.vault.upsert_host, d):
            self.refresh_tree()

    def delete_selected(self):
        h = self._selected_host()
        if h and QMessageBox.question(self, "Delete host", f"Delete '{h['name']}'?") == QMessageBox.Yes:
            if self._vault_change(self.vault.delete_host, h["id"]):
                self.refresh_tree()

    def connect_selected(self):
        h = self._selected_host()
        if h:
            self.connect_host(h)

    def open_credentials(self):
        CredentialsDialog(self.vault, self).exec()

    def open_settings(self):
        if SettingsDialog(self.vault, self).exec() == QDialog.Accepted:
            self._update_status()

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
        saved_host = bool(h.get("id") and self.vault.get_host(h["id"]))
        dlg = AskCredentialsDialog(f"Log in to {h['name']}", out["username"], parent=self,
                                   save_label=None if saved_host else "Save in Credentials for later")
        if dlg.exec() != QDialog.Accepted:
            return None
        out["username"] = dlg.username.text().strip()
        out["password"] = dlg.password.text()
        if not out["username"] and h["protocol"] != "vnc":  # VNC servers other than Macs use only a password
            return None
        if dlg.save.isChecked():
            # a saved host is linked to the new credential; for Quick SSH (no saved host) the
            # credential is still kept, to pick in the Credentials window or a new host
            try:
                where = h["name"] if saved_host else h["host"]  # Quick SSH names are user@host already
                cred = self.vault.upsert_credential({"name": f"{out['username']} @ {where}",
                                                     "username": out["username"],
                                                     "password": out["password"]})
                stored = self.vault.get_host(h["id"]) if saved_host else None
                if stored is not None:
                    self.vault.upsert_host(dict(stored, credential_id=cred["id"]))
                self.statusBar().showMessage(f"Saved credential '{cred['name']}'", 6000)
            except VaultError as e:
                QMessageBox.warning(self, "Not saved", f"{e}\n\nConnecting without saving the credential.")
        return out

    def connect_host(self, h: dict | None):
        if not h:
            return
        if h["protocol"] == "serial":
            self._open_serial(h)  # console logins are typed in the tab; nothing to resolve up front
            return
        creds = self._resolve_creds(h)
        if creds is None:
            return
        if h["protocol"] == "vnc":
            self._open_rdp_tab(h, creds, VNCTab)
        elif h["protocol"] == "rdp":
            in_tab = (h.get("rdp") or {}).get("open_in", "tab") == "tab"
            if in_tab and IS_WINDOWS and ax_available():
                self._open_rdp_tab(h, creds)
            elif in_tab and not IS_WINDOWS and rdp_native.available():
                self._open_rdp_tab(h, creds, NativeRDPTab)
            else:
                if in_tab and not IS_WINDOWS:
                    self.statusBar().showMessage(
                        f"RDP tabs unavailable: {rdp_native.unavailable_reason()}", 15_000)
                self.launch_rdp_external(h, creds)
        else:
            self._open_ssh(h, creds)

    def launch_rdp_external(self, h, creds):
        try:
            result = rdp.launch_rdp(h["host"], h["port"], creds["username"], creds["password"],
                                    creds["domain"], h.get("rdp"))
            self.statusBar().showMessage(f"Launched Remote Desktop to {h['name']}", 6000)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "RDP", f"Could not start Remote Desktop:\n{e}")
            return
        if isinstance(result, str) and creds.get("password"):
            self._offer_password_copy(h, creds["password"], app_name=result)

    def _offer_password_copy(self, h, password, app_name="Windows App"):
        """Mac: Windows App can't receive the password, so offer it on the clipboard briefly."""
        box = QMessageBox(QMessageBox.Information, "Remote Desktop",
                          f"{h['name']} is opening in {app_name}.\n\n"
                          "When it asks for the password, you can paste it. "
                          "The clipboard is cleared again after 30 seconds.", parent=self)
        copy_btn = box.addButton("Copy password", QMessageBox.AcceptRole)
        box.addButton("Close", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is copy_btn:
            copy_secret(password, seconds=30)  # also cleared on lock and quit
            self.statusBar().showMessage("Password copied - clipboard clears in 30 seconds", 30_000)

    def _open_rdp_tab(self, h, creds, tab_class=RDPTab):
        tab = tab_class(self, copy.deepcopy(h), creds)
        self._add_tab(tab, self.icon_rdp, h["name"])
        self.stack.setCurrentIndex(1)
        QTimer.singleShot(0, tab.connect_session)  # after layout so the desktop size is right

    def _open_ssh(self, h, creds):
        tab = SSHTab(self, copy.deepcopy(h), creds)
        self._add_tab(tab, self.icon_ssh, h["name"])
        self.stack.setCurrentIndex(1)
        tab.term.setFocus()
        QTimer.singleShot(0, tab.connect_session)  # after layout so the PTY size is right

    def _open_serial(self, h: dict):
        # a COM port can only be opened once: jump to the tab that already has it
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, SerialTab) and w.port.lower() == h["host"].lower() and w.is_connected:
                self.tabs.setCurrentIndex(i)
                self.stack.setCurrentIndex(1)
                self.statusBar().showMessage(f"{h['host']} is already open in this tab", 4000)
                return
        tab = SerialTab(self, copy.deepcopy(h))
        self._add_tab(tab, self.icons["serial"], h["name"])
        self.stack.setCurrentIndex(1)
        tab.term.setFocus()
        QTimer.singleShot(0, tab.connect_session)

    def console_connect(self):
        groups = sorted({h.get("group", "") for h in self.vault.hosts if h.get("group")})
        dlg = ConsoleConnectDialog(groups, self)
        if dlg.exec() != QDialog.Accepted:
            return
        h = dlg.host()
        if dlg.save.isChecked():
            try:
                h = self.vault.upsert_host(h)
                self.refresh_tree()
            except VaultError as e:
                QMessageBox.warning(self, "Not saved", f"{e}\n\nOpening the console without saving it.")
        self._open_serial(h)

    def open_local_terminal(self, shell_key: str | None = None):
        tab = LocalTab(self, shell_key)
        self._add_tab(tab, self.icons["local"], tab.host["name"])
        self.stack.setCurrentIndex(1)
        tab.term.setFocus()
        QTimer.singleShot(0, tab.connect_session)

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

    def _add_tab(self, tab: QWidget, icon, title: str) -> int:
        idx = self.tabs.addTab(tab, icon, title)
        close = QToolButton()
        close.setObjectName("tabClose")
        close.setIcon(line_icon("close", C["muted"], 12))
        close.setIconSize(QSize(12, 12))
        close.setToolTip(shortcut_label("Close tab (Ctrl+Shift+W)"))
        close.setCursor(Qt.PointingHandCursor)
        close.clicked.connect(lambda: self.close_tab(self.tabs.indexOf(tab)))
        self.tabs.tabBar().setTabButton(idx, QTabBar.RightSide, close)
        self.tabs.setCurrentIndex(idx)
        return idx

    def set_tab_state(self, tab, connected: bool):
        i = self.tabs.indexOf(tab)
        if i < 0:
            return
        self.tabs.setTabIcon(i, protocol_icon(tab.protocol, "connected" if connected else "offline"))
        self.tabs.setTabToolTip(i, f"{tab.host['name']} - {'connected' if connected else 'not connected'}")

    # ----------------------------------------------------------- full screen
    def _toggle_fullscreen_current(self):
        if self._fs_tab is not None:
            self._fs_tab.leave_fullscreen()
            return
        w = self.tabs.currentWidget()
        if isinstance(w, RDP_TABS) and w.is_connected:
            w.go_fullscreen()

    def enter_tab_fullscreen(self, tab):
        """Fill the screen with one RDP tab: hide everything else in the window."""
        if self._fs_tab is not None:
            self.exit_tab_fullscreen()
        chrome = [self.side, self.split.handle(1), self.statusBar(), self.tabs.tabBar(),
                  *(t for t in self.findChildren(QToolBar) if t.parent() is self)]
        if not IS_MAC:  # the Mac menu bar is at the top of the screen, not in the window
            chrome.append(self.menuBar())
        self._fs_restore = {
            "hidden": [w for w in chrome if w.isVisible()],
            "maximized": self.isMaximized(),
            "fullscreen": self.isFullScreen(),
        }
        for w in self._fs_restore["hidden"]:
            w.hide()
        self._fs_tab = tab
        self.showFullScreen()

    def exit_tab_fullscreen(self):
        tab, self._fs_tab = self._fs_tab, None
        if tab is None:
            return
        r, self._fs_restore = self._fs_restore or {}, None
        if not r.get("fullscreen") and self.isFullScreen():
            self.showMaximized() if r.get("maximized") else self.showNormal()
        for w in r.get("hidden", []):
            w.show()
        try:
            tab.fullscreen_ended()
        except RuntimeError:
            pass  # the tab was already deleted

    def changeEvent(self, e):
        super().changeEvent(e)
        # left full screen some other way (the green button or the window menu on a Mac,
        # the window manager on Linux): put the window's chrome back
        if e.type() == QEvent.Type.WindowStateChange and self._fs_tab is not None \
                and not self.isFullScreen():
            QTimer.singleShot(0, self._check_fullscreen_left)

    def _check_fullscreen_left(self):
        if self._fs_tab is not None and not self.isFullScreen():
            self.exit_tab_fullscreen()

    def _tab_changed(self, idx):
        if self._fs_tab is not None and self.tabs.widget(idx) is not self._fs_tab:
            self.exit_tab_fullscreen()  # e.g. Ctrl+Shift+Tab: show the other tab normally
        if idx < 0:
            self.stack.setCurrentIndex(0)
            return
        w = self.tabs.widget(idx)
        if isinstance(w, (SSHTab, LocalTab, SerialTab)):
            w.term.setFocus()
        elif isinstance(w, RDP_TABS) and w.ax is not None:
            w.ax.setFocus()

    def close_tab(self, idx):
        if idx < 0:
            return
        w = self.tabs.widget(idx)
        if isinstance(w, SESSION_TABS):
            question = f"Close {w.host['name']}?" if isinstance(w, LocalTab) else f"Disconnect from {w.host['name']}?"
            if w.is_connected and QMessageBox.question(self, "Close session", question) != QMessageBox.Yes:
                return
            if w is self._fs_tab:
                self.exit_tab_fullscreen()
            w.close_session()
        self.tabs.removeTab(idx)
        w.deleteLater()
        if self.tabs.count() == 0:
            self.stack.setCurrentIndex(0)

    def _reconnect_current(self):
        w = self.tabs.currentWidget()
        if isinstance(w, SESSION_TABS):
            w.reconnect()

    def _duplicate_current(self):
        w = self.tabs.currentWidget()
        if isinstance(w, SSHTab):
            self._open_ssh(w.host, dict(w.creds))
        elif isinstance(w, RDP_TABS):
            self._open_rdp_tab(w.host, dict(w.creds), type(w))
        elif isinstance(w, LocalTab):
            self.open_local_terminal(w.shell_key)
        elif isinstance(w, SerialTab):
            self.statusBar().showMessage(f"A {serial_port_word()} can only be open in one tab at a time", 4000)

    def _cycle_tab(self, d):
        n = self.tabs.count()
        if n:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + d) % n)

    # --------------------------------------------------------------- locking
    def _check_idle(self):
        if not self.vault.is_unlocked or self._locking:
            return
        mins = int(self.vault.settings.get("auto_lock_minutes", 0) or 0)
        if not mins:
            return
        idle = foreground_input_idle_seconds()  # typing in a Windows RDP tab bypasses Qt
        if idle is not None:
            self.activity.last = max(self.activity.last, time.monotonic() - idle)
        if time.monotonic() - self.activity.last > mins * 60:
            self.lock()

    def lock(self):
        if self._locking:
            return
        self._locking = True
        self.notes.save_now()
        self._save_ui_state()
        self._hide_secrets()
        self.vault.lock()
        self.tree.clear()
        self.notes.clear()
        self.hide()
        dlg = UnlockDialog(self.vault, open_sessions=self._live_session_count)
        ok = dlg.exec() == QDialog.Accepted
        self._locking = False
        if not ok:
            self._shutdown()
            QApplication.instance().quit()
            return
        self.activity.last = time.monotonic()
        self.refresh_tree()
        self.notes.on_unlock()
        self._update_status()
        self.show()
        self.raise_()
        self.activateWindow()

    def _hide_secrets(self):
        """Before locking: close every open dialog (credential editor, prompts...) so no
        secret stays on screen, leave RDP full screen, and drop passwords held by tabs."""
        for w in QApplication.topLevelWidgets():
            if w is not self and isinstance(w, QDialog) and w.isVisible():
                if hasattr(w, "discard_changes"):
                    w.discard_changes()  # don't stop to ask about unsaved edits
                w.reject()
        clear_secret()  # a password copied for Windows App
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, RDP_TABS):
                t.leave_fullscreen()
            if isinstance(t, SESSION_TABS):
                t.forget_secrets()

    # -------------------------------------------------------------- shutdown
    def _shutdown(self):
        clear_secret()
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, SESSION_TABS):
                w.close_session()
        rdp_native.shutdown_all()
        rdp.cleanup_all()

    # ---------------------------------------------------------------- updates
    def _check_for_updates(self, manual: bool):
        if not manual and not (self.vault.is_unlocked and self.vault.settings.get("check_updates", True)):
            return
        if manual:
            self.statusBar().showMessage("Checking for updates...", 30_000)
        self.update_checker.start(manual)

    def _update_checked(self, status, manual: bool):
        if status.state == "available":
            self._update_status_found = status
            self.update_btn.setText(f"Update available ({status.count} change{'s' if status.count != 1 else ''})"
                                    if status.count else "Update available")
            self.update_btn.show()
            if manual:
                self.statusBar().clearMessage()
                self._show_update(status)
            else:
                self.statusBar().showMessage("A Nexus update is available - click Update available "
                                             "(bottom right) to see what's new.", 15_000)
        elif manual:
            self.statusBar().clearMessage()
            if status.state == "current":
                self.update_btn.hide()
                QMessageBox.information(self, "Check for updates", "Nexus is up to date.\n\n"
                                        f"Version: {updates.version_text()}")
            else:
                QMessageBox.warning(self, "Check for updates", f"{status.message}\n\n"
                                    f"To update by hand: {updates.manual_steps()}")

    def _show_update(self, status):
        if status is None:
            return
        changes = "\n".join(f"  • {c}" for c in status.commits)
        more = status.count - len(status.commits)
        if more > 0:
            changes += f"\n  ...and {more} more"
        if status.url:  # a release build: the new version is downloaded from the releases page
            box = QMessageBox(QMessageBox.Information, "Update available",
                              f"Nexus {status.version} is available (you have "
                              f"{updates.build_info().get('release') or 'an older version'})."
                              + (f"\n\nWhat's new:\n{changes}" if changes else ""), parent=self)
            box.setInformativeText("Download the installer from the GitHub releases page. "
                                   + updates.release_install_hint())
            go = box.addButton("Open download page", QMessageBox.AcceptRole)
            box.setDefaultButton(go)
            box.addButton("Later", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is go:
                QDesktopServices.openUrl(QUrl(status.url))
            return
        box = QMessageBox(QMessageBox.Information, "Update available",
                          "A newer version of Nexus is on GitHub."
                          + (f"\n\nWhat's new:\n{changes}" if changes else ""), parent=self)
        if not updates.can_update_automatically():
            box.setInformativeText(f"To update: {updates.manual_steps()}")
            box.exec()
            return
        live = self._live_session_count()
        box.setInformativeText(
            "Update now closes Nexus, gets the new version and rebuilds it in a separate window "
            "(this takes a few minutes), then opens Nexus again. Your vault isn't touched."
            + (f"\n\n{live} open session{'s' if live != 1 else ''} will be closed." if live else ""))
        go = box.addButton("Update now", QMessageBox.AcceptRole)
        box.setDefaultButton(box.addButton("Later", QMessageBox.RejectRole))
        box.exec()
        if box.clickedButton() is not go:
            return
        self._update_on_quit = True
        if not self.close():  # cancelled (e.g. at the "sessions are open" question)
            self._update_on_quit = False

    def _live_session_count(self) -> int:
        return sum(1 for i in range(self.tabs.count())
                   if isinstance(self.tabs.widget(i), SESSION_TABS) and self.tabs.widget(i).is_connected)

    def closeEvent(self, e):
        live = self._live_session_count()
        if live and QMessageBox.question(self, "Quit", f"{live} session(s) are open. Quit anyway?") \
                != QMessageBox.Yes:
            e.ignore()
            return
        self._shutdown()
        self.notes.save_now()
        self._save_ui_state()
        self.vault.lock()
        e.accept()
        if self._update_on_quit:
            try:
                updates.start_update()  # waits for Nexus to exit, then updates and reopens it
            except OSError as err:
                QMessageBox.critical(None, APP_NAME, f"The update couldn't be started:\n{err}\n\n"
                                     f"To update by hand: {updates.manual_steps()}")
