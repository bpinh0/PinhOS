# 🌲 PinhOS

[![Release](https://img.shields.io/badge/release-v1.0.0-F59E0B?style=flat-square)](https://github.com/bpinh0/PinhOS/releases/tag/v1.0.0)
[![RP2350 PicoCalc](https://img.shields.io/badge/RP2350-PicoCalc%20320x320-10B981?style=flat-square)](#quick-start-clockworkpi-picocalc-rp2350)
[![ESP32-S3 Cardputer-Adv](https://img.shields.io/badge/ESP32--S3-Cardputer--Adv%20240x135-00E5FF?style=flat-square)](#quick-start-m5stack-cardputer-adv-esp32-s3)
[![MicroPython](https://img.shields.io/badge/MicroPython-v1.25.0-3B82F6?style=flat-square)](https://micropython.org/)
[![License](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-6B7280?style=flat-square)](LICENSE)

**A modular, dual-UI MicroPython operating system and portable field cyberdeck platform for the ClockworkPi PicoCalc (RP2350) and M5Stack Cardputer-Adv (ESP32-S3).**

> 🎉 **Now Available: `PinhOS v1.0.0` GA** (`RP2350 UF2: 1.0.3-build-03122026` · `ESP32-S3 .bin / M5Launcher -app.bin`) — **Phases 1–6.5 Complete!**
> Core OS packages (`_pinhos_main`, `boards/`, `core/`, `ui/`, `net/`, `web/`) run **frozen directly from Flash** across both targets (**`~330 KB+` free SRAM / `96 KB` contiguous block on RP2350**), featuring a responsive **Dual-UI (GUI & TUI)** engine, **Dedicated GitHub Sync & Package Browser** for Apps & Themes (`F1`–`F5` / `Fn+1`–`Fn+5`), **BLE 5.2 HID Host** (BTstack SMP pairing/bonding), **Zero-PC Blank-SD Network Installer** (SoftAP + QR), **Signed Atomic SHA-256 GitHub OTA**, **Hardened WebPortal Browser IDE**, **BusyBox Field Toolkit**, and **1.00× DMA/Viper WAV Audio**.

| Desktop Home | App Drawer | Settings & Menus | System Telemetry |
| :---: | :---: | :---: | :---: |
| ![Desktop Home](docs/Screenshots/desktop.png?v=1.0.0) | ![App Drawer](docs/Screenshots/apps.png?v=1.0.0) | ![Settings & Menus](docs/Screenshots/menu.png?v=1.0.0) | ![System Telemetry](docs/Screenshots/telemetry.png?v=1.0.0) |

*Real 320×320 on-device screenshots captured directly on the ClockworkPi PicoCalc via `CTRL+P`.*

---

## Supported Hardware

| Target | MCU & Wireless | Display | Input & Storage | Firmware Pipeline |
| :--- | :--- | :--- | :--- | :--- |
| **ClockworkPi PicoCalc** | RP2350A (Pico 2W, 520 KB SRAM, CYW43439 Wi-Fi 4 + BLE 5.2) | `320×320` SPI IPS LCD (`GS4_HMSB` 16-color LUT) | STM32 I2C QWERTY + Battery Southbridge · SPI microSD | `firmware/build_uf2.sh` → `pinhos-picocalc-pico2w.uf2` |
| **M5Stack Cardputer-Adv** | ESP32-S3 (8 MB Flash, Wi-Fi 4 + BLE 5.0) | `240×135` ST7789V2 SPI IPS LCD (Responsive Compact UI) | TCA8418 I2C Keyboard (`Fn+1..5` → `F1..F5`, `Fn+BS` → `ESC`) · SPI2 microSD | `firmware/build_esp32s3.sh` → `pinhos-cardputer-adv.bin` & `-app.bin` |

---

## Key Features

* **Responsive Dual-UI & Theme Schema v2 (`ui/`, `themes/`):** Live `[F3]`/`[TAB]` switching between an Android-style Desktop Home (live CPU %, SRAM %, `BLK` contiguous heap, quick-category strip, persistent Quick Notes) / 3×2 GUI Mosaic and high-density TUI mode — dynamically scaled via `viewport_metrics()` and `dialog_bounds()` for both `320×320` and `240×135`. Includes 5 hot-swappable JSON themes (`[F2]`, featuring **Obsidian Amber**), selectable `570 B` `6×8` bitmap fonts, `/` whole-tree menu search, `Ctrl+S` Quick Settings overlay, Auto-Dim, and `[CTRL+P]` BMP screenshots.
* **Dedicated GitHub Sync & Package Browser (`ui/_sync_browser.py`, `net/sync.py`):** Selecting **Sync Apps** or **Sync Themes** opens an interactive catalog browser with `[INST]` / `[UPD]` / `[AVAIL]` status badges, offline cached catalog fallback, and full `F1`–`F5` (`Fn+1`–`Fn+5` on Cardputer-Adv) controls: **`F1`** Atomic Install/Update (`.tmp` → `os.rename()` + strict `APP_META`/Theme validation), **`F2`** Safe Remove (with active-theme fallback to `cyber_amber`), **`F3`** Clamped Metadata Details Dialog, **`F4`** Dynamic `APP_META["category"]` Filter Dialog, and **`F5`** Live Re-Sync with WDT feeding and `unload_module()` teardown.
* **Bluetooth 5.2 HID Host (`net/ble.py`, `boards/hid.py`, `ui/_ble_menu.py`):** BTstack SMP Just-Works pairing & bonding, Boot/Report Protocol keyboard, mouse, and barcode scanner multiplexer routed through `board.push_event()`, atomic `<= 1 KB` `/sd/pinhos/ble.json`, Wi-Fi+BLE scan coexistence, `BLE` StatusBar badge, and lazy `NET → Bluetooth >` UI (`F1`–`F5`).
* **Frozen-Core Kernel, Watchdog & App SDK v1 (`core/`, `main.py`, `firmware/`):** Core OS packages frozen directly into Flash, 3-Strike Boot Guard + `last_crash.txt` post-mortem + First-Boot Wizard, Two-Stage Soft + Hard Watchdog (`32`-slot RP2350 alarm pool), Android-style `ALT+F5` ANR Force-Close, **MemGuard** (`core/memutil.py`) module/heap reclamation, strict `SandboxPolicyError` + `min_os`/`sdk_version` policy gate + `.\picocalc.ps1 lint`, and quota-managed SD `.swap/`.
* **Built-In Field Tooling & Showcase Apps (`tools/`, `apps/`):** BusyBox-style CLI shell, streaming text/JSON editor, SD & flash file commander, DNS/TCP/subnet/WoL network probes, HAL-routed `UART1` serial console, live SRAM/CPU/SD benchmark monitor, plus 1.00× DMA/Viper **WAV Audio Player**, **Wi-Fi Spectrum**, **Quick Calc**, **Matrix Deck**, and **Hello World**.
* **Hardened WebPortal Browser IDE (`web/`):** Non-blocking `uasyncio` HTTP/REST server + zero-dependency Browser IDE over Wi-Fi (live screen capture, virtual controller, SD explorer, code/theme editor, remote app launch, on-screen `/?token=...` QR code) secured with fail-closed 16-hex `X-PinhOS-Token` auth, sensitive-file denylist, and 5-fail `429` lockout.
* **Wi-Fi, SoftAP Captive Portal, Signed OTA & Store (`net/`, `core/ota.py`, `ui/_store.py`):** Multi-SSID STA manager with device-bound encrypted PSKs, **`PinhOS-Setup` SoftAP Captive Portal + QR**, automatic boot & periodic NTP sync + SD `rtc_state.json` retention, **Zero-PC Blank-SD First-Time Network Installer**, and **Signed Atomic SHA-256 GitHub OTA** (`<= 1 KB` streaming + `.bak` rollback).

---

## Architecture

![PinhOS Architecture Diagram](docs/architecture.png)

<details>
<summary><b>📁 Repository Structure</b> (click to expand)</summary>

```text
pinhos/
├── main.py                  # Boot entry point, 3-strike guard, recovery, WDT & UI loop
├── version.json             # Semantic version (1.0.0), build metadata & OTA manifest
├── store_index.json         # Curated GitHub catalog for Apps & Themes Sync Browser / Store
├── boards/                  # HAL (base.py, picocalc.py, cardputer_adv.py, generic_spi.py, hid.py)
├── core/                    # Sandbox, SD swap, config, Theme Engine v2, OTA, MemGuard, logger
├── ui/                      # Dual-UI engine, 6x8 fonts, widgets, Desktop Home, Sync Browser, BLE menu, QR
├── net/                     # Wi-Fi STA/NTP manager, GitHub catalog sync, BLE 5.2 HID central
├── web/                     # Hardened uasyncio WebPortal REST server & zero-dep Browser IDE
├── tools/                   # BusyBox shell, editor, files, net_tools, uart_term, sysmon
├── apps/                    # Sandboxed applets (audio_player, wifi_spectrum, quick_calc, matrix_deck, hello_world)
├── themes/                  # Built-in JSON themes (cyber_amber, obsidian_amber, phosphor_green, arctic_daylight, synthwave_pulse)
├── tests/                   # On-device 13/13 self-test + Deep Stress + host unit test suites
├── firmware/                # Reproducible RP2350 (.uf2) & ESP32-S3 (.bin) frozen-core builders
├── docs/                    # Architecture diagram, screenshots, App Dev Guide, runbooks & specs
├── scripts/                 # Release stamping & host helpers
└── picocalc.ps1             # Windows CLI for .mpy build, lint, SD sync, selftest, stress & screenshots
```

</details>

---

## Quick Start: ClockworkPi PicoCalc (RP2350)

1. **Flash the Frozen-Core UF2 (one-time):** Hold **BOOTSEL**, connect USB, and copy `pinhos-picocalc-pico2w-1.0.3-build-03122026.uf2` (from [GitHub Releases](https://github.com/bpinh0/PinhOS/releases/tag/v1.0.0) or built in WSL2 via `bash firmware/build_uf2.sh`) to the `RP2350` drive.
2. **Insert a FAT32 microSD card:**
   - **Zero-PC Install:** Boot with a blank FAT32 SD card to launch the built-in **Blank-SD Network Installer** (scan the `PinhOS-Setup` QR code, enter Wi-Fi credentials, and PinhOS downloads automatically from GitHub).
   - **PC / Dev Sync (`COM4`):** Connect USB-C (`COM4`) and deploy from PowerShell:
   ```powershell
   .\picocalc.ps1 build                        # Offline mpy-cross (-O2, v6.3) bytecode & JSON check
   .\picocalc.ps1 lint                         # Offline App SDK contract & safety policy validator
   .\picocalc.ps1 com                          # Port & live REPL health check
   .\picocalc.ps1 upload_and_start -FrozenCore # Sync SD assets (core runs from XIP Flash) + boot
   .\picocalc.ps1 test -FrozenCore             # 13/13 on-device self-test gate
   .\picocalc.ps1 stress -FrozenCore           # Deep Stress Suite (Gates 13–15 + menu walk)
   .\picocalc.ps1 screenshot                   # Capture & pull 320x320 BMP over COM4
   ```

## Quick Start: M5Stack Cardputer-Adv (ESP32-S3)

1. **Flash Firmware:**
   - **M5Launcher (Recommended):** Copy `pinhos-cardputer-adv-app.bin` to your microSD card and flash/boot directly from M5Launcher.
   - **Direct `esptool` Flash:** Hold **G0**, connect USB-C, and flash the merged image at `0x0`:
   ```bash
   esptool.py --chip esp32s3 -b 460800 --before default_reset --after hard_reset \
     write_flash --flash_mode dio --flash_size 8MB --flash_freq 80m 0x0 pinhos-cardputer-adv.bin
   ```
   *(Or build from source in WSL2/Linux with `bash firmware/build_esp32s3.sh`.)*
2. **Insert a FAT32 microSD card:** On a blank SD card, PinhOS launches the built-in **Blank-SD Network Installer** automatically.
3. **Keybindings on Cardputer-Adv:** `Fn+; / . / , / /` → Arrows, `Fn+1..5` → `F1..F5` (works across Desktop Home, BLE Menu, and GitHub Sync Browser), `Fn+BACKSPACE` → `ESC`.

---

<details>
<summary><b>⌨️ Cold-Boot, Standardized F1–F10 Keybar & Sync Browser Shortcuts</b> (click to expand)</summary>

**Cold-Boot Splash (PicoCalc 5s countdown):** `ENTER` skip countdown · `F1`/`ESC` Safe Recovery · `F2` Dual-Boot Manager · `CTRL+C` MicroPython REPL (`COM4`)

**Desktop Home & App Drawer Function Keybar (`FooterBar`):**
* `F1` — Keyboard Help overlay (`ESC` / `ENTER` / `F1` to close)
* `F2` (`CTRL+T`) — Cycle active JSON theme live
* `F3` (`TAB` / `CTRL+M`) — Toggle `GUI` ↔ `TUI` rendering mode live (`CTRL+V` Grid/List)
* `F4` — Open Settings menu (`[5] CFG`) · **`CTRL+S`** — Transient Quick Settings overlay (`LCD/KB BL`, `Sound`, `Wi-Fi`, `Sleep`)
* `/` *(inside any menu)* — Whole-tree live type-to-filter search across `SYS`, `CFG`, and `NET`
* `F5` (`N`) — Quick inline note entry (`/sd/pinhos/notes.txt` `<= 1 KB`) · `ALT+F5` — Hard Reload UI (`x2` hardware reset)
* `Shift+F6` — Toggle WebPortal HTTP IDE server on/off
* `Shift+F7` (`CTRL+Q`) — Toggle non-blocking USB Serial Link (`LNK`, configurable Auto-Start in `NET → Remote Access`)
* `Shift+F9` (`E`) — Open `/sd/pinhos/notes.txt` in `tools/editor.py`
* `Shift+F10` — Run 13/13 on-device self-test suite (`tests/selftest.py`)

**GitHub Sync & Package Browser (`NET → Updates & Store → Sync Apps / Sync Themes`):**
* `F1` (`Fn+1`) — Install / Update selected app or theme (atomic `.tmp` → `os.rename()` + strict validation)
* `F2` (`Fn+2`) — Remove installed package (confirmation dialog; safe fallback to `cyber_amber` if active theme removed)
* `F3` (`Fn+3`) / `ENTER` — Clamped Details Dialog (`name`, `id`, `version`, `category`, `author`, `description`, `min_sram`, `ui_modes`, install status)
* `F4` (`Fn+4`) — Category Filter Dialog (`All` + discovered `APP_META["category"]` / theme categories)
* `F5` (`Fn+5`) — Refresh / Re-Sync catalog from GitHub over TLS
* `ESC` / `BACK` — Exit cleanly and unload transient sync modules

</details>

<details>
<summary><b>🎨 Theme Schema v2, Custom 6×8 Fonts & Banners</b> (click to expand)</summary>

Themes live in `/sd/pinhos/themes/*.json` (`<= 1 KB` atomic write limit) and deep-merge onto built-in defaults so minimal or legacy v1/flat JSON themes remain 100% compatible. `ThemeManager` pre-computes `RGB565` ints, a 16-entry `GS4_HMSB` LUT, and a cached `570 B` glyph `memoryview` on load (zero per-frame allocations).

* **Fonts (`"font"`):** Built-in `"default"`, `"bold"`, or `"retro"`, or drop a raw `570 B` (`95` ASCII chars `32..126` × `6` column bytes) glyph sheet at `/sd/pinhos/fonts/<name>.bin` (falls back to `"default"` if missing/invalid).
* **Widget Chrome (`"style"`):** `"border_style"` (`single`|`double`|`rounded`|`none`), `"bar_style"` (`blocks`|`solid`|`striped`), `"card_header"` (`filled`|`tinted`|`underline`), `"quick_strip"` (`pills`|`tabs`).
* **Headers & Banners:** `"uppercase_headers": true | false`, plus optional `"banner"` (`null`, inline string array, or `/sd/pinhos/banners/<name>.txt` clamped to the `DesktopHome` right pane).

</details>

---

## Roadmap

| Version | Milestone | Status | Highlights |
| :--- | :--- | :---: | :--- |
| **`v1.0.0`** | **Foundation & Daily Driver** | **Released ✅** | Dual-Board HAL (RP2350 PicoCalc + ESP32-S3 Cardputer-Adv), Frozen-Core Flash Firmware, Boot Guard, Two-Stage WDT, Sandbox/Swap, Responsive Dual-UI + Theme Schema v2, BusyBox Field Kit, Hardened WebPortal IDE, SoftAP+QR, Blank-SD Installer, Signed SHA-256 OTA, Dedicated GitHub Sync & Package Browser, and BLE 5.2 HID Host |
| **`v1.1.0`** | **Power & Native Performance** | *Next* | Multi-UF2 SD chainloader (ARM + RISC-V) and dynamic C `.mpy` native modules (MP3/DSP/blits) |
| **`v1.2.0`** | **Commercial Packaging** | *Planned* | RP2350 OTP/Secure Boot hardware-locked licensing & encrypted Pro Field Packs |
| **`v1.3.0`** | **Cloud WebPortal Relay & Identity** | *Planned* | Outbound `wss://` cloud relay (CGNAT-safe off-LAN access, `1 KB` binary BMP streaming), persistent `unique_id()` pairing & cloud entitlement sync |

See **[ROADMAP.md](./ROADMAP.md)** for full architectural specs, memory budgets, and phase checklists.

---

## License & Policies

PinhOS is licensed under the **[PolyForm Noncommercial License 1.0.0](LICENSE)** (`SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0`).

* **Free for:** Personal use, hobby projects, learning, experimentation, and non-commercial organizations.
* **Commercial use / resale:** Prohibited without a separate commercial license from the author (`bpinh0`).
* **Contributing & Security:** See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

`Required Notice: Copyright (c) 2026 Bruno Pinho (bpinh0) (https://github.com/bpinh0/PinhOS)`
