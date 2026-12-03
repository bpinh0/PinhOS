# PinhOS — Host Unit Test Suite for Capability-Gated MODERN Mode & Real Linux Telemetry
# Run on host with: python3 -m unittest tests/test_modern_mode.py -v

import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from boards import create_board, CAP_MODERN_UI
from boards.picocalc import PicoCalcBoard
from boards.cardputer_adv import CardputerAdvBoard
from boards.uconsole import UConsoleBoard
from core.config import ConfigManager, validate_ui_mode
from core.theme import ThemeManager
from ui.desktop import DesktopHome
from ui.engine import UIEngine, normalize_ui_mode
from linux.modern_shell.layout import (
    VALID_WALLPAPERS,
    VALID_WIDGET_TYPES,
    build_command_index,
    default_layout_copy,
    filter_commands,
    load_widget_layout,
    save_widget_layout,
    validate_widget_layout,
)
from linux.modern_shell.server import ModernShellState


class TestModernModeCapabilityGate(unittest.TestCase):
    def test_supported_ui_modes_strictly_gated_by_board(self):
        pico = PicoCalcBoard({"virtual_only": True})
        card = CardputerAdvBoard({"virtual_only": True})
        ucon = UConsoleBoard({"virtual_only": True})

        self.assertEqual(pico.supported_ui_modes(), ("GUI", "TUI"))
        self.assertNotIn("MODERN", pico.supported_ui_modes())
        self.assertFalse(pico.has_capability(CAP_MODERN_UI))
        self.assertFalse(pico.has_capability("modern_ui"))

        self.assertEqual(card.supported_ui_modes(), ("GUI", "TUI"))
        self.assertNotIn("MODERN", card.supported_ui_modes())
        self.assertFalse(card.has_capability(CAP_MODERN_UI))
        self.assertFalse(card.has_capability("modern_ui"))

        self.assertEqual(ucon.supported_ui_modes(), ("MODERN", "GUI", "TUI"))
        self.assertIn("MODERN", ucon.supported_ui_modes())
        self.assertTrue(ucon.has_capability(CAP_MODERN_UI))
        self.assertTrue(ucon.has_capability("modern_ui"))

    def test_config_and_ui_engine_reject_modern_on_constrained_boards(self):
        pico = PicoCalcBoard({"virtual_only": True})
        card = CardputerAdvBoard({"virtual_only": True})
        ucon = UConsoleBoard({"virtual_only": True})

        self.assertEqual(validate_ui_mode("modern", board=pico), "gui")
        self.assertEqual(validate_ui_mode("modern", board=card), "gui")
        self.assertEqual(validate_ui_mode("modern", board=ucon), "modern")

        self.assertEqual(normalize_ui_mode("modern", board=pico), "gui")
        self.assertEqual(normalize_ui_mode("modern", board=card), "gui")
        self.assertEqual(normalize_ui_mode("modern", board=ucon), "modern")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            cfg = ConfigManager(config_path=cfg_path)

            # Attempting to set 'modern' on PicoCalc or Cardputer-Adv clamps to 'gui'
            cfg.set("ui_mode", "modern", save_now=True, board=pico)
            self.assertEqual(cfg.get("ui_mode"), "gui")

            # Raw corrupted/copied config with ui_mode='modern' sanitizes to 'gui' on Cardputer-Adv
            cfg.data["ui_mode"] = "modern"
            self.assertTrue(cfg.sanitize_for_board(card, save_now=True))
            self.assertEqual(cfg.get("ui_mode"), "gui")

            # On UConsoleBoard, 'modern' is persisted cleanly
            cfg.set("ui_mode", "modern", save_now=True, board=ucon)
            self.assertEqual(cfg.get("ui_mode"), "modern")
            self.assertFalse(cfg.sanitize_for_board(ucon, save_now=False))

            # UIEngine falls back to in-process 'gui' renderer when initialized with 'modern'
            card.init()
            tm = ThemeManager(themes_dir=os.path.join(REPO_ROOT, "themes"), board=card)
            ui = UIEngine(board=card, theme_manager=tm, config=cfg)
            self.assertEqual(ui.mode, "gui")
            self.assertEqual(ui.supported_modes(), ("GUI", "TUI"))

    def test_zero_modern_leak_in_mcu_firmware_build_scripts(self):
        for rel in ("firmware/build_uf2.sh", "firmware/build_esp32s3.sh"):
            p = os.path.join(REPO_ROOT, rel)
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    txt = f.read().lower()
                self.assertNotIn("modern_shell", txt, f"MODERN shell leaked into {rel}")
                self.assertNotIn("uconsole", txt, f"uConsole HAL leaked into {rel}")


