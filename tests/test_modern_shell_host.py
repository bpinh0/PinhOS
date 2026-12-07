# PinhOS — Host Unit Test Suite for WebKitGTK MODERN Shell Host, Token Auth & Kiosk Lockdown
# Run on host with: python3 -m unittest tests/test_modern_shell_host.py -v

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from boards.uconsole import UConsoleBoard
from linux.modern_shell.host import (
    build_token_injection_js,
    is_allowed_navigation_url,
    is_blocked_accelerator,
)
from linux.modern_shell.layout import (
    default_layout_copy,
    validate_widget_layout,
)
from linux.modern_shell.server import (
    ModernShellState,
    create_server,
    validate_launch_request,
)
from linux.modern_shell.weather import (
    OpenMeteoClient,
    decode_wmo_code,
    offline_weather,
    parse_open_meteo_response,
)


class TestWebKitSecurityPolicies(unittest.TestCase):
    def test_navigation_origin_lock(self):
        self.assertTrue(is_allowed_navigation_url("http://127.0.0.1:8765/", "127.0.0.1", 8765))
        self.assertTrue(is_allowed_navigation_url("http://127.0.0.1:8765/api/telemetry", "127.0.0.1", 8765))
        self.assertTrue(is_allowed_navigation_url("about:blank", "127.0.0.1", 8765))

        # External origins, wrong port, non-http schemes must be blocked
        for bad in (
            "https://example.com/",
            "http://127.0.0.1:9999/",
            "http://192.168.1.10:8765/",
            "http://localhost:8765/",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "data:text/html,<h1>x</h1>",
            "",
        ):
            self.assertFalse(is_allowed_navigation_url(bad, "127.0.0.1", 8765), f"Should block {bad!r}")

    def test_browser_accelerators_blocked_in_production_and_allowed_in_dev(self):
        for k in ("r", "R", "t", "w", "n", "l"):
            self.assertTrue(is_blocked_accelerator(k, ctrl=True, dev_mode=False))
            self.assertFalse(is_blocked_accelerator(k, ctrl=True, dev_mode=True))
        for fk in ("F5", "F12"):
            self.assertTrue(is_blocked_accelerator(fk, ctrl=False, dev_mode=False))
            self.assertFalse(is_blocked_accelerator(fk, ctrl=False, dev_mode=True))
        # Command Bar (Ctrl+K) and Quick Controls (Ctrl+Q) must remain allowed in production
        self.assertFalse(is_blocked_accelerator("k", ctrl=True, dev_mode=False))
        self.assertFalse(is_blocked_accelerator("q", ctrl=True, dev_mode=False))

    def test_token_injection_js_is_readonly_and_escaped(self):
        js = build_token_injection_js("tok_abc123")
        self.assertIn("__PINHOS_TOKEN__", js)
        self.assertIn('"tok_abc123"', js)
        self.assertIn("writable: false", js)


class TestLaunchAllowlistAndLayoutDeduplication(unittest.TestCase):
    def test_launch_allowlist_and_shell_injection_blocking(self):
        fake_which = lambda name: f"/usr/bin/{name}" if name in ("foot", "pcmanfm", "python3", "chromium") else None

        ok_term, argv_term = validate_launch_request("terminal", which_fn=fake_which)
        self.assertTrue(ok_term)
        self.assertEqual(argv_term, ["/usr/bin/foot"])

        from linux.modern_shell.sys_tools import MOBILE_USER_AGENT
        ok_br, argv_br = validate_launch_request("browser", which_fn=fake_which)
        self.assertTrue(ok_br)
        self.assertEqual(
            argv_br,
            ["/usr/bin/chromium", "--start-maximized", "--ozone-platform-hint=auto", "--force-dark-mode", "--enable-features=WebUIDarkMode", f"--user-agent={MOBILE_USER_AGENT}"],
        )
        ok_br_desk, argv_br_desk = validate_launch_request("browser", which_fn=fake_which, mobile=False)
        self.assertTrue(ok_br_desk)
        self.assertNotIn(f"--user-agent={MOBILE_USER_AGENT}", argv_br_desk)

        ok_files, argv_files = validate_launch_request("files", storage_root="/tmp/pinhos", which_fn=fake_which)
        self.assertTrue(ok_files)
        self.assertEqual(argv_files, ["/usr/bin/pcmanfm", "/tmp/pinhos"])

        # Arbitrary commands and shell injection must be rejected
        for bad_target in ("bash", "sh", "rm -rf /", "terminal;id", "../bin/sh", ""):
            ok, _ = validate_launch_request(bad_target, which_fn=fake_which)
            self.assertFalse(ok, f"Should reject target {bad_target!r}")

        for bad_applet in ("foo;rm -rf /", "../etc/passwd", "a|b", "a&b", "a`id`", ""):
            ok, _ = validate_launch_request("applet", app_id=bad_applet, which_fn=fake_which)
            self.assertFalse(ok, f"Should reject applet id {bad_applet!r}")

    def test_declarative_layout_deduplication_and_enabled_flag(self):
        defaults = default_layout_copy()
        types = [w["type"] for w in defaults["widgets"]]
        ids = [w["id"] for w in defaults["widgets"]]
        # Default layout has no duplicate widget types or IDs (no duplicate pinned_apps)
        self.assertEqual(len(types), len(set(types)))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all("enabled" in w for w in defaults["widgets"]))

        # Duplicate singleton widgets (e.g., two pinned_apps) are deduplicated
        dup_raw = {
            "wallpaper": "aurora_amber",
            "widgets": [
                {"id": "p1", "type": "pinned_apps", "x": 0, "y": 0, "w": 4, "h": 2, "enabled": True},
                {"id": "p2", "type": "pinned_apps", "x": 4, "y": 0, "w": 4, "h": 2, "enabled": True},
                {"id": "c1", "type": "clock", "x": 0, "y": 2, "w": 4, "h": 2, "enabled": False},
            ],
        }
        clean = validate_widget_layout(dup_raw)
        clean_types = [w["type"] for w in clean["widgets"]]
        self.assertEqual(clean_types.count("pinned_apps"), 1)
        self.assertEqual(clean["widgets"][1]["enabled"], False)


