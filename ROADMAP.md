# PinhOS & PinhDeck — 5-Phase Engineering Roadmap

> **Architectural Baseline:** Locked two-tier device architecture (`PinhOS Lite` MCU + `PinhOS Pro` ARM64 Linux) paired with a decoupled multi-region Control Plane (`portal.pinhos.cloud` global router -> `eu.pinhos.cloud`) and outbound-only Relay Data Plane (`wss://relay-eu-north.pinhos.cloud`).  
> **Execution Rule:** Execute strictly phase-by-phase. Do not start a subsequent phase until all **Exit Criteria** for the active phase pass verification.  
> **Reference Specs:** [docs/AGY_ENGINEERING_HANDOFF.md](docs/AGY_ENGINEERING_HANDOFF.md) · [docs/ARCHITECTURE_AND_RELAY.md](docs/ARCHITECTURE_AND_RELAY.md)

---

## Completed Foundation (`v1.0.0` GA)

Before Phase 1 hardening on ARM64 Linux, the following MCU foundation shipped in `v1.0.0`:
- Dual-MCU HAL (`RP2350` `320×320` and `ESP32-S3` `240×135`) with frozen-core Flash firmware (`~330 KB+` free SRAM / `96 KB` contiguous block on RP2350).
- Two-stage soft + hardware watchdog (`core/watchdog.py`), policy-enforced app sandbox (`core/sandbox.py`), Dual-UI (`GUI`/`TUI`) + Theme Schema v2 (`Obsidian Amber`), BusyBox field toolkit, BLE 5.2 HID host, Blank-SD SoftAP + QR installer, HTTPS + SHA-256 atomic OTA with `.bak` rollback, and hardened LAN WebPortal IDE (`web/server.py`).

---

## Phase 1 — Core OS, FHS, Signed OTA & LVGL Parity *(Active)*

**Goal:** Harden the ARM64 Linux `PinhOS Pro` runtime, enforce FHS separation and offline Ed25519-signed OTA rollback, and deliver `Obsidian Amber` LVGL UI parity on `PinhOS Lite` MCUs.

### Deliverables
- **ARM64 `MODERN` Shell Polish (`linux/modern_shell/`):**
  - Finalize `labwc` + frameless `WebKitGTK` shell (~391 MB RAM) with loopback-only (`127.0.0.1`) system API guarded by per-boot `X-PinhOS-Token`.
  - Fix duplicate `Web Browser` launcher entry, `°` glyph kerning in the Weather widget, and complete visual QA across 1280×720 displays.
- **Strict Linux FHS Layout (`linux/fhs.py`):**
  - `/opt/pinhos` — atomic OTA payload
  - `/etc/pinhos` — persistent configuration and device identity keys (`0600`)
  - `/var/lib/pinhos` — runtime state and OTA rollback snapshots
  - `/var/log/pinhos` — rotating logs
  - `/run/pinhos` — volatile sockets, PIDs, and per-boot tokens
- **Package Pinning & Offline-Signed OTA:**
  - Pin custom CM4/CM5 kernel, display, and PMIC packages via `apt-mark hold`.
  - Implement offline **Ed25519** signature verification over OTA manifests/images before unpacking or flashing, with automatic health-check rollback on boot failure.
- **Shared App Contract & LVGL Parity:**
  - Complete `docs/templates/app_template.py` and static `APP_META["targets"]` platform gating (`["linux", "cm5-handheld"]` vs. `["rp2350-320x320", "esp32s3-240x135", "esp32p4"]`) so Linux-only apps never surface on MCUs.
  - Deliver the `Obsidian Amber` LVGL prototype screen for RP2350 / ESP32-P4 sharing the unified JSON design-token and declarative widget schema.

### Exit Criteria
- [ ] Full host test suite passes (`unittest` / `pytest`) and `scripts/check_parity.py` reports zero cross-platform manifest drift or forbidden Linux/CM5 leaks into MCU firmware manifests.
- [ ] Verified end-to-end OTA upgrade + intentional-failure automatic rollback test on ARM64 Linux, including Ed25519 signature rejection of tampered payloads.
- [ ] Verified LVGL SRAM headroom and frame-budget report on MCU target.
- [ ] Visual QA sign-off on ARM64 `MODERN` shell (no duplicate launcher entries, clean Weather typography).

