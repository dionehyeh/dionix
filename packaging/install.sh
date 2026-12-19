#!/usr/bin/env bash
set -euo pipefail

# Install the prebuilt dionix bundle into ~/.local/opt/dionix, symlink binaries,
# and add the app menu / rofi entry with icon.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/dionix"
BIN_DIR="$HOME/.local/bin"

mkdir -p "$APP_DIR" "$BIN_DIR"
rm -rf "$APP_DIR/bundle"
cp -a "$SCRIPT_DIR" "$APP_DIR/bundle"

ln -sf "$APP_DIR/bundle/dionix" "$BIN_DIR/dionix"
ln -sf "$APP_DIR/bundle/dionix-gui" "$BIN_DIR/dionix-gui"

"$BIN_DIR/dionix" install-desktop --exec "$BIN_DIR/dionix-gui"

echo "Installed dionix and dionix-gui into $BIN_DIR"
echo "Make sure $BIN_DIR is in your PATH."
echo "App menu / rofi entry added: Dionix"
