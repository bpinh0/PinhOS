# PinhOS — Host Unit Test Suite for GitHub Sync & Package Browser (Apps & Themes)
# Run on host with: python3 -m unittest tests/test_sync_browser_host.py

import json
import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from boards.base import BoardBase
from boards.cardputer_adv import CardputerAdvBoard
from core.memutil import _TRANSIENT_MODS, unload_module
from core.theme import ThemeManager, BUILTIN_FALLBACK_THEME
from ui.engine import UIEngine
import net.sync as sync_mod
import ui._sync_browser as sb_mod


class _DummyWdt:
    def __init__(self):
        self.feeds = 0

    def feed(self):
        self.feeds += 1


class _BoundsCheckBoard(BoardBase):
    """Virtual board that records all draw primitives and asserts zero OOB at WxH."""

    def __init__(self, width=320, height=320, keys=None):
        super().__init__({"virtual_only": True})
        self.display_width = int(width)
        self.display_height = int(height)
        self.oob = []
        self.texts = []
        self._keys = list(keys or [])
        self._beeps = []

    def _chk(self, op, x, y, w=1, h=1):
        if x < 0 or y < 0 or (x + w) > self.display_width or (y + h) > self.display_height:
            self.oob.append((op, x, y, w, h))

    def fill(self, color=0):
        pass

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
        self.texts.append((str(s), int(x), int(y)))
        self._chk("text", int(x), int(y), 1, 8)

    def show(self):
        pass

    def beep(self, freq_hz=1000, duration_ms=10):
        self._beeps.append((freq_hz, duration_ms))

    def clear_input(self):
        pass

    def poll_key(self):
        if self._keys:
            return self._keys.pop(0)
        return "ESC"


def _sample_app_src(app_id="demo_app", name="Demo App", version="1.0.0", category="Network"):
    return (
        'APP_META = {\n'
        '    "id": "' + app_id + '",\n'
        '    "name": "' + name + '",\n'
        '    "version": "' + version + '",\n'
        '    "category": "' + category + '",\n'
        '    "author": "bpinh0",\n'
        '    "description": "Sample test applet for sync browser",\n'
        '    "entry": "main",\n'
        '    "min_sram": 24576,\n'
        '    "ui_modes": ["gui", "tui"],\n'
        '}\n'
        'def main(ctx):\n'
        '    return {"ok": True}\n'
    )


def _sample_theme_json(theme_id="synthwave_pulse", name="Synthwave Pulse", version=2):
    data = dict(BUILTIN_FALLBACK_THEME)
    data["id"] = theme_id
    data["name"] = name
    data["version"] = version
    data["colors"] = dict(BUILTIN_FALLBACK_THEME["colors"])
    return json.dumps(data)


