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
