"""
PinhOS MODERN System, I/O, Network, SSH, Serial (COM/LNK) & Screenshot Helpers
(linux/modern_shell/sys_tools.py)
Strictly isolated under linux/modern_shell/ (zero MCU firmware/SRAM footprint).
Every external command uses parameterized argv (never shell=True) and degrades
gracefully on dev/offline hosts when Linux tools (nmcli/systemctl/grim/ttyUSB*)
are absent.
"""

import ast
import glob
import os
import re
import shutil
import struct
import subprocess
import time
import urllib.parse
import zlib

# Allowlisted serial device prefixes (blocks arbitrary file access)
ALLOWED_SERIAL_PREFIXES = (
    "/dev/ttyUSB",
    "/dev/ttyACM",
    "/dev/ttyAMA",
    "/dev/ttyS",
    "/dev/serial/by-id/",
)

VALID_BAUD_RATES = (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)
VALID_FRAMINGS = ("8N1", "8E1", "8O1", "7E1")
VALID_SSH_KEY_PREFIXES = (
    "ssh-ed25519 ",
    "ssh-rsa ",
    "ecdsa-sha2-nistp256 ",
    "ecdsa-sha2-nistp384 ",
    "ecdsa-sha2-nistp521 ",
    "sk-ssh-ed25519@openssh.com ",
)

_DISK_WHOLE_RE = re.compile(r"^(mmcblk\d+|nvme\d+n\d+|sd[a-z]+|vd[a-z]+)$")


# ---------------------------------------------------------------------------
# 1. /proc/diskstats & /proc/net/dev Real-Time I/O Rate Tracker
# ---------------------------------------------------------------------------
def parse_proc_diskstats(text):
    """Parse /proc/diskstats text into total (read_bytes, write_bytes) across whole disks."""
    read_sectors = 0
    write_sectors = 0
    for line in str(text or "").splitlines():
        parts = line.split()
        if len(parts) < 10:
            continue
        dev = parts[2]
        if not _DISK_WHOLE_RE.match(dev):
            continue
        try:
            read_sectors += int(parts[5])
            write_sectors += int(parts[9])
        except Exception:
            pass
    return read_sectors * 512, write_sectors * 512


def parse_proc_net_dev(text):
    """Parse /proc/net/dev text into total (rx_bytes, tx_bytes) across non-loopback interfaces."""
    rx_total = 0
    tx_total = 0
    for line in str(text or "").splitlines():
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        iface = iface.strip()
        if not iface or iface == "lo":
            continue
        parts = rest.split()
        if len(parts) < 10:
            continue
        try:
            rx_total += int(parts[0])
            tx_total += int(parts[8])
        except Exception:
            pass
    return rx_total, tx_total