class TestUConsoleLinuxTelemetryAndModernBridge(unittest.TestCase):
    def test_uconsole_proc_meminfo_and_cpu_stat_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_dir = os.path.join(tmp, "proc")
            os.makedirs(proc_dir, exist_ok=True)
            with open(os.path.join(proc_dir, "meminfo"), "w") as f:
                f.write(
                    "MemTotal:        8192000 kB\n"
                    "MemFree:         2048000 kB\n"
                    "MemAvailable:    6144000 kB\n"
                    "SwapTotal:       2048000 kB\n"
                    "SwapFree:        1536000 kB\n"
                )
            stat_path = os.path.join(proc_dir, "stat")
            with open(stat_path, "w") as f:
                f.write("cpu  100 0 100 800 0 0 0 0\n")

            b = UConsoleBoard({"virtual_only": True, "proc_root": proc_dir, "storage_root": tmp})
            b.init()
            mem = b.get_system_memory()
            self.assertIsNotNone(mem)
            self.assertTrue(mem["is_linux_ram"])
            self.assertEqual(mem["total_kb"], 8192000)
            self.assertEqual(mem["free_kb"], 6144000)
            self.assertEqual(mem["used_kb"], 2048000)
            self.assertEqual(mem["used_pct"], 25)
            self.assertEqual(mem["swap_total_kb"], 2048000)
            self.assertEqual(mem["swap_used_kb"], 512000)
            self.assertEqual(mem["swap_pct"], 25)

            # First CPU sample primes delta; second sample computes busy %
            self.assertEqual(b.get_cpu_usage_pct(), 0)
            with open(stat_path, "w") as f:
                f.write("cpu  140 0 110 850 0 0 0 0\n")
            self.assertEqual(b.get_cpu_usage_pct(), 50)

            # DesktopHome sync_telemetry picks up real Linux RAM/swap on UConsoleBoard
            dh = DesktopHome(0, 22, 640, 294, notes_path=os.path.join(tmp, "notes.txt"))
            dh.sync_telemetry(b, ui_mode="GUI")
            self.assertIsNotNone(dh._linux_ram)
            self.assertEqual(dh.used_kb, 2048000)
            self.assertEqual(dh.free_kb, 6144000)
            self.assertEqual(dh.swap_max_kb, 2048000)
            self.assertEqual(dh.swap_used_kb, 512000)

            # Mode transition persistence on UConsoleBoard (virtual_only does not spawn shell)
            self.assertFalse(b.request_ui_mode_transition("modern"))
            self.assertEqual(b.pending_mode_transition, "modern")

    def test_modern_shell_backend_bridge_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_dir = os.path.join(tmp, "proc")
            os.makedirs(proc_dir, exist_ok=True)
            with open(os.path.join(proc_dir, "meminfo"), "w") as f:
                f.write("MemTotal: 4096000 kB\nMemAvailable: 2048000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")

            b = UConsoleBoard({"virtual_only": True, "proc_root": proc_dir, "storage_root": tmp})
            st = ModernShellState(board=b, storage_root=tmp)

            telem = st.get_telemetry()
            self.assertEqual(telem["board"], "uconsole")
            self.assertIn("MODERN", telem["supported_ui_modes"])
            self.assertTrue(telem["capabilities"]["modern_ui"])
            self.assertEqual(telem["memory"]["total_kb"], 4096000)

            # Switch mode persists cleanly via ConfigManager
            res = st.switch_mode("modern", trigger_transition=False)
            self.assertTrue(res["ok"])
            self.assertEqual(st.cfg.get("ui_mode"), "modern")

            res_bad = st.switch_mode("invalid_mode")
            self.assertFalse(res_bad["ok"])

            # File listing rejects path traversal
            self.assertIn("error", st.list_files("../../etc"))
            fl = st.list_files("")
            self.assertIsInstance(fl["entries"], list)

            # Quick Controls update backlight, sound/mute, wifi, ble, and wallpaper
            qc = st.apply_quick_controls({"wifi": False, "ble": True, "muted": True, "brightness": 55, "wallpaper": "arctic_glass"})
            self.assertFalse(qc["wifi"])
            self.assertTrue(qc["ble"])
            self.assertTrue(qc["muted"])
            self.assertEqual(qc["brightness"], 55)
            self.assertEqual(b.get_backlight(), 55)
            self.assertFalse(st.cfg.get("sound"))
            self.assertEqual(st.get_layout()["wallpaper"], "arctic_glass")


