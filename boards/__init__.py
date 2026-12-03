# PinhOS Phase 1 — Board Hardware Abstraction Layer Factory (boards/__init__.py)
# Selects and initializes the active board profile ("picocalc" default, or "generic_spi").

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
    MOD_SHIFT,
    MOD_CTRL,
    MOD_ALT,
    MOD_SYM,
    MOD_META,
    rgb565,
    rgb565_swap,
)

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
    "MOD_NONE",
    "MOD_SHIFT",
    "MOD_CTRL",
    "MOD_ALT",
    "MOD_SYM",
    "MOD_META",
    "rgb565",
    "rgb565_swap",
    "DEFAULT_BOARD_PROFILE",
    "detect_board_profile",
    "create_board",
    "get_board",
]

DEFAULT_BOARD_PROFILE = "picocalc"
_active_board = None


def _is_uconsole_linux_host():
    """Return True only on Linux MicroPython unix port with uConsole/CM5 hardware markers."""
    import sys
    if getattr(sys, "platform", "") != "linux":
        return False
    # Check /proc/device-tree/model for ClockworkPi uConsole / Raspberry Pi CM5 markers
    for dt_path in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model"):
        try:
            with open(dt_path, "rb") as f:
                raw = f.read(128).decode("utf-8", "ignore").lower()
            if ("uconsole" in raw) or ("clockwork" in raw) or ("compute module 5" in raw) or ("cm5" in raw):
                return True
        except Exception:
            pass
    return False


def detect_board_profile():
    """Auto-detect board profile if not explicitly configured."""
    import os
    if hasattr(os, "getenv"):
        try:
            env_b = (os.getenv("PINHOS_BOARD") or "").strip().lower()
            if env_b:
                return env_b
        except Exception:
            pass
    try:
        import picocalc as _pc  # noqa: F401
        return "picocalc"
    except Exception:
        pass
    if _is_uconsole_linux_host():
        return "uconsole"
    return DEFAULT_BOARD_PROFILE


def create_board(profile=None, config=None):
    """Instantiate a board driver by profile name ('picocalc' default)."""
    cfg = config if isinstance(config, dict) else {}
    chosen = (profile or cfg.get("board") or DEFAULT_BOARD_PROFILE).strip().lower()

    if chosen in ("uconsole", "uconsole_cm5", "clockworkpi_uconsole", "cm5"):
        from boards.uconsole import UConsoleBoard
        return UConsoleBoard(cfg)

    if chosen in ("cardputer_adv", "cardputer", "m5_cardputer_adv"):
        from boards.cardputer_adv import CardputerAdvBoard
        return CardputerAdvBoard(cfg)

    if chosen in ("generic_spi", "generic", "cardkb", "st7789", "ili9341"):
        from boards.generic_spi import GenericSPIBoard
        return GenericSPIBoard(cfg)

    from boards.picocalc import PicoCalcBoard
    return PicoCalcBoard(cfg)


def get_board(profile=None, config=None, force_new=False):
    """Return the active singleton BoardBase instance, initializing it if needed."""
    global _active_board
    if _active_board is None or force_new or (profile and _active_board.id != profile):
        _active_board = create_board(profile=profile, config=config)
        _active_board.init()
    return _active_board
