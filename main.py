"""RemoteVault - SSH + RDP connection manager with an encrypted credential vault."""
import argparse
import sys

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QDialog

from remotevault.dialogs import UnlockDialog
from remotevault.main_window import APP_NAME, MainWindow, badge_icon
from remotevault.vault import Vault


def apply_dark_theme(app: QApplication):
    app.setStyle("Fusion")
    p = QPalette()
    base, alt, text = QColor("#1e1e1e"), QColor("#252526"), QColor("#e6e6e6")
    p.setColor(QPalette.Window, alt)
    p.setColor(QPalette.WindowText, text)
    p.setColor(QPalette.Base, base)
    p.setColor(QPalette.AlternateBase, alt)
    p.setColor(QPalette.ToolTipBase, alt)
    p.setColor(QPalette.ToolTipText, text)
    p.setColor(QPalette.Text, text)
    p.setColor(QPalette.Button, QColor("#333337"))
    p.setColor(QPalette.ButtonText, text)
    p.setColor(QPalette.Highlight, QColor("#0078d4"))
    p.setColor(QPalette.HighlightedText, QColor("white"))
    p.setColor(QPalette.Link, QColor("#3b9eff"))
    p.setColor(QPalette.PlaceholderText, QColor("#8a8a8a"))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        p.setColor(QPalette.Disabled, role, QColor("#777777"))
    app.setPalette(p)


def main():
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--vault", help="Path to vault file (default: %%APPDATA%%\\RemoteVault\\vault.rvault)")
    args, qt_args = ap.parse_known_args()

    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(badge_icon("RV", "#5c2d91"))
    apply_dark_theme(app)

    vault = Vault(args.vault)
    if UnlockDialog(vault).exec() != QDialog.Accepted:
        return 0
    win = MainWindow(vault)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