class IoRateTracker:
    """Computes live Disk MB/s and Network KB/s deltas from /proc."""

    def __init__(self, proc_root="/proc", now_fn=None):
        self.proc_root = proc_root
        self.now_fn = now_fn or time.monotonic
        self._prev_ts = None
        self._prev_disk = None
        self._prev_net = None

    def _read_text(self, rel):
        try:
            with open(os.path.join(self.proc_root, rel), "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
        except Exception:
            return ""

    def sample(self):
        now = float(self.now_fn())
        disk = parse_proc_diskstats(self._read_text("diskstats"))
        net = parse_proc_net_dev(self._read_text("net/dev"))
        out = {
            "disk_read_mbs": 0.0,
            "disk_write_mbs": 0.0,
            "disk_total_mbs": 0.0,
            "net_rx_kbs": 0.0,
            "net_tx_kbs": 0.0,
            "net_total_kbs": 0.0,
        }
        if self._prev_ts is not None and now > self._prev_ts:
            dt = now - self._prev_ts
            dr = max(0, disk[0] - self._prev_disk[0]) / (1024.0 * 1024.0) / dt
            dw = max(0, disk[1] - self._prev_disk[1]) / (1024.0 * 1024.0) / dt
            nr = max(0, net[0] - self._prev_net[0]) / 1024.0 / dt
            nt = max(0, net[1] - self._prev_net[1]) / 1024.0 / dt
            out = {
                "disk_read_mbs": round(dr, 2),
                "disk_write_mbs": round(dw, 2),
                "disk_total_mbs": round(dr + dw, 2),
                "net_rx_kbs": round(nr, 1),
                "net_tx_kbs": round(nt, 1),
                "net_total_kbs": round(nr + nt, 1),
            }
        self._prev_ts = now
        self._prev_disk = disk
        self._prev_net = net
        return out


# ---------------------------------------------------------------------------
# 2. Subprocess Helper
# ---------------------------------------------------------------------------
def _default_run(argv, timeout=15, stdin_text=None):
    try:
        cp = subprocess.run(argv, input=stdin_text, capture_output=True, text=True, timeout=timeout)
        return cp.returncode, cp.stdout or "", cp.stderr or ""
    except FileNotFoundError:
        return 127, "", f"Command not found: {argv[0]}"
    except Exception as exc:
        return 1, "", str(exc)


# ---------------------------------------------------------------------------
# 3. Network & Wi-Fi (nmcli)
# ---------------------------------------------------------------------------
_ISO_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")


def set_wifi_country(country, runner=None):
    """Set Linux Wi-Fi regulatory country code and unblock rfkill so wlan0 scans cleanly."""
    cc = str(country or "").strip().upper()
    if not _ISO_COUNTRY_RE.match(cc):
        return {"ok": False, "error": "Invalid 2-letter ISO country code (e.g. PT, US, GB, DE)"}
    run = runner or _default_run
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    pfx = [] if is_root else ["sudo", "-n"]
    run(pfx + ["rfkill", "unblock", "wifi"], timeout=10)
    run(pfx + ["iw", "reg", "set", cc], timeout=10)
    run(["nmcli", "radio", "wifi", "on"], timeout=10)
    return {"ok": True, "country": cc}


def wifi_scan(runner=None):
    run = runner or _default_run
    rc, out, err = run(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY,ACTIVE", "dev", "wifi", "list"], timeout=15)
    if rc != 0 or not out.strip():
        # Auto-unblock rfkill & enable Wi-Fi radio once before retrying scan
        is_root = hasattr(os, "geteuid") and os.geteuid() == 0
        pfx = [] if is_root else ["sudo", "-n"]
        run(pfx + ["rfkill", "unblock", "wifi"], timeout=10)
        run(["nmcli", "radio", "wifi", "on"], timeout=10)
        rc, out, err = run(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY,ACTIVE", "dev", "wifi", "list"], timeout=15)
    if rc != 0:
        return {"ok": False, "networks": [], "error": (err.strip() or "nmcli unavailable (dev/offline)")}
    seen = {}
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) < 4:
            continue
        ssid = parts[0].strip()
        if not ssid:
            continue
        try:
            sig = int(parts[1])
        except Exception:
            sig = 0
        sec = parts[2].strip() or "OPEN"
        active = parts[3].strip().lower() == "yes"
        prev = seen.get(ssid)
        if prev is None or sig > prev["signal"] or active:
            seen[ssid] = {"ssid": ssid, "signal": sig, "security": sec, "active": active}
    nets = sorted(seen.values(), key=lambda x: (not x["active"], -x["signal"], x["ssid"]))
    return {"ok": True, "networks": nets}


def wifi_connect(ssid, password="", runner=None):
    s = str(ssid or "").strip()
    if not s or len(s) > 64:
        return {"ok": False, "error": "Invalid SSID"}
    run = runner or _default_run
    argv = ["nmcli", "dev", "wifi", "connect", s]
    if password:
        argv.extend(["password", str(password)])
    rc, out, err = run(argv, timeout=25)
    if rc != 0:
        return {"ok": False, "error": (err.strip() or out.strip() or "Connection failed")[-200:]}
    return {"ok": True, "ssid": s, "message": out.strip() or f"Connected to {s}"}


def wifi_disconnect(runner=None):
    run = runner or _default_run
    rc, out, err = run(["nmcli", "dev", "disconnect", "wlan0"], timeout=15)
    if rc != 0:
        return {"ok": False, "error": (err.strip() or out.strip() or "Disconnect failed")[-200:]}
    return {"ok": True, "message": out.strip() or "Disconnected"}


def wifi_forget(ssid, runner=None):
    s = str(ssid or "").strip()
    if not s:
        return {"ok": False, "error": "SSID required"}
    run = runner or _default_run
    rc, out, err = run(["nmcli", "connection", "delete", "id", s], timeout=15)
    if rc != 0:
        return {"ok": False, "error": (err.strip() or out.strip() or "Forget failed")[-200:]}
    return {"ok": True, "message": f"Forgot {s}"}


# ---------------------------------------------------------------------------
# 4. SSH & Remote Access
# ---------------------------------------------------------------------------
def _authorized_keys_path(home_dir=None):
    base = home_dir or os.path.expanduser("~")
    return os.path.join(base, ".ssh", "authorized_keys")


def list_ssh_keys(home_dir=None):
    p = _authorized_keys_path(home_dir)
    keys = []
    if not os.path.isfile(p):
        return keys
    try:
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            for idx, raw in enumerate(f):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                ktype = parts[0] if parts else "key"
                comment = parts[2] if len(parts) >= 3 else f"key-{idx + 1}"
                preview = (parts[1][:18] + "...") if len(parts) >= 2 else ""
                keys.append({"index": len(keys), "type": ktype, "comment": comment, "preview": preview})
    except Exception:
        pass
    return keys


def add_ssh_key(pubkey, home_dir=None):
    key = str(pubkey or "").strip()
    if not key or "\n" in key or "\r" in key:
        return {"ok": False, "error": "Provide a single-line SSH public key"}
    if not any(key.startswith(pfx) for pfx in VALID_SSH_KEY_PREFIXES):
        return {"ok": False, "error": "Unsupported SSH key format (expected ssh-ed25519 / ssh-rsa / ecdsa)"}
    p = _authorized_keys_path(home_dir)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    try:
        os.chmod(os.path.dirname(p), 0o700)
    except Exception:
        pass
    with open(p, "a", encoding="utf-8") as f:
        f.write(key + "\n")
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass
    return {"ok": True, "keys": list_ssh_keys(home_dir)}


def remove_ssh_key(index, home_dir=None):
    p = _authorized_keys_path(home_dir)
    if not os.path.isfile(p):
        return {"ok": False, "error": "authorized_keys not found"}
    try:
        idx = int(index)
    except Exception:
        return {"ok": False, "error": "Invalid key index"}
    with open(p, "r", encoding="utf-8", errors="ignore") as f:
        lines = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
    if idx < 0 or idx >= len(lines):
        return {"ok": False, "error": "Key index out of range"}
    lines.pop(idx)
    with open(p, "w", encoding="utf-8") as f:
        for ln in lines:
            f.write(ln + "\n")
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass
    return {"ok": True, "keys": list_ssh_keys(home_dir)}


def ssh_status(user="pinhos", ip="127.0.0.1", home_dir=None, runner=None):
    run = runner or _default_run
    rc_a, _, _ = run(["systemctl", "is-active", "--quiet", "ssh"], timeout=5)
    if rc_a == 127:
        active = False
        enabled = False
    else:
        if rc_a != 0:
            rc_a, _, _ = run(["systemctl", "is-active", "--quiet", "sshd"], timeout=5)
        active = rc_a == 0
        rc_e, _, _ = run(["systemctl", "is-enabled", "--quiet", "ssh"], timeout=5)
        enabled = rc_e == 0
    return {
        "ok": True,
        "active": active,
        "enabled": enabled,
        "connect_cmd": f"ssh {user}@{ip}",
        "keys": list_ssh_keys(home_dir),
    }


def ssh_toggle(enable, runner=None):
    run = runner or _default_run
    action = ["enable", "--now", "ssh"] if enable else ["disable", "--now", "ssh"]
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    argv = (["systemctl"] if is_root else ["sudo", "-n", "systemctl"]) + action
    rc, out, err = run(argv, timeout=15)
    if rc != 0:
        return {"ok": False, "error": (err.strip() or out.strip() or "systemctl ssh toggle failed")[-200:]}
    return {"ok": True, "active": bool(enable)}


def ssh_set_boot(enable, runner=None):
    """Enable or disable OpenSSH auto-start on boot without changing current running state."""
    run = runner or _default_run
    action = ["enable", "ssh"] if enable else ["disable", "ssh"]
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    argv = (["systemctl"] if is_root else ["sudo", "-n", "systemctl"]) + action
    rc, out, err = run(argv, timeout=15)
    if rc != 0:
        return {"ok": False, "error": (err.strip() or out.strip() or "systemctl ssh boot toggle failed")[-200:]}
    return {"ok": True, "enabled": bool(enable)}


def ssh_set_password_auth(enabled, runner=None, conf_path="/etc/ssh/sshd_config.d/90-pinhos-auth.conf"):
    """Safely toggle SSH PasswordAuthentication via drop-in config and reload ssh."""
    run = runner or _default_run
    val = "yes" if enabled else "no"
    line = f"PasswordAuthentication {val}\n"
    try:
        os.makedirs(os.path.dirname(conf_path), exist_ok=True)
        with open(conf_path, "w", encoding="utf-8") as f:
            f.write(line)
    except PermissionError:
        rc_w, _, err_w = run(["sudo", "-n", "tee", conf_path], input=line, timeout=10)
        if rc_w != 0:
            return {"ok": False, "error": (err_w.strip() or "Requires root to update sshd_config.d")[-200:]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    argv = (["systemctl"] if is_root else ["sudo", "-n", "systemctl"]) + ["reload", "ssh"]
    run(argv, timeout=10)
    return {"ok": True, "password_auth": bool(enabled), "path": conf_path}


# ---------------------------------------------------------------------------
# 5. COM / Serial Console (LNK Parity)
# ---------------------------------------------------------------------------
def is_allowed_serial_port(port):
    p = str(port or "").strip()
    if not p or ".." in p or "\n" in p or "\r" in p:
        return False
    return any(p.startswith(pfx) for pfx in ALLOWED_SERIAL_PREFIXES)


def list_serial_ports(dev_dir="/dev"):
    """Enumerate available USB/ACM/UART serial devices safely."""
    found = []
    seen = set()
    patterns = ("ttyUSB*", "ttyACM*", "ttyAMA*")
    for pat in patterns:
        for path in sorted(glob.glob(os.path.join(dev_dir, pat))):
            norm = path.replace("\\", "/")
            if norm not in seen:
                seen.add(norm)
                found.append({"port": norm, "label": os.path.basename(norm)})
    return found


class SerialConsoleManager:
    """Lightweight non-blocking serial session manager for MODERN LNK parity."""

    def __init__(self, dev_dir="/dev"):
        self.dev_dir = dev_dir
        self._ser = None
        self._port = None
        self._baud = 115200
        self._framing = "8N1"
        self._buffer = []

    def status(self):
        return {
            "connected": self._ser is not None,
            "port": self._port,
            "baud": self._baud,
            "framing": self._framing,
            "ports": list_serial_ports(self.dev_dir),
            "baud_rates": list(VALID_BAUD_RATES),
            "framings": list(VALID_FRAMINGS),
        }

    def open(self, port, baud=115200, framing="8N1"):
        p = str(port or "").strip()
        if not is_allowed_serial_port(p):
            return {"ok": False, "error": f"Serial port not allowed: {p!r}"}
        try:
            b = int(baud)
        except Exception:
            b = 115200
        if b not in VALID_BAUD_RATES:
            return {"ok": False, "error": f"Unsupported baud rate: {b}"}
        fr = str(framing or "8N1").strip().upper()
        if fr not in VALID_FRAMINGS:
            return {"ok": False, "error": f"Unsupported framing: {fr}"}
        self.close()
        if not os.path.exists(p):
            return {"ok": False, "error": f"Port not found: {p}"}
        try:
            import serial  # type: ignore
            bytesize = 7 if fr[0] == "7" else 8
            parity = {"N": "N", "E": "E", "O": "O"}.get(fr[1], "N")
            self._ser = serial.Serial(p, baudrate=b, bytesize=bytesize, parity=parity, stopbits=1, timeout=0)
            self._port = p
            self._baud = b
            self._framing = fr
            self._buffer = [f"[COM] Connected to {p} @ {b} {fr}"]
            return {"ok": True, "port": p, "baud": b, "framing": fr}
        except ImportError:
            return {"ok": False, "error": "pyserial not installed (run: sudo apt install python3-serial)"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def send(self, text, append_crlf=True):
        if self._ser is None:
            return {"ok": False, "error": "No active serial session"}
        payload = str(text or "") + ("\r\n" if append_crlf else "")
        try:
            self._ser.write(payload.encode("utf-8", errors="replace"))
            self._buffer.append("> " + str(text or ""))
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def read(self):
        if self._ser is not None:
            try:
                waiting = getattr(self._ser, "in_waiting", 0)
                if waiting:
                    chunk = self._ser.read(min(4096, waiting)).decode("utf-8", errors="replace")
                    if chunk:
                        self._buffer.append(chunk)
            except Exception as exc:
                self._buffer.append(f"[COM ERR] {exc}")
        out = "\n".join(self._buffer[-80:])
        return {"ok": True, "connected": self._ser is not None, "port": self._port, "output": out}

    def close(self):
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
        self._ser = None
        self._port = None
        return {"ok": True, "connected": False}


# ---------------------------------------------------------------------------
# 6. Built-In Screenshot Capture (grim + deterministic agy mirror)
# ---------------------------------------------------------------------------
def _write_fallback_png(path, width=320, height=180):
    """Write a minimal valid solid-obsidian PNG when grim/GUI capture is unavailable in headless dev."""
    raw_row = b"\x00" + (b"\x14\x16\x1b" * width)
    raw = raw_row * height

    def _chunk(ctype, data):
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw, 6)) + _chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def capture_screenshot(repo_root=None, home_dir=None, run_dir="/run/pinhos", runner=None):
    """
    Capture Wayland/labwc screen via `grim` (fallback to valid PNG in headless dev),
    saving to ~/Pictures/Screenshots/ and mirroring to /run/pinhos/latest_screenshot.png
    and <repo>/.tmp/latest_modern_screenshot.png.
    """
    home = home_dir or os.path.expanduser("~")
    shots_dir = os.path.join(home, "Pictures", "Screenshots")
    os.makedirs(shots_dir, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    dst = os.path.join(shots_dir, f"pinhos-{ts}.png")

    run = runner or _default_run
    method = "fallback"
    if shutil.which("grim"):
        rc, _, _ = run(["grim", dst], timeout=10)
        if rc == 0 and os.path.isfile(dst) and os.path.getsize(dst) > 0:
            method = "grim"

    if method != "grim":
        _write_fallback_png(dst)

    mirrors = []
    for m_path in (
        os.path.join(run_dir, "latest_screenshot.png") if run_dir else "",
        os.path.join(repo_root, ".tmp", "latest_modern_screenshot.png") if repo_root else "",
    ):
        if not m_path:
            continue
        try:
            os.makedirs(os.path.dirname(m_path), exist_ok=True)
            shutil.copy2(dst, m_path)
            mirrors.append(m_path)
        except Exception:
            pass

    return {"ok": True, "path": dst, "method": method, "mirrors": mirrors}


# ---------------------------------------------------------------------------
# 7. Android-Style Power Button Controller (Short Press = Sleep, Hold = Dialog)
# ---------------------------------------------------------------------------
class PowerButtonController:
    """
    Distinguishes short press (< long_press_s -> screen sleep/wake toggle)
    from press-and-hold (>= long_press_s -> Android-style Power Menu dialog).
    """

    def __init__(self, long_press_s=0.8, on_short_press=None, on_long_press=None, now_fn=None):
        self.long_press_s = float(long_press_s)
        self.on_short_press = on_short_press
        self.on_long_press = on_long_press
        self.now_fn = now_fn or time.monotonic
        self._down_ts = None
        self._long_fired = False

    def handle_key_down(self):
        if self._down_ts is None:
            self._down_ts = float(self.now_fn())
            self._long_fired = False
        elif (not self._long_fired) and (float(self.now_fn()) - self._down_ts) >= self.long_press_s:
            self._long_fired = True
            if self.on_long_press:
                self.on_long_press()
            return "long_press"
        return "down"

    def handle_key_up(self):
        if self._down_ts is None:
            return "ignored"
        elapsed = float(self.now_fn()) - self._down_ts
        was_long = self._long_fired
        self._down_ts = None
        self._long_fired = False
        if was_long:
            return "long_press_already_fired"
        if elapsed >= self.long_press_s:
            if self.on_long_press:
                self.on_long_press()
            return "long_press"
        if self.on_short_press:
            self.on_short_press()
        return "short_press"


_POWER_DEV_HINTS = ("axp20x-pek", "pwr_button", "power button", "pmic_pwrkey")
_EVDEV_EVENT_STRUCT = struct.Struct("llHHi")
_EV_KEY = 1
_KEY_POWER = 116


def find_power_button_devices(sys_input_root="/sys/class/input", dev_input_root="/dev/input"):
    """
    Scan /sys/class/input/event*/device/name for physical power button evdev nodes
    (e.g. uConsole CM5 AXP228 `axp20x-pek` and CM5 `pwr_button`).
    Returns sorted list of /dev/input/eventN paths.
    """
    found = []
    if not os.path.isdir(sys_input_root):
        return found
    for name_path in sorted(glob.glob(os.path.join(sys_input_root, "event*", "device", "name"))):
        try:
            with open(name_path, "r", encoding="utf-8", errors="ignore") as f:
                nm = f.read().strip().lower()
        except Exception:
            continue
        if any(h in nm for h in _POWER_DEV_HINTS):
            ev_name = os.path.basename(os.path.dirname(os.path.dirname(name_path)))
            dev_path = os.path.join(dev_input_root, ev_name)
            if dev_path not in found:
                found.append(dev_path)
    return found


def parse_evdev_power_event(raw_bytes):
    """
    Decode raw Linux input_event bytes for EV_KEY / KEY_POWER (116).
    Returns 'down', 'up', or None.
    """
    if not raw_bytes or len(raw_bytes) < _EVDEV_EVENT_STRUCT.size:
        return None
    try:
        _sec, _usec, ev_type, ev_code, ev_val = _EVDEV_EVENT_STRUCT.unpack_from(raw_bytes, 0)
    except Exception:
        return None
    if ev_type == _EV_KEY and ev_code == _KEY_POWER:
        if ev_val == 1:
            return "down"
        if ev_val == 0:
            return "up"
    return None


class PowerButtonEvdevMonitor:
    """
    Zero-dependency background Linux evdev listener for physical power button presses
    (axp20x-pek / pwr_button on uConsole CM5). Uses select() for 0% idle CPU and fires
    long-press at controller.long_press_s even when the PMIC doesn't emit key-repeat.
    """

    def __init__(self, controller, device_paths=None):
        self.controller = controller
        self.device_paths = list(device_paths) if device_paths is not None else None
        self._stop_ev = None
        self._thread = None
        self._fds = []

    @property
    def is_running(self):
        return bool(self._thread is not None and self._thread.is_alive() and self._fds)

    def start(self):
        import threading
        if self._thread is not None and self._thread.is_alive():
            return True
        paths = self.device_paths if self.device_paths is not None else find_power_button_devices()
        fds = []
        o_nonblock = getattr(os, "O_NONBLOCK", 0)
        for p in paths:
            try:
                fd = os.open(p, os.O_RDONLY | o_nonblock)
                fds.append(fd)
            except Exception:
                pass
        if not fds:
            return False
        self._fds = fds
        self._stop_ev = threading.Event()
        self._thread = threading.Thread(target=self._run, name="pinhos-pwr-evdev", daemon=True)
        self._thread.start()
        return True

    def stop(self):
        if self._stop_ev is not None:
            self._stop_ev.set()
        if self._thread is not None:
            try:
                self._thread.join(timeout=1.5)
            except Exception:
                pass
            self._thread = None
        for fd in self._fds:
            try:
                os.close(fd)
            except Exception:
                pass
        self._fds = []

    def _run(self):
        import select
        sz = _EVDEV_EVENT_STRUCT.size
        last_down_ts = 0.0
        last_up_ts = 0.0
        while self._stop_ev is not None and not self._stop_ev.is_set() and self._fds:
            held = self.controller._down_ts is not None
            timeout = 0.08 if held else 0.8
            try:
                rlist, _, _ = select.select(self._fds, [], [], timeout)
            except Exception:
                break
            now = time.monotonic()
            for fd in rlist:
                try:
                    buf = os.read(fd, sz * 16)
                except BlockingIOError:
                    continue
                except Exception:
                    continue
                off = 0
                while off + sz <= len(buf):
                    act = parse_evdev_power_event(buf[off:off + sz])
                    off += sz
                    if act == "down":
                        if (now - last_down_ts) > 0.35:
                            last_down_ts = now
                            self.controller.handle_key_down()
                    elif act == "up":
                        if (now - last_up_ts) > 0.35:
                            last_up_ts = now
                            self.controller.handle_key_up()
            # Poll held button so long-press fires smoothly at 0.8s even without PMIC key repeat
            if self.controller._down_ts is not None:
                self.controller.handle_key_down()


# ---------------------------------------------------------------------------
# 8. app_template.py Sideloading Linter, targets Gating & ctx.open_url
# ---------------------------------------------------------------------------
_APP_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,23}$")
_VALID_UI_MODES = {"gui", "tui", "native"}
_VIDEO_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be")


def lint_sideloaded_app(file_path, board_id="uconsole", is_linux=True):
    """
    Validate a sideloaded PinhOS app against docs/templates/app_template.py:
      - Static APP_META dict in first 1.5 KB (1536 bytes)
      - id matching ^[a-z][a-z0-9_]{1,23}$, entry default 'main', ui_modes subset of gui/tui/native
      - Forbidden direct hardware / shell=True calls blocked statically
      - Optional targets gating (e.g. ['uconsole', 'linux'])
    """
    from core.sandbox import FORBIDDEN_APP_TOKENS, is_app_target_compatible

    errors = []
    if not os.path.isfile(file_path):
        return {"ok": False, "compatible": False, "meta": {}, "errors": ["File not found"]}

    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        full_src = f.read()

    head_src = full_src[:1536]
    meta = None
    try:
        tree = ast.parse(full_src, filename=file_path)
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "APP_META":
                        parsed = ast.literal_eval(node.value)
                        if isinstance(parsed, dict):
                            meta = parsed
                        break
    except Exception as exc:
        errors.append(f"Syntax/AST error: {exc}")

    if meta is None:
        errors.append("Missing static APP_META dict literal")
        meta = {}
    else:
        if "APP_META" not in head_src:
            errors.append("APP_META must appear within the first 1.5 KB of the file")
        aid = str(meta.get("id") or "")
        if not _APP_ID_RE.match(aid):
            errors.append("APP_META['id'] must match ^[a-z][a-z0-9_]{1,23}$")
        meta.setdefault("entry", "main")
        uims = meta.get("ui_modes")
        if not isinstance(uims, (list, tuple)) or not uims or any(m not in _VALID_UI_MODES for m in uims):
            errors.append("APP_META['ui_modes'] must be a non-empty subset of gui/tui/native")

    # Static forbidden-token scan (ignoring pure comment lines)
    for lineno, raw_line in enumerate(full_src.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        code_part = stripped.split("#", 1)[0]
        for tok, reason in FORBIDDEN_APP_TOKENS:
            if tok in code_part:
                errors.append(f"Line {lineno}: {reason} ({tok})")

    compat = is_app_target_compatible(meta, board_id=board_id, is_linux=is_linux)
    return {
        "ok": len(errors) == 0,
        "compatible": bool(compat),
        "meta": meta,
        "errors": errors,
    }


MOBILE_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14; PinhOS Cyberdeck) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"
)


def validate_open_url(url, which_fn=None, mobile=True, app_mode=False):
    """
    Validate an https:// URL for ctx.open_url() and return (ok, argv_or_error).
    Uses `mpv --ytdl=yes` for YouTube watch/shorts URLs when installed, else
    allowlisted browser (`chromium` fullscreen --app mode for web apps, or full
    maximized browser for links; mobile UA by default unless mobile=False).
    Never invokes a shell.
    """
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048 or any(ch in raw for ch in ("\n", "\r", "\x00", " ")):
        return False, "Invalid URL"
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return False, "Only https:// URLs are allowed"

    finder = which_fn or shutil.which
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    is_video = host in _VIDEO_HOSTS and (
        path.startswith("/watch") or path.startswith("/shorts") or host == "youtu.be"
    )
    if is_video and not app_mode:
        mpv_bin = finder("mpv")
        if mpv_bin:
            return True, [mpv_bin, "--ytdl=yes", raw]

    for browser in ("chromium", "chromium-browser", "google-chrome"):
        b_exe = finder(browser)
        if b_exe:
            if app_mode:
                safe_host = re.sub(r"[^a-z0-9._-]+", "_", host or "webapp")
                pinhos_root = (os.environ.get("PINHOS_ROOT") or os.path.expanduser("~/.local/share/pinhos")).rstrip("/")
                profile_dir = os.path.join(pinhos_root, "webapps", safe_host)
                argv = [
                    b_exe,
                    "--kiosk",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-features=TranslateUI",
                    "--window-size=1280,720",
                    "--window-position=0,0",
                    "--force-device-scale-factor=1.5",
                    "--hide-scrollbars",
                    f"--user-data-dir={profile_dir}",
                    f"--app={raw}",
                    "--ozone-platform-hint=auto",
                    "--force-dark-mode",
                    "--enable-features=WebUIDarkMode",
                ]
                if mobile:
                    argv.append(f"--user-agent={MOBILE_USER_AGENT}")
                ext_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "etc", "chromium-webapp-ext"))
                if os.path.isdir(ext_dir):
                    argv.append(f"--load-extension={ext_dir}")
                return True, argv
            argv = [b_exe, "--start-maximized", "--ozone-platform-hint=auto", "--force-dark-mode", "--enable-features=WebUIDarkMode"]
            if mobile:
                argv.append(f"--user-agent={MOBILE_USER_AGENT}")
            argv.append(raw)
            return True, argv
    for opener in ("firefox", "gio", "xdg-open"):
        o_exe = finder(opener)
        if o_exe:
            if opener == "gio":
                return True, [o_exe, "open", raw]
            return True, [o_exe, raw]
    return False, "No allowed media player or browser installed (install mpv or chromium)"


