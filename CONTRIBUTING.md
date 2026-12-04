# Contributing to PinhOS

Thank you for your interest in contributing to **PinhOS**!

## Pull Requests
1. Fork the repository and create a feature or fix branch off `main`.
2. Respect the project's technical constraints:
   - No full-screen Python framebuffers; stream file I/O in `<= 1 KB` chunks.
   - Zero hardcoded GPIO pins outside `boards/`.
   - Ensure all on-device self-test gates pass (`.\picocalc.ps1 test`).
3. Open a Pull Request targeting `main` with a clear description of your changes.

## Cross-Platform Parity Rule
PinhOS targets three hardware platforms from a single unified codebase and version number:
- **ClockworkPi PicoCalc** (RP2350, `320×320`, MicroPython `.uf2`)
- **M5Stack Cardputer-Adv** (ESP32-S3, `240×135`, MicroPython `.bin`)
- **ClockworkPi uConsole CM5** (Linux ARM64, `1280×720`, CPython + `MODERN` shell)

Every PR touching shared OS modules or release metadata must follow these rules:
1. **Shared Frozen Core (`firmware/frozen_common.txt`):** Every `.py` module added under `core/`, `ui/`, `net/`, or `web/` **must** be registered in `firmware/frozen_common.txt` so both `firmware/build_uf2.sh` and `firmware/build_esp32s3.sh` freeze it identically.
2. **Strict Target Isolation:** Board-specific drivers (`boards/picocalc.py`, `boards/cardputer_adv.py`, `boards/_audio_viper.py`) belong only in their respective MCU builder. Linux/CM5 modules (`boards/uconsole.py`, `boards/_uconsole_*.py`, `linux/*`) must **never** enter `firmware/frozen_common.txt` or either MCU firmware script.
3. **Unified Versioning & Release Notes:** All platforms always share the same OS `version` in `version.json` (synced with `core/config.py`), with per-board `release_notes` (`common`, `picocalc`, `cardputer_adv`, `uconsole`) explaining what changed on each target. Use `scripts/stamp_release.ps1` and `python3 scripts/gen_ota_manifest.py` when cutting a release.
4. **Local & CI Verification:** Run `python3 scripts/check_parity.py` and `python3 -m unittest discover -s tests -p "test_*.py" -v` before opening a PR.

## Contributor License Terms
By submitting a Pull Request, patch, or other contribution to this repository, you represent that you have the right to submit it and you grant **Bruno Pinho (`bpinh0`)** a perpetual, worldwide, non-exclusive, royalty-free, irrevocable copyright and patent license to use, modify, sublicense, distribute, and commercially license your contribution as part of PinhOS (under both the [PolyForm Noncommercial License 1.0.0](LICENSE) and any future commercial or alternative licenses).
