#!/usr/bin/env bash
# PinhOS — ClockworkPi uConsole (RPi CM5) Single Flashable Debian ARM64 Image Builder
# Usage:
#   sudo ./firmware/build_uconsole_img.sh --base-img /path/to/uconsole-cm5-lite.img[.xz]
#   ./firmware/build_uconsole_img.sh --dry-run
#
# Strictly Linux/CM5 packaging (zero effect on firmware/build_uf2.sh or firmware/build_esp32s3.sh).
# Follows Linux FHS: /opt/pinhos, /usr/local/bin, /usr/local/share/pinhos, /etc/pinhos,
# /var/lib/pinhos, /var/log/pinhos, /run/pinhos, /home/<user>.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

BASE_IMG="${BASE_IMG:-}"
OUT_DIR="${OUT_DIR:-${SCRIPT_DIR}/dist}"
PINHOS_USER="${PINHOS_USER:-pinhos}"
GROW_MB="${GROW_MB:-2048}"
VERSION="${VERSION:-$(python3 -c 'import json; print(json.load(open("'"${REPO_ROOT}"'/version.json"))["version"])' 2>/dev/null || echo "1.1.0")}"
DRY_RUN="0"

while [ $# -gt 0 ]; do
    case "$1" in
        --base-img) BASE_IMG="$2"; shift 2 ;;
        --out-dir)  OUT_DIR="$2"; shift 2 ;;
        --user)     PINHOS_USER="$2"; shift 2 ;;
        --version)  VERSION="$2"; shift 2 ;;
        --grow-mb)  GROW_MB="$2"; shift 2 ;;
        --dry-run)  DRY_RUN="1"; shift ;;
        *) echo "Unknown argument: $1" >&2; exit 1 ;;
    esac
done

OUT_IMG="${OUT_DIR}/pinhos-uconsole-cm5-${VERSION}.img"
OUT_XZ="${OUT_IMG}.xz"
OUT_SHA="${OUT_XZ}.sha256"

if [ "${DRY_RUN}" = "1" ]; then
    echo "[PinhOS CM5 Image Builder] DRY-RUN"
    echo "  repo_root : ${REPO_ROOT}"
    echo "  version   : ${VERSION}"
    echo "  user      : ${PINHOS_USER}"
    echo "  output    : ${OUT_XZ}"
    echo "  checksum  : ${OUT_SHA}"
    echo "  fhs_paths : /opt/pinhos /usr/local/bin /usr/local/share/pinhos /etc/pinhos /var/lib/pinhos /var/log/pinhos /run/pinhos /home/${PINHOS_USER}"
    exit 0
fi

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: Image builder requires root (losetup + chroot). Re-run with sudo." >&2
    exit 1
fi

if [ -z "${BASE_IMG}" ] || [ ! -f "${BASE_IMG}" ]; then
    echo "ERROR: --base-img <uconsole-cm5-debian-lite.img[.xz]> is required." >&2
    exit 1
fi

for tool in losetup mount umount chroot xz sha256sum qemu-aarch64-static truncate parted e2fsck resize2fs; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
        echo "ERROR: Missing host build tool '${tool}'." >&2
        echo "Install on Debian/Ubuntu/WSL2: sudo apt install -y qemu-user-static xz-utils util-linux parted e2fsprogs" >&2
        exit 1
    fi
done

mkdir -p "${OUT_DIR}"
WORK_MNT="$(mktemp -d /tmp/pinhos-cm5-mnt.XXXXXX)"
LOOP_DEV=""

cleanup() {
    set +e
    for mp in "${WORK_MNT}/boot/firmware" "${WORK_MNT}/dev/pts" "${WORK_MNT}/dev" "${WORK_MNT}/proc" "${WORK_MNT}/sys"; do
        mountpoint -q "${mp}" 2>/dev/null && umount -lf "${mp}" 2>/dev/null
    done
    mountpoint -q "${WORK_MNT}" 2>/dev/null && umount -lf "${WORK_MNT}" 2>/dev/null
    if [ -n "${LOOP_DEV}" ]; then
        losetup -d "${LOOP_DEV}" 2>/dev/null || true
    fi
    rm -rf "${WORK_MNT}"
}
trap cleanup EXIT INT TERM

