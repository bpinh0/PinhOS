#!/usr/bin/env python3
"""
PinhOS MODERN Mode Localhost Backend Bridge (linux/modern_shell/server.py)
Strictly isolated under linux/modern_shell/ (zero MCU firmware/SRAM footprint).
Exposes PinhOS ConfigManager, UConsoleBoard real Linux telemetry, APP_META catalog,
ThemeManager, Quick Notes, File Browser, Terminal, and UI Mode transition over
127.0.0.1 HTTP+JSON so the 1280x720 MODERN desktop shares the exact same state
as GUI and TUI modes.
"""

import ast
import hashlib
import hmac
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SHELL_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SHELL_DIR, "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from boards.uconsole import UConsoleBoard
from core.config import ConfigManager, PINHOS_ROOT, ensure_canonical_dirs, load_version_manifest
from core.theme import ThemeManager
from ui.desktop import load_notes, save_notes
from linux.modern_shell.layout import (
    VALID_WALLPAPERS,
    VALID_WIDGET_TYPES,
    build_command_index,
    default_layout_copy,
    filter_commands,
    load_widget_layout,
    save_widget_layout,
    validate_system_card,
)
from linux.modern_shell.diagnostics import log_event, read_recent_logs, reset_uconsole_kbd_usb
from linux.modern_shell.weather import OpenMeteoClient
from linux.modern_shell.sys_tools import (
    AptJobManager,
    IoRateTracker,
    MOBILE_USER_AGENT,
    PowerButtonController,
    PowerButtonEvdevMonitor,
    SerialConsoleManager,
    add_ssh_key,
    apply_cpu_power_mode,
    apt_install_package,
    apt_remove_package,
    apt_search_packages,
    bt_device_action,
    bt_list_devices,
    bt_power,
    bt_scan,
    capture_screenshot,
    configure_displays,
    detect_physical_keyboard,
    discover_native_desktop_apps,
    get_app_disk_and_pkg_info,
    get_audio_volume,
    get_bluetooth_status,
    get_wifi_signal,
    lint_sideloaded_app,
    list_displays,
    open_url_safe,
    remove_ssh_key,
    resolve_debian_pkg_for_desktop,
    set_audio_mute,
    set_audio_volume,
    set_wifi_country,
    ssh_set_boot,
    ssh_set_password_auth,
    ssh_status,
    ssh_toggle,
    wifi_connect,
    wifi_disconnect,
    wifi_forget,
    wifi_scan,
)


def _read_uptime_s():
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as f:
            return int(float(f.read().split()[0]))
    except Exception:
        return 0


