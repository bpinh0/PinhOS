# PinhOS — Host Unit Test Suite for M5Stack Cardputer-Adv Board Profile & 240x135 Responsive UI
# Run on host with: python3 -m unittest tests/test_cardputer_adv_host.py

import os
import sys
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from boards import create_board, CAP_DISPLAY, CAP_KEYBOARD, CAP_SDCARD, CAP_BATTERY, CAP_BACKLIGHT, CAP_AUDIO, CAP_WIFI, CAP_BLE
from boards.base import MOD_NONE, MOD_SHIFT, MOD_CTRL, MOD_ALT, MOD_SYM
from boards.cardputer_adv import CardputerAdvBoard, _KEY_MATRIX
from core.theme import ThemeManager
from ui.engine import UIEngine
from ui.widgets import StatusBar, FooterBar, ListMenu, Panel, TextView, Dialog, viewport_metrics, dialog_bounds
from ui.desktop import DesktopHome


class _BoundsCheckCardputerBoard(CardputerAdvBoard):
    """Cardputer-Adv board subclass that asserts every draw primitive stays inside 240x135."""

    def __init__(self):
        super().__init__({"virtual_only": True})
        self.oob = []
        self.ops = 0
        self.init()

    def _chk(self, op, x, y, w=1, h=1):
        self.ops += 1
        if x < 0 or y < 0 or (x + w) > self.display_width or (y + h) > self.display_height:
            self.oob.append((op, x, y, w, h))

    def fill(self, color=0):
        self.ops += 1

    def fill_rect(self, x, y, w, h, color):
        self._chk("fill_rect", int(x), int(y), int(w), int(h))

    def rect(self, x, y, w, h, color):
        self._chk("rect", int(x), int(y), int(w), int(h))

    def hline(self, x, y, w, color):
        self._chk("hline", int(x), int(y), int(w), 1)

    def vline(self, x, y, h, color):
        self._chk("vline", int(x), int(y), 1, int(h))

    def pixel(self, x, y, color):
        self._chk("pixel", int(x), int(y), 1, 1)

    def text(self, s, x, y, color=15):
        self._chk("text", int(x), int(y), 1, 8)


def _code_for(label):
    for i, (u, _s) in enumerate(_KEY_MATRIX):
        if u == label:
            phys_row = i // 14
            phys_col = i % 14
            tca_row = phys_col // 2
            tca_col = phys_row + (4 if (phys_col & 1) else 0)
            return tca_row * 10 + tca_col + 1
    raise KeyError(label)


class TestCardputerAdvHal(unittest.TestCase):
    def test_factory_and_capabilities(self):
        b = create_board("cardputer_adv", {"virtual_only": True})
        self.assertIsInstance(b, CardputerAdvBoard)
        self.assertTrue(b.init())
        self.assertEqual((b.display_width, b.display_height), (240, 135))
        for cap in (CAP_DISPLAY, CAP_KEYBOARD, CAP_SDCARD, CAP_BATTERY, CAP_BACKLIGHT, CAP_AUDIO, CAP_WIFI, CAP_BLE):
            self.assertTrue(b.has_capability(cap))
        b.set_backlight(45)
        self.assertEqual(b.get_backlight(), 45)
        bat = b.get_battery()
        self.assertIn("percent", bat)
        self.assertIn("voltage_mv", bat)
        b.restore_state()
        self.assertEqual(b.get_modifiers(), MOD_NONE)

    def test_tca8418_key_matrix_and_fn_layer(self):
        b = CardputerAdvBoard({"virtual_only": True})
        b.init()

        # Lowercase 'a' press + release
        k, m = b.decode_tca8418_event(0x80 | _code_for("a"))
        self.assertEqual((k, m), ("a", MOD_NONE))
        k_rel, _ = b.decode_tca8418_event(_code_for("a"))
        self.assertIsNone(k_rel)

        # Shift + 'a' -> 'A', Shift + '1' -> '!', then release Shift
        b.decode_tca8418_event(0x80 | _code_for("SHIFT"))
        k, m = b.decode_tca8418_event(0x80 | _code_for("a"))
        self.assertEqual(k, "A")
        self.assertTrue(m & MOD_SHIFT)
        k2, _ = b.decode_tca8418_event(0x80 | _code_for("1"))
        self.assertEqual(k2, "!")
        b.decode_tca8418_event(_code_for("SHIFT"))
        self.assertEqual(b.get_modifiers(), MOD_NONE)

        # Ctrl + 'c' -> 'C' with MOD_CTRL
        b.decode_tca8418_event(0x80 | _code_for("CTRL"))
        kc, mc = b.decode_tca8418_event(0x80 | _code_for("c"))
        self.assertEqual(kc, "C")
        self.assertTrue(mc & MOD_CTRL)
        b.decode_tca8418_event(_code_for("CTRL"))

        # Fn + ; / . / , / / -> UP/DOWN/LEFT/RIGHT, Fn + 1..5 -> F1..F5, Fn + BACKSPACE -> ESC
        b.decode_tca8418_event(0x80 | _code_for("FN"))
        self.assertTrue(b.get_modifiers() & MOD_SYM)
        for src_k, expected in (
            (";", "UP"), (".", "DOWN"), (",", "LEFT"), ("/", "RIGHT"),
            ("1", "F1"), ("2", "F2"), ("3", "F3"), ("4", "F4"), ("5", "F5"),
            ("BACKSPACE", "ESC"),
        ):
            kf, _ = b.decode_tca8418_event(0x80 | _code_for(src_k))
            self.assertEqual(kf, expected)
        b.decode_tca8418_event(_code_for("FN"))
        self.assertEqual(b.get_modifiers(), MOD_NONE)


