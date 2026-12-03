#!/usr/bin/env bash
# PinhOS — UI Mode Session Transition Hook (scripts/switch_ui_mode.sh)
# Usage: scripts/switch_ui_mode.sh <modern|gui|tui> [--dry-run]
# Persists ui_mode into PINHOS_ROOT/config.json and transitions cleanly between:
#   - MODERN: labwc + native WebKitGTK session (pinhos-uconsole-modern.service)
#   - GUI/TUI: lightweight framebuffer/console MicroPython runner (pinhos-uconsole.service)

set -euo pipefail

TARGET_MODE="$(echo "${1:-gui}" | tr '[:upper:]' '[:lower:]')"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PINHOS_ROOT="${PINHOS_ROOT:-${HOME}/.local/share/pinhos}"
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
    echo "[PinhOS] DRY-RUN: switch_ui_mode -> ${TARGET_MODE^^} (root=${PINHOS_ROOT})"
    exit 0
fi

# Persist target ui_mode into PinhOS config.json cleanly
mkdir -p "${PINHOS_ROOT}"
python3 - "${PINHOS_ROOT}/config.json" "${TARGET_MODE}" <<'PY'
import json, os, sys
cfg_path, target = sys.argv[1], sys.argv[2]
data = {}
if os.path.isfile(cfg_path):
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        pass
data["ui_mode"] = target
tmp = cfg_path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
os.replace(tmp, cfg_path)
PY

echo "[PinhOS] Transitioning UI mode -> ${TARGET_MODE^^}"

# If systemd services are installed, switch cleanly between framebuffer & labwc+WebKitGTK services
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

# Interactive / WSL2 dev fallback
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
