"""Dialogs: unlock/create vault, host editor, credential manager, settings."""
from __future__ import annotations

import copy
import secrets
import string

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFontComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QSplitter,
                               QVBoxLayout, QWidget)

from .platform_utils import IS_MAC, IS_WINDOWS, serial_port_word
from .rdp import DEFAULT_RDP_OPTIONS
from .serial_console import SerialSettings
from .theme import C, app_logo, line_icon, password_strength, protocol_icon, set_variant
from .vault import MIN_PASSWORD_LEN, Vault, VaultError, VaultSaveError, WrongPassword


def password_field(placeholder: str = "", large: bool = False) -> tuple[QWidget, QLineEdit]:
    """A password line edit with an inline show/hide eye button."""
    edit = QLineEdit()
    edit.setEchoMode(QLineEdit.Password)
    edit.setPlaceholderText(placeholder)
    if large:
        edit.setProperty("size", "large")
    eye, eye_off = line_icon("eye", C["muted"]), line_icon("eye-off", C["muted"])
    act = edit.addAction(eye, QLineEdit.TrailingPosition)
    act.setToolTip("Show password")

    def toggle():
        hidden = edit.echoMode() == QLineEdit.Password
        edit.setEchoMode(QLineEdit.Normal if hidden else QLineEdit.Password)
        act.setIcon(eye_off if hidden else eye)
        act.setToolTip("Hide password" if hidden else "Show password")

    def hide_text():
        if edit.echoMode() != QLineEdit.Password:
            toggle()

    act.triggered.connect(toggle)
    edit.hide_text = hide_text  # put the field back to hidden (used when it's refilled)
    return edit, edit


def show_save_error(parent, e: Exception) -> None:
    QMessageBox.warning(parent, "Not saved", f"{e}\n\nNothing was changed. Fix the problem and try again.")


