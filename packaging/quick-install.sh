#!/usr/bin/env bash
set -euo pipefail

# Universal source/package installer for Linux (Debian/Ubuntu, Arch/CachyOS, Fedora, openSUSE).
# Installs dionix (CLI), dionix-gui (GUI), and adds the desktop menu / rofi entry.

REPO_URL="${DIONIX_REPO:-https://github.com/dionehyeh/dionix.git}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

find_target() {
  for candidate in "$SCRIPT_DIR" "$SCRIPT_DIR/.." "$SCRIPT_DIR/../.."; do
    if [[ -f "$candidate/pyproject.toml" ]]; then
      (cd "$candidate" && pwd)
      return 0
    fi
  done
  echo "git+$REPO_URL"
}

TARGET="$(find_target)"

if command -v uv >/dev/null 2>&1; then
  echo "Installing dionix via uv..."
  uv tool install --force "$TARGET"
elif command -v pipx >/dev/null 2>&1; then
  echo "Installing dionix via pipx..."
  pipx install --force "$TARGET"
elif command -v python3 >/dev/null 2>&1; then
  echo "Installing dionix into ~/.local/share/dionix/venv..."
  VENV_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/dionix/venv"
  python3 -m venv "$VENV_DIR"
  "$VENV_DIR/bin/pip" install --upgrade pip
  "$VENV_DIR/bin/pip" install --upgrade "$TARGET"
  mkdir -p "$HOME/.local/bin"
  ln -sf "$VENV_DIR/bin/dionix" "$HOME/.local/bin/dionix"
  ln -sf "$VENV_DIR/bin/dionix-gui" "$HOME/.local/bin/dionix-gui"
else
  echo "Error: Python 3.10+, uv, or pipx is required." >&2
  exit 1
fi

DIONIX_BIN="$(command -v dionix || echo "$HOME/.local/bin/dionix")"
if [[ -x "$DIONIX_BIN" ]]; then
  "$DIONIX_BIN" install-desktop || true
  "$DIONIX_BIN" doctor || true
fi

echo ""
echo "Done! Run 'dionix-gui' for GUI or 'dionix --help' for CLI."
