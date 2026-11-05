#!/bin/bash
# One-time setup on macOS or Linux: creates a virtual environment and installs dependencies.
# Then builds the RDP tab helper if FreeRDP's development files are installed (optional).
set -e
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is not installed."
  echo "  macOS: https://www.python.org/downloads/macos/ (or: brew install python)"
  echo "  Linux: sudo apt install python3 python3-venv   (Debian/Ubuntu)"
  exit 1
fi
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
bash ./build_native.sh || echo "Couldn't build the RDP tab helper; RDP will open in a separate window."
echo
echo "Setup complete."
[ "$1" = "quiet" ] || echo "Run ./run.sh to start RemoteVault, or ./build.sh to install it as an app."
