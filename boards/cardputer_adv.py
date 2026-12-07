# PinhOS — M5Stack Cardputer-Adv Hardware Abstraction Layer (boards/cardputer_adv.py)
# Target: ESP32-S3 (Stamp-S3A), 240x135 ST7789V2 SPI LCD, TCA8418 I2C keyboard,
# ES8311 + I2S audio, SPI microSD, and GPIO 10 battery ADC.
# All Cardputer-Adv pins, buses, and registers are encapsulated strictly inside this module.

import array
import gc
import os
import sys
import time

try:
    import machine
except Exception:
    machine = None

try:
    import framebuf
except Exception:
    framebuf = None

from boards.base import (
    BoardBase,
    CAP_DISPLAY,
    CAP_KEYBOARD,
    CAP_SDCARD,
    CAP_BATTERY,
    CAP_BACKLIGHT,
    CAP_AUDIO,
    CAP_RTC,
    CAP_WIFI,
    CAP_BLE,
    CAP_FN_LOCK,
    MOD_NONE,
    MOD_SHIFT,
    MOD_CTRL,
    MOD_ALT,
    MOD_SYM,
    rgb565_swap,
)

# --- M5Stack Cardputer-Adv Hardware Pin & Bus Definitions (Issue #100) ---
# Display: 240x135 ST7789V2 IPS LCD (SPI1, landscape rotation, 40x53 col/row offsets)
SPI_LCD_BUS    = 1
PIN_LCD_MOSI   = 35
PIN_LCD_SCK    = 36
PIN_LCD_CS     = 37
PIN_LCD_DC     = 34
PIN_LCD_RST    = 33
PIN_LCD_BL     = 38
LCD_BAUDRATE   = 40_000_000
LCD_COL_OFFSET = 40
LCD_ROW_OFFSET = 53

# Keyboard: TCA8418 I2C Matrix Controller (I2C0 addr 0x34) + Physical BtnA (GPIO 0)
I2C_KB_BUS     = 0
PIN_KB_SDA     = 8
PIN_KB_SCL     = 9
I2C_KB_FREQ    = 400_000
TCA8418_ADDR   = 0x34
PIN_BTN_A      = 0

# TCA8418 Registers
REG_TCA_CFG        = 0x01
REG_TCA_INT_STAT   = 0x02
REG_TCA_KEY_LCK_EC = 0x03
REG_TCA_KEY_EVT_A  = 0x04
REG_TCA_KP_GPIO1   = 0x1D
REG_TCA_KP_GPIO2   = 0x1E
REG_TCA_KP_GPIO3   = 0x1F

# Storage: SPI2 microSD Slot
SPI_SD_BUS     = 2
PIN_SD_SCK     = 40
PIN_SD_MISO    = 39
PIN_SD_MOSI    = 14
PIN_SD_CS      = 12
SD_BAUDRATE    = 20_000_000

# Audio: ES8311 I2C Codec (0x18) + I2S Bus
ES8311_I2C_ADDR = 0x18
I2S_AUDIO_BUS   = 0
PIN_I2S_BCLK    = 41
PIN_I2S_WCLK    = 43
PIN_I2S_DOUT    = 42

# Battery Telemetry: GPIO 10 ADC (2x voltage divider)
PIN_BAT_ADC     = 10

