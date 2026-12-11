# PinhOS on ClockworkPi uConsole (Raspberry Pi CM5)

PinhOS v1.1.0 adds first-class support for the **ClockworkPi uConsole (Raspberry Pi Compute Module 5)** running lightweight Linux (Raspberry Pi OS Lite / Debian Bookworm/Trixie) with the **MicroPython `unix` port**, without modifying or forking any core PinhOS subsystems (`core/`, `ui/`, `net/`, `web/`, `SandboxRunner`, or `APP_META` applets).

---

## Architecture Overview

All Linux/CM5-specific code is strictly encapsulated inside the `boards/` HAL:

| Module | Responsibility |
| :--- | :--- |
| `boards/uconsole.py` | `UConsoleBoard(BoardBase)`: display geometry (`1280x720` physical, integer scaling), `sysfs` AXP228 battery / CM5 thermal / CPU freq / backlight, storage root mapping, ALSA beep, 4-bit indexed BMP screenshots |
| `boards/_uconsole_display.py` | Direct `/dev/fb0` `mmap` blitting (`RGB565` 16bpp & `XRGB8888` 32bpp with fast row-scaled blitting), optional `ctypes` SDL2 windowed dev preview, pure-Python `GS4SoftwareCanvas` fallback |
| `boards/_uconsole_input.py` | Non-blocking Linux `evdev` (`/dev/input/event*`) keyboard & optical trackball (`EV_KEY` + `EV_REL` accumulation/deadzone + pointer tracking), plus `stdin`/`termios` ANSI escape-sequence fallback for SSH/CI |
| `scripts/run_uconsole.sh` | Launcher script locating `micropython`, configuring `MICROPYPATH` & `PINHOS_ROOT`, optionally switching TTY, and starting `main.py --board uconsole` |
| `linux/modern_shell/` & `linux/labwc/` | Frameless `WebKitGTK` + `labwc` Wayland shell for `MODERN` mode (strictly isolated from MCU firmware builds) |

---

## Base OS Image Strategy: CM4 Wiki Reference vs. CM5 Overlay Setup

Upstream Raspberry Pi OS and generic Debian ISOs do **not** ship ClockworkPi's uConsole MIPI-DSI panel driver, AXP228 PMIC overlays, or audio routing out of the box. Choose one of the two paths below when preparing your uConsole CM5 microSD/eMMC:

### Recommended Fast Path: Layer PinhOS on a Proven CM5 Community Image
1. **Start from a CM5-compatible Debian image** — such as Rex's community Debian Bookworm or Trixie builds that include the `ak-rex` kernel and device-tree overlay packages for the uConsole CM5 — rather than a stock Raspberry Pi OS / Debian ISO.
2. **Pin kernel & firmware packages before upgrading** so `apt upgrade` never overwrites the custom MIPI-DSI display, AXP228 PMIC, or audio overlays:
   ```bash
   sudo apt-mark hold clockworkpi-cm5-kernel linux-image-rpi-2712 linux-headers-rpi-2712 2>/dev/null || true
   ```
3. **Layer PinhOS cleanly on top without rebuilding `.img` files:**
   - **`MODERN` mode:** `labwc` (Wayland stacking compositor) + frameless Python `WebKitGTK` (`linux/modern_shell/host.py`).
   - **`GUI` / `TUI` modes:** MicroPython `unix` port rendering directly to `/dev/fb0` via `boards/uconsole.py`.
   - Because PinhOS runs entirely in user-space on top of the base OS, every PinhOS release can be updated via `git pull` / OTA without regenerating a full disk image.

### Reference Path: Custom Full-Image / Rootfs Packaging (Future Turnkey Appliance)
- ClockworkPi's official image-building guide — [How uConsole CM4 OS image is made](https://github.com/clockworkpi/uConsole/wiki/How-uConsole-CM4-OS-image-made) — is a valuable architectural blueprint showing how kernel patches, `/boot/firmware` device-tree overlays, and rootfs provisioning scripts are assembled.
- **Important CM4 vs. CM5 Caveat:** That wiki specifically targets the **Raspberry Pi CM4** and **cannot be flashed directly onto a CM5** without CM5-specific kernel, EEPROM, and DSI panel support.
- Treat the CM4 wiki workflow as the reference template if PinhOS later automates a turnkey/appliance `.img` builder for CM5 releases.

