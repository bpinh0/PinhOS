# Site Cleanup & Hardware Concept Changes (`site-cleanup`)

Summary of changes made on branch `site-cleanup` for review prior to merging or deploying to `https://pinhos.cloud/`.

## 1. Status Clarity & Sandbox Honesty
- Added a **Project status** section to `/` with separate tables for **Platforms** (`RP2350`, `ESP32 (ESP32-S3)`, `CM5`, `PinhDeck`) and **Features** (`Core OS`, `Local WebPortal IDE`, `Cloud relay`, `Cloud Studio`, `Desktop Mode`, `Pro packs`), each marked **Available**, **In development**, or **Concept** based strictly on what exists in the repository.
- Updated `/demo/` to keep the `SANDBOX` indicator, mark the PinhDeck row as **Concept hardware**, badge Pro pricing, the license JSON schema, and Pro Field Packs as **Preview — not yet available**, and disable the non-functional **Download UF2** button (**Download UF2 (Coming soon)**).

## 2. Single Source of Truth for Versions
- Created `/assets/site-data.json` and `/assets/site.js` as the single source of truth for released version (`v1.0.0`), development branch (`v1.1.0`), roadmap targets (`v1.2.0`, `v1.3.0`), simulated demo version label, changelog history, and roadmap milestones.
- Removed conflicting hardcoded version strings (`v1.0.0-alpha.4.4`, `v1.0.0-alpha.5.2.0`, `v1.0.2`, `v1.3.0`) across the landing page and demo.

## 3. Technical Claims Grounded in Code
- Replaced **"Hardware-isolated sandbox"** with **"Policy-enforced app sandbox"** (reflecting `core/sandbox.py` static API blocking, `APP_META` + `min_sram` checks, and handle/module cleanup).
- Replaced **"Deterministic MicroPython"** with **"Watchdog-protected frozen runtime"** (reflecting `core/watchdog.py` two-stage soft + 8 s hardware WDT, frozen XIP bytecode, and pre-allocated streaming buffers).
- Replaced **"Signed SHA-256 firmware"** with **"HTTPS + SHA-256 atomic OTA with automatic rollback"** (reflecting `core/ota.py`; asymmetric manifest signing is not yet implemented).
- Removed **"M.2 NVMe"** and **"PinhCAN"** from the PinhDeck demo row and aligned it with the owner-provided PinhDeck target specification.

## 4. Security Documentation (`/security/`)
- Added `/security/` documenting implemented controls (`web/server.py` 16-hex token auth + 5-fail 30 s `429` lockout + read denylist/write allowlist, `core/ota.py` HTTPS + SHA-256 + rollback, `core/sandbox.py` static policy checks, `net/ble.py` SMP pairing) separately from planned cloud relay / licensing designs.
- Linked to `SECURITY.md` and GitHub Security Advisories from `/security/`, `/demo/` Devices, and the footer.

## 5. Naming Policy & Legal Disclaimers
- Applied the naming policy across all public site pages, meta/OG tags, demo device names, and `README.md` (using `RP2350`, `ESP32`, `PinhDeck`, `CM5`; reserving `Pico 2 W` only as a reference module in the compatibility table).
- Renamed **"Desktop Mode (DeX)"** and all `dex` identifiers/CSS classes in the demo to **"Desktop Mode"** (`desk-` / `desktop`).
- Added the `PolyForm Noncommercial License 1.0.0` notice and required trademark disclaimer to every page footer (including SparkFun / Adafruit trademark lines on `/pinhdeck/` where Qwiic / STEMMA QT is mentioned).
- Preserved legacy code filenames and identifiers (such as `boards/picocalc.py`, `boards/cardputer_adv.py`, `boards/uconsole.py`, `picocalc.ps1`) to avoid breaking firmware or CI.

## 6. Landing Page, Platforms, Changelog & Roadmap
- Replaced AI mockup product photos with a real framed screenshot of the cleaned Cloud Studio demo (`/assets/hero-studio.png`).
- Added `/platforms/`, `/changelog/`, `/roadmap/`, `/404.html`, `/robots.txt`, `/sitemap.xml`, `/assets/favicon.svg`, and `/assets/og-card.png` (1200×630).
- Added email-use, no-sharing, and unsubscribe wording to the **Notify at launch** form.

## 7. Professional Polish & Accessibility
- Built a restrained, engineering-grade design system (`/assets/site.css`) with system UI + monospace typography, light and dark themes via CSS variables, consistent nav/footer across all pages, skip links, visible focus states, `prefers-reduced-motion`, and responsive layout down to 360 px.

## 8. PinhDeck Concept Page (`/pinhdeck/`)
- Built `/pinhdeck/` strictly from the owner-provided target specification with the required top concept banner, no prices/dates/buy buttons, accessible inline SVG cross-section stack-ups for both zones (20.4 mm total), Edition A/B finishes, zero third-party network requests, and a labelled placeholder for the unattached 3D viewer (`pinhos-deck-viewer.html`).

## 9. Parametric OpenSCAD Enclosure (`/hardware/`)
- Added `hardware/pinhdeck_enclosure.scad` and `hardware/README.md` implementing the `160 x 92 x 20.4 mm` concept enclosure with `part` selector (`assembly`, `bezel`, `shell`, `battery_door`, `bay_module`), `explode`, port cutouts, `62 x 72 mm` rear bay with 20-pin pogo footprint and magnet pockets, six M2.5 heat-set bosses, and coin-screw battery door recess.