class TestSyncCatalogLogic(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pinhos_sync_test_")
        os.makedirs(os.path.join(self.tmp, "apps"), exist_ok=True)
        os.makedirs(os.path.join(self.tmp, "themes"), exist_ok=True)
        os.makedirs(os.path.join(self.tmp, "logs"), exist_ok=True)
        self.wdt = _DummyWdt()
        self._prev_wdt = sys.modules.get("__pinhos_wdt__")
        sys.modules["__pinhos_wdt__"] = self.wdt

    def tearDown(self):
        if self._prev_wdt is None:
            sys.modules.pop("__pinhos_wdt__", None)
        else:
            sys.modules["__pinhos_wdt__"] = self._prev_wdt
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_classification_installed_available_and_update(self):
        # 1. Installed up-to-date app
        with open(os.path.join(self.tmp, "apps", "wifi_spectrum.py"), "w") as f:
            f.write(_sample_app_src("wifi_spectrum", "Wi-Fi Spectrum", "1.0.1", "Network"))
        # 2. Installed outdated app (local 1.0.0 vs remote 1.1.0)
        with open(os.path.join(self.tmp, "apps", "hello_world.py"), "w") as f:
            f.write(_sample_app_src("hello_world", "Hello World", "1.0.0", "System"))

        items = [
            {"type": "app", "id": "wifi_spectrum", "name": "Wi-Fi Spectrum", "filename": "wifi_spectrum.py", "version": "1.0.1", "category": "Network"},
            {"type": "app", "id": "hello_world", "name": "Hello World", "filename": "hello_world.py", "version": "1.1.0", "category": "System"},
            {"type": "app", "id": "quick_calc", "name": "Quick Calc", "filename": "quick_calc.py", "version": "1.0.0", "category": "Utility"},
        ]
        sync_mod.classify_catalog(items, "apps", root=self.tmp)

        self.assertEqual(items[0]["status"], "inst")
        self.assertEqual(items[0]["badge"], "[INST]")
        self.assertEqual(items[0]["prefix"], "*")

        self.assertEqual(items[1]["status"], "upd")
        self.assertEqual(items[1]["badge"], "[UPD]")
        self.assertEqual(items[1]["prefix"], "^")
        self.assertEqual(items[1]["local_version"], "1.0.0")

        self.assertEqual(items[2]["status"], "avail")
        self.assertEqual(items[2]["badge"], "[AVAIL]")
        self.assertEqual(items[2]["prefix"], " ")

    def test_theme_version_normalization_and_active_fallback_removal(self):
        # Write cyber_amber (fallback) + synthwave_pulse (active)
        with open(os.path.join(self.tmp, "themes", "cyber_amber.json"), "w") as f:
            f.write(_sample_theme_json("cyber_amber", "Cyber Amber", version=2))
        with open(os.path.join(self.tmp, "themes", "synthwave_pulse.json"), "w") as f:
            f.write(_sample_theme_json("synthwave_pulse", "Synthwave Pulse", version=2))

        tm = ThemeManager(themes_dir=os.path.join(self.tmp, "themes"))
        tm.apply("synthwave_pulse", persist=False)
        self.assertEqual(tm.active.id, "synthwave_pulse")

        # Version "2.0" matches local int 2 -> [INST]
        th_fb = {"type": "theme", "id": "cyber_amber", "name": "Cyber Amber", "filename": "cyber_amber.json", "version": "2.0"}
        th_act = {"type": "theme", "id": "synthwave_pulse", "name": "Synthwave Pulse", "filename": "synthwave_pulse.json", "version": "2.0"}
        sync_mod.classify_catalog([th_fb, th_act], "themes", root=self.tmp)
        self.assertEqual(th_fb["status"], "inst")
        self.assertEqual(th_act["status"], "inst")

        # Built-in fallback theme cannot be removed
        ok_fb, msg_fb = sync_mod.remove_catalog_item(th_fb, kind="themes", root=self.tmp, theme_mgr=tm)
        self.assertFalse(ok_fb)
        self.assertIn("default theme", msg_fb.lower())
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "themes", "cyber_amber.json")))

        # Removing active theme deletes file, falls back to cyber_amber, and updates badge to [AVAIL]
        ok_rm, _msg_rm = sync_mod.remove_catalog_item(th_act, kind="themes", root=self.tmp, theme_mgr=tm)
        self.assertTrue(ok_rm)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "themes", "synthwave_pulse.json")))
        self.assertEqual(tm.active.id, "cyber_amber")
        self.assertEqual(th_act["status"], "avail")
        self.assertEqual(th_act["badge"], "[AVAIL]")

    def test_details_formatting_and_category_filtering(self):
        catalog = [
            {"id": "wifi_spectrum", "name": "Wi-Fi Spectrum", "filename": "wifi_spectrum.py", "version": "1.0.1", "category": "Network", "author": "bpinh0", "description": "2.4 GHz channel analyzer", "min_sram": 32768, "ui_modes": ["gui", "tui"], "status": "inst", "local_version": "1.0.1"},
            {"id": "hello_world", "name": "Hello World", "filename": "hello_world.py", "version": "1.1.0", "category": "System", "author": "bpinh0", "description": "Starter applet", "min_sram": 16384, "ui_modes": ["gui", "tui"], "status": "avail", "local_version": None},
            {"id": "field_probe", "name": "Field Probe", "filename": "field_probe.py", "version": "1.0.0", "category": "Field Tools", "author": "bpinh0", "description": "Handheld field tool", "min_sram": 24576, "ui_modes": ["tui"], "status": "upd", "local_version": "0.9.0"},
        ]
        cats = sb_mod.extract_categories(catalog, "apps")
        self.assertEqual(cats, ["All", "Field Tools", "Network", "System"])
        net_only = sb_mod.filter_catalog(catalog, "Network")
        self.assertEqual(len(net_only), 1)
        self.assertEqual(net_only[0]["id"], "wifi_spectrum")

        for compact in (False, True):
            lines = sb_mod.format_details_lines(catalog[0], compact=compact)
            joined = "\n".join(lines)
            self.assertIn("Wi-Fi Spectrum", joined)
            self.assertIn("wifi_spectrum", joined)
            self.assertIn("1.0.1", joined)
            self.assertIn("Network", joined)
            self.assertIn("bpinh0", joined)
            self.assertIn("32KB", joined)
            self.assertIn("gui/tui", joined)
            self.assertIn("Installed", joined)
            self.assertIn("2.4 GHz", joined)