---

## 1. Prerequisites & Dependencies

On Raspberry Pi OS Lite (64-bit) for CM5:

```bash
sudo apt update
sudo apt install -y micropython alsa-utils git
```

Optional (for windowed desktop / WSL2 development preview when `/dev/fb0` is unavailable):

```bash
sudo apt install -y libsdl2-2.0-0
```

> If your distribution's `micropython` package is older or lacks `framebuf`, PinhOS automatically falls back to its built-in `GS4SoftwareCanvas` renderer. For best performance, build the MicroPython `unix` port with `MICROPY_PY_FRAMEBUF=1`.

---

## 2. Permissions (`video`, `input`, `audio` & `udev`)

Add your PinhOS user (e.g., `pi` or `uconsole`) to the required hardware groups so PinhOS runs cleanly without root:

```bash
sudo usermod -aG video,input,audio "$USER"
```

Log out and back in (or reboot) for group membership to take effect.

Verify device access:

```bash
ls -l /dev/fb0 /dev/input/event* /sys/class/backlight/*/brightness
```

Optional `udev` rule (`/etc/udev/rules.d/99-pinhos-uconsole.rules`) to allow non-root backlight brightness adjustments:

```udev
SUBSYSTEM=="backlight", ACTION=="add", RUN+="/bin/chgrp video /sys/class/backlight/%k/brightness", RUN+="/bin/chmod g+w /sys/class/backlight/%k/brightness"
```

Reload udev rules:

```bash
sudo udevadm control --reload-rules && sudo udevadm trigger
```

---

## 3. Configuration & Display Scaling

The uConsole IPS panel is `1280x720`. PinhOS supports clean integer scaling so 6x8 bitmap text and UI widgets remain crisp and readable on the 5" screen:

| `PINHOS_UCONSOLE_SCALE` | Logical Canvas | Scaling | Recommended Use |
| :--- | :--- | :--- | :--- |
| `2` *(default)* | `640x360` | `2x` integer | Best balance of crisp text and screen real estate on 5" IPS |
| `3` | `426x240` | `3x` integer | Larger, ultra-legible handheld UI |
| `1` | `1280x720` | `1x` native | Native pixel-for-pixel high-density mode |

Environment variables supported by `scripts/run_uconsole.sh` and `UConsoleBoard`:

- `PINHOS_BOARD=uconsole` — explicitly select the uConsole CM5 board HAL (also auto-detected on Linux when `/proc/device-tree/model` matches uConsole/CM5)
- `PINHOS_ROOT=~/.local/share/pinhos` — maps PinhOS storage root (`/sd/pinhos/...`) to a Linux directory (falls back to `/var/lib/pinhos`)
- `PINHOS_UCONSOLE_SCALE=2` — integer display scale factor (`1`, `2`, or `3`)
- `PINHOS_TTY=2` — optional virtual console number to switch to via `chvt` before launching
- `MICROPYTHON_BIN=/usr/local/bin/micropython` — override path to the MicroPython `unix` binary

---

## 4. Running PinhOS Manually

```bash
chmod +x scripts/run_uconsole.sh
./scripts/run_uconsole.sh
```

Or run directly with MicroPython:

```bash
PINHOS_ROOT="$HOME/.local/share/pinhos" micropython main.py --board uconsole
```

### Desktop Linux / WSL2 Dev Preview (SDL2)

When `/dev/fb0` is unavailable and `DISPLAY` or `WAYLAND_DISPLAY` is set, `UConsoleBoard` automatically falls back to `Sdl2WindowBackend` (if `libSDL2` is installed) and `stdin` ANSI keyboard input:

```bash
PINHOS_BOARD=uconsole PINHOS_UCONSOLE_SCALE=2 ./scripts/run_uconsole.sh
```

---

## 5. Systemd Service Unit (Auto-Boot on Console)

Create `/etc/systemd/system/pinhos-uconsole.service`:

