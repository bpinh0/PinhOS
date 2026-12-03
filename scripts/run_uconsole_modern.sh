#!/usr/bin/env bash
# PinhOS — MODERN Desktop Mode Launcher for ClockworkPi uConsole (RPi CM5) & WSL2/Linux Dev
# Starts the localhost PinhOS MODERN bridge (linux/modern_shell/server.py) on 127.0.0.1:8765
# and launches a 1280x720 borderless/kiosk desktop shell (cage+chromium on CM5, or windowed
# app mode on desktop Linux / WSL2).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PINHOS_REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

export PINHOS_BOARD="${PINHOS_BOARD:-uconsole}"
export PINHOS_ROOT="${PINHOS_ROOT:-${HOME}/.local/share/pinhos}"
export PINHOS_MODERN_HOST="${PINHOS_MODERN_HOST:-127.0.0.1}"
export PINHOS_MODERN_PORT="${PINHOS_MODERN_PORT:-8765}"
URL="http://${PINHOS_MODERN_HOST}:${PINHOS_MODERN_PORT}/"

DRY_RUN="${PINHOS_DRY_RUN:-0}"
for arg in "$@"; do
    if [ "${arg}" = "--dry-run" ]; then
        DRY_RUN="1"
    fi
done

if [ "${DRY_RUN}" = "1" ]; then
    echo "[PinhOS MODERN] DRY-RUN: board=${PINHOS_BOARD} root=${PINHOS_ROOT} url=${URL}"
    exit 0
fi

mkdir -p "${PINHOS_ROOT}/themes" "${PINHOS_ROOT}/screenshots" "${PINHOS_ROOT}/logs"
if [ -d "${PINHOS_REPO_DIR}/themes" ] && [ -z "$(ls -A "${PINHOS_ROOT}/themes" 2>/dev/null || true)" ]; then
    cp -n "${PINHOS_REPO_DIR}"/themes/*.json "${PINHOS_ROOT}/themes/" 2>/dev/null || true
fi
if [ -f "${PINHOS_REPO_DIR}/version.json" ] && [ ! -f "${PINHOS_ROOT}/version.json" ]; then
    cp "${PINHOS_REPO_DIR}/version.json" "${PINHOS_ROOT}/version.json" 2>/dev/null || true
fi

# Start localhost PinhOS MODERN backend
python3 "${PINHOS_REPO_DIR}/linux/modern_shell/server.py" &
SRV_PID=$!
cleanup() {
    kill "${SRV_PID}" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# Wait briefly for backend socket
for _ in $(seq 1 30); do
    if python3 -c "import urllib.request; urllib.request.urlopen('${URL}api/telemetry', timeout=1)" >/dev/null 2>&1; then
        break
    fi
    sleep 0.15
done

if [ "${PINHOS_MODERN_HEADLESS:-0}" = "1" ]; then
    echo "[PinhOS MODERN] Running headless at ${URL} (PID ${SRV_PID})"
    wait "${SRV_PID}"
    exit 0
fi

# 1. Embedded Kiosk Compositor Mode (CM5 console with Wayland cage / labwc + chromium)
if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
    for comp in cage labwc; do
        if command -v "${comp}" >/dev/null 2>&1; then
            for br in chromium chromium-browser google-chrome; do
                if command -v "${br}" >/dev/null 2>&1; then
                    if [ "${comp}" = "cage" ]; then
                        exec cage -- "${br}" --kiosk --no-first-run --disable-infobars --app="${URL}"
                    else
                        exec labwc -s "${br} --kiosk --no-first-run --disable-infobars --app=${URL}"
                    fi
                fi
            done
        fi
    done
fi

# 2. Desktop Linux / WSLg Windowed 1280x720 App Mode
for br in chromium chromium-browser google-chrome microsoft-edge; do
    if command -v "${br}" >/dev/null 2>&1; then
        "${br}" --app="${URL}" --window-size=1280,720 --no-first-run >/dev/null 2>&1 &
        wait "${SRV_PID}"
        exit 0
    fi
done

# 3. WSL2 fallback: launch Windows Edge or Chrome in a crisp 1280x720 app window!
if [ -n "${WSL_DISTRO_NAME:-}" ]; then
    for win_br in \
        "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" \
        "/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe" \
        "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"; do
        if [ -x "${win_br}" ]; then
            "${win_br}" "--app=${URL}" "--window-size=1280,720" >/dev/null 2>&1 &
            echo "[PinhOS MODERN] Launched 1280x720 window via $(basename "${win_br}") -> ${URL}"
            wait "${SRV_PID}"
            exit 0
        fi
    done
fi

echo "[PinhOS MODERN] Backend running at ${URL} (open in browser to view 1280x720 Modern Desktop)"
wait "${SRV_PID}"
