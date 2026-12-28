# PinhOS

[![Release](https://img.shields.io/badge/release-v1.0.0-F59E0B?style=flat-square)](https://github.com/bpinh0/PinhOS/releases/tag/v1.0.0)
[![PinhOS Lite](https://img.shields.io/badge/PinhOS%20Lite-RP2350%20%7C%20ESP32-10B981?style=flat-square)](#two-tier-device-architecture)
[![PinhOS Pro](https://img.shields.io/badge/PinhOS%20Pro-ARM64%20CM4%2FCM5-3B82F6?style=flat-square)](#two-tier-device-architecture)
[![License](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-6B7280?style=flat-square)](LICENSE)

**A unified two-tier embedded operating system (`PinhOS Lite` + `PinhOS Pro`) and out-of-band remote troubleshooting ecosystem built on a decoupled multi-region Control Plane (`portal.pinhos.cloud` router -> `eu.pinhos.cloud`) and outbound-only Relay Data Plane (`wss://relay-eu-north.pinhos.cloud`).**

| Desktop Home | App Drawer | Settings & Menus | System Telemetry |
| :---: | :---: | :---: | :---: |
| ![Desktop Home](docs/Screenshots/desktop.png?v=1.0.0) | ![App Drawer](docs/Screenshots/apps.png?v=1.0.0) | ![Settings & Menus](docs/Screenshots/menu.png?v=1.0.0) | ![System Telemetry](docs/Screenshots/telemetry.png?v=1.0.0) |

*Real 320×320 on-device screenshots captured directly on an RP2350 handheld via `CTRL+P`.*

---

## Two-Tier Device Architecture

PinhOS shares one **`Obsidian Amber`** design-token system, declarative widget layout schema (`JSON`), and `APP_META` / `targets` app contract across two hardware tiers:

| Tier | Target Hardware | Runtime & UI | Core Capabilities |
| :--- | :--- | :--- | :--- |
| **`PinhOS Lite`** *(MCU)* | **RP2350**, **ESP32-S3**, and **ESP32-P4 + ESP32-C6** (`PinhDeck Lite` concept) | Frozen-core MicroPython (`v1.0.0` GA) and **ESP-IDF (C/C++) + LVGL** (`Obsidian Amber` UI) for deterministic SRAM, MIPI-DSI / PPA 2D acceleration, hardware crypto, and atomic dual-partition OTA | Instant-on boot, wired Ethernet (RMII PHY) + Wi-Fi/BLE telemetry, UART / RS-232 serial console bridge, fast network probes (link, DHCP, ping, ARP, DNS, TCP), BusyBox CLI, and local LAN WebPortal IDE |
| **`PinhOS Pro`** *(ARM64 Linux)* | **Raspberry Pi CM4 / CM5** (`labwc` + `WebKitGTK` on Debian ARM64; `PinhDeck Pro` concept) | Hardened Debian ARM64 (`FHS` `/opt/pinhos`, `/etc/pinhos`, `/var/lib/pinhos`), frameless `MODERN` shell (~391 MB RAM), loopback-only (`127.0.0.1`) API guarded by per-boot `X-PinhOS-Token` | Everything in `Lite`, plus full interactive Linux PTY shell, multi-hop LAN SSH and CIDR/port-allowlisted TCP tunnels, live `tcpdump` packet streaming into desktop Wireshark (`extcap`), allowlisted Python diagnostics, and optional cellular WAN failover |

---

## Outbound-Only Cloud Relay & Offline Resilience

* **Zero Inbound Firewall Ports:** Devices initiate **outbound-only TLS 1.3 WebSocket** connections to **`wss://relay-eu-north.pinhos.cloud/v1/device`** (configurable per region via `PINHOS_RELAY_URL`). No inbound firewall rules, VPN clients, or port forwards are required on remote client networks—even behind double-NAT or CGNAT.
* **Decoupled Control Plane vs. Data Plane:**
  * **Control Plane (`eu.pinhos.cloud` via `portal.pinhos.cloud` router):** Open SaaS (Wasp / React / Node.js / Prisma / PostgreSQL / Redis) + Stripe billing on Hetzner Cloud EU for accounts, RBAC, device claiming, audit logs, and minting short-lived signed capability grants scoped with `relay_region`.
  * **Data Plane (`wss://relay-eu-north.pinhos.cloud`):** Dedicated standalone **Rust** relay daemon (`pinhos-relayd`) handling concurrent TLS 1.3 WebSockets, `RELAY_REGION` grant isolation, and 24-byte binary multiplexed frames (`CTRL`, `PTY`, `TUNNEL`, `PCAP`).
  * **Heavy OTA Artifacts:** Served exclusively from **Cloudflare R2** (zero egress fees) or GitHub Releases—never through the portal or relay.
* **100% Local & Offline Capable:** Every device remains fully operational offline. Local UI, BusyBox CLI, serial console, diagnostics, and the on-device LAN WebPortal IDE (`Shift+F6`) work with zero cloud dependency; expired or canceled cloud subscriptions never lock local hardware access.

See **[docs/ARCHITECTURE_AND_RELAY.md](docs/ARCHITECTURE_AND_RELAY.md)** for the full security model, two-layer cryptographic handshake, binary wire protocol, and cost-isolation design.

---

## Current Implementation Status

* **`PinhOS v1.0.0` GA (Available):** Frozen-core RP2350 (`320×320`) and ESP32-S3 (`240×135`) firmware (`~330 KB+` free SRAM / `96 KB` contiguous block on RP2350), Dual-UI (GUI/TUI) + Theme Schema v2, GitHub Sync Package Browser, BLE 5.2 HID host (BTstack SMP pairing/bonding), Zero-PC Blank-SD SoftAP + QR installer, HTTPS + SHA-256 atomic OTA with `.bak` rollback, policy-enforced app sandbox, two-stage watchdog, BusyBox CLI, DMA/Viper WAV audio, and hardened LAN WebPortal IDE.
* **Phase 1 Active (`main` branch, `v1.1.0`):** ARM64 CM5 Linux HAL, FHS layout, `labwc` + `WebKitGTK` `MODERN` shell, offline Ed25519-signed OTA hardening, and `Obsidian Amber` LVGL MCU parity.
* **Phases 2–5 (Locked Roadmap):** Cloud Control Plane (`portal.pinhos.cloud`), standalone Relay Data Plane (`wss://relay.pinhos.cloud`), live Wireshark `extcap` & CIDR-scoped LAN tunnels, BYOD/PoE field pilot, and custom `PinhDeck Lite` / `PinhDeck Pro` hardware. See **[ROADMAP.md](ROADMAP.md)**.

---

## Architecture & Repository Layout

```mermaid
flowchart TB
  subgraph Operators["Operator Tools"]
    WEB["Web Portal & xterm.js"]
    WS["Desktop Wireshark (pinhos-extcap)"]
  end

  subgraph Cloud["Cloud Infrastructure (Hetzner EU + Cloudflare R2)"]
    CP["Control Plane — eu.pinhos.cloud (via portal.pinhos.cloud)<br/>Open SaaS · Stripe · RBAC · 2FA · Ed25519 Grants"]
    DP["Data Plane — wss://relay-eu-north.pinhos.cloud<br/>Standalone Rust pinhos-relayd · 24B Binary Mux"]
    R2["OTA Artifacts — Cloudflare R2 / GitHub Releases<br/>Ed25519-Signed Images (Zero Egress)"]
  end

  subgraph Sites["Remote Sites (Outbound-Only TLS 1.3 · Zero Inbound Ports)"]
    LITE["PinhOS Lite (MCU)<br/>RP2350 · ESP32-S3 · ESP32-P4+C6<br/>LVGL Obsidian Amber · Serial Bridge · Probes"]
    PRO["PinhOS Pro (ARM64 Linux)<br/>CM4 / CM5 · labwc + WebKitGTK<br/>PTY · tcpdump PCAP · CIDR-Scoped LAN Tunnels"]
  end

  WEB -->|"1. Auth, 2FA & Grant Mint"| CP
  CP -.->|"Verify Grants & Entitlements"| DP
  WEB <-->|"0x01 CTRL · 0x02 PTY"| DP
  WS <-->|"0x04 PCAP · 0x03 TUNNEL"| DP
  LITE -->|"Outbound WSS (ECDSA P-256)"| DP
  PRO -->|"Outbound WSS (Ed25519)"| DP
  R2 -.->|"Signed Atomic OTA"| LITE
  R2 -.->|"Signed Atomic OTA"| PRO
```

<details>
<summary><b>Repository Structure</b> (click to expand)</summary>

```text
pinhos/
├── main.py                  # Boot entry point, 3-strike guard, recovery, WDT & UI loop
├── version.json             # Semantic version, build metadata, board aliases & OTA manifest
├── store_index.json         # Curated GitHub catalog for Apps & Themes Sync Browser
├── boards/                  # HAL (base.py, picocalc.py, cardputer_adv.py, uconsole.py, generic_spi.py, hid.py)
├── core/                    # Policy sandbox, SD swap, config, Theme Engine v2, OTA, MemGuard, watchdog
├── ui/                      # Dual-UI engine, 6x8 fonts, widgets, Desktop Home, Sync Browser, BLE menu, QR
├── net/                     # Wi-Fi STA/NTP manager, GitHub catalog sync, BLE 5.2 HID central
├── web/                     # Hardened uasyncio LAN WebPortal REST server & zero-dep Browser IDE
├── linux/                   # ARM64 CM5 FHS layout, labwc/WebKitGTK MODERN shell, firstboot, systemd units
├── tools/                   # BusyBox shell, editor, files, net_tools, uart_term, sysmon
├── apps/                    # Sandboxed applets (audio_player, wifi_spectrum, quick_calc, matrix_deck, hello_world)
├── themes/                  # Built-in JSON themes (cyber_amber, obsidian_amber, phosphor_green, arctic_daylight, synthwave_pulse)
├── tests/                   # On-device 13/13 self-test + Deep Stress + host unit test suites
├── firmware/                # Reproducible RP2350 (.uf2), ESP32-S3 (.bin) & ARM64 CM5 builders
├── hardware/                # Parametric OpenSCAD concept enclosure for PinhDeck
├── workers/                 # First-party Cloudflare Worker endpoints (launch notifications)
├── docs/                    # Architecture & relay spec, engineering handoff, screenshots & guides
└── scripts/                 # Cross-platform parity gate & release helpers
```

</details>

---

## Quick Start

### RP2350 Handheld (`rp2350-320x320`)
1. **Flash the Frozen-Core UF2 (one-time):** Hold **BOOTSEL**, connect USB, and copy the RP2350 `.uf2` from [GitHub Releases](https://github.com/bpinh0/PinhOS/releases/tag/v1.0.0) (or build from source in Linux/WSL2 via `bash firmware/build_uf2.sh`) to the `RP2350` drive.
2. **Insert a FAT32 microSD card:** Boot with a blank FAT32 SD card to launch the built-in **Blank-SD Network Installer** (`PinhOS-Setup` SoftAP + QR code) to enter Wi-Fi credentials and pull OS assets over HTTPS.

### ESP32-S3 Handheld (`esp32s3-240x135`)
1. **Flash Firmware:** Hold **G0**, connect USB-C, and flash the merged image at `0x0` (or build from source via `bash firmware/build_esp32s3.sh`):
   ```bash
   esptool.py --chip esp32s3 -b 460800 --before default_reset --after hard_reset \
     write_flash --flash_mode dio --flash_size 8MB --flash_freq 80m 0x0 pinhos-esp32s3-<version>.bin
   ```
2. **Insert a FAT32 microSD card:** On a blank SD card, PinhOS launches the built-in **Blank-SD Network Installer** automatically.
3. **Compact keybindings:** `Fn+; / . / , / /` → Arrows, `Fn+1..5` → `F1..F5`, `Fn+BACKSPACE` → `ESC`.

### ARM64 CM5 Linux (`cm5-handheld`, Phase 1 In Development)
See [docs/cm5-linux.md](docs/cm5-linux.md) for Debian ARM64 FHS installation, `labwc` + `WebKitGTK` `MODERN` shell setup, and image build instructions.

---

## Roadmap Summary

| Phase | Milestone | Status | Focus |
| :---: | :--- | :---: | :--- |
| **Phase 1** | **Core OS, FHS, Signed OTA & LVGL Parity** | **Active** | ARM64 `MODERN` polish, Linux FHS, `apt-mark hold` + Ed25519 OTA rollback, `APP_META` `targets` gating, `Obsidian Amber` LVGL MCU parity |
| **Phase 2** | **Open SaaS Control Plane & Stripe Billing** | *Planned* | `portal.pinhos.cloud` on Hetzner EU (`CX23`), RBAC + 2FA/WebAuthn, claim/QR enrollment, Stripe subscriptions, signed PASETO/JWT session grants |
| **Phase 3** | **Standalone Rust Relay & Remote Console** | *Active* | `pinhos-relayd` at `wss://relay-eu-north.pinhos.cloud`, `RELAY_REGION` isolation, 24-byte binary framing, Ed25519/ECDSA challenge-response, `xterm.js` PTY/serial console |
| **Phase 4** | **Wireshark `extcap` & Scoped LAN Tunnels** | *Planned* | Channel `0x04 (PCAP)` live `tcpdump` → desktop Wireshark, channel `0x03 (TUNNEL)` CIDR/port-allowlisted forwarding, allowlisted Python diagnostics |
| **Phase 5** | **BYOD/PoE Field Pilot → Custom PinhDeck** | *Planned* | 30–60 day multi-site pilot on BYOD & industrial CM4/CM5 PoE enclosures, followed by custom `PinhDeck Lite` & `PinhDeck Pro` hardware |

Full deliverables and exit criteria are tracked in **[ROADMAP.md](ROADMAP.md)**.

---

## License & Security

* **License:** PinhOS Core OS is licensed under the **[PolyForm Noncommercial License 1.0.0](LICENSE)** (`SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0`).
* **Security:** Report vulnerabilities privately via **GitHub Security Advisories** as described in **[SECURITY.md](SECURITY.md)**.
