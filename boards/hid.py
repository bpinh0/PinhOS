# PinhOS Phase 6 — BLE HID Report Decoder & Input Normalizer (boards/hid.py)
# Translates USB/BLE HOGP keyboard & mouse/trackball reports into normalized
# PinhOS board.push_event(...) dicts. Zero hardcoded GPIO pins; lazy-loaded.

from boards.base import (
    MOD_NONE,
    MOD_SHIFT,
    MOD_CTRL,
    MOD_ALT,
    MOD_META,
)

# USB HID Usage Page 0x07 (Keyboard/Keypad) -> (unshifted, shifted)
# Letters 0x04..0x1D handled arithmetically to keep flash/RAM tiny.
_DIGIT_UNSHIFT = "1234567890"
_DIGIT_SHIFT   = "!@#$%^&*()"

# Usages 0x2D..0x38 -> (unshifted, shifted)
_PUNCT_MAP = {
    0x2D: ("-", "_"),
    0x2E: ("=", "+"),
    0x2F: ("[", "{"),
    0x30: ("]", "}"),
    0x31: ("\\", "|"),
    0x32: ("#", "~"),
    0x33: (";", ":"),
    0x34: ("'", '"'),
    0x35: ("`", "~"),
    0x36: (",", "<"),
    0x37: (".", ">"),
    0x38: ("/", "?"),
}

# Special / navigation / function keys (Usage Page 0x07)
_SPECIAL_MAP = {
    0x28: "ENTER",
    0x29: "ESC",
    0x2A: "BACKSPACE",
    0x2B: "TAB",
    0x2C: "SPACE",
    0x3A: "F1",
    0x3B: "F2",
    0x3C: "F3",
    0x3D: "F4",
    0x3E: "F5",
    0x3F: "F6",
    0x40: "F7",
    0x41: "F8",
    0x42: "F9",
    0x43: "F10",
    0x4A: "LEFT",       # Home
    0x4B: "UP",         # PageUp
    0x4C: "BACKSPACE",  # Delete Forward
    0x4D: "RIGHT",      # End
    0x4E: "DOWN",       # PageDown
    0x4F: "RIGHT",
    0x50: "LEFT",
    0x51: "DOWN",
    0x52: "UP",
    # Keypad (common on wireless barcode scanners & mini keyboards)
    0x54: "/",
    0x55: "*",
    0x56: "-",
    0x57: "+",
    0x58: "ENTER",
    0x59: "1",
    0x5A: "2",
    0x5B: "3",
    0x5C: "4",
    0x5D: "5",
    0x5E: "6",
    0x5F: "7",
    0x60: "8",
    0x61: "9",
    0x62: "0",
    0x63: ".",
}


def decode_hid_modifiers(mod_byte):
    """Convert USB HID 8-bit modifier mask into PinhOS MOD_* bitmask."""
    m = int(mod_byte) & 0xFF
    out = MOD_NONE
    if m & 0x22:  # LShift (0x02) | RShift (0x20)
        out |= MOD_SHIFT
    if m & 0x11:  # LCtrl (0x01) | RCtrl (0x10)
        out |= MOD_CTRL
    if m & 0x44:  # LAlt (0x04) | RAlt (0x40)
        out |= MOD_ALT
    if m & 0x88:  # LMeta (0x08) | RMeta (0x80)
        out |= MOD_META
    return out


