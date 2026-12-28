# PinhOS Architecture & Outbound Relay Specification

> **Status:** Locked Architectural Baseline (aligned with [docs/AGY_ENGINEERING_HANDOFF.md](AGY_ENGINEERING_HANDOFF.md))  
> **Applies to:** `PinhOS Lite` (MCU), `PinhOS Pro` (ARM64 Linux), Control Plane (`portal.pinhos.cloud` router -> `eu.pinhos.cloud`), and Data Plane (`wss://relay-eu-north.pinhos.cloud`).

---

## 1. Control Plane vs. Data Plane Separation

PinhOS strictly decouples business logic and billing from real-time binary packet/console streaming:

```text
+-----------------------------------+        +-----------------------------------+
|   Control Plane (Open SaaS)       |        |   Data Plane (pinhos-relayd)      |
|   eu.pinhos.cloud (EU cell)       |        |   wss://relay-eu-north.pinhos.cloud|
|   Wasp / React / Node.js / Prisma |        |   Standalone Rust daemon          |
|   PostgreSQL + Redis + Stripe     |        |   TLS 1.3 WebSocket multiplexer   |
+-----------------+-----------------+        +-----------------+-----------------+
                  |  1. Mint short-lived signed                |  2. Outbound-only
                  |     PASETO/JWT grant (5-15m)               |     TLS 1.3 WSS
                  v                                            v
         +--------+--------------------------------------------+--------+
         |  Operator Browser (xterm.js) / Desktop Wireshark (extcap)    |
         +--------------------------------------------------------------+
                                       ^
                                       |  24-byte binary multiplexed frames
                                       |  (optional X25519 + ChaCha20-Poly1305 E2EE)
                                       v
         +--------------------------------------------------------------+
         |  Remote Site (Behind CGNAT / Double-NAT — ZERO inbound ports)|
         |  PinhOS Lite (ESP32-P4/C6, RP2350) | PinhOS Pro (CM4/CM5)    |
         +--------------------------------------------------------------+
```

* **Control Plane (`portal.pinhos.cloud`):** Built on **Open SaaS** (Wasp v0.27+ / React / Node.js / Prisma / PostgreSQL / Redis) with **Stripe** recurring subscriptions. Owns user/organization accounts, RBAC (`OWNER`, `ADMIN`, `TECHNICIAN`, `VIEWER`), 2FA/WebAuthn, device claiming, billing webhooks, audit log persistence, and minting short-lived capability grants (`POST /api/sessions/grant`).
* **Data Plane (`wss://relay.pinhos.cloud`):** Implemented as a dedicated, standalone **Go** or **Rust** daemon (`pinhos-relayd`)—never embedded inside the Node.js SaaS monolith. Handles thousands of concurrent long-lived TLS 1.3 WebSockets (`/v1/device` and `/v1/client`), binary `pcap` streams, interactive `pty` shells, and scoped `tunnel` forwarding with bounded memory and predictable latency.

---

## 2. Hosting & Egress Cost-Isolation Strategy

* **Primary EU Compute (Hetzner Cloud EU):** Control Plane, PostgreSQL, Redis, and `pinhos-relayd` run on **Hetzner Cloud EU** (Falkenstein / Helsinki, e.g., `CX23` 2 vCPU / 4 GB RAM / 40 GB NVMe with **20 TB included EU traffic** at €5.49/mo + €0.50 IPv4), managed via Docker/Coolify.
* **Network Isolation & Backups:** PostgreSQL and Redis bind strictly to internal Docker networks; host/cloud firewall allows only `22`, `80`, and `443`. Automated daily `pg_dump` backups ship off-server to S3/Cloudflare R2.
* **Zero-Egress OTA Artifact Hosting:** Heavy binary OTA artifacts (`.img.xz`, `.uf2`, `.bin`) are hosted exclusively on **Cloudflare R2** (zero egress fees) or **GitHub Releases**—never proxied through `portal.pinhos.cloud` or `relay.pinhos.cloud`.

