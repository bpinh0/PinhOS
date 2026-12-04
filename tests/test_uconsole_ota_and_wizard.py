# PinhOS — Host Unit Test Suite for uConsole CM5 FHS Layout, First-Boot Wizard & Atomic OTA
# Run on host with: python3 -m unittest tests/test_uconsole_ota_and_wizard.py -v

import io
import json
import os
import sys
import tarfile
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from linux.fhs import (
    BIN_DIR,
    CLI_WRAPPERS,
    ETC_DIR,
    FIRSTBOOT_LOG,
    FIRSTBOOT_PENDING,
    FHSPaths,
    LOG_DIR,
    OPT_DIR,
    OTA_CURRENT_JSON,
    OTA_LOG,
    OTA_PREV_DIR,
    OTA_STAGING_DIR,
    RUN_DIR,
    SHARE_DIR,
    SYSTEMD_DIR,
    VAR_LIB_DIR,
)
from linux.firstboot.wizard import FirstBootWizard, hash_password, verify_password
from scripts.pinhos_ota import LinuxOtaManager, _safe_extract_tar, compute_sha256, verify_sha256


def _make_release_tarball(dest_tar, version, top_dir="PinhOS-release"):
    with tarfile.open(dest_tar, "w:gz") as tf:
        files = {
            f"{top_dir}/version.json": json.dumps({"version": version}).encode("utf-8"),
            f"{top_dir}/main.py": f"# PinhOS {version}\n".encode("utf-8"),
        }
        for name, data in files.items():
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return compute_sha256(dest_tar)


class TestFHSPathsAndFirmwareIsolation(unittest.TestCase):
    def test_fhs_path_constants_and_zero_dev_storage(self):
        self.assertEqual(OPT_DIR, "/opt/pinhos")
        self.assertEqual(BIN_DIR, "/usr/local/bin")
        self.assertEqual(SHARE_DIR, "/usr/local/share/pinhos")
        self.assertEqual(ETC_DIR, "/etc/pinhos")
        self.assertEqual(SYSTEMD_DIR, "/etc/systemd/system")
        self.assertEqual(VAR_LIB_DIR, "/var/lib/pinhos")
        self.assertEqual(OTA_STAGING_DIR, "/var/lib/pinhos/ota/staging")
        self.assertEqual(OTA_PREV_DIR, "/var/lib/pinhos/ota/prev")
        self.assertEqual(OTA_CURRENT_JSON, "/var/lib/pinhos/ota/current.json")
        self.assertEqual(FIRSTBOOT_PENDING, "/var/lib/pinhos/state/firstboot.pending")
        self.assertEqual(LOG_DIR, "/var/log/pinhos")
        self.assertEqual(FIRSTBOOT_LOG, "/var/log/pinhos/firstboot.log")
        self.assertEqual(OTA_LOG, "/var/log/pinhos/ota.log")
        self.assertEqual(RUN_DIR, "/run/pinhos")
        self.assertEqual(set(CLI_WRAPPERS), {"pinhos-ota", "pinhos-firstboot", "pinhos-modern", "pinhos-mode"})

        # No PinhOS app/config/state path may ever live under /dev/
        for val in FHSPaths().as_dict().values():
            self.assertFalse(val.startswith("/dev/"), f"FHS path must not live under /dev: {val}")

    def test_zero_cm5_ota_or_wizard_leak_into_mcu_manifests(self):
        for rel in ("firmware/build_uf2.sh", "firmware/build_esp32s3.sh", "picocalc.ps1"):
            p = os.path.join(REPO_ROOT, rel)
            if os.path.isfile(p):
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    txt = f.read().lower()
                for forbidden in ("pinhos_ota", "firstboot", "build_uconsole_img", "linux/fhs"):
                    self.assertNotIn(forbidden, txt, f"{forbidden!r} leaked into {rel}")