class StrengthMeter(QWidget):
    """Thin colored bar + label that follows a password field."""

    def __init__(self, edit: QLineEdit, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.bar = QProgressBar()
        self.bar.setObjectName("strength")
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.label = QLabel()
        self.label.setFixedWidth(52)
        self.label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay.addWidget(self.bar, 1)
        lay.addWidget(self.label)
        edit.textChanged.connect(self.update_for)
        self.update_for("")

    def update_for(self, pw: str):
        score, label, color = password_strength(pw)
        self.bar.setValue(max(score, 3) if pw else 0)
        self.bar.setStyleSheet(f"QProgressBar::chunk {{ background: {color}; border-radius: 2px; }}")
        self.label.setText(label)
        self.label.setStyleSheet(f"color: {color}; font-size: 8.5pt;")


def error_label() -> QLabel:
    lbl = QLabel()
    lbl.setObjectName("errorLabel")
    lbl.setWordWrap(True)
    return lbl


# ----------------------------------------------------------------- unlock
class UnlockDialog(QDialog):
    """Creates the vault on first run, otherwise unlocks it."""

    def __init__(self, vault: Vault, parent=None, open_sessions=None):
        """open_sessions: when unlocking a locked app, a function returning how many
        sessions are open, so quitting from the lock screen can't drop them by accident."""
        super().__init__(parent)
        self.vault = vault
        self._open_sessions = open_sessions
        self.creating = not vault.exists()
        self.setWindowTitle("Nexus - " + ("Create vault" if self.creating else "Unlock"))
        self.setFixedWidth(420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(36, 32, 36, 26)
        lay.setSpacing(10)

        logo = QLabel()
        logo.setPixmap(app_logo(56))
        logo.setAlignment(Qt.AlignCenter)
        lay.addWidget(logo)
        lay.addSpacing(4)

        title = QLabel("Create your vault" if self.creating else "Welcome back")
        title.setObjectName("dialogTitle")
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)
        sub = QLabel("Choose a master password. It encrypts every saved host and credential, "
                     "and it can't be recovered if you forget it."
                     if self.creating else "Enter your master password to unlock Nexus.")
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        sub.setAlignment(Qt.AlignCenter)
        lay.addWidget(sub)
        lay.addSpacing(10)

        _, self.pw = password_field("Master password", large=True)
        lay.addWidget(self.pw)
        if self.creating:
            lay.addWidget(StrengthMeter(self.pw))
            _, self.confirm = password_field("Confirm master password", large=True)
            lay.addWidget(self.confirm)
        self.error = error_label()
        self.error.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.error)

        self.ok_btn = QPushButton("Create vault" if self.creating else "Unlock")
        set_variant(self.ok_btn, "primary")
        self.ok_btn.setDefault(True)
        self.ok_btn.setMinimumHeight(38)
        self.ok_btn.clicked.connect(self._submit)
        lay.addWidget(self.ok_btn)
        cancel = QPushButton("Quit")
        set_variant(cancel, "ghost")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        lay.addWidget(cancel)

        lay.addSpacing(6)
        path = QLabel(vault.path)
        path.setObjectName("hint")
        path.setAlignment(Qt.AlignCenter)
        path.setWordWrap(True)
        path.setToolTip("Vault file location")
        path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(path)
        self.pw.setFocus()

    def _reset_button(self):
        self.ok_btn.setText("Create vault" if self.creating else "Unlock")

    def _submit(self):
        pw = self.pw.text()
        self.error.setText("")
        if self.creating:
            if len(pw) < MIN_PASSWORD_LEN:
                self.error.setText(f"Use at least {MIN_PASSWORD_LEN} characters (longer is better).")
                return
            if pw != self.confirm.text():
                self.error.setText("Passwords do not match.")
                return
        self.setEnabled(False)
        self.error.setText("")
        self.ok_btn.setText("Creating..." if self.creating else "Unlocking...")
        self.repaint()
        try:
            if self.creating:
                self.vault.create(pw)
            else:
                self.vault.unlock(pw)
                self.vault.short_master_password = len(pw) < MIN_PASSWORD_LEN
        except WrongPassword as e:
            self.setEnabled(True)
            self._reset_button()
            self.error.setText(str(e))
            self.pw.selectAll()
            self.pw.setFocus()
            return
        except VaultError as e:
            self.setEnabled(True)
            self._reset_button()
            self.error.setText(str(e))
            return
        self.pw.clear()
        self.accept()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape and self._open_sessions is not None:
            return  # on the lock screen Esc does nothing (it would quit and close every session)
        super().keyPressEvent(e)

    def reject(self):
        """Quit button and the window's close button."""
        n = self._open_sessions() if self._open_sessions is not None else 0
        if n:
            box = QMessageBox(QMessageBox.Warning, "Quit Nexus",
                              f"Quit Nexus? {n} open session{'s' if n != 1 else ''} will be closed.",
                              parent=self)
            quit_btn = box.addButton("Quit", QMessageBox.DestructiveRole)
            box.setDefaultButton(box.addButton("Cancel", QMessageBox.RejectRole))
            box.exec()
            if box.clickedButton() is not quit_btn:
                self.pw.setFocus()
                return
        super().reject()


class ChangePasswordDialog(QDialog):
    def __init__(self, vault: Vault, parent=None):
        super().__init__(parent)
        self.vault = vault
        self.setWindowTitle("Change master password")
        self.setMinimumWidth(440)
        form = QFormLayout(self)
        form.setContentsMargins(20, 20, 20, 16)
        form.setVerticalSpacing(10)
        w1, self.old = password_field()
        w2, self.new = password_field()
        w3, self.confirm = password_field()
        form.addRow("Current password:", w1)
        form.addRow("New password:", w2)
        form.addRow("", StrengthMeter(self.new))
        form.addRow("Confirm new:", w3)
        self.error = error_label()
        form.addRow(self.error)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._submit)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def _submit(self):
        if self.new.text() != self.confirm.text():
            self.error.setText("New passwords do not match.")
            return
        try:
            self.vault.change_password(self.old.text(), self.new.text())
        except VaultSaveError as e:
            self.error.setText(f"{e}\nThe password was not changed.")
            return
        except VaultError as e:
            self.error.setText(str(e))
            return
        QMessageBox.information(self, "Done", "Master password changed.")
        self.accept()


# ---------------------------------------------------------------- credentials
def generate_password(length: int = 24) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*-_=+?"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw) and any(not c.isalnum() for c in pw)):
            return pw