def open_url_safe(url, which_fn=None, popen_fn=None, mobile=True, app_mode=False):
    """Execute validated ctx.open_url() cleanly without shell=True."""
    ok, res = validate_open_url(url, which_fn=which_fn, mobile=mobile, app_mode=app_mode)
    if not ok:
        return {"ok": False, "error": res}
    spawner = popen_fn or subprocess.Popen
    try:
        proc = spawner(res, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "argv": res, "mobile": bool(mobile), "app_mode": bool(app_mode), "_proc": proc}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# 9. Physical Keyboard Detection (for Issue #144 Virtual On-Screen Keyboard)
# ---------------------------------------------------------------------------
_KBD_NAME_HINTS = ("keyboard", "keypad", "clockworkpi", "uconsole", "hid-keyboard")
_KBD_EXCLUDE_HINTS = ("power button", "sleep button", "hdmi", "vc4", "mouse", "touchscreen", "trackball")


def detect_physical_keyboard(sys_input_root="/sys/class/input", dev_by_id_root="/dev/input/by-id"):
    """
    Detect whether a physical USB/I2C/BLE keyboard is attached on Linux.
    Returns {"has_keyboard": bool, "devices": [str, ...]}.
    On non-Linux dev hosts where /sys/class/input is absent, defaults to has_keyboard=True.
    """
    devices = []
    found_sys = os.path.isdir(sys_input_root)
    if found_sys:
        for name_path in sorted(glob.glob(os.path.join(sys_input_root, "input*", "name"))):
            try:
                with open(name_path, "r", encoding="utf-8", errors="ignore") as f:
                    nm = f.read().strip()
            except Exception:
                continue
            low = nm.lower()
            if not nm or any(ex in low for ex in _KBD_EXCLUDE_HINTS):
                continue
            if any(h in low for h in _KBD_NAME_HINTS):
                if nm not in devices:
                    devices.append(nm)
    if os.path.isdir(dev_by_id_root):
        for entry in sorted(os.listdir(dev_by_id_root)):
            if entry.endswith("-kbd") and entry not in devices:
                devices.append(entry)
    if not found_sys and not os.path.isdir(dev_by_id_root):
        return {"has_keyboard": True, "devices": ["host-keyboard"]}
    return {"has_keyboard": len(devices) > 0, "devices": devices}