```ini
[Unit]
Description=PinhOS on ClockworkPi uConsole (CM5)
After=local-fs.target systemd-udevd.service sound.target network-online.target
Wants=network-online.target

[Service]
Type=simple
User=pi
Group=video
SupplementaryGroups=input audio
WorkingDirectory=/opt/pinhos
Environment=PINHOS_BOARD=uconsole
Environment=PINHOS_ROOT=/var/lib/pinhos
Environment=PINHOS_UCONSOLE_SCALE=2
Environment=PINHOS_TTY=2
ExecStart=/opt/pinhos/scripts/run_uconsole.sh
Restart=on-failure
RestartSec=2
StandardInput=tty
StandardOutput=journal
StandardError=journal
TTYPath=/dev/tty2
TTYReset=yes
TTYVHangup=yes

[Install]
WantedBy=multi-user.target
```

Enable and start the service:

```bash
sudo mkdir -p /var/lib/pinhos
sudo chown pi:video /var/lib/pinhos
sudo systemctl daemon-reload
sudo systemctl enable --now pinhos-uconsole.service
```

Check logs:

```bash
journalctl -u pinhos-uconsole.service -f
```

---

## 6. `MODERN` Desktop Mode (Frameless `WebKitGTK` + `labwc` Wayland Shell)

On high-end targets with `CAP_MODERN_UI` (ClockworkPi uConsole CM5 and future ESP32-P4), PinhOS exposes a third UI mode — **`MODERN`** — alongside classic **`GUI`** and **`TUI`**. (Constrained MCUs such as RP2350 PicoCalc and ESP32-S3 Cardputer-Adv remain strictly limited to `GUI` and `TUI` with zero `MODERN` code or assets in their firmware builds.)

### 6.1 Protect the Custom uConsole CM5 Kernel Before Installing Packages

> **WARNING:** ClockworkPi uConsole CM5 images use a custom-patched Linux kernel for the 5" DSI panel and AXP228 PMIC. Protect your kernel packages before running `apt upgrade`:
> ```bash
> sudo apt-mark hold clockworkpi-cm5-kernel linux-image-rpi-2712 linux-headers-rpi-2712 2>/dev/null || true
> ```

### 6.2 Install Native `labwc` + `WebKitGTK` Dependencies

```bash
sudo apt update
sudo apt install --no-install-recommends -y \
  labwc python3-gi gir1.2-webkit2-4.1 foot
```

Optional (enables `GtkLayerShell` bottom-layer desktop pinning so native Wayland apps float above the PinhOS desktop canvas):

```bash
sudo apt install --no-install-recommends -y gir1.2-gtklayershell-0.1
```

### 6.3 Launching `MODERN` Mode

```bash
chmod +x scripts/run_uconsole_modern.sh scripts/switch_ui_mode.sh
./scripts/run_uconsole_modern.sh
```

- **Bare uConsole CM5 TTY (`multi-user.target`):** Automatically starts `labwc -C linux/labwc` (rotating `DSI-2` to `270°` landscape via `wlr-randr`), sets `WEBKIT_DISABLE_DMABUF_RENDERER=1` for crisp Broadcom V3D rendering, and launches the frameless `1280×720` `WebKitGTK` shell (`linux/modern_shell/host.py`) with inline SVG icons, free Open-Meteo weather, touch swipe-down Quick Controls shade, dedicated Settings, open-source App Store, per-boot `X-PinhOS-Token` authentication, strict `127.0.0.1` origin locking, and allowlisted native Wayland app launching (`POST /api/launch`).
- **Active Wayland / WSL2 Dev Session:** Launches `host.py` directly (pass `--dev` or `--windowed` to enable developer tools and a fixed `1280×720` window).

### 6.4 Systemd Service Unit for `MODERN` Mode (Rate-Limited)

Create `/etc/systemd/system/pinhos-uconsole-modern.service` (runs strictly as an unprivileged user — never `root`):

```ini
[Unit]
Description=PinhOS MODERN Desktop (labwc + WebKitGTK) on uConsole CM5
After=local-fs.target systemd-udevd.service sound.target network-online.target
Wants=network-online.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
User=pi
Group=video
SupplementaryGroups=input audio render
WorkingDirectory=/opt/pinhos
Environment=PINHOS_BOARD=uconsole
Environment=PINHOS_ROOT=/var/lib/pinhos
Environment=XDG_RUNTIME_DIR=/run/user/1000
ExecStart=/opt/pinhos/scripts/run_uconsole_modern.sh
Restart=on-failure
RestartSec=3
StandardInput=tty
StandardOutput=journal
StandardError=journal
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes

[Install]
WantedBy=multi-user.target
```

