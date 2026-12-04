#!/usr/bin/env python3
"""
PinhOS First-Boot Installation Wizard (linux/firstboot/wizard.py)
Strictly isolated under linux/firstboot/ (zero RP2350 / ESP32-S3 firmware footprint).

Runs automatically on first boot when /var/lib/pinhos/state/firstboot.pending exists
(or on demand via `/usr/local/bin/pinhos-firstboot --reconfigure`).
Walks through:
  1. Hostname, optional PinhOS local login auth (auth.enabled + PBKDF2-SHA256 hash), & timezone
  2. Wi-Fi setup (nmcli / wpa_cli when available) & connectivity check
  3. Default UI mode (MODERN / GUI / TUI) & starter theme (Obsidian Amber default)
Writes config atomically, removes firstboot.pending, logs to /var/log/pinhos/firstboot.log,
and starts the configured PinhOS systemd service cleanly.
"""

import argparse
import getpass
import hashlib
import hmac
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from linux.fhs import FHSPaths

VALID_MODES = ("modern", "gui", "tui")
STARTER_THEMES = (
    "obsidian_amber",
    "cyber_amber",
    "phosphor_green",
    "arctic_daylight",
    "synthwave_pulse",
)


def hash_password(password, salt_hex=None):
    """Hash a local PinhOS password using PBKDF2-HMAC-SHA256 (stdlib, zero deps)."""
    salt = salt_hex or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), bytes.fromhex(salt), 120000)
    return f"pbkdf2_sha256$120000${salt}${dk.hex()}"


def verify_password(password, stored_hash):
    """Verify a plaintext password against a hash_password() string in constant time."""
    try:
        alg, iters_s, salt_hex, expected_hex = str(stored_hash).split("$", 3)
        if alg != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), bytes.fromhex(salt_hex), int(iters_s))
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def _atomic_write_json(path, data):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
        f.flush()
    os.replace(tmp, path)


