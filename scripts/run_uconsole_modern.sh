#!/usr/bin/env bash
# PinhOS — MODERN Desktop Mode Native WebKitGTK + labwc Launcher (uConsole CM5 & WSL2/Linux Dev)
# Launches the frameless WebKitGTK native shell (linux/modern_shell/host.py) under labwc
# (Wayland stacking compositor) on bare CM5 TTYs, or directly inside an active Wayland session.
# Production mode enforces native WebKitGTK (never silently opening Chromium/Firefox tabs).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PINHOS_REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

# 1. Refuse running the desktop compositor as root (safety rule)
if [ "$(id -u)" -eq 0 ] && [ "${PINHOS_ALLOW_ROOT:-0}" != "1" ]; then
    echo "ERROR: Do not run PinhOS MODERN (labwc + WebKitGTK) as root." >&2
    echo "Run as an unprivileged user in the video,input,audio groups." >&2
    exit 1
fi

export PINHOS_BOARD="${PINHOS_BOARD:-uconsole}"
export PINHOS_ROOT="${PINHOS_ROOT:-${HOME}/.local/share/pinhos}"
export PINHOS_MODERN_HOST="127.0.0.1"
export PINHOS_MODERN_PORT="${PINHOS_MODERN_PORT:-0}"
# Fix WebKit2GTK DMA-BUF rendering glitch on Raspberry Pi CM5 Broadcom V3D GPU
export WEBKIT_DISABLE_DMABUF_RENDERER="${WEBKIT_DISABLE_DMABUF_RENDERER:-1}"

DRY_RUN="${PINHOS_DRY_RUN:-0}"
DEV_MODE="0"
HOST_ARGS=()
for arg in "$@"; do
    case "${arg}" in
        --dry-run) DRY_RUN="1" ;;
        --dev)
            DEV_MODE="1"
            HOST_ARGS+=("--dev")
            ;;
        --windowed)
            HOST_ARGS+=("--windowed")
            ;;
        *)
            HOST_ARGS+=("${arg}")
            ;;
    esac
done

mkdir -p "${PINHOS_ROOT}/themes" "${PINHOS_ROOT}/screenshots" "${PINHOS_ROOT}/logs"
if [ -d "${PINHOS_REPO_DIR}/themes" ] && [ -z "$(ls -A "${PINHOS_ROOT}/themes" 2>/dev/null || true)" ]; then
    cp -n "${PINHOS_REPO_DIR}"/themes/*.json "${PINHOS_ROOT}/themes/" 2>/dev/null || true
fi
if [ -f "${PINHOS_REPO_DIR}/version.json" ] && [ ! -f "${PINHOS_ROOT}/version.json" ]; then
    cp "${PINHOS_REPO_DIR}/version.json" "${PINHOS_ROOT}/version.json" 2>/dev/null || true
fi

if [ "${DRY_RUN}" = "1" ]; then
    echo "[PinhOS MODERN] DRY-RUN: board=${PINHOS_BOARD} root=${PINHOS_ROOT} host=127.0.0.1:${PINHOS_MODERN_PORT} dev=${DEV_MODE}"
    exit 0
fi

# 2. Verify PyGObject + WebKit2GTK (4.1 or 4.0)
HAS_WEBKIT=0
if python3 -c '
import gi
gi.require_version("Gtk", "3.0")
ok = False
for v in ("4.1", "4.0"):
    try:
        gi.require_version("WebKit2", v)
        ok = True
        break
    except ValueError:
        pass
raise SystemExit(0 if ok else 1)
' >/dev/null 2>&1; then
    HAS_WEBKIT=1
fi

if [ "${HAS_WEBKIT}" -ne 1 ]; then
    if [ "${DEV_MODE}" = "1" ]; then
        DEV_PORT="${PINHOS_MODERN_PORT}"
        if [ "${DEV_PORT}" = "0" ]; then DEV_PORT="8765"; fi
        echo "[PinhOS MODERN --dev] WebKit2GTK not installed; starting localhost dev server on http://127.0.0.1:${DEV_PORT}/" >&2
        echo "  (For native frameless shell, install: sudo apt install --no-install-recommends labwc python3-gi gir1.2-webkit2-4.1 foot)" >&2
        export PINHOS_MODERN_DEV=1
        export PINHOS_MODERN_PORT="${DEV_PORT}"
        exec python3 "${PINHOS_REPO_DIR}/linux/modern_shell/server.py"
    fi
    echo "ERROR: Missing native WebKitGTK dependencies (python3-gi / gir1.2-webkit2-4.1)." >&2
    echo "Install on Debian / ClockworkPi uConsole CM5 with:" >&2
    echo "  sudo apt install --no-install-recommends labwc python3-gi gir1.2-webkit2-4.1 foot" >&2
    echo "(For desktop/WSL2 browser dev preview without WebKitGTK, pass --dev.)" >&2
    exit 1
fi

HOST_CMD=(python3 "${PINHOS_REPO_DIR}/linux/modern_shell/host.py" --root "${PINHOS_ROOT}" "${HOST_ARGS[@]}")

# 3. If a Wayland compositor (or WSLg) is already running, launch WebKitGTK host directly
if [ -n "${WAYLAND_DISPLAY:-}" ] || ([ "${DEV_MODE}" = "1" ] && [ -n "${DISPLAY:-}" ]); then
    exec "${HOST_CMD[@]}"
fi

# 4. Bare Linux TTY (multi-user.target): launch labwc Wayland stacking compositor + WebKitGTK host
if ! command -v labwc >/dev/null 2>&1; then
    echo "ERROR: 'labwc' Wayland compositor is not installed." >&2
    echo "Install on Debian / ClockworkPi uConsole CM5 with:" >&2
    echo "  sudo apt install --no-install-recommends labwc python3-gi gir1.2-webkit2-4.1 foot" >&2
    exit 1
fi

export PINHOS_LABWC_MANAGED=1
START_STR="python3 \"${PINHOS_REPO_DIR}/linux/modern_shell/host.py\" --root \"${PINHOS_ROOT}\""
for a in "${HOST_ARGS[@]}"; do
    START_STR+=" \"${a}\""
done
exec labwc -C "${PINHOS_REPO_DIR}/linux/labwc" -s "${START_STR}"