### 6.5 Switching Modes (`MODERN` <-> `GUI` <-> `TUI`)

- `GUI` <-> `TUI` switches live in-process.
- Switching into or out of `MODERN` prompts for confirmation, persists `ui_mode` to `config.json`, and invokes `scripts/switch_ui_mode.sh` to swap between `pinhos-uconsole.service` (`GUI`/`TUI`) and `pinhos-uconsole-modern.service` (`MODERN`).

---

## 7. Standard Linux FHS Directory Map, Single-Image Builder, First-Boot Wizard & OTA

PinhOS on uConsole CM5 strictly follows the **Linux Filesystem Hierarchy Standard (FHS)** (defined in `linux/fhs.py`) so OS payloads, system configs, mutable state, logs, ephemeral runtime files, and user data stay cleanly separated across OTA updates:

| Path | Role | OTA Behavior |
| :--- | :--- | :--- |
| `/opt/pinhos/` | Managed PinhOS OS & shell payload (`core/`, `ui/`, `boards/`, `linux/`, `scripts/`) | **Atomically swapped** on OTA |
| `/usr/local/bin/` | Thin CLI wrappers (`pinhos-ota`, `pinhos-firstboot`, `pinhos-modern`, `pinhos-mode`) | Preserved |
| `/usr/local/share/pinhos/` | Read-only shared defaults, themes, and templates | Read-only |
| `/etc/pinhos/` | System-wide configs (`pinhos.conf`, `ota.conf`, `modern_layout.json`) & `/etc/systemd/system/pinhos-*.service` | **Preserved** across OTA |
| `/var/lib/pinhos/` | Persistent OS state, OTA staging/snapshot (`/var/lib/pinhos/ota/{staging,prev,current.json}`), & `/var/lib/pinhos/state/firstboot.pending` | **Preserved** across OTA |
| `/var/log/pinhos/` | Persistent bounded logs (`firstboot.log`, `ota.log`) managed by `/etc/logrotate.d/pinhos` | Preserved (rotated) |
| `/run/pinhos/` | Ephemeral runtime state (PIDs, IPC locks, per-boot tokens) | Cleared on reboot |
| `/dev/` | Kernel hardware interfaces only (`/dev/fb0`, `/dev/dri/*`, `/dev/input/*`, `/dev/snd/*`, `/dev/loop*` during build) | Never stores app files |
| `/home/<user>/` | User config (`~/.config/pinhos/`) & data (`~/.local/share/pinhos/notes.txt`, user workspaces) | **Preserved** across OTA |

### 7.1 Building a Single Flashable Debian CM5 Image (`firmware/build_uconsole_img.sh`)

On a Linux host or WSL2 (with `qemu-user-static`, `xz-utils`, and `util-linux` installed):

```bash
# Dry-run check (no root or base image needed)
./firmware/build_uconsole_img.sh --dry-run

# Build flashable ARM64 image + SHA-256 checksum
sudo ./firmware/build_uconsole_img.sh --base-img /path/to/uconsole-cm5-debian-lite.img.xz
```

Outputs:
- `firmware/dist/pinhos-uconsole-cm5-<version>.img.xz`
- `firmware/dist/pinhos-uconsole-cm5-<version>.img.xz.sha256`

### 7.2 First-Boot Installation Wizard (`pinhos-firstboot`)

When `/var/lib/pinhos/state/firstboot.pending` is present, `pinhos-firstboot.service` automatically launches `linux/firstboot/wizard.py` on first boot (walking through hostname, optional `auth.enabled` PBKDF2-SHA256 login, timezone, Wi-Fi via `nmcli`, default UI mode `MODERN`/`GUI`/`TUI`, and starter theme `obsidian_amber`), removes `firstboot.pending`, logs to `/var/log/pinhos/firstboot.log`, and starts the chosen PinhOS service. Re-run anytime with:

```bash
sudo pinhos-firstboot --reconfigure
```