class TestFirstBootWizardLifecycle(unittest.TestCase):
    def test_firstboot_marker_config_auth_hash_and_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            wiz = FirstBootWizard(root_prefix=tmp, dry_run=True)
            wiz.fhs.ensure_dirs()
            with open(wiz.fhs.firstboot_pending, "w", encoding="utf-8") as f:
                f.write("pending\n")
            self.assertTrue(wiz.is_pending())

            res = wiz.apply_settings(
                hostname="uconsole-field-01",
                timezone="Europe/Lisbon",
                username="pinhos",
                auth_enabled=True,
                password="s3cr3t-field-pass",
                wifi_ssid="LabNet",
                wifi_psk="pass1234",
                ui_mode="modern",
                theme="obsidian_amber",
                start_service=True,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["marker_removed"])
            self.assertFalse(wiz.is_pending())
            self.assertEqual(res["ui_mode"], "modern")
            self.assertEqual(res["theme"], "obsidian_amber")
            self.assertEqual(res["service"], "pinhos-uconsole-modern.service")

            # Verify /etc/pinhos/pinhos.conf & PBKDF2 password verification
            with open(res["etc_conf"], "r", encoding="utf-8") as f:
                etc_cfg = json.load(f)
            self.assertEqual(etc_cfg["hostname"], "uconsole-field-01")
            self.assertTrue(etc_cfg["auth"]["enabled"])
            self.assertTrue(verify_password("s3cr3t-field-pass", etc_cfg["auth"]["password_hash"]))
            self.assertFalse(verify_password("wrong-pass", etc_cfg["auth"]["password_hash"]))

            # Verify user config.json and /var/log/pinhos/firstboot.log
            with open(res["user_cfg"], "r", encoding="utf-8") as f:
                ucfg = json.load(f)
            self.assertEqual(ucfg["ui_mode"], "modern")
            self.assertEqual(ucfg["theme"], "obsidian_amber")
            self.assertTrue(os.path.isfile(wiz.fhs.firstboot_log))


