"""RemoteVault - SSH + RDP connection manager with an encrypted credential vault."""
import argparse
import sys

from PySide6.QtWidgets import QApplication, QDialog

from remotevault.dialogs import UnlockDialog
from remotevault.main_window import APP_NAME, MainWindow
from remotevault.theme import app_icon, apply_theme
from remotevault.vault import Vault


def main():
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--vault", help="Path to vault file (default: %%APPDATA%%\\RemoteVault\\vault.rvault)")
    args, qt_args = ap.parse_known_args()

    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(app_icon())
    apply_theme(app)

    vault = Vault(args.vault)
    if UnlockDialog(vault).exec() != QDialog.Accepted:
        return 0
    win = MainWindow(vault)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