def _read_host_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("1.1.1.1", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        return "127.0.0.1"


def _discover_apps(repo_root, storage_root, board_id="uconsole", is_linux=True):
    """Discover & lint apps from repo apps/ and PINHOS_ROOT/apps/ using app_template.py contract."""
    found = []
    seen = set()
    for base in (os.path.join(storage_root, "apps"), os.path.join(repo_root, "apps")):
        if not os.path.isdir(base):
            continue
        for fname in sorted(os.listdir(base)):
            if not fname.endswith(".py") or fname.startswith("_"):
                continue
            fpath = os.path.join(base, fname)
            app_id = fname[:-3]
            if app_id in seen:
                continue
            meta = {"id": app_id, "name": app_id.replace("_", " ").title(), "version": "1.0.0", "category": "apps", "description": ""}
            lint = lint_sideloaded_app(fpath, board_id=board_id, is_linux=is_linux)
            if isinstance(lint.get("meta"), dict):
                meta.update(lint["meta"])
            meta["path"] = fpath
            meta["lint_ok"] = bool(lint.get("ok"))
            meta["compatible"] = bool(lint.get("compatible", True))
            meta["lint_errors"] = list(lint.get("errors") or [])
            found.append(meta)
            seen.add(app_id)
    return found


# Explicit command allowlist for POST /api/launch (blocks arbitrary shell injection)
LAUNCH_ALLOWLIST = {
    "terminal": ("foot", "alacritty", "lxterminal", "xterm"),
    "files": ("pcmanfm", "thunar", "nautilus", "dolphin"),
    "browser": ("chromium", "chromium-browser", "google-chrome", "firefox"),
    "applet": ("micropython", "python3"),
    "desktop": (),
}

_FORBIDDEN_ARG_CHARS = set(";|&$`><\n\r")


def validate_launch_request(target, app_id=None, storage_root=None, which_fn=None, mobile=True):
    """
    Validate a POST /api/launch request against LAUNCH_ALLOWLIST.
    Returns (ok, argv_or_error_msg). Never invokes a shell.
    """
    t = str(target or "").strip().lower()
    if t not in LAUNCH_ALLOWLIST:
        return False, f"Launch target not allowed: {t!r}"

    finder = which_fn or shutil.which
    if t == "desktop":
        import shlex
        aid = str(app_id or "").strip()
        if not aid or len(aid) > 64 or any(c in _FORBIDDEN_ARG_CHARS for c in aid):
            return False, "Invalid desktop app id"
        desk_apps = discover_native_desktop_apps()
        match = next((a for a in desk_apps if a["id"] == aid or a["desktop_id"] == aid), None)
        if match is None:
            return False, f"Native desktop app not found: {aid}"
        try:
            parts = shlex.split(match["exec"])
        except Exception:
            return False, "Invalid desktop Exec line"
        if not parts:
            return False, "Empty desktop Exec line"
        exe = parts[0] if os.path.isabs(parts[0]) and os.path.isfile(parts[0]) else finder(parts[0])
        if not exe:
            return False, f"Executable not found: {parts[0]}"
        argv = [exe] + parts[1:]
        if match.get("terminal"):
            foot_exe = finder("foot")
            if foot_exe:
                return True, [foot_exe, "-T", match.get("name") or aid] + argv
        return True, argv

    if t == "applet":
        aid = str(app_id or "").strip()
        if not aid or len(aid) > 64 or any(c in _FORBIDDEN_ARG_CHARS for c in aid) or "/" in aid or "\\" in aid or ".." in aid:
            return False, "Invalid applet id"
        # Resolve applet path strictly inside storage_root/apps or REPO_ROOT/apps
        app_path = None
        for base in (os.path.join(storage_root or PINHOS_ROOT, "apps"), os.path.join(REPO_ROOT, "apps")):
            cand = os.path.join(base, aid + ".py")
            if os.path.isfile(cand):
                app_path = cand
                break
        if app_path is None:
            return False, f"Applet not found: {aid}"
        runner_script = os.path.join(SHELL_DIR, "run_applet.py")
        py_exe = finder("python3") or sys.executable
        if not py_exe:
            return False, "No Python runtime found"
        foot_exe = finder("foot")
        if foot_exe:
            return True, [foot_exe, "-T", f"PinhOS · {aid}", py_exe, runner_script, app_path]
        return True, [py_exe, runner_script, app_path]

    for bin_name in LAUNCH_ALLOWLIST[t]:
        exe = finder(bin_name)
        if exe:
            if t == "files" and storage_root:
                return True, [exe, str(storage_root)]
            if t == "browser" and bin_name in ("chromium", "chromium-browser", "google-chrome"):
                argv = [exe, "--start-maximized", "--ozone-platform-hint=auto", "--force-dark-mode", "--enable-features=WebUIDarkMode"]
                if mobile:
                    argv.append(f"--user-agent={MOBILE_USER_AGENT}")
                return True, argv
            return True, [exe]
    return False, f"No allowed binary installed for '{t}' ({', '.join(LAUNCH_ALLOWLIST[t])})"


class ModernShellState:
    """Shared state bridge between PinhOS core services and the MODERN HTTP server."""

    def __init__(self, board=None, cfg=None, theme_mgr=None, storage_root=None, session_token=None, dev_mode=False):
        self.storage_root = (storage_root or PINHOS_ROOT).rstrip("/") or "/"
        self.session_token = str(session_token or os.environ.get("PINHOS_MODERN_TOKEN") or secrets.token_urlsafe(32))
        self.dev_mode = bool(dev_mode or os.environ.get("PINHOS_MODERN_DEV") == "1")
        self.board = board or UConsoleBoard({"virtual_only": True, "storage_root": self.storage_root})
        if not self.board.initialized:
            self.board.init()
        self.board.mount_sd()
        ensure_canonical_dirs(root=self.storage_root)
        self.cfg = cfg or ConfigManager(config_path=os.path.join(self.storage_root, "config.json"))
        self.manifest = load_version_manifest(root=self.storage_root)
        themes_dir = os.path.join(self.storage_root, "themes")
        if not os.path.isdir(themes_dir) or not os.listdir(themes_dir):
            themes_dir = os.path.join(REPO_ROOT, "themes")
        self.theme_mgr = theme_mgr or ThemeManager(themes_dir=themes_dir, config=self.cfg, board=self.board)
        self.notes_path = os.path.join(self.storage_root, "notes.txt")
        self.layout_path = os.path.join(self.storage_root, "modern_layout.json")
        self.usage_path = os.path.join(self.storage_root, "app_usage.json")
        self._app_usage = self._load_app_usage()
        self.layout = load_widget_layout(self.layout_path)
        self.weather_client = OpenMeteoClient()
        self.io_tracker = IoRateTracker()
        self.serial_mgr = SerialConsoleManager()
        self.apt_jobs = AptJobManager()
        self.screen_asleep = False
        self.screen_dimmed = False
        self.last_ui_bl_ts = 0.0
        self._radio_cache_ts = 0.0
        self._wifi_sig_cache = {"connected": False, "signal": 0, "bars": 0, "dbm": None, "iface": "", "ssid": ""}
        self._bt_cache = {"available": False, "enabled": False, "connected": False}
        self.power_dialog_open = False
        self.manual_keep_awake = False
        self._sleep_inhibit_procs = []
        self.auth_path = os.path.join(self.storage_root, "auth.json")
        self._now_fn = time.monotonic
        self._auth_fail_count = 0
        self._auth_lockout_until = 0.0
        self._auth_data = self._load_auth()
        self.session_locked = bool(self._auth_data.get("enabled") and self._auth_data.get("password_hash"))
        self._saved_brightness = int(self.cfg.get("lcd_brightness", 80))
        self._pre_dim_brightness = self._saved_brightness
        self._pre_powersave_brightness = self._saved_brightness
        self.power_mode = str((self.layout.get("system_card") or {}).get("power_mode") or "balanced").lower()
        self.on_power_dialog_open = None
        self.on_lock_requested = None
        self.watchdog = None
        self._pwr_monitor = None
        self._last_pwr_toggle_ts = 0.0
        self._last_sleep_change_ts = 0.0
        log_event("server", f"ModernShellState initialized (root={self.storage_root})", storage_root=self.storage_root)
        self.power_btn = PowerButtonController(
            long_press_s=0.8,
            on_short_press=self._on_power_short_press,
            on_long_press=lambda: self.set_power_dialog(True),
        )
        # Auto-open COM/Serial port on boot if configured and present
        sc_init = self.layout.get("system_card") or {}
        if sc_init.get("com_auto_boot") and sc_init.get("com_boot_port"):
            try:
                self.serial_mgr.open(
                    sc_init.get("com_boot_port"),
                    sc_init.get("com_boot_baud", 115200),
                    sc_init.get("com_boot_framing", "8N1"),
                )
            except Exception:
                pass
        self.quick_state = {
            "wifi": True,
            "ble": False,
            "muted": not bool(self.cfg.get("sound", True)),
            "brightness": int(self.cfg.get("lcd_brightness", 80)),
            "volume": int(self.cfg.get("audio_volume", 75)),
        }
        self.cpu_hist = []
        self.ram_hist = []
        self.disk_io_hist = []
        self.net_io_hist = []

    def get_telemetry(self):
        mem = self.board.get_system_memory() or {
            "total_kb": 0, "free_kb": 0, "used_kb": 0, "used_pct": 0,
            "swap_total_kb": 0, "swap_used_kb": 0, "swap_pct": 0, "is_linux_ram": True,
        }
        cpu_pct = self.board.get_cpu_usage_pct()
        io_now = self.io_tracker.sample()
        self.cpu_hist.append(cpu_pct)
        self.ram_hist.append(int(mem.get("used_pct", 0)))
        self.disk_io_hist.append(io_now["disk_total_mbs"])
        self.net_io_hist.append(io_now["net_total_kbs"])
        for h in (self.cpu_hist, self.ram_hist, self.disk_io_hist, self.net_io_hist):
            if len(h) > 30:
                h.pop(0)
        sd = self.board.get_sd_stats()
        bat = self.board.get_battery()
        th = self.theme_mgr.active
        live_bl = self.board.get_backlight()
        if not self.screen_asleep:
            self.quick_state["brightness"] = int(live_bl)
        aud = get_audio_volume(
            fallback_vol=self.quick_state.get("volume", 75),
            fallback_muted=self.quick_state.get("muted", False),
        )
        if aud.get("ok"):
            self.quick_state["volume"] = int(aud["volume"])
            self.quick_state["muted"] = bool(aud["muted"])
        if self.watchdog is not None:
            try:
                self.watchdog.beat()
            except Exception:
                pass
        now_mono = time.monotonic()
        if (now_mono - self._radio_cache_ts) >= 5.0:
            self._radio_cache_ts = now_mono
            try:
                self._wifi_sig_cache = get_wifi_signal()
            except Exception:
                pass
            try:
                self._bt_cache = get_bluetooth_status(fallback_enabled=bool(self.quick_state.get("ble", False)))
                if self._bt_cache.get("available"):
                    self.quick_state["ble"] = bool(self._bt_cache.get("enabled"))
            except Exception:
                pass
        return {
            "board": self.board.id,
            "board_name": self.board.name,
            "host_os": "{} {}".format(platform.system(), platform.machine()),
            "hostname": socket.gethostname() or "pinhos-uconsole",
            "version": self.manifest.get("version", "1.1.0"),
            "ui_mode": "MODERN",
            "configured_ui_mode": str(self.cfg.get("ui_mode", "modern")).upper(),
            "supported_ui_modes": list(self.board.supported_ui_modes()),
            "capabilities": {
                "modern_ui": self.board.has_capability("modern_ui"),
                "has_wifi": self.board.has_capability("has_wifi"),
                "has_ble": self.board.has_capability("has_ble"),
                "has_pointer": self.board.has_capability("has_pointer"),
                "high_res": self.board.has_capability("high_res"),
                "is_linux_host": self.board.has_capability("is_linux_host"),
            },
            "cpu_mhz": self.board.get_cpu_freq_mhz(),
            "cpu_temp_c": self.board.get_cpu_temp_c(),
            "cpu_pct": cpu_pct,
            "cpu_hist": list(self.cpu_hist),
            "memory": mem,
            "ram_hist": list(self.ram_hist),
            "io": io_now,
            "disk_io_hist": list(self.disk_io_hist),
            "net_io_hist": list(self.net_io_hist),
            "storage": sd,
            "battery": bat,
            "backlight_pct": self.board.get_backlight(),
            "ip": _read_host_ip(),
            "uptime_s": _read_uptime_s(),
            "theme": {
                "id": th.id,
                "name": th.name,
                "accent": th.raw.get("colors", {}).get("accent", "#F59E0B") if isinstance(getattr(th, "raw", None), dict) else "#F59E0B",
            },
            "storage_root": self.storage_root,
            "quick_controls": dict(self.quick_state),
            "wallpaper": self.layout.get("wallpaper", "obsidian_deck"),
            "system_card": self.layout.get("system_card", validate_system_card(None)),
            "screen_asleep": bool(self.screen_asleep),
            "screen_dimmed": bool(self.screen_dimmed),
            "sleep_inhibited": bool(self.is_sleep_inhibited()),
            "keep_awake": bool(self.manual_keep_awake),
            "power_dialog_open": bool(self.power_dialog_open),
            "power_mode": self.power_mode,
            "session_locked": bool(self._auth_data.get("password_hash") and self.session_locked),
            "hw_power_monitor": bool(self._pwr_monitor is not None and self._pwr_monitor.is_running),
            "watchdog": self.watchdog.status() if self.watchdog is not None else {"healthy": True, "last_beat_age_s": 0.0, "soft_recoveries": 0, "hard_recoveries": 0},
            "wifi_signal": dict(self._wifi_sig_cache),
            "bluetooth": dict(self._bt_cache),
            "has_physical_keyboard": bool(detect_physical_keyboard().get("has_keyboard", True)),
            "ota_channel": str(self.cfg.get("ota_channel", "stable") or "stable").lower(),
        }

    def get_layout(self):
        return self.layout

    def update_layout(self, raw_layout):
        self.layout = save_widget_layout(self.layout_path, raw_layout)
        return self.layout

    def reset_layout(self):
        self.layout = save_widget_layout(self.layout_path, default_layout_copy())
        return self.layout

    def search_commands(self, query=""):
        apps = [a for a in _discover_apps(REPO_ROOT, self.storage_root) if a.get("compatible", True) and a.get("id") != "web_browser"]
        idx = build_command_index(apps)
        for da in discover_native_desktop_apps():
            idx.append({
                "id": "desktop:" + da["id"],
                "title": da["name"],
                "category": "Debian",
                "action": "desktop:" + da["id"],
                "subtitle": da.get("desc") or "Debian Native App",
                "keywords": f"{da['name']} {da['desktop_id']} {da.get('desc', '')} debian apt native".lower(),
            })
        return filter_commands(query, idx, limit=24)

    def get_weather(self, force=False):
        """Return live cached Open-Meteo weather or graceful offline fallback."""
        city = "Porto, Portugal"
        units = "C"
        lat = None
        lon = None
        for w in self.layout.get("widgets", []):
            if w.get("type") == "weather":
                cfg = w.get("config") or {}
                raw_city = str(cfg.get("city") or "").strip()
                if raw_city and raw_city.lower() != "local":
                    city = raw_city
                units = str(cfg.get("units") or "C").upper()
                lat = cfg.get("lat")
                lon = cfg.get("lon")
                break
        return self.weather_client.get_weather(city=city, units=units, lat=lat, lon=lon, force=force)

    def update_system_card(self, patch):
        cur = dict(self.layout.get("system_card") or validate_system_card(None))
        if isinstance(patch, dict):
            cur.update(patch)
        self.layout["system_card"] = validate_system_card(cur)
        self.layout = save_widget_layout(self.layout_path, self.layout)
        return self.layout["system_card"]

    def get_network_status(self):
        return {
            "ok": True,
            "ip": _read_host_ip(),
            "wifi": bool(self.quick_state.get("wifi", True)),
            "ble": bool(self.quick_state.get("ble", False)),
            "hostname": socket.gethostname() or "pinhos-uconsole",
        }

    def get_ssh_status(self):
        user = os.environ.get("USER") or os.environ.get("USERNAME") or "pinhos"
        return ssh_status(user=user, ip=_read_host_ip())

    def take_screenshot(self):
        return capture_screenshot(repo_root=REPO_ROOT)

    def is_sleep_inhibited(self):
        alive = []
        for p in self._sleep_inhibit_procs:
            try:
                if p is not None and p.poll() is None:
                    alive.append(p)
            except Exception:
                pass
        self._sleep_inhibit_procs = alive
        return bool(self.manual_keep_awake or len(alive) > 0)

    def register_sleep_inhibitor(self, proc):
        if proc is not None:
            self._sleep_inhibit_procs.append(proc)

    def set_screen_dim(self, dimmed):
        want = bool(dimmed)
        if want and (self.screen_asleep or self.is_sleep_inhibited()):
            return {"ok": True, "screen_dimmed": self.screen_dimmed, "brightness": self.board.get_backlight()}
        if want and not self.screen_dimmed:
            cur = max(10, int(self.board.get_backlight() or self.quick_state.get("brightness", 80)))
            self._pre_dim_brightness = cur
            self.screen_dimmed = True
            self.last_ui_bl_ts = time.monotonic()
            try:
                self.board.set_backlight(10)
            except Exception:
                pass
        elif (not want) and self.screen_dimmed:
            self.screen_dimmed = False
            restore = max(10, int(self._pre_dim_brightness or self.quick_state.get("brightness", 80)))
            self.last_ui_bl_ts = time.monotonic()
            try:
                self.board.set_backlight(restore)
            except Exception:
                pass
        return {"ok": True, "screen_dimmed": self.screen_dimmed, "brightness": 10 if self.screen_dimmed else self._pre_dim_brightness}

    def set_screen_sleep(self, asleep, force=False):
        want = bool(asleep)
        if want and (not force) and self.is_sleep_inhibited():
            return {"ok": True, "screen_asleep": False, "inhibited": True, "brightness": self._saved_brightness}
        if want and not self.screen_asleep:
            base_bl = self._pre_dim_brightness if self.screen_dimmed else int(self.board.get_backlight() or self.quick_state.get("brightness", 80))
            self._saved_brightness = max(10, int(base_bl))
            self.screen_dimmed = False
            self.screen_asleep = True
            self._last_sleep_change_ts = float(self._now_fn())
            self.last_ui_bl_ts = time.monotonic()
            try:
                self.board.set_backlight(0)
            except Exception:
                pass
        elif (not want) and self.screen_asleep:
            self.screen_asleep = False
            self.screen_dimmed = False
            self._last_sleep_change_ts = float(self._now_fn())
            self.last_ui_bl_ts = time.monotonic()
            try:
                self.board.set_backlight(self._saved_brightness)
            except Exception:
                pass
        return {"ok": True, "screen_asleep": self.screen_asleep, "screen_dimmed": self.screen_dimmed, "brightness": 0 if self.screen_asleep else self._saved_brightness}

    def _on_power_short_press(self):
        now = float(self._now_fn())
        if (now - self._last_pwr_toggle_ts) < 0.8 or (now - self._last_sleep_change_ts) < 0.8:
            return
        self._last_pwr_toggle_ts = now
        self.set_screen_sleep(not self.screen_asleep, force=True)

    def start_power_monitor(self):
        if self._pwr_monitor is None:
            self._pwr_monitor = PowerButtonEvdevMonitor(self.power_btn)
        return self._pwr_monitor.start()

    def stop_power_monitor(self):
        if self._pwr_monitor is not None:
            try:
                self._pwr_monitor.stop()
            except Exception:
                pass
            self._pwr_monitor = None

    def set_power_mode(self, mode):
        m = str(mode or "balanced").strip().lower()
        res = apply_cpu_power_mode(m)
        if not res.get("ok"):
            return res
        prev = self.power_mode
        self.power_mode = m
        self.update_system_card({"power_mode": m})
        if m == "power_save" and prev != "power_save":
            cur_bl = int(self.board.get_backlight() or self.quick_state.get("brightness", 80))
            self._pre_powersave_brightness = max(15, cur_bl)
            if cur_bl > 35:
                self.last_ui_bl_ts = time.monotonic()
                self.board.set_backlight(35)
                self.quick_state["brightness"] = 35
        elif m != "power_save" and prev == "power_save":
            restore = max(15, min(100, int(self._pre_powersave_brightness or 80)))
            self.last_ui_bl_ts = time.monotonic()
            self.board.set_backlight(restore)
            self.quick_state["brightness"] = restore
        log_event("power", f"Power mode switched: {prev} -> {m} (gov={res.get('governor')})", storage_root=self.storage_root)
        return {"ok": True, "power_mode": m, "governor": res.get("governor"), "brightness": self.board.get_backlight()}

    def trigger_lock_screen(self):
        """Lock session (if password configured) or turn screen off immediately (Fn+Esc shortcut)."""
        has_pw = bool(self._auth_data.get("password_hash"))
        log_event("power", f"Lock screen triggered (has_password={has_pw})", storage_root=self.storage_root)
        if has_pw:
            self.session_locked = True
            if self.screen_asleep:
                self.set_screen_sleep(False)
            if callable(self.on_lock_requested):
                try:
                    self.on_lock_requested()
                except Exception:
                    pass
            return {"ok": True, "locked": True}
        self.set_screen_sleep(True, force=True)
        return {"ok": True, "locked": False, "screen_asleep": True}

    def set_power_dialog(self, is_open):
        self.power_dialog_open = bool(is_open)
        if self.power_dialog_open and self.screen_asleep:
            self.set_screen_sleep(False)
        if self.power_dialog_open and callable(self.on_power_dialog_open):
            try:
                self.on_power_dialog_open()
            except Exception:
                pass
        return {"ok": True, "power_dialog_open": self.power_dialog_open}

    def handle_power_action(self, action, confirmed=False):
        act = str(action or "").strip().lower()
        if act in ("gui", "tui"):
            return self.switch_mode(act, trigger_transition=bool(confirmed))
        if act not in ("reboot", "shutdown"):
            return {"ok": False, "error": f"Unknown power action: {act!r}"}
        if not confirmed:
            return {"ok": False, "error": "Explicit confirmation required"}
        cmd = ["systemctl", "reboot"] if act == "reboot" else ["systemctl", "poweroff"]
        if not shutil.which("systemctl"):
            return {"ok": True, "action": act, "simulated": True}
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "action": act}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_weather_config(self, city=None, units=None, lat=None, lon=None):
        updated = False
        for w in self.layout.get("widgets", []):
            if w.get("type") == "weather":
                cfg = w.setdefault("config", {})
                if city is not None:
                    cfg["city"] = str(city).strip() or "Local"
                if units is not None:
                    cfg["units"] = "F" if str(units).strip().upper() == "F" else "C"
                if lat is not None and lon is not None:
                    cfg["lat"] = float(lat)
                    cfg["lon"] = float(lon)
                else:
                    cfg.pop("lat", None)
                    cfg.pop("lon", None)
                updated = True
                break
        if updated:
            self.layout = save_widget_layout(self.layout_path, self.layout)
        return self.get_weather(force=True)

    def get_store_catalog(self):
        """Load open-source PinhOS community store_index.json (v1/v2 items or legacy apps/themes) and filter by target platform."""
        from core.sandbox import is_app_target_compatible

        raw = None
        for p in (os.path.join(self.storage_root, "store_index.json"), os.path.join(REPO_ROOT, "store_index.json")):
            if os.path.isfile(p):
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        raw = json.load(f)
                    break
                except Exception:
                    pass
        if not isinstance(raw, dict):
            raw = {"items": [], "apps": [], "themes": []}

        installed_apps = {a["id"]: a for a in _discover_apps(REPO_ROOT, self.storage_root, board_id=self.board.id, is_linux=True)}
        installed_themes = set(self.theme_mgr.list_themes())

        raw_apps = list(raw.get("modern_apps") or []) + list(raw.get("apps") or [])
        raw_themes = list(raw.get("themes") or [])
        for it in (raw.get("items") or []):
            if not isinstance(it, dict):
                continue
            itype = str(it.get("type") or "").strip().lower()
            fn = str(it.get("filename") or "").strip()
            if itype == "app":
                # Only include apps from shared items[] if explicitly tagged for Linux/uConsole/MODERN
                t_low = [str(x).strip().lower() for x in (it.get("targets") or [])]
                if any(x in t_low for x in ("uconsole", "linux", "modern")):
                    aid = str(it.get("id") or (fn[:-3] if fn.endswith(".py") else fn)).strip()
                    if aid:
                        ent = dict(it)
                        ent["id"] = aid
                        ent.setdefault("file", f"apps/{fn or (aid + '.py')}")
                        raw_apps.append(ent)
            elif itype == "theme":
                tid = str(it.get("id") or (fn[:-5] if fn.endswith(".json") else fn)).strip()
                if tid:
                    ent = dict(it)
                    ent["id"] = tid
                    ent.setdefault("file", f"themes/{fn or (tid + '.json')}")
                    raw_themes.append(ent)

        items = []
        seen_ids = set()
        for entry in raw_apps:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            aid = str(entry["id"])
            if ("app", aid) in seen_ids:
                continue
            if not is_app_target_compatible(entry, board_id=self.board.id, is_linux=True):
                continue
            seen_ids.add(("app", aid))
            targets = list(entry.get("targets") or ["all"])
            t_low = [str(x).lower() for x in targets]
            plat_badge = "LINUX / MODERN" if ("all" not in t_low and any(x in t_low for x in ("linux", "uconsole", "modern"))) else "ALL PLATFORMS"
            inst = installed_apps.get(aid)
            st = "installed" if inst else "available"
            if inst and str(entry.get("version", "")) and str(inst.get("version", "")) != str(entry.get("version", "")):
                st = "update"
            items.append({
                "id": aid,
                "kind": "app",
                "name": str(entry.get("name") or aid),
                "version": str(entry.get("version") or "1.0.0"),
                "category": str(entry.get("category") or "Tools"),
                "description": str(entry.get("description") or ""),
                "file": str(entry.get("file") or f"apps/{aid}.py"),
                "targets": targets,
                "platform_badge": plat_badge,
                "status": st,
            })
        for entry in raw_themes:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            tid = str(entry["id"])
            if ("theme", tid) in seen_ids:
                continue
            seen_ids.add(("theme", tid))
            items.append({
                "id": tid,
                "kind": "theme",
                "name": str(entry.get("name") or tid),
                "version": str(entry.get("version") or "1.0.0"),
                "category": "Themes",
                "description": str(entry.get("description") or "PinhOS theme"),
                "file": str(entry.get("file") or f"themes/{tid}.json"),
                "targets": list(entry.get("targets") or ["all"]),
                "platform_badge": "ALL PLATFORMS",
                "status": "installed" if tid in installed_themes else "available",
            })
        return {"items": items, "source": "bpinh0/PinhOS (Open Source)", "board": self.board.id}

    def store_install(self, item_id, kind="app"):
        """Install an app/theme from local repo or free GitHub raw URL into PINHOS_ROOT."""
        cid = str(item_id or "").strip()
        if not cid or "/" in cid or "\\" in cid or ".." in cid:
            return {"ok": False, "error": "Invalid package id"}
        k = "theme" if str(kind).lower() == "theme" else "app"
        rel = f"themes/{cid}.json" if k == "theme" else f"apps/{cid}.py"
        dst = os.path.join(self.storage_root, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        src_local = os.path.join(REPO_ROOT, rel)
        if os.path.isfile(src_local):
            shutil.copy2(src_local, dst)
            return {"ok": True, "id": cid, "kind": k, "source": "local"}
        repo = str(self.cfg.get("ota_repo", "bpinh0/PinhOS"))
        branch = str(self.cfg.get("ota_branch", "main"))
        url = f"https://raw.githubusercontent.com/{repo}/{branch}/{rel}"
        try:
            with urllib.request.urlopen(url, timeout=8) as resp:
                data = resp.read()
            tmp = dst + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, dst)
            return {"ok": True, "id": cid, "kind": k, "source": "github"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def store_remove(self, item_id, kind="app"):
        cid = str(item_id or "").strip()
        if not cid or "/" in cid or "\\" in cid or ".." in cid:
            return {"ok": False, "error": "Invalid package id"}
        k = "theme" if str(kind).lower() == "theme" else "app"
        if k == "theme" and cid in ("cyber_amber", "obsidian_amber", self.theme_mgr.active.id):
            return {"ok": False, "error": "Cannot remove protected/active default theme"}
        rel = f"themes/{cid}.json" if k == "theme" else f"apps/{cid}.py"
        dst = os.path.join(self.storage_root, rel)
        if os.path.isfile(dst):
            os.remove(dst)
            return {"ok": True, "id": cid, "kind": k}
        return {"ok": False, "error": "Package not installed in user storage"}

    def get_ota_status(self):
        ch = str(self.cfg.get("ota_channel", "stable") or "stable").strip().lower()
        if ch not in ("stable", "beta"):
            ch = "stable"
        try:
            from scripts.pinhos_ota import LinuxOtaManager
            st = LinuxOtaManager(dry_run=True).status()
            if not st.get("installed_version") or st.get("installed_version") == "0.0.0":
                st["installed_version"] = self.manifest.get("version", "1.1.0")
            st["channel"] = ch
            return st
        except Exception as exc:
            return {"installed_version": self.manifest.get("version", "1.1.0"), "channel": ch, "error": str(exc)}

    def set_ota_channel(self, channel):
        ch = str(channel or "stable").strip().lower()
        if ch not in ("stable", "beta"):
            return {"ok": False, "error": "Channel must be 'stable' or 'beta'"}
        self.cfg.set("ota_channel", ch, save_now=True, board=self.board)
        try:
            from scripts.pinhos_ota import LinuxOtaManager
            LinuxOtaManager(dry_run=True).set_channel(ch)
        except Exception:
            pass
        return {"ok": True, "channel": ch}

    def check_ota_update(self):
        ch = str(self.cfg.get("ota_channel", "stable") or "stable").strip().lower()
        if ch not in ("stable", "beta"):
            ch = "stable"
        try:
            from scripts.pinhos_ota import LinuxOtaManager
            return LinuxOtaManager(dry_run=True).check(channel=ch)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _invoke_pinhos_ota(self, subcmd, timeout=300):
        allowed = ("apply", "rollback", "apt-check", "apt-apply", "apt-rollback")
        if subcmd not in allowed:
            return {"ok": False, "error": f"Disallowed OTA action: {subcmd!r}"}
        runner = getattr(self, "ota_runner", None)
        if runner is not None:
            return runner(subcmd)
        ota_bin = "/usr/local/bin/pinhos-ota"
        if os.path.isfile(ota_bin):
            is_root = hasattr(os, "geteuid") and os.geteuid() == 0
            argv = [ota_bin, subcmd] if is_root else ["sudo", "-n", ota_bin, subcmd]
        else:
            argv = [sys.executable, os.path.join(REPO_ROOT, "scripts", "pinhos_ota.py"), subcmd]
        try:
            cp = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
            raw_out = (cp.stdout or "").strip()
            if raw_out:
                try:
                    data = json.loads(raw_out)
                    if isinstance(data, dict):
                        return data
                except Exception:
                    pass
            err_msg = (cp.stderr or raw_out or f"pinhos-ota {subcmd} exited {cp.returncode}").strip()
            if "password is required" in err_msg.lower() or "a terminal is required" in err_msg.lower():
                err_msg = "Scoped sudoers rule /etc/sudoers.d/pinhos-ota is not installed. Run: sudo pinhos-ota " + subcmd
            return {"ok": cp.returncode == 0, "error": err_msg[-240:]}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def apply_ota_update(self):
        return self._invoke_pinhos_ota("apply", timeout=300)

    def rollback_ota_update(self):
        return self._invoke_pinhos_ota("rollback", timeout=120)

    def check_apt_security(self):
        return self._invoke_pinhos_ota("apt-check", timeout=120)

    def apply_apt_security(self, confirmed=False):
        if not confirmed:
            return {
                "ok": False,
                "error": "Explicit user confirmation required before applying Debian security updates.",
            }
        return self._invoke_pinhos_ota("apt-apply", timeout=600)

    def rollback_apt_security(self):
        return self._invoke_pinhos_ota("apt-rollback", timeout=600)

    def get_firstboot_status(self):
        """Return whether the graphical Obsidian Amber First-Boot Wizard should display."""
        from linux.fhs import FIRSTBOOT_PENDING
        user_marker = os.path.join(self.storage_root, "firstboot.pending")
        setup_done = bool(self.cfg.get("setup_complete", False))
        pending = (not setup_done) and (os.path.isfile(FIRSTBOOT_PENDING) or os.path.isfile(user_marker))
        wx_city = "Porto, Portugal"
        wx_units = "C"
        for w in self.layout.get("widgets", []):
            if w.get("type") == "weather":
                wcfg = w.get("config") or {}
                rc = str(wcfg.get("city") or "").strip()
                if rc and rc.lower() != "local":
                    wx_city = rc
                wx_units = str(wcfg.get("units") or "C").upper()
                break
        return {
            "pending": pending,
            "defaults": {
                "hostname": socket.gethostname() or "pinhos-uconsole",
                "timezone": "UTC",
                "username": "pinhos",
                "ui_mode": "modern",
                "theme": self.theme_mgr.active.id or "obsidian_amber",
                "weather_city": wx_city,
                "weather_units": wx_units,
            },
        }

    def _load_auth(self):
        """Load MODERN local auth credentials from dedicated auth.json (never stored in config.json)."""
        data = {"enabled": False, "username": "pinhos", "password_hash": ""}
        if os.path.isfile(self.auth_path):
            try:
                with open(self.auth_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    data["enabled"] = bool(loaded.get("enabled", False))
                    data["username"] = str(loaded.get("username") or "pinhos").strip() or "pinhos"
                    data["password_hash"] = str(loaded.get("password_hash") or "")
                    return data
            except Exception:
                pass
        # Migrate legacy auth fields from config.json if present
        legacy_hash = str(self.cfg.data.pop("auth_hash", "") or "")
        legacy_enabled = bool(self.cfg.data.pop("auth_enabled", False))
        legacy_user = str(self.cfg.data.pop("auth_user", "") or "pinhos").strip() or "pinhos"
        if legacy_hash:
            data = {"enabled": legacy_enabled, "username": legacy_user, "password_hash": legacy_hash}
            self._save_auth(data)
            self.cfg.save()
        return data

    def _save_auth(self, data):
        os.makedirs(os.path.dirname(self.auth_path), exist_ok=True)
        tmp = self.auth_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
        os.replace(tmp, self.auth_path)
        try:
            os.chmod(self.auth_path, 0o600)
        except Exception:
            pass

    def _hash_pinhos_password(self, password, salt_hex=None):
        salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
        dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt, 100000)
        return f"pbkdf2_sha256$100000${salt.hex()}${dk.hex()}"

    def _verify_pinhos_password(self, password, stored_hash):
        parts = str(stored_hash or "").split("$")
        if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
            return False
        try:
            iters = int(parts[1])
            salt = bytes.fromhex(parts[2])
            expected = parts[3]
            dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt, iters).hex()
            return hmac.compare_digest(dk, expected)
        except Exception:
            return False

    def get_auth_status(self):
        has_pw = bool(self._auth_data.get("password_hash"))
        enabled = bool(self._auth_data.get("enabled") and has_pw)
        return {
            "ok": True,
            "enabled": enabled,
            "has_password": has_pw,
            "locked": bool(has_pw and self.session_locked),
            "username": str(self._auth_data.get("username") or "pinhos"),
            "hostname": socket.gethostname() or "pinhos-uconsole",
        }

    def configure_auth(self, enabled, username="pinhos", password=""):
        want = bool(enabled)
        user = str(username or self._auth_data.get("username") or "pinhos").strip() or "pinhos"
        cur_hash = str(self._auth_data.get("password_hash") or "")
        pw = str(password or "")
        if pw:
            cur_hash = self._hash_pinhos_password(pw)
        if want and not cur_hash:
            return {"ok": False, "error": "Password required to enable login screen"}
        self._auth_data = {
            "enabled": want,
            "username": user,
            "password_hash": cur_hash,
        }
        self._save_auth(self._auth_data)
        if not want:
            self.session_locked = False
        return self.get_auth_status()

    def lock_session(self):
        if not self._auth_data.get("password_hash"):
            return {"ok": False, "error": "Set a login password in Settings first"}
        self.session_locked = True
        return self.get_auth_status()

    def unlock_session(self, password):
        stored = str(self._auth_data.get("password_hash") or "")
        if not stored:
            self.session_locked = False
            self._auth_fail_count = 0
            return {"ok": True, "locked": False}
        now = float(self._now_fn())
        if now < self._auth_lockout_until:
            wait_s = max(1, int(self._auth_lockout_until - now + 0.99))
            return {
                "ok": False,
                "locked": True,
                "throttled": True,
                "retry_after_s": wait_s,
                "error": f"Too many attempts — wait {wait_s}s",
            }
        if self._verify_pinhos_password(password, stored):
            self.session_locked = False
            self._auth_fail_count = 0
            self._auth_lockout_until = 0.0
            return {"ok": True, "locked": False}
        self._auth_fail_count += 1
        backoff = 0
        if self._auth_fail_count >= 7:
            backoff = 15
        elif self._auth_fail_count >= 5:
            backoff = 5
        elif self._auth_fail_count >= 3:
            backoff = 2
        if backoff > 0:
            self._auth_lockout_until = now + backoff
        return {
            "ok": False,
            "locked": True,
            "retry_after_s": backoff,
            "error": f"Incorrect password (wait {backoff}s)" if backoff > 0 else "Incorrect password",
        }

    def complete_firstboot(self, body):
        """Persist graphical First-Boot Wizard settings cleanly via FirstBootWizard."""
        from linux.firstboot.wizard import FirstBootWizard
        user_home = os.path.dirname(os.path.dirname(os.path.dirname(self.storage_root))) if self.storage_root.endswith(".local/share/pinhos") else os.path.expanduser("~")
        wiz = FirstBootWizard(user_home=user_home, dry_run=False)
        # Apply user-level config, theme, weather, and clear any pending marker
        mode = str(body.get("ui_mode") or "modern").strip().lower()
        theme = str(body.get("theme") or "obsidian_amber").strip().lower()
        city = str(body.get("weather_city") or "Porto, Portugal").strip() or "Porto, Portugal"
        units = str(body.get("weather_units") or "C").strip().upper()
        wifi_cc = str(body.get("wifi_country") or "").strip().upper()
        if len(wifi_cc) == 2 and wifi_cc.isalpha():
            self.cfg.set("wifi_country", wifi_cc, save_now=False, board=self.board)
            set_wifi_country(wifi_cc)

        self.cfg.set("ui_mode", mode, save_now=False, board=self.board)
        self.cfg.set("theme", theme, save_now=False, board=self.board)
        if bool(body.get("auth_enabled", False)) and str(body.get("password") or ""):
            self.configure_auth(True, username=body.get("username") or "pinhos", password=str(body.get("password") or ""))
        self.cfg.set("setup_complete", True, save_now=True, board=self.board)
        try:
            self.theme_mgr.apply(theme, persist=True)
        except Exception:
            pass
        wx = self.update_weather_config(city=city, units=units)

        # Also attempt system-level FHS wizard apply if writable (e.g. /etc/pinhos, Wi-Fi, hostname)
        try:
            wiz.apply_settings(
                hostname=body.get("hostname") or "pinhos-uconsole",
                timezone=body.get("timezone") or "UTC",
                username=body.get("username") or "pinhos",
                auth_enabled=bool(body.get("auth_enabled", False)),
                password=str(body.get("password") or ""),
                wifi_ssid=str(body.get("wifi_ssid") or ""),
                wifi_psk=str(body.get("wifi_psk") or ""),
                ui_mode=mode,
                theme=theme,
                weather_city=city,
                weather_units=units,
                start_service=False,
            )
        except Exception:
            pass

        from linux.fhs import FIRSTBOOT_PENDING
        user_marker = os.path.join(self.storage_root, "firstboot.pending")
        for mpath in (FIRSTBOOT_PENDING, user_marker):
            if os.path.isfile(mpath):
                try:
                    os.remove(mpath)
                except OSError:
                    pass
        return {"ok": True, "ui_mode": mode.upper(), "theme": theme, "weather": wx}

    def apply_quick_controls(self, payload):
        if not isinstance(payload, dict):
            return dict(self.quick_state)
        if "wifi" in payload:
            self.quick_state["wifi"] = bool(payload["wifi"])
        if "ble" in payload:
            ble_en = bool(payload["ble"])
            self.quick_state["ble"] = ble_en
            bt_power(ble_en)
            self._bt_cache["enabled"] = ble_en
        if "muted" in payload:
            muted = bool(payload["muted"])
            self.quick_state["muted"] = muted
            set_audio_mute(muted)
            self.cfg.set("sound", not muted, save_now=True, board=self.board)
            if isinstance(self.board.config, dict):
                self.board.config["sound"] = not muted
        if "volume" in payload:
            vol = max(0, min(100, int(payload["volume"])))
            self.quick_state["volume"] = vol
            set_audio_volume(vol)
            if vol > 0 and self.quick_state.get("muted"):
                self.quick_state["muted"] = False
                set_audio_mute(False)
            self.cfg.set("audio_volume", vol, save_now=True, board=self.board)
        if "brightness" in payload:
            bl = max(5, min(100, int(payload["brightness"])))
            self.quick_state["brightness"] = bl
            self.last_ui_bl_ts = time.monotonic()
            self.board.set_backlight(bl)
            self.cfg.set("lcd_brightness", bl, save_now=True, board=self.board)
        if "wallpaper" in payload:
            wp = str(payload["wallpaper"]).strip().lower()
            if wp in VALID_WALLPAPERS:
                self.layout["wallpaper"] = wp
                self.layout = save_widget_layout(self.layout_path, self.layout)
        return dict(self.quick_state)

    def list_files(self, rel_path=""):
        clean = str(rel_path or "").replace("\\", "/").lstrip("/")
        if ".." in clean.split("/"):
            return {"error": "Invalid path", "entries": []}
        root_abs = os.path.realpath(self.storage_root)
        target = os.path.realpath(os.path.join(root_abs, clean))
        if not (target == root_abs or target.startswith(root_abs + os.sep)):
            return {"error": "Access denied", "entries": []}
        if not os.path.isdir(target):
            return {"error": "Not a directory", "entries": []}
        entries = []
        for name in sorted(os.listdir(target)):
            fp = os.path.join(target, name)
            try:
                st = os.stat(fp)
                entries.append({
                    "name": name,
                    "is_dir": os.path.isdir(fp),
                    "size": st.st_size,
                    "path": (clean + "/" + name).lstrip("/"),
                })
            except Exception:
                pass
        return {"path": clean, "entries": entries}

    def run_terminal_cmd(self, cmd):
        c = str(cmd or "").strip()
        if not c:
            return {"ok": True, "output": "", "code": 0}
        try:
            proc = subprocess.run(
                ["bash", "-lc", c],
                cwd=self.storage_root,
                capture_output=True,
                text=True,
                timeout=8,
            )
            out = (proc.stdout or "") + (proc.stderr or "")
            return {"ok": proc.returncode == 0, "output": out[:8192], "code": proc.returncode}
        except Exception as exc:
            return {"ok": False, "output": str(exc), "code": -1}

    def _load_app_usage(self):
        if os.path.isfile(self.usage_path):
            try:
                with open(self.usage_path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    return d
            except Exception:
                pass
        return {}

    def record_app_usage(self, app_id):
        aid = str(app_id or "").strip()[:64]
        if not aid:
            return
        cur = self._app_usage.get(aid) if isinstance(self._app_usage.get(aid), dict) else {}
        self._app_usage[aid] = {
            "last_used": int(time.time()),
            "launches": int(cur.get("launches", 0)) + 1,
        }
        try:
            tmp = self.usage_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._app_usage, f, indent=2)
            os.replace(tmp, self.usage_path)
        except Exception:
            pass

    def get_app_details(self, app_id, source="", pkg="", path=""):
        aid = str(app_id or "").strip()
        src = str(source or "").strip().lower()
        p = str(pkg or "").strip()
        fp = str(path or "").strip()
        version = self.manifest.get("version", "1.1.0")
        name = aid
        desc = ""
        exec_cmd = ""
        if src == "debian" or aid.startswith("deb_"):
            src = "debian"
            da = next((a for a in discover_native_desktop_apps() if a["id"] == aid or a["desktop_id"] == aid), None)
            if da:
                name = da.get("name") or name
                desc = da.get("desc") or ""
                p = p or da.get("pkg") or da.get("desktop_id") or ""
                fp = fp or da.get("path") or ""
                exec_cmd = da.get("exec") or ""
            p = resolve_debian_pkg_for_desktop(fp, fallback_pkg=p)
        else:
            sa = next((a for a in _discover_apps(REPO_ROOT, self.storage_root) if a.get("id") == aid), None)
            if sa:
                src = "store"
                name = sa.get("name") or name
                version = sa.get("version") or version
                desc = sa.get("description") or ""
                fp = fp or sa.get("path") or ""
            elif not src:
                src = "builtin"
        disk = get_app_disk_and_pkg_info(aid, source=src, pkg=p, path=fp)
        usage = self._app_usage.get(aid) or {}
        return {
            "ok": True,
            "id": aid,
            "name": name,
            "source": src,
            "pkg": p,
            "path": fp,
            "exec": exec_cmd,
            "desc": desc,
            "version": disk.get("version") or version,
            "section": disk.get("section") or src.title(),
            "disk_bytes": int(disk.get("disk_bytes", 0)),
            "data_bytes": int(disk.get("data_bytes", 0)),
            "removable": bool(disk.get("removable", False)),
            "last_used": usage.get("last_used"),
            "launches": int(usage.get("launches", 0)),
        }

    def launch_native(self, target, app_id=None, dry_run=False, mobile=True, as_root=False, sudo_password=""):
        ok, res = validate_launch_request(target, app_id=app_id, storage_root=self.storage_root, mobile=mobile)
        if not ok:
            return {"ok": False, "error": res}
        if dry_run:
            return {"ok": True, "argv": res, "launched": False}
        env = dict(os.environ)
        env.setdefault("QT_QPA_PLATFORM", "wayland;xcb")
        env.setdefault("GDK_BACKEND", "wayland,x11")
        env.setdefault("SDL_VIDEODRIVER", "wayland,x11")
        launch_argv = list(res)
        stdin_pw = None
        if as_root and not (hasattr(os, "geteuid") and os.geteuid() == 0):
            pw = str(sudo_password or "")
            v_argv = ["sudo", "-S", "-p", "", "-v"] if pw else ["sudo", "-n", "-v"]
            try:
                vp = subprocess.run(v_argv, input=(pw + "\n") if pw else None, capture_output=True, text=True, timeout=5)
                rc_v = vp.returncode
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            if rc_v != 0:
                msg = "Incorrect sudo password — try again" if pw else "Administrator (sudo) password required"
                return {"ok": False, "needs_sudo": True, "error": msg}
            preserve = "--preserve-env=WAYLAND_DISPLAY,XDG_RUNTIME_DIR,DISPLAY,QT_QPA_PLATFORM,GDK_BACKEND,SDL_VIDEODRIVER"
            if pw:
                launch_argv = ["sudo", "-S", "-p", "", preserve] + launch_argv
                stdin_pw = pw + "\n"
            else:
                launch_argv = ["sudo", "-n", preserve] + launch_argv
        try:
            proc = subprocess.Popen(
                launch_argv,
                cwd=self.storage_root,
                env=env,
                stdin=subprocess.PIPE if stdin_pw else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            if stdin_pw and proc.stdin is not None:
                try:
                    proc.stdin.write(stdin_pw.encode("utf-8"))
                    proc.stdin.flush()
                    proc.stdin.close()
                except Exception:
                    pass
            self.record_app_usage(app_id or target)
            return {"ok": True, "argv": launch_argv, "pid": proc.pid, "launched": True, "as_root": bool(as_root)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def switch_mode(self, target_mode, trigger_transition=False):
        m = str(target_mode or "gui").strip().lower()
        allowed = [x.lower() for x in self.board.supported_ui_modes()]
        if m not in allowed:
            return {"ok": False, "error": "Unsupported mode: " + m, "allowed": allowed}
        self.cfg.set("ui_mode", m, save_now=True, board=self.board)
        triggered = False
        if trigger_transition and m != "modern":
            triggered = bool(self.board.request_ui_mode_transition(m))
        return {"ok": True, "ui_mode": m.upper(), "transition_triggered": triggered}


def make_handler(state):
    class ModernHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass  # Quiet console logs

        def _send_json(self, code, payload):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self):
            clen = int(self.headers.get("Content-Length", "0") or 0)
            if clen <= 0 or clen > 65536:
                return {}
            try:
                return json.loads(self.rfile.read(clen).decode("utf-8", "ignore"))
            except Exception:
                return {}

        def _verify_token(self):
            """Require valid X-PinhOS-Token header on all mutating /api/* endpoints."""
            supplied = self.headers.get("X-PinhOS-Token")
            if not supplied:
                self._send_json(401, {"ok": False, "error": "Missing X-PinhOS-Token"})
                return False
            if not hmac.compare_digest(str(supplied), state.session_token):
                self._send_json(403, {"ok": False, "error": "Invalid X-PinhOS-Token"})
                return False
            return True

        def do_GET(self):
            parsed = urlparse(self.path)
            route = parsed.path
            qs = parse_qs(parsed.query)

            if route in ("/", "/index.html"):
                html_path = os.path.join(SHELL_DIR, "index.html")
                with open(html_path, "rb") as f:
                    body = f.read()
                # In --dev mode (standalone browser testing), inject token; in production WebKitGTK
                # host.py injects window.__PINHOS_TOKEN__ strictly via UserContentManager.
                if state.dev_mode:
                    inj = f"<script>window.__PINHOS_TOKEN__={json.dumps(state.session_token)};</script></head>".encode("utf-8")
                    body = body.replace(b"</head>", inj, 1)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if route == "/api/telemetry":
                self._send_json(200, state.get_telemetry())
                return

            if route == "/api/config":
                safe_cfg = {k: v for k, v in state.cfg.data.items() if "hash" not in k.lower() and "password" not in k.lower()}
                self._send_json(200, {"config": safe_cfg, "supported_ui_modes": list(state.board.supported_ui_modes())})
                return

            if route == "/api/notes":
                self._send_json(200, {"lines": load_notes(path=state.notes_path), "path": state.notes_path})
                return

            if route == "/api/apps":
                self._send_json(200, {
                    "apps": _discover_apps(REPO_ROOT, state.storage_root),
                    "desktop_apps": discover_native_desktop_apps(),
                })
                return

            if route == "/api/bluetooth/devices":
                self._send_json(200, bt_list_devices())
                return

            if route == "/api/apt/search":
                q = (qs.get("q") or [""])[0]
                self._send_json(200, apt_search_packages(q))
                return

            if route == "/api/apt/progress":
                self._send_json(200, state.apt_jobs.status())
                return

            if route == "/api/app-details":
                aid = (qs.get("id") or [""])[0]
                src = (qs.get("source") or [""])[0]
                pkg = (qs.get("pkg") or [""])[0]
                self._send_json(200, state.get_app_details(aid, source=src, pkg=pkg))
                return

            if route == "/api/logs":
                n = int((qs.get("lines") or ["120"])[0] or 120)
                res = read_recent_logs(storage_root=state.storage_root, lines=n)
                res["watchdog"] = state.watchdog.status() if state.watchdog is not None else {"healthy": True, "soft_recoveries": 0, "hard_recoveries": 0}
                self._send_json(200, res)
                return

            if route == "/api/themes":
                themes = []
                for tid in state.theme_mgr.list_themes():
                    t = state.theme_mgr.themes.get(tid) if hasattr(state.theme_mgr, "themes") else None
                    accent = "#F59E0B"
                    tname = tid.replace("_", " ").title()
                    if t and isinstance(getattr(t, "raw", None), dict):
                        accent = t.raw.get("colors", {}).get("accent", accent)
                        tname = t.raw.get("name") or tname
                    else:
                        for base in (os.path.join(state.storage_root, "themes"), os.path.join(REPO_ROOT, "themes")):
                            tp = os.path.join(base, f"{tid}.json")
                            if os.path.isfile(tp):
                                try:
                                    with open(tp, "r", encoding="utf-8") as tf:
                                        tdata = json.load(tf)
                                    accent = tdata.get("colors", {}).get("accent", accent)
                                    tname = tdata.get("name") or tname
                                except Exception:
                                    pass
                                break
                    themes.append({"id": tid, "name": tname, "accent": accent, "active": tid == state.theme_mgr.active.id})
                self._send_json(200, {"themes": themes, "active": state.theme_mgr.active.id})
                return

            if route == "/api/files":
                rel = qs.get("path", [""])[0]
                self._send_json(200, state.list_files(rel))
                return

            if route == "/api/layout":
                self._send_json(200, {
                    "layout": state.get_layout(),
                    "widget_types": list(VALID_WIDGET_TYPES),
                    "wallpapers": list(VALID_WALLPAPERS),
                })
                return

            if route == "/api/commands":
                q = qs.get("q", [""])[0]
                self._send_json(200, {"query": q, "items": state.search_commands(q)})
                return

            if route == "/api/weather":
                self._send_json(200, state.get_weather(force=(qs.get("refresh", ["0"])[0] == "1")))
                return

            if route == "/api/store":
                self._send_json(200, state.get_store_catalog())
                return

            if route == "/api/network/status":
                self._send_json(200, state.get_network_status())
                return

            if route == "/api/ssh/status":
                self._send_json(200, state.get_ssh_status())
                return

            if route == "/api/serial/ports":
                self._send_json(200, state.serial_mgr.status())
                return

            if route == "/api/serial/read":
                self._send_json(200, state.serial_mgr.read())
                return

            if route == "/api/ota/status":
                self._send_json(200, state.get_ota_status())
                return

            if route == "/api/firstboot":
                self._send_json(200, state.get_firstboot_status())
                return

            if route == "/api/auth/status":
                self._send_json(200, state.get_auth_status())
                return

            if route == "/api/displays":
                self._send_json(200, list_displays())
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self):
            route = urlparse(self.path).path
            if route.startswith("/api/") and not self._verify_token():
                return
            body = self._read_json_body()

            if route == "/api/notes":
                lines = body.get("lines")
                if isinstance(lines, str):
                    lines = lines.splitlines()
                if not isinstance(lines, list):
                    self._send_json(400, {"ok": False, "error": "lines required"})
                    return
                ok = save_notes(lines, path=state.notes_path)
                self._send_json(200, {"ok": ok, "lines": load_notes(path=state.notes_path)})
                return

            if route == "/api/config":
                updates = body.get("config") if isinstance(body.get("config"), dict) else body
                for k, v in updates.items():
                    if k in state.cfg.defaults:
                        state.cfg.set(k, v, save_now=False, board=state.board)
                state.cfg.save()
                if "lcd_brightness" in updates:
                    state.board.set_backlight(updates["lcd_brightness"])
                self._send_json(200, {"ok": True, "config": dict(state.cfg.data)})
                return

            if route == "/api/theme":
                tid = str(body.get("id", "")).strip()
                if tid:
                    state.theme_mgr.apply(tid, persist=True)
                self._send_json(200, {"ok": True, "active": state.theme_mgr.active.id, "name": state.theme_mgr.active.name})
                return

            if route == "/api/mode":
                target = body.get("mode", "gui")
                trigger = bool(body.get("trigger", False))
                res = state.switch_mode(target, trigger_transition=trigger)
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/terminal":
                res = state.run_terminal_cmd(body.get("cmd", ""))
                self._send_json(200, res)
                return

            if route == "/api/layout":
                if body.get("reset"):
                    clean = state.reset_layout()
                else:
                    raw_l = body.get("layout") if isinstance(body.get("layout"), dict) else body
                    clean = state.update_layout(raw_l)
                self._send_json(200, {"ok": True, "layout": clean})
                return

            if route == "/api/quick-controls":
                qc = state.apply_quick_controls(body)
                self._send_json(200, {"ok": True, "quick_controls": qc, "wallpaper": state.layout.get("wallpaper")})
                return

            if route == "/api/launch":
                sc_now = state.layout.get("system_card") or {}
                default_mob = bool(sc_now.get("browser_mobile_default", True))
                mob = bool(body.get("mobile")) if "mobile" in body else default_mob
                res = state.launch_native(
                    body.get("target"),
                    app_id=body.get("app_id"),
                    dry_run=bool(body.get("dry_run", False)),
                    mobile=mob,
                    as_root=bool(body.get("as_root", False)),
                    sudo_password=body.get("sudo_password", ""),
                )
                code = 200 if res.get("ok") else (401 if res.get("needs_sudo") else 403)
                self._send_json(code, res)
                return

            if route == "/api/weather":
                res = state.update_weather_config(
                    city=body.get("city"),
                    units=body.get("units"),
                    lat=body.get("lat"),
                    lon=body.get("lon"),
                )
                self._send_json(200, {"ok": True, "weather": res})
                return

            if route == "/api/store/install":
                res = state.store_install(body.get("id"), kind=body.get("kind", "app"))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/store/remove":
                res = state.store_remove(body.get("id"), kind=body.get("kind", "app"))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/ota/channel":
                res = state.set_ota_channel(body.get("channel", "stable"))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/ota/check":
                res = state.check_ota_update()
                self._send_json(200 if res.get("ok") else 502, res)
                return

            if route == "/api/ota/apply":
                res = state.apply_ota_update()
                self._send_json(200 if res.get("ok") else 500, res)
                return

            if route == "/api/ota/rollback":
                res = state.rollback_ota_update()
                self._send_json(200 if res.get("ok") else 500, res)
                return

            if route == "/api/ota/apt/check":
                res = state.check_apt_security()
                self._send_json(200 if res.get("ok") else 502, res)
                return

            if route == "/api/ota/apt/apply":
                if not bool(body.get("confirmed")):
                    self._send_json(400, state.apply_apt_security(confirmed=False))
                    return
                res = state.apply_apt_security(confirmed=True)
                self._send_json(200 if res.get("ok") else 500, res)
                return

            if route == "/api/ota/apt/rollback":
                res = state.rollback_apt_security()
                self._send_json(200 if res.get("ok") else 500, res)
                return

            if route == "/api/system-card":
                sc = state.update_system_card(body)
                self._send_json(200, {"ok": True, "system_card": sc})
                return

            if route == "/api/network/scan":
                res = wifi_scan()
                self._send_json(200, res)
                return

            if route == "/api/network/connect":
                res = wifi_connect(body.get("ssid"), body.get("password", ""))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/network/disconnect":
                res = wifi_disconnect()
                self._send_json(200, res)
                return

            if route == "/api/network/forget":
                res = wifi_forget(body.get("ssid"))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/network/country":
                cc = str(body.get("country") or "").strip().upper()
                res = set_wifi_country(cc)
                if res.get("ok"):
                    state.cfg.set("wifi_country", cc, save_now=True, board=state.board)
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/bluetooth/power":
                en = bool(body.get("enable"))
                res = bt_power(en)
                state.quick_state["ble"] = en
                state._bt_cache["enabled"] = en
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/bluetooth/scan":
                res = bt_scan(duration_s=int(body.get("duration_s", 5) or 5))
                if res.get("ok"):
                    state.quick_state["ble"] = bool(res.get("enabled", True))
                    state._bt_cache["enabled"] = state.quick_state["ble"]
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/bluetooth/action":
                res = bt_device_action(body.get("mac"), body.get("action"))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/apt/install":
                res = state.apt_jobs.start("install", body.get("pkg"), sudo_password=body.get("sudo_password", ""))
                code = 200 if res.get("ok") else (401 if res.get("needs_sudo") else 400)
                self._send_json(code, res)
                return

            if route == "/api/apt/remove":
                res = state.apt_jobs.start("remove", body.get("pkg"), sudo_password=body.get("sudo_password", ""), desktop_path=body.get("path", ""))
                code = 200 if res.get("ok") else (401 if res.get("needs_sudo") else 400)
                self._send_json(code, res)
                return

            if route == "/api/app-usage":
                state.record_app_usage(body.get("id"))
                self._send_json(200, {"ok": True})
                return

            if route == "/api/heartbeat":
                if state.watchdog is not None:
                    state.watchdog.beat()
                self._send_json(200, {"ok": True})
                return

            if route == "/api/logs/client":
                log_event(
                    body.get("component") or "ui",
                    body.get("message") or "",
                    level=body.get("level") or "ERROR",
                    storage_root=state.storage_root,
                )
                self._send_json(200, {"ok": True})
                return

            if route == "/api/system/reset-kbd":
                res = reset_uconsole_kbd_usb(storage_root=state.storage_root)
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/ssh/toggle":
                res = ssh_toggle(bool(body.get("enable")))
                self._send_json(200, res)
                return

            if route == "/api/ssh/boot":
                res = ssh_set_boot(bool(body.get("enable")))
                self._send_json(200, res)
                return

            if route == "/api/ssh/password-auth":
                res = ssh_set_password_auth(bool(body.get("enable")))
                self._send_json(200 if res.get("ok") else 403, res)
                return

            if route == "/api/open-url":
                sc_now = state.layout.get("system_card") or {}
                default_mob = bool(sc_now.get("browser_mobile_default", True))
                mob = bool(body.get("mobile")) if "mobile" in body else default_mob
                app_mode = bool(body.get("app_mode", False))
                prevent_sleep = bool(body.get("prevent_sleep", app_mode))
                res = open_url_safe(body.get("url"), mobile=mob, app_mode=app_mode)
                proc = res.pop("_proc", None)
                if res.get("ok") and prevent_sleep and proc is not None:
                    state.register_sleep_inhibitor(proc)
                res["prevent_sleep"] = bool(prevent_sleep)
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/displays":
                res = configure_displays(
                    mode=body.get("mode", "extend_right"),
                    primary=body.get("primary", "DSI-2"),
                    secondary=body.get("secondary", ""),
                    scale=body.get("scale", 1.0),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/serial/boot":
                sc = state.update_system_card({
                    "com_auto_boot": bool(body.get("auto_boot")),
                    "com_boot_port": str(body.get("port") or ""),
                    "com_boot_baud": int(body.get("baud") or 115200),
                    "com_boot_framing": str(body.get("framing") or "8N1"),
                })
                self._send_json(200, {"ok": True, "system_card": sc})
                return

            if route == "/api/system/sleep":
                if "keep_awake" in body:
                    state.manual_keep_awake = bool(body.get("keep_awake"))
                    self._send_json(200, {"ok": True, "keep_awake": state.manual_keep_awake, "sleep_inhibited": state.is_sleep_inhibited()})
                    return
                if "dimmed" in body:
                    res = state.set_screen_dim(bool(body.get("dimmed")))
                    self._send_json(200, res)
                    return
                res = state.set_screen_sleep(bool(body.get("asleep", True)), force=bool(body.get("force", False)))
                self._send_json(200, res)
                return

            if route == "/api/power/dialog":
                res = state.set_power_dialog(bool(body.get("open", False)))
                self._send_json(200, res)
                return

            if route == "/api/power/mode":
                res = state.set_power_mode(body.get("mode", "balanced"))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/power/event":
                ev = str(body.get("event") or "").strip().lower()
                if ev == "down":
                    act = state.power_btn.handle_key_down()
                elif ev == "up":
                    act = state.power_btn.handle_key_up()
                elif ev == "short":
                    state.set_screen_sleep(not state.screen_asleep)
                    act = "short_press"
                elif ev == "long":
                    state.set_power_dialog(True)
                    act = "long_press"
                else:
                    self._send_json(400, {"ok": False, "error": "Invalid power event"})
                    return
                self._send_json(200, {
                    "ok": True,
                    "action": act,
                    "screen_asleep": state.screen_asleep,
                    "power_dialog_open": state.power_dialog_open,
                })
                return

            if route == "/api/ssh/keys":
                op = str(body.get("action") or "add").strip().lower()
                if op == "remove":
                    res = remove_ssh_key(body.get("index"))
                else:
                    res = add_ssh_key(body.get("key"))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/serial/open":
                res = state.serial_mgr.open(body.get("port"), body.get("baud", 115200), body.get("framing", "8N1"))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/serial/send":
                res = state.serial_mgr.send(body.get("data", ""), append_crlf=bool(body.get("crlf", True)))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/serial/close":
                self._send_json(200, state.serial_mgr.close())
                return

            if route == "/api/system/power":
                res = state.handle_power_action(body.get("action"), confirmed=bool(body.get("confirmed", False)))
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/screenshot":
                res = state.take_screenshot()
                self._send_json(200 if res.get("ok") else 500, res)
                return

            if route == "/api/firstboot":
                res = state.complete_firstboot(body)
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/auth/unlock":
                res = state.unlock_session(body.get("password", ""))
                code = 200 if res.get("ok") else (429 if res.get("throttled") else 401)
                self._send_json(code, res)
                return

            if route == "/api/auth/lock":
                res = state.lock_session()
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if route == "/api/auth/config":
                res = state.configure_auth(
                    enabled=bool(body.get("enabled", False)),
                    username=body.get("username") or "pinhos",
                    password=body.get("password") or "",
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return

            self._send_json(404, {"error": "Not found"})

    return ModernHandler


def create_server(host="127.0.0.1", port=8765, state=None, dev_mode=False):
    # Strictly bind localhost only (127.0.0.1) so LAN devices cannot access local IPC
    safe_host = "127.0.0.1" if str(host or "").strip() in ("", "0.0.0.0", "::", "localhost", "127.0.0.1") else "127.0.0.1"
    st = state or ModernShellState(dev_mode=dev_mode)
    return ThreadingHTTPServer((safe_host, int(port)), make_handler(st)), st


def main():
    host = os.environ.get("PINHOS_MODERN_HOST", "127.0.0.1")
    port = int(os.environ.get("PINHOS_MODERN_PORT", "8765"))
    srv, st = create_server(host=host, port=port)
    print(f"[PinhOS MODERN] Listening on http://{host}:{port} (root={st.storage_root})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        st.board.deinit()


if __name__ == "__main__":
    main()
