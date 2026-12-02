# PinhOS Phase 5.5 — Transient First-Boot Onboarding Wizard (ui/_wizard.py)
# Shown once when config.json setup_complete is False; sets clock/date format,
# offers PinhOS-Setup SoftAP + QR Wi-Fi pairing, then persists setup_complete=True
# and unloads via MemGuard.reclaim(1). Zero hardcoded GPIO pins.

import gc
import sys
import time


def _sleep_ms(ms):
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(int(ms))
    else:
        time.sleep(ms / 1000.0)


def _feed_wdt():
    try:
        w = sys.modules.get("__pinhos_wdt__")
        if w is not None:
            w.feed()
    except Exception:
        pass


def run_first_boot_wizard(board, ui, cfg=None, start_softap_cb=None):
    """
    Compact 2-step onboarding wizard:
      Step 1: Time Format (24h/12h) & Date Format (YMD/DMY/MDY) via LEFT/RIGHT.
      Step 2: Optional PinhOS-Setup SoftAP + QR Wi-Fi pairing or skip to Desktop.
    Returns True when completed (setup_complete=True saved atomically <= 1 KB).
    """
    from ui.widgets import Dialog, dialog_bounds

    tf = str(cfg.get("time_format", "24h") if cfg else "24h").lower()
    df = str(cfg.get("date_format", "YMD") if cfg else "YMD").upper()
    df_opts = ("YMD", "DMY", "MDY")
    row = 0

    def _step1_lines():
        m0 = ">" if row == 0 else " "
        m1 = ">" if row == 1 else " "
        df_lbl = {"DMY": "EU DD/MM/YYYY", "MDY": "US MM/DD/YYYY"}.get(df, "ISO YYYY-MM-DD")
        return [
            "Welcome to PinhOS! (1/2)",
            "",
            "{} Time Format : < {} >".format(m0, tf.upper()),
            "{} Date Format : < {} >".format(m1, df_lbl),
            "",
            "Use UP/DN & LEFT/RIGHT.",
        ]

    dx, dy, dw, dh = dialog_bounds(board, pref_w=292, pref_h=184)
    dlg = Dialog(dx, dy, dw, dh, title="PINHOS FIRST-BOOT SETUP", lines=_step1_lines(), footer="[ENTER] Next  [ESC] Skip", kind="info")
    ui.add_widget(dlg)
    ui.render(force=True)
    board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)

    skipped = False
    try:
        while True:
            _feed_wdt()
            k = poll_fn() if poll_fn else None
            if k is None:
                _sleep_ms(30)
                continue
            ku = str(k).upper()
            if ku in ("ESC", "BACK"):
                skipped = True
                break
            if ku in ("UP", "DOWN"):
                row = 1 - row
                board.beep(1100, 8)
                dlg.set_content(lines=_step1_lines())
                ui.render(force=False)
            elif ku in ("LEFT", "RIGHT"):
                step = -1 if ku == "LEFT" else 1
                if row == 0:
                    tf = "12h" if tf == "24h" else "24h"
                else:
                    idx = df_opts.index(df) if df in df_opts else 0
                    df = df_opts[(idx + step) % len(df_opts)]
                board.beep(1250, 8)
                dlg.set_content(lines=_step1_lines())
                ui.render(force=False)
            elif ku in ("ENTER", "RETURN", "SPACE", " "):
                board.beep(1400, 12)
                break

        if cfg is not None:
            cfg.set("time_format", tf, save_now=False)
            cfg.set("date_format", df, save_now=False)
            cfg.set("setup_complete", True, save_now=True)

        if not skipped:
            dlg.set_content(
                lines=[
                    "Wi-Fi & WebPortal (2/2)",
                    "",
                    "Press [S] to start PinhOS-Setup",
                    "SoftAP + QR Wi-Fi pairing now,",
                    "or [ENTER] to go to Desktop.",
                    "(WebPortal toggle: [Shift+F6])",
                ],
                footer="[S] SoftAP QR  [ENT] Finish",
                kind="ok",
            )
            ui.render(force=False)
            board.clear_input()
            want_ap = False
            while True:
                _feed_wdt()
                k = poll_fn() if poll_fn else None
                if k is None:
                    _sleep_ms(30)
                    continue
                ku = str(k).upper()
                if ku == "S":
                    board.beep(1350, 12)
                    want_ap = True
                    break
                if ku in ("ENTER", "RETURN", "ESC", "SPACE", " "):
                    board.beep(1200, 10)
                    break
            ui.remove_widget(dlg)
            dlg = None
            ui.mark_all_dirty(True)
            if want_ap and start_softap_cb is not None:
                start_softap_cb()
            return True
    except KeyboardInterrupt:
        pass
    finally:
        if dlg is not None:
            ui.remove_widget(dlg)
        ui.mark_all_dirty(True)
        board.clear_input()
        gc.collect()
    return True
