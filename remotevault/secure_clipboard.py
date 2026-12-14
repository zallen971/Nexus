"""Putting a password on the clipboard briefly, and making sure it comes off again.

A copied secret is marked so that:
  - Nexus's own RDP tabs don't forward it to remote servers (SECRET_MIME);
  - Windows leaves it out of clipboard history (Win+V) and cloud clipboard sync.
It is cleared after a timeout, when the vault locks and when the app quits, but only if
the clipboard still holds it (something the user copied since is left alone).
"""
from __future__ import annotations

from PySide6.QtCore import QMimeData, QTimer
from PySide6.QtWidgets import QApplication

from .platform_utils import IS_WINDOWS

SECRET_MIME = "application/x-nexus-secret"
_WIN_EXCLUDE = {  # registered clipboard formats Windows checks before keeping a copy
    "CanIncludeInClipboardHistory": b"\x00\x00\x00\x00",
    "CanUploadToCloudClipboard": b"\x00\x00\x00\x00",
    "ExcludeClipboardContentFromMonitorProcessing": b"\x00",
}

_secret: str | None = None
_timer: QTimer | None = None


def copy_secret(text: str, seconds: int = 30) -> None:
    """Copy text to the clipboard as a secret and clear it again after `seconds`."""
    global _secret, _timer
    md = QMimeData()
    md.setText(text)
    md.setData(SECRET_MIME, b"1")
    if IS_WINDOWS:
        for name, value in _WIN_EXCLUDE.items():
            md.setData(f'application/x-qt-windows-mime;value="{name}"', value)
    QApplication.clipboard().setMimeData(md)
    _secret = text
    if _timer is None:
        _timer = QTimer()
        _timer.setSingleShot(True)
        _timer.timeout.connect(clear_secret)
    _timer.start(seconds * 1000)


def clear_secret() -> None:
    """Remove the copied secret, if the clipboard still holds it. Safe to call any time."""
    global _secret
    if _timer is not None:
        _timer.stop()
    if _secret is None:
        return
    cb = QApplication.clipboard()
    if cb.text() == _secret:
        cb.clear()
    _secret = None


def holds_secret() -> bool:
    """True if the clipboard currently holds a secret copied by Nexus."""
    md = QApplication.clipboard().mimeData()
    return bool(md is not None and md.hasFormat(SECRET_MIME))
