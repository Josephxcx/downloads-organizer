#!/usr/bin/env bash
# install.sh — Install the Downloads Organizer on a Linux machine with systemd.
#
# What this does:
#   1. Copies organizer.py to ~/.config/downloads-organizer/
#   2. Places topics.example.toml there as topics.toml if one doesn't exist yet
#   3. Installs the systemd user service and enables it
#   4. Symlinks the CLI to ~/.local/bin/downloads-organizer
#
# Requirements: Python 3.11+, inotify-tools (inotifywait)
#   Arch/Omarchy:  sudo pacman -S inotify-tools
#   Debian/Ubuntu: sudo apt install inotify-tools
#
# Usage: bash install.sh

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="${HOME}/.config/downloads-organizer"
SYSTEMD_DIR="${HOME}/.config/systemd/user"
BIN_DIR="${HOME}/.local/bin"

echo "==> Installing Downloads Organizer"

# ── 1. Config directory ───────────────────────────────────────────────────────
mkdir -p "${CONFIG_DIR}" "${SYSTEMD_DIR}" "${BIN_DIR}"

cp "${REPO_DIR}/src/organizer.py" "${CONFIG_DIR}/organizer.py"
chmod +x "${CONFIG_DIR}/organizer.py"
echo "    Installed: ${CONFIG_DIR}/organizer.py"

# ── 2. Topics config (don't overwrite an existing user config) ────────────────
if [[ ! -f "${CONFIG_DIR}/topics.toml" ]]; then
    cp "${REPO_DIR}/topics.example.toml" "${CONFIG_DIR}/topics.toml"
    echo "    Created:   ${CONFIG_DIR}/topics.toml  (edit this to add your topics)"
else
    echo "    Skipped:   ${CONFIG_DIR}/topics.toml already exists — not overwritten"
fi

# ── 3. systemd user service ───────────────────────────────────────────────────
cp "${REPO_DIR}/systemd/downloads-organizer.service" \
   "${SYSTEMD_DIR}/downloads-organizer.service"
echo "    Installed: ${SYSTEMD_DIR}/downloads-organizer.service"

systemctl --user daemon-reload
systemctl --user enable --now downloads-organizer.service
echo "    Service:   enabled and started"

# ── 4. CLI symlink ────────────────────────────────────────────────────────────
ln -sf "${CONFIG_DIR}/organizer.py" "${BIN_DIR}/downloads-organizer"
echo "    CLI:       ${BIN_DIR}/downloads-organizer"

echo ""
echo "Done. Check status with:"
echo "    systemctl --user status downloads-organizer.service"
echo "    journalctl --user -u downloads-organizer.service -f"
echo ""
echo "Edit your topics at: ${CONFIG_DIR}/topics.toml"