# ---------------------------------------------------------------------------
# 10. Multi-Display Layout Manager (wlr-randr for labwc Wayland)
# ---------------------------------------------------------------------------
_DISP_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
VALID_DISPLAY_MODES = ("extend_right", "extend_left", "extend_above", "mirror", "primary_only", "external_only")


def list_displays(runner=None):
    """Query Wayland outputs via `wlr-randr --json` with safe fallback on dev hosts."""
    import json as _json
    run = runner or _default_run
    rc, out, _err = run(["wlr-randr", "--json"], timeout=6)
    if rc == 0 and out.strip():
        try:
            raw = _json.loads(out)
            if isinstance(raw, list):
                outputs = []
                for o in raw:
                    if not isinstance(o, dict) or not o.get("name"):
                        continue
                    cur_mode = next((m for m in (o.get("modes") or []) if m.get("current")), None)
                    w = int(cur_mode.get("width", 1280)) if cur_mode else 1280
                    h = int(cur_mode.get("height", 720)) if cur_mode else 720
                    pos = o.get("position") or {}
                    outputs.append({
                        "name": str(o["name"]),
                        "description": str(o.get("description") or o["name"]),
                        "enabled": bool(o.get("enabled", True)),
                        "width": w,
                        "height": h,
                        "x": int(pos.get("x", 0)),
                        "y": int(pos.get("y", 0)),
                        "scale": float(o.get("scale", 1.0) or 1.0),
                    })
                return {"ok": True, "outputs": outputs, "multi": len(outputs) > 1}
        except Exception:
            pass
    return {
        "ok": True,
        "simulated": True,
        "multi": False,
        "outputs": [
            {"name": "DSI-2", "description": "uConsole Built-in Panel", "enabled": True, "width": 1280, "height": 720, "x": 0, "y": 0, "scale": 1.0}
        ],
    }


