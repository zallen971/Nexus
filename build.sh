#!/bin/bash
# macOS: builds RemoteVault.app and copies it to /Applications (or ~/Applications).
# Linux: builds dist/RemoteVault/ and installs it for your user with a launcher menu entry.
# Your vault is stored separately (see README), so rebuilding never touches your saved hosts.
set -e
cd "$(dirname "$0")"
OS="$(uname)"
if [ ! -x .venv/bin/python ]; then
  echo "First-time setup: installing what RemoteVault needs. This takes a few minutes..."
  bash ./setup.sh quiet  # also builds the RDP tab helper
  FRESH=1
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -r requirements.txt pyinstaller==6.22.3
[ -n "$FRESH" ] || bash ./build_native.sh || echo "Couldn't build the RDP tab helper; RDP will open in a separate window."
pyinstaller --noconfirm RemoteVault.spec

if [ "$OS" = "Darwin" ]; then
  DEST="/Applications"
  [ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }
  if pgrep -x RemoteVault >/dev/null 2>&1; then
    echo "RemoteVault is running. Quit it and run build.sh again."; exit 1
  fi
  rm -rf "$DEST/RemoteVault.app"
  ditto dist/RemoteVault.app "$DEST/RemoteVault.app"
  echo
  echo "Installed: $DEST/RemoteVault.app"
  echo "Open it from Launchpad or Spotlight. To keep it in the Dock: right-click its Dock icon > Options > Keep in Dock."
  echo "If macOS says the app can't be checked for malicious software: right-click it, choose Open, then Open again (it isn't code-signed)."
else
  DEST="$HOME/.local/opt/RemoteVault"
  BIN="$HOME/.local/bin"
  APPS="$HOME/.local/share/applications"
  ICONS="$HOME/.local/share/icons/hicolor/256x256/apps"
  if pgrep -x RemoteVault >/dev/null 2>&1; then
    echo "RemoteVault is running. Quit it and run build.sh again."; exit 1
  fi
  rm -rf "$DEST"
  mkdir -p "$(dirname "$DEST")" "$BIN" "$APPS" "$ICONS"
  cp -r dist/RemoteVault "$DEST"
  ln -sf "$DEST/RemoteVault" "$BIN/remotevault"
  cp icon.png "$ICONS/remotevault.png"
  cat > "$APPS/remotevault.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=RemoteVault
Comment=SSH, RDP and serial console connection manager with an encrypted vault
Exec=$DEST/RemoteVault
Icon=remotevault
Terminal=false
Categories=Network;RemoteAccess;
StartupWMClass=RemoteVault
DESKTOP
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" || true
  command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
  echo
  echo "Installed: $DEST (launcher: $BIN/remotevault, menu entry: RemoteVault)"
  case ":$PATH:" in *":$BIN:"*) ;; *) echo "Note: $BIN isn't on your PATH; start it from the app menu or with $BIN/remotevault." ;; esac
fi
