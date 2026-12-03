#!/usr/bin/env bash
# PinhOS — UI Mode Session Transition Hook (scripts/switch_ui_mode.sh)
# Usage: scripts/switch_ui_mode.sh <modern|gui|tui>
# Switches cleanly between the framebuffer/console service (pinhos-uconsole.service)
# and the MODERN desktop service (pinhos-uconsole-modern.service) under systemd,
# or prints next-step instructions in interactive dev/WSL2 sessions.

set -euo pipefail

TARGET_MODE="$(echo "${1:-gui}" | tr '[:upper:]' '[:lower:]')"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY_RUN="${PINHOS_DRY_RUN:-0}"
if [ "${2:-}" = "--dry-run" ]; then
    DRY_RUN="1"
fi

case "${TARGET_MODE}" in
    modern|gui|tui) ;;
    *)
        echo "ERROR: Invalid UI mode '${TARGET_MODE}' (expected modern, gui, or tui)" >&2
        exit 1
        ;;
esac

if [ "${DRY_RUN}" = "1" ]; then
    echo "[PinhOS] DRY-RUN: switch_ui_mode -> ${TARGET_MODE^^}"
    exit 0
fi

echo "[PinhOS] Transitioning UI mode -> ${TARGET_MODE^^}"

# If systemd units are installed and active, switch services cleanly
if command -v systemctl >/dev/null 2>&1; then
    if systemctl list-unit-files 2>/dev/null | grep -q "pinhos-uconsole-modern.service"; then
        if [ "${TARGET_MODE}" = "modern" ]; then
            systemctl stop pinhos-uconsole.service 2>/dev/null || true
            systemctl start pinhos-uconsole-modern.service
            exit 0
        else
            systemctl stop pinhos-uconsole-modern.service 2>/dev/null || true
            systemctl start pinhos-uconsole.service
            exit 0
        fi
    fi
fi

# Interactive / WSL2 dev fallback: launch target runner directly if requested
if [ "${PINHOS_SWITCH_EXEC:-0}" = "1" ]; then
    if [ "${TARGET_MODE}" = "modern" ]; then
        exec "${SCRIPT_DIR}/run_uconsole_modern.sh"
    else
        exec "${SCRIPT_DIR}/run_uconsole.sh"
    fi
fi

echo "[PinhOS] Saved ui_mode='${TARGET_MODE}'. Launch:"
if [ "${TARGET_MODE}" = "modern" ]; then
    echo "  ${SCRIPT_DIR}/run_uconsole_modern.sh"
else
    echo "  ${SCRIPT_DIR}/run_uconsole.sh"
fi
