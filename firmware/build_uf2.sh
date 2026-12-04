#!/usr/bin/env bash
# PinhOS Custom RP2350 PicoCalc MicroPython UF2 Builder
# Runs inside WSL2 (Ubuntu-22.04) or any Linux environment with arm-none-eabi-gcc & cmake.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
DIST_DIR="${SCRIPT_DIR}/dist"
FROZEN_DIR="${SCRIPT_DIR}/frozen"
BUILD_ROOT="${PINHOS_UF2_CACHE:-/tmp/pinhos-uf2-build}"
MPY_TAG="${MPY_TAG:-v1.25.0}"
BOARD="RPI_PICO2_W"

mkdir -p "${BUILD_ROOT}" "${DIST_DIR}"

echo "[PinhOS UF2] Build cache : ${BUILD_ROOT}"
echo "[PinhOS UF2] Target board: ${BOARD} (MicroPython ${MPY_TAG})"

# 1. Clone MicroPython (shallow) if not already cached
if [ ! -d "${BUILD_ROOT}/micropython/.git" ]; then
    echo "[PinhOS UF2] Cloning micropython (${MPY_TAG})..."
    git clone --depth 1 --branch "${MPY_TAG}" https://github.com/micropython/micropython.git "${BUILD_ROOT}/micropython"
fi

# 2. Clone PicoCalc MicroPython C drivers if not already cached
if [ ! -d "${BUILD_ROOT}/PicoCalc-micropython-driver/.git" ]; then
    echo "[PinhOS UF2] Cloning zenodante/PicoCalc-micropython-driver..."
    git clone --depth 1 https://github.com/zenodante/PicoCalc-micropython-driver.git "${BUILD_ROOT}/PicoCalc-micropython-driver"
fi

# 3. Build mpy-cross
echo "[PinhOS UF2] Building mpy-cross..."
make -C "${BUILD_ROOT}/micropython/mpy-cross" -j"$(nproc)"

# 4. Initialize RP2 submodules (pico-sdk, cyw43-driver, lwip, mbedtls, tinyusb, etc.)
echo "[PinhOS UF2] Initializing RP2 submodules..."
make -C "${BUILD_ROOT}/micropython/ports/rp2" BOARD="${BOARD}" submodules

# 5. Stage PicoCalc Python helper modules + PinhOS frozen boot router & core OS packages into ports/rp2/modules/
RP2_MODS="${BUILD_ROOT}/micropython/ports/rp2/modules"
echo "[PinhOS UF2] Staging PicoCalc & PinhOS frozen core modules into ${RP2_MODS}..."
rm -rf "${RP2_MODS}/boards" "${RP2_MODS}/core" "${RP2_MODS}/ui" "${RP2_MODS}/net" "${RP2_MODS}/web"
rm -f "${RP2_MODS}/_pinhos_main.py" "${RP2_MODS}/pinhos_boot.py" "${RP2_MODS}/pinhos_installer.py"
if [ -d "${BUILD_ROOT}/PicoCalc-micropython-driver/pico_files/modules" ]; then
    cp -f "${BUILD_ROOT}/PicoCalc-micropython-driver/pico_files/modules/"*.py "${RP2_MODS}/"
fi
cp -f "${FROZEN_DIR}/_boot.py" "${RP2_MODS}/_boot.py"
cp -f "${FROZEN_DIR}/pinhos_boot.py" "${RP2_MODS}/pinhos_boot.py"
cp -f "${FROZEN_DIR}/pinhos_installer.py" "${RP2_MODS}/pinhos_installer.py"

# Freeze PinhOS Core OS modules into QSPI XIP Flash (~150-200 KB SRAM reclaimed; Refs #72, #96, #114)
FROZEN_COMMON="${SCRIPT_DIR}/frozen_common.txt"
if [ ! -f "${FROZEN_COMMON}" ]; then
    echo "[ERROR] Missing shared frozen manifest: ${FROZEN_COMMON}"
    exit 1
