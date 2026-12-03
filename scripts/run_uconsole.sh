#!/usr/bin/env bash
# PinhOS — ClockworkPi uConsole (Raspberry Pi CM5) & WSL2/Linux Dev Launcher Script
# Prefers MicroPython `unix` port (falling back to python3 on desktop/WSL2 dev hosts),
# configures MICROPYPATH/PYTHONPATH and PINHOS_ROOT, seeds themes/manifest if absent,
# optionally switches to a dedicated Linux virtual console (TTY), and boots PinhOS.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PINHOS_REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

# 1. Locate runtime binary (prefer micropython unix port; optional python3 fallback for WSL2/desktop)
RUNTIME_BIN="${MICROPYTHON_BIN:-}"
if [ -z "${RUNTIME_BIN}" ] && [ "${PINHOS_RUNTIME:-auto}" != "python3" ]; then
    for candidate in \
        "$(command -v micropython 2>/dev/null || true)" \
        "/usr/local/bin/micropython" \
        "/usr/bin/micropython" \
        "${HOME}/.local/bin/micropython"; do
        if [ -n "${candidate}" ] && [ -x "${candidate}" ]; then
            RUNTIME_BIN="${candidate}"
            break
        fi
    done
fi

if [ -z "${RUNTIME_BIN}" ]; then
    PY3_BIN="$(command -v python3 2>/dev/null || true)"
    if [ -n "${PY3_BIN}" ] && [ -x "${PY3_BIN}" ]; then
        RUNTIME_BIN="${PY3_BIN}"
        echo "[PinhOS] MicroPython not found; using Python 3 dev preview runtime (${RUNTIME_BIN})" >&2
    else
        echo "ERROR: Neither micropython nor python3 was found." >&2
        echo "Install micropython or set MICROPYTHON_BIN=/path/to/micropython" >&2
        exit 1
    fi
fi

# 2. Configure PinhOS runtime environment
export PINHOS_BOARD="${PINHOS_BOARD:-uconsole}"
export PINHOS_ROOT="${PINHOS_ROOT:-${HOME}/.local/share/pinhos}"
export PINHOS_UCONSOLE_SCALE="${PINHOS_UCONSOLE_SCALE:-2}"
export MICROPYPATH="${PINHOS_REPO_DIR}:${PINHOS_ROOT}:${MICROPYPATH:-}"
export PYTHONPATH="${PINHOS_REPO_DIR}:${PINHOS_ROOT}:${PYTHONPATH:-}"

mkdir -p "${PINHOS_ROOT}/themes" "${PINHOS_ROOT}/screenshots" "${PINHOS_ROOT}/logs"

# Seed built-in themes and version.json into PINHOS_ROOT on first launch
if [ -d "${PINHOS_REPO_DIR}/themes" ] && [ -z "$(ls -A "${PINHOS_ROOT}/themes" 2>/dev/null || true)" ]; then
    cp -n "${PINHOS_REPO_DIR}"/themes/*.json "${PINHOS_ROOT}/themes/" 2>/dev/null || true
fi
if [ -f "${PINHOS_REPO_DIR}/version.json" ] && [ ! -f "${PINHOS_ROOT}/version.json" ]; then
    cp "${PINHOS_REPO_DIR}/version.json" "${PINHOS_ROOT}/version.json" 2>/dev/null || true
fi

# 3. Optional dedicated TTY / console switch (e.g. PINHOS_TTY=2 for /dev/tty2)
if [ -n "${PINHOS_TTY:-}" ] && command -v chvt >/dev/null 2>&1; then
    chvt "${PINHOS_TTY}" 2>/dev/null || true
    if [ -w "/dev/tty${PINHOS_TTY}" ]; then
        printf '\033[?25l' > "/dev/tty${PINHOS_TTY}" 2>/dev/null || true
    fi
fi

# 4. Launch PinhOS on uConsole CM5 / WSL2 SDL2 Preview
cd "${PINHOS_REPO_DIR}"
exec "${RUNTIME_BIN}" "${PINHOS_REPO_DIR}/main.py" --board "${PINHOS_BOARD}" "$@"
