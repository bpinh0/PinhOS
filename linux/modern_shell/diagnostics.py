#!/usr/bin/env python3
"""
PinhOS MODERN Structured Logging & Self-Healing Watchdog
(linux/modern_shell/diagnostics.py)
Strictly isolated under linux/modern_shell/ (zero MCU firmware/SRAM footprint).

Provides:
  - Persistent rotating logs (<storage_root>/logs/pinhos_modern.log, 2MB x 3)
  - Client JS error & shell lifecycle event logging
  - Multi-stage ShellWatchdog detecting WebKitGTK / UI stalls and auto-recovering
    (soft WebView reload + focus restore, escalating to clean exit for systemd restart)
"""

import os
import threading
import time

_LOG_LOCK = threading.Lock()
_MAX_LOG_BYTES = 2 * 1024 * 1024
_BACKUP_COUNT = 3


def get_log_path(storage_root=None):
    base = storage_root or os.environ.get("PINHOS_ROOT") or os.path.expanduser("~/.local/share/pinhos")
    log_dir = os.path.join(base, "logs")
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, "pinhos_modern.log")


def _rotate_if_needed(path):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < _MAX_LOG_BYTES:
            return
        for idx in range(_BACKUP_COUNT, 0, -1):
            src = f"{path}.{idx - 1}" if idx > 1 else path
            dst = f"{path}.{idx}"
            if os.path.isfile(src):
                try:
                    os.replace(src, dst)
                except Exception:
                    pass
    except Exception:
        pass


def log_event(component, message, level="INFO", storage_root=None):
    """Write a structured, crash-safe single-line event to the rotating PinhOS MODERN log."""
    path = get_log_path(storage_root)
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    comp = str(component or "shell").strip().upper()[:24]
    msg = str(message or "").replace("\r", " ").replace("\n", " | ")[:800]
    lvl = str(level or "INFO").strip().upper()
    line = f"{ts} [{lvl}] [{comp}] {msg}\n"
    with _LOG_LOCK:
        _rotate_if_needed(path)
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
        except Exception:
            pass


def read_recent_logs(storage_root=None, lines=120):
    """Read the last N lines of pinhos_modern.log safely."""
    path = get_log_path(storage_root)
    n = max(10, min(500, int(lines or 120)))
    if not os.path.isfile(path):
        return {"ok": True, "path": path, "lines": []}
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            all_lines = f.read().splitlines()
        return {"ok": True, "path": path, "lines": all_lines[-n:]}
    except Exception as exc:
        return {"ok": False, "path": path, "lines": [], "error": str(exc)}


class ShellWatchdog:
    """
    Self-healing heartbeat watchdog for PinhOS MODERN.
    - Tracks UI heartbeats (bumped by /api/telemetry and /api/heartbeat).
    - If UI heartbeat stalls > soft_timeout_s while awake -> invokes on_soft_recover()
      (reloads WebKitGTK WebView & restores focus).
    - If stall persists > hard_timeout_s -> invokes on_hard_recover()
      (cleanly exits so systemd Restart=always brings the session back).
    """

    def __init__(
        self,
        soft_timeout_s=25.0,
        hard_timeout_s=55.0,
        poll_interval_s=5.0,
        on_soft_recover=None,
        on_hard_recover=None,
        is_paused_fn=None,
        now_fn=None,
        storage_root=None,
    ):
        self.soft_timeout_s = float(soft_timeout_s)
        self.hard_timeout_s = float(hard_timeout_s)
        self.poll_interval_s = float(poll_interval_s)
        self.on_soft_recover = on_soft_recover
        self.on_hard_recover = on_hard_recover
        self.is_paused_fn = is_paused_fn
        self.now_fn = now_fn or time.monotonic
        self.storage_root = storage_root
        self._last_beat = float(self.now_fn())
        self._soft_fired = False
        self._hard_fired = False
        self.soft_recoveries = 0
        self.hard_recoveries = 0
        self._stop_ev = None
        self._thread = None

    def beat(self):
        self._last_beat = float(self.now_fn())
        self._soft_fired = False
        self._hard_fired = False

    def check_once(self):
        now = float(self.now_fn())
        if callable(self.is_paused_fn):
            try:
                if self.is_paused_fn():
                    self._last_beat = now
                    return "paused"
            except Exception:
                pass
        age = now - self._last_beat
        if age >= self.hard_timeout_s and not self._hard_fired:
            self._hard_fired = True
            self.hard_recoveries += 1
            log_event("watchdog", f"Hard UI stall ({age:.1f}s) — triggering process restart", level="ERROR", storage_root=self.storage_root)
            if callable(self.on_hard_recover):
                try:
                    self.on_hard_recover()
                except Exception:
                    pass
            return "hard_recover"
        if age >= self.soft_timeout_s and not self._soft_fired:
            self._soft_fired = True
            self.soft_recoveries += 1
            log_event("watchdog", f"UI heartbeat stalled ({age:.1f}s) — soft-reloading WebView & focus", level="WARNING", storage_root=self.storage_root)
            if callable(self.on_soft_recover):
                try:
                    self.on_soft_recover()
                except Exception:
                    pass
            return "soft_recover"
        return "ok"

    def status(self):
        age = max(0.0, float(self.now_fn()) - self._last_beat)
        return {
            "healthy": age < self.soft_timeout_s,
            "last_beat_age_s": round(age, 1),
            "soft_recoveries": self.soft_recoveries,
            "hard_recoveries": self.hard_recoveries,
        }

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return True
        self.beat()
        self._stop_ev = threading.Event()
        self._thread = threading.Thread(target=self._run, name="pinhos-watchdog", daemon=True)
        self._thread.start()
        log_event("watchdog", f"Started (soft={self.soft_timeout_s}s, hard={self.hard_timeout_s}s)", storage_root=self.storage_root)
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

    def _run(self):
        while self._stop_ev is not None and not self._stop_ev.wait(self.poll_interval_s):
            self.check_once()
            try:
                ensure_uconsole_kbd_awake(storage_root=self.storage_root)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# ClockworkPi uConsole STM32F103 Keyboard & Trackball (1eaf:0024) USB Guard
