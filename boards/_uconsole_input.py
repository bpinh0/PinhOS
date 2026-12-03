# PinhOS — ClockworkPi uConsole (RPi CM5) Linux Input Backend (boards/_uconsole_input.py)
# Non-blocking Linux evdev (/dev/input/event*) decoder for the uConsole QWERTY keyboard
# and optical trackball (EV_KEY + EV_REL with configurable sensitivity/deadzone),
# plus graceful stdin/termios ANSI fallback for SSH / CI sessions.

import os
import struct
import sys

try:
    import select
except Exception:
    select = None

try:
    import termios
    import tty
except Exception:
    termios = None
    tty = None

from boards.base import (
    MOD_NONE,
    MOD_SHIFT,
    MOD_CTRL,
    MOD_ALT,
    MOD_META,
)

# Linux input-event-codes.h constants
EV_SYN = 0x00
EV_KEY = 0x01
EV_REL = 0x02

REL_X = 0x00
REL_Y = 0x01
REL_WHEEL = 0x08

BTN_MOUSE = 0x110
BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112

# Modifier keycodes
KEY_LEFTSHIFT = 42
KEY_RIGHTSHIFT = 54
KEY_LEFTCTRL = 29
KEY_RIGHTCTRL = 97
KEY_LEFTALT = 56
KEY_RIGHTALT = 100
KEY_LEFTMETA = 125
KEY_RIGHTMETA = 126

_MOD_KEYCODES = {
    KEY_LEFTSHIFT: MOD_SHIFT,
    KEY_RIGHTSHIFT: MOD_SHIFT,
    KEY_LEFTCTRL: MOD_CTRL,
    KEY_RIGHTCTRL: MOD_CTRL,
    KEY_LEFTALT: MOD_ALT,
    KEY_RIGHTALT: MOD_ALT,
    KEY_LEFTMETA: MOD_META,
    KEY_RIGHTMETA: MOD_META,
}

# Special / navigation / function keys (Linux KEY_* -> PinhOS canonical key names)
_SPECIAL_KEYCODES = {
    1: "ESC",
    14: "BACKSPACE",
    15: "TAB",
    28: "ENTER",
    57: "SPACE",
    59: "F1",
    60: "F2",
    61: "F3",
    62: "F4",
    63: "F5",
    64: "F6",
    65: "F7",
    66: "F8",
    67: "F9",
    68: "F10",
    96: "ENTER",      # KEY_KPENTER
    102: "LEFT",      # KEY_HOME
    103: "UP",        # KEY_UP
    104: "UP",        # KEY_PAGEUP
    105: "LEFT",      # KEY_LEFT
    106: "RIGHT",     # KEY_RIGHT
    107: "RIGHT",     # KEY_END
    108: "DOWN",      # KEY_DOWN
    109: "DOWN",      # KEY_PAGEDOWN
    111: "DEL",       # KEY_DELETE
}

# Printable QWERTY keycodes -> (unshifted, shifted)
_ASCII_KEYCODES = {
    2: ("1", "!"), 3: ("2", "@"), 4: ("3", "#"), 5: ("4", "$"), 6: ("5", "%"),
    7: ("6", "^"), 8: ("7", "&"), 9: ("8", "*"), 10: ("9", "("), 11: ("0", ")"),
    12: ("-", "_"), 13: ("=", "+"),
    16: ("q", "Q"), 17: ("w", "W"), 18: ("e", "E"), 19: ("r", "R"), 20: ("t", "T"),
    21: ("y", "Y"), 22: ("u", "U"), 23: ("i", "I"), 24: ("o", "O"), 25: ("p", "P"),
    26: ("[", "{"), 27: ("]", "}"),
    30: ("a", "A"), 31: ("s", "S"), 32: ("d", "D"), 33: ("f", "F"), 34: ("g", "G"),
    35: ("h", "H"), 36: ("j", "J"), 37: ("k", "K"), 38: ("l", "L"),
    39: (";", ":"), 40: ("'", '"'), 41: ("`", "~"), 43: ("\\", "|"),
    44: ("z", "Z"), 45: ("x", "X"), 46: ("c", "C"), 47: ("v", "V"), 48: ("b", "B"),
    49: ("n", "N"), 50: ("m", "M"), 51: (",", "<"), 52: (".", ">"), 53: ("/", "?"),
}

