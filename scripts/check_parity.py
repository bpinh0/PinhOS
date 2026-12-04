#!/usr/bin/env python3
"""
PinhOS Cross-Platform Parity Gate (Issue #114).

Enforces structural & version parity across:
  - RP2350 PicoCalc (.uf2)
  - ESP32-S3 Cardputer-Adv (.bin)
  - ClockworkPi uConsole CM5 (Linux)

Run locally or in CI:
    python3 scripts/check_parity.py
"""

import json
import os
import re
import sys

SHARED_PACKAGES = ("core", "ui", "net", "web")
REQUIRED_SHARED_BOARDS = (
    "boards/__init__.py",
    "boards/base.py",
    "boards/hid.py",
)
FORBIDDEN_BOARD_DRIVERS = (
    "boards/picocalc.py",
    "boards/cardputer_adv.py",
    "boards/_audio_viper.py",
    "boards/generic_spi.py",
)
FORBIDDEN_SUBSTRINGS = (
    "uconsole",
    "modern_shell",
    "firstboot",
)


def parse_frozen_common(path):
    """Return ordered list of non-comment, non-blank relative paths from frozen_common.txt."""
    entries = []
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            entries.append(line.replace("\\", "/"))
    return entries


def check_frozen_common(repo_root):
    errors = []
    manifest_path = os.path.join(repo_root, "firmware", "frozen_common.txt")
    if not os.path.isfile(manifest_path):
        return ["Missing shared frozen manifest: firmware/frozen_common.txt"]

    entries = parse_frozen_common(manifest_path)
    seen = set()
    for rel in entries:
        if rel in seen:
            errors.append("Duplicate entry in firmware/frozen_common.txt: {}".format(rel))
        seen.add(rel)

        low = rel.lower()
        if low.startswith("linux/") or any(tok in low for tok in FORBIDDEN_SUBSTRINGS):
            errors.append("Forbidden Linux/uConsole module in firmware/frozen_common.txt: {}".format(rel))
        if rel in FORBIDDEN_BOARD_DRIVERS:
            errors.append("Board-specific driver must not be in firmware/frozen_common.txt: {}".format(rel))

        full = os.path.join(repo_root, rel.replace("/", os.sep))
        if not os.path.isfile(full):
            errors.append("Entry in firmware/frozen_common.txt does not exist on disk: {}".format(rel))

    for req in REQUIRED_SHARED_BOARDS:
        if req not in seen:
            errors.append("Required shared HAL module missing from firmware/frozen_common.txt: {}".format(req))

    for pkg in SHARED_PACKAGES:
        pkg_dir = os.path.join(repo_root, pkg)
        if not os.path.isdir(pkg_dir):
            errors.append("Expected shared package directory missing: {}/".format(pkg))
            continue
        for fname in sorted(os.listdir(pkg_dir)):
            if not fname.endswith(".py"):
                continue
            rel = "{}/{}".format(pkg, fname)
            if rel not in seen:
                errors.append("Shared module missing from firmware/frozen_common.txt: {}".format(rel))

    return errors


def check_mcu_build_scripts(repo_root):
    errors = []
    uf2_path = os.path.join(repo_root, "firmware", "build_uf2.sh")
    esp_path = os.path.join(repo_root, "firmware", "build_esp32s3.sh")

    for label, p in (("firmware/build_uf2.sh", uf2_path), ("firmware/build_esp32s3.sh", esp_path)):
        if not os.path.isfile(p):
            errors.append("Missing MCU build script: {}".format(label))
            continue
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        low = txt.lower()
        if "frozen_common.txt" not in txt:
            errors.append("{} must consume firmware/frozen_common.txt".format(label))
        if 'cp -f "${REPO_ROOT}/${pkg}/"*.py' in txt or "for pkg in boards core ui net web; do" in txt:
            errors.append("{} still uses blind package *.py glob instead of frozen_common.txt".format(label))
        for tok in FORBIDDEN_SUBSTRINGS:
            if tok in low:
                errors.append("{} contains forbidden Linux/CM5 reference {!r}".format(label, tok))

    if os.path.isfile(uf2_path):
        with open(uf2_path, "r", encoding="utf-8", errors="ignore") as f:
            uf2_txt = f.read()
        if "boards/picocalc.py" not in uf2_txt:
            errors.append("firmware/build_uf2.sh must explicitly stage boards/picocalc.py")
        if "boards/cardputer_adv.py" in uf2_txt:
            errors.append("firmware/build_uf2.sh must not stage boards/cardputer_adv.py")

    if os.path.isfile(esp_path):
        with open(esp_path, "r", encoding="utf-8", errors="ignore") as f:
            esp_txt = f.read()
        if "boards/cardputer_adv.py" not in esp_txt:
            errors.append("firmware/build_esp32s3.sh must explicitly stage boards/cardputer_adv.py")
        if "boards/picocalc.py" in esp_txt or "boards/_audio_viper.py" in esp_txt:
            errors.append("firmware/build_esp32s3.sh must not reference PicoCalc RP2350 drivers")

    return errors