---

## Phase 2 — Open SaaS Control Plane & Stripe Billing on Hetzner EU

**Goal:** Launch the multi-tenant Control Plane at `portal.pinhos.cloud` for user/organization management, device claiming, recurring Stripe subscriptions, audit logging, and cryptographic session grant minting.

### Deliverables
- **Hetzner Cloud EU Infrastructure:**
  - Provision EU server (`CX23` — 2 vCPU / 4 GB RAM / 40 GB NVMe, 20 TB included EU traffic) managed via Docker/Coolify.
  - Run PostgreSQL and Redis on internal-only Docker networks; restrict UFW/Cloud firewall strictly to ports `22`, `80`, and `443`.
  - Configure automated daily off-server `pg_dump` backups to S3/Cloudflare R2.
- **Open SaaS (`Wasp`) Portal & Security:**
  - Multi-tenant `Organization` and `OrgMember` RBAC (`OWNER`, `ADMIN`, `TECHNICIAN`, `VIEWER`) with mandatory **2FA / WebAuthn** support.
  - Prisma schema implementing `Organization`, `OrgMember`, `Device` (`publicKey`, `tier`, `hardwareModel`, `allowedCidrs`, `allowedPorts`, `revokedAt`), and `AuditLog`.
- **Device Enrollment & Entitlements:**
  - Short-lived on-screen claim/QR code enrollment binding a device's generated Ed25519 or ECDSA P-256 public key to an organization.
  - Stripe recurring billing (`Lite` individual, `Pro` individual, `MSP Team` multi-device/multi-seat) synchronized via webhooks (`checkout.session.completed`, `invoice.paid`, `customer.subscription.updated`, `customer.subscription.deleted`).
- **Session Grant Minting:**
  - `POST /api/sessions/grant` issuing short-lived (5–15 min TTL) signed **PASETO / JWT** capability grants scoped to `device_id`, `tier`, and explicit scopes (`console:serial`, `shell:pty`, `net:tcpdump`, `tunnel:lan`).

### Exit Criteria
- [ ] End-to-end staging test: new user signs up, enables 2FA/WebAuthn, subscribes in Stripe test mode, claims a simulated device via QR/claim code, and receives a valid signed session grant.
- [ ] Expired, past-due, or canceled Stripe webhooks cleanly revoke cloud entitlements in Postgres/Redis without impairing local offline device functionality.
- [ ] Automated daily `pg_dump` backup and restore drill verified on staging.

---

## Phase 3 — Standalone Go/Rust Relay Data Plane & Remote PTY/Serial Console

**Goal:** Deploy the dedicated, low-latency relay daemon (`pinhos-relayd`) at `wss://relay.pinhos.cloud` and connect `Lite` and `Pro` devices over outbound-only TLS 1.3 WebSockets for interactive remote consoles.

### Deliverables
- **Standalone Relay Daemon (`pinhos-relayd` in Go or Rust):**
  - Terminate `/v1/device` and `/v1/client` on `wss://relay-eu-north.pinhos.cloud` (strict `Origin` header validation, `RELAY_REGION` grant isolation, zero Node.js monolith coupling).
  - Enforce Ed25519 / ECDSA P-256 `AUTH_CHALLENGE` / `AUTH_RESPONSE` device authentication with single-use 32-byte nonces stored in Redis and live entitlement checks.
  - Route the canonical **24-byte binary multiplexed frame header** by `session_id` + `channel` (`0x01 CTRL`, `0x02 PTY`, `0x03 TUNNEL`, `0x04 PCAP`).
- **Device-Side Relay Agents:**
  - `pinhos-agent` (ARM64 Linux) and `pinhos_relay` task (ESP-IDF / MCU) with outbound-only TLS 1.3 WebSocket, exponential backoff reconnect, full local offline fallback, and **independent device-side grant signature verification**.
  - Optional ephemeral **X25519 + ChaCha20-Poly1305** end-to-end encryption (E2EE) so the relay routes opaque ciphertext frames.
- **Browser Remote Console & Diagnostics:**
  - Wire `xterm.js` in `portal.pinhos.cloud` to channel `0x02 (PTY)` for remote Linux shells (`Pro`) and UART/RS-232 serial bridges (`Lite` & `Pro`).
  - Wire channel `0x01 (CTRL)` JSON RPC for fast remote probes (`ping`, `mtr`, interface/LLDP discovery).

