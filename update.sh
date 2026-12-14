#!/bin/bash
# Started by Nexus (Help > Check for updates) as it quits: gets the latest version from GitHub
# (the main branch), rebuilds Nexus with build.sh and opens it again. You can also run it yourself.
# The work is inside main() so bash reads the whole script before running any of it: git pull
# may replace this file while it runs.

fail() {
  echo
  echo "$1"
  echo "Nexus wasn't updated; the version you had still works. You can update by hand:"
  echo "  cd \"$PWD\" && git pull && ./build.sh"
  read -r -p "Press Enter to close this window. " _
  exit 1
}

main() {
  cd "$(dirname "$0")" || exit 1
  echo "Updating Nexus ($PWD)"
  local said=""
  while pgrep -x Nexus >/dev/null 2>&1; do
    [ -n "$said" ] || { echo "Waiting for Nexus to close..."; said=1; }
    sleep 1
  done
  if [ "$(git rev-parse --abbrev-ref HEAD)" != "main" ]; then
    echo "Switching the source folder to the main branch..."
    git checkout main || fail "Couldn't switch to the main branch (are there changes in the folder?)."
  fi
  echo "Getting the latest version..."
  git pull --ff-only origin main || fail "Couldn't get the latest version from GitHub."
  ./build.sh || fail "The build didn't finish."
  echo
  echo "Update finished. Opening Nexus..."
  if [ "$(uname)" = "Darwin" ]; then
    for app in /Applications/Nexus.app "$HOME/Applications/Nexus.app"; do
      if [ -d "$app" ]; then open "$app"; break; fi
    done
  else
    nohup "$HOME/.local/opt/Nexus/Nexus" >/dev/null 2>&1 &
    sleep 1
  fi
}

main "$@"; exit $?