def configure_displays(mode="extend_right", primary="DSI-2", secondary="", scale=1.0, runner=None):
    """Apply multi-display Wayland layout via parameterized `wlr-randr` (never shell=True)."""
    m = str(mode or "extend_right").strip().lower()
    if m not in VALID_DISPLAY_MODES:
        return {"ok": False, "error": f"Invalid display mode: {m!r}"}
    p_name = str(primary or "DSI-2").strip()
    s_name = str(secondary or "").strip()
    if not _DISP_NAME_RE.match(p_name) or (s_name and not _DISP_NAME_RE.match(s_name)):
        return {"ok": False, "error": "Invalid display output name"}
    sc = round(max(0.75, min(2.0, float(scale or 1.0))), 2)
    run = runner or _default_run
    info = list_displays(runner=run)
    outs = info.get("outputs") or []
    p_out = next((o for o in outs if o["name"] == p_name), outs[0] if outs else {"name": p_name, "width": 1280, "height": 720})
    s_out = next((o for o in outs if o["name"] == s_name), None) if s_name else next((o for o in outs if o["name"] != p_out["name"]), None)

    argv = ["wlr-randr", "--output", p_out["name"]]
    if m == "external_only" and s_out:
        argv += ["--off", "--output", s_out["name"], "--on", "--pos", "0,0", "--scale", str(sc)]
    elif m == "primary_only":
        argv += ["--on", "--pos", "0,0", "--scale", str(sc)]
        if s_out:
            argv += ["--output", s_out["name"], "--off"]
    elif s_out:
        pw, ph = int(p_out.get("width", 1280)), int(p_out.get("height", 720))
        sw, sh = int(s_out.get("width", 1920)), int(s_out.get("height", 1080))
        if m == "extend_right":
            argv += ["--on", "--pos", "0,0", "--scale", str(sc), "--output", s_out["name"], "--on", "--pos", f"{pw},0", "--scale", "1.0"]
        elif m == "extend_left":
            argv += ["--on", "--pos", f"{sw},0", "--scale", str(sc), "--output", s_out["name"], "--on", "--pos", "0,0", "--scale", "1.0"]
        elif m == "extend_above":
            argv += ["--on", "--pos", f"0,{sh}", "--scale", str(sc), "--output", s_out["name"], "--on", "--pos", "0,0", "--scale", "1.0"]
        else:  # mirror
            argv += ["--on", "--pos", "0,0", "--scale", str(sc), "--output", s_out["name"], "--on", "--pos", "0,0", "--scale", str(sc)]
    else:
        argv += ["--on", "--pos", "0,0", "--scale", str(sc)]

    rc, out, err = run(argv, timeout=8)
    if rc != 0:
        return {"ok": False, "error": (err.strip() or out.strip() or "wlr-randr unavailable")[-200:], "argv": argv}
    return {"ok": True, "mode": m, "argv": argv, "outputs": list_displays(runner=run).get("outputs", [])}


# ---------------------------------------------------------------------------
# 11. System Audio Volume & Mute Control (wpctl -> pactl -> amixer)
# ---------------------------------------------------------------------------
def get_audio_volume(runner=None, fallback_vol=75, fallback_muted=False):
    """Read live Linux sink volume (0..100) and mute state via wpctl, pactl, or amixer."""
    run = runner or _default_run
    rc, out, _ = run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=3)
    if rc == 0 and out.strip():
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)", out)
        if m:
            vol = max(0, min(100, int(round(float(m.group(1)) * 100))))
            muted = "[MUTED]" in out.upper()
            return {"ok": True, "volume": vol, "muted": muted, "backend": "wpctl"}
    rc, out, _ = run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], timeout=3)
    if rc == 0 and "%" in out:
        m = re.search(r"(\d+)%", out)
        if m:
            vol = max(0, min(100, int(m.group(1))))
            rc_m, out_m, _ = run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"], timeout=3)
            muted = rc_m == 0 and "yes" in out_m.lower()
            return {"ok": True, "volume": vol, "muted": muted, "backend": "pactl"}
    rc, out, _ = run(["amixer", "sget", "Master"], timeout=3)
    if rc == 0 and "%" in out:
        m = re.search(r"\[(\d+)%\]", out)
        if m:
            vol = max(0, min(100, int(m.group(1))))
            muted = "[off]" in out.lower()
            return {"ok": True, "volume": vol, "muted": muted, "backend": "amixer"}
    return {"ok": False, "volume": int(fallback_vol), "muted": bool(fallback_muted), "backend": "software"}


def set_audio_volume(percent, runner=None):
    """Set system audio volume (0..100%) via wpctl, pactl, or amixer."""
    vol = max(0, min(100, int(percent)))
    run = runner or _default_run
    rc, _, _ = run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{vol}%"], timeout=3)
    if rc == 0:
        return {"ok": True, "volume": vol, "backend": "wpctl"}
    rc, _, _ = run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{vol}%"], timeout=3)
    if rc == 0:
        return {"ok": True, "volume": vol, "backend": "pactl"}
    rc, _, _ = run(["amixer", "sset", "Master", f"{vol}%"], timeout=3)
    if rc == 0:
        return {"ok": True, "volume": vol, "backend": "amixer"}
    return {"ok": False, "volume": vol, "backend": "software"}


def set_audio_mute(muted, runner=None):
    """Set system audio mute state via wpctl, pactl, or amixer."""
    m = bool(muted)
    run = runner or _default_run
    rc, _, _ = run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if m else "0"], timeout=3)
    if rc == 0:
        return {"ok": True, "muted": m, "backend": "wpctl"}
    rc, _, _ = run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if m else "0"], timeout=3)
    if rc == 0:
        return {"ok": True, "muted": m, "backend": "pactl"}
    rc, _, _ = run(["amixer", "sset", "Master", "mute" if m else "unmute"], timeout=3)
    if rc == 0:
        return {"ok": True, "muted": m, "backend": "amixer"}
    return {"ok": False, "muted": m, "backend": "software"}


# ---------------------------------------------------------------------------
# 12. Live Wi-Fi Signal Meter & Bluetooth Status (Android-Style Status Bar)
# ---------------------------------------------------------------------------
def signal_pct_to_bars(pct):
    """Map Wi-Fi signal percentage (0..100) to Android-style 0..4 signal bars."""
    p = max(0, min(100, int(pct)))
    if p <= 0:
        return 0
    if p < 25:
        return 1
    if p < 50:
        return 2
    if p < 75:
        return 3
    return 4


def parse_proc_net_wireless(text):
    """
    Parse /proc/net/wireless for active Wi-Fi link quality / RSSI.
    Returns {"iface": str, "signal": int(0..100), "dbm": int|None, "bars": int(0..4)} or None.
    """
    for line in str(text or "").splitlines():
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        iface = iface.strip()
        if not iface or iface.lower().startswith("inter"):
            continue
        parts = rest.split()
        if len(parts) < 3:
            continue
        try:
            link = float(parts[1].rstrip("."))
            level = float(parts[2].rstrip("."))
        except Exception:
            continue
        dbm = int(round(level)) if level < 0 else None
        if 0 < link <= 70:
            pct = int(round((link / 70.0) * 100.0))
        elif 70 < link <= 100:
            pct = int(round(link))
        elif dbm is not None:
            pct = max(0, min(100, int(round((dbm + 95) * 2.0))))
        else:
            pct = 0
        pct = max(0, min(100, pct))
        return {"iface": iface, "signal": pct, "dbm": dbm, "bars": signal_pct_to_bars(pct)}
    return None


def get_wifi_signal(proc_wireless_path="/proc/net/wireless", runner=None):
    """Read live Wi-Fi connection + 0..100 signal strength + 0..4 bars (fast /proc first, nmcli fallback)."""
    parsed = None
    try:
        if os.path.isfile(proc_wireless_path):
            with open(proc_wireless_path, "r", encoding="utf-8", errors="ignore") as f:
                parsed = parse_proc_net_wireless(f.read())
    except Exception:
        parsed = None

    if parsed is not None:
        return {
            "connected": parsed["signal"] > 0,
            "signal": parsed["signal"],
            "bars": parsed["bars"],
            "dbm": parsed["dbm"],
            "iface": parsed["iface"],
            "ssid": "",
        }

    run = runner or _default_run
    rc, out, _ = run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi"], timeout=3)
    if rc == 0 and out.strip():
        for line in out.splitlines():
            parts = line.split(":")
            if len(parts) >= 3 and parts[0].strip().lower() == "yes":
                try:
                    sig = max(0, min(100, int(parts[2].strip())))
                except Exception:
                    sig = 0
                return {
                    "connected": True,
                    "signal": sig,
                    "bars": signal_pct_to_bars(sig),
                    "dbm": None,
                    "iface": "wlan0",
                    "ssid": parts[1].strip(),
                }
    return {"connected": False, "signal": 0, "bars": 0, "dbm": None, "iface": "", "ssid": ""}


