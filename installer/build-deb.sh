#!/bin/bash
# Packages dist/Nexus (the PyInstaller build from Nexus.spec) as a .deb for Debian, Ubuntu
# and Linux Mint. Used by .github/workflows/release.yml.
#   installer/build-deb.sh <version, e.g. 1.0.4> <output .deb>
# Installs to /opt/Nexus, with a `nexus` command and an app-menu entry.
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="$1"
OUT="$2"
test -x dist/Nexus/Nexus

ROOT="$(mktemp -d)"
trap 'rm -rf "$ROOT"' EXIT
mkdir -p "$ROOT/DEBIAN" "$ROOT/opt" "$ROOT/usr/bin" "$ROOT/usr/share/applications" \
  "$ROOT/usr/share/icons/hicolor/256x256/apps"
cp -r dist/Nexus "$ROOT/opt/Nexus"
ln -s /opt/Nexus/Nexus "$ROOT/usr/bin/nexus"
cp icon.png "$ROOT/usr/share/icons/hicolor/256x256/apps/nexus.png"
cat > "$ROOT/usr/share/applications/nexus.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Nexus
Comment=SSH, RDP and serial console connection manager with an encrypted vault
Exec=/opt/Nexus/Nexus
Icon=nexus
Terminal=false
Categories=Network;RemoteAccess;
StartupWMClass=Nexus
DESKTOP

# Qt and FreeRDP come with the app; these are the desktop libraries Qt's X11 and Wayland
# support load from the system (Linux Mint and Ubuntu desktops already have them), and
# secret-tool, which "Stay signed in" uses to keep the vault key in the desktop keyring.
cat > "$ROOT/DEBIAN/control" <<CONTROL
Package: nexus
Version: $VERSION
Section: net
Priority: optional
Architecture: amd64
Maintainer: Nexus <noreply@github.com>
Depends: libc6 (>= 2.39), libegl1, libgl1, libfontconfig1, libfreetype6, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-keysyms1, libxcb-shape0, libdbus-1-3, libglib2.0-0t64 | libglib2.0-0, libsecret-tools
Recommends: freerdp3-x11
Installed-Size: $(du -sk "$ROOT" | cut -f1)
Homepage: https://github.com/zallen971/Nexus
Description: SSH, RDP and serial console connection manager
 Nexus keeps SSH, RDP and serial-console connections in tabs, with local
 terminals and an encrypted credential vault.
CONTROL

dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT"
echo "Built $OUT"
