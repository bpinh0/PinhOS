#!/usr/bin/env bash
# PinhOS uConsole CM5 — Safe First-Boot STM32F103 Keyboard Firmware Updater
# Flashes official ClockworkPi uconsole_keyboard.ino.bin once on first boot
# (using pre-cached archive when offline, or downloading from GitHub if online).

set -euo pipefail

STAMP_FILE="/var/lib/pinhos/state/kbd-fw.flashed"
PINHOS_BIN="/opt/pinhos/firmware/uconsole_keyboard_pinhos.bin"
CACHED_TAR="/opt/pinhos/firmware/uconsole_keyboard_flash.tar.gz"
UPSTREAM_URL="https://github.com/clockworkpi/uConsole/raw/master/Bin/uconsole_keyboard_flash.tar.gz"
FORCE="${1:-}"

log() {
  echo "[pinhos-kbd-fw] $*"
}

if [ "${FORCE}" != "--force" ] && [ -f "${STAMP_FILE}" ]; then
  log "Already flashed ($(cat "${STAMP_FILE}" 2>/dev/null || echo ok)); skipping."
  exit 0
fi

if ! command -v dfu-util >/dev/null 2>&1; then
  log "dfu-util not installed; skipping."
  exit 0
fi

# Verify ClockworkPi uConsole STM32 (1eaf:0024) and /dev/ttyACM0 are present
HAS_STM32=0
for d in /sys/bus/usb/devices/*; do
  if [ -f "${d}/idVendor" ] && [ -f "${d}/idProduct" ]; then
    if [ "$(cat "${d}/idVendor" 2>/dev/null)" = "1eaf" ] && [ "$(cat "${d}/idProduct" 2>/dev/null)" = "0024" ]; then
      HAS_STM32=1
      break
    fi
  fi
done
if [ "${HAS_STM32}" -ne 1 ] || [ ! -c /dev/ttyACM0 ]; then
  log "uConsole STM32 (1eaf:0024 / /dev/ttyACM0) not detected; skipping."
  exit 0
fi

# Battery safety guard: skip flashing if discharging below 20%
BAT_DIR="$(ls -d /sys/class/power_supply/axp20x-battery /sys/class/power_supply/BAT* 2>/dev/null | head -n1 || true)"
if [ -n "${BAT_DIR}" ] && [ -f "${BAT_DIR}/capacity" ] && [ -f "${BAT_DIR}/status" ]; then
  CAP="$(cat "${BAT_DIR}/capacity" 2>/dev/null || echo 100)"
  STAT="$(cat "${BAT_DIR}/status" 2>/dev/null || echo Charging)"
  if [ "${STAT}" = "Discharging" ] && [ "${CAP}" -lt 20 ]; then
    log "Battery too low (${CAP}%, Discharging) — deferring keyboard firmware flash until charged."
    exit 0
  fi
fi

if [ -s "${PINHOS_BIN}" ]; then
  BIN_SIZE="$(wc -c < "${PINHOS_BIN}")"
  if [ "${BIN_SIZE}" -lt 16384 ]; then
    log "Bundled PinhOS firmware binary unexpectedly small (${BIN_SIZE} bytes); aborting safely."
    exit 1
  fi
  BIN_SHA="$(sha256sum "${PINHOS_BIN}" | awk '{print $1}')"
  log "Flashing PinhOS uConsole STM32 keyboard firmware (${BIN_SIZE} bytes, sha256=${BIN_SHA:0:12})..."
  for attempt in 1 2; do
    PYTHONPATH=/opt/pinhos python3 -c 'from linux.modern_shell.diagnostics import maple_reset_stm32_tty; maple_reset_stm32_tty("/dev/ttyACM0")' || true
    sleep 1
    if dfu-util -d 1EAF:0003 -a 2 -D "${PINHOS_BIN}" -R; then
      mkdir -p "$(dirname "${STAMP_FILE}")"
      printf '%s %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")" "${BIN_SHA}" > "${STAMP_FILE}"
      log "PinhOS uConsole STM32 keyboard firmware updated successfully."
      exit 0
    fi
    sleep 1
  done
  log "DFU flash attempt did not complete; will retry on next boot."
  exit 1
fi

WORK_DIR="$(mktemp -d /tmp/pinhos-kbd-fw.XXXXXX)"
trap 'rm -rf "${WORK_DIR}"' EXIT

TAR_PATH="${WORK_DIR}/uconsole_keyboard_flash.tar.gz"
if [ -s "${CACHED_TAR}" ]; then
  cp "${CACHED_TAR}" "${TAR_PATH}"
  log "Using pre-cached keyboard firmware archive: ${CACHED_TAR}"
elif command -v curl >/dev/null 2>&1; then
  log "Downloading official ClockworkPi uConsole keyboard firmware..."
  curl -fsSL --connect-timeout 10 --max-time 30 -o "${TAR_PATH}" "${UPSTREAM_URL}" || {
    log "Download unavailable (offline); will retry on next boot."
    exit 0
  }
else
  log "No cached archive and curl unavailable; skipping."
  exit 0
fi

tar -xzf "${TAR_PATH}" -C "${WORK_DIR}"
FW_DIR="${WORK_DIR}/uconsole_keyboard_flash"
BIN_FILE="${FW_DIR}/uconsole_keyboard.ino.bin"

if [ ! -f "${BIN_FILE}" ] || [ ! -x "${FW_DIR}/maple_upload" ]; then
  log "Archive missing uconsole_keyboard.ino.bin or maple_upload; aborting safely."
  exit 1
fi

BIN_SIZE="$(wc -c < "${BIN_FILE}")"
if [ "${BIN_SIZE}" -lt 16384 ]; then
  log "Firmware binary unexpectedly small (${BIN_SIZE} bytes); aborting safely."
  exit 1
fi

BIN_SHA="$(sha256sum "${BIN_FILE}" | awk '{print $1}')"
if [ -n "${PINHOS_KBD_FW_SHA256:-}" ] && [ "${BIN_SHA}" != "${PINHOS_KBD_FW_SHA256}" ]; then
  log "ERROR: Keyboard firmware SHA-256 mismatch (expected ${PINHOS_KBD_FW_SHA256:0:12}, got ${BIN_SHA:0:12}); aborting."
  exit 1
fi
log "Flashing uConsole STM32 keyboard firmware (${BIN_SIZE} bytes, sha256=${BIN_SHA:0:12})..."

cd "${FW_DIR}"
./maple_upload ttyACM0 2 1EAF:0003 uconsole_keyboard.ino.bin

mkdir -p "$(dirname "${STAMP_FILE}")"
printf '%s %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")" "${BIN_SHA}" > "${STAMP_FILE}"
log "uConsole STM32 keyboard firmware updated successfully."
