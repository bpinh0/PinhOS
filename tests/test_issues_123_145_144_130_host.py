import io
import json
import os
import tempfile
import unittest

from boards.cardputer_adv import CardputerAdvBoard, _KEY_MATRIX
from boards.picocalc import PicoCalcBoard
from boards.uconsole import UConsoleBoard
from core.config import ConfigManager
from core.ota import (
    format_ota_version_label,
    is_prerelease_version,
    normalize_ota_channel,
    should_update_for_channel,
    verify_manifest_integrity,
)
from linux.modern_shell.layout import validate_system_card
from linux.modern_shell.server import ModernShellState
from linux.modern_shell.sys_tools import detect_physical_keyboard
from scripts.pinhos_ota import LinuxOtaManager
from ui._menu_adj import step_menu_option


def _tca_raw_byte_for_key(unshifted_name, pressed=True):
    """Reverse-map a physical 4x14 _KEY_MATRIX key name to a TCA8418 FIFO byte."""
    idx = None
    for i, pair in enumerate(_KEY_MATRIX):
        if pair[0] == unshifted_name:
            idx = i
            break
    if idx is None:
        raise ValueError(f"Key not found in _KEY_MATRIX: {unshifted_name}")
    phys_row = idx // 14
    phys_col = idx % 14
    tca_row = phys_col // 2
    tca_col = phys_row + (4 if (phys_col % 2 == 1) else 0)
    raw_idx = tca_row * 10 + tca_col
    code = raw_idx + 1
    return (0x80 | code) if pressed else code


class TestFirstBootAndModernAuth123(unittest.TestCase):
    def test_firstboot_persists_across_reboot_with_auth_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "firstboot.pending")
            with open(marker, "w", encoding="utf-8") as f:
                f.write("pending\n")

            st1 = ModernShellState(storage_root=tmp, dev_mode=True)
            self.assertTrue(st1.get_firstboot_status()["pending"])

            res = st1.complete_firstboot({
                "hostname": "pinhos-cm5",
                "timezone": "Europe/Lisbon",
                "username": "pinhos",
                "auth_enabled": True,
                "password": "my-secret-password",
                "ui_mode": "modern",
                "theme": "obsidian_amber",
                "weather_city": "Porto, Portugal",
                "weather_units": "C",
            })
            self.assertTrue(res["ok"])
            self.assertFalse(os.path.isfile(marker))
            self.assertFalse(st1.get_firstboot_status()["pending"])

            # Verify password hash is NEVER stored in config.json
            with open(os.path.join(tmp, "config.json"), "r", encoding="utf-8") as f:
                raw_cfg = json.load(f)
            self.assertTrue(raw_cfg.get("setup_complete"))
            self.assertNotIn("auth_hash", raw_cfg)
            self.assertNotIn("password_hash", raw_cfg)
            self.assertTrue(os.path.isfile(os.path.join(tmp, "auth.json")))

            # Simulate reboot: brand-new ModernShellState on same storage_root
            st2 = ModernShellState(storage_root=tmp, dev_mode=True)
            self.assertFalse(st2.get_firstboot_status()["pending"])
            auth_st = st2.get_auth_status()
            self.assertTrue(auth_st["enabled"])
            self.assertTrue(auth_st["locked"])
            self.assertEqual(auth_st["username"], "pinhos")

            # Unlock works with correct password
            u_ok = st2.unlock_session("my-secret-password")
            self.assertTrue(u_ok["ok"])
            self.assertFalse(u_ok["locked"])

    def test_auth_bruteforce_pacing_and_manual_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = ModernShellState(storage_root=tmp, dev_mode=True)
            now = [100.0]
            st._now_fn = lambda: now[0]

            cfg_res = st.configure_auth(enabled=False, username="pinhos", password="pw123")
            self.assertTrue(cfg_res["ok"])
            self.assertFalse(cfg_res["enabled"])
            self.assertTrue(cfg_res["has_password"])

            # Manual lock works even when auto-login on boot is enabled
            lk = st.lock_session()
            self.assertTrue(lk["ok"])
            self.assertTrue(lk["locked"])

            # 3 failed attempts trigger 2s backoff
            for _ in range(2):
                r = st.unlock_session("wrong")
                self.assertFalse(r["ok"])
                self.assertEqual(r["retry_after_s"], 0)
            r3 = st.unlock_session("wrong")
            self.assertFalse(r3["ok"])
            self.assertEqual(r3["retry_after_s"], 2)

            # Immediate retry is throttled
            r4 = st.unlock_session("pw123")
            self.assertFalse(r4["ok"])
            self.assertTrue(r4.get("throttled"))

            # After advancing clock past cooldown, valid password unlocks
            now[0] += 3.0
            r5 = st.unlock_session("pw123")
            self.assertTrue(r5["ok"])
            self.assertFalse(r5["locked"])


