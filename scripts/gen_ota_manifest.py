#!/usr/bin/env python3
"""Generate SHA-256 verified release_manifest.json for PinhOS GitHub OTA (core/ota.py)."""

import hashlib
import json
import os

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# Canonical SD-resident OTA asset list (never overwrites FrozenCore main.py shim)
OTA_FILES = (
    "LICENSE",
    "NOTICE",
    "store_index.json",
    "web/static/index.html",
    "web/static/style.css",
    "web/static/app.js",
    "themes/cyber_amber.json",
    "themes/obsidian_amber.json",
    "themes/phosphor_green.json",
    "themes/arctic_daylight.json",
    "themes/synthwave_pulse.json",
    "tools/shell.py",
    "tools/_shell_cmds.py",
    "tools/editor.py",
    "tools/files.py",
    "tools/net_tools.py",
    "tools/uart_term.py",
    "tools/sysmon.py",
    "apps/hello_world.py",
    "apps/matrix_deck.py",
    "apps/wifi_spectrum.py",
    "apps/audio_player.py",
    "apps/quick_calc.py",
    "version.json",
)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            ch = f.read(4096)
            if not ch:
                break
            h.update(ch)
    return h.hexdigest()


def main():
    with open(os.path.join(REPO_ROOT, "version.json"), "r", encoding="utf-8") as f:
        ver_data = json.load(f)

    entries = []
    for rel in OTA_FILES:
        full = os.path.join(REPO_ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(full):
            raise FileNotFoundError("Missing OTA file: " + rel)
        entries.append({
            "path": rel,
            "sha256": sha256_file(full),
        })

    manifest = {
        "schema_version": 1,
        "version": str(ver_data["version"]),
        "build_id": str(ver_data.get("build_id", "")),
        "firmware_version": str(ver_data.get("firmware_version", "")),
        "files": entries,
    }
    out_path = os.path.join(REPO_ROOT, "release_manifest.json")
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")
    print("Generated {} ({} files, {} bytes)".format(out_path, len(entries), os.path.getsize(out_path)))


if __name__ == "__main__":
    main()
