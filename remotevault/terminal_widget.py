"""A VT100/xterm terminal widget built on pyte, rendered with QPainter."""
from __future__ import annotations

from collections import deque

import pyte
from pyte.screens import StaticDefaultDict
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication, QKeySequence,
                           QPainter, QPen)
from PySide6.QtWidgets import QMenu, QMessageBox, QWidget

from .platform_utils import IS_MAC, MONO_FALLBACKS, default_mono_font

# Modifier that means "Control" for the shell (the physical Control key on every OS)
TERM_CTRL = Qt.MetaModifier if IS_MAC else Qt.ControlModifier

# Private-mode bit layout used by pyte (mode << 5)
MODE_APP_CURSOR = 1 << 5
MODE_BRACKETED_PASTE = 2004 << 5
ALT_SCREEN_MODES = (47, 1047, 1049)

BACKGROUND = QColor("#0c0c0c")
FOREGROUND = QColor("#cccccc")
SELECTION = QColor("#264f78")
CURSOR = QColor("#e5e5e5")

PALETTE = {
    "black": "#0c0c0c", "red": "#c50f1f", "green": "#13a10e", "brown": "#c19c00",
    "blue": "#0037da", "magenta": "#881798", "cyan": "#3a96dd", "white": "#cccccc",
    "brightblack": "#767676", "brightred": "#e74856", "brightgreen": "#16c60c",
    "brightbrown": "#f9f1a5", "brightblue": "#3b78ff", "brightmagenta": "#b4009e",
    "brightcyan": "#61d6d6", "brightwhite": "#f2f2f2",
}
PALETTE = {k: QColor(v) for k, v in PALETTE.items()}
_color_cache: dict[str, QColor] = {}


def _qcolor(name: str, default: QColor, bold: bool = False) -> QColor:
    if name == "default":
        return default
    if bold and name in PALETTE and not name.startswith("bright"):
        name = "bright" + name
    c = PALETTE.get(name)
    if c is not None:
        return c
    c = _color_cache.get(name)
    if c is None:
        c = QColor("#" + name)
        if not c.isValid():
            c = default
        _color_cache[name] = c
    return c


