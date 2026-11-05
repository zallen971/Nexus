"""RemoteVault - SSH + RDP connection manager with an encrypted credential vault."""
import argparse
import sys

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from remotevault.dialogs import UnlockDialog
from remotevault.main_window import APP_NAME, MainWindow
from remotevault.theme import app_icon, apply_theme
from remotevault.platform_utils import IS_LINUX
from remotevault.vault import InstanceLock, Vault, VaultError, default_vault_path


def main():
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--vault", help=f"Path to vault file (default: {default_vault_path()})")
    args, qt_args = ap.parse_known_args()

    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName(APP_NAME)
    if IS_LINUX:
        app.setDesktopFileName("remotevault")  # matches the .desktop file, so Wayland shows our icon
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
        # 'Stay signed in' (Settings): open with the key saved in the OS secret store;
        # otherwise (or if it no longer fits) ask for the master password as usual
        signed_in = vault.exists() and vault.unlock_with_saved_key()
        if not signed_in and UnlockDialog(vault).exec() != QDialog.Accepted:
            return 0
        win = MainWindow(vault)
        win.show()
        return app.exec()
    finally:
        instance.release()


if __name__ == "__main__":
    sys.exit(main())