# Determine native Linux struct input_event format (24 bytes on 64-bit CM5, 16 bytes on 32-bit)
try:
    _NATIVE_EVENT_FMT = "llHHi"
    _NATIVE_EVENT_SIZE = struct.calcsize(_NATIVE_EVENT_FMT)
except Exception:
    _NATIVE_EVENT_FMT = "<qqHHi"
    _NATIVE_EVENT_SIZE = 24


def pack_evdev_event(ev_type, ev_code, ev_value, tv_sec=0, tv_usec=0, event_size=24):
    """Helper to pack a Linux struct input_event (24B 64-bit or 16B 32-bit) for tests/tools."""
    if int(event_size) == 16:
        return struct.pack("<iiHHi", int(tv_sec), int(tv_usec), int(ev_type), int(ev_code), int(ev_value))
    return struct.pack("<qqHHi", int(tv_sec), int(tv_usec), int(ev_type), int(ev_code), int(ev_value))


class EvdevDecoder:
    """
    Stateful decoder translating Linux evdev (EV_KEY + EV_REL) events into
    normalized PinhOS BoardBase input event dicts.
    """

    def __init__(
        self,
        trackball_threshold=6,
        trackball_deadzone=0,
        emit_pointer=True,
        pointer_w=640,
        pointer_h=360,
    ):
        self.modifiers = MOD_NONE
        self._held_mods = set()
        self.trackball_threshold = max(1, int(trackball_threshold))
        self.trackball_deadzone = max(0, int(trackball_deadzone))
        self.emit_pointer = bool(emit_pointer)
        self.pointer_w = max(1, int(pointer_w))
        self.pointer_h = max(1, int(pointer_h))
        self.pointer_x = self.pointer_w // 2
        self.pointer_y = self.pointer_h // 2
        self.pointer_buttons = 0
        self._acc_x = 0
        self._acc_y = 0

    def reset(self):
        self.modifiers = MOD_NONE
        self._held_mods.clear()
        self._acc_x = 0
        self._acc_y = 0
        self.pointer_buttons = 0

    def _recompute_modifiers(self):
        m = MOD_NONE
        for code in self._held_mods:
            m |= _MOD_KEYCODES.get(code, MOD_NONE)
        self.modifiers = m

    def decode_event(self, ev_type, ev_code, ev_value):
        """
        Decode one (type, code, value) Linux evdev tuple.
        Returns a list of PinhOS event dicts (may be empty).
        """
        events = []

        if ev_type == EV_KEY:
            # Modifier keys (press=1, repeat=2, release=0)
            if ev_code in _MOD_KEYCODES:
                if ev_value:
                    self._held_mods.add(ev_code)
                else:
                    self._held_mods.discard(ev_code)
                self._recompute_modifiers()
                return events

            # Trackball / mouse buttons
            if ev_code in (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE):
                bit = 1 if ev_code == BTN_LEFT else (2 if ev_code == BTN_RIGHT else 4)
                if ev_value:
                    self.pointer_buttons |= bit
                else:
                    self.pointer_buttons &= ~bit
                if ev_code == BTN_LEFT and ev_value == 1:
                    events.append({
                        "type": "key",
                        "key": "ENTER",
                        "modifiers": self.modifiers,
                        "source": "uconsole",
                    })
                elif ev_code == BTN_RIGHT and ev_value == 1:
                    events.append({
                        "type": "key",
                        "key": "ESC",
                        "modifiers": self.modifiers,
                        "source": "uconsole",
                    })
                if self.emit_pointer:
                    events.append({
                        "type": "pointer",
                        "dx": 0,
                        "dy": 0,
                        "x": self.pointer_x,
                        "y": self.pointer_y,
                        "buttons": self.pointer_buttons,
                        "source": "uconsole",
                    })
                return events

            # Only emit key events on press (1) or autorepeat (2)
            if ev_value not in (1, 2):
                return events

            if ev_code in _SPECIAL_KEYCODES:
                events.append({
                    "type": "key",
                    "key": _SPECIAL_KEYCODES[ev_code],
                    "modifiers": self.modifiers,
                    "source": "uconsole",
                })
                return events

            if ev_code in _ASCII_KEYCODES:
                unshifted, shifted = _ASCII_KEYCODES[ev_code]
                if (self.modifiers & MOD_CTRL) and "a" <= unshifted <= "z":
                    key_name = unshifted.upper()
                elif self.modifiers & MOD_SHIFT:
                    key_name = shifted
                else:
                    key_name = unshifted
                events.append({
                    "type": "key",
                    "key": key_name,
                    "modifiers": self.modifiers,
                    "source": "uconsole",
                })
                return events

        elif ev_type == EV_REL:
            val = int(ev_value)
            if abs(val) <= self.trackball_deadzone:
                return events

            dx = val if ev_code == REL_X else 0
            dy = val if ev_code == REL_Y else 0
            if dx == 0 and dy == 0:
                return events

            self._acc_x += dx
            self._acc_y += dy
            th = self.trackball_threshold

            while self._acc_x >= th:
                self._acc_x -= th
                events.append({
                    "type": "key",
                    "key": "RIGHT",
                    "modifiers": self.modifiers,
                    "source": "uconsole_trackball",
                })
            while self._acc_x <= -th:
                self._acc_x += th
                events.append({
                    "type": "key",
                    "key": "LEFT",
                    "modifiers": self.modifiers,
                    "source": "uconsole_trackball",
                })
            while self._acc_y >= th:
                self._acc_y -= th
                events.append({
                    "type": "key",
                    "key": "DOWN",
                    "modifiers": self.modifiers,
                    "source": "uconsole_trackball",
                })
            while self._acc_y <= -th:
                self._acc_y += th
                events.append({
                    "type": "key",
                    "key": "UP",
                    "modifiers": self.modifiers,
                    "source": "uconsole_trackball",
                })

            if self.emit_pointer:
                self.pointer_x = max(0, min(self.pointer_w - 1, self.pointer_x + dx))
                self.pointer_y = max(0, min(self.pointer_h - 1, self.pointer_y + dy))
                events.append({
                    "type": "pointer",
                    "dx": dx,
                    "dy": dy,
                    "x": self.pointer_x,
                    "y": self.pointer_y,
                    "buttons": self.pointer_buttons,
                    "source": "uconsole_trackball",
                })

        return events

    def decode_raw_bytes(self, data, event_size=None):
        """Unpack one or more raw Linux struct input_event records from bytes."""
        if not data:
            return []
        es = int(event_size) if event_size is not None else _NATIVE_EVENT_SIZE
        fmt = "<iiHHi" if es == 16 else "<qqHHi"
        out = []
        n = len(data) // es
        for i in range(n):
            off = i * es
            _sec, _usec, ev_type, ev_code, ev_val = struct.unpack_from(fmt, data, off)
            out.extend(self.decode_event(ev_type, ev_code, ev_val))
        return out