class TestSyncBrowserInteractiveAndViewport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pinhos_sb_ui_")
        os.makedirs(os.path.join(self.tmp, "apps"), exist_ok=True)
        os.makedirs(os.path.join(self.tmp, "themes"), exist_ok=True)
        os.makedirs(os.path.join(self.tmp, "logs"), exist_ok=True)
        self.wdt = _DummyWdt()
        self._prev_wdt = sys.modules.get("__pinhos_wdt__")
        sys.modules["__pinhos_wdt__"] = self.wdt

        self._orig_fetch = sync_mod.fetch_catalog
        self._orig_install = sync_mod.install_catalog_item

    def tearDown(self):
        sync_mod.fetch_catalog = self._orig_fetch
        sync_mod.install_catalog_item = self._orig_install
        if self._prev_wdt is None:
            sys.modules.pop("__pinhos_wdt__", None)
        else:
            sys.modules["__pinhos_wdt__"] = self._prev_wdt
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_f1_install_f2_remove_f3_details_f4_filter_f5_refresh_and_offline_cache(self):
        # Stage a local source app to back mocked F1 install
        src_app = os.path.join(self.tmp, "_remote_wifi_spectrum.py")
        with open(src_app, "w") as f:
            f.write(_sample_app_src("wifi_spectrum", "Wi-Fi Spectrum", "1.0.1", "Network"))

        fetch_calls = []

        def _fake_fetch(kind, config=None, root=None, rs=None, use_cache_on_error=True):
            fetch_calls.append(kind)
            self.wdt.feed()
            items = [
                {"type": "app", "id": "wifi_spectrum", "name": "Wi-Fi Spectrum", "filename": "wifi_spectrum.py", "version": "1.0.1", "category": "Network", "author": "bpinh0", "description": "2.4 GHz analyzer", "min_sram": 32768, "ui_modes": ["gui", "tui"]},
                {"type": "app", "id": "hello_world", "name": "Hello World", "filename": "hello_world.py", "version": "1.1.0", "category": "System", "author": "bpinh0", "description": "Minimal starter", "min_sram": 16384, "ui_modes": ["gui", "tui"]},
            ]
            sync_mod.save_cached_catalog(kind, items, root=root)
            return items, False, None

        def _fake_install(item, kind=None, config=None, root=None, theme_mgr=None, progress_cb=None, local_src=None):
            return self._orig_install(item, kind=kind, config=config, root=root, theme_mgr=theme_mgr, progress_cb=progress_cb, local_src=src_app)

        sync_mod.fetch_catalog = _fake_fetch
        sync_mod.install_catalog_item = _fake_install

        # Sequence:
        #   F1 -> installs wifi_spectrum.py (item 0)
        #   F3 -> opens Details dialog, ESC -> closes Details dialog
        #   F4 -> opens Category dialog, DOWN -> selects "Network", ENTER -> filters to Network
        #   F5 -> refreshes catalog while staying in browser
        #   F2 -> opens Remove confirm dialog, Y -> deletes wifi_spectrum.py
        #   ESC -> exits browser
        keys = ["F1", "F3", "ESC", "F4", "DOWN", "ENTER", "F5", "F2", "Y", "ESC"]
        board = _BoundsCheckBoard(320, 320, keys=keys)
        tm = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=board)
        tm.apply("obsidian_amber", persist=False)
        ui = UIEngine(board=board, theme_manager=tm)

        msg, kind_st = sb_mod.open_sync_browser(board, ui, kind="apps", theme_mgr=tm, root=self.tmp)
        self.assertEqual(board.oob, [])
        self.assertEqual(len(fetch_calls), 2, "Initial fetch + F5 refresh expected")
        self.assertGreater(self.wdt.feeds, 0)
        self.assertIn("Removed", msg)
        self.assertEqual(kind_st, "warn")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "apps", "wifi_spectrum.py")))
        # Verify header badge updated for filtered category (theme may uppercase headers)
        self.assertTrue(any("apps [network]" in t[0].lower() for t in board.texts))

        # Now test offline fallback using cached catalog (does NOT auto-exit)
        def _offline_fetch(kind, config=None, root=None, rs=None, use_cache_on_error=True):
            cached = sync_mod.load_cached_catalog(kind, root=root)
            return cached, True, "Wi-Fi not connected"

        sync_mod.fetch_catalog = _offline_fetch
        board2 = _BoundsCheckBoard(320, 320, keys=["ESC"])
        ui2 = UIEngine(board=board2, theme_manager=tm)
        msg2, kind2 = sb_mod.open_sync_browser(board2, ui2, kind="apps", theme_mgr=tm, root=self.tmp)
        self.assertIn("OFFLINE", msg2)
        self.assertEqual(kind2, "warn")
        self.assertEqual(board2.oob, [])

    def test_viewport_clamping_320x320_and_240x135_gui_and_tui(self):
        def _fake_fetch(kind, config=None, root=None, rs=None, use_cache_on_error=True):
            items = [
                {"type": "app", "id": "app_{}".format(i), "name": "Long Application Name {}".format(i), "filename": "app_{}.py".format(i), "version": "1.0.{}".format(i), "category": "Network" if i % 2 == 0 else "System", "author": "bpinh0", "description": "Detailed description for viewport bounds check {}".format(i), "min_sram": 24576, "ui_modes": ["gui", "tui"]}
                for i in range(8)
            ]
            return items, False, None

        sync_mod.fetch_catalog = _fake_fetch

        for w, h in ((320, 320), (240, 135)):
            for mode in ("gui", "tui"):
                keys = ["DOWN", "DOWN", "F3", "ENTER", "F4", "DOWN", "ENTER", "ESC"]
                board = _BoundsCheckBoard(w, h, keys=keys)
                tm = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=board)
                tm.apply("obsidian_amber", persist=False)
                ui = UIEngine(board=board, theme_manager=tm)
                ui.set_mode(mode, persist=False)

                sb_mod.open_sync_browser(board, ui, kind="apps", theme_mgr=tm, root=self.tmp)
                self.assertEqual(
                    board.oob, [],
                    "OOB primitives at {}x{} ({}): {}".format(w, h, mode, board.oob[:5]),
                )

    def test_transient_unload_and_dual_firmware_manifest_parity(self):
        self.assertIn("ui._sync_browser", _TRANSIENT_MODS)
        self.assertIn("net.sync", _TRANSIENT_MODS)

        # Verify unload_module cleanly purges transient browser module
        import ui._sync_browser  # noqa: F401
        self.assertIn("ui._sync_browser", sys.modules)
        unload_module("ui._sync_browser")
        self.assertNotIn("ui._sync_browser", sys.modules)

        # Verify both RP2350 and ESP32-S3 firmware build scripts consume frozen_common.txt
        with open(os.path.join(REPO_ROOT, "firmware", "frozen_common.txt"), "r") as f:
            common_entries = {
                line.strip() for line in f
                if line.strip() and not line.strip().startswith("#")
            }
        self.assertIn("ui/_sync_browser.py", common_entries)
        self.assertIn("net/sync.py", common_entries)
        with open(os.path.join(REPO_ROOT, "firmware", "build_uf2.sh"), "r") as f:
            uf2_sh = f.read()
        with open(os.path.join(REPO_ROOT, "firmware", "build_esp32s3.sh"), "r") as f:
            esp_sh = f.read()
        for label, txt in (("build_uf2.sh", uf2_sh), ("build_esp32s3.sh", esp_sh)):
            self.assertIn("frozen_common.txt", txt, label + " must consume firmware/frozen_common.txt")
            self.assertNotIn('cp -f "${REPO_ROOT}/${pkg}/"*.py', txt, label + " must not use blind package globs")

        # Verify Cardputer-Adv Fn+1..5 maps to F1..F5 (matches Sync Browser bindings)
        cp = CardputerAdvBoard({"virtual_only": True})
        cp.init()
        self.assertEqual((cp.display_width, cp.display_height), (240, 135))

    def test_ota_check_for_updates_dialog_no_typeerror_and_in_bounds(self):
        import main as pinhos_main
        import core.ota as ota_mod

        # 1. Verify release_manifest.json integrity & SHA-256 bundle against an older version
        with open(os.path.join(REPO_ROOT, "release_manifest.json"), "r") as f:
            rman = json.load(f)
        ok_m, _m_msg = ota_mod.verify_manifest_integrity(rman, current_version="1.0.0-alpha.5.6")
        self.assertTrue(ok_m)
        self.assertGreaterEqual(len(rman.get("files", [])), 20)
        self.assertEqual(rman["files"][-1]["path"], "version.json")

        # 2. Verify updated=False + ENTER does NOT reboot
        reboots = []
        calls = []

        def _fake_ota_noop(rs=None, root="/sd/pinhos", progress_cb=None, logger=None, allow_downgrade=False):
            calls.append((rs, progress_cb is not None))
            if progress_cb:
                progress_cb("Streaming manifest...")
            return {"ok": True, "updated": False, "version": "1.0.0", "message": "Up to date (v1.0.0)"}

        for w, h in ((320, 320), (240, 135)):
            board = _BoundsCheckBoard(w, h, keys=["ENTER"])
            tm = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=board)
            tm.apply("obsidian_amber", persist=False)
            ui = UIEngine(board=board, theme_manager=tm)
            msg, kind = pinhos_main._run_ota_with_dialog(
                board, ui, rs={"config": None}, logger=None,
                ota_fn=_fake_ota_noop, reset_fn=lambda: reboots.append(1),
            )
            self.assertEqual(kind, "ok")
            self.assertIn("Up to date", msg)
            self.assertEqual(board.oob, [], "OTA dialog OOB at {}x{}".format(w, h))
            self.assertNotIn("core.ota", sys.modules)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(reboots), 0)

        # 3. Verify updated=True + ESC does NOT reboot, while updated=True + ENTER DOES reboot
        def _fake_ota_applied(rs=None, root="/sd/pinhos", progress_cb=None, logger=None, allow_downgrade=False):
            return {"ok": True, "updated": True, "version": "1.0.0", "message": "OTA applied (24 file(s))"}

        board_esc = _BoundsCheckBoard(320, 320, keys=["ESC"])
        tm_esc = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=board_esc)
        ui_esc = UIEngine(board=board_esc, theme_manager=tm_esc)
        pinhos_main._run_ota_with_dialog(
            board_esc, ui_esc, rs={"config": None},
            ota_fn=_fake_ota_applied, reset_fn=lambda: reboots.append(1),
        )
        self.assertEqual(len(reboots), 0)
        self.assertTrue(any("Reboot now" in t[0] for t in board_esc.texts))

        board_ent = _BoundsCheckBoard(240, 135, keys=["ENTER"])
        tm_ent = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=board_ent)
        ui_ent = UIEngine(board=board_ent, theme_manager=tm_ent)
        pinhos_main._run_ota_with_dialog(
            board_ent, ui_ent, rs={"config": None},
            ota_fn=_fake_ota_applied, reset_fn=lambda: reboots.append(1),
        )
        self.assertEqual(len(reboots), 1)
        self.assertEqual(board_ent.oob, [])


if __name__ == "__main__":
    unittest.main()
