# PinhOS Phase 6 — Host Unit Test Suite for BLE 5.2 HID Host & Peripherals
# Run on host with: python3 -m unittest tests/test_ble_host.py

import json
import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from boards.base import BoardBase, MOD_NONE, MOD_SHIFT, MOD_CTRL, MOD_ALT, MOD_META
from core.theme import ThemeManager
from ui.engine import UIEngine
from ui.widgets import StatusBar, ListMenu, FooterBar
from tests.selftest_p6 import _MockBleRadio, _make_adv


class _MockBoard(BoardBase):
    """Minimal in-memory BoardBase for host unit testing."""

    id = "mock"
    name = "Mock PicoCalc"

    def __init__(self):
        super().__init__()
        self.draws = []
        self.texts = []
        self.init()

    def fill(self, color=0):
        self.draws.append(("fill", color))

    def fill_rect(self, x, y, w, h, color):
        self.draws.append(("fill_rect", x, y, w, h, color))

    def rect(self, x, y, w, h, color):
        self.draws.append(("rect", x, y, w, h, color))

    def text(self, s, x, y, color=15):
        self.texts.append((str(s), x, y, color))

    def blit(self, buf, x, y, w, h, fmt="RGB565"):
        return True

    def is_sd_mounted(self, mount_point="/sd"):
        return False

    def mount_sd(self, mount_point="/sd", retries=3):
        return False

    def unmount_sd(self, mount_point="/sd"):
        return True


class _MockWdt:
    def __init__(self):
        self.feeds = 0

    def feed(self):
        self.feeds += 1


class TestBleHidMultiplexer(unittest.TestCase):
    def setUp(self):
        self.board = _MockBoard()

    def test_keyboard_reports_modifiers_specials_and_ascii(self):
        # Lowercase 'a', uppercase 'Z' (Shift), Ctrl+C, Alt+x
        self.board.push_ble_hid_keyboard(bytes([0x00, 0, 0x04, 0, 0, 0, 0, 0]))
        self.assertEqual(self.board.read_key(), "a")
        self.assertEqual(self.board.get_modifiers(), MOD_NONE)

        self.board.push_ble_hid_keyboard(bytes([0x02, 0, 0x1D, 0, 0, 0, 0, 0]))
        self.assertEqual(self.board.read_key(), "Z")
        self.assertTrue(self.board.get_modifiers() & MOD_SHIFT)

        self.board.push_ble_hid_keyboard(bytes([0x01, 0, 0x06, 0, 0, 0, 0, 0]))
        self.assertEqual(self.board.read_key(), "C")
        self.assertTrue(self.board.get_modifiers() & MOD_CTRL)

        self.board.push_ble_hid_keyboard(bytes([0x04, 0, 0x1B, 0, 0, 0, 0, 0]))
        self.assertEqual(self.board.read_key(), "x")
        self.assertTrue(self.board.get_modifiers() & MOD_ALT)

        # Arrows, ENTER, ESC, BACKSPACE, TAB, F1..F5
        seq = [
            (0x52, "UP"), (0x51, "DOWN"), (0x50, "LEFT"), (0x4F, "RIGHT"),
            (0x28, "ENTER"), (0x29, "ESC"), (0x2A, "BACKSPACE"), (0x2B, "TAB"),
            (0x3A, "F1"), (0x3B, "F2"), (0x3C, "F3"), (0x3D, "F4"), (0x3E, "F5"),
        ]
        for usage, expected in seq:
            self.board.push_ble_hid_keyboard(bytes([0x00, 0, usage, 0, 0, 0, 0, 0]))
            self.board.push_ble_hid_keyboard(bytes([0x00, 0, 0x00, 0, 0, 0, 0, 0]))
            self.assertEqual(self.board.read_key(), expected)

    def test_barcode_scanner_burst_and_mouse_deltas(self):
        # Rapid barcode burst: "12345" + ENTER
        usages = [0x1E, 0x1F, 0x20, 0x21, 0x22, 0x28]
        for u in usages:
            self.board.push_ble_hid_keyboard(bytes([0x00, 0, u, 0, 0, 0, 0, 0]))
            self.board.push_ble_hid_keyboard(bytes([0x00, 0, 0x00, 0, 0, 0, 0, 0]))
        out = [self.board.read_key() for _ in range(6)]
        self.assertEqual(out, ["1", "2", "3", "4", "5", "ENTER"])

        # Trackball / mouse report: left+right buttons (0x03), dx=-10 (0xF6), dy=20 (0x14), wheel=-1 (0xFF)
        cnt = self.board.push_ble_hid_mouse(bytes([0x03, 0xF6, 0x14, 0xFF]))
        self.assertEqual(cnt, 1)
        evt = self.board.get_event()
        self.assertEqual(evt["type"], "pointer")
        self.assertEqual(evt["dx"], -10)
        self.assertEqual(evt["dy"], 20)
        self.assertEqual(evt["wheel"], -1)
        self.assertEqual(evt["buttons"], 3)

    def test_disconnect_clears_held_modifiers_immediately(self):
        self.board.push_ble_hid_keyboard(bytes([0x07, 0, 0x04, 0, 0, 0, 0, 0]))  # Ctrl+Shift+Alt
        self.assertEqual(self.board.get_modifiers(), MOD_CTRL | MOD_SHIFT | MOD_ALT)
        self.board.clear_ble_input()
        self.assertEqual(self.board.get_modifiers(), MOD_NONE)
        # Re-pressing 'a' (0x04) after reset must emit again (not stuck in _pressed set)
        self.board.push_ble_hid_keyboard(bytes([0x00, 0, 0x04, 0, 0, 0, 0, 0]))
        self.assertEqual(self.board.read_key(), "a")
        self.assertEqual(self.board.get_modifiers(), MOD_NONE)


class TestBleManagerAndPersistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ble_path = os.path.join(self.tmp.name, "ble.json")
        self.board = _MockBoard()
        self.wdt = _MockWdt()
        sys.modules["__pinhos_wdt__"] = self.wdt

    def tearDown(self):
        sys.modules.pop("__pinhos_wdt__", None)
        self.tmp.cleanup()

    def test_scan_connect_bond_persistence_and_watchdog_feeding(self):
        from net.ble import BleManager, STATE_OFF, STATE_IDLE, STATE_CONNECTED, MAX_BONDS

        adv_kb = (1, b"\xAA\xBB\xCC\xDD\xEE\x01", 0, -50, _make_adv("Keychron K3", 0x1812, 0x03C1))
        adv_non = (0, b"\x11\x22\x33\x44\x55\x66", 0, -35, _make_adv("Beacon", 0x180F, 0x0000))
        radio = _MockBleRadio(adv_items=[adv_non, adv_kb])
        ble = BleManager(cfg_path=self.ble_path, board=self.board, ble_iface=radio)
        self.assertEqual(ble.state, STATE_OFF)

        found = ble.scan(duration_ms=1000, hid_only=True)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["mac"], "AA:BB:CC:DD:EE:01")
        self.assertNotIn("net._ble_scan", sys.modules)
        self.assertEqual(ble.state, STATE_IDLE)

        ok, _msg = ble.connect("AA:BB:CC:DD:EE:01", addr_type=1, name="Keychron K3", kind="kb")
        self.assertTrue(ok)
        self.assertEqual(ble.state, STATE_CONNECTED)
        self.assertTrue(os.path.exists(self.ble_path))
        self.assertLessEqual(os.path.getsize(self.ble_path), 1024)
        self.assertGreater(self.wdt.feeds, 0)

        # Notification injects directly into board.read_key() via registered _ble_pump
        radio.emit_notify(12, bytes([0x02, 0, 0x05, 0, 0, 0, 0, 0]))  # Shift + B
        self.assertEqual(self.board.read_key(), "B")
        self.assertTrue(self.board.get_modifiers() & MOD_SHIFT)

        # Disconnect immediately clears BLE-held modifiers
        radio.emit_disconnect()
        self.assertEqual(ble.state, STATE_IDLE)
        self.assertEqual(self.board.get_modifiers(), MOD_NONE)

        # Corruption tolerance + bounded MAX_BONDS
        with open(self.ble_path, "w") as f:
            f.write("not valid json {{{")
        self.assertEqual(ble.list_bonds(), [])
        for i in range(MAX_BONDS + 4):
            self.assertTrue(ble.add_bond("AA:BB:CC:DD:EE:{:02X}".format(i), 1, "LongKeyboardName{}".format(i), "kb"))
        self.assertEqual(len(ble.list_bonds()), MAX_BONDS)
        self.assertLessEqual(os.path.getsize(self.ble_path), 1024)

        self.assertTrue(ble.forget_bond("AA:BB:CC:DD:EE:09"))
        self.assertEqual(len(ble.list_bonds()), MAX_BONDS - 1)
        ble.disable()
        self.assertEqual(ble.state, STATE_OFF)

    def test_coex_scan_window_narrows_when_wifi_or_web_active(self):
        import net._ble_scan as sc
        from core.memutil import unload_module
        try:
            p_idle = sc.select_coex_scan_params(wifi_active=False, softap_active=False, web_active=False)
            p_wifi = sc.select_coex_scan_params(wifi_active=True, softap_active=False, web_active=False)
            p_web = sc.select_coex_scan_params(wifi_active=True, softap_active=False, web_active=True)
            self.assertGreater(p_idle["window_us"], p_wifi["window_us"])
            self.assertGreater(p_wifi["window_us"], p_web["window_us"])
            self.assertLessEqual(p_web["window_us"], p_web["interval_us"])
        finally:
            unload_module("net._ble_scan")
            self.assertNotIn("net._ble_scan", sys.modules)