# ---------------------------------------------------------------------------
def find_uconsole_kbd_usb_device(sys_usb_root="/sys/bus/usb/devices"):
    """Return sysfs directory path for ClockworkPi uConsole STM32 (1eaf:0024), or None."""
    if not os.path.isdir(sys_usb_root):
        return None
    try:
        for entry in sorted(os.listdir(sys_usb_root)):
            dev_dir = os.path.join(sys_usb_root, entry)
            vid_p = os.path.join(dev_dir, "idVendor")
            pid_p = os.path.join(dev_dir, "idProduct")
            if not (os.path.isfile(vid_p) and os.path.isfile(pid_p)):
                continue
            try:
                with open(vid_p, "r", encoding="utf-8") as f:
                    vid = f.read().strip().lower()
                with open(pid_p, "r", encoding="utf-8") as f:
                    pid = f.read().strip().lower()
                if vid == "1eaf" and pid == "0024":
                    return dev_dir
            except Exception:
                continue
    except Exception:
        pass
    return None


def ensure_uconsole_kbd_awake(sys_usb_root="/sys/bus/usb/devices", storage_root=None):
    """Ensure power/control stays 'on' for uConsole STM32 (1eaf:0024) so USB autosuspend never wedges it."""
    dev_dir = find_uconsole_kbd_usb_device(sys_usb_root=sys_usb_root)
    if not dev_dir:
        return False
    ctrl_p = os.path.join(dev_dir, "power", "control")
    try:
        if os.path.isfile(ctrl_p):
            with open(ctrl_p, "r", encoding="utf-8") as f:
                cur = f.read().strip().lower()
            if cur != "on":
                with open(ctrl_p, "w", encoding="utf-8") as f:
                    f.write("on\n")
                log_event("usb-wd", f"Forced power/control=on for uConsole STM32 ({dev_dir})", storage_root=storage_root)
                return True
    except Exception:
        pass
    return False


