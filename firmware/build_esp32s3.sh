#!/usr/bin/env bash
# PinhOS Custom ESP32-S3 M5Stack Cardputer-Adv MicroPython .bin Builder (Issue #100)
# Runs inside WSL2 (Ubuntu-22.04) or Linux. Outputs M5Launcher & esptool compatible .bin files:
#   - firmware/dist/pinhos-cardputer-adv.bin        (merged flash image @ 0x0 for esptool / M5Launcher)
#   - firmware/dist/pinhos-cardputer-adv-app.bin    (app-only partition image)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
DIST_DIR="${SCRIPT_DIR}/dist"
BUILD_ROOT="${PINHOS_ESP32_CACHE:-/tmp/pinhos-esp32s3-build}"
MPY_CACHE="${PINHOS_UF2_CACHE:-/tmp/pinhos-uf2-build}/micropython"
IDF_DIR="${IDF_PATH:-${BUILD_ROOT}/esp-idf}"
IDF_TAG="${IDF_TAG:-v5.2.2}"
MPY_TAG="${MPY_TAG:-v1.25.0}"
BOARD="ESP32_GENERIC_S3"

mkdir -p "${BUILD_ROOT}" "${DIST_DIR}"

echo "[PinhOS ESP32-S3] Build cache : ${BUILD_ROOT}"
echo "[PinhOS ESP32-S3] Target board: ${BOARD} (M5Stack Cardputer-Adv, MicroPython ${MPY_TAG})"

# 1. Install/Reuse ESP-IDF v5.2.2 (with esp32s3 toolchain only to keep setup fast)
if [ ! -f "${IDF_DIR}/export.sh" ]; then
    echo "[PinhOS ESP32-S3] Cloning ESP-IDF (${IDF_TAG})..."
    git clone --depth 1 --branch "${IDF_TAG}" --shallow-submodules --recursive https://github.com/espressif/esp-idf.git "${IDF_DIR}"
fi
if [ ! -d "${HOME}/.espressif/tools/xtensa-esp-elf" ] || [ ! -f "${HOME}/.espressif/python_env/idf5.2_py3.10_env/idf_version.txt" ]; then
    echo "[PinhOS ESP32-S3] Installing ESP-IDF esp32s3 toolchain & python env..."
    (cd "${IDF_DIR}" && ./install.sh esp32s3)
fi

# Activate ESP-IDF environment
set +u
source "${IDF_DIR}/export.sh"
set -u

# 2. Reuse cached MicroPython v1.25.0 tree (or clone fresh)
if [ -d "${MPY_CACHE}/.git" ]; then
    MPY_DIR="${MPY_CACHE}"
else
    MPY_DIR="${BUILD_ROOT}/micropython"
    if [ ! -d "${MPY_DIR}/.git" ]; then
        echo "[PinhOS ESP32-S3] Cloning micropython (${MPY_TAG})..."
        git clone --depth 1 --branch "${MPY_TAG}" https://github.com/micropython/micropython.git "${MPY_DIR}"
    fi
fi

# 3. Ensure mpy-cross is built
if [ ! -x "${MPY_DIR}/mpy-cross/build/mpy-cross" ]; then
    make -C "${MPY_DIR}/mpy-cross" -j"$(nproc)"
fi

# 4. Stage frozen PinhOS Core OS packages + Cardputer-Adv boot entry (Refs #114)
FROZEN_COMMON="${SCRIPT_DIR}/frozen_common.txt"
if [ ! -f "${FROZEN_COMMON}" ]; then
    echo "[ERROR] Missing shared frozen manifest: ${FROZEN_COMMON}"
    exit 1
fi
STAGE_DIR="${BUILD_ROOT}/frozen_stage"
rm -rf "${STAGE_DIR}"
mkdir -p "${STAGE_DIR}"
cp -f "${REPO_ROOT}/main.py" "${STAGE_DIR}/_pinhos_main.py"
cp -f "${SCRIPT_DIR}/frozen/pinhos_installer.py" "${STAGE_DIR}/pinhos_installer.py"
cp -f "${SCRIPT_DIR}/frozen_esp32s3/pinhos_cardputer_boot.py" "${STAGE_DIR}/main.py"
while IFS= read -r rel || [ -n "${rel}" ]; do
    rel="${rel%$'\r'}"
    case "${rel}" in
        ""|\#*) continue ;;
    esac
    if [ ! -f "${REPO_ROOT}/${rel}" ]; then
        echo "[ERROR] Frozen module listed in frozen_common.txt not found: ${rel}"
        exit 1
    fi
    mkdir -p "${STAGE_DIR}/$(dirname "${rel}")"
    cp -f "${REPO_ROOT}/${rel}" "${STAGE_DIR}/${rel}"
done < "${FROZEN_COMMON}"
# Stage ESP32-S3 Cardputer-Adv board-specific driver only
mkdir -p "${STAGE_DIR}/boards"
cp -f "${REPO_ROOT}/boards/cardputer_adv.py" "${STAGE_DIR}/boards/cardputer_adv.py"

MANIFEST_FILE="${BUILD_ROOT}/manifest_cardputer_adv.py"
cat > "${MANIFEST_FILE}" <<EOF
include("\$(PORT_DIR)/boards/manifest.py")
freeze("${STAGE_DIR}")
EOF

echo "[PinhOS ESP32-S3] Frozen manifest ready: ${MANIFEST_FILE}"

# 5. Build ESP32_GENERIC_S3 with frozen PinhOS core
make -C "${MPY_DIR}/ports/esp32" BOARD="${BOARD}" submodules
# Guard against newer espressif__esp_tinyusb managed component missing CFG_TUD_CDC_EP_BUFSIZE
TUSB_DESC="${MPY_DIR}/ports/esp32/managed_components/espressif__esp_tinyusb/usb_descriptors.c"
if [ -f "${TUSB_DESC}" ] && ! grep -q '#ifndef CFG_TUD_CDC_EP_BUFSIZE' "${TUSB_DESC}"; then
    sed -i '1i #ifndef CFG_TUD_CDC_EP_BUFSIZE\n#define CFG_TUD_CDC_EP_BUFSIZE 64\n#endif' "${TUSB_DESC}"
fi
make -C "${MPY_DIR}/ports/esp32" BOARD="${BOARD}" FROZEN_MANIFEST="${MANIFEST_FILE}" -j"$(nproc)"

OUT_DIR="${MPY_DIR}/ports/esp32/build-${BOARD}"
OS_VER="$(python3 -c "import json; print(json.load(open('${REPO_ROOT}/version.json')).get('version', 'latest'))" 2>/dev/null || echo "latest")"
cp -f "${OUT_DIR}/firmware.bin" "${DIST_DIR}/pinhos-esp32s3-${OS_VER}.bin"
if [ -f "${OUT_DIR}/micropython.bin" ]; then
    cp -f "${OUT_DIR}/micropython.bin" "${DIST_DIR}/pinhos-esp32s3-${OS_VER}-app.bin"
fi
ls -lh "${DIST_DIR}/pinhos-esp32s3-${OS_VER}"*.bin
echo "[PinhOS ESP32-S3] SUCCESS: ${DIST_DIR}/pinhos-esp32s3-${OS_VER}.bin"