class CredentialEditor(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        form = QFormLayout(self)
        self.name = QLineEdit()
        self.name.setPlaceholderText("e.g. Domain admin, Linux root key")
        self.username = QLineEdit()
        self.domain = QLineEdit()
        self.domain.setPlaceholderText("Optional (RDP), e.g. CONTOSO")
        pw_w, self.password = password_field()
        gen = QPushButton("Generate")
        gen.setToolTip("Fill in a random 24-character password")
        gen.clicked.connect(lambda: self.password.setText(generate_password()))
        pw_row = QHBoxLayout()
        pw_row.addWidget(pw_w)
        pw_row.addWidget(gen)
        self.private_key = QPlainTextEdit()
        self.private_key.setPlaceholderText("Optional SSH private key (OpenSSH or PEM format)\n"
                                            "-----BEGIN OPENSSH PRIVATE KEY-----\n...")
        self.private_key.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.private_key.setMinimumHeight(110)
        load = QPushButton("Load key file...")
        load.clicked.connect(self._load_key)
        kp_w, self.key_passphrase = password_field("Only if the key is encrypted")
        self.notes = QLineEdit()

        form.addRow("Name:", self.name)
        form.addRow("Username:", self.username)
        form.addRow("Domain:", self.domain)
        form.addRow("Password:", pw_row)
        form.addRow("Private key:", self.private_key)
        form.addRow("", load)
        form.addRow("Key passphrase:", kp_w)
        form.addRow("Notes:", self.notes)
        self.mark_clean()

    def _values(self) -> tuple:
        return (self.name.text(), self.username.text(), self.domain.text(), self.password.text(),
                self.private_key.toPlainText(), self.key_passphrase.text(), self.notes.text())

    def mark_clean(self):
        self._clean = self._values()

    def is_dirty(self) -> bool:
        return self._values() != self._clean

    def _load_key(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select private key", "", "All files (*)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Error", f"Could not read file: {e}")
            return
        if "PuTTY-User-Key-File" in text:
            QMessageBox.warning(self, "PuTTY key", "This is a PuTTY .ppk key. Open it in PuTTYgen and use "
                                "Conversions > Export OpenSSH key, then load that file.")
            return
        self.private_key.setPlainText(text)

    def load(self, c: dict | None):
        c = c or {}
        self.name.setText(c.get("name", ""))
        self.username.setText(c.get("username", ""))
        self.domain.setText(c.get("domain", ""))
        self.password.setText(c.get("password", ""))
        self.private_key.setPlainText(c.get("private_key", ""))
        self.key_passphrase.setText(c.get("key_passphrase", ""))
        self.notes.setText(c.get("notes", ""))
        self.password.hide_text()
        self.key_passphrase.hide_text()
        self.mark_clean()

    def dump(self, base: dict | None) -> dict:
        c = copy.deepcopy(base) if base else {}
        c.update(name=self.name.text().strip() or self.username.text().strip() or "Unnamed",
                 username=self.username.text().strip(), domain=self.domain.text().strip(),
                 password=self.password.text(), private_key=self.private_key.toPlainText().strip(),
                 key_passphrase=self.key_passphrase.text(), notes=self.notes.text())
        return c


class CredentialsDialog(QDialog):
    """Manage all saved credentials."""

    def __init__(self, vault: Vault, parent=None):
        super().__init__(parent)
        self.vault = vault
        self.current_id = None
        self._discarding = False  # set when Nexus locks: close without asking
        self.setWindowTitle("Credentials")
        self.resize(820, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 12)
        split = QSplitter()
        split.setHandleWidth(12)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._select)
        ll.addWidget(self.list)
        row = QHBoxLayout()
        b_new = QPushButton("New")
        b_new.setAutoDefault(False)
        b_new.clicked.connect(self._new)
        b_del = QPushButton("Delete")
        set_variant(b_del, "danger")
        b_del.setAutoDefault(False)
        b_del.clicked.connect(self._delete)
        row.addWidget(b_new)
        row.addWidget(b_del)
        ll.addLayout(row)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        self.editor = CredentialEditor()
        rl.addWidget(self.editor)
        b_save = QPushButton("Save credential")
        set_variant(b_save, "primary")
        b_save.setDefault(True)
        b_save.clicked.connect(self._save)
        rl.addWidget(b_save, alignment=Qt.AlignRight)
        split.addWidget(right)
        split.setSizes([240, 580])
        lay.addWidget(split)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.accept)
        lay.addWidget(bb)
        self._refresh()
        if self.list.count():
            first = self.list.item(0).data(Qt.UserRole)
            self._highlight(first)
            self.current_id = first
            self.editor.load(self.vault.get_credential(first))
        else:
            self._start_new()

    def discard_changes(self):
        """Nexus is locking: the dialog will be closed without asking about unsaved edits."""
        self._discarding = True

    def _confirm_discard(self):
        """Ask what to do with unsaved edits. Returns "clean", "saved", "discarded",
        or None (cancel: stay where you are)."""
        if self._discarding or not self.editor.is_dirty():
            return "clean"
        name = self.editor.name.text().strip() or "this credential"
        box = QMessageBox(QMessageBox.Question, "Unsaved changes",
                          f"Save your changes to {name}?", parent=self)
        save = box.addButton("Save", QMessageBox.AcceptRole)
        discard = box.addButton("Discard", QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton("Cancel", QMessageBox.RejectRole))
        box.exec()
        clicked = box.clickedButton()
        if self._discarding:  # Nexus locked while the question was open
            return None
        if clicked is save:
            return "saved" if self._save() else None
        if clicked is discard:
            return "discarded"
        return None

    def done(self, r):
        # Close button, Esc and the window's close button all end up here
        if self._confirm_discard() is None:
            return
        super().done(r)

    def _refresh(self, select_id=None):
        self.list.blockSignals(True)
        self.list.clear()
        for c in sorted(self.vault.credentials, key=lambda c: c["name"].lower()):
            label = c["name"] + (f"  ({c['username']})" if c.get("username") else "")
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, c["id"])
            self.list.addItem(it)
            if c["id"] == select_id:
                self.list.setCurrentItem(it)
        self.list.blockSignals(False)

    def _select(self, item, _prev=None):
        if item is None:
            return
        target = item.data(Qt.UserRole)
        if target == self.current_id:
            return
        # finish after this signal: asking (and saving, which rebuilds the list) from
        # inside the list's own selection-change signal isn't safe
        QTimer.singleShot(0, lambda: self._switch_to(target))

    def _switch_to(self, target):
        if target == self.current_id:
            return
        if self._confirm_discard() is None:
            self._highlight(self.current_id)  # stay on the credential being edited
            return
        self._highlight(target)
        self.current_id = target
        self.editor.load(self.vault.get_credential(target))

    def _highlight(self, cred_id):
        self.list.blockSignals(True)
        self.list.setCurrentRow(-1)
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == cred_id:
                self.list.setCurrentRow(i)
                break
        self.list.blockSignals(False)

    def _new(self):
        if self._confirm_discard() is None:
            return
        self._start_new()

    def _start_new(self):
        self.current_id = None
        self._highlight(None)
        self.editor.load(None)
        self.editor.name.setFocus()

    def _save(self) -> bool:
        base = self.vault.get_credential(self.current_id)
        try:
            c = self.vault.upsert_credential(self.editor.dump(base))
        except VaultError as e:
            show_save_error(self, e)
            return False
        self.current_id = c["id"]
        self.editor.mark_clean()
        self._refresh(select_id=c["id"])
        return True

    def _delete(self):
        if not self.current_id:
            return
        c = self.vault.get_credential(self.current_id)
        used = self.vault.hosts_using_credential(self.current_id)
        msg = f"Delete credential '{c['name']}'?"
        if used:
            msg += f"\n\nIt is used by {len(used)} host(s); they will be set to ask for credentials."
        if QMessageBox.question(self, "Delete", msg) == QMessageBox.Yes:
            try:
                self.vault.delete_credential(self.current_id)
            except VaultError as e:
                show_save_error(self, e)
                return
            self._refresh()
            self._start_new()