def sanitize_paste(text: str) -> str:
    """Make clipboard text safe to type into a terminal.

    Removes control characters (except tab and newline), including ESC and the
    8-bit C1 controls. Without this, clipboard text could contain the "end
    bracketed paste" sequence and run commands the user never saw.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(ch for ch in text
                   if ch in "\t\n" or not (ord(ch) < 0x20 or 0x7f <= ord(ch) <= 0x9f))


class TermScreen(pyte.Screen):
    """pyte Screen with scrollback and alternate-screen support (vim, less, htop...)."""

    def __init__(self, columns: int, lines: int, scrollback: int = 5000):
        self.scrollback: deque = deque(maxlen=scrollback)
        self._alt = None
        self.on_reply = None  # callable(str) for DA/DSR replies
        super().__init__(columns, lines)

    @property
    def in_alt(self) -> bool:
        return self._alt is not None

    def write_process_input(self, data: str) -> None:
        if self.on_reply:
            self.on_reply(data)

    def index(self) -> None:
        top, bottom = self.margins or (0, self.lines - 1)
        if self._alt is None and top == 0 and self.cursor.y == bottom:
            self.scrollback.append(self.buffer[top])
        super().index()

    def _copy_buffer(self):
        out = {}
        for y, row in self.buffer.items():
            r = StaticDefaultDict(self.default_char)
            r.update(row)
            out[y] = r
        return out

    def set_mode(self, *modes, **kwargs):
        entering = kwargs.get("private") and self._alt is None and any(m in ALT_SCREEN_MODES for m in modes)
        if entering:
            self._alt = (self._copy_buffer(), self.cursor.x, self.cursor.y)
        super().set_mode(*modes, **kwargs)
        if entering:
            self.erase_in_display(2)

    def reset_mode(self, *modes, **kwargs):
        leaving = kwargs.get("private") and self._alt is not None and any(m in ALT_SCREEN_MODES for m in modes)
        super().reset_mode(*modes, **kwargs)
        if leaving:
            saved, x, y = self._alt
            self._alt = None
            self.buffer.clear()
            for row_y, row in saved.items():
                if row_y < self.lines:
                    self.buffer[row_y] = row
            self.cursor.x, self.cursor.y = min(x, self.columns - 1), min(y, self.lines - 1)
            self.dirty.update(range(self.lines))


class TerminalWidget(QWidget):
    send_bytes = Signal(bytes)
    size_changed = Signal(int, int)  # cols, rows
    title_changed = Signal(str)
    key_when_inactive = Signal(object)  # QKeyEvent while no session is attached

    def __init__(self, font_family=None, font_size=11, scrollback=5000, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WA_InputMethodEnabled)
        self.setCursor(Qt.IBeamCursor)
        self.setMinimumSize(200, 100)
        self.active = False  # True while a live session is attached

        self.screen = TermScreen(80, 24, scrollback)
        self.screen.on_reply = lambda s: self.send_bytes.emit(s.encode("utf-8"))
        self.stream = pyte.ByteStream(self.screen)
        self.scroll_offset = 0
        self._sel_start = None  # (abs_line, col)
        self._sel_end = None
        self._selecting = False
        self._last_title = ""

        self._repaint_timer = QTimer(self)
        self._repaint_timer.setSingleShot(True)
        self._repaint_timer.setInterval(12)
        self._repaint_timer.timeout.connect(self.update)

        self.set_font(font_family or default_mono_font(), font_size)

    # ------------------------------------------------------------ fonts/size
    def set_font(self, family: str, size: int):
        f = QFont(family)
        f.setStyleHint(QFont.Monospace)
        f.setFixedPitch(True)
        f.setPointSize(int(size))
        if not QFont(family).exactMatch():
            f.setFamilies([family, default_mono_font()] + MONO_FALLBACKS)
        self.font_normal = f
        self.font_bold = QFont(f)
        self.font_bold.setBold(True)
        fm = QFontMetricsF(f)
        self.cw = fm.horizontalAdvance("M")
        self.ch = fm.lineSpacing()
        self.ascent = fm.ascent()
        self._recalc_size()
        self.update()

    def grid_size(self) -> tuple[int, int]:
        return self.screen.columns, self.screen.lines

    def _recalc_size(self):
        cols = max(10, int(self.width() // self.cw))
        rows = max(3, int(self.height() // self.ch))
        if (cols, rows) != (self.screen.columns, self.screen.lines):
            self.screen.resize(rows, cols)
            self.size_changed.emit(cols, rows)

    def resizeEvent(self, e):
        self._recalc_size()
        super().resizeEvent(e)

    # -------------------------------------------------------------- data in
    def feed(self, data: bytes):
        self.stream.feed(data)
        if self.screen.title != self._last_title:
            self._last_title = self.screen.title
            self.title_changed.emit(self._last_title)
        if not self._repaint_timer.isActive():
            self._repaint_timer.start()

    def reset_modes(self):
        """Before a new connection: put back the default terminal modes. The previous session
        may have left bracketed paste on (which would skip the paste-and-run confirmation for
        a shell that doesn't support it), application cursor keys, mouse reporting or the
        full-screen alternate buffer of an editor that never got to exit."""
        self.screen.reset_mode(1, 47, 1047, 1049, 1000, 1002, 1003, 1005, 1006, 2004, private=True)
        self.screen.set_mode(7, 25, private=True)  # auto-wrap, visible cursor
        self.screen.select_graphic_rendition(0)
        self.screen.dirty.update(range(self.screen.lines))
        self.update()

    def write_local(self, text: str):
        """Show a local status message (not sent to the server)."""
        self.feed(text.replace("\n", "\r\n").encode("utf-8"))

    # ------------------------------------------------------------ geometry
    def _total_lines(self) -> int:
        return len(self.screen.scrollback) + self.screen.lines

    def _view_start(self) -> int:
        return self._total_lines() - self.screen.lines - self.scroll_offset

    def _line(self, abs_idx: int):
        sb = self.screen.scrollback
        if abs_idx < len(sb):
            return sb[abs_idx]
        return self.screen.buffer[abs_idx - len(sb)]

    def _cell_at(self, pos) -> tuple[int, int]:
        col = min(max(int(pos.x() // self.cw), 0), self.screen.columns - 1)
        row = min(max(int(pos.y() // self.ch), 0), self.screen.lines - 1)
        return self._view_start() + row, col

    def _sel_range(self):
        if not self._sel_start or not self._sel_end or self._sel_start == self._sel_end:
            return None
        a, b = sorted([self._sel_start, self._sel_end])
        return a, b

    def _is_selected(self, line: int, col: int, rng) -> bool:
        (l1, c1), (l2, c2) = rng
        if line < l1 or line > l2:
            return False
        if l1 == l2:
            return c1 <= col < c2
        if line == l1:
            return col >= c1
        if line == l2:
            return col < c2
        return True

    # -------------------------------------------------------------- painting
    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), BACKGROUND)
        scr = self.screen
        cols, rows = scr.columns, scr.lines
        cw, ch, asc = self.cw, self.ch, self.ascent
        start = self._view_start()
        rng = self._sel_range()
        default_char = scr.default_char

        for vy in range(rows):
            abs_line = start + vy
            line = self._line(abs_line)
            y = vy * ch
            x = 0
            while x < cols:
                c = line.get(x, default_char) if isinstance(line, dict) else line[x]
                sel = rng is not None and self._is_selected(abs_line, x, rng)
                style = (c.fg, c.bg, c.bold, c.italics, c.underscore, c.reverse, c.strikethrough, sel)
                # Collect a run of cells with the same style
                run = [c.data]
                x2 = x + 1
                while x2 < cols:
                    c2 = line.get(x2, default_char)
                    sel2 = rng is not None and self._is_selected(abs_line, x2, rng)
                    if (c2.fg, c2.bg, c2.bold, c2.italics, c2.underscore, c2.reverse,
                            c2.strikethrough, sel2) != style:
                        break
                    run.append(c2.data)
                    x2 += 1
                self._draw_run(p, x, y, run, style)
                x = x2

        # cursor
        if self.scroll_offset == 0 and not scr.cursor.hidden and self.active:
            cx, cy = scr.cursor.x, scr.cursor.y
            rect = QRectF(cx * cw, cy * ch, cw, ch)
            if self.hasFocus():
                p.fillRect(rect, CURSOR)
                c = scr.buffer[cy].get(cx, default_char)
                if c.data.strip():
                    p.setFont(self.font_bold if c.bold else self.font_normal)
                    p.setPen(BACKGROUND)
                    p.drawText(QPointF(cx * cw, cy * ch + asc), c.data)
            else:
                p.setPen(QPen(CURSOR, 1))
                p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
        p.end()

    def _draw_run(self, p: QPainter, x: int, y: float, chars, style):
        fg_name, bg_name, bold, italics, underscore, reverse, strike, sel = style
        fg = _qcolor(fg_name, FOREGROUND, bold)
        bg = _qcolor(bg_name, BACKGROUND)
        if reverse:
            fg, bg = bg, fg
        if sel:
            bg = SELECTION
            fg = QColor("#ffffff")
        cw, ch = self.cw, self.ch
        n = len(chars)
        if bg is not BACKGROUND:
            p.fillRect(QRectF(x * cw, y, n * cw, ch), bg)
        text = "".join(chars)
        if not text.strip():
            return
        font = self.font_bold if bold else self.font_normal
        if italics:
            font = QFont(font)
            font.setItalic(True)
        p.setFont(font)
        p.setPen(fg)
        base = y + self.ascent
        if text.isascii():
            p.drawText(QPointF(x * cw, base), text)
        else:
            # draw cell-by-cell so wide/fallback glyphs stay on the grid
            for i, s in enumerate(chars):
                if s and s != " ":
                    p.drawText(QPointF((x + i) * cw, base), s)
        if underscore:
            p.drawLine(QPointF(x * cw, y + ch - 1), QPointF((x + n) * cw, y + ch - 1))
        if strike:
            p.drawLine(QPointF(x * cw, y + ch / 2), QPointF((x + n) * cw, y + ch / 2))

    # -------------------------------------------------------------- keyboard
    def focusNextPrevChild(self, _next):
        return False  # keep Tab inside the terminal

    def focusInEvent(self, e):
        self.update()
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self.update()
        super().focusOutEvent(e)

    def _send(self, s: str | bytes):
        if isinstance(s, str):
            s = s.encode("utf-8")
        if self.scroll_offset:
            self.scroll_offset = 0
            self.update()
        self.send_bytes.emit(s)

    def event(self, e):
        # Let the terminal win over window shortcuts (Ctrl+L, Ctrl+K... belong to the shell).
        # Windows/Linux: Ctrl+Shift+<key> and Ctrl+Tab stay available for app shortcuts.
        # Mac: Cmd+<key> is for the app (and Cmd+C/V copy/paste); the Control key goes to the shell.
        if e.type() == QEvent.ShortcutOverride and self.active:
            mods = e.modifiers()
            if IS_MAC:
                cmd = bool(mods & Qt.ControlModifier)  # Qt reports Cmd as ControlModifier on macOS
                if not cmd or e.key() in (Qt.Key_C, Qt.Key_V):
                    e.accept()
                    return True
            else:
                ctrl_shift = (mods & Qt.ControlModifier) and (mods & Qt.ShiftModifier)
                ctrl_tab = (mods & Qt.ControlModifier) and e.key() in (Qt.Key_Tab, Qt.Key_Backtab)
                if not ctrl_shift and not ctrl_tab:
                    e.accept()
                    return True
        return super().event(e)

    def keyPressEvent(self, e):
        key, mods = e.key(), e.modifiers()
        # On macOS Qt reports the Cmd key as ControlModifier and the physical Control key as
        # MetaModifier, so the terminal's "Ctrl" is MetaModifier there.
        ctrl = bool(mods & TERM_CTRL)
        cmd = IS_MAC and bool(mods & Qt.ControlModifier)
        shift = bool(mods & Qt.ShiftModifier)
        alt = bool(mods & Qt.AltModifier)

        # Local shortcuts: copy/paste
        copy_combo = (cmd and key == Qt.Key_C) if IS_MAC else (ctrl and shift and key == Qt.Key_C)
        paste_combo = (cmd and key == Qt.Key_V) if IS_MAC else (ctrl and shift and key == Qt.Key_V)
        if copy_combo:
            self.copy_selection()
            return
        if paste_combo:
            self.paste()
            return
        if cmd:
            return  # other Cmd combos belong to the app, never type them into the shell
        if shift and key == Qt.Key_PageUp:
            self.scroll_by(self.screen.lines - 1)
            return
        if shift and key == Qt.Key_PageDown:
            self.scroll_by(-(self.screen.lines - 1))
            return

        if not self.active:
            self.key_when_inactive.emit(e)
            return

        app_cursor = MODE_APP_CURSOR in self.screen.mode
        arrows = {Qt.Key_Up: "A", Qt.Key_Down: "B", Qt.Key_Right: "C", Qt.Key_Left: "D",
                  Qt.Key_Home: "H", Qt.Key_End: "F"}
        if key in arrows:
            if IS_MAC and alt and not ctrl and not shift and key in (Qt.Key_Left, Qt.Key_Right):
                # Option+Left/Right = word back/forward, like Terminal.app
                self._send("\x1bb" if key == Qt.Key_Left else "\x1bf")
                self._clear_selection()
                return
            code = arrows[key]
            m = 1 + (1 if shift else 0) + (2 if alt else 0) + (4 if ctrl else 0)
            if m > 1:
                self._send(f"\x1b[1;{m}{code}")
            else:
                self._send(("\x1bO" if app_cursor else "\x1b[") + code)
            self._clear_selection()
            return

        special = {
            Qt.Key_Return: "\r", Qt.Key_Enter: "\r", Qt.Key_Backspace: "\x7f",
            Qt.Key_Tab: "\t", Qt.Key_Backtab: "\x1b[Z", Qt.Key_Escape: "\x1b",
            Qt.Key_Insert: "\x1b[2~", Qt.Key_Delete: "\x1b[3~",
            Qt.Key_PageUp: "\x1b[5~", Qt.Key_PageDown: "\x1b[6~",
            Qt.Key_F1: "\x1bOP", Qt.Key_F2: "\x1bOQ", Qt.Key_F3: "\x1bOR", Qt.Key_F4: "\x1bOS",
            Qt.Key_F5: "\x1b[15~", Qt.Key_F6: "\x1b[17~", Qt.Key_F7: "\x1b[18~",
            Qt.Key_F8: "\x1b[19~", Qt.Key_F9: "\x1b[20~", Qt.Key_F10: "\x1b[21~",
            Qt.Key_F11: "\x1b[23~", Qt.Key_F12: "\x1b[24~",
        }
        if key in special:
            s = special[key]
            if ctrl and key == Qt.Key_Backspace:
                s = "\x08"
            self._send(("\x1b" if alt and len(s) == 1 else "") + s)
            self._clear_selection()
            return

        if ctrl and not alt:
            if Qt.Key_A <= key <= Qt.Key_Z:
                self._send(chr(key - Qt.Key_A + 1))
                self._clear_selection()
                return
            ctrl_map = {Qt.Key_Space: "\x00", Qt.Key_At: "\x00", Qt.Key_BracketLeft: "\x1b",
                        Qt.Key_Backslash: "\x1c", Qt.Key_BracketRight: "\x1d",
                        Qt.Key_AsciiCircum: "\x1e", Qt.Key_Underscore: "\x1f", Qt.Key_2: "\x00",
                        Qt.Key_6: "\x1e", Qt.Key_Slash: "\x1f"}
            if key in ctrl_map:
                self._send(ctrl_map[key])
                return

        text = e.text()
        if text:
            # Option on a Mac types special characters, so only Windows/Linux Alt adds ESC (meta)
            meta = alt and not ctrl and not IS_MAC
            self._send(("\x1b" if meta else "") + text)
            self._clear_selection()
            return
        super().keyPressEvent(e)

    def inputMethodEvent(self, e):
        if e.commitString() and self.active:
            self._send(e.commitString())
        e.accept()

    # ---------------------------------------------------------- scroll/mouse
    def scroll_by(self, lines: int):
        max_off = len(self.screen.scrollback)
        self.scroll_offset = max(0, min(max_off, self.scroll_offset + lines))
        self.update()

    def wheelEvent(self, e):
        steps = e.angleDelta().y() / 120
        if e.modifiers() & Qt.ControlModifier:
            size = self.font_normal.pointSize() + (1 if steps > 0 else -1)
            self.set_font(self.font_normal.family(), max(6, min(40, size)))
            return
        if self.screen.in_alt and self.active:
            # full-screen apps (less, vim): translate wheel to arrow keys
            seq = ("\x1bOA" if MODE_APP_CURSOR in self.screen.mode else "\x1b[A") if steps > 0 else \
                  ("\x1bOB" if MODE_APP_CURSOR in self.screen.mode else "\x1b[B")
            self._send(seq * int(abs(steps) * 3))
        else:
            self.scroll_by(int(steps * 3))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._sel_start = self._sel_end = self._cell_at(e.position())
            self._selecting = True
            self.update()
        elif e.button() == Qt.MiddleButton:
            self.paste()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._selecting:
            line, col = self._cell_at(e.position())
            if e.position().x() >= self.screen.columns * self.cw - self.cw / 2:
                col = self.screen.columns
            self._sel_end = (line, col)
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._selecting = False

    def mouseDoubleClickEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        line_idx, col = self._cell_at(e.position())
        line = self._line(line_idx)
        dc = self.screen.default_char

        def is_word(x):
            ch = line.get(x, dc).data
            return bool(ch) and (ch.isalnum() or ch in "-_./~:@")

        if not is_word(col):
            return
        a = col
        while a > 0 and is_word(a - 1):
            a -= 1
        b = col
        while b < self.screen.columns - 1 and is_word(b + 1):
            b += 1
        self._sel_start, self._sel_end = (line_idx, a), (line_idx, b + 1)
        self.update()

    def contextMenuEvent(self, e):
        m = QMenu(self)
        a_copy = m.addAction("Copy")
        a_copy.setShortcut(QKeySequence("Ctrl+C" if IS_MAC else "Ctrl+Shift+C"))
        a_copy.setEnabled(self._sel_range() is not None)
        a_paste = m.addAction("Paste")
        a_paste.setShortcut(QKeySequence("Ctrl+V" if IS_MAC else "Ctrl+Shift+V"))
        a_paste.setEnabled(self.active)
        m.addSeparator()
        a_all = m.addAction("Select all")
        a_clear = m.addAction("Clear scrollback")
        chosen = m.exec(e.globalPos())
        if chosen is a_copy:
            self.copy_selection()
        elif chosen is a_paste:
            self.paste()
        elif chosen is a_all:
            self._sel_start = (0, 0)
            self._sel_end = (self._total_lines() - 1, self.screen.columns)
            self.update()
        elif chosen is a_clear:
            self.screen.scrollback.clear()
            self.scroll_offset = 0
            self._clear_selection()

    def _clear_selection(self):
        if self._sel_start is not None:
            self._sel_start = self._sel_end = None
            self.update()

    # ------------------------------------------------------------ clipboard
    def selected_text(self) -> str:
        rng = self._sel_range()
        if not rng:
            return ""
        (l1, c1), (l2, c2) = rng
        dc = self.screen.default_char
        out = []
        for li in range(l1, l2 + 1):
            line = self._line(li)
            a = c1 if li == l1 else 0
            b = c2 if li == l2 else self.screen.columns
            out.append("".join(line.get(x, dc).data for x in range(a, b)).rstrip())
        return "\n".join(out)

    def copy_selection(self):
        text = self.selected_text()
        if text:
            QGuiApplication.clipboard().setText(text)

    def paste(self):
        if not self.active:
            return
        text = QGuiApplication.clipboard().text()
        if not text:
            return
        text = sanitize_paste(text)
        if not text:
            return
        bracketed = MODE_BRACKETED_PASTE in self.screen.mode
        if "\n" in text and not bracketed:
            lines = text.rstrip("\n").count("\n") + 1
            what = f"{lines} lines" if lines > 1 else "a line that ends with Enter"
            r = QMessageBox.question(self, "Paste and run?",
                                     f"You are about to paste {what}. It will run as a command on "
                                     f"the remote host straight away.\n\nContinue?")
            if r != QMessageBox.Yes:
                return
        text = text.replace("\n", "\r")
        if bracketed:
            text = "\x1b[200~" + text + "\x1b[201~"
        self._send(text)
