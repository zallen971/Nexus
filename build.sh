#!/bin/bash
# macOS: builds Nexus.app and copies it to /Applications (or ~/Applications).
# Linux: builds dist/Nexus/ and installs it for your user with a launcher menu entry.
# Your vault is stored separately (see README), so rebuilding never touches your saved hosts.
# An install from before the app was renamed (RemoteVault) is removed, so you don't get two copies.
set -e
cd "$(dirname "$0")"
OS="$(uname)"
# Check before building: the build replaces dist/, and a copy running from there would break
if pgrep -x Nexus >/dev/null 2>&1 || pgrep -x RemoteVault >/dev/null 2>&1; then
  echo "Nexus is running. Quit it (Cmd+Q on a Mac) and run build.sh again."; exit 1
fi
if [ ! -x .venv/bin/python ]; then
  echo "First-time setup: installing what Nexus needs. This takes a few minutes..."
  bash ./setup.sh quiet  # also builds the RDP tab helper
  FRESH=1
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -r requirements.txt pyinstaller==6.22.3
[ -n "$FRESH" ] || bash ./build_native.sh || echo "Couldn't build the RDP tab helper; RDP will open in a separate window."
pyinstaller --noconfirm Nexus.spec

if [ "$OS" = "Darwin" ]; then
  DEST="/Applications"
  [ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }
  rm -rf "$DEST/Nexus.app" "/Applications/RemoteVault.app" "$HOME/Applications/RemoteVault.app" 2>/dev/null || true
  ditto dist/Nexus.app "$DEST/Nexus.app"
  # Leave only the installed copy, so Spotlight, Launchpad and the Dock can't open the build
  # copy in dist/ (which the next build deletes while it may be running).
  LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
  [ -x "$LSREGISTER" ] && "$LSREGISTER" -u "$PWD/dist/Nexus.app" 2>/dev/null || true
  rm -rf dist/Nexus.app dist/Nexus
  [ -x "$LSREGISTER" ] && "$LSREGISTER" -f "$DEST/Nexus.app" 2>/dev/null || true
  echo
  echo "Installed: $DEST/Nexus.app"
  echo "Open it from Launchpad or Spotlight. To keep it in the Dock: right-click its Dock icon > Options > Keep in Dock."
  echo "If macOS says the app can't be checked for malicious software: right-click it, choose Open, then Open again (it isn't code-signed)."
else
  DEST="$HOME/.local/opt/Nexus"
  BIN="$HOME/.local/bin"
  APPS="$HOME/.local/share/applications"
  ICONS="$HOME/.local/share/icons/hicolor/256x256/apps"
  rm -rf "$DEST"
  # remove the install from before the rename (the vault lives elsewhere and is not touched)
  rm -rf "$HOME/.local/opt/RemoteVault"
  rm -f "$BIN/remotevault" "$APPS/remotevault.desktop" "$ICONS/remotevault.png"
  mkdir -p "$(dirname "$DEST")" "$BIN" "$APPS" "$ICONS"
  cp -r dist/Nexus "$DEST"
  ln -sf "$DEST/Nexus" "$BIN/nexus"
  cp icon.png "$ICONS/nexus.png"
  cat > "$APPS/nexus.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Nexus
Comment=SSH, RDP and serial console connection manager with an encrypted vault
Exec="$DEST/Nexus"
Icon=nexus
Terminal=false
Categories=Network;RemoteAccess;
StartupWMClass=Nexus
DESKTOP
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" || true
  command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
  echo
  echo "Installed: $DEST (launcher: $BIN/nexus, menu entry: Nexus)"
  case ":$PATH:" in *":$BIN:"*) ;; *) echo "Note: $BIN isn't on your PATH; start it from the app menu or with $BIN/nexus." ;; esac
fi