echo "[1/6] Preparing working image from ${BASE_IMG}..."
if [[ "${BASE_IMG}" == *.xz ]]; then
    xz -dc "${BASE_IMG}" > "${OUT_IMG}"
else
    cp "${BASE_IMG}" "${OUT_IMG}"
fi

echo "[2/6] Growing rootfs image (+${GROW_MB}M), attaching loop device (/dev/loop*), and resizing ext4..."
if [ "${GROW_MB}" -gt 0 ]; then
    truncate -s "+${GROW_MB}M" "${OUT_IMG}"
    parted -s "${OUT_IMG}" resizepart 2 100%
fi
LOOP_DEV="$(losetup -fP --show "${OUT_IMG}")"
if [ "${GROW_MB}" -gt 0 ]; then
    if e2fsck -f -p "${LOOP_DEV}p2" >/dev/null 2>&1 && resize2fs "${LOOP_DEV}p2"; then
        echo "  Resized ext4 offline via host e2fsprogs."
    else
        echo "  Host e2fsprogs too old for Debian 13 ext4 features (FEATURE_C12); resizing offline via image's e2fsprogs..."
        E2FS_TMP="$(mktemp -d /tmp/pinhos-e2fs.XXXXXX)"
        mount -o ro "${LOOP_DEV}p2" "${WORK_MNT}"
        mkdir -p "${E2FS_TMP}/sbin" "${E2FS_TMP}/lib/aarch64-linux-gnu" "${E2FS_TMP}/usr/lib/aarch64-linux-gnu"
        cp -a "${WORK_MNT}/sbin/e2fsck" "${WORK_MNT}/sbin/resize2fs" "${E2FS_TMP}/sbin/"
        cp -a "${WORK_MNT}/lib/ld-linux-aarch64.so.1" "${E2FS_TMP}/lib/" 2>/dev/null || true
        for ldir in "${WORK_MNT}/lib/aarch64-linux-gnu" "${WORK_MNT}/usr/lib/aarch64-linux-gnu"; do
            if [ -d "${ldir}" ]; then
                for pat in "ld-linux-aarch64.so*" "libext2fs.so*" "libe2p.so*" "libcom_err.so*" "libblkid.so*" "libuuid.so*" "libc.so*" "libpthread.so*"; do
                    cp -a ${ldir}/${pat} "${E2FS_TMP}/usr/lib/aarch64-linux-gnu/" 2>/dev/null || true
                    cp -a ${ldir}/${pat} "${E2FS_TMP}/lib/aarch64-linux-gnu/" 2>/dev/null || true
                done
            fi
        done
        umount "${WORK_MNT}"
        qemu-aarch64-static -L "${E2FS_TMP}" "${E2FS_TMP}/sbin/e2fsck" -f -p "${LOOP_DEV}p2" || true
        qemu-aarch64-static -L "${E2FS_TMP}" "${E2FS_TMP}/sbin/resize2fs" "${LOOP_DEV}p2"
        rm -rf "${E2FS_TMP}"
    fi
fi
mount "${LOOP_DEV}p2" "${WORK_MNT}"
if [ -b "${LOOP_DEV}p1" ]; then
    mkdir -p "${WORK_MNT}/boot/firmware"
    mount "${LOOP_DEV}p1" "${WORK_MNT}/boot/firmware"
fi

mount --bind /dev "${WORK_MNT}/dev"
mount --bind /dev/pts "${WORK_MNT}/dev/pts"
mount -t proc /proc "${WORK_MNT}/proc"
mount -t sysfs /sys "${WORK_MNT}/sys"
cp "$(command -v qemu-aarch64-static)" "${WORK_MNT}/usr/bin/qemu-aarch64-static"

echo "[3/6] Populating Linux FHS directories (/opt, /usr/local, /etc, /var)..."
mkdir -p \
    "${WORK_MNT}/opt/pinhos" \
    "${WORK_MNT}/usr/local/bin" \
    "${WORK_MNT}/usr/local/share/pinhos" \
    "${WORK_MNT}/etc/pinhos" \
    "${WORK_MNT}/etc/logrotate.d" \
    "${WORK_MNT}/etc/systemd/system" \
    "${WORK_MNT}/var/lib/pinhos/ota/staging" \
    "${WORK_MNT}/var/lib/pinhos/state" \
    "${WORK_MNT}/var/log/pinhos"