def get_bluetooth_status(sys_bt_root="/sys/class/bluetooth", fallback_enabled=False, runner=None):
    """Detect whether a Bluetooth adapter exists and is powered on."""
    available = False
    try:
        if os.path.isdir(sys_bt_root):
            available = len(os.listdir(sys_bt_root)) > 0
    except Exception:
        available = False
    if not available:
        return {"available": False, "enabled": bool(fallback_enabled), "connected": False}

    run = runner or _default_run
    rc, out, _ = run(["bluetoothctl", "show"], timeout=2)
    if rc == 0 and out:
        powered = "powered: yes" in out.lower()
        return {"available": True, "enabled": powered, "connected": False}
    return {"available": True, "enabled": bool(fallback_enabled), "connected": False}


# ---------------------------------------------------------------------------
# 13. Bluetooth / BLE Pairing & Device Management (bluetoothctl)
# ---------------------------------------------------------------------------
_BT_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_BT_DEV_LINE_RE = re.compile(r"^Device\s+([0-9A-Fa-f:]{17})\s+(.*)$")


def bt_power(enable, runner=None):
    """Turn Bluetooth adapter on/off via rfkill + bluetoothctl."""
    run = runner or _default_run
    en = bool(enable)
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    pfx = [] if is_root else ["sudo", "-n"]
    if en:
        run(pfx + ["rfkill", "unblock", "bluetooth"], timeout=6)
    rc, out, err = run(["bluetoothctl", "power", "on" if en else "off"], timeout=8)
    if rc != 0:
        return {"ok": False, "enabled": en, "error": (err.strip() or out.strip() or "bluetoothctl unavailable")[-200:]}
    return {"ok": True, "enabled": en}


def _parse_bt_device_lines(text):
    out = {}
    for line in str(text or "").splitlines():
        m = _BT_DEV_LINE_RE.match(line.strip())
        if m:
            mac = m.group(1).upper()
            name = m.group(2).strip() or mac
            out[mac] = name
    return out


def bt_list_devices(runner=None):
    """List known, paired, and connected Bluetooth/BLE devices via bluetoothctl."""
    run = runner or _default_run
    st = get_bluetooth_status(runner=run)
    rc_all, out_all, err_all = run(["bluetoothctl", "devices"], timeout=6)
    if rc_all != 0:
        return {"ok": False, "enabled": bool(st.get("enabled")), "devices": [], "error": (err_all.strip() or "bluetoothctl unavailable")[-160:]}
    all_devs = _parse_bt_device_lines(out_all)
    _, out_p, _ = run(["bluetoothctl", "devices", "Paired"], timeout=5)
    paired_set = set(_parse_bt_device_lines(out_p).keys())
    _, out_c, _ = run(["bluetoothctl", "devices", "Connected"], timeout=5)
    conn_set = set(_parse_bt_device_lines(out_c).keys())
    devices = []
    for mac, name in all_devs.items():
        devices.append({
            "mac": mac,
            "name": name,
            "paired": mac in paired_set,
            "connected": mac in conn_set,
        })
    devices.sort(key=lambda d: (not d["connected"], not d["paired"], d["name"].lower()))
    return {"ok": True, "enabled": bool(st.get("enabled")), "available": bool(st.get("available")), "devices": devices}


def bt_scan(duration_s=5, runner=None):
    """Run a bounded Bluetooth/BLE discovery scan and return discovered devices."""
    run = runner or _default_run
    sec = max(2, min(12, int(duration_s or 5)))
    bt_power(True, runner=run)
    run(["bluetoothctl", "--timeout", str(sec), "scan", "on"], timeout=sec + 5)
    return bt_list_devices(runner=run)


def bt_device_action(mac, action, runner=None):
    """Pair/connect, disconnect, or remove a Bluetooth/BLE device by validated MAC."""
    m = str(mac or "").strip().upper()
    act = str(action or "").strip().lower()
    if not _BT_MAC_RE.match(m):
        return {"ok": False, "error": "Invalid Bluetooth MAC address"}
    if act not in ("connect", "disconnect", "remove"):
        return {"ok": False, "error": f"Unsupported action: {act!r}"}
    run = runner or _default_run
    if act == "connect":
        run(["bluetoothctl", "pair", m], timeout=15)
        run(["bluetoothctl", "trust", m], timeout=6)
        rc, out, err = run(["bluetoothctl", "connect", m], timeout=15)
    elif act == "disconnect":
        rc, out, err = run(["bluetoothctl", "disconnect", m], timeout=10)
    else:
        rc, out, err = run(["bluetoothctl", "remove", m], timeout=10)
    if rc != 0:
        return {"ok": False, "mac": m, "action": act, "error": (err.strip() or out.strip() or f"Bluetooth {act} failed")[-200:]}
    res = bt_list_devices(runner=run)
    return {"ok": True, "mac": m, "action": act, "devices": res.get("devices", [])}


# ---------------------------------------------------------------------------
# 14. Debian APT Package Manager & Native .desktop App Discovery
# ---------------------------------------------------------------------------
_APT_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]{1,63}$")
_DESKTOP_FIELD_CODES_RE = re.compile(r"\s+%[fFuUdDnNickvm]")
_DESKTOP_SKIP_IDS = frozenset({
    "chromium", "chromium-browser", "foot", "foot-server", "footclient",
    "xterm", "uxterm", "debian-xterm", "debian-uxterm", "vim", "nano",
})

FEATURED_DEBIAN_APPS = [
    {"pkg": "vlc", "name": "VLC Media Player", "desc": "Plays local video, audio & network streams"},
    {"pkg": "gimp", "name": "GIMP Image Editor", "desc": "Full-featured raster graphics editor"},
    {"pkg": "geany", "name": "Geany IDE", "desc": "Fast lightweight code editor & IDE"},
    {"pkg": "mousepad", "name": "Mousepad", "desc": "Clean GTK text & code editor"},
    {"pkg": "galculator", "name": "Galculator", "desc": "Scientific & programmer calculator"},
    {"pkg": "mupdf", "name": "MuPDF Viewer", "desc": "Lightweight PDF & e-book reader"},
    {"pkg": "audacious", "name": "Audacious Audio", "desc": "Lightweight music & MP3/FLAC player"},
    {"pkg": "gparted", "name": "GParted", "desc": "Graphical disk & SD partition editor"},
    {"pkg": "retroarch", "name": "RetroArch", "desc": "Multi-system retro game emulator frontend"},
    {"pkg": "htop", "name": "htop Monitor", "desc": "Interactive terminal system monitor"},
]


def parse_desktop_file(path):
    """Parse a standard Freedesktop .desktop file into a launchable app metadata dict or None."""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
    except Exception:
        return None
    in_entry = False
    fields = {}
    for raw in lines:
        ln = raw.strip()
        if not ln or ln.startswith("#"):
            continue
        if ln.startswith("["):
            in_entry = (ln == "[Desktop Entry]")
            continue
        if not in_entry or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        k = k.strip()
        if k not in fields:
            fields[k] = v.strip()
    if fields.get("Type", "").lower() != "application":
        return None
    if fields.get("NoDisplay", "").lower() == "true" or fields.get("Hidden", "").lower() == "true":
        return None
    is_term = fields.get("Terminal", "").lower() == "true"
    name = fields.get("Name", "").strip()
    exec_raw = fields.get("Exec", "").strip()
    if not name or not exec_raw:
        return None
    desktop_id = os.path.splitext(os.path.basename(path))[0].strip().lower()
    if not desktop_id or desktop_id in _DESKTOP_SKIP_IDS:
        return None
    exec_clean = _DESKTOP_FIELD_CODES_RE.sub("", exec_raw).strip()
    cats = [c.strip() for c in fields.get("Categories", "").split(";") if c.strip()]
    pkg_name = (fields.get("X-PinhOS-Pkg") or desktop_id.replace("pinhos-apt-", "", 1)).strip().lower()
    return {
        "id": f"deb_{re.sub(r'[^a-z0-9_-]', '_', pkg_name)[:36]}",
        "desktop_id": desktop_id,
        "name": name[:36],
        "desc": (fields.get("Comment") or fields.get("GenericName") or ("Debian Terminal App" if is_term else "Debian Native App"))[:80],
        "exec": exec_clean,
        "terminal": is_term,
        "categories": cats[:4],
        "path": path,
        "source": "debian",
        "pkg": pkg_name,
    }