# ---------------------------------------------------------------------- hosts
class HostDialog(QDialog):
    def __init__(self, vault: Vault, host: dict | None = None, parent=None):
        super().__init__(parent)
        self.vault = vault
        self.host = copy.deepcopy(host) if host else {"protocol": "ssh", "port": 22,
                                                      "rdp": dict(DEFAULT_RDP_OPTIONS)}
        self.setWindowTitle("Edit host" if host else "New host")
        self.setMinimumWidth(540)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 14)
        lay.setSpacing(10)
        form = QFormLayout()
        form.setVerticalSpacing(10)

        self.name = QLineEdit(self.host.get("name", ""))
        self.group = QComboBox()
        self.group.setEditable(True)
        groups = sorted({h.get("group", "") for h in vault.hosts if h.get("group")})
        self.group.addItems([""] + groups)
        self.group.setCurrentText(self.host.get("group", ""))
        self.protocol = QComboBox()
        self.protocol.addItem(protocol_icon("ssh"), "SSH", "ssh")
        self.protocol.addItem(protocol_icon("rdp"), "RDP (Remote Desktop)", "rdp")
        self.protocol.addItem(protocol_icon("vnc"), "VNC (Screen Sharing, e.g. a Mac)", "vnc")
        self.protocol.addItem(protocol_icon("serial"), f"Console (serial / {serial_port_word()})", "serial")
        self.protocol.setCurrentIndex(max(0, self.protocol.findData(self.host.get("protocol", "ssh"))))
        self.address = QLineEdit(self.host.get("host", ""))
        self.address.setPlaceholderText("hostname or IP")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(int(self.host.get("port", 22)))
        addr_row = QHBoxLayout()
        addr_row.addWidget(self.address, 1)
        addr_row.addWidget(QLabel("Port:"))
        addr_row.addWidget(self.port)

        self.cred = QComboBox()
        self._fill_creds(self.host.get("credential_id"))
        new_cred = QPushButton("New...")
        new_cred.clicked.connect(self._new_cred)
        cred_row = QHBoxLayout()
        cred_row.addWidget(self.cred, 1)
        cred_row.addWidget(new_cred)
        self.username = QLineEdit(self.host.get("username", ""))
        self.username.setPlaceholderText("Optional - overrides the credential's username")

        form.addRow("Name:", self.name)
        form.addRow("Group:", self.group)
        form.addRow("Protocol:", self.protocol)
        form.addRow("Host:", addr_row)
        self.form, self.addr_row = form, addr_row
        form.addRow("Credential:", cred_row)
        form.addRow("Username:", self.username)
        lay.addLayout(form)

        # RDP options
        self.rdp_box = QGroupBox("RDP options")
        rf = QFormLayout(self.rdp_box)
        r = dict(DEFAULT_RDP_OPTIONS, **self.host.get("rdp", {}))
        self.open_in = QComboBox()
        self.open_in.addItem("Tab in Nexus", "tab")
        self.open_in.addItem("Separate Remote Desktop window", "window")
        self.open_in.setCurrentIndex(0 if r.get("open_in", "tab") == "tab" else 1)
        if not IS_WINDOWS:
            # tabs are drawn by FreeRDP (rdp_native.py); a separate window uses the FreeRDP
            # client, or Windows App on a Mac
            from . import rdp_native
            self.open_in.setItemText(1, "Separate window (FreeRDP" + (" or Windows App)" if IS_MAC else ")"))
            if not rdp_native.available():
                self.open_in.setToolTip("RDP tabs need the FreeRDP tab helper, which isn't available: "
                                        f"{rdp_native.unavailable_reason()}.\n"
                                        "Until then RDP opens in a separate window.")
        self.screen_mode = QComboBox()
        self.screen_mode.addItem("Windowed", "windowed")
        self.screen_mode.addItem("Full screen", "fullscreen")
        self.screen_mode.setCurrentIndex(0 if r["screen_mode"] == "windowed" else 1)
        self.w = QSpinBox()
        self.w.setRange(640, 7680)
        self.w.setValue(int(r["width"]))
        self.h = QSpinBox()
        self.h.setRange(480, 4320)
        self.h.setValue(int(r["height"]))
        size_row = QHBoxLayout()
        size_row.addWidget(self.w)
        size_row.addWidget(QLabel("x"))
        size_row.addWidget(self.h)
        size_row.addStretch()
        self.multimon = QCheckBox("Use all monitors")
        self.multimon.setChecked(r["multimon"])
        self.clip = QCheckBox("Share clipboard")
        self.clip.setChecked(r["redirect_clipboard"])
        self.drives = QCheckBox("Share local drives")
        self.drives.setChecked(r["redirect_drives"])
        self.printers = QCheckBox("Share printers")
        self.printers.setChecked(r["redirect_printers"])
        self.admin = QCheckBox("Admin / console session")
        self.admin.setChecked(r["admin_session"])
        self.smart = QCheckBox("Smart sizing (scale window)")
        self.smart.setChecked(r["smart_sizing"])
        self.rdp_legacy = QCheckBox("Allow legacy RDP security (old servers only)")
        self.rdp_legacy.setChecked(bool(r.get("legacy_security")))
        self.rdp_legacy.setToolTip(
            "Only for very old servers, or servers set to use 'RDP' security, that can't connect "
            "otherwise.\nThat mode can't verify the server's certificate, so someone on the "
            "network could pose as the server and capture the password.\n"
            "(macOS and Linux; on Windows, Remote Desktop warns about this itself.)")
        rf.addRow("Open in:", self.open_in)
        rf.addRow("Display:", self.screen_mode)
        self.size_label = QLabel("Window size:")
        rf.addRow(self.size_label, size_row)
        for cb in (self.multimon, self.clip, self.drives, self.printers, self.admin, self.smart,
                   self.rdp_legacy):
            rf.addRow("", cb)
        lay.addWidget(self.rdp_box)

        # SSH options
        self.ssh_box = QGroupBox("SSH options")
        sf = QVBoxLayout(self.ssh_box)
        self.ssh_legacy = QCheckBox("Allow legacy SSH algorithms (CBC ciphers, SHA-1/MD5 MACs)")
        self.ssh_legacy.setChecked(bool(self.host.get("ssh_legacy")))
        self.ssh_legacy.setToolTip("Only for old switches, appliances or servers that can't connect "
                                   "otherwise. These algorithms are weaker.")
        sf.addWidget(self.ssh_legacy)
        lay.addWidget(self.ssh_box)

        # VNC notes (no options)
        self.vnc_box = QGroupBox("VNC")
        vl = QVBoxLayout(self.vnc_box)
        vnc_note = QLabel("Mac: turn on System Settings > General > Sharing > Screen Sharing, and use "
                          "your Mac account name and password. Other VNC servers: password only "
                          "(leave the username empty).\nVNC encrypts the sign-in but not the screen "
                          "or keystrokes, so use it on your own network.")
        vnc_note.setObjectName("hint")
        vnc_note.setWordWrap(True)
        vl.addWidget(vnc_note)
        lay.addWidget(self.vnc_box)

        # Console (serial) options
        self.serial_box = QGroupBox("Console options")
        sl = QVBoxLayout(self.serial_box)
        is_serial = self.host.get("protocol") == "serial"
        self.serial = SerialSettings(self.host.get("serial"), self.host.get("host", "") if is_serial else "")
        sl.addWidget(self.serial)
        cred_note = QLabel("A credential is optional here: it adds Type username / Type password "
                           "buttons to the console tab.")
        cred_note.setObjectName("hint")
        cred_note.setWordWrap(True)
        sl.addWidget(cred_note)
        lay.addWidget(self.serial_box)

        self.notes = QPlainTextEdit(self.host.get("notes", ""))
        self.notes.setPlaceholderText("Notes (optional, included in search)")
        self.notes.setMaximumHeight(70)
        lay.addWidget(self.notes)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.protocol.currentIndexChanged.connect(self._protocol_changed)
        self.screen_mode.currentIndexChanged.connect(self._mode_changed)
        self.open_in.currentIndexChanged.connect(self._mode_changed)
        self._protocol_changed(initial=True)
        self._mode_changed()

    def _fill_creds(self, select_id=None):
        self.cred.clear()
        self.cred.addItem("(Ask when connecting)", None)
        for c in sorted(self.vault.credentials, key=lambda c: c["name"].lower()):
            self.cred.addItem(c["name"] + (f"  ({c['username']})" if c.get("username") else ""), c["id"])
        idx = self.cred.findData(select_id)
        self.cred.setCurrentIndex(max(0, idx))

    def _new_cred(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("New credential")
        dlg.resize(560, 440)
        l = QVBoxLayout(dlg)
        ed = CredentialEditor()
        l.addWidget(ed)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        l.addWidget(bb)
        while dlg.exec() == QDialog.Accepted:
            try:
                c = self.vault.upsert_credential(ed.dump(None))
            except VaultError as e:
                show_save_error(dlg, e)
                continue  # back to the form, edits kept
            self._fill_creds(c["id"])
            break

    def _protocol_changed(self, *_a, initial=False):
        proto = self.protocol.currentData()
        self.rdp_box.setVisible(proto == "rdp")
        self.ssh_box.setVisible(proto == "ssh")
        self.vnc_box.setVisible(proto == "vnc")
        self.serial_box.setVisible(proto == "serial")
        self.form.setRowVisible(self.addr_row, proto != "serial")
        if not initial:
            defaults = {"ssh": 22, "rdp": 3389, "vnc": 5900}
            if proto in defaults and self.port.value() in (1, *defaults.values()):
                self.port.setValue(defaults[proto])
            if proto == "serial" and not self.group.currentText().strip():
                self.group.setCurrentText("Console")
            if proto != "serial" and self.address.text().strip() == self.serial.port_name():
                self.address.clear()
        self.adjustSize()

    def _mode_changed(self, *_a):
        # A tab always shows the remote desktop inside the tab, sized to fit (use its Full screen
        # button when you want full screen). These options only apply to a separate window.
        separate = self.open_in.currentData() == "window"
        windowed = separate and self.screen_mode.currentData() == "windowed"
        for w in (self.screen_mode, self.multimon, self.smart):
            w.setEnabled(separate)
            w.setToolTip("" if separate else "Only for a separate window. "
                                              "In a tab, use the tab's Full screen button.")
        self.w.setEnabled(windowed)
        self.h.setEnabled(windowed)

    def _save(self):
        serial = self.protocol.currentData() == "serial"
        address = self.serial.port_name() if serial else self.address.text().strip()
        if not address:
            QMessageBox.warning(self, "Missing host", f"Choose a {serial_port_word()}." if serial
                                else "Enter a hostname or IP address.")
            return
        h = self.host
        if serial:
            h["serial"] = self.serial.config()
        h.update(
            name=self.name.text().strip() or address,
            group=self.group.currentText().strip(),
            protocol=self.protocol.currentData(),
            host=address,
            port=0 if serial else self.port.value(),
            credential_id=self.cred.currentData(),
            username=self.username.text().strip(),
            notes=self.notes.toPlainText(),
            ssh_legacy=self.ssh_legacy.isChecked(),
            rdp=dict(open_in=self.open_in.currentData(), screen_mode=self.screen_mode.currentData(), width=self.w.value(),
                     height=self.h.value(), multimon=self.multimon.isChecked(),
                     redirect_clipboard=self.clip.isChecked(), redirect_drives=self.drives.isChecked(),
                     redirect_printers=self.printers.isChecked(), admin_session=self.admin.isChecked(),
                     smart_sizing=self.smart.isChecked(), legacy_security=self.rdp_legacy.isChecked()),
        )
        try:
            self.host = self.vault.upsert_host(h)
        except VaultError as e:
            show_save_error(self, e)  # the dialog stays open with your edits
            return
        self.accept()


# -------------------------------------------------------------------- prompts
class AskCredentialsDialog(QDialog):
    """Used when a host has no saved credential."""

    def __init__(self, title: str, username: str = "", allow_save=True, parent=None, save_label=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(400)
        form = QFormLayout(self)
        form.setContentsMargins(20, 18, 20, 14)
        form.setVerticalSpacing(10)
        self.username = QLineEdit(username)
        pw_w, self.password = password_field()
        form.addRow("Username:", self.username)
        form.addRow("Password:", pw_w)
        self.save = QCheckBox(save_label or "Save as a credential for this host")
        if allow_save:
            form.addRow("", self.save)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        (self.password if username else self.username).setFocus()


# ------------------------------------------------------------------- settings
class SettingsDialog(QDialog):
    def __init__(self, vault: Vault, parent=None):
        super().__init__(parent)
        from . import remember
        self.vault = vault
        s = vault.settings
        self.setWindowTitle("Settings")
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 14)
        lay.setSpacing(12)

        # ------------------------------------------------------------ security
        sec = QGroupBox("Security")
        sl = QVBoxLayout(sec)
        sl.setSpacing(8)
        minutes = int(s.get("auto_lock_minutes") or 0)
        lock_row = QHBoxLayout()
        self.lock_on = QCheckBox("Lock automatically when idle, after")
        self.lock_on.setChecked(minutes > 0)
        self.lock = QSpinBox()
        self.lock.setRange(1, 480)
        self.lock.setSuffix(" min")
        self.lock.setValue(minutes or int(s.get("auto_lock_last_minutes") or 15))
        self.lock.setEnabled(minutes > 0)
        self.lock_on.toggled.connect(self.lock.setEnabled)
        lock_row.addWidget(self.lock_on)
        lock_row.addWidget(self.lock)
        lock_row.addStretch()
        sl.addLayout(lock_row)

        self.stay = QCheckBox("Stay signed in on this computer")
        self.stay.setChecked(vault.stays_signed_in)
        self.stay.setEnabled(remember.available() or vault.stays_signed_in)
        sl.addWidget(self.stay)
        if remember.available():
            text = (f"Opens without asking for the master password. The vault key is kept in "
                    f"{remember.store_name()}, so anyone using this computer as you can open the "
                    "vault. Locking still asks for the master password.")
        else:
            text = f"Not available on this computer: {remember.unavailable_reason()}."
        stay_note = QLabel(text)
        stay_note.setObjectName("hint")
        stay_note.setWordWrap(True)
        sl.addWidget(stay_note)
        lay.addWidget(sec)

        # ------------------------------------------------------------ terminal
        term = QGroupBox("Terminal")
        form = QFormLayout(term)
        form.setVerticalSpacing(10)
        self.font = QFontComboBox()
        self.font.setFontFilters(QFontComboBox.MonospacedFonts)
        self.font.setCurrentFont(QFont(s["font_family"]))
        self.size = QSpinBox()
        self.size.setRange(6, 36)
        self.size.setValue(int(s["font_size"]))
        self.scrollback = QSpinBox()
        self.scrollback.setRange(100, 100000)
        self.scrollback.setSingleStep(1000)
        self.scrollback.setValue(int(s["scrollback_lines"]))
        form.addRow("Font:", self.font)
        form.addRow("Font size:", self.size)
        form.addRow("Scrollback lines:", self.scrollback)
        note = QLabel("Font and scrollback apply to new sessions.")
        note.setObjectName("hint")
        form.addRow(note)
        lay.addWidget(term)

        # ------------------------------------------------------------- updates
        from . import updates
        upd = QGroupBox("Updates")
        ul = QVBoxLayout(upd)
        self.check_updates = QCheckBox("Check for updates automatically")
        self.check_updates.setChecked(bool(s.get("check_updates", True)))
        ul.addWidget(self.check_updates)
        if updates.is_release():
            upd_note = QLabel(f"Compares this copy ({updates.version_text()}) with the latest release "
                              "on GitHub, and tells you when a newer one is out. "
                              "Help > Check for updates checks now.")
        else:
            repo = updates.build_info().get("repo_dir") or "unknown"
            upd_note = QLabel(f"Compares this copy ({updates.version_text()}) with the main branch on "
                              f"GitHub, using the source folder it was built from: {repo}. "
                              "Help > Check for updates checks now.")
        upd_note.setObjectName("hint")
        upd_note.setWordWrap(True)
        ul.addWidget(upd_note)
        lay.addWidget(upd)

        self.error = error_label()
        lay.addWidget(self.error)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _save(self):
        from .remember import RememberError
        self.error.setText("")
        if self.stay.isChecked() != self.vault.stays_signed_in:
            try:
                self.vault.set_stay_signed_in(self.stay.isChecked())
            except (RememberError, VaultError) as e:
                self.error.setText(str(e))
                self.stay.setChecked(self.vault.stays_signed_in)
                return
        before = dict(self.vault.settings)
        self.vault.settings.update(auto_lock_minutes=self.lock.value() if self.lock_on.isChecked() else 0,
                                   auto_lock_last_minutes=self.lock.value(),
                                   font_family=self.font.currentFont().family(),
                                   font_size=self.size.value(),
                                   scrollback_lines=self.scrollback.value(),
                                   check_updates=self.check_updates.isChecked())
        try:
            self.vault.save()
        except VaultError as e:
            self.vault.settings.clear()
            self.vault.settings.update(before)
            self.error.setText(f"{e}\nSettings were not changed.")
            return
        self.accept()