### Exit Criteria
- [ ] Device behind double-NAT connects outbound to `wss://relay-eu-north.pinhos.cloud` with zero inbound firewall rules and recovers cleanly from simulated WAN drops.
- [ ] Unauthorized, expired, or unlicensed `SESSION_OPEN` attempts are rejected (`402_LICENSE_REQUIRED` / `403_FORBIDDEN`) at both the relay and the device agent.
- [ ] Concurrent `xterm.js` PTY and serial console sessions operate stably with every session start/stop recorded in `AuditLog`.

---

## Phase 4 — Wireshark `extcap` Live `pcap` Streaming & CIDR-Scoped LAN Tunnels

**Goal:** Deliver `PinhOS Pro` out-of-band network diagnostics—streaming live remote packet captures directly into desktop Wireshark and opening strictly allowlisted LAN tunnels.

### Deliverables
- **Live Packet Capture (`0x04 PCAP` + `pinhos-extcap`):**
  - Run `tcpdump -i <iface> -U -s <snaplen> -w - '<bpf_filter>'` on the ARM64 device (automatically excluding relay WebSocket traffic to prevent feedback loops).
  - Ship a lightweight local CLI and Wireshark `extcap` plugin (`pinhos-extcap`) for Windows, macOS, and Linux piping live captures straight into `wireshark -k -i -`.
- **CIDR- & Port-Scoped LAN Tunnels (`0x03 TUNNEL`):**
  - Multiplexed TCP port forwarding to remote LAN hosts (e.g., switch/router SSH or local management UIs).
  - Strictly enforce per-device `allowedCidrs` and `allowedPorts` at the device agent (deny-by-default), with mandatory 2FA/WebAuthn step-up confirmation and idle/max-session TTLs.
- **Allowlisted Python Diagnostic Scripts (`Pro`):**
  - Execute signed/allowlisted Python network diagnostic scripts with live `stdout`/`stderr` streaming and full audit trail persistence.

### Exit Criteria
- [ ] Live packet capture from a remote LAN renders in desktop Wireshark within **< 2 seconds** of packet generation without saturating WAN bandwidth.
- [ ] Any tunnel request targeting a non-allowlisted IP, CIDR, or port is rejected by the device agent (verified by automated negative tests).
- [ ] All `net:tcpdump` and `tunnel:lan` sessions enforce 2FA/WebAuthn confirmation and log operator, timestamp, target, and duration in `AuditLog`.

---

## Phase 5 — BYOD/Reference PoE Pilot → Custom PinhDeck Hardware

**Goal:** Validate real-world MSP/field outage recovery and recurring SaaS retention on BYOD and reference PoE hardware before committing to custom PCB and enclosure tooling.

### Deliverables
- **Stage 1 — 30–60 Day Multi-Site Field Pilot:**
  - Deploy `PinhOS Lite` and `PinhOS Pro` across real remote sites using BYOD handheld units and off-the-shelf industrial CM4/CM5 PoE enclosures.
  - Validate outage-recovery drills, cellular failover, and MSP team billing workflows.
- **Stage 2 — Custom PinhDeck V1 Hardware:**
  - **`PinhDeck Lite`:** ESP32-P4 + RMII Ethernet PHY + 802.3af/at isolated PoE PD + MIPI-DSI display + backlit thumb keypad (+ optional ESP32-C6 wireless).
  - **`PinhDeck Pro`:** DF40 CM4/CM5 carrier + isolated PoE PD + Gigabit Ethernet + USB-C/RS-232 console port + optional M.2 LTE Cat-1/M1 out-of-band WAN failover.
  - Finalize schematics, thermal/PoE electrical safety validation, and production BOM/Gerber/enclosure packages (building on [hardware/pinhdeck_enclosure.scad](hardware/pinhdeck_enclosure.scad)).

### Exit Criteria
- [ ] Completed zero-on-site-tech outage recovery drills across remote pilot sites.
- [ ] Validated SaaS retention and MSP billing ergonomics prior to custom tooling spend.
- [ ] Verified thermal and isolated PoE electrical safety on custom prototypes, with production-ready BOM, Gerber, and mechanical manufacturing drawings.
