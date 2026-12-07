# PinhOS Phase 1 — Abstract Hardware Abstraction Layer (boards/base.py)
# Zero hardcoded pin numbers, bus IDs, or I2C addresses belong in this module.

import time

# Capability bitflags
CAP_DISPLAY      = 1 << 0
CAP_KEYBOARD     = 1 << 1
CAP_POINTER      = 1 << 2
CAP_SDCARD       = 1 << 3
CAP_BATTERY      = 1 << 4
CAP_BACKLIGHT    = 1 << 5
CAP_KB_BACKLIGHT = 1 << 6
CAP_AUDIO        = 1 << 7
CAP_RTC          = 1 << 8
CAP_WIFI         = 1 << 9
CAP_BLE          = 1 << 10
CAP_HIGH_RES     = 1 << 11
CAP_LINUX_HOST   = 1 << 12
CAP_MODERN_UI    = 1 << 13
CAP_FN_LOCK      = 1 << 14

# String alias lookup for board.has_capability("has_wifi" | "is_linux_host" | ...)
_CAP_NAME_MAP = {
    "has_display": CAP_DISPLAY,
    "display": CAP_DISPLAY,
    "has_keyboard": CAP_KEYBOARD,
    "keyboard": CAP_KEYBOARD,
    "has_pointer": CAP_POINTER,
    "pointer": CAP_POINTER,
    "has_sdcard": CAP_SDCARD,
    "sdcard": CAP_SDCARD,
    "has_battery": CAP_BATTERY,
    "battery": CAP_BATTERY,
    "has_backlight": CAP_BACKLIGHT,
    "backlight": CAP_BACKLIGHT,
    "has_kb_backlight": CAP_KB_BACKLIGHT,
    "kb_backlight": CAP_KB_BACKLIGHT,
    "has_audio": CAP_AUDIO,
    "audio": CAP_AUDIO,
    "has_rtc": CAP_RTC,
    "rtc": CAP_RTC,
    "has_wifi": CAP_WIFI,
    "wifi": CAP_WIFI,
    "has_ble": CAP_BLE,
    "ble": CAP_BLE,
    "high_res": CAP_HIGH_RES,
    "has_high_res": CAP_HIGH_RES,
    "is_linux_host": CAP_LINUX_HOST,
    "linux_host": CAP_LINUX_HOST,
    "modern_ui": CAP_MODERN_UI,
    "has_modern_ui": CAP_MODERN_UI,
    "fn_lock": CAP_FN_LOCK,
    "has_fn_lock": CAP_FN_LOCK,
}

# Keyboard modifier bitflags
MOD_NONE  = 0
MOD_SHIFT = 1 << 0
MOD_CTRL  = 1 << 1
MOD_ALT   = 1 << 2
MOD_SYM   = 1 << 3
MOD_META  = 1 << 4

__all__ = [
    "BoardBase",
    "CAP_DISPLAY",
    "CAP_KEYBOARD",
    "CAP_POINTER",
    "CAP_SDCARD",
    "CAP_BATTERY",
    "CAP_BACKLIGHT",
    "CAP_KB_BACKLIGHT",
    "CAP_AUDIO",
    "CAP_RTC",
    "CAP_WIFI",
    "CAP_BLE",
    "CAP_HIGH_RES",
    "CAP_LINUX_HOST",
    "CAP_MODERN_UI",
    "CAP_FN_LOCK",
    "MOD_NONE",
    "MOD_SHIFT",
    "MOD_CTRL",
    "MOD_ALT",
    "MOD_SYM",
    "MOD_META",
    "rgb565",
    "rgb565_swap",
]


def rgb565(r, g, b):
    """Pack 8-bit R, G, B into standard 16-bit RGB565 integer."""
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | ((b & 0xF8) >> 3)


def rgb565_swap(r, g, b):
    """Pack 8-bit R, G, B into byte-swapped 16-bit RGB565 for big-endian SPI DMA."""
    v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | ((b & 0xF8) >> 3)
    return ((v & 0xFF) << 8) | ((v >> 8) & 0xFF)