fi
cp -f "${REPO_ROOT}/main.py" "${RP2_MODS}/_pinhos_main.py"
while IFS= read -r rel || [ -n "${rel}" ]; do
    rel="${rel%$'\r'}"
    case "${rel}" in
        ""|\#*) continue ;;
    esac
    if [ ! -f "${REPO_ROOT}/${rel}" ]; then
        echo "[ERROR] Frozen module listed in frozen_common.txt not found: ${rel}"
        exit 1
    fi
    mkdir -p "${RP2_MODS}/$(dirname "${rel}")"
    cp -f "${REPO_ROOT}/${rel}" "${RP2_MODS}/${rel}"
done < "${FROZEN_COMMON}"
# Stage RP2350 PicoCalc board-specific drivers (never shared with other MCU/Linux targets)
for drv in boards/picocalc.py boards/_audio_viper.py boards/generic_spi.py; do
    mkdir -p "${RP2_MODS}/$(dirname "${drv}")"
    cp -f "${REPO_ROOT}/${drv}" "${RP2_MODS}/${drv}"
done
echo "[PinhOS UF2] Frozen core staged from frozen_common.txt + RP2350 drivers + pinhos_boot + pinhos_installer"

# 5b. Hook ports/rp2/main.c so pinhos_boot.py runs AFTER mp_usbd_init() with Ctrl-C active
RP2_MAIN_C="${BUILD_ROOT}/micropython/ports/rp2/main.c"
if ! grep -q 'pinhos_boot.py' "${RP2_MAIN_C}"; then
    python3 -c "
p = '${RP2_MAIN_C}'
txt = open(p).read()
old = 'ret = pyexec_file_if_exists(\"main.py\");'
new = 'ret = pyexec_frozen_module(\"pinhos_boot.py\", false);'
assert old in txt, 'Expected main.py hook in ports/rp2/main.c'
open(p, 'w').write(txt.replace(old, new, 1))
"
fi

# 5c. Patch extmod/btstack/modbluetooth_btstack.c to register SM event handler & confirm Just-Works pairing
BTSTACK_C="${BUILD_ROOT}/micropython/extmod/btstack/modbluetooth_btstack.c"
if ! grep -q 'sm_just_works_confirm' "${BTSTACK_C}"; then
    python3 -c "
p = '${BTSTACK_C}'
txt = open(p).read()
# 1. Add sm_event_callback_registration right before hci_event_callback_registration
old_reg = 'static btstack_packet_callback_registration_t hci_event_callback_registration = {'
new_reg = 'static btstack_packet_callback_registration_t sm_event_callback_registration;\n' + old_reg
assert old_reg in txt, 'Expected hci_event_callback_registration'
txt = txt.replace(old_reg, new_reg, 1)

# 2. Register sm_add_event_handler right after hci_add_event_handler
old_add = 'hci_add_event_handler(&hci_event_callback_registration);'
new_add = old_add + '\n    sm_event_callback_registration.callback = &btstack_packet_handler_generic;\n    sm_add_event_handler(&sm_event_callback_registration);'
assert old_add in txt, 'Expected hci_add_event_handler'
txt = txt.replace(old_add, new_add, 1)

# 3. Auto-confirm Just-Works & Numeric Comparison SM requests for BLE HID keyboards
old_sm = '} else if (event_type == SM_EVENT_AUTHORIZATION_RESULT ||'
new_sm = '''} else if (event_type == SM_EVENT_JUST_WORKS_REQUEST) {
        #if MICROPY_PY_BLUETOOTH_ENABLE_PAIRING_BONDING
        sm_just_works_confirm(sm_event_just_works_request_get_handle(packet));
        #endif
    } else if (event_type == SM_EVENT_NUMERIC_COMPARISON_REQUEST) {
        #if MICROPY_PY_BLUETOOTH_ENABLE_PAIRING_BONDING
        sm_numeric_comparison_confirm(sm_event_numeric_comparison_request_get_handle(packet));
        #endif
    } else if (event_type == SM_EVENT_AUTHORIZATION_RESULT ||'''
assert old_sm in txt, 'Expected SM_EVENT_AUTHORIZATION_RESULT'
txt = txt.replace(old_sm, new_sm, 1)
open(p, 'w').write(txt)
print('[PinhOS UF2] Patched BTstack SM Just-Works pairing handler.')
"
fi