---

## 3. Two-Tier Device Architecture & Shared Contract

| Dimension | `PinhOS Lite` (MCU) | `PinhOS Pro` (ARM64 Linux) |
| :--- | :--- | :--- |
| **Hardware** | ESP32-P4 + ESP32-C6 / RP2350 / ESP32-S3 | Raspberry Pi CM4 / CM5 (Debian ARM64) |
| **Runtime** | Frozen MicroPython (`v1.0.0`) & ESP-IDF (C/C++) + LVGL | Hardened Debian ARM64 (`labwc` + `WebKitGTK` `MODERN` shell, ~391 MB RAM) |
| **Storage / FHS** | Atomic SD storage + dual-partition MCU OTA | `/opt/pinhos`, `/etc/pinhos`, `/var/lib/pinhos`, `/var/log/pinhos`, `/run/pinhos` |
| **Local API** | Hardened `uasyncio` LAN WebPortal (`X-PinhOS-Token`) | Loopback-only (`127.0.0.1`) API guarded by per-boot `X-PinhOS-Token` |
| **Remote Channels** | `0x01 CTRL` (probes), `0x02 PTY` (UART/RS-232 serial bridge) | `0x01 CTRL`, `0x02 PTY` (Linux shell + serial), `0x03 TUNNEL`, `0x04 PCAP` |
| **Offline Mode** | 100% functional locally without relay/subscription | 100% functional locally without relay/subscription |

Both tiers share the **`Obsidian Amber`** JSON design-token palette, declarative widget layout schema, and `app_template.py` `APP_META` + `targets` platform gating.

---

## 4. Two-Layer Cryptographic Handshake

Devices never open inbound ports. Every remote unit initiates an outbound **TLS 1.3 WebSocket** connection to `wss://relay-eu-north.pinhos.cloud/v1/device` (regional endpoint configurable via `PINHOS_RELAY_URL`) and completes a two-layer cryptographic handshake:

### Layer 1: Device Identity (`AUTH_CHALLENGE` / `AUTH_RESPONSE`)
1. At provisioning, each device generates a unique asymmetric keypair:
   * **ARM64 (`Pro`):** **Ed25519** private key stored in `/etc/pinhos/` with `0600` permissions.
   * **MCU (`Lite`):** **ECDSA P-256** private key stored in encrypted NVS / hardware eFuse.
2. The device binds to an `Organization` via a short-lived on-screen claim/QR code, registering its `publicKey` in the Control Plane `Device` table.
3. On WebSocket connect, `pinhos-relayd` sends `AUTH_CHALLENGE` containing a **32-byte cryptographic random `nonce`** and UTC timestamp `ts`.
4. The device signs `nonce | ts | device_id` and returns `AUTH_RESPONSE`.
5. `pinhos-relayd` verifies the signature against the registered `publicKey`, enforces **single-use nonces in Redis** (preventing replay), and verifies active organization/device entitlements.