class TestSmallDisplayLayoutAndNoRegression(unittest.TestCase):
    def test_picocalc_320x320_metrics_unchanged(self):
        vp = viewport_metrics(320, 320)
        self.assertFalse(vp["compact"])
        self.assertEqual(vp["sb_h"], 20)
        self.assertEqual(vp["fb_y"], 276)
        self.assertEqual(vp["fb_h"], 44)
        self.assertEqual((vp["body_x"], vp["body_y"], vp["body_w"], vp["body_h"]), (4, 24, 312, 248))
        self.assertEqual((vp["desk_y"], vp["desk_h"]), (22, 252))

    def test_cardputer_240x135_all_widgets_within_bounds(self):
        board = _BoundsCheckCardputerBoard()
        tm = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=board)
        tm.apply("obsidian_amber", persist=False)
        ui = UIEngine(board=board, theme_manager=tm)
        vp = viewport_metrics(board)
        self.assertTrue(vp["compact"])
        self.assertEqual((vp["w"], vp["h"]), (240, 135))

        for mode in ("gui", "tui"):
            ui.set_mode(mode, persist=False)
            board.oob.clear()

            # 1. DesktopHome + StatusBar + FooterBar
            sb = StatusBar(0, 0, vp["w"], vp["sb_h"], title="PinhOS", right_text="12:34 95%", wifi_level=3, bat_info=(95, False, 0), ble_state="CONNECTED")
            dh = DesktopHome(0, vp["desk_y"], vp["w"], vp["desk_h"])
            dh.sync_telemetry(board, ui_mode=ui.mode_badge, stabilized=True)
            fb = FooterBar(0, vp["fb_y"], vp["w"], vp["fb_h"], status="Ready", hints="F1:Hlp F2:Thm F3:Mod F4:Cfg F5:Not")
            ui.clear_widgets()
            ui.add_widget(sb); ui.add_widget(dh); ui.add_widget(fb)
            ui.render(force=True)
            self.assertEqual(board.oob, [], "DesktopHome OOB in {}: {}".format(mode, board.oob[:5]))

            # 2. ListMenu (dynamic visible_rows) + Dialog
            items = [{"id": str(i), "label": "Menu Item {}".format(i), "badge": ">"} for i in range(10)]
            lm = ListMenu(vp["body_x"], vp["body_y"], vp["body_w"], vp["body_h"], title="SETTINGS", items=items)
            self.assertGreaterEqual(lm.visible_rows(), 4)
            dx, dy, dw, dh_dlg = dialog_bounds(board, pref_w=288, pref_h=176)
            dlg = Dialog(dx, dy, dw, dh_dlg, title="INFO", lines=["Line 1", "Line 2", "Line 3"], footer="[ESC] Back")
            ui.clear_widgets()
            ui.add_widget(sb); ui.add_widget(lm); ui.add_widget(fb); ui.add_widget(dlg)
            ui.render(force=True)
            self.assertEqual(board.oob, [], "ListMenu+Dialog OOB in {}: {}".format(mode, board.oob[:5]))

            # 3. QR V1, V2, V3 scaling fits inside 240x135 without header/footer collision
            import ui.qr as qr
            for payload in ("PINHOS", "WIFI:S:PinhOS-Setup;T:nopass;;", "http://192.168.1.100:8080/?token=0123456789abcdef"):
                board.oob.clear()
                _v, _sz, rows = qr.encode_qr(payload)
                sc = qr.render_qr_on_board(board, rows, title="QR TEST", subtitle="192.168.4.1", footer="[ESC] Close", theme=tm.active, tui=(mode == "tui"))
                self.assertGreaterEqual(sc, 1)
                self.assertEqual(board.oob, [], "QR OOB in {} for {}: {}".format(mode, payload, board.oob[:5]))

            # 4. Quick Settings overlay fits cleanly on 240x135
            import ui._quick_settings as qs
            board.oob.clear()
            board.poll_key = lambda: "ESC"
            qs.open_quick_settings(board, ui, cfg=None)
            self.assertEqual(board.oob, [], "QuickSettings OOB in {}: {}".format(mode, board.oob[:5]))

            # 5. _DesktopView, _DashboardView, and compact BSOD fit within 240x135 without NameError/OOB
            import main as pinhos_main
            board.oob.clear()
            dv = pinhos_main._DesktopView(ui, None)
            dv.sync(board, {}, 0, True)
            dv.render(force=True)
            self.assertEqual(board.oob, [], "_DesktopView OOB in {}: {}".format(mode, board.oob[:5]))

            board.oob.clear()
            av = pinhos_main._DashboardView(ui, None)
            av.sync(board, {}, 0, True)
            av.render(force=True)
            self.assertEqual(board.oob, [], "_DashboardView OOB in {}: {}".format(mode, board.oob[:5]))

            board.oob.clear()
            pinhos_main.show_bsod(board, "TEST_FAULT", RuntimeError("boom"), context="unit", interactive=False)
            self.assertEqual(board.oob, [], "BSOD OOB in {}: {}".format(mode, board.oob[:5]))

            # 6. Legacy hardcoded 320x320 Dialog(20, 96, 280, 120) auto-clamps cleanly inside 240x135
            board.oob.clear()
            legacy_dlg = Dialog(20, 96, 280, 120, title="REBOOT PINHOS?", lines=["Write clean breadcrumb", "and reboot?"], footer="[Y/ENT] Yes [N/ESC] No", kind="warn")
            ui.clear_widgets()
            ui.add_widget(legacy_dlg)
            ui.render(force=True)
            self.assertEqual(board.oob, [], "Legacy Dialog OOB in {}: {}".format(mode, board.oob[:5]))


if __name__ == "__main__":
    unittest.main()