# 6. Locate PicoCalc User C Module cmake files
DRIVER_ROOT="${BUILD_ROOT}/PicoCalc-micropython-driver"
USER_C_MODS=""
for mod_name in picocalcdisplay vtterminal; do
    if [ -f "${DRIVER_ROOT}/${mod_name}/micropython.cmake" ]; then
        if [ -n "${USER_C_MODS}" ]; then
            USER_C_MODS="${USER_C_MODS};${DRIVER_ROOT}/${mod_name}/micropython.cmake"
        else
            USER_C_MODS="${DRIVER_ROOT}/${mod_name}/micropython.cmake"
        fi
    fi
done

if [ -z "${USER_C_MODS}" ]; then
    echo "[ERROR] Could not locate picocalcdisplay/micropython.cmake under ${DRIVER_ROOT}"
    ls -la "${DRIVER_ROOT}"
    exit 1
fi
echo "[PinhOS UF2] USER_C_MODULES=${USER_C_MODS}"

# 7. Configure and compile with CMake + Ninja
# Bump RP2350 hardware alarm pool slots so TwoStageWatchdog runs in timer mode (Refs #72)
# Inject via mpconfigboard.cmake instead of -DCMAKE_C_FLAGS so Pico SDK -mcpu=cortex-m33 flags stay intact.
ALARM_POOL_SLOTS="${PICO_ALARM_POOL_MAX_TIMERS:-32}"
BOARD_CMAKE="${BUILD_ROOT}/micropython/ports/rp2/boards/${BOARD}/mpconfigboard.cmake"
if ! grep -q 'PICO_TIME_DEFAULT_ALARM_POOL_MAX_TIMERS' "${BOARD_CMAKE}"; then
    printf '\nadd_compile_definitions(PICO_TIME_DEFAULT_ALARM_POOL_MAX_TIMERS=%s)\n' "${ALARM_POOL_SLOTS}" >> "${BOARD_CMAKE}"
fi
# Enable BTstack SMP pairing & bonding in mpconfigboard.h so QSTR gen + C compiler both see it
BOARD_H="${BUILD_ROOT}/micropython/ports/rp2/boards/${BOARD}/mpconfigboard.h"
sed -i '/MICROPY_PY_BLUETOOTH_ENABLE_PAIRING_BONDING/d' "${BOARD_CMAKE}"
if ! grep -q 'MICROPY_PY_BLUETOOTH_ENABLE_PAIRING_BONDING' "${BOARD_H}"; then
    printf '\n#define MICROPY_PY_BLUETOOTH_ENABLE_PAIRING_BONDING (1)\n' >> "${BOARD_H}"
fi

BUILD_DIR="${BUILD_ROOT}/micropython/ports/rp2/build-${BOARD}-pinhos"
rm -rf "${BUILD_DIR}"
mkdir -p "${BUILD_DIR}"

cmake -S "${BUILD_ROOT}/micropython/ports/rp2" -B "${BUILD_DIR}" -G Ninja \
    -DMICROPY_BOARD="${BOARD}" \
    -DUSER_C_MODULES="${USER_C_MODS}"

cmake --build "${BUILD_DIR}" -j"$(nproc)"

# 8. Export final UF2
UF2_OUT="${BUILD_DIR}/firmware.uf2"
if [ ! -f "${UF2_OUT}" ]; then
    echo "[ERROR] Expected ${UF2_OUT} not found!"
    ls -la "${BUILD_DIR}"
    exit 1
fi

UF2_VER="$(grep -m1 '^UF2_VERSION' "${FROZEN_DIR}/pinhos_boot.py" | cut -d'"' -f2)"
cp -f "${UF2_OUT}" "${DIST_DIR}/pinhos-picocalc-pico2w.uf2"
if [ -n "${UF2_VER}" ]; then
    cp -f "${UF2_OUT}" "${DIST_DIR}/pinhos-picocalc-pico2w-${UF2_VER}.uf2"
    ls -lh "${DIST_DIR}/pinhos-picocalc-pico2w-${UF2_VER}.uf2"
fi
ls -lh "${DIST_DIR}/pinhos-picocalc-pico2w.uf2"
echo "[PinhOS UF2] SUCCESS: ${DIST_DIR}/pinhos-picocalc-pico2w-${UF2_VER:-latest}.uf2"