def hid_usage_to_key(usage, mods=MOD_NONE, caps_lock=False):
    """Map a single USB HID keyboard usage ID + PinhOS modifier bitmask to key string or None."""
    u = int(usage) & 0xFF
    if u in (0x00, 0x01, 0x02, 0x03):
        return None
    shift = bool(mods & MOD_SHIFT)
    ctrl = bool(mods & MOD_CTRL)

    # Letters a..z (0x04..0x1D)
    if 0x04 <= u <= 0x1D:
        idx = u - 0x04
        # Match boards/picocalc.py: Ctrl+A..Z emits uppercase letter with MOD_CTRL
        if ctrl or (shift ^ bool(caps_lock)):
            return chr(65 + idx)
        return chr(97 + idx)

    # Number row 1..9, 0 (0x1E..0x27)
    if 0x1E <= u <= 0x27:
        idx = u - 0x1E
        return _DIGIT_SHIFT[idx] if shift else _DIGIT_UNSHIFT[idx]

    # Punctuation
    pair = _PUNCT_MAP.get(u)
    if pair is not None:
        return pair[1] if shift else pair[0]

    # Special / arrows / F1..F10 / keypad
    sp = _SPECIAL_MAP.get(u)
    if sp is not None:
        # Shifted F1..F5 -> F6..F10 parity with PicoCalc physical keyboard
        if shift and sp in ("F1", "F2", "F3", "F4", "F5"):
            return "F" + str(int(sp[1:]) + 5)
        return sp

    return None


def _i8(val):
    v = int(val) & 0xFF
    return v - 256 if v >= 128 else v


class BleHidDecoder:
    """
    Stateful BLE HOGP keyboard & pointer report normalizer.
    Tracks pressed keys for edge detection and clears all held modifiers/keys on reset().
    """

    def __init__(self):
        self._pressed = set()
        self.modifiers = MOD_NONE
        self._caps_lock = False
        self._last_buttons = 0

    def reset(self):
        """Immediately clear all BLE-held modifiers and pressed key state (called on disconnect)."""
        self._pressed.clear()
        self.modifiers = MOD_NONE
        self._last_buttons = 0

    def decode_keyboard_report(self, report):
        """
        Decode an 8-byte (or 9-byte Report-ID-prefixed) HID keyboard input report.
        Returns a list of normalized PinhOS key event dicts for newly pressed keys.
        """
        if not report or len(report) < 3:
            return []

        # Tolerate 9-byte reports with leading Report ID byte (e.g. report[0] == 1)
        if len(report) == 9:
            mod_byte = report[1]
            keys = report[3:9]
        elif len(report) >= 8:
            mod_byte = report[0]
            keys = report[2:8]
        else:
            mod_byte = report[0]
            keys = report[2:]

        mods = decode_hid_modifiers(mod_byte)
        self.modifiers = mods

        # Rollover error (0x01 in all slots): ignore without losing modifier update
        cur = set()
        for k in keys:
            u = int(k) & 0xFF
            if u == 0x01:
                return []
            if u != 0x00:
                cur.add(u)

        events = []
        # Emit key-down events only for newly pressed usages (preserves order from report)
        for k in keys:
            u = int(k) & 0xFF
            if u == 0x00 or u in self._pressed:
                continue
            if u == 0x39:  # Caps Lock toggle
                self._caps_lock = not self._caps_lock
                continue
            key_name = hid_usage_to_key(u, mods=mods, caps_lock=self._caps_lock)
            if key_name is not None:
                events.append({
                    "type": "key",
                    "key": key_name,
                    "modifiers": mods,
                    "source": "ble",
                    "usage": u,
                })

        self._pressed = cur
        return events

    def decode_mouse_report(self, report):
        """
        Decode a 3-byte or 4-byte HID mouse/trackball report ([buttons, dx, dy(, wheel)]).
        Returns a normalized PinhOS pointer event dict or None if no change.
        """
        if not report or len(report) < 3:
            return None
        # Tolerate 5-byte Report-ID-prefixed mouse reports
        off = 1 if len(report) == 5 else 0
        buttons = int(report[off]) & 0x1F
        dx = _i8(report[off + 1])
        dy = _i8(report[off + 2])
        wheel = _i8(report[off + 3]) if len(report) > off + 3 else 0

        if dx == 0 and dy == 0 and wheel == 0 and buttons == self._last_buttons:
            return None
        self._last_buttons = buttons
        return {
            "type": "pointer",
            "dx": dx,
            "dy": dy,
            "wheel": wheel,
            "buttons": buttons,
            "source": "ble",
        }
