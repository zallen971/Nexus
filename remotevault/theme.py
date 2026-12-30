"""Visual theme: color tokens, global stylesheet, and painted vector icons.

Everything visual that is shared between windows lives here so the app has one
consistent look. Icons are drawn with QPainter at 2x for crisp high-DPI output.
The one bundled image is the app logo (assets/app_icon.png).
"""
from __future__ import annotations

import math
import os

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath,
                           QPalette, QPen, QPixmap)
from PySide6.QtWidgets import QApplication

# ------------------------------------------------------------------ tokens
C = {
    "bg": "#1a1c22",          # window chrome
    "sidebar": "#15171c",     # host list panel
    "surface": "#20232a",     # inputs, cards
    "raised": "#292d36",      # buttons
    "hover": "#323743",
    "border": "#323743",
    "border_soft": "#272b33",
    "text": "#e6e8ee",
    "muted": "#9aa1b0",
    "dim": "#666d7c",
    "accent": "#4f8cff",
    "accent_hover": "#6a9eff",
    "accent_pressed": "#3a74e6",
    "accent_soft": "#1f3a66",
    "brand": "#7c5cff",
    "ssh": "#2fbf8f",
    "rdp": "#4f8cff",
    "vnc": "#e0699f",
    "serial": "#f2994a",
    "local": "#a78bfa",
    "ok": "#3ccf7a",
    "warn": "#f2b84b",
    "danger": "#f06262",
    "offline": "#6b7280",
}

from .platform_utils import UI_FONT_FAMILIES  # noqa: E402  (system font per OS)


def ui_font(point_size: float = 10, bold: bool = False) -> QFont:
    f = QFont()
    f.setFamilies(UI_FONT_FAMILIES)
    f.setPointSizeF(point_size)
    f.setBold(bold)
    return f


