# PinhOS — Host Unit Tests for Cross-Platform Parity Gate (Issue #114)
# Run on host with: python3 -m unittest tests/test_parity_gate_host.py -v

import json
import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import check_parity as parity_mod


def _clone_minimal_repo(dst):
    """Copy only the files inspected by check_parity into a temp repo for negative tests."""
    for rel in (
        "version.json",
        "core/config.py",
        "firmware/frozen_common.txt",
        "firmware/build_uf2.sh",
        "firmware/build_esp32s3.sh",
        "firmware/frozen/pinhos_boot.py",
        "firmware/frozen_esp32s3/pinhos_cardputer_boot.py",
    ):
        src_p = os.path.join(REPO_ROOT, rel.replace("/", os.sep))
        dst_p = os.path.join(dst, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst_p), exist_ok=True)
        shutil.copy2(src_p, dst_p)

    # Create stub files for every entry listed in frozen_common.txt
    entries = parity_mod.parse_frozen_common(os.path.join(dst, "firmware", "frozen_common.txt"))
    for rel in entries:
        dst_p = os.path.join(dst, rel.replace("/", os.sep))
        if not os.path.exists(dst_p):
            os.makedirs(os.path.dirname(dst_p), exist_ok=True)
            with open(dst_p, "w", encoding="utf-8") as f:
                f.write("# stub\n")


class TestCrossPlatformParityGate(unittest.TestCase):
    def test_real_repo_passes_parity_gate(self):
        errors = parity_mod.run_parity_checks(REPO_ROOT)
        self.assertEqual(errors, [], "Parity gate failed on repo:\n" + "\n".join(errors))

    def test_catches_missing_shared_module_in_frozen_common(self):
        with tempfile.TemporaryDirectory() as tmp:
            _clone_minimal_repo(tmp)
            # Add a new core module without adding it to firmware/frozen_common.txt
            with open(os.path.join(tmp, "core", "new_feature.py"), "w", encoding="utf-8") as f:
                f.write("X = 1\n")
            errors = parity_mod.check_frozen_common(tmp)
            self.assertTrue(
                any("core/new_feature.py" in e for e in errors),
                "Expected missing module error, got: {}".format(errors),
            )

    def test_catches_uconsole_leak_in_frozen_common(self):
        with tempfile.TemporaryDirectory() as tmp:
            _clone_minimal_repo(tmp)
            fc_path = os.path.join(tmp, "firmware", "frozen_common.txt")
            with open(fc_path, "a", encoding="utf-8") as f:
                f.write("\nboards/uconsole.py\n")
            with open(os.path.join(tmp, "boards", "uconsole.py"), "w", encoding="utf-8") as f:
                f.write("# leaked\n")
            errors = parity_mod.check_frozen_common(tmp)
            self.assertTrue(
                any("uconsole" in e.lower() for e in errors),
                "Expected uConsole leak error, got: {}".format(errors),
            )

    def test_catches_esp32s3_firmware_version_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            _clone_minimal_repo(tmp)
            esp_boot = os.path.join(tmp, "firmware", "frozen_esp32s3", "pinhos_cardputer_boot.py")
            with open(esp_boot, "r", encoding="utf-8") as f:
                txt = f.read()
            with open(esp_boot, "w", encoding="utf-8") as f:
                f.write(txt.replace("1.0.3-build-03122026", "0.9.0-stale"))
            errors = parity_mod.check_version_parity(tmp)
            self.assertTrue(
                any("FW_VERSION" in e for e in errors),
                "Expected FW_VERSION drift error, got: {}".format(errors),
            )

    def test_catches_config_os_version_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            _clone_minimal_repo(tmp)
            vj_path = os.path.join(tmp, "version.json")
            with open(vj_path, "r", encoding="utf-8") as f:
                vj = json.load(f)
            vj["version"] = "9.9.9"
            with open(vj_path, "w", encoding="utf-8") as f:
                json.dump(vj, f)
            errors = parity_mod.check_version_parity(tmp)
            self.assertTrue(
                any("DEFAULT_VERSION_MANIFEST" in e for e in errors),
                "Expected config.py version drift error, got: {}".format(errors),
            )


if __name__ == "__main__":
    unittest.main()