class TestPerBootTokenEnforcementLiveServer(unittest.TestCase):
    def _dispatch(self, handler_cls, method, path, headers=None, body=None):
        """Invoke ModernHandler.do_GET/do_POST directly in-memory (zero sockets, sandbox-safe)."""
        import io
        from email.message import Message

        raw_body = json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else (body or b"")
        hdrs = Message()
        for k, v in (headers or {}).items():
            hdrs[k] = v
        if raw_body and "Content-Length" not in hdrs:
            hdrs["Content-Length"] = str(len(raw_body))

        h = handler_cls.__new__(handler_cls)
        h.path = path
        h.headers = hdrs
        h.rfile = io.BytesIO(raw_body)
        h.wfile = io.BytesIO()
        status_box = [200]
        h.send_response = lambda code, msg=None: status_box.__setitem__(0, int(code))
        h.send_header = lambda k, v: None
        h.end_headers = lambda: None
        if method == "GET":
            h.do_GET()
        else:
            h.do_POST()
        return status_box[0], h.wfile.getvalue()

    def test_mutating_endpoints_require_valid_x_pinhos_token(self):
        from linux.modern_shell.server import make_handler

        with tempfile.TemporaryDirectory() as tmp:
            b = UConsoleBoard({"virtual_only": True, "storage_root": tmp})
            st = ModernShellState(board=b, storage_root=tmp, dev_mode=False)
            self.assertGreaterEqual(len(st.session_token), 32)
            # Even if config.json has ui_mode="gui", MODERN shell telemetry badge reports "MODERN"
            st.cfg.set("ui_mode", "gui", save_now=True, board=b)
            self.assertEqual(st.get_telemetry()["ui_mode"], "MODERN")

            handler_cls = make_handler(st)
            try:
                # Production HTML must NOT leak the session token in HTML body
                code, raw_html = self._dispatch(handler_cls, "GET", "/")
                self.assertEqual(code, 200)
                self.assertNotIn(st.session_token, raw_html.decode("utf-8"))

                # 1. Missing X-PinhOS-Token -> 401 Unauthorized
                code401, _ = self._dispatch(handler_cls, "POST", "/api/notes", body={"lines": ["unauth"]})
                self.assertEqual(code401, 401)

                # 2. Invalid X-PinhOS-Token -> 403 Forbidden
                code403, _ = self._dispatch(
                    handler_cls,
                    "POST",
                    "/api/quick-controls",
                    headers={"X-PinhOS-Token": "wrong_token"},
                    body={"brightness": 50},
                )
                self.assertEqual(code403, 403)

                # 3. Valid X-PinhOS-Token -> 200 OK
                code200, raw_ok = self._dispatch(
                    handler_cls,
                    "POST",
                    "/api/notes",
                    headers={"X-PinhOS-Token": st.session_token},
                    body={"lines": ["hello modern"]},
                )
                self.assertEqual(code200, 200)
                resp = json.loads(raw_ok.decode("utf-8"))
                self.assertTrue(resp["ok"])
                self.assertEqual(resp["lines"], ["hello modern"])

                # 4. Disallowed /api/launch target with valid token -> 403 Forbidden
                code_bad_launch, _ = self._dispatch(
                    handler_cls,
                    "POST",
                    "/api/launch",
                    headers={"X-PinhOS-Token": st.session_token},
                    body={"target": "bash"},
                )
                self.assertEqual(code_bad_launch, 403)

                # 5. App Store catalog & OTA status endpoints respond cleanly
                c_store, raw_store = self._dispatch(handler_cls, "GET", "/api/store")
                self.assertEqual(c_store, 200)
                store_data = json.loads(raw_store.decode("utf-8"))
                self.assertIn("items", store_data)

                c_ota, raw_ota = self._dispatch(handler_cls, "GET", "/api/ota/status")
                self.assertEqual(c_ota, 200)
                self.assertIn("installed_version", json.loads(raw_ota.decode("utf-8")))

                c_fb, raw_fb = self._dispatch(handler_cls, "GET", "/api/firstboot")
                self.assertEqual(c_fb, 200)
                self.assertIn("pending", json.loads(raw_fb.decode("utf-8")))
            finally:
                b.deinit()


class TestOpenMeteoWeatherAndStore(unittest.TestCase):
    def test_open_meteo_parsing_wmo_codes_and_offline_fallback(self):
        self.assertEqual(decode_wmo_code(0), ("Clear Sky", "sun"))
        self.assertEqual(decode_wmo_code(63), ("Rain", "rain"))
        self.assertEqual(decode_wmo_code(95), ("Thunderstorm", "storm"))

        sample = {
            "current": {
                "temperature_2m": 21.4,
                "relative_humidity_2m": 58,
                "weather_code": 2,
                "wind_speed_10m": 12.3,
            },
            "daily": {
                "time": ["2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09"],
                "weather_code": [2, 0, 61, 3, 1, 0],
                "temperature_2m_max": [18.2, 19.4, 15.1, 16.0, 17.5, 20.1],
                "temperature_2m_min": [11.0, 12.1, 10.2, 9.8, 10.5, 11.9],
                "precipitation_probability_max": [10, 5, 80, 35, 15, 0],
            },
        }
        parsed = parse_open_meteo_response(sample, city="Lisbon", units="C")
        self.assertTrue(parsed["online"])
        self.assertTrue(parsed["configured"])
        self.assertEqual(parsed["city"], "Lisbon")
        self.assertEqual(parsed["temp"], 21.4)
        self.assertEqual(parsed["humidity"], 58)
        self.assertEqual(parsed["condition"], "Partly Cloudy")
        self.assertEqual(parsed["icon"], "cloud_sun")
        self.assertEqual(len(parsed["forecast"]), 6)
        self.assertEqual(parsed["forecast"][1]["day"], "Tmrw")
        self.assertEqual(parsed["forecast"][2]["precip_pct"], 80)

        # Mocked OpenMeteoClient geocode + forecast (zero live network)
        def fake_opener(url):
            if "geocoding-api" in url:
                return {"results": [{"latitude": 38.72, "longitude": -9.14, "name": "Lisbon"}]}
            return sample

        cli = OpenMeteoClient(opener=fake_opener)
        w = cli.get_weather(city="Lisbon", units="C")
        self.assertTrue(w["online"])
        self.assertEqual(w["temp"], 21.4)

        # Offline / network failure degrades gracefully without raising
        def failing_opener(_url):
            raise OSError("network unreachable")

        cli_off = OpenMeteoClient(opener=failing_opener)
        w_off = cli_off.get_weather(city="Lisbon", units="C")
        self.assertFalse(w_off["online"])
        self.assertIsNone(w_off["temp"])
        self.assertEqual(w_off["icon"], "cloud_sun")

        # Unconfigured "Local" returns clean offline fallback without hitting network
        w_unconf = cli_off.get_weather(city="Local", units="C")
        self.assertFalse(w_unconf["configured"])

    def test_store_protected_theme_and_local_install_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = UConsoleBoard({"virtual_only": True, "storage_root": tmp})
            st = ModernShellState(board=b, storage_root=tmp)
            # Protected default theme cannot be removed
            res_prot = st.store_remove("obsidian_amber", kind="theme")
            self.assertFalse(res_prot["ok"])
            # Local repo theme installs cleanly into PINHOS_ROOT/themes
            res_inst = st.store_install("phosphor_green", kind="theme")
            self.assertTrue(res_inst["ok"])
            self.assertTrue(os.path.isfile(os.path.join(tmp, "themes", "phosphor_green.json")))
            res_rm = st.store_remove("phosphor_green", kind="theme")
            self.assertTrue(res_rm["ok"])
            b.deinit()