class TestModernWidgetLayoutAndCommandBar(unittest.TestCase):
    def test_widget_layout_validation_clamping_and_persistence(self):
        # Corrupt/invalid inputs fall back cleanly
        self.assertEqual(len(validate_widget_layout("bad")["widgets"]), len(default_layout_copy()["widgets"]))

        raw = {
            "wallpaper": "nonexistent_wp",
            "widgets": [
                {"id": "dup", "type": "clock", "x": 99, "y": -5, "w": 50, "h": 1},
                {"id": "dup", "type": "weather", "x": 2, "y": 1, "w": 3, "h": 2, "config": {"city": "Lisbon"}},
                {"id": "bad_one", "type": "evil_widget", "x": 0, "y": 0, "w": 4, "h": 2},
            ],
        }
        clean = validate_widget_layout(raw)
        self.assertIn(clean["wallpaper"], VALID_WALLPAPERS)
        self.assertEqual(len(clean["widgets"]), 2)
        self.assertEqual(clean["widgets"][0]["type"], "clock")
        self.assertEqual(clean["widgets"][0]["w"], 12)
        self.assertEqual(clean["widgets"][0]["h"], 2)
        self.assertEqual(clean["widgets"][0]["x"], 0)
        self.assertEqual(clean["widgets"][0]["y"], 0)
        self.assertNotEqual(clean["widgets"][0]["id"], clean["widgets"][1]["id"])

        with tempfile.TemporaryDirectory() as tmp:
            lp = os.path.join(tmp, "modern_layout.json")
            save_widget_layout(lp, clean)
            reloaded = load_widget_layout(lp)
            self.assertEqual(reloaded, clean)

            # Corrupt JSON file falls back to defaults without raising
            with open(lp, "w", encoding="utf-8") as f:
                f.write("{corrupt")
            fb = load_widget_layout(lp)
            self.assertEqual(len(fb["widgets"]), len(default_layout_copy()["widgets"]))
            for w in fb["widgets"]:
                self.assertIn(w["type"], VALID_WIDGET_TYPES)

    def test_command_bar_indexing_and_filtering(self):
        apps = [
            {"id": "gpio_probe", "name": "GPIO Probe", "category": "hardware", "description": "Inspect pins"},
            {"id": "net_radar", "name": "Wi-Fi Radar", "category": "network", "description": "Scan APs"},
        ]
        idx = build_command_index(apps)
        self.assertGreaterEqual(len(idx), 10)

        # Prefix match ranks first
        res_gpio = filter_commands("gpio", idx)
        self.assertEqual(res_gpio[0]["id"], "app:gpio_probe")

        # Keyword & case-insensitive filtering
        res_bash = filter_commands("BASH", idx)
        self.assertTrue(any(r["action"] == "window:terminal" for r in res_bash))

        res_gui = filter_commands("classic gui", idx)
        self.assertTrue(any(r["action"] == "mode:gui" for r in res_gui))

        # Empty query returns bounded list
        self.assertEqual(len(filter_commands("", idx, limit=5)), 5)


if __name__ == "__main__":
    unittest.main()