# Copy managed PinhOS payload into /opt/pinhos (exclude .git, firmware/dist, __pycache__)
tar -C "${REPO_ROOT}" \
    --exclude='.git' \
    --exclude='.mpy_build' \
    --exclude='firmware/dist' \
    --exclude='__pycache__' \
    --exclude='docs/portal-preview' \
    -cf - . | tar -C "${WORK_MNT}/opt/pinhos" -xf -

# Read-only shared defaults in /usr/local/share/pinhos
cp -r "${REPO_ROOT}/themes" "${WORK_MNT}/usr/local/share/pinhos/"
cp "${REPO_ROOT}/version.json" "${WORK_MNT}/usr/local/share/pinhos/version.json"

# System configs & systemd units in /etc
cp "${REPO_ROOT}/linux/etc/pinhos.conf" "${WORK_MNT}/etc/pinhos/pinhos.conf"
cp "${REPO_ROOT}/linux/etc/ota.conf" "${WORK_MNT}/etc/pinhos/ota.conf"
mkdir -p "${WORK_MNT}/etc/chromium/policies/managed"
cp "${REPO_ROOT}/linux/etc/chromium-pinhos-policy.json" "${WORK_MNT}/etc/chromium/policies/managed/pinhos_theme.json"
cp "${REPO_ROOT}/linux/systemd/pinhos.logrotate" "${WORK_MNT}/etc/logrotate.d/pinhos"
cp "${REPO_ROOT}/linux/systemd/pinhos-firstboot.service" "${WORK_MNT}/etc/systemd/system/"
cp "${REPO_ROOT}/linux/systemd/pinhos-uconsole-modern.service" "${WORK_MNT}/etc/systemd/system/"
cp "${REPO_ROOT}/linux/systemd/pinhos-uconsole.service" "${WORK_MNT}/etc/systemd/system/"
cp "${REPO_ROOT}/linux/systemd/pinhos-uconsole-fallback.service" "${WORK_MNT}/etc/systemd/system/"
cp "${REPO_ROOT}/linux/systemd/pinhos-plymouth-init.service" "${WORK_MNT}/etc/systemd/system/"
cp "${REPO_ROOT}/linux/systemd/pinhos-uconsole-kbd-fw.service" "${WORK_MNT}/etc/systemd/system/"
chmod 0644 "${WORK_MNT}"/etc/systemd/system/pinhos-*.service
# Install PinhOS Plymouth boot splash theme (Issue #134)
mkdir -p "${WORK_MNT}/usr/share/plymouth/themes/pinhos"
cp -r "${REPO_ROOT}/linux/plymouth/pinhos/." "${WORK_MNT}/usr/share/plymouth/themes/pinhos/"
chmod 0644 "${WORK_MNT}"/usr/share/plymouth/themes/pinhos/*

# Install logind power-key override so short-press sleeps screen & hold opens Power Dialog
mkdir -p "${WORK_MNT}/etc/systemd/logind.conf.d"
cp "${REPO_ROOT}/linux/etc/logind-pinhos.conf" "${WORK_MNT}/etc/systemd/logind.conf.d/pinhos-power.conf"
chmod 0644 "${WORK_MNT}/etc/systemd/logind.conf.d/pinhos-power.conf"

# Disable USB autosuspend on uConsole STM32F103 keyboard/trackball (1eaf:0024)
mkdir -p "${WORK_MNT}/etc/udev/rules.d"
cp "${REPO_ROOT}/linux/etc/99-uconsole-kbd-no-autosuspend.rules" "${WORK_MNT}/etc/udev/rules.d/99-uconsole-kbd-no-autosuspend.rules"
chmod 0644 "${WORK_MNT}/etc/udev/rules.d/99-uconsole-kbd-no-autosuspend.rules"

# Thin CLI wrappers in /usr/local/bin
cat > "${WORK_MNT}/usr/local/bin/pinhos-ota" <<'EOF'
#!/usr/bin/env bash
exec python3 /opt/pinhos/scripts/pinhos_ota.py "$@"
EOF
cat > "${WORK_MNT}/usr/local/bin/pinhos-firstboot" <<'EOF'
#!/usr/bin/env bash
exec python3 /opt/pinhos/linux/firstboot/wizard.py "$@"
EOF
cat > "${WORK_MNT}/usr/local/bin/pinhos-modern" <<'EOF'
#!/usr/bin/env bash
exec /opt/pinhos/scripts/run_uconsole_modern.sh "$@"
EOF
cat > "${WORK_MNT}/usr/local/bin/pinhos-mode" <<'EOF'
#!/usr/bin/env bash
exec /opt/pinhos/scripts/switch_ui_mode.sh "$@"
EOF
chmod 0755 \
    "${WORK_MNT}/usr/local/bin/pinhos-ota" \
    "${WORK_MNT}/usr/local/bin/pinhos-firstboot" \
    "${WORK_MNT}/usr/local/bin/pinhos-modern" \
    "${WORK_MNT}/usr/local/bin/pinhos-mode" \
    "${WORK_MNT}"/opt/pinhos/scripts/*.sh \
    "${WORK_MNT}"/opt/pinhos/scripts/*.py \
    "${WORK_MNT}/opt/pinhos/linux/labwc/autostart"

# Pre-cache official ClockworkPi uConsole STM32 keyboard firmware for offline first-boot flash
mkdir -p "${WORK_MNT}/opt/pinhos/firmware"
curl -fsSL --connect-timeout 15 --max-time 45 \
    -o "${WORK_MNT}/opt/pinhos/firmware/uconsole_keyboard_flash.tar.gz" \
    "https://github.com/clockworkpi/uConsole/raw/master/Bin/uconsole_keyboard_flash.tar.gz" 2>/dev/null || true

# Create first-boot & native Plymouth initramfs pending markers
date -u +"%Y-%m-%dT%H:%M:%SZ" > "${WORK_MNT}/var/lib/pinhos/state/firstboot.pending"
date -u +"%Y-%m-%dT%H:%M:%SZ" > "${WORK_MNT}/var/lib/pinhos/state/plymouth-init.pending"

echo "[4/6] Running ARM64 chroot provisioning (kernel pin + apt packages + systemd)..."
chroot "${WORK_MNT}" /bin/bash -euo pipefail -s "${PINHOS_USER}" <<'CHROOT_EOF'
PINHOS_USER="$1"
export DEBIAN_FRONTEND=noninteractive

# Pin custom CM5 kernel/firmware packages so apt never overwrites DSI/AXP228/audio drivers
apt-mark hold clockworkpi-cm5-kernel linux-image-rpi-2712 linux-headers-rpi-2712 2>/dev/null || true

# Skip update-initramfs inside qemu-aarch64-static chroot (avoids fc-cache/zstd QEMU segfaults);
# pinhos-plymouth-init.service runs plymouth-set-default-theme -R pinhos natively on first ARM64 boot.
if [ -f /etc/initramfs-tools/update-initramfs.conf ]; then
    sed -i 's/^update_initramfs=.*/update_initramfs=no/' /etc/initramfs-tools/update-initramfs.conf