# ANSI escape sequence lookup table for stdin fallback
_ANSI_SEQ_MAP = {
    b"[A": "UP",
    b"[B": "DOWN",
    b"[C": "RIGHT",
    b"[D": "LEFT",
    b"[H": "LEFT",
    b"[F": "RIGHT",
    b"[3~": "DEL",
    b"[5~": "UP",
    b"[6~": "DOWN",
    b"OP": "F1",
    b"OQ": "F2",
    b"OR": "F3",
    b"OS": "F4",
    b"[11~": "F1",
    b"[12~": "F2",
    b"[13~": "F3",
    b"[14~": "F4",
    b"[15~": "F5",
    b"[17~": "F6",
    b"[18~": "F7",
    b"[19~": "F8",
    b"[20~": "F9",
    b"[21~": "F10",
}


class StdinAnsiDecoder:
    """
    Graceful stdin/ANSI escape-sequence decoder when /dev/input/event* is unavailable
    (e.g. over SSH, in containers, or in CI tests).
    """

    def decode_bytes(self, data):
        """Decode raw bytes from stdin into a list of PinhOS event dicts."""
        if not data:
            return []
        if isinstance(data, str):
            data = data.encode("utf-8", "ignore")
        events = []
        i = 0
        n = len(data)
        while i < n:
            b = data[i]
            if b == 0x1B:  # ESC or ANSI sequence
                matched = False
                for seq_len in (4, 3, 2):
                    if i + seq_len < n:
                        seq = bytes(data[i + 1:i + 1 + seq_len])
                        if seq in _ANSI_SEQ_MAP:
                            events.append({
                                "type": "key",
                                "key": _ANSI_SEQ_MAP[seq],
                                "modifiers": MOD_NONE,
                                "source": "stdin",
                            })
                            i += 1 + seq_len
                            matched = True
                            break
                if not matched:
                    events.append({
                        "type": "key",
                        "key": "ESC",
                        "modifiers": MOD_NONE,
                        "source": "stdin",
                    })
                    i += 1
            elif b in (0x0D, 0x0A):  # CR / LF
                events.append({"type": "key", "key": "ENTER", "modifiers": MOD_NONE, "source": "stdin"})
                i += 1
            elif b in (0x7F, 0x08):  # DEL / BS
                events.append({"type": "key", "key": "BACKSPACE", "modifiers": MOD_NONE, "source": "stdin"})
                i += 1
            elif b == 0x09:  # TAB
                events.append({"type": "key", "key": "TAB", "modifiers": MOD_NONE, "source": "stdin"})
                i += 1
            elif b == 0x20:  # SPACE
                events.append({"type": "key", "key": "SPACE", "modifiers": MOD_NONE, "source": "stdin"})
                i += 1
            elif 1 <= b <= 26:  # Ctrl+A .. Ctrl+Z (e.g. 0x10 = Ctrl+P)
                ch = chr(ord("A") + b - 1)
                events.append({"type": "key", "key": ch, "modifiers": MOD_CTRL, "source": "stdin"})
                i += 1
            elif 32 < b <= 126:  # Printable ASCII
                ch = chr(b)
                mods = MOD_SHIFT if ("A" <= ch <= "Z") else MOD_NONE
                events.append({"type": "key", "key": ch, "modifiers": mods, "source": "stdin"})
                i += 1
            else:
                i += 1
        return events


