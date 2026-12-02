# PinhOS Phase 3B — Transient Quick-Settings Overlay (ui/_quick_settings.py)
# Compact 6-row modal overlay (GUI framed card / TUI character-grid box).
# Applies L/R adjustments live and persists config.json ONCE on close to minimize SD wear.
# Imported lazily and unloaded from sys.modules on exit via core.memutil.unload_module().

import gc
import time

_QS_ROWS = (
    ("lcd_bl", "LCD Backlight"),
    ("kb_bl", "KB Backlight"),
    ("sound", "Key Sound"),
    ("wifi", "Wi-Fi"),
    ("sleep", "Sleep Now"),
    ("all_cfg", "All Settings"),
)


def _sleep_ms(ms):
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(int(ms))
    else:
        time.sleep(ms / 1000.0)


def _idle_tick():
    try:
        import sys
        _w = sys.modules.get("__pinhos_wdt__")
        if _w is not None:
            _w.feed()
        m = sys.modules.get("main") or sys.modules.get("_pinhos_main")
        if m and getattr(m, "runtime_state", {}).get("web_active") and hasattr(m, "step_webportal"):
            m.step_webportal(20)
            return
    except Exception:
        pass
    _sleep_ms(30)


def _wifi_val():
    try:
        from net.wifi import get_wifi_manager
        st = get_wifi_manager().status()
        if st.get("ap_active"):
            return "AP >"
        if st.get("connected"):
            return (str(st.get("ssid", ""))[:8] or "ON") + " >"
    except Exception:
        pass
    return "OFF >"


