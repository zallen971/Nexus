"""RemoteVault - SSH + RDP connection manager with an encrypted credential vault."""
import argparse
import sys

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from remotevault.dialogs import UnlockDialog
from remotevault.main_window import APP_NAME, MainWindow
from remotevault.theme import app_icon, apply_theme
from remotevault.vault import InstanceLock, Vault, VaultError


def main():
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--vault", help="Path to vault file (default: %%APPDATA%%\\RemoteVault\\vault.rvault)")
    args, qt_args = ap.parse_known_args()

    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(app_icon())
    apply_theme(app)

    vault = Vault(args.vault)
    instance = InstanceLock(vault.path)
    if not instance.acquire():
        QMessageBox.warning(None, APP_NAME,
                            "RemoteVault is already open with this vault.\n\n"
                            "Use the window that's already running (it may be locked or minimized).")
        return 1
    try:
        if not vault.exists() and vault.backup_exists():
            r = QMessageBox.question(
                None, APP_NAME,
                f"The vault file is missing, but a backup copy was found:\n{vault.backup_path}\n\n"
                "Restore the backup? (Choose No to create a new, empty vault. "
                "The old backup will be kept with a date added to its name.)")
            if r == QMessageBox.Yes:
                try:
                    vault.restore_backup()
                except (OSError, VaultError) as e:
                    QMessageBox.critical(None, APP_NAME, f"Could not restore the backup:\n{e}")
                    return 1
        if UnlockDialog(vault).exec() != QDialog.Accepted:
            return 0
        win = MainWindow(vault)
        win.show()
        return app.exec()
    finally:
        instance.release()


if __name__ == "__main__":
    sys.exit(main())