class TestOtaReleaseChannels145(unittest.TestCase):
    def test_channel_update_resolution(self):
        self.assertEqual(normalize_ota_channel("nightly"), "beta")
        self.assertEqual(normalize_ota_channel("stable"), "stable")
        self.assertTrue(is_prerelease_version("1.2.0-beta.3"))
        self.assertFalse(is_prerelease_version("1.2.0"))

        # Stable ignores pre-releases & same-version build_id bumps
        self.assertFalse(should_update_for_channel("1.2.0-beta.1", "1.1.0", channel="stable"))
        self.assertFalse(should_update_for_channel("1.1.0", "1.1.0", channel="stable", remote_build_id="20261208.1", local_build_id="20261204.1"))
        self.assertTrue(should_update_for_channel("1.2.0", "1.1.0", channel="stable"))

        # Beta accepts pre-releases AND same-version build_id changes
        self.assertTrue(should_update_for_channel("1.2.0-beta.1", "1.1.0", channel="beta"))
        self.assertTrue(should_update_for_channel("1.1.0", "1.1.0", channel="beta", remote_build_id="20261208.1", local_build_id="20261204.1"))
        self.assertEqual(
            format_ota_version_label({"version": "1.2.0-beta.3", "build_id": "20261205.1"}, channel="beta"),
            "v1.2.0-beta.3 (build 20261205.1)",
        )

        ok_s, msg_s = verify_manifest_integrity({"version": "1.2.0-beta.1", "files": []}, current_version="1.1.0", channel="stable")
        self.assertFalse(ok_s)
        self.assertIn("Stable", msg_s)

        ok_b, _ = verify_manifest_integrity({"version": "1.2.0-beta.1", "files": []}, current_version="1.1.0", channel="beta")
        self.assertTrue(ok_b)

    def test_linux_ota_channel_persistence_and_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = LinuxOtaManager(root_prefix=tmp, dry_run=True)
            os.makedirs(mgr.fhs.opt_dir, exist_ok=True)
            with open(os.path.join(mgr.fhs.opt_dir, "version.json"), "w", encoding="utf-8") as f:
                json.dump({"version": "1.1.0", "build_id": "20261204.1"}, f)

            def fake_opener(url_or_req, timeout=10):
                payload = json.dumps({"version": "1.1.0", "build_id": "20261207.9", "release_notes": {"common": ["Dev fix"]}}).encode("utf-8")
                return io.BytesIO(payload)

            chk_stable = mgr.check(manifest_url="https://example.invalid/version.json", channel="stable", opener=fake_opener)
            self.assertTrue(chk_stable["ok"])
            self.assertFalse(chk_stable["update_available"])

            set_res = mgr.set_channel("beta")
            self.assertTrue(set_res["ok"])
            self.assertEqual(mgr.status()["channel"], "beta")

            chk_beta = mgr.check(manifest_url="https://example.invalid/version.json", opener=fake_opener)
            self.assertTrue(chk_beta["ok"])
            self.assertTrue(chk_beta["update_available"])
            self.assertEqual(chk_beta["display_version"], "v1.1.0 (build 20261207.9)")

    def test_mcu_ota_channel_toggle(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(config_path=os.path.join(tmp, "config.json"))
            self.assertEqual(cfg.get("ota_channel"), "stable")
            msg, kind = step_menu_option("ota:channel", 1, PicoCalcBoard({"virtual_only": True}), None, cfg=cfg)
            self.assertEqual(kind, "ok")
            self.assertIn("BETA", msg)
            self.assertEqual(cfg.get("ota_channel"), "beta")


class TestVirtualKeyboard144(unittest.TestCase):
    def test_osk_mode_validation_and_keyboard_detection(self):
        self.assertEqual(validate_system_card({"osk_mode": "on"})["osk_mode"], "on")
        self.assertEqual(validate_system_card({"osk_mode": "off"})["osk_mode"], "off")
        self.assertEqual(validate_system_card({"osk_mode": "invalid"})["osk_mode"], "auto")

        with tempfile.TemporaryDirectory() as tmp:
            sys_in = os.path.join(tmp, "input")
            os.makedirs(os.path.join(sys_in, "input0"))
            with open(os.path.join(sys_in, "input0", "name"), "w", encoding="utf-8") as f:
                f.write("Goodix Capacitive TouchScreen\n")
            res_none = detect_physical_keyboard(sys_input_root=sys_in, dev_by_id_root=os.path.join(tmp, "by-id"))
            self.assertFalse(res_none["has_keyboard"])

            os.makedirs(os.path.join(sys_in, "input1"))
            with open(os.path.join(sys_in, "input1", "name"), "w", encoding="utf-8") as f:
                f.write("ClockworkPi uConsole Keyboard\n")
            res_kbd = detect_physical_keyboard(sys_input_root=sys_in, dev_by_id_root=os.path.join(tmp, "by-id"))
            self.assertTrue(res_kbd["has_keyboard"])
            self.assertIn("ClockworkPi uConsole Keyboard", res_kbd["devices"])


class TestCardputerFnLock130(unittest.TestCase):
    def test_capability_gating_cardputer_only(self):
        cp = CardputerAdvBoard({"virtual_only": True})
        pc = PicoCalcBoard({"virtual_only": True})
        uc = UConsoleBoard({"virtual_only": True})
        self.assertTrue(cp.has_capability("fn_lock"))
        self.assertFalse(pc.has_capability("fn_lock"))
        self.assertFalse(uc.has_capability("fn_lock"))

    def test_fn_lock_key_translation_and_inversion(self):
        cp = CardputerAdvBoard({"virtual_only": True})
        self.assertFalse(cp.fn_lock)

        # Fn Lock OFF: ';' -> ';', Fn + ';' -> 'UP'
        k, _ = cp.decode_tca8418_event(_tca_raw_byte_for_key(";", True))
        self.assertEqual(k, ";")
        cp.decode_tca8418_event(_tca_raw_byte_for_key("FN", True))
        k_fn, _ = cp.decode_tca8418_event(_tca_raw_byte_for_key(";", True))
        self.assertEqual(k_fn, "UP")
        cp.decode_tca8418_event(_tca_raw_byte_for_key("FN", False))

        # Enable Fn Lock via quick shortcut Fn + TAB
        cp.decode_tca8418_event(_tca_raw_byte_for_key("FN", True))
        cp.decode_tca8418_event(_tca_raw_byte_for_key("TAB", True))
        cp.decode_tca8418_event(_tca_raw_byte_for_key("FN", False))
        self.assertTrue(cp.fn_lock)

        # Fn Lock ON: ';', '.', ',', '/' -> UP, DOWN, LEFT, RIGHT without holding Fn
        for raw_k, expected in ((";", "UP"), (".", "DOWN"), (",", "LEFT"), ("/", "RIGHT")):
            got, _ = cp.decode_tca8418_event(_tca_raw_byte_for_key(raw_k, True))
            self.assertEqual(got, expected)

        # Holding Fn while Fn Lock is ON inverts back to punctuation
        cp.decode_tca8418_event(_tca_raw_byte_for_key("FN", True))
        for raw_k in (";", ".", ",", "/"):
            got, _ = cp.decode_tca8418_event(_tca_raw_byte_for_key(raw_k, True))
            self.assertEqual(got, raw_k)
        cp.decode_tca8418_event(_tca_raw_byte_for_key("FN", False))

        # Menu toggle persists fn_lock in ConfigManager
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(config_path=os.path.join(tmp, "config.json"))
            msg, kind = step_menu_option("set:fn_lock", 1, cp, None, cfg=cfg)
            self.assertEqual(kind, "ok")
            self.assertFalse(cp.fn_lock)
            self.assertFalse(cfg.get("fn_lock"))


if __name__ == "__main__":
    unittest.main()