def open_quick_settings(board, ui, cfg=None):
    """
    Show compact Quick-Settings overlay over the active screen (Desktop Home or App Drawer).
    Returns:
      - None (closed via ESC; caller restores previous screen)
      - "OPEN_NET_WIFI" (user pressed ENTER on Wi-Fi row)
      - "SLEEP_NOW" (user pressed ENTER on Sleep Now)
      - "OPEN_SETTINGS" (user pressed ENTER on All Settings ->)
    """
    theme = ui.theme
    is_tui = (getattr(ui.backend, "mode", "gui") == "tui")

    # Live state (mutated on board immediately; persisted to cfg ONCE in finally)
    lcd_v = max(10, min(100, ((int(board.get_backlight()) + 5) // 10) * 10))
    kb_v = max(0, min(100, ((int(board.get_kb_backlight()) + 5) // 10) * 10))
    snd_v = bool(cfg.get("sound", True) if cfg else True)
    dirty_cfg = {}

    sel = 0
    wf_txt = _wifi_val()

    def _row_val(rid):
        if rid == "lcd_bl":
            return "{}%".format(lcd_v)
        if rid == "kb_bl":
            return "{}%".format(kb_v)
        if rid == "sound":
            return "ON" if snd_v else "OFF"
        if rid == "wifi":
            return wf_txt
        if rid == "all_cfg":
            return "->"
        return ""

    def _draw_gui():
        from ui.widgets import draw_styled_frame
        b = board
        bw = int(getattr(b, "display_width", 320))
        bh = int(getattr(b, "display_height", 320))
        compact = (bw < 280) or (bh < 200)
        if compact:
            x, y, w, h = 4, 4, max(120, bw - 8), max(96, bh - 8)
            hdr_h, row_h, ftr_h = 14, 14, 14
        else:
            x, y, w, h = 24, 62, 272, 184
            hdr_h, row_h, ftr_h = 20, 22, 22
        c_bg = theme.color("bg")
        c_surf = theme.color("surface")
        c_hdr = theme.color("header_bg", default="accent")
        c_hfg = theme.color("header_fg", default="accent_fg")
        c_txt = theme.color("text")
        c_mut = theme.color("text_muted")
        c_sbg = theme.color("sel_bg")
        c_sfg = theme.color("sel_fg")
        c_foc = theme.color("border_focus", default="accent")
        bdr_style = theme.style_token("border_style", "single") if hasattr(theme, "style_token") else "single"

        if not compact:
            b.fill_rect(x + 3, y + 3, w, h, c_bg)
        b.fill_rect(x, y, w, h, c_surf)
        b.fill_rect(x + 1, y + 1, w - 2, hdr_h, c_hdr)
        b.text("QUICK SETTINGS", x + (6 if compact else 8), y + max(2, (hdr_h - 8) // 2), c_hfg)
        draw_styled_frame(b, x, y, w, h, c_hdr, bg_col=c_bg, style=bdr_style)

        ry = y + hdr_h + (2 if compact else 6)
        max_ch = max(8, (w - 16) // 6)
        for i, (rid, lbl) in enumerate(_QS_ROWS):
            if ry + row_h > y + h - ftr_h:
                break
            is_sel = (i == sel)
            val = _row_val(rid)
            rh_box = row_h - 2
            b.fill_rect(x + 4, ry, w - 8, rh_box, c_sbg if is_sel else c_surf)
            if is_sel:
                b.rect(x + 4, ry, w - 8, rh_box, c_foc)
            fg = c_sfg if is_sel else c_txt
            ty = ry + max(2, (rh_box - 8) // 2)
            b.text((("> " if is_sel else "  ") + lbl)[:max_ch], x + 8, ty, fg)
            if val:
                b.text(val, x + w - 8 - len(val) * 6, ty, fg if is_sel else c_mut)
            ry += row_h

        b.hline(x + 4, y + h - ftr_h, w - 8, c_hdr)
        b.text("L/R:Adj ENT:Open ESC:Back"[:max_ch], x + 8, y + h - ftr_h + max(2, (ftr_h - 8) // 2), c_mut)
        b.show()

    def _draw_tui():
        b = board
        bw = int(getattr(b, "display_width", 320))
        bh = int(getattr(b, "display_height", 320))
        compact = (bw < 280) or (bh < 200)
        c_bg = theme.color("bg")
        c_acc = theme.color("accent")
        c_txt = theme.color("text")
        c_mut = theme.color("text_muted")
        c_sbg = theme.color("sel_bg")
        c_sfg = theme.color("sel_fg")
        cw = 6
        rh = 11 if compact else 12
        max_cols = max(20, bw // cw)
        cols = min(38, max_cols - 2) if compact else 38
        col0 = max(0, (max_cols - cols) // 2)
        row0 = 1 if compact else 5
        bx, by = col0 * cw, row0 * rh

        b.fill_rect(bx, by, cols * cw, (len(_QS_ROWS) + 5) * rh, c_bg)
        top = "+--- QUICK SETTINGS " + ("-" * (cols - 21)) + "+"
        sep = "+" + ("-" * (cols - 2)) + "+"
        b.text(top[:cols], bx, by, c_acc)
        b.text("|" + (" " * (cols - 2)) + "|", bx, by + rh, c_acc)

        for i, (rid, lbl) in enumerate(_QS_ROWS):
            ry = by + (i + 2) * rh
            is_sel = (i == sel)
            val = _row_val(rid)
            inner_w = cols - 4
            left = ("> " if is_sel else "  ") + lbl
            pad = max(1, inner_w - len(left) - len(val))
            line_in = (left + (" " * pad) + val)[:inner_w]
            b.text("|", bx, ry, c_acc)
            b.fill_rect(bx + cw, ry, (cols - 2) * cw, rh, c_sbg if is_sel else c_bg)
            b.text(" " + line_in + " ", bx + cw, ry, c_sfg if is_sel else c_txt)
            b.text("|", bx + (cols - 1) * cw, ry, c_acc)

        fy = by + (len(_QS_ROWS) + 2) * rh
        b.text(sep[:cols], bx, fy, c_acc)
        hint = " L/R:Adj  ENT:Open  ESC:Close"
        b.text("|" + (hint + (" " * max(0, cols - 2 - len(hint))))[:cols - 2] + "|", bx, fy + rh, c_mut)
        b.text(sep[:cols], bx, fy + 2 * rh, c_acc)
        b.show()

    def _draw():
        if is_tui:
            _draw_tui()
        else:
            _draw_gui()

    def _step(rid, delta):
        nonlocal lcd_v, kb_v, snd_v
        if rid == "lcd_bl":
            nv = max(10, min(100, lcd_v + (10 if delta >= 0 else -10)))
            if nv != lcd_v:
                lcd_v = nv
                board.set_backlight(lcd_v)
                dirty_cfg["lcd_brightness"] = lcd_v
                return True
        elif rid == "kb_bl":
            nv = max(0, min(100, kb_v + (10 if delta >= 0 else -10)))
            if nv != kb_v:
                kb_v = nv
                board.set_kb_backlight(kb_v)
                dirty_cfg["kb_brightness"] = kb_v
                return True
        elif rid == "sound":
            snd_v = not snd_v
            if hasattr(board, "config") and isinstance(board.config, dict):
                board.config["sound"] = snd_v
            dirty_cfg["sound"] = snd_v
            return True
        return False

    _draw()
    board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)
    result = None

    try:
        while True:
            k = poll_fn() if poll_fn else None
            if not k:
                _idle_tick()
                continue
            ku = str(k).upper()
            if ku in ("ESC", "BACK", "BACKSPACE"):
                board.beep(900, 10)
                break
            if ku == "UP":
                sel = (sel - 1) % len(_QS_ROWS)
                board.beep(1100, 8)
                _draw()
            elif ku == "DOWN":
                sel = (sel + 1) % len(_QS_ROWS)
                board.beep(1100, 8)
                _draw()
            elif ku in ("LEFT", "RIGHT"):
                rid = _QS_ROWS[sel][0]
                if _step(rid, -1 if ku == "LEFT" else 1):
                    board.beep(1250 if ku == "RIGHT" else 1050, 8)
                    _draw()
            elif ku in ("ENTER", "RETURN", "SPACE", " "):
                rid = _QS_ROWS[sel][0]
                board.beep(1350, 12)
                if rid == "sound":
                    _step(rid, 1)
                    _draw()
                elif rid == "wifi":
                    result = "OPEN_NET_WIFI"
                    break
                elif rid == "sleep":
                    result = "SLEEP_NOW"
                    break
                elif rid == "all_cfg":
                    result = "OPEN_SETTINGS"
                    break
    except KeyboardInterrupt:
        pass
    finally:
        # Persist any modified settings ONCE on close (minimizes SD/flash wear)
        if dirty_cfg and cfg is not None:
            try:
                for ck, cv in dirty_cfg.items():
                    cfg.set(ck, cv, save_now=False)
                cfg.save()
            except Exception:
                pass
        board.clear_input()
        gc.collect()

    return result