fi

apt-get update
apt-get install --no-install-recommends -y \
    labwc wlr-randr grim plymouth plymouth-themes python3-gi python3-serial gir1.2-webkit2-4.1 foot micropython alsa-utils pipewire pipewire-audio wireplumber dfu-util git curl python3 logrotate
apt-get install --no-install-recommends -y gir1.2-gtklayershell-0.1 2>/dev/null || true
apt-get install --no-install-recommends -y xwayland qt6-wayland qtwayland5 2>/dev/null || true
apt-get install --no-install-recommends -y chromium mpv yt-dlp 2>/dev/null || apt-get install --no-install-recommends -y chromium-browser mpv 2>/dev/null || true
apt-get clean
rm -rf /var/lib/apt/lists/*

if [ -f /etc/initramfs-tools/update-initramfs.conf ]; then
    sed -i 's/^update_initramfs=.*/update_initramfs=yes/' /etc/initramfs-tools/update-initramfs.conf
fi

# Ensure unprivileged PinhOS user exists with random password (unless PINHOS_DEFAULT_PASS explicitly provided)
if ! id "${PINHOS_USER}" >/dev/null 2>&1; then
    useradd -m -s /bin/bash -G sudo,video,input,audio,render "${PINHOS_USER}"
else
    usermod -aG sudo,video,input,audio,render "${PINHOS_USER}"
fi
if [ -n "${PINHOS_DEFAULT_PASS:-}" ]; then
    echo "${PINHOS_USER}:${PINHOS_DEFAULT_PASS}" | chpasswd
