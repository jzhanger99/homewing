#!/bin/sh
# Installs the Homewing app:  curl -fsSL https://raw.githubusercontent.com/jzhanger99/homewing/main/install.sh | sh
# It gets the app from this project's latest release, checks it, puts it in Applications and opens it. No password is needed.
set -eu

main() {
  [ "$(uname -s)" = Darwin ] || { echo "This installer is for Macs. For Linux, see the README."; exit 1; }
  [ "$(uname -m)" = arm64 ] || { echo "Homewing needs a Mac with an Apple chip (M1 or later)."; exit 1; }
  [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 14 ] || { echo "Homewing needs macOS 14 or later."; exit 1; }
  from=https://github.com/jzhanger99/homewing/releases/latest/download
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  echo "Downloading Homewing..."
  curl -fL --progress-bar -o "$tmp/Homewing-mac.zip" "$from/Homewing-mac.zip"
  curl -fsSL -o "$tmp/Homewing-mac.zip.sha256" "$from/Homewing-mac.zip.sha256"
  (cd "$tmp" && shasum -a 256 -c Homewing-mac.zip.sha256 >/dev/null) || { echo "The download was damaged. Please try again."; exit 1; }
  ditto -x -k "$tmp/Homewing-mac.zip" "$tmp"
  to=/Applications
  [ -w "$to" ] || { to="$HOME/Applications"; mkdir -p "$to"; }
  if pgrep -xq Homewing; then osascript -e 'quit app "Homewing"' >/dev/null 2>&1 || true; sleep 2; fi
  rm -rf "$to/Homewing.app"
  ditto "$tmp/Homewing.app" "$to/Homewing.app"
  open "$to/Homewing.app"
  echo "Homewing is installed, and its setup window is open."
}

main