# Cardputer-Adv 4x14 QWERTY keymap indexed by TCA8418 (row * 10 + col + 1) or compact lookup.
# Keycode layout: 4 rows (0..3) x 14 columns (0..13), mapped to (unshifted, shifted).
_KEY_MATRIX = (
    # Row 0: ` 1 2 3 4 5 6 7 8 9 0 - = BACKSPACE
    ("`", "~"), ("1", "!"), ("2", "@"), ("3", "#"), ("4", "$"), ("5", "%"), ("6", "^"),
    ("7", "&"), ("8", "*"), ("9", "("), ("0", ")"), ("-", "_"), ("=", "+"), ("BACKSPACE", "BACKSPACE"),
    # Row 1: TAB q w e r t y u i o p [ ] \
    ("TAB", "TAB"), ("q", "Q"), ("w", "W"), ("e", "E"), ("r", "R"), ("t", "T"), ("y", "Y"),
    ("u", "U"), ("i", "I"), ("o", "O"), ("p", "P"), ("[", "{"), ("]", "}"), ("\\", "|"),
    # Row 2: FN SHIFT a s d f g h j k l ; ' ENTER
    ("FN", "FN"), ("SHIFT", "SHIFT"), ("a", "A"), ("s", "S"), ("d", "D"), ("f", "F"), ("g", "G"),
    ("h", "H"), ("j", "J"), ("k", "K"), ("l", "L"), (";", ":"), ("'", '"'), ("ENTER", "ENTER"),
    # Row 3: CTRL OPT ALT z x c v b n m , . / SPACE
    ("CTRL", "CTRL"), ("OPT", "OPT"), ("ALT", "ALT"), ("z", "Z"), ("x", "X"), ("c", "C"), ("v", "V"),
    ("b", "B"), ("n", "N"), ("m", "M"), (",", "<"), (".", ">"), ("/", "?"), ("SPACE", "SPACE"),
)

# Cardputer-Adv Fn + key navigation & F1..F10 layer
_FN_NAV_KEYS = {
    ";": "UP",
    ".": "DOWN",
    ",": "LEFT",
    "/": "RIGHT",
}

_FN_LAYER = {
    ";": "UP",
    ".": "DOWN",
    ",": "LEFT",
    "/": "RIGHT",
    "`": "ESC",
    "BACKSPACE": "ESC",
    "1": "F1",
    "2": "F2",
    "3": "F3",
    "4": "F4",
    "5": "F5",
    "6": "F6",
    "7": "F7",
    "8": "F8",
    "9": "F9",
    "0": "F10",
}


def _feed_wdt():
    try:
        w = sys.modules.get("__pinhos_wdt__")
        if w is not None:
            w.feed()
    except Exception:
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


