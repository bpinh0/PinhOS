# PinhOS — Host Unit Test Suite for ClockworkPi uConsole (RPi CM5) Board HAL & Responsive UI
# Run on host with: python3 -m unittest tests/test_uconsole_host.py -v

import os
import struct
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from boards import (
    create_board,
    detect_board_profile,
    CAP_DISPLAY,
    CAP_KEYBOARD,
    CAP_POINTER,
    CAP_SDCARD,
    CAP_BATTERY,
    CAP_BACKLIGHT,
    CAP_AUDIO,
    CAP_RTC,
    CAP_WIFI,
    CAP_BLE,
    CAP_HIGH_RES,
    CAP_LINUX_HOST,
)
from boards.base import MOD_NONE, MOD_SHIFT, MOD_CTRL
from boards.uconsole import UConsoleBoard
from boards._uconsole_display import (
    blit_gs4_to_rgb565_scaled,
    blit_gs4_to_xrgb8888_scaled,
    decode_lut_rgb565_le,
    decode_lut_xrgb8888,
    LinuxFbBackend,
)
from boards._uconsole_input import (
    EV_KEY,
    EV_REL,
    REL_X,
    REL_Y,
    BTN_LEFT,
    KEY_LEFTSHIFT,
    KEY_LEFTCTRL,
    EvdevDecoder,
    StdinAnsiDecoder,
    pack_evdev_event,
)
from core.memutil import mem_info, MemGuard, unload_module
from core.theme import ThemeManager
from core.watchdog import TwoStageWatchdog
from ui.desktop import DesktopHome
from ui.engine import UIEngine
from ui.widgets import StatusBar, FooterBar, ListMenu, Dialog, viewport_metrics, dialog_bounds


class _BoundsCheckUConsoleBoard(UConsoleBoard):
    """UConsoleBoard subclass that asserts every draw primitive stays inside logical bounds."""

    def __init__(self, display_scale=2):
        super().__init__({"virtual_only": True, "display_scale": display_scale})
        self.oob = []
        self.ops = 0
        self.init()

    def _chk(self, op, x, y, w=1, h=1):
        self.ops += 1
        if x < 0 or y < 0 or (x + w) > self.display_width or (y + h) > self.display_height:
            self.oob.append((op, x, y, w, h))

    def fill(self, color=0):
        self.ops += 1
        super().fill(color)

    def fill_rect(self, x, y, w, h, color):
        self._chk("fill_rect", int(x), int(y), int(w), int(h))
        super().fill_rect(x, y, w, h, color)

    def rect(self, x, y, w, h, color):
        self._chk("rect", int(x), int(y), int(w), int(h))
        super().rect(x, y, w, h, color)

    def hline(self, x, y, w, color):
        self._chk("hline", int(x), int(y), int(w), 1)
        super().hline(x, y, w, color)

    def vline(self, x, y, h, color):
        self._chk("vline", int(x), int(y), 1, int(h))
        super().vline(x, y, h, color)

    def pixel(self, x, y, color):
        self._chk("pixel", int(x), int(y), 1, 1)
        super().pixel(x, y, color)

    def text(self, s, x, y, color=15):
        self._chk("text", int(x), int(y), 1, 8)
        super().text(s, x, y, color)


