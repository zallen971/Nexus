"""Notes side panel: searchable list on top, monospace editor below. Stored encrypted in the vault.

Notes save automatically a moment after you stop typing, and whenever the vault
locks or the app closes.
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QStackedWidget,
                               QVBoxLayout, QWidget)

from .platform_utils import MONO_FALLBACKS, default_mono_font
from .theme import C, line_icon, set_variant

AUTOSAVE_MS = 800


def _when(ts: float | None) -> str:
    """'6:34 PM' today, 'Nov 03' this year, 'Nov 03, 2025' before that."""
    if not ts:
        return ""
    t, now = time.localtime(ts), time.localtime()
    if t[:3] == now[:3]:
        return time.strftime("%I:%M %p", t).lstrip("0")
    if t.tm_year == now.tm_year:
        return time.strftime("%b %d", t)
    return time.strftime("%b %d, %Y", t)


def _display_title(note: dict) -> str:
    title = (note.get("title") or "").strip()
    if title:
        return title
    first = next((ln.strip() for ln in (note.get("body") or "").splitlines() if ln.strip()), "")
    return first[:60] or "Untitled"


class NotesPanel(QWidget):
    def __init__(self, vault, font_family: str | None = None, parent=None):
        super().__init__(parent)
        self.vault = vault
        self.current_id: str | None = None
        self._dirty = False
        self._loading = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(AUTOSAVE_MS)
        self._timer.timeout.connect(self.save_now)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        self.search = QLineEdit()
        self.search.setObjectName("searchBox")
        self.search.setPlaceholderText("Search notes...")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(line_icon("search", C["dim"], 16), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(lambda: self.refresh(select_id=self.current_id))
        lay.addWidget(self.search)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_new = QPushButton(line_icon("plus", "white", 14), " New note")
        set_variant(self.btn_new, "primary")
        self.btn_new.setToolTip("New note (Ctrl+Shift+J)")
        self.btn_new.clicked.connect(self.new_note)
        self.btn_delete = QPushButton("Delete")
        set_variant(self.btn_delete, "danger")
        self.btn_delete.clicked.connect(self.delete_current)
        row.addWidget(self.btn_new, 2)
        row.addWidget(self.btn_delete, 1)
        lay.addLayout(row)

        # list (or empty message) above, editor below, resizable
        self.list = QListWidget()
        self.list.setObjectName("notesList")
        self.list.currentItemChanged.connect(self._select)
        self.empty = QLabel()
        self.empty.setObjectName("emptyState")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        self.list_stack = QStackedWidget()
        self.list_stack.addWidget(self.list)
        self.list_stack.addWidget(self.empty)

        editor = QWidget()
        el = QVBoxLayout(editor)
        el.setContentsMargins(0, 6, 0, 0)
        el.setSpacing(6)
        self.title = QLineEdit()
        self.title.setPlaceholderText("Title")
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        self.title.textEdited.connect(self._edited)
        self.body = QPlainTextEdit()
        self.body.setPlaceholderText("Write anything - commands, IPs, steps, reminders...")
        font_family = font_family or default_mono_font()
        mono = QFont(font_family)
        mono.setStyleHint(QFont.Monospace)
        mono.setFamilies([font_family, default_mono_font()] + MONO_FALLBACKS)
        mono.setPointSize(10)
        self.body.setFont(mono)
        self.body.setTabStopDistance(4 * self.body.fontMetrics().horizontalAdvance(" "))
        self.body.textChanged.connect(self._edited)
        self.status = QLabel()
        self.status.setObjectName("hint")
        el.addWidget(self.title)
        el.addWidget(self.body, 1)
        el.addWidget(self.status)

        split = QSplitter(Qt.Vertical)
        split.setObjectName("notesSplit")
        split.setHandleWidth(8)
        split.addWidget(self.list_stack)
        split.addWidget(editor)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 2)
        split.setChildrenCollapsible(False)
        lay.addWidget(split, 1)

        self._set_editor_enabled(False)
        self.on_unlock()

    # ----------------------------------------------------------------- list
    def refresh(self, select_id: str | None = None):
        """Rebuild the list from the vault (filtered by the search box)."""
        self.list.blockSignals(True)
        self.list.clear()
        if not self.vault.is_unlocked:
            self.list.blockSignals(False)
            return
        q = self.search.text().strip().lower()
        notes = sorted(self.vault.notes, key=lambda n: n.get("updated", 0), reverse=True)
        selected = None
        for n in notes:
            if q and q not in f"{n.get('title', '')}\n{n.get('body', '')}".lower():
                continue
            it = QListWidgetItem(self._item_text(n))
            it.setData(Qt.UserRole, n["id"])
            it.setToolTip(_display_title(n))
            self.list.addItem(it)
            if n["id"] == select_id:
                selected = it
        if selected is not None:
            self.list.setCurrentItem(selected)
        self.list.blockSignals(False)
        if not self.vault.notes:
            self.empty.setText("No notes yet - click New note.")
            self.list_stack.setCurrentIndex(1)
        elif self.list.count() == 0:
            self.empty.setText(f"No notes match “{self.search.text().strip()}”.")
            self.list_stack.setCurrentIndex(1)
        else:
            self.list_stack.setCurrentIndex(0)
        if select_id is None or selected is None:
            if self.current_id and not self.vault.get_note(self.current_id):
                self._load(None)

    @staticmethod
    def _item_text(n: dict) -> str:
        return f"{_display_title(n)}\n{_when(n.get('updated'))}"

    def _select(self, item, _prev=None):
        self.save_now()
        self._drop_if_empty(self.current_id, keep=item.data(Qt.UserRole) if item else None)
        self._load(item.data(Qt.UserRole) if item else None)

    # --------------------------------------------------------------- editor
    def _load(self, note_id: str | None):
        self._loading = True
        note = self.vault.get_note(note_id) if self.vault.is_unlocked else None
        self.current_id = note["id"] if note else None
        self.title.setText(note.get("title", "") if note else "")
        self.body.setPlainText(note.get("body", "") if note else "")
        self.status.setText(f"Saved {_when(note.get('updated'))}" if note else "")
        self._dirty = False
        self._set_editor_enabled(note is not None)
        self._loading = False

    def _set_editor_enabled(self, on: bool):
        self.title.setEnabled(on)
        self.body.setEnabled(on)
        self.btn_delete.setEnabled(on)

    def _edited(self, *_a):
        if self._loading or not self.current_id:
            return
        self._dirty = True
        self.status.setText("Editing...")
        self._timer.start()

    def save_now(self):
        """Write pending edits to the vault (no-op if nothing changed)."""
        self._timer.stop()
        if not self._dirty or not self.current_id or not self.vault.is_unlocked:
            return
        note = self.vault.get_note(self.current_id)
        if note is None:
            return
        note = dict(note, title=self.title.text(), body=self.body.toPlainText())
        try:
            saved = self.vault.upsert_note(note)
        except Exception as e:  # noqa: BLE001
            self.status.setText(f"Not saved: {e}")
            return
        self._dirty = False
        self.status.setText(f"Saved {_when(saved['updated'])}")
        item = self.list.currentItem()
        if item is not None and item.data(Qt.UserRole) == saved["id"]:
            item.setText(self._item_text(saved))
            item.setToolTip(_display_title(saved))

    def _drop_if_empty(self, note_id: str | None, keep: str | None = None):
        """Quietly remove a note that was created but never written in."""
        if not note_id or note_id == keep or not self.vault.is_unlocked:
            return
        n = self.vault.get_note(note_id)
        if n and not (n.get("title") or "").strip() and not (n.get("body") or "").strip():
            self.vault.delete_note(note_id)
            for i in range(self.list.count()):
                if self.list.item(i).data(Qt.UserRole) == note_id:
                    self.list.blockSignals(True)
                    self.list.takeItem(i)
                    self.list.blockSignals(False)
                    break

    # -------------------------------------------------------------- actions
    def new_note(self):
        if not self.vault.is_unlocked:
            return
        self.save_now()
        self._drop_if_empty(self.current_id)
        self.search.clear()
        note = self.vault.upsert_note({"title": "", "body": ""})
        self.refresh(select_id=note["id"])
        self._load(note["id"])
        self.title.setFocus()

    def delete_current(self):
        note = self.vault.get_note(self.current_id) if self.vault.is_unlocked else None
        if note is None:
            return
        name = _display_title(note) if _display_title(note) != "Untitled" else "this note"
        if QMessageBox.question(self, "Delete note",
                                f"Delete '{name}'? This can't be undone.") != QMessageBox.Yes:
            return
        self._timer.stop()
        self._dirty = False
        self.vault.delete_note(note["id"])
        self._load(None)
        self.refresh()

    def clear(self):
        """Empty the panel (on lock) so no note text stays in the widgets."""
        self._timer.stop()
        self._loading = True
        self.current_id = None
        self.title.clear()
        self.body.clear()
        self.status.clear()
        self.list.blockSignals(True)
        self.list.clear()
        self.list.blockSignals(False)
        self._dirty = False
        self._loading = False
        self._set_editor_enabled(False)

    def on_unlock(self):
        self.refresh()
        if self.list.count():
            self.list.setCurrentRow(0)