def maple_reset_stm32_tty(tty_path="/dev/ttyACM0", storage_root=None):
    """
    Trigger a true hardware NVIC reboot of the ClockworkPi uConsole STM32F103 (1eaf:0024)
    using the exact Leaflabs Maple DTR/RTS + '1EAF' magic sequence (matching upload-reset.c).
    Recovers a frozen built-in keyboard in ~3 seconds without shutting down the CM5.
    """
    if not tty_path or not os.path.exists(tty_path):
        return {"ok": False, "error": f"{tty_path} not present"}
    try:
        import array
        import fcntl
        import termios
    except Exception as exc:
        return {"ok": False, "error": f"POSIX termios unavailable: {exc}"}

    TIOCMGET = getattr(termios, "TIOCMGET", 0x5415)
    TIOCMSET = getattr(termios, "TIOCMSET", 0x5418)
    TIOCM_DTR = getattr(termios, "TIOCM_DTR", 0x002)
    TIOCM_RTS = getattr(termios, "TIOCM_RTS", 0x004)

    fd = None
    old_attr = None
    try:
        fd = os.open(tty_path, os.O_RDWR | getattr(os, "O_NOCTTY", 0))
        old_attr = termios.tcgetattr(fd)
        attr = list(old_attr)
        attr[2] |= termios.CLOCAL | getattr(termios, "CRTSCTS", 0)
        attr[1] = 0
        termios.tcflush(fd, termios.TCIOFLUSH)
        termios.tcsetattr(fd, termios.TCSANOW, attr)

        def _set_line(bit, level):
            buf = array.array("i", [0])
            fcntl.ioctl(fd, TIOCMGET, buf, True)
            if level:
                buf[0] |= bit
            else:
                buf[0] &= ~bit
            fcntl.ioctl(fd, TIOCMSET, buf, True)

        _set_line(TIOCM_RTS, False)
        _set_line(TIOCM_DTR, False)
        _set_line(TIOCM_DTR, True)
        time.sleep(0.05)
        _set_line(TIOCM_DTR, False)
        _set_line(TIOCM_RTS, True)
        _set_line(TIOCM_DTR, True)
        time.sleep(0.05)
        _set_line(TIOCM_DTR, False)
        time.sleep(0.05)
        os.write(fd, b"1EAF")
        log_event("usb-wd", f"Triggered Maple 1EAF hardware reset on {tty_path}", level="WARNING", storage_root=storage_root)
        return {"ok": True, "method": "maple_1eaf_reset", "device": tty_path}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        if fd is not None:
            if old_attr is not None:
                try:
                    termios.tcsetattr(fd, termios.TCSANOW, old_attr)
                except Exception:
                    pass
            try:
                os.close(fd)
            except Exception:
                pass


def reset_uconsole_kbd_usb(sys_usb_root="/sys/bus/usb/devices", tty_path="/dev/ttyACM0", storage_root=None):
    """Attempt a clean hardware reset of the uConsole STM32 (1eaf:0024) keyboard/trackball."""
    import shutil
    import subprocess

    # 1. Preferred: True STM32F103 hardware NVIC reboot via Maple 1EAF sequence on /dev/ttyACM0
    maple_res = maple_reset_stm32_tty(tty_path=tty_path, storage_root=storage_root)
    if maple_res.get("ok"):
        return maple_res

    dev_dir = find_uconsole_kbd_usb_device(sys_usb_root=sys_usb_root)
    if not dev_dir:
        return {"ok": False, "error": maple_res.get("error") or "uConsole STM32 (1eaf:0024) not found on USB bus"}

    ensure_uconsole_kbd_awake(sys_usb_root=sys_usb_root, storage_root=storage_root)
    log_event("usb-wd", f"Resetting uConsole STM32 keyboard/trackball ({dev_dir})", level="WARNING", storage_root=storage_root)

    # 2. Fallback: sysfs authorized 0 -> 1 toggle
    auth_p = os.path.join(dev_dir, "authorized")
    try:
        if os.path.isfile(auth_p) and os.access(auth_p, os.W_OK):
            with open(auth_p, "w", encoding="utf-8") as f:
                f.write("0\n")
            time.sleep(0.25)
            with open(auth_p, "w", encoding="utf-8") as f:
                f.write("1\n")
            return {"ok": True, "method": "sysfs_authorized", "device": dev_dir}
    except Exception:
        pass

    # 3. Fallback: sudo -n usbreset 1eaf:0024
    if shutil.which("usbreset"):
        try:
            is_root = hasattr(os, "geteuid") and os.geteuid() == 0
            argv = ["usbreset", "1eaf:0024"] if is_root else ["sudo", "-n", "usbreset", "1eaf:0024"]
            cp = subprocess.run(argv, capture_output=True, text=True, timeout=6)
            if cp.returncode == 0:
                return {"ok": True, "method": "usbreset", "device": dev_dir}
        except Exception:
            pass

    return {"ok": False, "device": dev_dir, "error": maple_res.get("error") or "Reset requires ttyACM0 permission or udev rule"}