else
    RAND_PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
    echo "${PINHOS_USER}:${RAND_PW}" | chpasswd
    passwd -l "${PINHOS_USER}" >/dev/null 2>&1 || true
    echo "[SECURITY] ${PINHOS_USER} password locked; configure credentials via first-boot wizard."
fi

# Scoped passwordless sudo for read-only OTA status/check & guarded security updates
mkdir -p /etc/sudoers.d
cat > /etc/sudoers.d/pinhos-ota <<SUDO_EOF
${PINHOS_USER} ALL=(root) NOPASSWD: /usr/local/bin/pinhos-ota status, /usr/local/bin/pinhos-ota check, /usr/local/bin/pinhos-ota apt-check
SUDO_EOF
chmod 0440 /etc/sudoers.d/pinhos-ota

# Ownership: root:root for system/OTA paths; unprivileged user for home, session, & firstboot state
chown -R root:root /opt/pinhos /usr/local/share/pinhos /etc/pinhos /var/lib/pinhos /var/log/pinhos
chown -R "${PINHOS_USER}:${PINHOS_USER}" /var/lib/pinhos/state
mkdir -p "/home/${PINHOS_USER}/.config/pinhos" "/home/${PINHOS_USER}/.local/share/pinhos"
chown -R "${PINHOS_USER}:${PINHOS_USER}" "/home/${PINHOS_USER}/.config" "/home/${PINHOS_USER}/.local"

# Disable/mask stock RPi OS first-boot prompts & tty1 getty so PinhOS MODERN owns tty1 cleanly
systemctl disable userconfig.service 2>/dev/null || true
systemctl mask userconfig.service 2>/dev/null || true
systemctl mask rpi-first-boot-wizard.service 2>/dev/null || true
rm -f /boot/firmware/firstrun.sh /etc/systemd/system/multi-user.target.wants/userconfig.service 2>/dev/null || true
systemctl disable getty@tty1.service 2>/dev/null || true
systemctl enable getty@tty2.service 2>/dev/null || true

# Boot straight into MODERN desktop (graphical Obsidian Amber First-Boot Wizard reads firstboot.pending)
systemctl disable pinhos-firstboot.service 2>/dev/null || true
systemctl enable pinhos-uconsole-modern.service
systemctl enable pinhos-plymouth-init.service
systemctl enable pinhos-uconsole-kbd-fw.service

# Set default PinhOS Plymouth theme (initramfs rebuilt natively on first ARM64 boot by pinhos-plymouth-init.service)
if command -v plymouth-set-default-theme >/dev/null 2>&1; then
    plymouth-set-default-theme pinhos || true
fi
for CMDLINE in /boot/firmware/cmdline.txt /boot/cmdline.txt; do
    if [ -f "${CMDLINE}" ]; then
        python3 - "${CMDLINE}" <<'PYEOF'
import sys
p = sys.argv[1]
tokens = open(p, "r", encoding="utf-8").read().strip().split()
desired = [
    "quiet",
    "splash",
    "loglevel=3",
    "rd.systemd.show_status=auto",
    "vt.global_cursor_default=0",
    "logo.nologo",
    "plymouth.ignore-serial-consoles",
    "cfg80211.ieee80211_regdom=US",
]
for tok in desired:
    key = tok.split("=", 1)[0]
    if not any(t == tok or t.startswith(key + "=") for t in tokens):
        tokens.append(tok)
open(p, "w", encoding="utf-8").write(" ".join(tokens) + "\n")
PYEOF
    fi
done
CHROOT_EOF

rm -f "${WORK_MNT}/usr/bin/qemu-aarch64-static"

echo "[5/6] Unmounting image and shrinking (if pishrink.sh is available)..."
cleanup
trap - EXIT INT TERM

if command -v pishrink.sh >/dev/null 2>&1; then
    pishrink.sh -s "${OUT_IMG}" || true
fi

echo "[6/6] Compressing to ${OUT_XZ} and generating SHA-256 checksum..."
xz -T0 -6 -f "${OUT_IMG}"
(cd "${OUT_DIR}" && sha256sum "$(basename "${OUT_XZ}")" > "$(basename "${OUT_SHA}")")
echo "[OK] Built ${OUT_XZ} ($(cat "${OUT_SHA}"))"
