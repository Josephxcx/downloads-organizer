#!/usr/bin/env bash
# uninstall.sh — Remove the Downloads Organizer service and installed files.
# Your topics.toml and any already-sorted files in ~/Downloads are untouched.
#
# Usage: bash uninstall.sh

set -euo pipefail

CONFIG_DIR="${HOME}/.config/downloads-organizer"
SYSTEMD_DIR="${HOME}/.config/systemd/user"
BIN_DIR="${HOME}/.local/bin"

echo "==> Uninstalling Downloads Organizer"

systemctl --user disable --now downloads-organizer.service 2>/dev/null && \
    echo "    Service:  disabled and stopped" || true

rm -f "${SYSTEMD_DIR}/downloads-organizer.service"
systemctl --user daemon-reload

rm -f "${BIN_DIR}/downloads-organizer"
rm -f "${CONFIG_DIR}/organizer.py"

echo "    Removed installed files."
echo ""
echo "Your topics.toml and sorted Downloads folders are untouched."
echo "To fully clean up: rm -rf ${CONFIG_DIR}"