def discover_native_desktop_apps(search_dirs=None):
    """Discover installed Debian GUI apps from Freedesktop .desktop directories."""
    dirs = search_dirs if search_dirs is not None else [
        "/usr/share/applications",
        os.path.expanduser("~/.local/share/applications"),
    ]
    seen = {}
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for fp in sorted(glob.glob(os.path.join(d, "*.desktop"))):
            meta = parse_desktop_file(fp)
            if meta is not None and meta["id"] not in seen:
                seen[meta["id"]] = meta
    return sorted(seen.values(), key=lambda x: x["name"].lower())


def _dpkg_installed_set(pkgs, runner=None):
    if not pkgs:
        return set()
    run = runner or _default_run
    rc, out, _ = run(["dpkg-query", "-W", "-f=${Package}\t${Status}\n"] + list(pkgs), timeout=6)
    installed = set()
    for line in (out or "").splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and "install ok installed" in parts[1]:
            installed.add(parts[0].strip())
    return installed


def apt_search_packages(query="", runner=None):
    """Search Debian APT repositories or return curated featured apps with live installed status."""
    run = runner or _default_run
    q = str(query or "").strip()
    if not q:
        inst = _dpkg_installed_set([a["pkg"] for a in FEATURED_DEBIAN_APPS], runner=run)
        items = [dict(a, installed=(a["pkg"] in inst)) for a in FEATURED_DEBIAN_APPS]
        return {"ok": True, "query": "", "featured": True, "packages": items}
    if len(q) > 64 or any(c in q for c in (";", "&", "|", "`", "$", "\n", "\r")):
        return {"ok": False, "packages": [], "error": "Invalid search query"}
    rc, out, err = run(["apt-cache", "search", "--names-only", q], timeout=10)
    if rc != 0 or not out.strip():
        rc, out, err = run(["apt-cache", "search", q], timeout=10)
    if rc != 0:
        return {"ok": False, "packages": [], "error": (err.strip() or "apt-cache unavailable")[-160:]}
    raw_items = []
    for line in out.splitlines()[:24]:
        if " - " not in line:
            continue
        pkg, desc = line.split(" - ", 1)
        pkg = pkg.strip()
        if not _APT_PKG_RE.match(pkg):
            continue
        raw_items.append({"pkg": pkg, "name": pkg, "desc": desc.strip()[:96]})
    inst = _dpkg_installed_set([x["pkg"] for x in raw_items], runner=run)
    for x in raw_items:
        x["installed"] = x["pkg"] in inst
    return {"ok": True, "query": q, "featured": False, "packages": raw_items}


def resolve_debian_pkg_for_desktop(desktop_path, fallback_pkg="", runner=None):
    """Resolve the real Debian package owning a .desktop file (e.g. org.wireshark.Wireshark.desktop -> wireshark)."""
    fb = str(fallback_pkg or "").strip().lower()
    if desktop_path and os.path.isfile(desktop_path) and desktop_path.startswith("/usr/"):
        run = runner or _default_run
        rc, out, _ = run(["dpkg", "-S", desktop_path], timeout=3)
        if rc == 0 and ":" in out:
            pkg = out.split(":", 1)[0].split(",", 1)[0].strip().lower()
            if _APT_PKG_RE.match(pkg):
                return pkg
    if "." in fb and not _dpkg_installed_set([fb], runner=runner):
        tail = fb.rsplit(".", 1)[-1]
        if _APT_PKG_RE.match(tail):
            return tail
    return fb


def _run_sudo_apt(apt_argv, sudo_password="", timeout=180, runner=None):
    """Run a non-interactive apt-get command with sudo -n or sudo -S (stdin password), signaling needs_sudo cleanly."""
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    pw = str(sudo_password or "")
    base_cmd = ["env", "DEBIAN_FRONTEND=noninteractive"] + list(apt_argv)
    if is_root:
        argv = base_cmd
        stdin_text = None
    elif pw:
        argv = ["sudo", "-S", "-p", ""] + base_cmd
        stdin_text = pw + "\n"
    else:
        argv = ["sudo", "-n"] + base_cmd
        stdin_text = None

    if runner is not None:
        try:
            rc, out, err = runner(argv, timeout=timeout, stdin_text=stdin_text)
        except TypeError:
            rc, out, err = runner(argv, timeout=timeout)
    else:
        rc, out, err = _default_run(argv, timeout=timeout, stdin_text=stdin_text)

    if rc == 0:
        return True, False, ""
    combined = (err or "") + "\n" + (out or "")
    low = combined.lower()
    if any(tok in low for tok in ("password is required", "a terminal is required", "incorrect password", "sorry, try again", "authentication failure")):
        msg = "Incorrect sudo password — try again" if pw else "Administrator (sudo) password required"
        return False, True, msg
    return False, False, (err.strip() or out.strip() or "apt-get failed")[-240:]


def ensure_apt_desktop_entry(pkg, apps_dir=None, runner=None):
    """
    If an APT-installed package (e.g. ministocks, htop) didn't ship a .desktop file,
    locate its primary /usr/bin or /usr/games binary via `dpkg -L` and synthesize a
    Freedesktop .desktop entry under ~/.local/share/applications/ so it appears in the App Drawer.
    """
    p = str(pkg or "").strip().lower()
    if not _APT_PKG_RE.match(p):
        return None
    run = runner or _default_run
    rc, out, _ = run(["dpkg", "-L", p], timeout=6)
    if rc != 0 or not out:
        return None
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    # If package already provides its own .desktop file, no need to synthesize one
    if any(ln.endswith(".desktop") and "/applications/" in ln for ln in lines):
        return None
    bins = [ln for ln in lines if ln.startswith(("/usr/bin/", "/usr/games/")) and ln.count("/") == 3]
    if not bins:
        return None
    # Prefer binary whose lowercase name matches package name
    chosen = next((b for b in bins if os.path.basename(b).lower() == p), bins[0])
    disp_name = os.path.basename(chosen)
    if disp_name.islower():
        disp_name = disp_name.replace("-", " ").replace("_", " ").title()
    dst_dir = apps_dir or os.path.expanduser("~/.local/share/applications")
    os.makedirs(dst_dir, exist_ok=True)
    dst_path = os.path.join(dst_dir, f"pinhos-apt-{p}.desktop")
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={disp_name}\n"
        f"Comment=Debian APT package ({p})\n"
        f"Exec={chosen}\n"
        "Terminal=true\n"
        "Categories=Utility;ConsoleOnly;\n"
        f"X-PinhOS-Pkg={p}\n"
    )
    try:
        with open(dst_path, "w", encoding="utf-8") as f:
            f.write(content)
        return dst_path
    except Exception:
        return None


def remove_apt_desktop_entry(pkg, apps_dir=None):
    p = str(pkg or "").strip().lower()
    if not _APT_PKG_RE.match(p):
        return
    dst_dir = apps_dir or os.path.expanduser("~/.local/share/applications")
    dst_path = os.path.join(dst_dir, f"pinhos-apt-{p}.desktop")
    try:
        if os.path.isfile(dst_path):
            os.unlink(dst_path)
    except Exception:
        pass


def apt_install_package(pkg, sudo_password="", runner=None):
    """Install a validated Debian package via parameterized apt-get (supports sudo password prompt)."""
    p = str(pkg or "").strip().lower()
    if not _APT_PKG_RE.match(p):
        return {"ok": False, "error": f"Invalid Debian package name: {p!r}"}
    ok, needs_sudo, err = _run_sudo_apt(["apt-get", "install", "-y", "--no-install-recommends", p], sudo_password=sudo_password, timeout=180, runner=runner)
    if not ok:
        return {"ok": False, "pkg": p, "needs_sudo": needs_sudo, "error": err}
    if runner is None:
        ensure_apt_desktop_entry(p)
    return {"ok": True, "pkg": p, "message": f"Installed {p}"}


def apt_remove_package(pkg, sudo_password="", runner=None):
    """Remove a validated Debian package via parameterized apt-get (supports sudo password prompt)."""
    p = str(pkg or "").strip().lower()
    if "." in p and runner is None:
        p = resolve_debian_pkg_for_desktop("", fallback_pkg=p)
    if not _APT_PKG_RE.match(p):
        return {"ok": False, "error": f"Invalid Debian package name: {p!r}"}
    ok, needs_sudo, err = _run_sudo_apt(["apt-get", "remove", "-y", p], sudo_password=sudo_password, timeout=120, runner=runner)
    if not ok:
        return {"ok": False, "pkg": p, "needs_sudo": needs_sudo, "error": err}
    if runner is None:
        remove_apt_desktop_entry(p)
    return {"ok": True, "pkg": p, "message": f"Removed {p}"}


