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

## 6. `MODERN` Desktop Mode (`1280x720` True-Color Shell)

On high-end targets with `CAP_MODERN_UI` (ClockworkPi uConsole CM5 and future ESP32-P4), PinhOS exposes a third UI mode — **`MODERN`** — alongside classic **`GUI`** and **`TUI`**. (Constrained MCUs such as RP2350 PicoCalc and ESP32-S3 Cardputer-Adv remain strictly limited to `GUI` and `TUI` with zero `MODERN` code or assets in their firmware builds.)

### Launching `MODERN` Mode

```bash
chmod +x scripts/run_uconsole_modern.sh scripts/switch_ui_mode.sh
./scripts/run_uconsole_modern.sh
```

- **On uConsole CM5 (console):** Installs `cage` + `chromium` for a borderless `1280x720` kiosk desktop (`sudo apt install -y cage chromium`).
- **On WSL2 / Desktop Linux:** Automatically opens a crisp `1280x720` app window connected to the localhost PinhOS bridge (`http://127.0.0.1:8765`), sharing the exact same `config.json`, `themes/`, `apps/`, and `notes.txt` as `GUI` and `TUI`.

### Switching Modes (`MODERN` <-> `GUI` <-> `TUI`)

- `GUI` <-> `TUI` switches live in-process.
- Switching into or out of `MODERN` prompts for confirmation, persists `ui_mode` to `config.json`, and invokes `scripts/switch_ui_mode.sh` to swap between `pinhos-uconsole.service` (`GUI`/`TUI`) and `pinhos-uconsole-modern.service` (`MODERN`).

