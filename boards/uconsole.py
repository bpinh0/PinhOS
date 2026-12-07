# PinhOS — ClockworkPi uConsole (Raspberry Pi CM5) Hardware Abstraction Layer (boards/uconsole.py)
# Target: Raspberry Pi CM5 running lightweight Linux + MicroPython `unix` port.
# Physical display: 1280x720 IPS panel (configurable integer scaling: 1x=1280x720, 2x=640x360, 3x=426x240).
# All Linux-specific /dev/fb0, SDL2, evdev, sysfs, and ALSA calls are strictly isolated here
# and in boards/_uconsole_display.py & boards/_uconsole_input.py.

import array
import gc
import os
import struct
import sys
import time

try:
    import framebuf
except Exception:
    framebuf = None

from boards.base import (
    BoardBase,
    CAP_DISPLAY,
    CAP_KEYBOARD,
    CAP_POINTER,
    CAP_SDCARD,
    CAP_BATTERY,
    CAP_BACKLIGHT,
    CAP_KB_BACKLIGHT,
    CAP_AUDIO,
    CAP_RTC,
    CAP_WIFI,
    CAP_BLE,
    CAP_HIGH_RES,
    CAP_LINUX_HOST,
    CAP_MODERN_UI,
    MOD_NONE,
    rgb565_swap,
)
from boards._uconsole_display import (
    GS4SoftwareCanvas,
    create_display_backend,
)
from boards._uconsole_input import UConsoleInputBackend

PHYSICAL_WIDTH = 1280
PHYSICAL_HEIGHT = 720
DEFAULT_SCALE = 2  # 640x360 crisp 2x integer-scaled logical canvas on 5" 1280x720 IPS panel


def _feed_wdt():
    try:
        w = sys.modules.get("__pinhos_wdt__")
        if w is not None:
            w.feed()
    except Exception:
        pass


def _mkdir_p(path):
    if not path:
        return
    norm = str(path).replace("\\", "/").rstrip("/")
    if not norm:
        return
    parts = norm.split("/")
    cur = "/" if norm.startswith("/") else ""
    for part in parts:
        if not part:
            continue
        cur = (cur.rstrip("/") + "/" + part) if cur else part
        try:
            os.mkdir(cur)
        except OSError:
            pass


def _build_default_lut():
    """Precompute 16-entry RGB565 LUT matching PinhOS Obsidian Amber / Cyber Amber indices."""
    return array.array("H", [
        rgb565_swap(9, 10, 13),      # 0: Obsidian bg (#090A0D)
        rgb565_swap(17, 19, 24),     # 1: Surface (#111318)
        rgb565_swap(38, 43, 54),     # 2: Border (#262B36)
        rgb565_swap(245, 158, 11),   # 3: Amber accent (#F59E0B)
        rgb565_swap(9, 10, 13),      # 4: Accent fg
        rgb565_swap(245, 158, 11),   # 5: Sel bg
        rgb565_swap(142, 149, 165),  # 6: Text muted
        rgb565_swap(9, 10, 13),      # 7: Sel fg
        rgb565_swap(24, 27, 34),     # 8: Surface alt
        rgb565_swap(239, 68, 68),    # 9: Error red (#EF4444)
        rgb565_swap(16, 185, 129),   # 10: OK emerald (#10B981)
        rgb565_swap(245, 158, 11),   # 11: Warn amber (#F59E0B)
        rgb565_swap(245, 158, 11),   # 12: Header bg
        rgb565_swap(245, 158, 11),   # 13: Focus border
        rgb565_swap(0, 229, 255),    # 14: Info cyan
        rgb565_swap(244, 245, 247),  # 15: Primary text (#F4F5F7)
    ])


def _resolve_scale(config):
    raw = None
    if isinstance(config, dict) and "display_scale" in config:
        raw = config.get("display_scale")
    elif hasattr(os, "getenv"):
        try:
            raw = os.getenv("PINHOS_UCONSOLE_SCALE")
        except Exception:
            raw = None
    try:
        sc = int(raw) if raw is not None and str(raw).strip() != "" else DEFAULT_SCALE
    except Exception:
        sc = DEFAULT_SCALE
    return max(1, min(4, sc))