def _log_line(log_path, message):
    try:
        parent = os.path.dirname(log_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {message}\n")
    except Exception:
        pass


def check_connectivity(host="1.1.1.1", port=53, timeout=2.0):
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def configure_wifi_linux(ssid, psk, dry_run=False):
    """Connect Wi-Fi using nmcli or wpa_cli when available on Linux."""
    s = str(ssid or "").strip()
    if not s:
        return True, "Skipped Wi-Fi setup"
    if dry_run:
        return True, f"DRY-RUN: would connect Wi-Fi SSID '{s}'"
    nmcli = shutil.which("nmcli")
    if nmcli:
        cmd = [nmcli, "dev", "wifi", "connect", s]
        if psk:
            cmd.extend(["password", str(psk)])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
            if proc.returncode == 0:
                return True, f"Connected to '{s}' via NetworkManager"
            return False, (proc.stderr or proc.stdout or "nmcli failed").strip()
        except Exception as exc:
            return False, str(exc)
    return False, "nmcli not available (configure Wi-Fi manually via nmtui/wpa_supplicant)"


def apply_system_hostname_and_tz(hostname, timezone, dry_run=False):
    """Apply hostname and timezone on Linux via hostnamectl/timedatectl when permitted."""
    if dry_run:
        return
    h = str(hostname or "").strip()
    tz = str(timezone or "").strip()
    if h and shutil.which("hostnamectl"):
        try:
            subprocess.run(["hostnamectl", "set-hostname", h], capture_output=True, timeout=5)
        except Exception:
            pass
    if tz and shutil.which("timedatectl"):
        try:
            subprocess.run(["timedatectl", "set-timezone", tz], capture_output=True, timeout=5)
        except Exception:
            pass


def start_target_service(ui_mode, dry_run=False):
    """Enable and start the chosen PinhOS systemd service (MODERN vs GUI/TUI)."""
    svc = "pinhos-uconsole-modern.service" if str(ui_mode).lower() == "modern" else "pinhos-uconsole.service"
    if dry_run or not shutil.which("systemctl"):
        return False, svc
    try:
        subprocess.run(["systemctl", "enable", svc], capture_output=True, timeout=10)
        subprocess.run(["systemctl", "start", svc], capture_output=True, timeout=10)
        return True, svc
    except Exception:
        return False, svc


class FirstBootWizard:
    """FHS-compliant PinhOS First-Boot Installation Wizard."""

    def __init__(self, root_prefix="", user_home=None, dry_run=False):
        self.fhs = FHSPaths(root_prefix=root_prefix)
        self.dry_run = bool(dry_run)
        if user_home:
            self.user_home = os.path.abspath(user_home)
        elif root_prefix:
            self.user_home = os.path.join(os.path.abspath(root_prefix), "home", "pinhos")
        else:
            self.user_home = os.path.expanduser("~")

    def is_pending(self):
        return os.path.isfile(self.fhs.firstboot_pending)

    def apply_settings(
        self,
        hostname="pinhos-uconsole",
        timezone="UTC",
        username="pinhos",
        auth_enabled=False,
        password="",
        wifi_ssid="",
        wifi_psk="",
        ui_mode="modern",
        theme="obsidian_amber",
        weather_city="Local",
        weather_units="C",
        start_service=True,
    ):
        """
        Atomically persist first-boot configuration to /etc/pinhos/pinhos.conf and
        user ~/.local/share/pinhos/config.json, clear firstboot.pending, and log outcome.
        """
        self.fhs.ensure_dirs()
        mode = str(ui_mode or "modern").strip().lower()
        if mode not in VALID_MODES:
            mode = "modern"
        th = str(theme or "obsidian_amber").strip().lower()
        if th not in STARTER_THEMES:
            th = "obsidian_amber"

        pw_hash = hash_password(password) if (auth_enabled and password) else ""

        sys_conf = {
            "board": "uconsole",
            "hostname": str(hostname or "pinhos-uconsole").strip(),
            "timezone": str(timezone or "UTC").strip(),
            "default_ui_mode": mode,
            "default_theme": th,
            "display_scale": 2,
            "weather": {
                "city": str(weather_city or "Local").strip() or "Local",
                "units": "F" if str(weather_units or "C").strip().upper() == "F" else "C",
            },
            "auth": {
                "enabled": bool(auth_enabled and bool(pw_hash)),
                "username": str(username or "pinhos").strip(),
                "password_hash": pw_hash,
            },
            "setup_complete": True,
        }
        etc_conf_path = os.path.join(self.fhs.etc_dir, "pinhos.conf")
        _atomic_write_json(etc_conf_path, sys_conf)

        # Sync user-level config.json under /home/<user>/.local/share/pinhos/config.json
        user_pinhos_dir = os.path.join(self.user_home, ".local", "share", "pinhos")
        user_cfg_path = os.path.join(user_pinhos_dir, "config.json")
        user_cfg = {}
        if os.path.isfile(user_cfg_path):
            try:
                with open(user_cfg_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    user_cfg = loaded
            except Exception:
                pass
        user_cfg.update({
            "board": "uconsole",
            "ui_mode": mode,
            "theme": th,
            "setup_complete": True,
        })
        _atomic_write_json(user_cfg_path, user_cfg)

        # Persist weather city/units into user modern_layout.json so Open-Meteo widget picks it up
        try:
            from linux.modern_shell.layout import load_widget_layout, save_widget_layout
            lay_path = os.path.join(user_pinhos_dir, "modern_layout.json")
            lay = load_widget_layout(lay_path)
            for w in lay.get("widgets", []):
                if w.get("type") == "weather":
                    w.setdefault("config", {})["city"] = sys_conf["weather"]["city"]
                    w["config"]["units"] = sys_conf["weather"]["units"]
            save_widget_layout(lay_path, lay)
        except Exception:
            pass

        apply_system_hostname_and_tz(sys_conf["hostname"], sys_conf["timezone"], dry_run=self.dry_run)
        wifi_ok, wifi_msg = configure_wifi_linux(wifi_ssid, wifi_psk, dry_run=self.dry_run)

        # Remove firstboot.pending marker atomically
        marker_removed = False
        if os.path.isfile(self.fhs.firstboot_pending):
            try:
                os.remove(self.fhs.firstboot_pending)
                marker_removed = True
            except OSError:
                pass

        svc_started, svc_name = (False, "")
        if start_service:
            svc_started, svc_name = start_target_service(mode, dry_run=self.dry_run)

        _log_line(
            self.fhs.firstboot_log,
            f"COMPLETE hostname={sys_conf['hostname']} tz={sys_conf['timezone']} "
            f"mode={mode} theme={th} auth={sys_conf['auth']['enabled']} "
            f"wifi_ok={wifi_ok} marker_removed={marker_removed} svc={svc_name}",
        )
        return {
            "ok": True,
            "etc_conf": etc_conf_path,
            "user_cfg": user_cfg_path,
            "ui_mode": mode,
            "theme": th,
            "auth_enabled": sys_conf["auth"]["enabled"],
            "wifi_ok": wifi_ok,
            "wifi_msg": wifi_msg,
            "marker_removed": marker_removed,
            "service": svc_name,
            "service_started": svc_started,
        }

    def run_interactive_tty(self):
        """Obsidian Amber styled keyboard-first TTY installation wizard (uConsole console & SSH)."""
        amber = "\033[38;5;214m"
        reset = "\033[0m"
        print(f"\n{amber}==================================================")
        print("   PinhOS uConsole CM5 — First-Boot Setup Wizard")
        print(f"   Theme: Obsidian Amber  |  Free & Open Source")
        print(f"=================================================={reset}\n")

        hostname = input("1/4 Hostname [pinhos-uconsole]: ").strip() or "pinhos-uconsole"
        timezone = input("    Timezone [UTC]: ").strip() or "UTC"
        auth_ans = input("    Enable PinhOS local login prompt? (y/N): ").strip().lower()
        auth_enabled = auth_ans in ("y", "yes")
        username = "pinhos"
        password = ""
        if auth_enabled:
            username = input("    Login username [pinhos]: ").strip() or "pinhos"
            password = getpass.getpass("    Login password: ")

        print("\n2/4 Network / Wi-Fi Setup (leave SSID blank to skip)")
        wifi_ssid = input("    Wi-Fi SSID: ").strip()
        wifi_psk = getpass.getpass("    Wi-Fi Password: ") if wifi_ssid else ""

        print("\n3/4 Weather Location (Free Open-Meteo, no API key)")
        weather_city = input("    City name [Local]: ").strip() or "Local"
        weather_units = (input("    Units (C/F) [C]: ").strip().upper() or "C")[:1]

        print("\n4/4 Default UI Mode & Starter Theme")
        print("    UI Modes: modern (labwc + WebKitGTK), gui (classic /dev/fb0), tui (terminal)")
        ui_mode = input("    Default UI Mode [modern]: ").strip().lower() or "modern"
        print("    Themes: " + ", ".join(STARTER_THEMES))
        theme = input("    Starter Theme [obsidian_amber]: ").strip().lower() or "obsidian_amber"

        res = self.apply_settings(
            hostname=hostname,
            timezone=timezone,
            username=username,
            auth_enabled=auth_enabled,
            password=password,
            wifi_ssid=wifi_ssid,
            wifi_psk=wifi_psk,
            ui_mode=ui_mode,
            theme=theme,
            weather_city=weather_city,
            weather_units=weather_units,
            start_service=True,
        )
        print(f"\n[OK] Setup complete! Mode={res['ui_mode'].upper()} Theme={res['theme']}")
        if res["wifi_msg"]:
            print(f"     Network: {res['wifi_msg']}")
        print(f"     Config saved to {res['etc_conf']} and {res['user_cfg']}")
        return res


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="PinhOS uConsole CM5 First-Boot Installation Wizard")
    p.add_argument("--reconfigure", action="store_true", help="Run wizard even if firstboot.pending is absent")
    p.add_argument("--non-interactive", action="store_true", help="Apply defaults/CLI flags without prompting")
    p.add_argument("--dry-run", action="store_true", help="Do not invoke hostnamectl/nmcli/systemctl")
    p.add_argument("--root-prefix", default="", help="Optional FHS root prefix (for testing)")
    p.add_argument("--hostname", default="pinhos-uconsole")
    p.add_argument("--timezone", default="UTC")
    p.add_argument("--ui-mode", default="modern")
    p.add_argument("--theme", default="obsidian_amber")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    wiz = FirstBootWizard(root_prefix=args.root_prefix, dry_run=args.dry_run)
    if (not args.reconfigure) and (not wiz.is_pending()):
        print("[PinhOS FirstBoot] Already configured (pass --reconfigure to re-run).")
        return 0
    if args.non_interactive:
        wiz.apply_settings(
            hostname=args.hostname,
            timezone=args.timezone,
            ui_mode=args.ui_mode,
            theme=args.theme,
            start_service=not args.dry_run,
        )
        return 0
    wiz.run_interactive_tty()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