def discover_evdev_devices(input_dir="/dev/input"):
    """Discover readable /dev/input/event* device paths on Linux."""
    paths = []
    try:
        names = sorted(os.listdir(input_dir))
    except Exception:
        return paths
    for name in names:
        if name.startswith("event"):
            paths.append(input_dir.rstrip("/") + "/" + name)
    return paths


class UConsoleInputBackend:
    """
    Non-blocking input manager for ClockworkPi uConsole CM5:
    - Opens /dev/input/event* with O_NONBLOCK + select.poll()
    - Falls back cleanly to stdin/termios ANSI decoding when evdev is unavailable
    """

    def __init__(
        self,
        device_paths=None,
        trackball_threshold=6,
        trackball_deadzone=0,
        emit_pointer=True,
        pointer_w=640,
        pointer_h=360,
        enable_stdin_fallback=True,
        virtual_only=False,
    ):
        self.device_paths = list(device_paths) if device_paths is not None else None
        self.enable_stdin_fallback = bool(enable_stdin_fallback)
        self.virtual_only = bool(virtual_only)
        self.decoder = EvdevDecoder(
            trackball_threshold=trackball_threshold,
            trackball_deadzone=trackball_deadzone,
            emit_pointer=emit_pointer,
            pointer_w=pointer_w,
            pointer_h=pointer_h,
        )
        self.stdin_decoder = StdinAnsiDecoder()
        self._fds = []
        self._poller = None
        self._stdin_fd = None
        self._orig_termios = None
        self.mode = "none"

    def open(self):
        if self.virtual_only:
            self.mode = "virtual"
            return True

        if getattr(sys, "platform", "") == "linux":
            paths = self.device_paths if self.device_paths is not None else discover_evdev_devices()
            o_flags = getattr(os, "O_RDONLY", 0) | getattr(os, "O_NONBLOCK", 2048)
            for p in paths:
                try:
                    fd = os.open(p, o_flags)
                    self._fds.append(fd)
                except Exception:
                    pass
            if self._fds:
                if select is not None and hasattr(select, "poll"):
                    try:
                        self._poller = select.poll()
                        for fd in self._fds:
                            self._poller.register(fd, getattr(select, "POLLIN", 1))
                    except Exception:
                        self._poller = None
                self.mode = "evdev"
                return True

        # Graceful stdin/termios fallback (SSH / desktop / CI)
        if self.enable_stdin_fallback:
            try:
                fd = sys.stdin.fileno() if hasattr(sys.stdin, "fileno") else 0
                if termios is not None and tty is not None and hasattr(os, "isatty") and os.isatty(fd):
                    self._orig_termios = termios.tcgetattr(fd)
                    tty.setcbreak(fd)
                self._stdin_fd = fd
                if select is not None and hasattr(select, "poll"):
                    try:
                        self._poller = select.poll()
                        self._poller.register(fd, getattr(select, "POLLIN", 1))
                    except Exception:
                        self._poller = None
                self.mode = "stdin"
                return True
            except Exception:
                self._stdin_fd = None

        self.mode = "none"
        return False

    def poll(self):
        """Non-blocking poll returning a list of normalized PinhOS event dicts."""
        events = []
        if self.mode == "evdev" and self._fds:
            ready_fds = []
            if self._poller is not None:
                try:
                    for fd, mask in self._poller.poll(0):
                        if mask & getattr(select, "POLLIN", 1):
                            ready_fds.append(fd)
                except Exception:
                    ready_fds = list(self._fds)
            else:
                ready_fds = list(self._fds)
            for fd in ready_fds:
                try:
                    raw = os.read(fd, _NATIVE_EVENT_SIZE * 16)
                    if raw:
                        events.extend(self.decoder.decode_raw_bytes(raw))
                except Exception:
                    pass
            return events

        if self.mode == "stdin" and self._stdin_fd is not None:
            ready = False
            if self._poller is not None:
                try:
                    ready = bool(self._poller.poll(0))
                except Exception:
                    ready = False
            elif select is not None and hasattr(select, "select"):
                try:
                    r, _, _ = select.select([self._stdin_fd], [], [], 0)
                    ready = bool(r)
                except Exception:
                    ready = False
            if ready:
                try:
                    raw = os.read(self._stdin_fd, 32)
                    if raw:
                        events.extend(self.stdin_decoder.decode_bytes(raw))
                except Exception:
                    pass
        return events

    def close(self):
        for fd in self._fds:
            try:
                os.close(fd)
            except Exception:
                pass
        self._fds.clear()
        if self._orig_termios is not None and self._stdin_fd is not None and termios is not None:
            try:
                termios.tcsetattr(self._stdin_fd, termios.TCSADRAIN, self._orig_termios)
            except Exception:
                pass
            self._orig_termios = None
        self._stdin_fd = None
        self._poller = None
        self.mode = "none"