def _extract_regex(path, pattern, label):
    if not os.path.isfile(path):
        return None, "Missing file for {}: {}".format(label, path)
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        txt = f.read()
    m = re.search(pattern, txt, re.MULTILINE)
    if not m:
        return None, "Could not find {} in {}".format(label, path)
    return m.group(1), None


def check_version_parity(repo_root):
    errors = []
    vj_path = os.path.join(repo_root, "version.json")
    if not os.path.isfile(vj_path):
        return ["Missing version.json"]

    try:
        with open(vj_path, "r", encoding="utf-8") as f:
            vj = json.load(f)
    except Exception as exc:
        return ["Invalid version.json: {}".format(exc)]

    os_ver = str(vj.get("version", "")).strip()
    fw_ver = str(vj.get("firmware_version", "")).strip()
    if not os_ver:
        errors.append("version.json missing non-empty 'version'")
    if not fw_ver:
        errors.append("version.json missing non-empty 'firmware_version'")

    cfg_path = os.path.join(repo_root, "core", "config.py")
    cfg_ver, err = _extract_regex(
        cfg_path,
        r'DEFAULT_VERSION_MANIFEST\s*=\s*\{[\s\S]*?"version"\s*:\s*"([^"]+)"',
        'DEFAULT_VERSION_MANIFEST["version"]',
    )
    if err:
        errors.append(err)
    elif os_ver and cfg_ver != os_ver:
        errors.append(
            "Version drift: core/config.py DEFAULT_VERSION_MANIFEST['version']={!r} != version.json {!r}".format(
                cfg_ver, os_ver
            )
        )

    rp2_boot = os.path.join(repo_root, "firmware", "frozen", "pinhos_boot.py")
    uf2_ver, err = _extract_regex(rp2_boot, r'^UF2_VERSION\s*=\s*"([^"]+)"', "UF2_VERSION")
    if err:
        errors.append(err)
    elif fw_ver and uf2_ver != fw_ver:
        errors.append(
            "Firmware version drift: firmware/frozen/pinhos_boot.py UF2_VERSION={!r} != version.json {!r}".format(
                uf2_ver, fw_ver
            )
        )
    _, err = _extract_regex(rp2_boot, r'^(FROZEN_CORE\s*=\s*True)\b', "FROZEN_CORE = True")
    if err:
        errors.append(err)

    esp_boot = os.path.join(repo_root, "firmware", "frozen_esp32s3", "pinhos_cardputer_boot.py")
    esp_ver, err = _extract_regex(esp_boot, r'^FW_VERSION\s*=\s*"([^"]+)"', "FW_VERSION")
    if err:
        errors.append(err)
    elif fw_ver and esp_ver != fw_ver:
        errors.append(
            "Firmware version drift: firmware/frozen_esp32s3/pinhos_cardputer_boot.py FW_VERSION={!r} != version.json {!r}".format(
                esp_ver, fw_ver
            )
        )
    _, err = _extract_regex(esp_boot, r'^(FROZEN_CORE\s*=\s*True)\b', "FROZEN_CORE = True")
    if err:
        errors.append(err)

    return errors


def run_parity_checks(repo_root):
    errors = []
    errors.extend(check_frozen_common(repo_root))
    errors.extend(check_mcu_build_scripts(repo_root))
    errors.extend(check_version_parity(repo_root))
    return errors


def main():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    errors = run_parity_checks(repo_root)
    if errors:
        print("[PARITY GATE FAILED] {} issue(s) found:".format(len(errors)))
        for e in errors:
            print("  - " + e)
        return 1

    entries = parse_frozen_common(os.path.join(repo_root, "firmware", "frozen_common.txt"))
    with open(os.path.join(repo_root, "version.json"), "r", encoding="utf-8") as f:
        vj = json.load(f)
    print(
        "[PARITY GATE OK] {} shared frozen modules synced across RP2350 & ESP32-S3 | OS v{} | FW {}".format(
            len(entries), vj.get("version"), vj.get("firmware_version")
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