def parse_apt_progress_line(line, cur_pct=5):
    """Estimate 0..100 progress percentage and human stage label from a live apt-get output line."""
    s = str(line or "").strip()
    low = s.lower()
    if not s:
        return cur_pct, None
    if "reading package lists" in low:
        return max(cur_pct, 12), "Reading package lists..."
    if "building dependency tree" in low:
        return max(cur_pct, 20), "Resolving dependencies..."
    if low.startswith("get:") or "fetched " in low:
        return min(55, max(cur_pct + 4, 30)), s[:72]
    if "preparing to unpack" in low or "unpacking " in low:
        return min(78, max(cur_pct + 4, 58)), s[:72]
    if "removing " in low:
        return min(75, max(cur_pct + 6, 45)), s[:72]
    if "setting up " in low:
        return min(92, max(cur_pct + 3, 80)), s[:72]
    if "processing triggers" in low:
        return max(cur_pct, 95), "Finalizing system triggers..."
    return cur_pct, None


class AptJobManager:
    """Runs one background non-interactive APT install/remove job with live progress polling."""

    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self._state = {"running": False, "op": "", "pkg": "", "percent": 0, "stage": "", "done": False, "ok": False, "error": "", "needs_sudo": False}

    def status(self):
        with self._lock:
            return dict(self._state)

    def start(self, op, pkg, sudo_password="", desktop_path=""):
        import threading
        op_c = "install" if str(op).lower() == "install" else "remove"
        p = str(pkg or "").strip().lower()
        if op_c == "remove":
            p = resolve_debian_pkg_for_desktop(desktop_path, fallback_pkg=p)
        if not _APT_PKG_RE.match(p):
            return {"ok": False, "error": f"Invalid Debian package name: {p!r}"}
        with self._lock:
            if self._state.get("running"):
                return {"ok": False, "error": f"Another APT job is running ({self._state.get('pkg')})"}

        # Quick upfront sudo validation (<0.3s) so password dialog pops up immediately instead of after spawning
        is_root = hasattr(os, "geteuid") and os.geteuid() == 0
        pw = str(sudo_password or "")
        if not is_root:
            v_argv = ["sudo", "-S", "-p", "", "-v"] if pw else ["sudo", "-n", "-v"]
            rc_v, out_v, err_v = _default_run(v_argv, timeout=5, stdin_text=(pw + "\n") if pw else None)
            if rc_v != 0:
                msg = "Incorrect sudo password — try again" if pw else "Administrator (sudo) password required"
                return {"ok": False, "pkg": p, "needs_sudo": True, "error": msg}

        with self._lock:
            self._state = {
                "running": True, "op": op_c, "pkg": p, "percent": 6,
                "stage": f"Starting {op_c} for {p}...", "done": False, "ok": False, "error": "", "needs_sudo": False,
            }

        def _worker():
            apt_args = ["apt-get", "install", "-y", "--no-install-recommends", p] if op_c == "install" else ["apt-get", "remove", "-y", p]
            base_cmd = ["env", "DEBIAN_FRONTEND=noninteractive"] + apt_args
            if is_root:
                argv = base_cmd
            elif pw:
                argv = ["sudo", "-S", "-p", ""] + base_cmd
            else:
                argv = ["sudo", "-n"] + base_cmd
            last_err = ""
            try:
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE if (not is_root and pw) else subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                if not is_root and pw and proc.stdin is not None:
                    try:
                        proc.stdin.write(pw + "\n")
                        proc.stdin.flush()
                        proc.stdin.close()
                    except Exception:
                        pass
                pct = 8
                for raw_ln in (proc.stdout or []):
                    ln = raw_ln.strip()
                    if ln:
                        last_err = ln
                    pct, stage = parse_apt_progress_line(ln, cur_pct=pct)
                    if stage:
                        with self._lock:
                            self._state["percent"] = pct
                            self._state["stage"] = stage
                rc = proc.wait(timeout=180)
                if rc == 0:
                    if op_c == "install":
                        ensure_apt_desktop_entry(p)
                    else:
                        remove_apt_desktop_entry(p)
                    with self._lock:
                        self._state.update({"running": False, "done": True, "ok": True, "percent": 100, "stage": f"{'Installed' if op_c == 'install' else 'Removed'} {p}!", "error": ""})
                else:
                    with self._lock:
                        self._state.update({"running": False, "done": True, "ok": False, "percent": 100, "stage": "Failed", "error": last_err[-200:] or f"apt-get {op_c} failed"})
            except Exception as exc:
                with self._lock:
                    self._state.update({"running": False, "done": True, "ok": False, "percent": 100, "stage": "Error", "error": str(exc)[-200:]})

        threading.Thread(target=_worker, name="pinhos-apt-job", daemon=True).start()
        return {"ok": True, "started": True, "op": op_c, "pkg": p}


def _dir_size_bytes(root_path, max_files=2500):
    total = 0
    count = 0
    try:
        if os.path.isfile(root_path):
            return os.path.getsize(root_path)
        if not os.path.isdir(root_path):
            return 0
        for dirpath, _dirnames, filenames in os.walk(root_path):
            for fn in filenames:
                count += 1
                if count > max_files:
                    return total
                try:
                    total += os.path.getsize(os.path.join(dirpath, fn))
                except Exception:
                    pass
    except Exception:
        pass
    return total


def get_app_disk_and_pkg_info(app_id, source="builtin", pkg="", path="", runner=None):
    """Return Android-style App Info metrics: version, disk_bytes, data_bytes, section, removable."""
    src = str(source or "builtin").strip().lower()
    aid = str(app_id or "").strip()
    run = runner or _default_run
    info = {
        "version": "",
        "disk_bytes": 0,
        "data_bytes": 0,
        "section": src.title(),
        "removable": src in ("store", "debian"),
    }
    if src == "debian":
        p = str(pkg or aid.replace("deb_", "", 1)).strip().lower()
        if _APT_PKG_RE.match(p):
            rc, out, _ = run(["dpkg-query", "-W", "-f=${Version}\t${Installed-Size}\t${Section}\n", p], timeout=4)
            if rc == 0 and out.strip():
                parts = out.strip().split("\t")
                if len(parts) >= 1 and parts[0]:
                    info["version"] = parts[0].strip()
                if len(parts) >= 2 and parts[1].strip().isdigit():
                    info["disk_bytes"] = int(parts[1].strip()) * 1024
                if len(parts) >= 3 and parts[2]:
                    info["section"] = parts[2].strip()
    elif src == "store":
        if path and os.path.isfile(path):
            info["disk_bytes"] = _dir_size_bytes(path)
        if aid == "youtube_app":
            prof = os.path.expanduser("~/.local/share/pinhos/webapps/www.youtube.com")
            info["data_bytes"] = _dir_size_bytes(prof)
    return info


# ---------------------------------------------------------------------------
# 15. Power Save Modes (CPU Frequency Governor + Brightness Cap)
# ---------------------------------------------------------------------------
_POWER_MODE_GOVS = {
    "performance": ("performance",),
    "balanced": ("ondemand", "schedutil", "conservative"),
    "power_save": ("powersave", "conservative"),
}


def apply_cpu_power_mode(mode, sys_cpu_root="/sys/devices/system/cpu"):
    """
    Apply Linux cpufreq scaling_governor for PinhOS power modes (performance / balanced / power_save).
    Degrades gracefully when sysfs cpufreq is read-only or absent on dev hosts.
    """
    m = str(mode or "balanced").strip().lower()
    if m not in _POWER_MODE_GOVS:
        return {"ok": False, "error": f"Invalid power mode: {m!r}"}
    prefs = _POWER_MODE_GOVS[m]
    applied_gov = prefs[0]
    updated = 0
    if os.path.isdir(sys_cpu_root):
        for gov_path in sorted(glob.glob(os.path.join(sys_cpu_root, "cpu[0-9]*", "cpufreq", "scaling_governor"))):
            avail_path = os.path.join(os.path.dirname(gov_path), "scaling_available_governors")
            chosen = prefs[0]
            try:
                if os.path.isfile(avail_path):
                    with open(avail_path, "r", encoding="utf-8") as f:
                        avail = set(f.read().split())
                    chosen = next((g for g in prefs if g in avail), prefs[0])
            except Exception:
                pass
            try:
                with open(gov_path, "w", encoding="utf-8") as f:
                    f.write(chosen + "\n")
                applied_gov = chosen
                updated += 1
            except Exception:
                pass
    return {"ok": True, "mode": m, "governor": applied_gov, "cpus_updated": updated}