class TestUConsoleBoardHalAndSysfs(unittest.TestCase):
    def test_factory_capabilities_and_scaling_modes(self):
        b2 = create_board("uconsole", {"virtual_only": True})
        self.assertIsInstance(b2, UConsoleBoard)
        self.assertTrue(b2.init())
        self.assertEqual((b2.physical_width, b2.physical_height), (1280, 720))
        self.assertEqual((b2.display_width, b2.display_height), (640, 360))
        self.assertEqual(b2.display_scale, 2)

        # Bitflag capability checks
        for cap in (
            CAP_DISPLAY, CAP_KEYBOARD, CAP_POINTER, CAP_SDCARD, CAP_BATTERY,
            CAP_BACKLIGHT, CAP_AUDIO, CAP_RTC, CAP_WIFI, CAP_BLE, CAP_HIGH_RES, CAP_LINUX_HOST,
        ):
            self.assertTrue(b2.has_capability(cap))

        # String alias capability checks
        for name in ("has_wifi", "has_ble", "has_pointer", "high_res", "is_linux_host"):
            self.assertTrue(b2.has_capability(name))
        self.assertFalse(b2.has_capability("nonexistent_cap"))

        # Scale 1x (native 1280x720) and 3x (426x240)
        b1 = UConsoleBoard({"virtual_only": True, "display_scale": 1})
        self.assertEqual((b1.display_width, b1.display_height), (1280, 720))
        b3 = UConsoleBoard({"virtual_only": True, "display_scale": 3})
        self.assertEqual((b3.display_width, b3.display_height), (426, 240))

    def test_cli_board_parsing_and_env_detection(self):
        import main as pinhos_main
        self.assertEqual(pinhos_main.parse_cli_board(["--board", "uconsole"]), "uconsole")
        self.assertEqual(pinhos_main.parse_cli_board(["--board=uconsole"]), "uconsole")
        self.assertIsNone(pinhos_main.parse_cli_board(["--other", "123"]))

        prev = os.environ.get("PINHOS_BOARD")
        try:
            os.environ["PINHOS_BOARD"] = "uconsole"
            self.assertEqual(detect_board_profile(), "uconsole")
        finally:
            if prev is None:
                os.environ.pop("PINHOS_BOARD", None)
            else:
                os.environ["PINHOS_BOARD"] = prev

    def test_sysfs_battery_thermal_cpufreq_backlight_and_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            sysfs = os.path.join(tmp, "sys")
            bat_dir = os.path.join(sysfs, "class", "power_supply", "axp20x-battery")
            th_dir = os.path.join(sysfs, "class", "thermal", "thermal_zone0")
            cpu_dir = os.path.join(sysfs, "devices", "system", "cpu", "cpu0", "cpufreq")
            bl_dir = os.path.join(sysfs, "class", "backlight", "backlight@0")
            for d in (bat_dir, th_dir, cpu_dir, bl_dir):
                os.makedirs(d, exist_ok=True)

            with open(os.path.join(bat_dir, "capacity"), "w") as f:
                f.write("78\n")
            with open(os.path.join(bat_dir, "status"), "w") as f:
                f.write("Charging\n")
            with open(os.path.join(bat_dir, "voltage_now"), "w") as f:
                f.write("4085000\n")
            with open(os.path.join(bat_dir, "current_now"), "w") as f:
                f.write("850000\n")
            with open(os.path.join(th_dir, "temp"), "w") as f:
                f.write("46200\n")
            with open(os.path.join(cpu_dir, "scaling_cur_freq"), "w") as f:
                f.write("2400000\n")
            with open(os.path.join(bl_dir, "max_brightness"), "w") as f:
                f.write("255\n")
            with open(os.path.join(bl_dir, "brightness"), "w") as f:
                f.write("128\n")

            storage = os.path.join(tmp, "pinhos_data")
            b = UConsoleBoard({
                "virtual_only": True,
                "sysfs_root": sysfs,
                "storage_root": storage,
            })
            b.init()

            bat = b.get_battery(force=True)
            self.assertTrue(bat["present"])
            self.assertEqual(bat["percent"], 78)
            self.assertEqual(bat["voltage_mv"], 4085)
            self.assertEqual(bat["current_ma"], 850)
            self.assertTrue(bat["charging"])

            self.assertAlmostEqual(b.get_cpu_temp_c(), 46.2, places=1)
            self.assertEqual(b.get_cpu_freq_mhz(), 2400)

            b.set_backlight(50)
            with open(os.path.join(bl_dir, "brightness"), "r") as f:
                self.assertEqual(int(f.read().strip()), (50 * 255) // 100)

            self.assertTrue(b.mount_sd())
            self.assertTrue(b.is_sd_mounted())
            self.assertTrue(os.path.isdir(storage))

    def test_screenshot_bmp_header_and_row_padding(self):
        with tempfile.TemporaryDirectory() as tmp:
            for scale, exp_w, exp_h in ((2, 640, 360), (3, 426, 240)):
                b = UConsoleBoard({
                    "virtual_only": True,
                    "display_scale": scale,
                    "storage_root": tmp,
                })
                b.init()
                b.fill(0)
                b.fill_rect(10, 10, 40, 20, 3)

                raw_bmp = b.screenshot(path=False)
                self.assertIsNotNone(raw_bmp)
                self.assertEqual(raw_bmp[:2], b"BM")
                file_sz, _, _, data_off = struct.unpack_from("<IHHI", raw_bmp, 2)
                self.assertEqual(data_off, 14 + 40 + 64)
                self.assertEqual(file_sz, len(raw_bmp))
                dib_sz, w, h, planes, bpp, comp, img_sz = struct.unpack_from("<IiiHHII", raw_bmp, 14)
                self.assertEqual((dib_sz, w, h, planes, bpp, comp), (40, exp_w, exp_h, 1, 4, 0))
                raw_row = (exp_w + 1) // 2
                bmp_stride = (raw_row + 3) & ~3
                self.assertEqual(img_sz, bmp_stride * exp_h)

                out_path = os.path.join(tmp, "shot_scale_{}.bmp".format(scale))
                saved = b.screenshot(path=out_path)
                self.assertEqual(saved, out_path)
                with open(out_path, "rb") as f:
                    self.assertEqual(f.read(), raw_bmp)


class TestUConsoleInputAndDisplayBackends(unittest.TestCase):
    def test_evdev_key_and_trackball_decoding(self):
        dec = EvdevDecoder(trackball_threshold=5, trackball_deadzone=1, emit_pointer=True, pointer_w=640, pointer_h=360)

        # 64-bit (24B) EV_KEY: 'a' press, Shift+'1' -> '!', Ctrl+'p' -> 'P'+MOD_CTRL, F1, UP, BTN_LEFT -> ENTER
        stream = b"".join([
            pack_evdev_event(EV_KEY, 30, 1, event_size=24),            # 'a' press
            pack_evdev_event(EV_KEY, 30, 0, event_size=24),            # 'a' release (ignored)
            pack_evdev_event(EV_KEY, KEY_LEFTSHIFT, 1, event_size=24), # Shift down
            pack_evdev_event(EV_KEY, 2, 1, event_size=24),             # '1' -> '!'
            pack_evdev_event(EV_KEY, KEY_LEFTSHIFT, 0, event_size=24), # Shift up
            pack_evdev_event(EV_KEY, KEY_LEFTCTRL, 1, event_size=24),  # Ctrl down
            pack_evdev_event(EV_KEY, 25, 1, event_size=24),            # 'p' -> 'P' + MOD_CTRL
            pack_evdev_event(EV_KEY, KEY_LEFTCTRL, 0, event_size=24),  # Ctrl up
            pack_evdev_event(EV_KEY, 59, 1, event_size=24),            # F1
            pack_evdev_event(EV_KEY, 103, 1, event_size=24),           # UP
            pack_evdev_event(EV_KEY, BTN_LEFT, 1, event_size=24),      # Trackball click -> ENTER + pointer
        ])
        evts = dec.decode_raw_bytes(stream, event_size=24)
        key_evts = [e for e in evts if e["type"] == "key"]
        self.assertEqual(
            [(e["key"], e["modifiers"]) for e in key_evts],
            [
                ("a", MOD_NONE),
                ("!", MOD_SHIFT),
                ("P", MOD_CTRL),
                ("F1", MOD_NONE),
                ("UP", MOD_NONE),
                ("ENTER", MOD_NONE),
            ],
        )

        # 32-bit (16B) EV_REL trackball: jitter <= deadzone ignored, accumulation crosses threshold -> RIGHT/UP
        rel_stream = b"".join([
            pack_evdev_event(EV_REL, REL_X, 1, event_size=16),   # <= deadzone (ignored)
            pack_evdev_event(EV_REL, REL_X, 3, event_size=16),   # acc_x = 3
            pack_evdev_event(EV_REL, REL_X, 4, event_size=16),   # acc_x = 7 -> RIGHT (rem 2)
            pack_evdev_event(EV_REL, REL_Y, -6, event_size=16),  # acc_y = -6 -> UP (rem -1)
        ])
        rel_evts = dec.decode_raw_bytes(rel_stream, event_size=16)
        rel_keys = [e["key"] for e in rel_evts if e["type"] == "key"]
        rel_ptrs = [e for e in rel_evts if e["type"] == "pointer"]
        self.assertEqual(rel_keys, ["RIGHT", "UP"])
        self.assertEqual(len(rel_ptrs), 3)
        self.assertEqual(rel_ptrs[-1]["x"], 320 + 7)
        self.assertEqual(rel_ptrs[-1]["y"], 180 - 6)

    def test_stdin_ansi_fallback_decoder(self):
        dec = StdinAnsiDecoder()
        raw = b"\x1b[A\x1b[B\x1bOP\x1b[15~\x1b[3~\x10\r\x7f\txZ"
        evts = dec.decode_bytes(raw)
        self.assertEqual(
            [(e["key"], e["modifiers"]) for e in evts],
            [
                ("UP", MOD_NONE),
                ("DOWN", MOD_NONE),
                ("F1", MOD_NONE),
                ("F5", MOD_NONE),
                ("DEL", MOD_NONE),
                ("P", MOD_CTRL),
                ("ENTER", MOD_NONE),
                ("BACKSPACE", MOD_NONE),
                ("TAB", MOD_NONE),
                ("x", MOD_NONE),
                ("Z", MOD_SHIFT),
            ],
        )

    def test_display_fb_blitting_rgb565_and_xrgb8888_scaled(self):
        # Test 2x scaling from 640x360 GS4_HMSB -> 1280x720 mock RGB565 framebuffer
        mock_fb_16 = bytearray(1280 * 720 * 2)
        b = UConsoleBoard({
            "display_scale": 2,
            "display_backend": "fbdev",
            "mock_fb_buf": mock_fb_16,
            "mock_fb_bpp": 16,
            "stdin_fallback": False,
        })
        b.init()
        b.fill(0)
        b.pixel(0, 0, 3)  # Amber accent at logical (0, 0) -> physical 2x2 block (0..1, 0..1)
        b.show()

        pal16 = decode_lut_rgb565_le(b._lut)
        exp_amber = bytes(pal16[3])
        exp_bg = bytes(pal16[0])
        # Check all 4 physical pixels of the 2x2 scaled block
        self.assertEqual(bytes(mock_fb_16[0:2]), exp_amber)
        self.assertEqual(bytes(mock_fb_16[2:4]), exp_amber)
        row1 = 1280 * 2
        self.assertEqual(bytes(mock_fb_16[row1:row1 + 2]), exp_amber)
        self.assertEqual(bytes(mock_fb_16[row1 + 2:row1 + 4]), exp_amber)
        # Neighboring logical pixel (1, 0) -> physical x=2 should be bg
        self.assertEqual(bytes(mock_fb_16[4:6]), exp_bg)

        # Test 32bpp XRGB8888 blitting directly on a small buffer (4x2 -> 8x4 at 2x)
        src = bytearray(2 * 2)  # 4px wide (2 bytes/row) x 2px tall
        src[0] = (15 << 4) | 9  # (0,0)=color 15, (1,0)=color 9
        dst32 = bytearray(8 * 4 * 4)
        rows = blit_gs4_to_xrgb8888_scaled(src, 4, 2, b._lut, dst32, 8, 4, scale=2)
        self.assertEqual(rows, 4)
        pal32 = decode_lut_xrgb8888(b._lut)
        self.assertEqual(bytes(dst32[0:4]), pal32[15])
        self.assertEqual(bytes(dst32[4:8]), pal32[15])
        self.assertEqual(bytes(dst32[8:12]), pal32[9])

    def test_watchdog_and_memutil_on_uconsole_host(self):
        b = UConsoleBoard({"virtual_only": True})
        b.init()
        wdt = TwoStageWatchdog(board=b, arm_hw=True)
        self.assertIsNone(wdt._hw_wdt)
        self.assertIsNone(wdt._timer)
        wdt.feed()
        wdt.deinit()

        info = mem_info()
        self.assertIn("free", info)
        self.assertIn("alloc", info)
        self.assertIn("largest_free", info)
        with MemGuard() as mg:
            self.assertTrue(mg.ok)
            self.assertIsNotNone(mg.before)
        self.assertIsNotNone(mg.after)
        # unload_module should cleanly remove a dummy module without error
        sys.modules["_pinhos_dummy_mod"] = object()
        unload_module("_pinhos_dummy_mod")
        self.assertNotIn("_pinhos_dummy_mod", sys.modules)


class TestUConsoleResponsiveUiLayout(unittest.TestCase):
    def test_viewport_metrics_and_widgets_across_uconsole_scales(self):
        import main as pinhos_main

        for scale, exp_w, exp_h in ((2, 640, 360), (3, 426, 240)):
            board = _BoundsCheckUConsoleBoard(display_scale=scale)
            vp = viewport_metrics(board)
            self.assertFalse(vp["compact"])
            self.assertEqual((vp["w"], vp["h"]), (exp_w, exp_h))
            self.assertEqual(vp["sb_h"], 20)
            self.assertEqual(vp["fb_h"], 44)
            self.assertEqual(vp["fb_y"], exp_h - 44)
            self.assertEqual(vp["body_w"], exp_w - 8)

            dx, dy, dw, dh = dialog_bounds(board, pref_w=288, pref_h=176)
            self.assertGreaterEqual(dx, 2)
            self.assertGreaterEqual(dy, 2)
            self.assertLessEqual(dx + dw, exp_w)
            self.assertLessEqual(dy + dh, exp_h)

            tm = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=board)
            tm.apply("obsidian_amber", persist=False)
            ui = UIEngine(board=board, theme_manager=tm)

            for mode in ("gui", "tui"):
                ui.set_mode(mode, persist=False)

                # 1. _DesktopView
                board.oob.clear()
                dv = pinhos_main._DesktopView(ui, None)
                dv.sync(board, {}, 0, True)
                dv.render(force=True)
                self.assertEqual(board.oob, [], "_DesktopView OOB at {}x{} ({}): {}".format(exp_w, exp_h, mode, board.oob[:5]))

                # 2. _DashboardView (App Drawer)
                board.oob.clear()
                av = pinhos_main._DashboardView(ui, None)
                av.sync(board, {}, 0, True)
                av.render(force=True)
                self.assertEqual(board.oob, [], "_DashboardView OOB at {}x{} ({}): {}".format(exp_w, exp_h, mode, board.oob[:5]))

                # 3. ListMenu + Dialog
                board.oob.clear()
                sb = StatusBar(0, 0, vp["w"], vp["sb_h"], title="PinhOS", mode_label=ui.mode_badge)
                items = [{"id": str(i), "label": "Item {}".format(i), "badge": ">"} for i in range(12)]
                lm = ListMenu(vp["body_x"], vp["body_y"], vp["body_w"], vp["body_h"], title="SETTINGS", items=items)
                fb = FooterBar(0, vp["fb_y"], vp["w"], vp["fb_h"], status="Ready", hints="F1:Help")
                dlg = Dialog(dx, dy, dw, dh, title="UCONSOLE", lines=["Line 1", "Line 2"], footer="[ESC] Back")
                ui.clear_widgets()
                ui.add_widget(sb)
                ui.add_widget(lm)
                ui.add_widget(fb)
                ui.add_widget(dlg)
                ui.render(force=True)
                self.assertEqual(board.oob, [], "ListMenu+Dialog OOB at {}x{} ({}): {}".format(exp_w, exp_h, mode, board.oob[:5]))

                # 4. BSOD
                board.oob.clear()
                pinhos_main.show_bsod(board, "UCONSOLE_TEST", RuntimeError("fault"), context="unit", interactive=False)
                self.assertEqual(board.oob, [], "BSOD OOB at {}x{} ({}): {}".format(exp_w, exp_h, mode, board.oob[:5]))


if __name__ == "__main__":
    unittest.main()