class TestBleUiAndInvariants(unittest.TestCase):
    def test_statusbar_ble_badge_gui_and_tui(self):
        board = _MockBoard()
        tm = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=board)
        tm.apply("obsidian_amber", persist=False)
        ui = UIEngine(board=board, theme_manager=tm)

        for mode in ("gui", "tui"):
            ui.set_mode(mode, persist=False)
            sb = StatusBar(0, 0, 320, 20, title="PinhOS", ble_state="OFF")
            board.texts.clear()
            sb.draw(ui.backend, ui.theme, force=True)
            self.assertFalse(any(t[0] == "BLE" for t in board.texts), "BLE badge should be hidden when OFF")

            for st in ("CONNECTED", "SCANNING", "CONNECTING", "IDLE"):
                board.texts.clear()
                sb.update(ble_state=st)
                sb.draw(ui.backend, ui.theme, force=True)
                self.assertTrue(any(t[0] == "BLE" for t in board.texts), "BLE badge missing for {} in {}".format(st, mode))

    def test_ble_menu_entry_and_clean_unload(self):
        import ui.menu as um
        net_items = um.MENU_TREE["net"][1]
        self.assertTrue(any(r["id"] == "ble:open" and r["label"] == "Bluetooth" for r in net_items))

        board = _MockBoard()
        tm = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=board)
        tm.apply("obsidian_amber", persist=False)
        ui = UIEngine(board=board, theme_manager=tm)
        sb = StatusBar(0, 0, 320, 20)
        lm = ListMenu(4, 24, 312, 248, title="BLE", items=[])
        fb = FooterBar(0, 276, 320, 44)
        ui.add_widget(sb); ui.add_widget(lm); ui.add_widget(fb)

        # Yield F5 on first poll to verify open + F1-F5 hints + clean unload_module teardown
        board.poll_key = lambda: "F5"
        msg, _kind = um._open_ble_menu(board, ui, sb, lm, fb)
        self.assertIn("Bluetooth", msg)
        self.assertNotIn("ui._ble_menu", sys.modules)
        self.assertIn("F1:Scan", fb.hints)
        self.assertIn("F5:Back", fb.hints)

    def test_engineering_invariants_and_manifest(self):
        from core.memutil import _TRANSIENT_MODS
        from web.server import _is_read_denied

        self.assertIn("net._ble_scan", _TRANSIENT_MODS)
        self.assertIn("ui._ble_menu", _TRANSIENT_MODS)
        self.assertTrue(_is_read_denied("ble.json"))

        forbidden = ("os.dupterm", "stopRefresh", "recoverRefresh", "machine.Pin")
        for rel in ("net/ble.py", "net/_ble_scan.py", "ui/_ble_menu.py", "boards/hid.py"):
            with open(os.path.join(REPO_ROOT, rel), "r", encoding="utf-8") as f:
                src = f.read()
            for tok in forbidden:
                self.assertNotIn(tok, src, "Forbidden API {} found in {}".format(tok, rel))

        with open(os.path.join(REPO_ROOT, "picocalc.ps1"), "r", encoding="utf-8") as f:
            ps1 = f.read()
        for entry in ("boards\\hid.py", "net\\ble.py", "net\\_ble_scan.py", "ui\\_ble_menu.py", "tests\\selftest_p6.py"):
            self.assertIn(entry, ps1, "Missing {} in picocalc.ps1 DeployManifest".format(entry))


if __name__ == "__main__":
    unittest.main()
