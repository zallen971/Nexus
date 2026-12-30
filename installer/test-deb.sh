#!/bin/bash
# Installs a Nexus .deb on a clean system (run as root, e.g. in a Linux Mint container), checks
# it starts, then removes it. Used by .github/workflows/release.yml.
#   installer/test-deb.sh <path to .deb>
set -euo pipefail
DEB="$(realpath "$1")"
export DEBIAN_FRONTEND=noninteractive
# On failure, apt's last lines go into a GitHub annotation so they show on the check run
fail() { echo "::error title=$1::$(grep -E 'E:|Depends|unmet|Err' /tmp/apt.log | tail -8 | tr '\n' '|')"; exit 1; }
apt-get update -q >/tmp/apt.log 2>&1 || fail "apt-get update failed"
apt-get install -y -q "$DEB" xvfb xauth >/tmp/apt.log 2>&1 || fail "installing the .deb failed"   # also installs its dependencies

test -x /opt/Nexus/Nexus
test "$(readlink /usr/bin/nexus)" = /opt/Nexus/Nexus
test -f /usr/share/applications/nexus.desktop
test -f /usr/share/icons/hicolor/256x256/apps/nexus.png
test -x /usr/bin/secret-tool   # "Stay signed in" needs it
grep -q '"release"' /opt/Nexus/_internal/remotevault/build_info.json

# The RDP tab helper and Qt's X11 plugin must find every library they need (some optional Qt
# plugins, e.g. database drivers, have dependencies nobody installs; those are only listed).
export LD_LIBRARY_PATH=/opt/Nexus/_internal
find /opt/Nexus -name '*.so*' -type f | while read -r f; do
  ldd "$f" 2>/dev/null | grep 'not found' | sed "s|^|$(basename "$f"): |" || true
done | sort -u | tee /tmp/missing.txt
if grep -E '^(librvrdp|libqxcb|libQt6(Core|Gui|Widgets|XcbQpa))\.so' /tmp/missing.txt; then
  echo "A required library is missing"; exit 1
fi
unset LD_LIBRARY_PATH

# Start it on a virtual screen: still running after 20 s means it opened (no vault yet, so it
# shows "Create your vault" and waits).
set +e
HOME="$(mktemp -d)" timeout 20 xvfb-run -a nexus
code=$?
set -e
[ "$code" = 124 ] || { echo "Nexus exited early (code $code)"; exit 1; }
echo "Nexus started"

apt-get remove -y -qq nexus >/dev/null
test ! -e /opt/Nexus && test ! -e /usr/bin/nexus
echo "Install, start and removal all worked"