### Layer 2: Scoped Session Grants & Optional E2EE
1. When an authenticated operator opens a remote session, `portal.pinhos.cloud` (`POST /api/sessions/grant`) mints a short-lived signed **PASETO / JWT capability grant** (**5–15 minute TTL**) scoped to:
   * `device_id`
   * `relay_region` (e.g. `eu-north`; rejected by `pinhos-relayd` if mismatched with `env::RELAY_REGION` so regional Redis nonce stores cannot replay each other's grants)
   * `tier` (`LITE` or `PRO`)
   * Explicit capability scopes: `console:serial`, `shell:pty`, `net:tcpdump`, `tunnel:lan`
   * Allowed targets (`allowedCidrs`, `allowedPorts` for `tunnel:lan`)
2. **Dual Verification:** Both `pinhos-relayd` **and the device agent itself** independently verify the grant signature, TTL, and capability scope before spawning any PTY, packet capture, or LAN tunnel.
3. **Optional End-to-End Encryption (E2EE):** Operators and devices can negotiate an ephemeral **X25519** key exchange and encrypt channel payloads with **ChaCha20-Poly1305**, ensuring `pinhos-relayd` routes only opaque ciphertext frames without inspecting customer LAN traffic.

---

## 5. Canonical 24-Byte Binary Multiplexed Frame Header

All multiplexed traffic over `wss://relay-eu-north.pinhos.cloud` uses a fixed **24-byte big-endian binary header** followed by `Payload-Len` bytes:

```text
 0                   1                   2                   3
 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
| Version (0x01)|    Channel    |             Flags             |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                                                               |
+                                                               +
|                                                               |
+                   Session-UUID (16 bytes)                     +
|                                                               |
+                                                               +
|                                                               |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                     Payload-Len (uint32)                      |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                     Payload (N bytes) ...                     |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
```

| Offset | Size | Field | Description |
| :--- | :--- | :--- | :--- |
| `0` | 1 B | `Version` | Protocol version (`0x01`) |
| `1` | 1 B | `Channel` | Multiplexed logical channel ID (see table below) |
| `2` | 2 B | `Flags` | Bitmask (e.g., `E2EE`, `FIN`, `ACK`, `ERR`) |
| `4` | 16 B | `Session-UUID` | 128-bit session identifier bound to the verified grant |
| `20` | 4 B | `Payload-Len` | Unsigned 32-bit big-endian length of payload `N` |
| `24` | `N` B | `Payload` | Channel-specific bytes (JSON or raw binary stream) |

### Channel Allocations

| Channel ID | Name | Tier | Payload Format & Use |
| :--- | :--- | :--- | :--- |
| `0x01` | `CTRL` | `Lite` & `Pro` | Compact JSON control messages (`AUTH_CHALLENGE`, `AUTH_RESPONSE`, `SESSION_OPEN`, heartbeats, `ping`/`mtr`/LLDP probes) |
| `0x02` | `PTY` | `Lite` & `Pro` | Raw bidirectional terminal stream (`xterm.js` ↔ Linux PTY on `Pro`, or UART/RS-232 serial console on `Lite` & `Pro`) |
| `0x03` | `TUNNEL` | `Pro` | Multiplexed TCP forwarding frames strictly scoped to `allowedCidrs` and `allowedPorts` |
| `0x04` | `PCAP` | `Pro` | Streaming `libpcap` frames (`tcpdump -U -s <snaplen> -w -`) piped into desktop Wireshark via `pinhos-extcap` (relay traffic auto-excluded) |

---

## 6. Hard Security Guardrails

1. **Step-Up 2FA / WebAuthn Gating:** High-privilege capabilities (`net:tcpdump` and `tunnel:lan`) require explicit **2FA / WebAuthn confirmation** before `portal.pinhos.cloud` mints a session grant.
2. **Deny-by-Default CIDR & Port Allowlists:** `tunnel:lan` never permits unrestricted arbitrary proxy access. The device agent enforces `allowedCidrs` and `allowedPorts` configured by the device owner, plus idle and maximum session TTLs.
3. **Offline-Signed OTA Verification:** Every OTA image/manifest must carry an **offline Ed25519 signature** verified on-device before unpacking or flashing, paired with atomic `.tmp`/`.bak` or A/B snapshot rollback on health-check failure.
4. **Zero Cloud Secrets in Device Images:** Device firmware and SD/Linux images contain **no** Stripe keys, database credentials, or portal signing keys—only the device's own identity keypair and the pinned public verification keys for OTA and session grants.
5. **Immutable Audit Logging:** Every claim, session open/close, capture start, tunnel target, and OTA trigger is recorded in `AuditLog` with `orgId`, `deviceId`, `userId`, `action`, `ipAddress`, and timestamp.