class BoardBase:
    """
    Abstract Hardware Contract for all PinhOS target boards.
    Subclasses encapsulate all board-specific pins, buses, and peripherals.
    """

    id = "base"
    name = "Abstract PinhOS Board"
    capabilities = 0
    display_width = 320
    display_height = 320
    color_depth = 16

    def __init__(self, config=None):
        self.config = config or {}
        self.initialized = False
        self._input_queue = []
        self._max_queue = 64
        self._modifiers = MOD_NONE
        self._ble_modifiers = MOD_NONE
        self._ble_hid_decoder = None
        self._ble_pump = None
        self._last_pointer = None
        self._backlight_pct = int(self.config.get("lcd_brightness", 80))
        self._kb_backlight_pct = int(self.config.get("kb_brightness", 60))
        self._idle_dim_s = int(self.config.get("idle_dim_s", 120))
        self._dimmed = False
        self._dim_saved_bl = self._backlight_pct
        self._last_activity_ms = self._now_ms()
        self._sd_mounted = False
        self._sd_mount_point = "/sd"
        self._font_name = "default"
        self._font_mv = None

    # --- Lifecycle & Capabilities ---

    def has_capability(self, flag):
        if isinstance(flag, str):
            bit = _CAP_NAME_MAP.get(flag.strip().lower(), 0)
            return bool(self.capabilities & bit) if bit else False
        return bool(self.capabilities & flag)

    def supported_ui_modes(self):
        """Return ordered tuple of UI modes supported by this board."""
        if self.has_capability(CAP_MODERN_UI):
            return ("MODERN", "GUI", "TUI")
        return ("GUI", "TUI")

    def get_system_memory(self):
        """
        Return real OS memory telemetry dict on Linux/high-end hosts, or None on MCUs
        (where callers use MicroPython gc.mem_free()/gc.mem_alloc() SRAM stats).
        """
        return None

    def request_ui_mode_transition(self, target_mode):
        """
        Optional board hook for out-of-process UI mode transitions (e.g. GUI <-> MODERN
        session switch on Linux CM5). Returns True if a session switch was initiated.
        """
        return False

    def init(self):
        """Initialize board peripherals (display, input, RTC, backlights)."""
        self.initialized = True
        return True

    def deinit(self):
        """Release board peripherals cleanly."""
        self.stop_audio()
        self.clear_input()
        self.initialized = False

    def restore_state(self):
        """
        Restore display refresh, LUT palette, audio silence, and input queue
        after a sandboxed app exits or faults.
        """
        self.stop_audio()
        self.clear_input()
        self.recover_refresh()

    # --- Display Contract (320x320 RGB565 / Indexed LUT) ---

    def fill(self, color=0):
        raise NotImplementedError

    def fill_rect(self, x, y, w, h, color):
        raise NotImplementedError

    def rect(self, x, y, w, h, color):
        raise NotImplementedError

    def hline(self, x, y, w, color):
        self.fill_rect(x, y, w, 1, color)

    def vline(self, x, y, h, color):
        self.fill_rect(x, y, 1, h, color)

    def line(self, x0, y0, x1, y1, color):
        # Bresenham fallback if subclass does not override
        dx = abs(x1 - x0)
        dy = -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        while True:
            self.pixel(x0, y0, color)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def pixel(self, x, y, color):
        self.fill_rect(x, y, 1, 1, color)

    def text(self, s, x, y, color=15):
        raise NotImplementedError

    def blit(self, buf, x, y, w, h, fmt="RGB565"):
        """Blit raw pixel buffer (RGB565 or 4-bit indexed) to (x, y, w, h)."""
        raise NotImplementedError

    def set_lut(self, lut):
        """Apply 16-entry RGB565 Look-Up Table for 4-bit native mode."""
        pass

    def reset_default_lut(self):
        """Restore built-in factory 16-entry RGB565 LUT (e.g. for BSOD/Recovery)."""
        self._font_name = "default"
        self._font_mv = None

    def set_font(self, font_name="default", font_mv=None):
        """Set active 6x8 bitmap font ('default', 'bold', 'retro', or custom 570B memoryview)."""
        self._font_name = str(font_name or "default").strip().lower()
        self._font_mv = font_mv
        return self._font_name

    def get_font_name(self):
        return self._font_name

    def show(self):
        """Flush framebuffer to physical display if manual refresh is active."""
        pass

    def stop_refresh(self):
        """Pause background Core 1 DMA refresh (e.g. before SPI/Wi-Fi operations)."""
        pass

    def recover_refresh(self):
        """Resume background Core 1 DMA refresh."""
        pass

    # --- Input Queue Contract (Keyboard & Pointer) ---

    def poll_input(self):
        """Poll hardware keyboard/pointer and enqueue events. Returns new event count."""
        return 0

    def push_event(self, event):
        """Push an input event dict onto the bounded input queue."""
        if not isinstance(event, dict):
            return
        if len(self._input_queue) >= self._max_queue:
            self._input_queue.pop(0)
        self._input_queue.append(event)

    def get_event(self):
        """Pop the next input event dict from the queue, polling hardware first if empty."""
        if self._ble_pump is not None:
            try:
                self._ble_pump()
            except Exception:
                pass
        if not self._input_queue:
            self.poll_input()
        if self._input_queue:
            evt = self._input_queue.pop(0)
            if isinstance(evt, dict) and "modifiers" in evt:
                if evt.get("source") == "ble":
                    self._ble_modifiers = int(evt["modifiers"])
                else:
                    self._modifiers = int(evt["modifiers"])
            return evt
        return None

    def set_ble_pump(self, cb):
        """Register or clear a non-blocking BLE HID report drain callback."""
        self._ble_pump = cb

    def _get_ble_decoder(self):
        if self._ble_hid_decoder is None:
            from boards.hid import BleHidDecoder
            self._ble_hid_decoder = BleHidDecoder()
        return self._ble_hid_decoder

    def push_ble_hid_keyboard(self, report):
        """Normalize a BLE HID keyboard report and enqueue key events via push_event()."""
        dec = self._get_ble_decoder()
        events = dec.decode_keyboard_report(report)
        self._ble_modifiers = dec.modifiers
        for evt in events:
            self.push_event(evt)
        return len(events)

    def push_ble_hid_mouse(self, report):
        """Normalize a BLE HID mouse/trackball report and enqueue pointer delta via push_event()."""
        dec = self._get_ble_decoder()
        evt = dec.decode_mouse_report(report)
        if evt is not None:
            self._last_pointer = evt
            self.push_event(evt)
            return 1
        return 0

    def clear_ble_input(self):
        """Immediately clear any BLE-held modifiers and pressed keys on disconnect."""
        self._ble_modifiers = MOD_NONE
        if self._ble_hid_decoder is not None:
            self._ble_hid_decoder.reset()
        # Drop any pending BLE events whose modifiers might be stale
        if self._input_queue:
            self._input_queue = [
                e for e in self._input_queue
                if not (isinstance(e, dict) and e.get("source") == "ble")
            ]

    def get_last_pointer(self):
        """Return the most recent normalized pointer/trackball event dict or None."""
        return self._last_pointer

    def _now_ms(self):
        return time.ticks_ms() if hasattr(time, "ticks_ms") else int(time.time() * 1000)

    def _diff_ms(self, a, b):
        return time.ticks_diff(a, b) if hasattr(time, "ticks_diff") else int(a - b)

    def set_idle_dim_timeout(self, seconds):
        """Configure idle auto-dim timeout in seconds (0 disables auto-dim) (#98)."""
        self._idle_dim_s = max(0, int(seconds or 0))
        self._last_activity_ms = self._now_ms()
        if self._idle_dim_s == 0 and self._dimmed:
            self.wake_from_dim()

    def wake_from_dim(self):
        """Restore saved backlight brightness immediately when waking from auto-dim (#98)."""
        self._last_activity_ms = self._now_ms()
        if self._dimmed:
            self._dimmed = False
            try:
                self.set_backlight(max(10, int(self._dim_saved_bl)))
            except Exception:
                pass
            return True
        return False

    def check_idle_dim(self, now_ms=None):
        """Dim LCD backlight to 10% after idle_dim_s of inactivity (only if > 10%) (#98)."""
        if self._idle_dim_s <= 0 or self._dimmed:
            return False
        now = self._now_ms() if now_ms is None else int(now_ms)
        if self._diff_ms(now, self._last_activity_ms) >= (self._idle_dim_s * 1000):
            cur = self.get_backlight()
            if cur > 10:
                self._dim_saved_bl = cur
                self._dimmed = True
                try:
                    self.set_backlight(10)
                except Exception:
                    pass
                return True
        return False

    def read_key(self):
        """Return the next key string (e.g. 'UP', 'ENTER', 'F1', 'A') or None.
        Auto-dims after idle_dim_s and wakes+swallows the first keypress when dimmed (#98)."""
        for _ in range(4):
            evt = self.get_event()
            if not evt:
                break
            etype = evt.get("type")
            if etype == "key":
                self._last_activity_ms = self._now_ms()
                if self._dimmed:
                    self.wake_from_dim()
                    return None  # Swallow wake keypress so it never triggers an unintended action
                return evt.get("key")
            if etype == "pointer":
                self._last_pointer = evt
                self._last_activity_ms = self._now_ms()
                if self._dimmed:
                    self.wake_from_dim()
                continue
            break
        self.check_idle_dim()
        return None

    def poll_key(self):
        """Non-blocking key poll returning the next key string or None."""
        return self.read_key()

    def get_modifiers(self):
        """Return active modifier bitmask (MOD_SHIFT | MOD_CTRL | MOD_ALT | MOD_SYM | MOD_META)."""
        return self._modifiers | self._ble_modifiers

    def clear_input(self):
        """Clear queued input events and reset transient modifiers (onboard + BLE)."""
        self._input_queue.clear()
        self._modifiers = MOD_NONE
        self._ble_modifiers = MOD_NONE
        if self._ble_hid_decoder is not None:
            self._ble_hid_decoder.reset()

    # --- SPI microSD Storage Contract ---

    def is_sd_mounted(self, mount_point="/sd"):
        raise NotImplementedError

    def mount_sd(self, mount_point="/sd", retries=3):
        raise NotImplementedError

    def unmount_sd(self, mount_point="/sd"):
        raise NotImplementedError

    def get_sd_stats(self, mount_point="/sd"):
        import os
        if not self.is_sd_mounted(mount_point):
            return {"mounted": False, "total_kb": 0, "free_kb": 0}
        try:
            st = os.statvfs(mount_point)
            block_size = st[0]
            total_kb = (block_size * st[2]) // 1024
            free_kb = (block_size * st[3]) // 1024
            return {"mounted": True, "total_kb": total_kb, "free_kb": free_kb}
        except Exception:
            return {"mounted": True, "total_kb": 0, "free_kb": 0}

    # --- Power & Battery Telemetry Contract ---

    def get_battery(self):
        """
        Return battery status dictionary:
        {"percent": int(0..100), "voltage_mv": int, "charging": bool, "present": bool}
        """
        return {
            "percent": 100,
            "voltage_mv": 4200,
            "charging": False,
            "present": False,
        }

    # --- PWM Backlight Contract (0..100%) ---

    def set_backlight(self, percent):
        self._backlight_pct = max(0, min(100, int(percent)))
        return True

    def get_backlight(self):
        return self._backlight_pct

    def set_kb_backlight(self, percent):
        self._kb_backlight_pct = max(0, min(100, int(percent)))
        return True

    def get_kb_backlight(self):
        return self._kb_backlight_pct

    # --- Audio / Buzzer Contract ---

    def beep(self, freq=1200, duration_ms=20, volume=50):
        return False

    def play_audio(self, path):
        """Start non-blocking chunked PCM WAV playback from SD path. Returns True on success."""
        return False

    def step_audio(self):
        """Cooperatively feed one pre-allocated PCM chunk to PWM audio. Returns True while playing."""
        return False

    def stop_audio(self):
        pass

    def audio_playing(self):
        """Return True if a non-blocking audio stream is currently active."""
        return False

    def audio_status(self):
        """Return compact dict with playback state, elapsed/total seconds, and last error."""
        return {"playing": False, "pos_s": 0, "dur_s": 0, "rate": 0, "ch": 0, "bits": 0, "error": ""}

    # --- RTC & System Telemetry Contract ---

    def get_rtc_datetime(self):
        """Return 8-tuple (year, month, day, weekday, hour, minute, second, subseconds)."""
        try:
            import machine
            return machine.RTC().datetime()
        except Exception:
            t = time.localtime()
            return (t[0], t[1], t[2], t[6], t[3], t[4], t[5], 0)

    def set_rtc_datetime(self, dt_tuple):
        try:
            import machine
            machine.RTC().datetime(dt_tuple)
            return True
        except Exception:
            return False

    def get_timestamp_str(self, short=False):
        try:
            dt = self.get_rtc_datetime()
            # machine.RTC().datetime() -> (year, month, day, weekday, hour, minute, second, sub)
            if short:
                return "{:02d}:{:02d}:{:02d}".format(dt[4], dt[5], dt[6])
            return "{:04d}-{:02d}-{:02d} {:02d}:{:02d}:{:02d}".format(
                dt[0], dt[1], dt[2], dt[4], dt[5], dt[6]
            )
        except Exception:
            return "00:00:00" if short else "2026-01-01 00:00:00"

    def get_cpu_temp_c(self):
        return 28.0

    def get_cpu_freq_mhz(self):
        """Return active CPU clock frequency in MHz."""
        try:
            import machine
            return int(machine.freq() // 1000000)
        except Exception:
            return int(self.config.get("cpu_freq_mhz", 150))

    def capture_screenshot(self, path=None):
        """Capture framebuffer screenshot via board driver and return saved path or None."""
        if hasattr(self, "screenshot"):
            return self.screenshot(path=path)
        return None

    def reboot(self):
        """Persist RTC state if mounted and perform a clean hardware reset via board HAL."""
        try:
            from core.config import save_rtc_state
            save_rtc_state(self)
        except Exception:
            pass
        try:
            import machine
            machine.reset()
        except Exception:
            pass

    # --- Read-only Bus Diagnostics (Phase 3 field tools: hwinfo / i2cscan) ---

    def i2c_scan(self):
        """Return a sorted list of responding 7-bit I2C addresses (read-only probe)."""
        return []

    def get_i2c_known(self):
        """Return {addr: label} for board-known I2C peripherals (labels live in boards/)."""
        return {}

    def get_bus_info(self):
        """Return a dict summarising bus/peripheral state: {'i2c': bool, 'uart': bool, 'sd': bool}."""
        return {"i2c": False, "uart": False, "sd": bool(self._sd_mounted)}

    def open_aux_uart(self, baud=115200, bits=8, parity=None, stop=1):
        """Open auxiliary field UART (never UART0 COM4 REPL). Subclasses override."""
        return None

    def close_aux_uart(self):
        """Close auxiliary field UART if open."""
        pass

    def ensure_serial_repl(self):
        """Ensure board serial REPL bridge (dupterm) is active. Subclasses override."""
        return None

    def set_serial_link(self, enabled):
        """Enable or lock the board's host serial link (COM4 UART0 dupterm). Subclasses override."""
        return bool(enabled)

    def serial_print(self, *args):
        """Write diagnostic line to board serial console cleanly."""
        print(" ".join(str(a) for a in args))