def _resolve_storage_root(config):
    if isinstance(config, dict) and config.get("storage_root"):
        return str(config["storage_root"]).rstrip("/") or "/"
    if hasattr(os, "getenv"):
        try:
            env_root = (os.getenv("PINHOS_ROOT") or "").strip()
            if env_root:
                return env_root.rstrip("/") or "/"
            home = (os.getenv("HOME") or "").strip()
            if home:
                return home.rstrip("/") + "/.local/share/pinhos"
        except Exception:
            pass
    return "/var/lib/pinhos"


class UConsoleBoard(BoardBase):
    """
    Hardware Abstraction Layer for ClockworkPi uConsole (Raspberry Pi CM5 + Linux + MicroPython unix).
    """

    id = "uconsole"
    name = "ClockworkPi uConsole (RPi CM5)"
    capabilities = (
        CAP_DISPLAY
        | CAP_KEYBOARD
        | CAP_POINTER
        | CAP_SDCARD
        | CAP_BATTERY
        | CAP_BACKLIGHT
        | CAP_KB_BACKLIGHT
        | CAP_AUDIO
        | CAP_RTC
        | CAP_WIFI
        | CAP_BLE
        | CAP_HIGH_RES
        | CAP_LINUX_HOST
        | CAP_MODERN_UI
    )
    physical_width = PHYSICAL_WIDTH
    physical_height = PHYSICAL_HEIGHT
    display_width = PHYSICAL_WIDTH // DEFAULT_SCALE
    display_height = PHYSICAL_HEIGHT // DEFAULT_SCALE
    color_depth = 16

    def __init__(self, config=None):
        super().__init__(config)
        self.display_scale = _resolve_scale(self.config)
        # Ensure even logical width for GS4_HMSB nibble alignment (1x=1280x720, 2x=640x360, 3x=426x240)
        lw = (self.physical_width // self.display_scale) & ~1
        lh = self.physical_height // self.display_scale
        self.display_width = max(160, lw)
        self.display_height = max(120, lh)

        self.storage_root = _resolve_storage_root(self.config)
        self.SCREENSHOT_DIR = self.storage_root + "/screenshots"
        self._sd_mount_point = self.storage_root
        self._sysfs_root = str(self.config.get("sysfs_root", "/sys")).rstrip("/")
        self._proc_root = str(self.config.get("proc_root", "/proc")).rstrip("/")
        self._fb_path = str(self.config.get("fb_path", "/dev/fb0"))
        self._switch_script = self.config.get("switch_ui_mode_script")
        self._last_cpu_stat = None
        self.pending_mode_transition = None

        self._lut = _build_default_lut()
        self._fb_buf = None
        self._fb = None
        self._display_backend = None
        self._input_backend = None
        self._bat_cache = {
            "percent": 100,
            "voltage_mv": 4100,
            "current_ma": 0,
            "charging": False,
            "present": False,
        }
        self._last_bat_ms = 0
        self._audio_proc = None
        self.last_screenshot = None
        self.pending_screenshot = None

    def init(self):
        """Initialize GS4_HMSB canvas, Linux display backend, evdev/stdin input, and font."""
        virtual = bool(self.config.get("virtual_only", False))
        stride = (self.display_width + 1) // 2
        if self._fb is None:
            gc.collect()
            self._fb_buf = bytearray(stride * self.display_height)
            if framebuf is not None:
                self._fb = framebuf.FrameBuffer(
                    self._fb_buf, self.display_width, self.display_height, framebuf.GS4_HMSB
                )
            else:
                self._fb = GS4SoftwareCanvas(self._fb_buf, self.display_width, self.display_height)

        # Display flush backend (fbdev / sdl2 / null)
        if self._display_backend is None:
            be_mode = "null" if virtual else str(self.config.get("display_backend", "auto"))
            self._display_backend = create_display_backend(
                mode=be_mode,
                width=self.physical_width,
                height=self.physical_height,
                fb_path=self._fb_path,
                mock_fb_buf=self.config.get("mock_fb_buf"),
                mock_fb_bpp=int(self.config.get("mock_fb_bpp", 16)),
            )

        # Input backend (evdev keyboard + trackball, with stdin/termios fallback)
        if self._input_backend is None:
            self._input_backend = UConsoleInputBackend(
                device_paths=self.config.get("evdev_paths"),
                trackball_threshold=int(self.config.get("trackball_threshold", 6)),
                trackball_deadzone=int(self.config.get("trackball_deadzone", 0)),
                emit_pointer=self.has_capability(CAP_POINTER),
                pointer_w=self.display_width,
                pointer_h=self.display_height,
                enable_stdin_fallback=bool(self.config.get("stdin_fallback", True)),
                virtual_only=virtual,
            )
            self._input_backend.open()

        # Load PinhOS 6x8 bitmap font
        if self._font_mv is None:
            try:
                from ui.fonts import FONT_DEFAULT
                self._font_mv = memoryview(FONT_DEFAULT)
            except Exception:
                self._font_mv = None

        self.set_backlight(self._backlight_pct)
        self.clear_input()
        self.initialized = True
        return True

    def deinit(self):
        if self._input_backend is not None:
            self._input_backend.close()
            self._input_backend = None
        if self._display_backend is not None:
            self._display_backend.close()
            self._display_backend = None
        super().deinit()

    def restore_state(self):
        super().restore_state()
        self.set_lut(self._lut)

    # --- Display Primitives (4bpp Indexed LUT -> Integer-Scaled /dev/fb0 or SDL2 Flush) ---

    def set_lut(self, lut):
        if lut is not None and len(lut) >= 16:
            for i in range(16):
                self._lut[i] = lut[i]

    def reset_default_lut(self):
        """Reset 16-entry LUT to safe factory colors (4=BSOD Blue, 15=White, 3=Amber, 10=Green)."""
        self._font_name = "default"
        try:
            from ui.fonts import FONT_DEFAULT
            self._font_mv = memoryview(FONT_DEFAULT)
        except Exception:
            self._font_mv = None
        self._lut = _build_default_lut()
        self._lut[4] = rgb565_swap(0, 68, 170)

    def fill(self, color=0):
        if self._fb is not None:
            self._fb.fill(int(color) & 0x0F)

    def fill_rect(self, x, y, w, h, color):
        if self._fb is not None:
            self._fb.fill_rect(int(x), int(y), int(w), int(h), int(color) & 0x0F)

    def rect(self, x, y, w, h, color):
        if self._fb is not None:
            self._fb.rect(int(x), int(y), int(w), int(h), int(color) & 0x0F)

    def hline(self, x, y, w, color):
        if self._fb is not None:
            self._fb.hline(int(x), int(y), int(w), int(color) & 0x0F)

    def vline(self, x, y, h, color):
        if self._fb is not None:
            self._fb.vline(int(x), int(y), int(h), int(color) & 0x0F)

    def line(self, x0, y0, x1, y1, color):
        if self._fb is not None:
            self._fb.line(int(x0), int(y0), int(x1), int(y1), int(color) & 0x0F)

    def pixel(self, x, y, color):
        if self._fb is not None:
            self._fb.pixel(int(x), int(y), int(color) & 0x0F)

    def text(self, s, x, y, color=15):
        if self._fb is None:
            return
        text_str = str(s)
        if self._font_mv is not None:
            from ui.fonts import draw_text_6x8
            draw_text_6x8(self._fb, text_str, int(x), int(y), int(color) & 0x0F, self._font_mv)
            return
        self._fb.text(text_str, int(x), int(y), int(color) & 0x0F)

    def blit(self, buf, x, y, w, h, fmt="RGB565"):
        if self._fb is None:
            return False
        try:
            if framebuf is not None and isinstance(self._fb, framebuf.FrameBuffer):
                if isinstance(buf, framebuf.FrameBuffer):
                    self._fb.blit(buf, int(x), int(y))
                else:
                    fb_src = framebuf.FrameBuffer(buf, int(w), int(h), framebuf.GS4_HMSB)
                    self._fb.blit(fb_src, int(x), int(y))
                return True
            if isinstance(self._fb, GS4SoftwareCanvas):
                self._fb.blit(buf, int(x), int(y), int(w), int(h))
                return True
            return False
        except Exception:
            return False

    def show(self):
        """Flush 4bpp canvas to active Linux display backend (/dev/fb0 or SDL2) with integer scaling."""
        if self._display_backend is None or self._fb_buf is None:
            return
        self._display_backend.flush(
            self._fb_buf,
            self.display_width,
            self.display_height,
            self._lut,
            scale=self.display_scale,
        )

    # --- Input Queue (evdev Keyboard + Trackball + stdin Fallback) ---

    def poll_input(self):
        count = 0
        if self._display_backend is not None and hasattr(self._display_backend, "poll_events"):
            sdl_evts = self._display_backend.poll_events(scale=self.display_scale)
            for evt in sdl_evts:
                if evt.get("type") == "pointer":
                    self._last_pointer = evt
                if "modifiers" in evt:
                    self._modifiers = int(evt["modifiers"])
                self.push_event(evt)
                count += 1
        if self._input_backend is None:
            return count
        events = self._input_backend.poll()
        if events:
            self._modifiers = self._input_backend.decoder.modifiers
        for evt in events:
            if evt.get("type") == "pointer":
                self._last_pointer = evt
            self.push_event(evt)
            count += 1
        return count

    def poll_key(self):
        _feed_wdt()
        return self.read_key()

    def inject_evdev_bytes(self, data, event_size=None):
        """Decode raw Linux evdev bytes and enqueue normalized PinhOS events (testing/IPC helper)."""
        if self._input_backend is None:
            return 0
        events = self._input_backend.decoder.decode_raw_bytes(data, event_size=event_size)
        self._modifiers = self._input_backend.decoder.modifiers
        for evt in events:
            if evt.get("type") == "pointer":
                self._last_pointer = evt
            self.push_event(evt)
        return len(events)

    def inject_stdin_bytes(self, data):
        """Decode raw stdin/ANSI bytes and enqueue normalized PinhOS events (testing/SSH helper)."""
        if self._input_backend is None:
            return 0
        events = self._input_backend.stdin_decoder.decode_bytes(data)
        for evt in events:
            self.push_event(evt)
        return len(events)

    def clear_input(self):
        if self._input_backend is not None:
            self._input_backend.decoder.reset()
        super().clear_input()

    # --- Linux Storage Root (Maps /sd/pinhos -> $PINHOS_ROOT or ~/.local/share/pinhos) ---

    def is_sd_mounted(self, mount_point="/sd"):
        if self._sd_mounted:
            return True
        try:
            os.listdir(self.storage_root)
            self._sd_mounted = True
            return True
        except Exception:
            return False

    def mount_sd(self, mount_point="/sd", retries=3):
        try:
            _mkdir_p(self.storage_root)
            self._sd_mounted = True
            self._sd_mount_point = self.storage_root
            return True
        except Exception:
            return False

    def unmount_sd(self, mount_point="/sd"):
        self._sd_mounted = False
        return True

    def get_sd_stats(self, mount_point="/sd"):
        if not self.is_sd_mounted(mount_point):
            return {"mounted": False, "total_kb": 0, "free_kb": 0}
        try:
            if hasattr(os, "statvfs"):
                st = os.statvfs(self.storage_root)
                block_size = st[0]
                total_kb = (block_size * st[2]) // 1024
                free_kb = (block_size * st[3]) // 1024
                return {"mounted": True, "total_kb": total_kb, "free_kb": free_kb}
        except Exception:
            pass
        return {"mounted": True, "total_kb": 0, "free_kb": 0}

    # --- Linux sysfs Power, Thermal, CPU Freq & Backlight Telemetry ---

    def _read_sysfs_text(self, rel_path):
        full_path = self._sysfs_root + "/" + rel_path.lstrip("/")
        try:
            with open(full_path, "r") as f:
                return f.read().strip()
        except Exception:
            return None

    def get_battery(self, force=False):
        """
        Read CM5 / AXP228 PMIC telemetry from <sysfs_root>/class/power_supply/*.
        Returns {"percent": int, "voltage_mv": int, "current_ma": int, "charging": bool, "present": bool}.
        """
        now = self._now_ms()
        if (not force) and self._last_bat_ms != 0 and self._diff_ms(now, self._last_bat_ms) < 3000:
            return dict(self._bat_cache)
        self._last_bat_ms = now

        ps_dir = self._sysfs_root + "/class/power_supply"
        try:
            names = sorted(os.listdir(ps_dir))
        except Exception:
            return dict(self._bat_cache)

        # Prefer AXP228 battery or BAT* device with a capacity node
        chosen = None
        for name in names:
            cap_txt = self._read_sysfs_text("class/power_supply/{}/capacity".format(name))
            if cap_txt is not None:
                if "axp" in name.lower() or "bat" in name.lower():
                    chosen = name
                    break
                if chosen is None:
                    chosen = name

        if chosen is None:
            return dict(self._bat_cache)

        pfx = "class/power_supply/" + chosen
        cap_s = self._read_sysfs_text(pfx + "/capacity")
        status_s = (self._read_sysfs_text(pfx + "/status") or "").lower()
        volt_s = self._read_sysfs_text(pfx + "/voltage_now")
        curr_s = self._read_sysfs_text(pfx + "/current_now")

        try:
            pct = max(0, min(100, int(cap_s))) if cap_s is not None else 100
        except Exception:
            pct = 100

        try:
            mv = int(volt_s) // 1000 if volt_s is not None else 4100
        except Exception:
            mv = 4100

        try:
            ma = int(curr_s) // 1000 if curr_s is not None else 0
        except Exception:
            ma = 0

        self._bat_cache = {
            "percent": pct,
            "voltage_mv": mv,
            "current_ma": ma,
            "charging": (status_s == "charging"),
            "present": True,
        }
        return dict(self._bat_cache)

    def get_cpu_temp_c(self):
        """Read CM5 SoC temperature from <sysfs_root>/class/thermal/thermal_zone0/temp."""
        raw = self._read_sysfs_text("class/thermal/thermal_zone0/temp")
        if raw is not None:
            try:
                val = int(raw)
                return round(val / 1000.0, 1) if val > 200 else float(val)
            except Exception:
                pass
        return 35.0

    def get_cpu_freq_mhz(self):
        """Read CM5 CPU frequency from sysfs cpufreq scaling_cur_freq (kHz -> MHz)."""
        raw = self._read_sysfs_text("devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
        if raw is not None:
            try:
                khz = int(raw)
                if khz > 0:
                    return khz // 1000
            except Exception:
                pass
        return int(self.config.get("cpu_freq_mhz", 2400))

    def get_system_memory(self):
        """
        Parse real Linux RAM & swap telemetry from <proc_root>/meminfo.
        Returns dict with total_kb, free_kb, used_kb, used_pct, swap_total_kb, swap_used_kb, swap_pct.
        """
        meminfo_path = self._proc_root + "/meminfo"
        vals = {}
        try:
            with open(meminfo_path, "r") as f:
                for line in f:
                    if ":" not in line:
                        continue
                    k, rest = line.split(":", 1)
                    parts = rest.strip().split()
                    if parts:
                        try:
                            vals[k.strip()] = int(parts[0])
                        except Exception:
                            pass
        except Exception:
            return None

        total_kb = int(vals.get("MemTotal", 0))
        if total_kb <= 0:
            return None
        avail_kb = int(vals.get("MemAvailable", vals.get("MemFree", 0)))
        avail_kb = max(0, min(total_kb, avail_kb))
        used_kb = max(0, total_kb - avail_kb)
        used_pct = max(0, min(100, (used_kb * 100) // total_kb))

        swap_total = int(vals.get("SwapTotal", 0))
        swap_free = int(vals.get("SwapFree", 0))
        swap_used = max(0, swap_total - swap_free)
        swap_pct = max(0, min(100, (swap_used * 100) // swap_total)) if swap_total > 0 else 0

        return {
            "total_kb": total_kb,
            "free_kb": avail_kb,
            "used_kb": used_kb,
            "used_pct": used_pct,
            "swap_total_kb": swap_total,
            "swap_used_kb": swap_used,
            "swap_pct": swap_pct,
            "is_linux_ram": True,
        }

    def get_cpu_usage_pct(self):
        """Compute instantaneous Linux CPU busy percentage from <proc_root>/stat."""
        stat_path = self._proc_root + "/stat"
        try:
            with open(stat_path, "r") as f:
                line = f.readline()
            if not line.startswith("cpu "):
                return 0
            nums = [int(x) for x in line.split()[1:9]]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            total = sum(nums)
            prev = self._last_cpu_stat
            self._last_cpu_stat = (total, idle)
            if prev is None:
                return 0
            dt = total - prev[0]
            di = idle - prev[1]
            if dt <= 0:
                return 0
            return max(0, min(100, ((dt - di) * 100) // dt))
        except Exception:
            return 0

    def request_ui_mode_transition(self, target_mode):
        """
        Trigger configured Linux UI mode transition hook (scripts/switch_ui_mode.sh).
        Returns True if a transition command was invoked, False if only persisted for next restart.
        """
        mode = str(target_mode or "gui").strip().lower()
        if mode not in ("modern", "gui", "tui"):
            return False
        self.pending_mode_transition = mode
        if self.config.get("virtual_only", False):
            return False
        script = self._switch_script
        if not script:
            try:
                base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                cand = base_dir + "/scripts/switch_ui_mode.sh"
                os.stat(cand)
                script = cand
            except Exception:
                script = None
        if not script:
            return False
        try:
            import subprocess
            subprocess.Popen(["bash", script, mode])
            return True
        except Exception:
            return False

    def get_backlight(self):
        bl_dir = self._sysfs_root + "/class/backlight"
        try:
            names = sorted(os.listdir(bl_dir))
            if names:
                dev = bl_dir + "/" + names[0]
                with open(dev + "/max_brightness", "r") as f:
                    max_b = max(1, int(f.read().strip()))
                with open(dev + "/brightness", "r") as f:
                    cur_b = max(0, int(f.read().strip()))
                pct = max(0, min(100, int(round((cur_b * 100.0) / max_b))))
                self._backlight_pct = pct
                return pct
        except Exception:
            pass
        return self._backlight_pct

    def set_backlight(self, percent):
        self._backlight_pct = max(0, min(100, int(percent)))
        bl_dir = self._sysfs_root + "/class/backlight"
        try:
            names = sorted(os.listdir(bl_dir))
            if names:
                dev = bl_dir + "/" + names[0]
                max_b = 100
                try:
                    with open(dev + "/max_brightness", "r") as f:
                        max_b = max(1, int(f.read().strip()))
                except Exception:
                    max_b = 100
                val = (self._backlight_pct * max_b) // 100
                if self._backlight_pct > 0 and val == 0:
                    val = 1
                with open(dev + "/brightness", "w") as f:
                    f.write(str(val))
        except Exception:
            pass
        return True

    # --- Non-blocking Audio / Beep (ALSA aplay / /dev/dsp with safe silent fallback) ---

    def _synth_beep_pcm(self, freq=1200, duration_ms=20, volume=50, rate=16000):
        """Synthesize compact 16-bit LE mono square-wave PCM bytes."""
        amp = max(200, min(12000, int(volume) * 120))
        half_period = max(2, rate // (2 * max(100, int(freq))))
        n_samples = max(32, min(rate, (rate * max(5, int(duration_ms))) // 1000))
        buf = bytearray(n_samples * 2)
        for i in range(n_samples):
            s = amp if ((i // half_period) & 1) == 0 else -amp
            buf[i * 2] = s & 0xFF
            buf[i * 2 + 1] = (s >> 8) & 0xFF
        return bytes(buf)

    def beep(self, freq=1200, duration_ms=20, volume=50):
        if not self.config.get("sound", True) or self.config.get("virtual_only", False):
            return False
        if getattr(sys, "platform", "") != "linux":
            return False
        pcm = self._synth_beep_pcm(freq=freq, duration_ms=duration_ms, volume=volume, rate=16000)
        # Try non-blocking subprocess aplay first (CPython / MicroPython with subprocess)
        try:
            import subprocess
            proc = subprocess.Popen(
                ["aplay", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if proc.stdin is not None:
                proc.stdin.write(pcm)
                proc.stdin.close()
            self._audio_proc = proc
            return True
        except Exception:
            pass
        # Fallback: direct /dev/dsp if OSS emulation is present
        try:
            fd = os.open("/dev/dsp", getattr(os, "O_WRONLY", 1) | getattr(os, "O_NONBLOCK", 2048))
            try:
                os.write(fd, pcm)
            finally:
                os.close(fd)
            return True
        except Exception:
            return False

    def stop_audio(self):
        proc = self._audio_proc
        self._audio_proc = None
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

    def get_bus_info(self):
        return {
            "i2c": False,
            "uart": False,
            "sd": bool(self._sd_mounted),
            "display_backend": self._display_backend.name if self._display_backend else "none",
            "input_backend": self._input_backend.mode if self._input_backend else "none",
        }

    # --- 4-bit Indexed BMP Screenshots (Ctrl+P & WebPortal Live View) ---

    def get_framebuffer(self):
        return memoryview(self._fb_buf) if self._fb_buf is not None else None

    def _screenshot_path(self):
        try:
            t = time.localtime()
            ts = "{:04d}{:02d}{:02d}_{:02d}{:02d}{:02d}".format(t[0], t[1], t[2], t[3], t[4], t[5])
        except Exception:
            ts = str(int(time.time()) if hasattr(time, "time") else 0)
        return "{}/shot_{}.bmp".format(self.SCREENSHOT_DIR, ts)

    def pop_pending_screenshot(self):
        p = getattr(self, "pending_screenshot", None)
        self.pending_screenshot = None
        return p

    def prune_screenshots(self, keep=5):
        try:
            names = [n for n in os.listdir(self.SCREENSHOT_DIR) if n.startswith("shot_") and n.endswith(".bmp")]
            if len(names) <= int(keep):
                return 0
            names.sort()
            removed = 0
            for old in names[:-int(keep)]:
                try:
                    os.remove(self.SCREENSHOT_DIR + "/" + old)
                    removed += 1
                except OSError:
                    pass
            return removed
        except Exception:
            return 0

    def _build_bmp_header_and_palette(self):
        w, h = self.display_width, self.display_height
        raw_row = (w + 1) // 2
        bmp_stride = (raw_row + 3) & ~3
        data_sz = bmp_stride * h
        file_hdr = struct.pack("<2sIHHI", b"BM", 14 + 40 + 64 + data_sz, 0, 0, 14 + 40 + 64)
        dib_hdr = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 4, 0, data_sz, 2835, 2835, 16, 16)
        pal = bytearray(64)
        for i in range(16):
            e = int(self._lut[i]) & 0xFFFF
            v = ((e & 0xFF) << 8) | (e >> 8)
            r5 = (v >> 11) & 31
            g6 = (v >> 5) & 63
            b5 = v & 31
            pal[i * 4] = (b5 << 3) | (b5 >> 2)
            pal[i * 4 + 1] = (g6 << 2) | (g6 >> 4)
            pal[i * 4 + 2] = (r5 << 3) | (r5 >> 2)
        return file_hdr + dib_hdr + bytes(pal), raw_row, bmp_stride - raw_row

    def screenshot_bytes(self):
        """Return valid 4-bit indexed BMP bytes matching the active display buffer."""
        mv = self.get_framebuffer()
        if mv is None:
            return None
        w, h = self.display_width, self.display_height
        hdr, raw_row, pad_len = self._build_bmp_header_and_palette()
        if len(mv) < raw_row * h:
            return None
        pad = b"\x00" * pad_len
        chunks = [hdr]
        for y in range(h - 1, -1, -1):
            chunks.append(bytes(mv[y * raw_row:(y + 1) * raw_row]))
            if pad_len:
                chunks.append(pad)
        return b"".join(chunks)

    def screenshot_iter(self, path=None, step_rows=32):
        """Cooperative generator streaming a 4-bit indexed BMP matching active display_width x display_height."""
        mv = self.get_framebuffer()
        if mv is None:
            yield None
            return
        w, h = self.display_width, self.display_height
        hdr, raw_row, pad_len = self._build_bmp_header_and_palette()
        if len(mv) < raw_row * h:
            yield None
            return
        if path is None:
            path = self._screenshot_path()
        parent_dir = str(path).replace("\\", "/").rpartition("/")[0]
        if parent_dir:
            _mkdir_p(parent_dir)
        pad = b"\x00" * pad_len
        try:
            f = open(path, "wb")
            try:
                f.write(hdr)
                cnt = 0
                sr = max(8, int(step_rows))
                for y in range(h - 1, -1, -1):
                    _feed_wdt()
                    f.write(mv[y * raw_row:(y + 1) * raw_row])
                    if pad_len:
                        f.write(pad)
                    cnt += 1
                    if cnt >= sr:
                        cnt = 0
                        yield False
            finally:
                f.close()
        except Exception:
            yield None
            return
        self.last_screenshot = path
        self.pending_screenshot = path
        if str(path).replace("\\", "/").rpartition("/")[2].startswith("shot_"):
            self.prune_screenshots(keep=5)
        self.beep(1800, 25)
        yield path

    def screenshot(self, path=None):
        """Save the current screen as a 4-bit indexed BMP (or return BMP bytes if path is False)."""
        if path is False:
            return self.screenshot_bytes()
        res = None
        for res in self.screenshot_iter(path=path, step_rows=64):
            pass
        return res