# --------------------------------------------------------------- stylesheet
STYLESHEET = """
QMainWindow, QDialog {{ background: {bg}; }}
QToolTip {{
    background: {raised}; color: {text}; border: 1px solid {border};
    padding: 4px 8px; border-radius: 6px;
}}

/* ---------- menus ---------- */
QMenuBar {{ background: {bg}; color: {muted}; padding: 2px 4px; }}
QMenuBar::item {{ padding: 5px 10px; border-radius: 6px; background: transparent; }}
QMenuBar::item:selected {{ background: {hover}; color: {text}; }}
QMenu {{
    background: {surface}; color: {text}; border: 1px solid {border};
    border-radius: 8px; padding: 5px;
}}
QMenu::item {{ padding: 6px 28px 6px 14px; border-radius: 5px; }}
QMenu::item:selected {{ background: {accent_soft}; }}
QMenu::item:disabled {{ color: {dim}; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 5px 8px; }}

/* ---------- toolbar ---------- */
QToolBar#mainToolbar {{
    background: {bg}; border: none; border-bottom: 1px solid {border_soft};
    padding: 4px 8px; spacing: 4px;
}}
QToolBar#mainToolbar QToolButton {{
    color: {text}; background: transparent; border: 1px solid transparent;
    border-radius: 7px; padding: 5px 10px;
}}
QToolBar#mainToolbar QToolButton:hover {{ background: {raised}; border-color: {border}; }}
QToolBar#mainToolbar QToolButton:pressed {{ background: {hover}; }}
QToolBar#mainToolbar QToolButton[popupMode="1"] {{ padding-right: 22px; }}
QToolBar#mainToolbar QToolButton::menu-button {{
    border: none; background: transparent; width: 18px;
    border-top-right-radius: 7px; border-bottom-right-radius: 7px;
}}
QToolBar#mainToolbar QToolButton::menu-button:hover {{ background: {hover}; }}

/* ---------- buttons ---------- */
QPushButton {{
    background: {raised}; color: {text}; border: 1px solid {border};
    border-radius: 7px; padding: 6px 14px; min-height: 18px;
}}
QPushButton:hover {{ background: {hover}; }}
QPushButton:pressed {{ background: {border}; }}
QPushButton:disabled {{ color: {dim}; background: {surface}; border-color: {border_soft}; }}
QPushButton:checked {{ background: {accent_soft}; border-color: {accent}; }}
QPushButton:default, QPushButton[variant="primary"] {{
    background: {accent}; border-color: {accent}; color: white; font-weight: 600;
}}
QPushButton:default:hover, QPushButton[variant="primary"]:hover {{
    background: {accent_hover}; border-color: {accent_hover};
}}
QPushButton:default:pressed, QPushButton[variant="primary"]:pressed {{ background: {accent_pressed}; }}
QPushButton[variant="danger"] {{ color: {danger}; }}
QPushButton[variant="danger"]:hover {{ background: #3a2226; border-color: {danger}; }}
QPushButton[variant="ghost"] {{ background: transparent; border-color: transparent; color: {muted}; }}
QPushButton[variant="ghost"]:hover {{ background: {raised}; color: {text}; }}
QPushButton[variant="card"] {{
    background: {surface}; border: 1px solid {border}; border-radius: 12px;
    padding: 14px 18px; text-align: left; font-size: 10.5pt;
}}
QPushButton[variant="card"]:hover {{ border-color: {accent}; background: {raised}; }}

/* ---------- inputs ---------- */
QLineEdit, QPlainTextEdit, QSpinBox, QComboBox, QFontComboBox {{
    background: {surface}; color: {text}; border: 1px solid {border};
    border-radius: 7px; padding: 5px 8px; selection-background-color: {accent};
}}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {{ border-color: {accent}; }}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{ color: {dim}; background: {bg}; }}
QLineEdit#searchBox {{ padding: 6px 8px; border-radius: 8px; }}
QLineEdit[size="large"] {{ padding: 9px 10px; font-size: 11pt; border-radius: 8px; }}
QComboBox QAbstractItemView {{
    background: {surface}; color: {text}; border: 1px solid {border};
    selection-background-color: {accent_soft}; outline: none; padding: 4px;
}}

QCheckBox {{ color: {text}; spacing: 8px; }}
QGroupBox {{
    border: 1px solid {border}; border-radius: 10px; margin-top: 14px; padding: 12px 10px 8px 10px;
    font-weight: 600; color: {muted};
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; }}

/* ---------- lists and trees ---------- */
QTreeWidget, QListWidget {{
    background: {sidebar}; color: {text}; border: none; outline: none;
}}
QListWidget {{ background: {surface}; border: 1px solid {border}; border-radius: 8px; padding: 4px; }}
QTreeWidget::item, QListWidget::item {{ padding: 5px 4px; border-radius: 6px; }}
QTreeWidget::item:hover, QListWidget::item:hover {{ background: {raised}; }}
QTreeWidget::item:selected, QListWidget::item:selected {{ background: {accent_soft}; color: {text}; }}
QHeaderView::section {{
    background: {sidebar}; color: {dim}; border: none; padding: 4px 6px;
}}

/* ---------- tabs ---------- */
QTabWidget::pane {{ border: none; }}
QTabBar {{ background: {bg}; }}
QTabBar::tab {{
    background: transparent; color: {muted}; padding: 8px 14px; margin-right: 1px;
    border: none; border-bottom: 2px solid transparent; min-width: 90px;
}}
QTabBar::tab:hover {{ color: {text}; background: {surface}; }}
QTabBar::tab:selected {{ color: {text}; background: {surface}; border-bottom: 2px solid {accent}; }}

/* ---------- chrome ---------- */
QSplitter::handle {{ background: {border_soft}; }}
QDialog QSplitter::handle {{ background: transparent; }}
QToolButton#tabClose {{ background: transparent; border: none; border-radius: 4px; padding: 2px; }}
QToolButton#tabClose:hover {{ background: {hover}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QStatusBar {{ background: {sidebar}; color: {muted}; border-top: 1px solid {border_soft}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {muted}; padding: 0 8px; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle {{ background: {border}; border-radius: 3px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: {dim}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QProgressBar#strength {{ background: {surface}; border: none; border-radius: 2px; }}

/* ---------- named regions ---------- */
#sidebar {{ background: {sidebar}; }}
#sideTabs QTabBar {{ background: {sidebar}; }}
#sideTabs QTabBar::tab {{ min-width: 0; padding: 9px 10px; background: {sidebar}; font-weight: 600; }}
#sideTabs QTabBar::tab:selected {{ background: {sidebar}; color: {text}; border-bottom: 2px solid {accent}; }}
#sideTabs QTabBar::tab:hover:!selected {{ color: {text}; }}
#notesList::item {{ padding: 6px 6px; }}
#notesSplit::handle {{ background: transparent; }}
#sidebarTitle {{ color: {dim}; font-weight: 700; font-size: 8.5pt; letter-spacing: 1px; }}
#countBadge {{
    color: {muted}; background: {raised}; border-radius: 8px; padding: 1px 7px; font-size: 8.5pt;
}}
#emptyState {{ color: {dim}; }}
#welcome {{ background: {bg}; }}
#welcomeTitle {{ color: {text}; font-size: 20pt; font-weight: 600; }}
#welcomeSub, #muted {{ color: {muted}; }}
#hint {{ color: {dim}; font-size: 9pt; }}
#errorLabel {{ color: {danger}; }}
#dialogTitle {{ color: {text}; font-size: 15pt; font-weight: 600; }}
#rdpbar {{ background: {surface}; border-bottom: 1px solid {border_soft}; }}
#rdpbar QLabel {{ color: {muted}; }}
#rdpMessage {{ color: {muted}; font-size: 11pt; }}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setFont(ui_font(10))
    p = QPalette()
    text = QColor(C["text"])
    p.setColor(QPalette.Window, QColor(C["bg"]))
    p.setColor(QPalette.WindowText, text)
    p.setColor(QPalette.Base, QColor(C["surface"]))
    p.setColor(QPalette.AlternateBase, QColor(C["raised"]))
    p.setColor(QPalette.ToolTipBase, QColor(C["raised"]))
    p.setColor(QPalette.ToolTipText, text)
    p.setColor(QPalette.Text, text)
    p.setColor(QPalette.Button, QColor(C["raised"]))
    p.setColor(QPalette.ButtonText, text)
    p.setColor(QPalette.Highlight, QColor(C["accent"]))
    p.setColor(QPalette.HighlightedText, QColor("white"))
    p.setColor(QPalette.Link, QColor(C["accent_hover"]))
    p.setColor(QPalette.PlaceholderText, QColor(C["dim"]))
    p.setColor(QPalette.Mid, QColor(C["border"]))
    p.setColor(QPalette.Dark, QColor(C["sidebar"]))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        p.setColor(QPalette.Disabled, role, QColor(C["dim"]))
    app.setPalette(p)
    app.setStyleSheet(STYLESHEET.format(**C))


def set_variant(widget, variant: str):
    """Tag a button with a stylesheet variant (primary, danger, ghost, card)."""
    widget.setProperty("variant", variant)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    return widget


# -------------------------------------------------------------------- icons
SCALE = 2  # draw at 2x for high-DPI screens


def _canvas(size: int) -> tuple[QPixmap, QPainter]:
    pm = QPixmap(size * SCALE, size * SCALE)
    pm.setDevicePixelRatio(SCALE)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    return pm, p


def _pen(color: str, width: float = 1.6) -> QPen:
    pen = QPen(QColor(color), width)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    return pen


def _draw_glyph(p: QPainter, name: str, r: QRectF, color: str, width: float = 1.6):
    """Line icons drawn inside rect r."""
    p.save()
    p.setPen(_pen(color, width))
    p.setBrush(Qt.NoBrush)
    x, y, w, h = r.x(), r.y(), r.width(), r.height()
    cx, cy = r.center().x(), r.center().y()
    if name == "plug":  # serial (DB9-style) connector
        path = QPainterPath(QPointF(x + w * .08, y + h * .28))
        path.lineTo(QPointF(x + w * .92, y + h * .28))
        path.lineTo(QPointF(x + w * .80, y + h * .72))
        path.lineTo(QPointF(x + w * .20, y + h * .72))
        path.closeSubpath()
        p.drawPath(path)
        p.save()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        for i in range(4):
            p.drawEllipse(QPointF(x + w * (.29 + i * .14), y + h * .42), w * .045, w * .045)
        for i in range(3):
            p.drawEllipse(QPointF(x + w * (.36 + i * .14), y + h * .58), w * .045, w * .045)
        p.restore()
    elif name == "prompt":  # local shell: big chevron + underscore
        path = QPainterPath(QPointF(x + w * .16, y + h * .26))
        path.lineTo(QPointF(x + w * .44, y + h * .5))
        path.lineTo(QPointF(x + w * .16, y + h * .74))
        p.drawPath(path)
        p.drawLine(QPointF(x + w * .52, y + h * .76), QPointF(x + w * .86, y + h * .76))
    elif name == "close":
        p.drawLine(QPointF(x + w * .28, y + h * .28), QPointF(x + w * .72, y + h * .72))
        p.drawLine(QPointF(x + w * .72, y + h * .28), QPointF(x + w * .28, y + h * .72))
    elif name == "plus":
        p.drawLine(QPointF(cx, y + h * .2), QPointF(cx, y + h * .8))
        p.drawLine(QPointF(x + w * .2, cy), QPointF(x + w * .8, cy))
    elif name == "terminal":
        p.drawRoundedRect(QRectF(x + w * .08, y + h * .15, w * .84, h * .7), w * .12, w * .12)
        path = QPainterPath(QPointF(x + w * .26, y + h * .38))
        path.lineTo(QPointF(x + w * .40, y + h * .5))
        path.lineTo(QPointF(x + w * .26, y + h * .62))
        p.drawPath(path)
        p.drawLine(QPointF(x + w * .48, y + h * .64), QPointF(x + w * .70, y + h * .64))
    elif name == "monitor":
        p.drawRoundedRect(QRectF(x + w * .08, y + h * .14, w * .84, h * .56), w * .08, w * .08)
        p.drawLine(QPointF(cx, y + h * .70), QPointF(cx, y + h * .84))
        p.drawLine(QPointF(x + w * .32, y + h * .86), QPointF(x + w * .68, y + h * .86))
    elif name == "key":
        p.drawEllipse(QPointF(x + w * .32, cy), w * .17, w * .17)
        p.drawLine(QPointF(x + w * .49, cy), QPointF(x + w * .88, cy))
        p.drawLine(QPointF(x + w * .74, cy), QPointF(x + w * .74, cy + h * .16))
        p.drawLine(QPointF(x + w * .86, cy), QPointF(x + w * .86, cy + h * .12))
    elif name in ("lock", "unlock"):
        body = QRectF(x + w * .2, y + h * .46, w * .6, h * .42)
        p.drawRoundedRect(body, w * .08, w * .08)
        arc = QRectF(x + w * .32, y + h * .12, w * .36, h * .48)
        if name == "lock":
            p.drawArc(arc, 0, 180 * 16)
            p.drawLine(QPointF(arc.left(), arc.center().y()), QPointF(arc.left(), body.top()))
            p.drawLine(QPointF(arc.right(), arc.center().y()), QPointF(arc.right(), body.top()))
        else:
            p.drawArc(arc, 0, 180 * 16)
            p.drawLine(QPointF(arc.right(), arc.center().y()), QPointF(arc.right(), body.top()))
        p.drawLine(QPointF(cx, body.top() + h * .12), QPointF(cx, body.top() + h * .24))
    elif name == "gear":
        p.drawEllipse(QPointF(cx, cy), w * .14, w * .14)
        p.drawEllipse(QPointF(cx, cy), w * .29, w * .29)
        for i in range(8):
            a = i * math.pi / 4
            p.drawLine(QPointF(cx + math.cos(a) * w * .31, cy + math.sin(a) * w * .31),
                       QPointF(cx + math.cos(a) * w * .42, cy + math.sin(a) * w * .42))
    elif name == "search":
        p.drawEllipse(QPointF(x + w * .43, y + h * .43), w * .25, w * .25)
        p.drawLine(QPointF(x + w * .62, y + h * .62), QPointF(x + w * .84, y + h * .84))
    elif name in ("eye", "eye-off"):
        path = QPainterPath(QPointF(x + w * .08, cy))
        path.quadTo(QPointF(cx, y + h * .08), QPointF(x + w * .92, cy))
        path.quadTo(QPointF(cx, y + h * .92), QPointF(x + w * .08, cy))
        p.drawPath(path)
        p.drawEllipse(QPointF(cx, cy), w * .12, w * .12)
        if name == "eye-off":
            p.drawLine(QPointF(x + w * .15, y + h * .85), QPointF(x + w * .85, y + h * .15))
    elif name == "power":
        p.drawArc(QRectF(x + w * .2, y + h * .22, w * .6, h * .6), 120 * 16, 300 * 16)
        p.drawLine(QPointF(cx, y + h * .12), QPointF(cx, y + h * .48))
    elif name == "refresh":
        p.drawArc(QRectF(x + w * .2, y + h * .2, w * .6, h * .6), 30 * 16, 290 * 16)
        p.drawLine(QPointF(x + w * .74, y + h * .14), QPointF(x + w * .76, y + h * .36))
        p.drawLine(QPointF(x + w * .76, y + h * .36), QPointF(x + w * .55, y + h * .36))
    elif name == "sidebar":  # window with a panel on the left
        p.drawRoundedRect(QRectF(x + w * .1, y + h * .18, w * .8, h * .64), w * .1, w * .1)
        p.drawLine(QPointF(x + w * .38, y + h * .18), QPointF(x + w * .38, y + h * .82))
        for i in range(3):
            yy = y + h * (.34 + i * .14)
            p.drawLine(QPointF(x + w * .19, yy), QPointF(x + w * .29, yy))
    elif name == "fullscreen":
        for sx, sy in ((0, 0), (1, 0), (0, 1), (1, 1)):
            ox = x + w * (.18 if sx == 0 else .82)
            oy = y + h * (.18 if sy == 0 else .82)
            dx = w * .22 * (1 if sx == 0 else -1)
            dy = h * .22 * (1 if sy == 0 else -1)
            p.drawLine(QPointF(ox, oy), QPointF(ox + dx, oy))
            p.drawLine(QPointF(ox, oy), QPointF(ox, oy + dy))
    p.restore()


def line_icon(name: str, color: str | None = None, size: int = 18) -> QIcon:
    pm, p = _canvas(size)
    _draw_glyph(p, name, QRectF(1, 1, size - 2, size - 2), color or C["text"], 1.5)
    p.end()
    return QIcon(pm)


def protocol_icon(protocol: str, state: str | None = None, size: int = 20) -> QIcon:
    """Tinted tile with a terminal (SSH) or monitor (RDP) glyph.

    state: None (plain), "connected" (green dot), "offline" (grey dot, dimmed tile).
    """
    color = C.get(protocol, C["ssh"])
    if state == "offline":
        color = C["offline"]
    pm, p = _canvas(size)
    tile = QColor(color)
    tile.setAlpha(46)
    p.setPen(Qt.NoPen)
    p.setBrush(tile)
    p.drawRoundedRect(QRectF(0.5, 0.5, size - 1, size - 1), size * .26, size * .26)
    inset = size * .2
    glyph = {"ssh": "terminal", "rdp": "monitor", "vnc": "monitor", "serial": "plug", "local": "prompt"}.get(protocol, "terminal")
    _draw_glyph(p, glyph,
                QRectF(inset, inset, size - 2 * inset, size - 2 * inset), color, 1.4)
    if state:
        d = size * .36
        dot = QRectF(size - d - 0.5, size - d - 0.5, d, d)
        p.setPen(QPen(QColor(C["bg"]), 1.6))
        p.setBrush(QColor(C["ok"] if state == "connected" else C["offline"]))
        p.drawEllipse(dot)
    p.end()
    return QIcon(pm)


LOGO_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "app_icon.png")
_logo_source: QPixmap | None = None


def app_logo(size: int = 32) -> QPixmap:
    """The Nexus logo at size x size (logical pixels), sharp on high-DPI screens."""
    global _logo_source
    if _logo_source is None:
        _logo_source = QPixmap(LOGO_FILE)
    if _logo_source.isNull():
        return _fallback_logo(size)
    pm = _logo_source.scaled(size * SCALE, size * SCALE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    pm.setDevicePixelRatio(SCALE)
    return pm


def _fallback_logo(size: int) -> QPixmap:
    """Painted gradient tile with a keyhole, used only if the logo image is missing."""
    pm, p = _canvas(size)
    g = QLinearGradient(0, 0, size, size)
    g.setColorAt(0, QColor(C["brand"]))
    g.setColorAt(1, QColor(C["accent"]))
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(g))
    p.drawRoundedRect(QRectF(0, 0, size, size), size * .24, size * .24)
    p.setBrush(QColor(255, 255, 255, 235))
    cx = size / 2
    p.drawEllipse(QPointF(cx, size * .42), size * .13, size * .13)
    hole = QPainterPath()
    hole.moveTo(cx - size * .06, size * .46)
    hole.lineTo(cx + size * .06, size * .46)
    hole.lineTo(cx + size * .09, size * .74)
    hole.lineTo(cx - size * .09, size * .74)
    hole.closeSubpath()
    p.drawPath(hole)
    p.end()
    return pm


def app_icon() -> QIcon:
    if os.path.isfile(LOGO_FILE):
        return QIcon(LOGO_FILE)
    icon = QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(_fallback_logo(s))
    return icon


# ---------------------------------------------------------- password strength
def password_strength(pw: str) -> tuple[int, str, str]:
    """Rough strength estimate -> (score 0-100, label, color).

    Character-pool entropy with penalties for repeats and very common patterns.
    It's a guide for the user, not a guarantee.
    """
    if not pw:
        return 0, "", C["dim"]
    pool = 0
    pool += 26 if any(c.islower() for c in pw) else 0
    pool += 26 if any(c.isupper() for c in pw) else 0
    pool += 10 if any(c.isdigit() for c in pw) else 0
    pool += 33 if any(not c.isalnum() and c.isascii() for c in pw) else 0
    pool += 100 if any(not c.isascii() for c in pw) else 0
    unique = len(set(pw))
    effective_len = min(len(pw), unique * 2)  # "aaaaaaaa" shouldn't score as 8 chars
    bits = effective_len * math.log2(max(pool, 2))
    low = pw.lower()
    if any(w in low for w in ("password", "123456", "qwerty", "letmein", "welcome", "admin")):
        bits = min(bits, 28)
    score = int(max(0, min(100, bits / 90 * 100)))
    if bits < 40:
        return score, "Weak", C["danger"]
    if bits < 60:
        return score, "Fair", C["warn"]
    if bits < 80:
        return score, "Good", C["accent"]
    return score, "Strong", C["ok"]
