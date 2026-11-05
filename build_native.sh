#!/bin/bash
# macOS / Linux: builds remotevault/native/librvrdp.{dylib,so}, the helper that shows RDP
# sessions in tabs. Needs the FreeRDP 3 client library and headers:
#   macOS:  brew install freerdp
#   Debian/Ubuntu: sudo apt install freerdp3-dev   (or libfreerdp-client3-dev / libfreerdp-dev on older releases)
#   Fedora: sudo dnf install freerdp-devel
# Without it RemoteVault still works; RDP then opens in a separate FreeRDP window (or
# Microsoft's Windows App on a Mac).
set -e
cd "$(dirname "$0")"
OS="$(uname)"
case "$OS" in
  Darwin) OUT=remotevault/native/librvrdp.dylib ;;
  Linux)  OUT=remotevault/native/librvrdp.so ;;
  *) echo "build_native.sh is for macOS and Linux (on Windows the Remote Desktop control is built in)."; exit 0 ;;
esac

PKG_CONFIG="$(command -v pkg-config || true)"
if [ "$OS" = "Darwin" ]; then
  BREW="$(command -v brew || true)"
  [ -z "$BREW" ] && [ -x /opt/homebrew/bin/brew ] && BREW=/opt/homebrew/bin/brew
  [ -z "$BREW" ] && [ -x /usr/local/bin/brew ] && BREW=/usr/local/bin/brew
  if [ -z "$BREW" ]; then
    echo "Homebrew isn't installed, so RDP will open in a separate window instead of a tab."
    echo "For RDP tabs: install Homebrew (https://brew.sh), run 'brew install freerdp', then run this again."
    exit 0
  fi
  PREFIX="$("$BREW" --prefix)"
  export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig:$PKG_CONFIG_PATH"
  [ -x "$PREFIX/bin/pkg-config" ] && PKG_CONFIG="$PREFIX/bin/pkg-config"
fi

have_freerdp() { [ -n "$PKG_CONFIG" ] && "$PKG_CONFIG" --exists freerdp3 freerdp-client3 winpr3; }

if ! have_freerdp && [ "$OS" = "Darwin" ] && [ -t 0 ]; then
  read -r -p "RDP tabs need FreeRDP from Homebrew. Install it now (brew install freerdp)? [Y/n] " ans
  case "$ans" in
    [nN]*) ;;
    *) "$BREW" install freerdp ;;
  esac
  [ -x "$PREFIX/bin/pkg-config" ] && PKG_CONFIG="$PREFIX/bin/pkg-config"
fi
if ! have_freerdp; then
  echo "FreeRDP 3 development files weren't found, so RDP will open in a separate window instead of a tab."
  if [ "$OS" = "Darwin" ]; then
    echo "For RDP tabs run:  brew install freerdp   and then run this script again."
  else
    echo "For RDP tabs install them (Debian/Ubuntu: sudo apt install freerdp3-dev; Fedora: sudo dnf install freerdp-devel)"
    echo "and then run this script again."
  fi
  exit 0
fi

CC="${CC:-cc}"
echo "Building RDP tab helper against FreeRDP $("$PKG_CONFIG" --modversion freerdp3)..."
# shellcheck disable=SC2046
"$CC" -O2 -Wall -Wno-unused-parameter -Wno-deprecated-declarations -shared -fPIC -fvisibility=hidden \
  -o "$OUT" remotevault/native/rvrdp.c \
  $("$PKG_CONFIG" --cflags --libs freerdp3 freerdp-client3 winpr3)
echo "Built $OUT"
