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
        fake_which = lambda name: f"/usr/bin/{name}" if name in ("foot", "pcmanfm", "python3") else None

        ok_term, argv_term = validate_launch_request("terminal", which_fn=fake_which)
        self.assertTrue(ok_term)
        self.assertEqual(argv_term, ["/usr/bin/foot"])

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
            }
        }
        parsed = parse_open_meteo_response(sample, city="Lisbon", units="C")
        self.assertTrue(parsed["online"])
        self.assertTrue(parsed["configured"])
        self.assertEqual(parsed["city"], "Lisbon")
        self.assertEqual(parsed["temp"], 21.4)
        self.assertEqual(parsed["humidity"], 58)
        self.assertEqual(parsed["condition"], "Partly Cloudy")
        self.assertEqual(parsed["icon"], "cloud_sun")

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


if __name__ == "__main__":
    unittest.main()