### 7.3 Safe Atomic OTA Updates & Automatic Rollback (`pinhos-ota`)

```bash
pinhos-ota status                                       # Installed version & rollback snapshot status
pinhos-ota check                                        # Check remote GitHub version.json
sudo pinhos-ota apply --tarball release.tar.gz --sha256 <64-hex>
sudo pinhos-ota rollback                                # Manually restore /var/lib/pinhos/ota/prev -> /opt/pinhos
```

`pinhos-ota apply` verifies SHA-256 before extraction, blocks tar path traversal, stages into `/var/lib/pinhos/ota/staging`, snapshots `/opt/pinhos` -> `/var/lib/pinhos/ota/prev`, swaps `/opt/pinhos` atomically (never touching `/etc/pinhos`, `/var/lib/pinhos`, or `/home/<user>`), restarts the active service, and **automatically rolls back** if the post-swap health check fails.

### 7.4 Optional Debian Packages for Screenshots & COM/Serial (`LNK` Parity)

The single-image builder (`firmware/build_uconsole_img.sh`) installs these automatically; on existing systems you can add them anytime:

```bash
sudo apt-get install -y grim python3-serial
```

- **`grim`** enables Wayland/`labwc` screenshot capture via `PrintScreen`, `Ctrl+Shift+S`, the top-bar camera button, or `POST /api/screenshot` (saving timestamped PNGs to `~/Pictures/Screenshots/` and mirroring to `/run/pinhos/latest_screenshot.png`).
- **`python3-serial`** powers the interactive **Settings → COM / Serial Console** (`LNK` parity for `/dev/ttyUSB*` and `/dev/ttyACM*` devices at `9600–921600` baud).

### 7.5 Boot Splash & Instant CLI Fallback (Issue #134)

Flashable uConsole CM5 images built via `firmware/build_uconsole_img.sh` include the **PinhOS Obsidian Deck Plymouth boot splash** (`linux/plymouth/pinhos/`) and quiet kernel parameters (`quiet splash loglevel=3 vt.global_cursor_default=0 logo.nologo`) so raw Linux boot text is hidden cleanly from power-on through `labwc` handoff:
- **`Esc` during boot:** Reveals verbose systemd boot logs on demand.
- **`Ctrl+Alt+F2`:** Instantly switches to a live Linux CLI login shell on `tty2` (`getty@tty2.service`, `pinhos` / `1234`) for recovery or debugging.
- **`Ctrl+Alt+F1`:** Returns to the PinhOS `MODERN` desktop.

### 7.6 `app_template.py` Sideloading, `targets` Gating & `ctx.open_url`

Apps dropped into `~/.local/share/pinhos/apps/` or `/opt/pinhos/apps/` are validated against `docs/templates/app_template.py`:
- Static `APP_META` dict within the first 1.5 KB (`id` matching `^[a-z][a-z0-9_]{1,23}$`, `entry` default `"main"`, `ui_modes` subset of `gui`/`tui`/`native`).
- Optional `targets` list (e.g. `"targets": ["uconsole", "linux"]`) so Linux/CM5-only apps (like `youtube_app`) are available on uConsole CM5 and cleanly gated out on constrained MCUs (`picocalc`, `cardputer_adv`).
- Forbidden direct calls (`machine.Pin`, `machine.WDT`, `machine.reset`, `os.dupterm`, `stopRefresh`, `recoverRefresh`, `board.poll_input`, `shell=True`) are blocked statically.
- `POST /api/open-url` (`ctx.open_url(url)`) validates `https://` URLs strictly without `shell=True`, launching `mpv --ytdl=yes` for YouTube watch/shorts URLs when installed, or falling back to an allowlisted browser (`chromium --app=...` / `firefox` / `gio open` / `xdg-open`).

> **Hardware Note (CM4 Wiki vs. CM5 Overlays):** ClockworkPi's upstream uConsole wiki focuses on CM4; on **CM5** (BCM2712), custom DSI-2 panel, AXP228 PMIC, and audio overlays are provided by the CM5 kernel package (`clockworkpi-cm5-kernel`), which `firmware/build_uconsole_img.sh` automatically pins with `apt-mark hold` so routine Debian security upgrades never break display or power telemetry.