class TestLinuxOtaAtomicApplyAndRollback(unittest.TestCase):
    def test_sha256_verification_and_tar_traversal_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            tar_ok = os.path.join(tmp, "ok.tar.gz")
            digest = _make_release_tarball(tar_ok, "1.1.0")
            self.assertTrue(verify_sha256(tar_ok, digest)[0])
            self.assertFalse(verify_sha256(tar_ok, "0" * 64)[0])
            self.assertFalse(verify_sha256(tar_ok, "short")[0])

            # Malicious tar with ../ traversal must raise ValueError
            bad_tar = os.path.join(tmp, "bad.tar.gz")
            with tarfile.open(bad_tar, "w:gz") as tf:
                ti = tarfile.TarInfo(name="../escape.txt")
                ti.size = 4
                tf.addfile(ti, io.BytesIO(b"evil"))
            with self.assertRaises(ValueError):
                _safe_extract_tar(bad_tar, os.path.join(tmp, "stage"))

    def test_atomic_apply_preserves_etc_and_home_and_rolls_back_on_unhealthy(self):
        with tempfile.TemporaryDirectory() as tmp:
            fhs = FHSPaths(root_prefix=tmp)
            fhs.ensure_dirs()

            # Seed v1.0.0 in /opt/pinhos, admin config in /etc/pinhos, user notes in /home/pinhos
            with open(os.path.join(fhs.opt_dir, "version.json"), "w", encoding="utf-8") as f:
                json.dump({"version": "1.0.0"}, f)
            with open(os.path.join(fhs.opt_dir, "main.py"), "w", encoding="utf-8") as f:
                f.write("# PinhOS 1.0.0\n")

            etc_conf = os.path.join(fhs.etc_dir, "pinhos.conf")
            with open(etc_conf, "w", encoding="utf-8") as f:
                f.write('{"custom_admin": true}\n')
            user_notes = os.path.join(tmp, "home", "pinhos", ".local", "share", "pinhos", "notes.txt")
            os.makedirs(os.path.dirname(user_notes), exist_ok=True)
            with open(user_notes, "w", encoding="utf-8") as f:
                f.write("keep my notes\n")

            # 1. Valid v1.1.0 OTA apply succeeds
            tar_110 = os.path.join(tmp, "pinhos-1.1.0.tar.gz")
            sha_110 = _make_release_tarball(tar_110, "1.1.0")
            mgr_ok = LinuxOtaManager(root_prefix=tmp, service_restart_fn=lambda: True, dry_run=True)
            res_ok = mgr_ok.apply(tar_110, sha_110)
            self.assertTrue(res_ok["ok"])
            self.assertEqual(res_ok["version"], "1.1.0")
            self.assertEqual(mgr_ok.get_installed_version(), "1.1.0")
            self.assertTrue(os.path.isdir(fhs.ota_prev_dir))

            # /etc/pinhos and /home/pinhos untouched
            with open(etc_conf, "r", encoding="utf-8") as f:
                self.assertIn("custom_admin", f.read())
            with open(user_notes, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "keep my notes\n")

            # 2. Bad SHA-256 rejected before touching /opt/pinhos
            res_bad_sha = mgr_ok.apply(tar_110, "f" * 64)
            self.assertFalse(res_bad_sha["ok"])
            self.assertFalse(res_bad_sha["rolled_back"])

            # 3. Simulated post-swap health-check failure triggers automatic rollback to v1.1.0
            tar_120 = os.path.join(tmp, "pinhos-1.2.0-broken.tar.gz")
            sha_120 = _make_release_tarball(tar_120, "1.2.0-broken")
            mgr_fail = LinuxOtaManager(
                root_prefix=tmp,
                service_restart_fn=lambda: True,
                health_check_fn=lambda _opt: False,
                dry_run=True,
            )
            res_rb = mgr_fail.apply(tar_120, sha_120)
            self.assertFalse(res_rb["ok"])
            self.assertTrue(res_rb["rolled_back"])
            self.assertEqual(mgr_fail.get_installed_version(), "1.1.0")

            with open(fhs.ota_log, "r", encoding="utf-8") as f:
                log_txt = f.read()
            self.assertIn("APPLY_OK version=1.1.0", log_txt)
            self.assertIn("ROLLBACK_OK version=1.1.0", log_txt)

    def test_unified_version_and_per_platform_release_notes(self):
        from core.ota import format_release_notes

        with open(os.path.join(REPO_ROOT, "version.json"), "r", encoding="utf-8") as f:
            ver = json.load(f)
        self.assertEqual(ver["version"], "1.1.0")
        self.assertIn("release_notes", ver)

        for bid, expected_substr in (
            ("picocalc", "No PicoCalc-specific"),
            ("cardputer_adv", "No Cardputer-Adv"),
            ("uconsole", "uConsole CM5"),
        ):
            lines = format_release_notes(ver, board_id=bid, max_lines=5, max_cols=48)
            self.assertTrue(lines, f"Expected release notes for {bid}")
            self.assertTrue(any(expected_substr in ln for ln in lines), f"Missing {expected_substr!r} in {lines}")

    def test_guarded_apt_check_apply_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            dpkg_state = {
                "openssl": "3.0.11-1",
                "curl": "7.88.1-10",
                "clockworkpi-cm5-kernel": "6.6.51-1",
                "linux-image-rpi-2712": "6.6.51-1",
            }

            def _fake_runner(argv, timeout=120, env=None):
                calls.append(list(argv))
                if argv[:2] == ["apt-get", "update"]:
                    return 0, "", ""
                if argv[:2] == ["apt", "list"]:
                    return 0, (
                        "Listing... Done\n"
                        "openssl/stable-security 3.0.13-1 arm64 [upgradable from: 3.0.11-1]\n"
                        "clockworkpi-cm5-kernel/stable 6.6.60-1 arm64 [upgradable from: 6.6.51-1]\n"
                    ), ""
                if argv[:2] == ["dpkg-query", "-W"]:
                    return 0, "\n".join(f"{k}\t{v}" for k, v in sorted(dpkg_state.items())) + "\n", ""
                if argv[:2] == ["apt-mark", "hold"]:
                    return 0, "held\n", ""
                if argv[:2] == ["apt-get", "upgrade"]:
                    dpkg_state["openssl"] = "3.0.13-1"
                    return 0, "Upgraded openssl\n", ""
                if argv[:3] == ["apt-get", "install", "-y"] and "--allow-downgrades" in argv:
                    for spec in argv[4:]:
                        pkg, ver = spec.split("=", 1)
                        dpkg_state[pkg] = ver
                    return 0, "Downgraded\n", ""
                return 1, "", "unexpected cmd"

            mgr = LinuxOtaManager(root_prefix=tmp, cmd_runner=_fake_runner, dry_run=True)

            # 1. apt_check filters out held hardware packages
            chk = mgr.apt_check()
            self.assertTrue(chk["ok"])
            self.assertEqual(chk["count"], 1)
            self.assertEqual(chk["packages"][0]["name"], "openssl")
            self.assertIn("clockworkpi-cm5-kernel", chk["held_hardware"])

            # 2. apt_apply holds hardware packages, snapshots dpkg versions, and upgrades openssl
            app = mgr.apt_apply()
            self.assertTrue(app["ok"])
            self.assertEqual(app["upgraded_count"], 1)
            self.assertTrue(os.path.isfile(mgr.apt_snapshot_path))
            hold_calls = [c for c in calls if c[:2] == ["apt-mark", "hold"]]
            self.assertEqual(len(hold_calls), 1)
            self.assertIn("clockworkpi-cm5-kernel", hold_calls[0])
            self.assertIn("linux-image-rpi-2712", hold_calls[0])

            # 3. apt_rollback downgrades openssl back to 3.0.11-1
            rb = mgr.apt_rollback()
            self.assertTrue(rb["ok"])
            self.assertEqual(rb["downgraded_count"], 1)
            self.assertEqual(dpkg_state["openssl"], "3.0.11-1")

    def test_modern_shell_apt_confirmation_gate_and_systemd_fallback(self):
        from boards.uconsole import UConsoleBoard
        from linux.modern_shell.server import ModernShellState

        with tempfile.TemporaryDirectory() as tmp:
            board = UConsoleBoard({"virtual_only": True, "storage_root": tmp})
            board.init()
            st = ModernShellState(board=board, storage_root=tmp)
            invoked = []
            st.ota_runner = lambda subcmd: (invoked.append(subcmd) or {"ok": True, "subcmd": subcmd})

            # Unconfirmed apt-apply must be rejected without calling pinhos-ota
            r_no = st.apply_apt_security(confirmed=False)
            self.assertFalse(r_no["ok"])
            self.assertEqual(invoked, [])

            # Confirmed apt-apply & 1-click apply/rollback delegate cleanly
            self.assertTrue(st.apply_apt_security(confirmed=True)["ok"])
            self.assertTrue(st.apply_ota_update()["ok"])
            self.assertTrue(st.rollback_ota_update()["ok"])
            self.assertEqual(invoked, ["apt-apply", "apply", "rollback"])

        # Verify OnFailure fallback unit + no Plymouth deadlock + scoped sudoers rule exist in repo
        with open(os.path.join(REPO_ROOT, "linux", "systemd", "pinhos-uconsole-modern.service"), "r", encoding="utf-8") as f:
            mod_svc = f.read()
        self.assertIn("OnFailure=pinhos-uconsole-fallback.service", mod_svc)
        self.assertNotIn("plymouth-quit-wait.service", mod_svc)
        self.assertTrue(os.path.isfile(os.path.join(REPO_ROOT, "linux", "systemd", "pinhos-uconsole-fallback.service")))
        with open(os.path.join(REPO_ROOT, "firmware", "build_uconsole_img.sh"), "r", encoding="utf-8") as f:
            img_sh = f.read()
        self.assertIn("/etc/sudoers.d/pinhos-ota", img_sh)
        self.assertIn("plymouth-set-default-theme", img_sh)
        self.assertIn("vt.global_cursor_default=0", img_sh)
        self.assertIn("getty@tty2.service", img_sh)

        # Verify Plymouth boot splash assets exist and logo/bars are valid PNGs (Issue #134)
        ply_dir = os.path.join(REPO_ROOT, "linux", "plymouth", "pinhos")
        self.assertTrue(os.path.isfile(os.path.join(ply_dir, "pinhos.plymouth")))
        self.assertTrue(os.path.isfile(os.path.join(ply_dir, "pinhos.script")))
        for png_name in ("logo.png", "bar_track.png", "bar_fill.png"):
            p = os.path.join(ply_dir, png_name)
            self.assertTrue(os.path.isfile(p), f"Missing Plymouth asset: {png_name}")
            with open(p, "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n", f"Invalid PNG header: {png_name}")


if __name__ == "__main__":
    unittest.main()
