# PinhOS Frozen Early Boot for M5Stack Cardputer-Adv (ESP32-S3)
# Initializes 240x135 ST7789V2 LCD, TCA8418 I2C keyboard, SPI2 microSD (/sd),
# runs the Blank-SD First-Time Network Installer if /sd/pinhos/main.py is missing,
# and boots frozen _pinhos_main directly from Flash.

import gc
import os
import sys
import time

FW_VERSION = "1.0.3-build-03122026"
FROZEN_CORE = True

for _p in ("/", "/sd", "/sd/pinhos", ".frozen"):
    if _p == ".frozen" and _p not in sys.path:
        continue
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)


def boot_cardputer():
    from boards import get_board
    board = get_board(profile="cardputer_adv", force_new=True)
    sd_ok = board.mount_sd("/sd", retries=3)

    # Render quick splash on 240x135 LCD
    board.fill(0)
    board.fill_rect(0, 0, board.display_width, 14, 3)
    board.text("PinhOS Cardputer-Adv", 4, 3, 0)
    board.text("ESP32-S3 | 240x135", 4, 24, 15)
    board.text("SD: " + ("MOUNTED" if sd_ok else "NO SD CARD"), 4, 38, 10 if sd_ok else 9)
    board.text("Booting...", 4, 56, 6)
    board.show()
    time.sleep_ms(600)

    if not sd_ok:
        board.text("Insert FAT32 microSD", 4, 74, 11)
        board.text("USB REPL active (>>>)", 4, 90, 14)
        board.show()
        return

    # Ensure config.json defaults to cardputer_adv on fresh SD
    try:
        from core.config import ConfigManager, ensure_canonical_dirs
        ensure_canonical_dirs("/sd/pinhos")
        cfg = ConfigManager()
        if cfg.get("board") != "cardputer_adv":
            cfg.set("board", "cardputer_adv", save_now=True)
    except Exception:
        pass

    # If /sd/pinhos/main.py is missing, launch Blank-SD First-Time Network Installer (#96)
    has_os = False
    try:
        os.stat("/sd/pinhos/main.py")
        has_os = True
    except OSError:
        has_os = False

    if not has_os:
        try:
            import pinhos_installer
            ok, _msg = pinhos_installer.run_network_installer(root="/sd/pinhos", board=board)
            if not ok:
                return
        except Exception as e:
            board.fill(0)
            board.text("Installer err:", 4, 8, 9)
            emsg = str(e)
            y = 22
            for i in range(0, min(len(emsg), 180), 36):
                board.text(emsg[i:i + 36], 4, y, 15)
                y += 12
            board.show()
            return

    gc.collect()
    import _pinhos_main as _pm
    sys.modules["main"] = _pm
    _pm.start(wait_for_stability=True, interactive=True)


if __name__ == "__main__":
    boot_cardputer()