class TestModernSystemToolsAndSettings(unittest.TestCase):
    def test_proc_diskstats_and_net_dev_io_rate_parsing(self):
        from linux.modern_shell.sys_tools import IoRateTracker, parse_proc_diskstats, parse_proc_net_dev

        disk_t1 = (
            " 179 0 mmcblk0 100 0 2048 0 50 0 1024 0 0 0 0\n"
            " 179 1 mmcblk0p1 50 0 1000 0 20 0 500 0 0 0 0\n"
        )
        disk_t2 = (
            " 179 0 mmcblk0 200 0 6144 0 80 0 3072 0 0 0 0\n"
            " 179 1 mmcblk0p1 90 0 3000 0 40 0 1500 0 0 0 0\n"
        )
        # Partitions (mmcblk0p1) are ignored so whole-disk sectors are not double-counted
        self.assertEqual(parse_proc_diskstats(disk_t1), (2048 * 512, 1024 * 512))

        net_t1 = "lo: 99999 0 0 0 0 0 0 0 99999 0 0 0 0 0 0 0\nwlan0: 10240 0 0 0 0 0 0 0 5120 0 0 0 0 0 0 0\n"
        net_t2 = "lo: 99999 0 0 0 0 0 0 0 99999 0 0 0 0 0 0 0\nwlan0: 61440 0 0 0 0 0 0 0 25600 0 0 0 0 0 0 0\n"
        self.assertEqual(parse_proc_net_dev(net_t1), (10240, 5120))

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "net"), exist_ok=True)
            t_now = [100.0]
            tracker = IoRateTracker(proc_root=tmp, now_fn=lambda: t_now[0])
            with open(os.path.join(tmp, "diskstats"), "w") as f:
                f.write(disk_t1)
            with open(os.path.join(tmp, "net", "dev"), "w") as f:
                f.write(net_t1)
            s1 = tracker.sample()
            self.assertEqual(s1["disk_total_mbs"], 0.0)

            t_now[0] = 102.0  # 2 seconds elapsed
            with open(os.path.join(tmp, "diskstats"), "w") as f:
                f.write(disk_t2)
            with open(os.path.join(tmp, "net", "dev"), "w") as f:
                f.write(net_t2)
            s2 = tracker.sample()
            self.assertAlmostEqual(s2["disk_read_mbs"], 1.0, places=2)
            self.assertAlmostEqual(s2["disk_write_mbs"], 0.5, places=2)
            self.assertAlmostEqual(s2["net_rx_kbs"], 25.0, places=1)
            self.assertAlmostEqual(s2["net_tx_kbs"], 10.0, places=1)

    def test_system_card_config_persistence_and_serial_ssh_screenshot_guards(self):
        from linux.modern_shell.sys_tools import (
            SerialConsoleManager,
            add_ssh_key,
            capture_screenshot,
            is_allowed_serial_port,
            list_serial_ports,
            remove_ssh_key,
        )

        with tempfile.TemporaryDirectory() as tmp:
            # 1. System Card config persists cleanly in modern_layout.json
            b = UConsoleBoard({"virtual_only": True, "storage_root": tmp})
            st = ModernShellState(board=b, storage_root=tmp)
            sc = st.update_system_card({"metrics": ["cpu", "disk_io"], "primary_ring": "io_throughput", "poll_ms": 1000})
            self.assertEqual(sc["metrics"], ["cpu", "disk_io"])
            self.assertEqual(sc["primary_ring"], "io_throughput")
            self.assertEqual(sc["poll_ms"], 1000)

            # 2. Serial port allowlist & enumeration
            self.assertTrue(is_allowed_serial_port("/dev/ttyUSB0"))
            self.assertTrue(is_allowed_serial_port("/dev/ttyACM1"))
            self.assertFalse(is_allowed_serial_port("/etc/passwd"))
            self.assertFalse(is_allowed_serial_port("/dev/ttyUSB0/../../etc/shadow"))
            fake_dev = os.path.join(tmp, "dev")
            os.makedirs(fake_dev, exist_ok=True)
            open(os.path.join(fake_dev, "ttyUSB0"), "w").close()
            open(os.path.join(fake_dev, "ttyACM0"), "w").close()
            ports = list_serial_ports(dev_dir=fake_dev)
            self.assertEqual(len(ports), 2)
            sm = SerialConsoleManager(dev_dir=fake_dev)
            self.assertFalse(sm.open("/etc/passwd")["ok"])

            # 3. SSH authorized_keys validation + add/remove
            bad_k = add_ssh_key("not-a-valid-key", home_dir=tmp)
            self.assertFalse(bad_k["ok"])
            ok_k = add_ssh_key("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey user@uconsole", home_dir=tmp)
            self.assertTrue(ok_k["ok"])
            self.assertEqual(len(ok_k["keys"]), 1)
            rm_k = remove_ssh_key(0, home_dir=tmp)
            self.assertTrue(rm_k["ok"])
            self.assertEqual(len(rm_k["keys"]), 0)

            # 4. Screenshot endpoint requires valid X-PinhOS-Token and saves PNG + mirror
            from linux.modern_shell.server import make_handler
            handler_cls = make_handler(st)
            code401, _ = TestPerBootTokenEnforcementLiveServer()._dispatch(handler_cls, "POST", "/api/screenshot", body={})
            self.assertEqual(code401, 401)
            shot = capture_screenshot(repo_root=tmp, home_dir=tmp, run_dir=os.path.join(tmp, "run"))
            self.assertTrue(shot["ok"])
            self.assertTrue(os.path.isfile(shot["path"]))
            self.assertTrue(os.path.isfile(os.path.join(tmp, ".tmp", "latest_modern_screenshot.png")))
            b.deinit()

    def test_power_button_short_sleep_and_long_dialog_plus_boot_toggles(self):
        from linux.modern_shell.sys_tools import PowerButtonController, ssh_set_boot

        # 1. PowerButtonController distinguishes short press (<0.8s) vs long press (>=0.8s)
        t_now = [10.0]
        events = []
        pbc = PowerButtonController(
            long_press_s=0.8,
            on_short_press=lambda: events.append("short"),
            on_long_press=lambda: events.append("long"),
            now_fn=lambda: t_now[0],
        )
        pbc.handle_key_down()
        t_now[0] = 10.3
        self.assertEqual(pbc.handle_key_up(), "short_press")
        pbc.handle_key_down()
        t_now[0] = 11.2
        self.assertEqual(pbc.handle_key_up(), "long_press")
        self.assertEqual(events, ["short", "long"])

        # 2. Screen sleep/wake + sleep_timeout_s + com_auto_boot persist cleanly
        with tempfile.TemporaryDirectory() as tmp:
            b = UConsoleBoard({"virtual_only": True, "storage_root": tmp})
            st = ModernShellState(board=b, storage_root=tmp)
            st.set_screen_sleep(True)
            self.assertTrue(st.screen_asleep)
            st.set_power_dialog(True)
            self.assertTrue(st.power_dialog_open)
            self.assertFalse(st.screen_asleep)  # Opening Power Dialog wakes screen

            sc = st.update_system_card({
                "sleep_timeout_s": 180,
                "com_auto_boot": True,
                "com_boot_port": "/dev/ttyUSB0",
                "com_boot_baud": 115200,
            })
            self.assertEqual(sc["sleep_timeout_s"], 180)
            self.assertTrue(sc["com_auto_boot"])
            self.assertEqual(sc["com_boot_port"], "/dev/ttyUSB0")
            b.deinit()

        # 3. ssh_set_boot invokes allowlisted systemctl enable/disable
        cmds = []
        r_en = ssh_set_boot(True, runner=lambda argv, timeout=15: (cmds.append(argv) or (0, "", "")))
        self.assertTrue(r_en["ok"])
        self.assertIn("enable", cmds[0])
        self.assertIn("ssh", cmds[0])

        # 3b. set_wifi_country validates 2-letter ISO code and runs rfkill unblock + iw reg set
        from linux.modern_shell.sys_tools import set_wifi_country
        self.assertFalse(set_wifi_country("INVALID")["ok"])
        wcmds = []
        r_cc = set_wifi_country("pt", runner=lambda argv, timeout=10: (wcmds.append(argv) or (0, "", "")))
        self.assertTrue(r_cc["ok"])
        self.assertEqual(r_cc["country"], "PT")
        self.assertTrue(any("rfkill" in c and "unblock" in c for c in wcmds))
        self.assertTrue(any("iw" in c and "PT" in c for c in wcmds))

        # 4. logind power-key override exists and is wired in build_uconsole_img.sh
        self.assertTrue(os.path.isfile(os.path.join(REPO_ROOT, "linux", "etc", "logind-pinhos.conf")))
        with open(os.path.join(REPO_ROOT, "firmware", "build_uconsole_img.sh"), "r", encoding="utf-8") as f:
            self.assertIn("pinhos-power.conf", f.read())

    def test_app_template_sideload_linter_targets_gating_and_open_url(self):
        from core.sandbox import is_app_target_compatible
        from linux.modern_shell.sys_tools import lint_sideloaded_app, ssh_set_password_auth, validate_open_url

        # 1. targets gating: uconsole/linux app allowed on uconsole, blocked on picocalc/cardputer_adv
        yt_meta = {"id": "youtube_app", "targets": ["uconsole", "linux"]}
        self.assertTrue(is_app_target_compatible(yt_meta, board_id="uconsole", is_linux=True))
        self.assertFalse(is_app_target_compatible(yt_meta, board_id="picocalc", is_linux=False))
        self.assertFalse(is_app_target_compatible(yt_meta, board_id="cardputer_adv", is_linux=False))
        # Apps without targets run everywhere
        self.assertTrue(is_app_target_compatible({"id": "hello_world"}, board_id="cardputer_adv", is_linux=False))

        # 2. Linter accepts compliant app_template.py and rejects forbidden tokens (machine.Pin / shell=True)
        with tempfile.TemporaryDirectory() as tmp:
            good_app = os.path.join(tmp, "youtube_app.py")
            with open(good_app, "w", encoding="utf-8") as f:
                f.write(
                    'APP_META = {"id": "youtube_app", "name": "YouTube", "version": "1.0.0", '
                    '"category": "Media", "entry": "main", "min_sram": 24576, '
                    '"ui_modes": ["gui", "native"], "targets": ["uconsole", "linux"]}\n'
                    'def main(ctx):\n    return {"ok": True}\n'
                )
            res_good = lint_sideloaded_app(good_app, board_id="uconsole", is_linux=True)
            self.assertTrue(res_good["ok"], res_good["errors"])
            self.assertTrue(res_good["compatible"])
            res_pico = lint_sideloaded_app(good_app, board_id="picocalc", is_linux=False)
            self.assertTrue(res_pico["ok"])
            self.assertFalse(res_pico["compatible"])

            bad_app = os.path.join(tmp, "bad_app.py")
            with open(bad_app, "w", encoding="utf-8") as f:
                f.write(
                    'APP_META = {"id": "Bad-ID", "ui_modes": ["gui"]}\n'
                    'import subprocess\n'
                    'subprocess.run("ls", shell=True)\n'
                    'p = machine.Pin(1)\n'
                )
            res_bad = lint_sideloaded_app(bad_app, board_id="uconsole", is_linux=True)
            self.assertFalse(res_bad["ok"])
            joined = "\n".join(res_bad["errors"])
            self.assertIn("shell=True", joined)
            self.assertIn("machine.Pin", joined)

            # 3. ssh_set_password_auth writes drop-in conf safely
            conf_p = os.path.join(tmp, "90-pinhos-auth.conf")
            r_pw = ssh_set_password_auth(False, runner=lambda argv, timeout=10: (0, "", ""), conf_path=conf_p)
            self.assertTrue(r_pw["ok"])
            with open(conf_p, "r", encoding="utf-8") as f:
                self.assertEqual(f.read().strip(), "PasswordAuthentication no")

        # 4. validate_open_url routes YouTube to mpv --ytdl=yes, blocks javascript:/file:/http:
        ok_yt, argv_yt = validate_open_url(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            which_fn=lambda b: f"/usr/bin/{b}" if b in ("mpv", "chromium") else None,
        )
        self.assertTrue(ok_yt)
        self.assertEqual(argv_yt, ["/usr/bin/mpv", "--ytdl=yes", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"])

        ok_web, argv_web = validate_open_url(
            "https://pinhos.cloud/docs",
            which_fn=lambda b: "/usr/bin/chromium" if b == "chromium" else None,
        )
        self.assertTrue(ok_web)
        from linux.modern_shell.sys_tools import MOBILE_USER_AGENT
        self.assertEqual(
            argv_web,
            ["/usr/bin/chromium", "--start-maximized", "--ozone-platform-hint=auto", "--force-dark-mode", "--enable-features=WebUIDarkMode", f"--user-agent={MOBILE_USER_AGENT}", "https://pinhos.cloud/docs"],
        )

        for bad_u in ("javascript:alert(1)", "file:///etc/passwd", "http://example.com", "https://a.b/c d"):
            ok_b, _ = validate_open_url(bad_u, which_fn=lambda b: "/usr/bin/chromium")
            self.assertFalse(ok_b, f"Should reject {bad_u!r}")

        # 5. Real apps/youtube_app.py passes linter, runs on uConsole via ctx.open_url, and guards PicoCalc
        yt_path = os.path.join(REPO_ROOT, "apps", "youtube_app.py")
        yt_lint_u = lint_sideloaded_app(yt_path, board_id="uconsole", is_linux=True)
        self.assertTrue(yt_lint_u["ok"], yt_lint_u["errors"])
        self.assertTrue(yt_lint_u["compatible"])
        yt_lint_p = lint_sideloaded_app(yt_path, board_id="picocalc", is_linux=False)
        self.assertFalse(yt_lint_p["compatible"])

        from apps import youtube_app
        from boards.picocalc import PicoCalcBoard
        from core.sandbox import AppContext

        pico = PicoCalcBoard({"virtual_only": True})
        pico.init()
        res_p = youtube_app.main(AppContext(youtube_app.APP_META, board=pico))
        self.assertFalse(res_p["ok"])
        self.assertEqual(res_p["reason"], "unsupported_target")

        ucon = UConsoleBoard({"virtual_only": True})
        ucon.init()
        keys = ["DOWN", "ENTER", "ESC"]
        ucon.poll_key = lambda: keys.pop(0) if keys else "ESC"
        opened = []
        ctx_u = AppContext(
            youtube_app.APP_META,
            board=ucon,
            open_url_fn=lambda u: (opened.append(u) or {"ok": True, "url": u}),
        )
        res_u = youtube_app.main(ctx_u)
        self.assertTrue(res_u["ok"])
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].startswith("https://www.youtube.com/"))

        # 6. Real apps/web_browser.py passes linter, launches https:// on uConsole, and guards Cardputer-Adv
        wb_path = os.path.join(REPO_ROOT, "apps", "web_browser.py")
        wb_lint = lint_sideloaded_app(wb_path, board_id="uconsole", is_linux=True)
        self.assertTrue(wb_lint["ok"], wb_lint["errors"])
        self.assertTrue(wb_lint["compatible"])
        from apps import web_browser
        from boards.cardputer_adv import CardputerAdvBoard
        card = CardputerAdvBoard({"virtual_only": True})
        card.init()
        self.assertEqual(web_browser.main(AppContext(web_browser.APP_META, board=card))["reason"], "unsupported_target")
        keys_wb = ["ENTER", "ESC"]
        ucon.poll_key = lambda: keys_wb.pop(0) if keys_wb else "ESC"
        opened_wb = []
        res_wb = web_browser.main(AppContext(
            web_browser.APP_META, board=ucon,
            open_url_fn=lambda u: (opened_wb.append(u) or {"ok": True, "url": u}),
        ))
        self.assertTrue(res_wb["ok"])
        self.assertEqual(opened_wb, ["https://pinhos.cloud/"])
        ucon.deinit()

    def test_screensaver_config_validation_and_https_url_filter(self):
        from linux.modern_shell.layout import validate_system_card

        sc = validate_system_card({
            "screensaver_mode": "matrix",
            "screensaver_timeout_s": 120,
            "screensaver_interval_s": 15,
            "screensaver_lock_after": True,
            "screensaver_show_clock": False,
            "screensaver_custom_urls": [
                "https://images.unsplash.com/photo-1.jpg",
                "http://insecure.example/x.jpg",
                "javascript:alert(1)",
            ],
        })
        self.assertEqual(sc["screensaver_mode"], "matrix")
        self.assertEqual(sc["screensaver_timeout_s"], 120)
        self.assertEqual(sc["screensaver_interval_s"], 15)
        self.assertTrue(sc["screensaver_lock_after"])
        self.assertFalse(sc["screensaver_show_clock"])
        self.assertEqual(sc["screensaver_custom_urls"], ["https://images.unsplash.com/photo-1.jpg"])

        sc_bad = validate_system_card({"screensaver_mode": "unknown", "screensaver_interval_s": 1})
        self.assertEqual(sc_bad["screensaver_mode"], "cyberdeck")
        self.assertEqual(sc_bad["screensaver_interval_s"], 5)

    def test_store_catalog_parses_real_items_and_filters_by_platform_targets(self):
        from net.sync import filter_catalog_for_board

        with tempfile.TemporaryDirectory() as tmp:
            st = ModernShellState(storage_root=tmp, dev_mode=True)
            cat = st.get_store_catalog()
            app_ids = {it["id"] for it in cat["items"] if it["kind"] == "app"}
            theme_ids = {it["id"] for it in cat["items"] if it["kind"] == "theme"}
            # uConsole CM5 / MODERN sees ONLY Linux/MODERN apps (+ shared themes), never MCU applets
            self.assertEqual(app_ids, {"youtube_app", "web_browser"})
            self.assertIn("obsidian_amber", theme_ids)
            yt = next(it for it in cat["items"] if it["id"] == "youtube_app")
            self.assertEqual(yt["platform_badge"], "LINUX / MODERN")

        # PicoCalc RP2350 MCU store_index.json['items'] strictly excludes Linux/MODERN apps even on older firmware
        with open(os.path.join(REPO_ROOT, "store_index.json"), "r", encoding="utf-8") as f:
            raw_idx = json.load(f)
        raw_mcu_app_ids = {it["id"] for it in raw_idx["items"] if it.get("type") == "app"}
        self.assertNotIn("youtube_app", raw_mcu_app_ids)
        self.assertNotIn("web_browser", raw_mcu_app_ids)
        mcu_items = filter_catalog_for_board(raw_idx["items"], board_id="picocalc", is_linux=False)
        mcu_app_ids = {it["id"] for it in mcu_items if it.get("type") == "app"}
        self.assertEqual(mcu_app_ids, {"audio_player", "wifi_spectrum", "quick_calc", "matrix_deck", "hello_world"})

    def test_multi_display_wlr_randr_and_pinned_apps_layout(self):
        from linux.modern_shell.layout import validate_system_card
        from linux.modern_shell.sys_tools import configure_displays, list_displays

        sc = validate_system_card({
            "pinned_apps": ["terminal", "youtube_app", "browser", "bad/id!"],
            "browser_mobile_default": False,
        })
        self.assertEqual(sc["pinned_apps"], ["terminal", "youtube_app", "browser"])
        self.assertFalse(sc["browser_mobile_default"])

        fake_json = json.dumps([
            {"name": "DSI-2", "description": "uConsole Panel", "enabled": True, "scale": 1.0, "position": {"x": 0, "y": 0}, "modes": [{"width": 1280, "height": 720, "current": True}]},
            {"name": "HDMI-A-1", "description": "External 1080p", "enabled": True, "scale": 1.0, "position": {"x": 1280, "y": 0}, "modes": [{"width": 1920, "height": 1080, "current": True}]},
        ])
        calls = []
        def fake_runner(argv, timeout=8):
            calls.append(argv)
            if "--json" in argv:
                return 0, fake_json, ""
            return 0, "", ""

        info = list_displays(runner=fake_runner)
        self.assertTrue(info["ok"])
        self.assertTrue(info["multi"])
        self.assertEqual(len(info["outputs"]), 2)

        res = configure_displays(mode="extend_right", primary="DSI-2", secondary="HDMI-A-1", runner=fake_runner)
        self.assertTrue(res["ok"])
        self.assertIn("1280,0", res["argv"])

        bad = configure_displays(mode="extend_right", primary="DSI-2;rm -rf /", runner=fake_runner)
        self.assertFalse(bad["ok"])

    def test_osd_overlay_message_protocol(self):
        from linux.modern_shell.osd import format_osd_payload, parse_osd_message

        p_vol = format_osd_payload("volume", value=72, muted=False)
        self.assertEqual(parse_osd_message(p_vol), {"kind": "volume", "value": 72, "muted": False})

        p_mute = format_osd_payload("volume", value=140, muted=True)
        self.assertEqual(parse_osd_message(p_mute), {"kind": "volume", "value": 100, "muted": True})

        p_bl = format_osd_payload("brightness")
        self.assertEqual(parse_osd_message(p_bl), {"kind": "brightness", "value": None, "muted": None})

        self.assertIsNone(parse_osd_message(b'{"kind":"invalid"}'))
        self.assertIsNone(parse_osd_message(b"not-json"))

    def test_auto_dim_screen_off_wifi_signal_and_status_bar_icons(self):
        from boards.uconsole import UConsoleBoard
        from linux.modern_shell.layout import validate_system_card
        from linux.modern_shell.server import ModernShellState
        from linux.modern_shell.sys_tools import parse_proc_net_wireless, signal_pct_to_bars

        sc = validate_system_card({
            "auto_dim_enabled": True,
            "dim_timeout_s": 45,
            "sleep_timeout_s": 600,
            "status_bar_icons": {"wifi": True, "bluetooth": False, "cpu": True, "bogus": True},
        })
        self.assertTrue(sc["auto_dim_enabled"])
        self.assertEqual(sc["dim_timeout_s"], 45)
        self.assertEqual(sc["sleep_timeout_s"], 600)
        self.assertFalse(sc["status_bar_icons"]["bluetooth"])
        self.assertTrue(sc["status_bar_icons"]["cpu"])
        self.assertNotIn("bogus", sc["status_bar_icons"])

        sample_wireless = (
            "Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE\n"
            " face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22\n"
            " wlan0: 0000   56.  -54.  -256        0      0      0      0      0        0\n"
        )
        ws = parse_proc_net_wireless(sample_wireless)
        self.assertEqual(ws["iface"], "wlan0")
        self.assertEqual(ws["signal"], 80)
        self.assertEqual(ws["bars"], 4)
        self.assertEqual(signal_pct_to_bars(0), 0)
        self.assertEqual(signal_pct_to_bars(35), 2)

        with tempfile.TemporaryDirectory() as tmp:
            b = UConsoleBoard({"virtual_only": True, "storage_root": tmp})
            st = ModernShellState(board=b, storage_root=tmp)
            b.set_backlight(80)
            st.set_screen_dim(True)
            self.assertTrue(st.screen_dimmed)
            self.assertEqual(b.get_backlight(), 10)
            # Going from dimmed -> screen off -> wake must restore 80%, not 10%
            st.set_screen_sleep(True)
            self.assertTrue(st.screen_asleep)
            self.assertFalse(st.screen_dimmed)
            self.assertEqual(b.get_backlight(), 0)
            st.set_screen_sleep(False)
            self.assertFalse(st.screen_asleep)
            self.assertEqual(b.get_backlight(), 80)
            b.deinit()

    def test_power_button_evdev_discovery_and_event_parsing(self):
        import struct
        from boards.uconsole import UConsoleBoard
        from linux.modern_shell.server import ModernShellState
        from linux.modern_shell.sys_tools import find_power_button_devices, parse_evdev_power_event

        ev_down = struct.pack("llHHi", 1, 0, 1, 116, 1)
        ev_up = struct.pack("llHHi", 1, 200, 1, 116, 0)
        ev_other = struct.pack("llHHi", 1, 300, 1, 30, 1)
        self.assertEqual(parse_evdev_power_event(ev_down), "down")
        self.assertEqual(parse_evdev_power_event(ev_up), "up")
        self.assertIsNone(parse_evdev_power_event(ev_other))

        with tempfile.TemporaryDirectory() as tmp:
            for ev, name in (("event4", "pwr_button"), ("event9", "axp20x-pek"), ("event1", "ClockworkPI Keyboard")):
                d = os.path.join(tmp, ev, "device")
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, "name"), "w", encoding="utf-8") as f:
                    f.write(name + "\n")
            devs = find_power_button_devices(sys_input_root=tmp, dev_input_root="/dev/input")
            self.assertEqual(len(devs), 2)
            self.assertTrue(any(p.endswith("event4") for p in devs))
            self.assertTrue(any(p.endswith("event9") for p in devs))

            # Physical short press must force screen sleep even when keep_awake is True
            b = UConsoleBoard({"virtual_only": True, "storage_root": tmp})
            st = ModernShellState(board=b, storage_root=tmp)
            st.manual_keep_awake = True
            opened = []
            st.on_power_dialog_open = lambda: opened.append(True)
            st.power_btn.on_short_press()
            self.assertTrue(st.screen_asleep)
            st.power_btn.on_long_press()
            self.assertTrue(st.power_dialog_open)
            self.assertFalse(st.screen_asleep)
            self.assertEqual(opened, [True])
            b.deinit()

    def test_bluetooth_pairing_debian_apt_and_desktop_discovery(self):
        from linux.modern_shell.sys_tools import (
            apt_install_package,
            apt_remove_package,
            apt_search_packages,
            bt_device_action,
            bt_list_devices,
            discover_native_desktop_apps,
        )

        # 1. Bluetooth device listing & strict MAC validation
        def fake_bt(argv, timeout=10):
            if argv[:2] == ["bluetoothctl", "devices"] and len(argv) == 2:
                return 0, "Device AA:BB:CC:DD:EE:FF Keychron K3\nDevice 11:22:33:44:55:66 AirPods\n", ""
            if argv[:3] == ["bluetoothctl", "devices", "Paired"]:
                return 0, "Device AA:BB:CC:DD:EE:FF Keychron K3\n", ""
            if argv[:3] == ["bluetoothctl", "devices", "Connected"]:
                return 0, "Device AA:BB:CC:DD:EE:FF Keychron K3\n", ""
            return 0, "Powered: yes\n", ""

        res = bt_list_devices(runner=fake_bt)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["devices"]), 2)
        self.assertTrue(res["devices"][0]["connected"])
        self.assertFalse(bt_device_action("INVALID;rm -rf /", "connect", runner=fake_bt)["ok"])
        self.assertTrue(bt_device_action("11:22:33:44:55:66", "connect", runner=fake_bt)["ok"])

        # 2. Debian .desktop file discovery
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "vlc.desktop"), "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nType=Application\nName=VLC Media Player\nComment=Media player\nExec=/usr/bin/vlc --started-from-file %U\nCategories=AudioVideo;\n")
            with open(os.path.join(tmp, "hidden.desktop"), "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nType=Application\nName=Hidden\nExec=/bin/true\nNoDisplay=true\n")
            apps = discover_native_desktop_apps(search_dirs=[tmp])
            self.assertEqual(len(apps), 1)
            self.assertEqual(apps[0]["id"], "deb_vlc")
            self.assertEqual(apps[0]["exec"], "/usr/bin/vlc --started-from-file")

            # 2b. Synthesize .desktop entry for CLI/TUI APT packages without one (e.g. ministocks -> /usr/bin/MiniStocks)
            from linux.modern_shell.sys_tools import ensure_apt_desktop_entry, remove_apt_desktop_entry
            dp = ensure_apt_desktop_entry(
                "ministocks",
                apps_dir=tmp,
                runner=lambda argv, timeout=6: (0, "/.\n/usr\n/usr/bin\n/usr/bin/MiniStocks\n", ""),
            )
            self.assertIsNotNone(dp)
            apps2 = discover_native_desktop_apps(search_dirs=[tmp])
            ms = next((a for a in apps2 if a["id"] == "deb_ministocks"), None)
            self.assertIsNotNone(ms)
            self.assertEqual(ms["name"], "MiniStocks")
            self.assertTrue(ms["terminal"])
            self.assertEqual(ms["exec"], "/usr/bin/MiniStocks")
            remove_apt_desktop_entry("ministocks", apps_dir=tmp)
            self.assertFalse(os.path.isfile(dp))

        # 3. Debian APT search/install/remove & injection guard
        def fake_apt(argv, timeout=10):
            if argv[0] == "apt-cache":
                return 0, "vlc - multimedia player and streamer\n", ""
            if argv[0] == "dpkg-query":
                return 0, "vlc\tinstall ok installed\n", ""
            return 0, "OK", ""

        sr = apt_search_packages("vlc", runner=fake_apt)
        self.assertTrue(sr["ok"])
        self.assertTrue(sr["packages"][0]["installed"])
        self.assertFalse(apt_install_package("vlc; rm -rf /", runner=fake_apt)["ok"])
        self.assertTrue(apt_install_package("galculator", runner=fake_apt)["ok"])
        self.assertTrue(apt_remove_package("galculator", runner=fake_apt)["ok"])

        # 4. Sudo password prompt flow & Android-style App Info metrics
        from boards.uconsole import UConsoleBoard
        from linux.modern_shell.server import ModernShellState
        from linux.modern_shell.sys_tools import get_app_disk_and_pkg_info

        def fake_sudo_apt(argv, timeout=10, stdin_text=None):
            if "-n" in argv:
                return 1, "", "sudo: a password is required"
            if "-S" in argv and stdin_text == "secret123\n":
                return 0, "Installed", ""
            return 1, "", "Sorry, try again."

        r_need = apt_install_package("vlc", runner=fake_sudo_apt)
        self.assertFalse(r_need["ok"])
        self.assertTrue(r_need["needs_sudo"])
        r_bad = apt_install_package("vlc", sudo_password="wrong", runner=fake_sudo_apt)
        self.assertFalse(r_bad["ok"])
        self.assertTrue(r_bad["needs_sudo"])
        r_ok = apt_install_package("vlc", sudo_password="secret123", runner=fake_sudo_apt)
        self.assertTrue(r_ok["ok"])

        info = get_app_disk_and_pkg_info("deb_vlc", source="debian", pkg="vlc", runner=lambda argv, timeout=4: (0, "3.0.21-1\t42000\tvideo\n", ""))
        self.assertEqual(info["version"], "3.0.21-1")
        self.assertEqual(info["disk_bytes"], 42000 * 1024)
        self.assertEqual(info["section"], "video")

        with tempfile.TemporaryDirectory() as tmp:
            b = UConsoleBoard({"virtual_only": True, "storage_root": tmp})
            st = ModernShellState(board=b, storage_root=tmp)
            st.record_app_usage("terminal")
            det = st.get_app_details("terminal", source="builtin")
            self.assertTrue(det["ok"])
            self.assertEqual(det["launches"], 1)
            self.assertIsNotNone(det["last_used"])
            b.deinit()

    def test_diagnostics_rotating_logs_watchdog_and_labwc_shortcuts(self):
        import xml.etree.ElementTree as ET
        from linux.modern_shell.diagnostics import ShellWatchdog, log_event, read_recent_logs
        from linux.modern_shell.osd import parse_osd_message

        self.assertEqual(parse_osd_message(b'{"kind":"lock"}'), {"kind": "lock", "value": None, "muted": None})

        with tempfile.TemporaryDirectory() as tmp:
            log_event("test", "hello watchdog", level="INFO", storage_root=tmp)
            log_event("js", "sample error", level="ERROR", storage_root=tmp)
            res = read_recent_logs(storage_root=tmp, lines=20)
            self.assertTrue(res["ok"])
            self.assertTrue(any("hello watchdog" in ln for ln in res["lines"]))
            self.assertTrue(any("sample error" in ln for ln in res["lines"]))

            t_now = [100.0]
            events = []
            asleep = [False]
            wd = ShellWatchdog(
                soft_timeout_s=25.0,
                hard_timeout_s=55.0,
                on_soft_recover=lambda: events.append("soft"),
                on_hard_recover=lambda: events.append("hard"),
                is_paused_fn=lambda: asleep[0],
                now_fn=lambda: t_now[0],
                storage_root=tmp,
            )
            self.assertEqual(wd.check_once(), "ok")
            t_now[0] = 126.0
            self.assertEqual(wd.check_once(), "soft_recover")
            t_now[0] = 156.0
            self.assertEqual(wd.check_once(), "hard_recover")
            self.assertEqual(events, ["soft", "hard"])
            wd.beat()
            asleep[0] = True
            t_now[0] = 300.0
            self.assertEqual(wd.check_once(), "paused")

        rc_path = os.path.join(REPO_ROOT, "linux", "labwc", "rc.xml")
        ET.parse(rc_path)
        with open(rc_path, "r", encoding="utf-8") as f:
            rc_txt = f.read()
        self.assertIn("XF86ScreenSaver", rc_txt)
        self.assertIn('name="Maximize"', rc_txt)
        mk_path = os.path.join(REPO_ROOT, "scripts", "pinhos_media_key.sh")
        with open(mk_path, "r", encoding="utf-8") as f:
            mk_txt = f.read()
        self.assertTrue(mk_txt.startswith("#!/usr/bin/env bash"))
        self.assertIn("vol_up)", mk_txt)
        self.assertIn("lock)", mk_txt)

        # Verify uConsole STM32 (1eaf:0024) udev rule + USB autosuspend guard
        from linux.modern_shell.diagnostics import ensure_uconsole_kbd_awake, find_uconsole_kbd_usb_device
        udev_path = os.path.join(REPO_ROOT, "linux", "etc", "99-uconsole-kbd-no-autosuspend.rules")
        self.assertTrue(os.path.isfile(udev_path))
        with tempfile.TemporaryDirectory() as tmp:
            dev = os.path.join(tmp, "1-1.2")
            os.makedirs(os.path.join(dev, "power"), exist_ok=True)
            with open(os.path.join(dev, "idVendor"), "w", encoding="utf-8") as f:
                f.write("1eaf\n")
            with open(os.path.join(dev, "idProduct"), "w", encoding="utf-8") as f:
                f.write("0024\n")
            with open(os.path.join(dev, "power", "control"), "w", encoding="utf-8") as f:
                f.write("auto\n")
            self.assertEqual(find_uconsole_kbd_usb_device(sys_usb_root=tmp), dev)
            self.assertTrue(ensure_uconsole_kbd_awake(sys_usb_root=tmp, storage_root=tmp))
            with open(os.path.join(dev, "power", "control"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read().strip(), "on")

    def test_power_save_mode_cpu_governor_and_low_battery_config(self):
        from boards.uconsole import UConsoleBoard
        from linux.modern_shell.layout import validate_system_card
        from linux.modern_shell.server import ModernShellState
        from linux.modern_shell.sys_tools import apply_cpu_power_mode

        sc = validate_system_card({
            "power_mode": "power_save",
            "low_bat_warn_pct": 15,
            "auto_powersave_enabled": True,
            "critical_shutdown_pct": 4,
        })
        self.assertEqual(sc["power_mode"], "power_save")
        self.assertEqual(sc["low_bat_warn_pct"], 15)
        self.assertEqual(sc["critical_shutdown_pct"], 4)

        with tempfile.TemporaryDirectory() as tmp:
            cpud = os.path.join(tmp, "cpu0", "cpufreq")
            os.makedirs(cpud, exist_ok=True)
            with open(os.path.join(cpud, "scaling_available_governors"), "w", encoding="utf-8") as f:
                f.write("ondemand powersave performance\n")
            with open(os.path.join(cpud, "scaling_governor"), "w", encoding="utf-8") as f:
                f.write("ondemand\n")
            res = apply_cpu_power_mode("power_save", sys_cpu_root=tmp)
            self.assertTrue(res["ok"])
            self.assertEqual(res["governor"], "powersave")
            self.assertEqual(res["cpus_updated"], 1)
            with open(os.path.join(cpud, "scaling_governor"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read().strip(), "powersave")

            b = UConsoleBoard({"virtual_only": True, "storage_root": tmp})
            st = ModernShellState(board=b, storage_root=tmp)
            b.set_backlight(85)
            st.set_power_mode("power_save")
            self.assertEqual(st.power_mode, "power_save")
            self.assertEqual(b.get_backlight(), 35)
            st.set_power_mode("balanced")
            self.assertEqual(st.power_mode, "balanced")
            self.assertEqual(b.get_backlight(), 85)
            b.deinit()


if __name__ == "__main__":
    unittest.main()