class CardputerAdvBoard(BoardBase):
    """
    Hardware Abstraction Layer implementation for the M5Stack Cardputer-Adv.
    240x135 landscape ST7789V2 LCD, TCA8418 I2C keyboard, ES8311/I2S audio, SPI SD, GPIO 10 battery.
    """

    id = "cardputer_adv"
    name = "M5Stack Cardputer-Adv (ESP32-S3)"
    capabilities = (
        CAP_DISPLAY
        | CAP_KEYBOARD
        | CAP_SDCARD
        | CAP_BATTERY
        | CAP_BACKLIGHT
        | CAP_AUDIO
        | CAP_RTC
        | CAP_WIFI
        | CAP_BLE
        | CAP_FN_LOCK
    )
    display_width = 240
    display_height = 135
    color_depth = 16

    def __init__(self, config=None):
        super().__init__(config)
        self._lut = _build_default_lut()
        self._fb_buf = None
        self._fb = None
        self._row_buf = None
        self._spi_lcd = None
        self._pin_cs = None
        self._pin_dc = None
        self._pin_rst = None
        self._bl_pwm = None
        self._i2c_kb = None
        self._btn_a = None
        self._btn_a_prev = 1
        self._bat_adc = None
        self._i2s = None
        self._sd_obj = None
        self._fn_held = False
        self.fn_lock = bool(self.config.get("fn_lock", False))
        self._bat_cache = {
            "percent": 100,
            "voltage_mv": 4100,
            "charging": False,
            "present": True,
        }
        self._last_bat_ms = 0

    def init(self):
        """Initialize 240x135 framebuffer/ST7789V2, TCA8418 keyboard, backlight PWM, and battery ADC."""
        virtual = bool(self.config.get("virtual_only", False))
        if framebuf is not None and self._fb is None:
            gc.collect()
            fw = 64 if virtual else self.display_width
            fh = 64 if virtual else self.display_height
            try:
                self._fb_buf = bytearray((fw * fh) // 2)
                self._fb = framebuf.FrameBuffer(self._fb_buf, fw, fh, framebuf.GS4_HMSB)
            except MemoryError:
                gc.collect()
                self._fb_buf = bytearray((64 * 64) // 2)
                self._fb = framebuf.FrameBuffer(self._fb_buf, 64, 64, framebuf.GS4_HMSB)

        if (not virtual) and machine is not None:
            self._init_display_hw()
            self._init_keyboard_hw()
            self._init_power_hw()

        # Load PinhOS compact 6x8 bitmap font so 240px viewport fits 40 cols cleanly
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

    def _init_display_hw(self):
        try:
            self._spi_lcd = machine.SPI(
                SPI_LCD_BUS,
                baudrate=LCD_BAUDRATE,
                polarity=0,
                phase=0,
                sck=machine.Pin(PIN_LCD_SCK),
                mosi=machine.Pin(PIN_LCD_MOSI),
            )
            self._pin_cs = machine.Pin(PIN_LCD_CS, machine.Pin.OUT, value=1)
            self._pin_dc = machine.Pin(PIN_LCD_DC, machine.Pin.OUT, value=1)
            self._pin_rst = machine.Pin(PIN_LCD_RST, machine.Pin.OUT, value=1)
            self._bl_pwm = machine.PWM(machine.Pin(PIN_LCD_BL), freq=1000)
            self._row_buf = bytearray(self.display_width * 2)
            self._st7789_init()
        except Exception:
            self._spi_lcd = None

    def _lcd_cmd(self, cmd, data=None):
        if self._spi_lcd is None:
            return
        self._pin_cs.value(0)
        self._pin_dc.value(0)
        self._spi_lcd.write(bytes([cmd]))
        if data:
            self._pin_dc.value(1)
            self._spi_lcd.write(data)
        self._pin_cs.value(1)

    def _st7789_init(self):
        if self._pin_rst is not None:
            self._pin_rst.value(0)
            time.sleep_ms(20) if hasattr(time, "sleep_ms") else time.sleep(0.02)
            self._pin_rst.value(1)
            time.sleep_ms(50) if hasattr(time, "sleep_ms") else time.sleep(0.05)
        self._lcd_cmd(0x01)  # SWRESET
        time.sleep_ms(50) if hasattr(time, "sleep_ms") else time.sleep(0.05)
        self._lcd_cmd(0x11)  # SLPOUT
        time.sleep_ms(20) if hasattr(time, "sleep_ms") else time.sleep(0.02)
        self._lcd_cmd(0x3A, b"\x55")  # COLMOD: 16-bit RGB565
        self._lcd_cmd(0x36, b"\x70")  # MADCTL: landscape 240x135
        self._lcd_cmd(0x21)           # INVON (IPS panel)
        self._lcd_cmd(0x29)           # DISPON

    def _init_keyboard_hw(self):
        try:
            self._i2c_kb = machine.I2C(
                I2C_KB_BUS,
                sda=machine.Pin(PIN_KB_SDA),
                scl=machine.Pin(PIN_KB_SCL),
                freq=I2C_KB_FREQ,
            )
            # Configure TCA8418 7x8 electrical matrix (R0..R6 x C0..C7) + FIFO enabled
            self._i2c_kb.writeto_mem(TCA8418_ADDR, REG_TCA_KP_GPIO1, b"\x7F")
            self._i2c_kb.writeto_mem(TCA8418_ADDR, REG_TCA_KP_GPIO2, b"\xFF")
            self._i2c_kb.writeto_mem(TCA8418_ADDR, REG_TCA_KP_GPIO3, b"\x00")
            self._i2c_kb.writeto_mem(TCA8418_ADDR, REG_TCA_CFG, b"\x01")
        except Exception:
            self._i2c_kb = None
        try:
            self._btn_a = machine.Pin(PIN_BTN_A, machine.Pin.IN, machine.Pin.PULL_UP)
        except Exception:
            self._btn_a = None

    def _init_power_hw(self):
        try:
            self._bat_adc = machine.ADC(machine.Pin(PIN_BAT_ADC))
            if hasattr(self._bat_adc, "atten") and hasattr(machine.ADC, "ATTN_11DB"):
                self._bat_adc.atten(machine.ADC.ATTN_11DB)
        except Exception:
            self._bat_adc = None

    def restore_state(self):
        """Restore LUT, audio silence, and input state after a sandboxed app exits."""
        self.stop_audio()
        self._fn_held = False
        super().restore_state()
        self.set_lut(self._lut)

    # --- Display Primitives (240x135 4bpp Indexed LUT -> Chunked RGB565 Flush) ---

    def set_lut(self, lut):
        if lut is not None and len(lut) >= 16:
            for i in range(16):
                self._lut[i] = lut[i]

    def reset_default_lut(self):
        self._font_name = "default"
        self._font_mv = None
        self.set_lut(_build_default_lut())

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
        text_str = str(s)
        if self._fb is None:
            return
        if self._font_mv is not None:
            from ui.fonts import draw_text_6x8
            draw_text_6x8(self._fb, text_str, int(x), int(y), int(color) & 0x0F, self._font_mv)
            return
        self._fb.text(text_str, int(x), int(y), int(color) & 0x0F)

    def reset_default_lut(self):
        """Reset 16-entry LUT to safe factory colors (4=BSOD Blue, 15=White, 3=Amber, 10=Green)."""
        self._lut = _build_default_lut()
        self._lut[4] = rgb565_swap(0, 68, 170)

    def blit(self, buf, x, y, w, h, fmt="RGB565"):
        if self._fb is None or framebuf is None:
            return False
        try:
            if isinstance(buf, framebuf.FrameBuffer):
                self._fb.blit(buf, int(x), int(y))
            else:
                fb_src = framebuf.FrameBuffer(buf, int(w), int(h), framebuf.GS4_HMSB)
                self._fb.blit(fb_src, int(x), int(y))
            return True
        except Exception:
            return False

    def show(self):
        """Stream 4bpp indexed framebuffer row-by-row (480 B scratch) to ST7789V2 over SPI."""
        if self._spi_lcd is None or self._fb_buf is None or self._row_buf is None:
            return
        w = self.display_width
        h = self.display_height
        x0 = LCD_COL_OFFSET
        x1 = x0 + w - 1
        y0 = LCD_ROW_OFFSET
        y1 = y0 + h - 1
        self._lcd_cmd(0x2A, bytes([(x0 >> 8) & 0xFF, x0 & 0xFF, (x1 >> 8) & 0xFF, x1 & 0xFF]))
        self._lcd_cmd(0x2B, bytes([(y0 >> 8) & 0xFF, y0 & 0xFF, (y1 >> 8) & 0xFF, y1 & 0xFF]))
        self._pin_cs.value(0)
        self._pin_dc.value(0)
        self._spi_lcd.write(b"\x2C")
        self._pin_dc.value(1)
        lut = self._lut
        src = self._fb_buf
        row = self._row_buf
        stride = w // 2
        for ry in range(h):
            off = ry * stride
            di = 0
            for sx in range(stride):
                px = src[off + sx]
                c0 = lut[(px >> 4) & 0x0F]
                c1 = lut[px & 0x0F]
                # LUT entries are pre-swapped via rgb565_swap() (high byte in low 8 bits)
                row[di] = c0 & 0xFF
                row[di + 1] = (c0 >> 8) & 0xFF
                row[di + 2] = c1 & 0xFF
                row[di + 3] = (c1 >> 8) & 0xFF
                di += 4
            self._spi_lcd.write(row)
        self._pin_cs.value(1)

    def set_fn_lock(self, enabled):
        """Enable or disable Cardputer-only Fn Lock for navigation keys (; . , / -> arrows)."""
        self.fn_lock = bool(enabled)
        if isinstance(self.config, dict):
            self.config["fn_lock"] = self.fn_lock
        return self.fn_lock

    def toggle_fn_lock(self):
        return self.set_fn_lock(not self.fn_lock)

    # --- TCA8418 I2C Keyboard & Modifier Decoding ---

    def decode_tca8418_event(self, raw_byte):
        """
        Decode a single TCA8418 FIFO key-event byte (7x8 electrical matrix -> 4x14 physical):
          bit 7: 1 = pressed, 0 = released
          bits 6..0: 1-based TCA8418 keycode (1..80), row=(c-1)//10 (0..6), col=(c-1)%10 (0..7)
        Returns (key_name, modifiers) or (None, modifiers) for modifier/release events.
        """
        v = int(raw_byte) & 0xFF
        if v == 0:
            return (None, self._modifiers)
        pressed = bool(v & 0x80)
        raw_idx = (v & 0x7F) - 1
        if raw_idx < 0:
            return (None, self._modifiers)
        tca_row = raw_idx // 10
        tca_col = raw_idx % 10
        if tca_row > 6 or tca_col > 7:
            return (None, self._modifiers)
        phys_row = tca_col & 3
        phys_col = (tca_row * 2) + (1 if tca_col >= 4 else 0)
        code = phys_row * 14 + phys_col
        if code < 0 or code >= len(_KEY_MATRIX):
            return (None, self._modifiers)

        unshifted, shifted = _KEY_MATRIX[code]

        # Modifier keys update state on both press and release
        if unshifted == "SHIFT":
            if pressed:
                self._modifiers |= MOD_SHIFT
            else:
                self._modifiers &= ~MOD_SHIFT
            return (None, self._modifiers)
        if unshifted == "CTRL":
            if pressed:
                self._modifiers |= MOD_CTRL
            else:
                self._modifiers &= ~MOD_CTRL
            return (None, self._modifiers)
        if unshifted == "ALT":
            if pressed:
                self._modifiers |= MOD_ALT
            else:
                self._modifiers &= ~MOD_ALT
            return (None, self._modifiers)
        if unshifted in ("FN", "OPT"):
            self._fn_held = pressed
            if pressed:
                self._modifiers |= MOD_SYM
            else:
                self._modifiers &= ~MOD_SYM
            return (None, self._modifiers)

        if not pressed:
            return (None, self._modifiers)

        # Quick hardware shortcut: Fn + TAB toggles Cardputer-only Fn Lock (#130)
        if self._fn_held and unshifted == "TAB":
            self.toggle_fn_lock()
            return (None, self._modifiers)

        # Cardputer-only Fn Lock for navigation keys (; . , /):
        # - fn_lock ON: unheld -> arrow key, Fn held -> inverts back to punctuation
        # - fn_lock OFF: Fn held -> arrow key, unheld -> punctuation
        if unshifted in _FN_NAV_KEYS:
            nav_active = (not self._fn_held) if self.fn_lock else self._fn_held
            if nav_active and not (self._modifiers & MOD_SHIFT):
                return (_FN_NAV_KEYS[unshifted], self._modifiers)
            key_name = shifted if (self._modifiers & MOD_SHIFT) else unshifted
            return (key_name, self._modifiers)

        # Fn layer (ESC, F1..F10)
        if self._fn_held and unshifted in _FN_LAYER:
            return (_FN_LAYER[unshifted], self._modifiers)

        # Ctrl+A..Z emits uppercase letter matching boards/picocalc.py contract
        if (self._modifiers & MOD_CTRL) and len(unshifted) == 1 and "a" <= unshifted <= "z":
            return (unshifted.upper(), self._modifiers)

        key_name = shifted if (self._modifiers & MOD_SHIFT) else unshifted
        return (key_name, self._modifiers)

    def poll_input(self):
        """Poll TCA8418 I2C key FIFO and physical BtnA (GPIO 0) non-blockingly."""
        count = 0
        # 1. Physical BtnA (active-low -> ESC)
        if self._btn_a is not None:
            try:
                cur = self._btn_a.value()
                if self._btn_a_prev == 1 and cur == 0:
                    self.push_event({"type": "key", "key": "ESC", "modifiers": self._modifiers})
                    count += 1
                self._btn_a_prev = cur
            except Exception:
                pass

        # 2. TCA8418 I2C FIFO (up to 4 events per poll)
        if self._i2c_kb is not None:
            try:
                cnt_reg = self._i2c_kb.readfrom_mem(TCA8418_ADDR, REG_TCA_KEY_LCK_EC, 1)[0] & 0x0F
                for _ in range(min(4, cnt_reg)):
                    raw_ev = self._i2c_kb.readfrom_mem(TCA8418_ADDR, REG_TCA_KEY_EVT_A, 1)[0]
                    if raw_ev == 0:
                        break
                    key_name, mods = self.decode_tca8418_event(raw_ev)
                    if key_name is not None:
                        self.push_event({"type": "key", "key": key_name, "modifiers": mods})
                        count += 1
                if cnt_reg:
                    self._i2c_kb.writeto_mem(TCA8418_ADDR, REG_TCA_INT_STAT, b"\x01")
            except Exception:
                pass
        return count

    def poll_key(self):
        _feed_wdt()
        return self.read_key()

    def clear_input(self):
        self._fn_held = False
        super().clear_input()

    # --- SPI microSD Storage ---

    def is_sd_mounted(self, mount_point="/sd"):
        if self._sd_mounted:
            return True
        try:
            os.listdir(mount_point)
            self._sd_mounted = True
            return True
        except Exception:
            return False

    def mount_sd(self, mount_point="/sd", retries=3):
        if self.is_sd_mounted(mount_point):
            return True
        if machine is None or not hasattr(machine, "SDCard"):
            return False
        for _ in range(max(1, int(retries))):
            _feed_wdt()
            try:
                self._sd_obj = machine.SDCard(
                    slot=SPI_SD_BUS,
                    sck=machine.Pin(PIN_SD_SCK),
                    miso=machine.Pin(PIN_SD_MISO),
                    mosi=machine.Pin(PIN_SD_MOSI),
                    cs=machine.Pin(PIN_SD_CS),
                    freq=SD_BAUDRATE,
                )
                os.mount(self._sd_obj, mount_point)
                self._sd_mounted = True
                self._sd_mount_point = mount_point
                return True
            except Exception:
                if hasattr(time, "sleep_ms"):
                    time.sleep_ms(80)
                else:
                    time.sleep(0.08)
        return False

    def unmount_sd(self, mount_point="/sd"):
        try:
            os.umount(mount_point)
        except Exception:
            pass
        if self._sd_obj is not None and hasattr(self._sd_obj, "deinit"):
            try:
                self._sd_obj.deinit()
            except Exception:
                pass
        self._sd_obj = None
        self._sd_mounted = False
        return True

    # --- Battery Telemetry (GPIO 10 ADC, 2x divider) ---

    def get_battery(self):
        now = self._now_ms()
        if self._bat_adc is not None and (self._last_bat_ms == 0 or self._diff_ms(now, self._last_bat_ms) >= 3000):
            self._last_bat_ms = now
            try:
                mv = (self._bat_adc.read_uv() * 2) // 1000 if hasattr(self._bat_adc, "read_uv") else int((self._bat_adc.read_u16() * 6600) // 65535)
                pct = max(0, min(100, ((mv - 3300) * 100) // 900))
                self._bat_cache = {
                    "percent": pct,
                    "voltage_mv": mv,
                    "charging": bool(mv >= 4250),
                    "present": True,
                }
            except Exception:
                pass
        return dict(self._bat_cache)

    # --- Backlight PWM (GPIO 38) ---

    def set_backlight(self, percent):
        self._backlight_pct = max(0, min(100, int(percent)))
        if self._bl_pwm is not None:
            try:
                if hasattr(self._bl_pwm, "duty_u16"):
                    self._bl_pwm.duty_u16((self._backlight_pct * 65535) // 100)
                elif hasattr(self._bl_pwm, "duty"):
                    self._bl_pwm.duty((self._backlight_pct * 1023) // 100)
            except Exception:
                pass
        return True

    # --- Audio (ES8311 + I2S Beep) ---

    def beep(self, freq=1200, duration_ms=20, volume=50):
        if not self.config.get("sound", True):
            return False
        if machine is None or not hasattr(machine, "I2S") or self.config.get("virtual_only", False):
            return False
        try:
            if self._i2s is None:
                self._i2s = machine.I2S(
                    I2S_AUDIO_BUS,
                    sck=machine.Pin(PIN_I2S_BCLK),
                    ws=machine.Pin(PIN_I2S_WCLK),
                    sd=machine.Pin(PIN_I2S_DOUT),
                    mode=machine.I2S.TX,
                    bits=16,
                    format=machine.I2S.MONO,
                    rate=16000,
                    ibuf=512,
                )
            amp = max(200, min(8000, int(volume) * 80))
            half_period = max(2, 16000 // (2 * max(200, int(freq))))
            n_samples = min(512, max(32, (16 * int(duration_ms))))
            buf = bytearray(n_samples * 2)
            for i in range(n_samples):
                s = amp if ((i // half_period) & 1) == 0 else -amp
                buf[i * 2] = s & 0xFF
                buf[i * 2 + 1] = (s >> 8) & 0xFF
            self._i2s.write(buf)
            return True
        except Exception:
            return False

    def stop_audio(self):
        if self._i2s is not None:
            try:
                self._i2s.deinit()
            except Exception:
                pass
            self._i2s = None

    def get_i2c_known(self):
        return {TCA8418_ADDR: "TCA8418 KB", ES8311_I2C_ADDR: "ES8311 Audio"}

    def i2c_scan(self):
        if self._i2c_kb is None:
            return []
        try:
            return sorted(self._i2c_kb.scan())
        except Exception:
            return []

    def get_bus_info(self):
        return {"i2c": self._i2c_kb is not None, "uart": False, "sd": bool(self._sd_mounted)}

    # --- 4-bit Indexed BMP Screenshots (Ctrl+P & WebPortal Live View) ---

    SCREENSHOT_DIR = "/sd/pinhos/screenshots"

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

    def screenshot_iter(self, path=None, step_rows=32):
        """Cooperative generator streaming a 240x135 4-bit indexed BMP to SD (~200 B SRAM)."""
        import struct
        mv = self.get_framebuffer()
        if mv is None:
            yield None
            return
        w, h = self.display_width, self.display_height
        row = w // 2
        if len(mv) < row * h:
            yield None
            return
        if path is None:
            path = self._screenshot_path()
        try:
            os.mkdir("/sd/pinhos")
        except Exception:
            pass
        try:
            os.mkdir(self.SCREENSHOT_DIR)
        except Exception:
            pass
        try:
            data_sz = row * h
            f = open(path, "wb")
            try:
                f.write(struct.pack("<2sIHHI", b"BM", 14 + 40 + 64 + data_sz, 0, 0, 14 + 40 + 64))
                f.write(struct.pack("<IiiHHIIiiII", 40, w, h, 1, 4, 0, data_sz, 2835, 2835, 16, 16))
                pal = bytearray(64)
                for i in range(16):
                    e = self._lut[i]
                    v = ((e & 0xFF) << 8) | (e >> 8)
                    r5 = (v >> 11) & 31
                    g6 = (v >> 5) & 63
                    b5 = v & 31
                    pal[i * 4] = (b5 << 3) | (b5 >> 2)
                    pal[i * 4 + 1] = (g6 << 2) | (g6 >> 4)
                    pal[i * 4 + 2] = (r5 << 3) | (r5 >> 2)
                f.write(pal)
                cnt = 0
                sr = max(8, int(step_rows))
                for y in range(h - 1, -1, -1):
                    _feed_wdt()
                    f.write(mv[y * row:(y + 1) * row])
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
        if path.rpartition("/")[2].startswith("shot_"):
            self.prune_screenshots(keep=5)
        self.beep(1800, 25)
        self.beep(2400, 25)
        yield path

    def screenshot(self, path=None):
        """Save the current 240x135 screen as a 4-bit indexed BMP. Returns saved path or None."""
        res = None
        for res in self.screenshot_iter(path=path, step_rows=64):
            pass
        return res
