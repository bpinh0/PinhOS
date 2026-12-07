# PinhOS Phase 5.5 — On-Demand Left/Right Settings Value Adjuster (ui/_menu_adj.py)
# Split out of ui/menu.py so ui/menu.mpy stays compact (~26 KB) on RP2350 520 KB SRAM.
# Loaded transiently on LEFT/RIGHT/ENTER and unloaded via MemGuard.reclaim(1) (#91, #98).


def _step_from_tuple(opts, cur, step, wrap=False):
    """Step through an ordered tuple of option values (clamped for L/R, wrapped for ENTER)."""
    idx = opts.index(cur) if cur in opts else 0
    nxt = idx + (1 if step >= 0 else -1)
    if wrap:
        nxt = nxt % len(opts)
    else:
        nxt = max(0, min(len(opts) - 1, nxt))
    return opts[nxt]


def step_menu_option(aid, step, board, ui, cfg=None, wrap=False):
    """
    Adjust a Settings option value by step (-1 LEFT / +1 RIGHT) in place (#91, #98).
    Returns (status_msg, status_kind) if aid is an adjustable option, or None for action/submenu rows.
    """
    if aid == "set:mode":
        modes = tuple(m.lower() for m in (board.supported_ui_modes() if (board is not None and hasattr(board, "supported_ui_modes")) else ("gui", "tui")))
        if "modern" in modes:
            cur = str(cfg.get("ui_mode", ui.mode) if cfg else ui.mode).lower()
            nxt = _step_from_tuple(modes, cur, step, wrap=True)
            if nxt == "modern":
                if cfg:
                    cfg.set("ui_mode", "modern", save_now=True, board=board)
                if hasattr(board, "request_ui_mode_transition"):
                    board.request_ui_mode_transition("modern")
                return "UI Mode: MODERN (restart session)", "warn"
            ui.set_mode(nxt, persist=True)
            return "UI Mode: " + ui.mode_badge, "ok"
        ui.toggle_mode(persist=True)
        return "UI Mode: " + ui.mode_badge, "ok"
    if aid == "set:layout":
        cur = str(cfg.get("launcher_layout", "grid") if cfg else "grid").lower()
        nxt = _step_from_tuple(("grid", "list"), cur, step, wrap=True)
        if cfg:
            cfg.set("launcher_layout", nxt, save_now=True)
        return "Layout: " + nxt.upper(), "ok"
    if aid == "set:boot_scr":
        cur = str(cfg.get("boot_screen", "desktop") if cfg else "desktop").lower()
        nxt = _step_from_tuple(("desktop", "drawer"), cur, step, wrap=True)
        if cfg:
            cfg.set("boot_screen", nxt, save_now=True)
        return "Boot Screen: " + ("HOME" if nxt == "desktop" else "DRAWER"), "ok"
    if aid == "set:wifi_ind":
        from net.wifi import WIFI_INDICATOR_MODES
        cur = str(cfg.get("wifi_indicator", "bars") if cfg else "bars").lower()
        nxt = _step_from_tuple(WIFI_INDICATOR_MODES, cur, step, wrap=True)
        if cfg:
            cfg.set("wifi_indicator", nxt, save_now=True)
        return "Wi-Fi Bar: " + nxt.upper().replace("_", "+"), "ok"
    if aid == "set:bat_ind":
        cur = str(cfg.get("battery_indicator", "both") if cfg else "both").lower()
        nxt = _step_from_tuple(("both", "icon", "pct", "off"), cur, step, wrap=True)
        if cfg:
            cfg.set("battery_indicator", nxt, save_now=True)
        return "Battery Bar: " + nxt.upper(), "ok"
    if aid == "set:sound":
        nxt = not bool(cfg.get("sound", True) if cfg else True)
        if cfg:
            cfg.set("sound", nxt, save_now=True)
        if hasattr(board, "config") and isinstance(board.config, dict):
            board.config["sound"] = nxt
        return "Key Sound: " + ("ON" if nxt else "OFF"), "ok"
    if aid == "set:lcd_bl":
        opts = (10, 20, 30, 40, 50, 60, 70, 80, 90, 100)
        cur = max(10, min(100, ((int(board.get_backlight()) + 5) // 10) * 10))
        nv = _step_from_tuple(opts, cur, step, wrap=wrap)
        board.set_backlight(nv)
        if cfg:
            cfg.set("lcd_brightness", nv, save_now=True)
        return "LCD Backlight: {}%".format(nv), "ok"
    if aid == "set:kb_bl":
        opts = (0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100)
        cur = max(0, min(100, ((int(board.get_kb_backlight()) + 5) // 10) * 10))
        nv = _step_from_tuple(opts, cur, step, wrap=wrap)
        board.set_kb_backlight(nv)
        if cfg:
            cfg.set("kb_brightness", nv, save_now=True)
        return "KB Backlight: {}%".format(nv), "ok"
    if aid == "set:ram_warn":
        opts = (30, 35, 40, 45, 50, 60)
        nv = _step_from_tuple(opts, int(cfg.get("ram_warn_pct", 40) if cfg else 40), step, wrap=wrap)
        if cfg:
            cfg.set("ram_warn_pct", nv, save_now=True)
            if int(cfg.get("ram_crit_pct", 25)) >= nv:
                cfg.set("ram_crit_pct", max(10, nv - 10), save_now=True)
        return "RAM Warn: <{}% free".format(nv), "ok"
    if aid == "set:ram_crit":
        opts = (15, 20, 25, 30, 35)
        nv = _step_from_tuple(opts, int(cfg.get("ram_crit_pct", 25) if cfg else 25), step, wrap=wrap)
        if cfg:
            if nv >= int(cfg.get("ram_warn_pct", 40)):
                nv = opts[0]
            cfg.set("ram_crit_pct", nv, save_now=True)
        return "RAM Crit: <{}% free".format(nv), "ok"
    if aid == "set:cpu_warn":
        opts = (30, 40, 50, 60, 70)
        nv = _step_from_tuple(opts, int(cfg.get("cpu_warn_pct", 50) if cfg else 50), step, wrap=wrap)
        if cfg:
            cfg.set("cpu_warn_pct", nv, save_now=True)
            if int(cfg.get("cpu_crit_pct", 80)) <= nv:
                cfg.set("cpu_crit_pct", min(95, nv + 15), save_now=True)
        return "CPU Warn: >={}%".format(nv), "ok"
    if aid == "set:cpu_crit":
        opts = (60, 70, 80, 90)
        nv = _step_from_tuple(opts, int(cfg.get("cpu_crit_pct", 80) if cfg else 80), step, wrap=wrap)
        if cfg:
            if nv <= int(cfg.get("cpu_warn_pct", 50)):
                nv = opts[-1]
            cfg.set("cpu_crit_pct", nv, save_now=True)
        return "CPU Crit: >={}%".format(nv), "ok"
    if aid == "set:bat_warn":
        opts = (15, 20, 25, 30, 35, 40)
        nv = _step_from_tuple(opts, int(cfg.get("bat_warn_pct", 25) if cfg else 25), step, wrap=wrap)
        if cfg:
            cfg.set("bat_warn_pct", nv, save_now=True)
            if int(cfg.get("bat_crit_pct", 10)) >= nv:
                cfg.set("bat_crit_pct", max(5, nv - 10), save_now=True)
        return "BAT Warn: <={}%".format(nv), "ok"
    if aid == "set:bat_crit":
        opts = (5, 10, 15, 20)
        nv = _step_from_tuple(opts, int(cfg.get("bat_crit_pct", 10) if cfg else 10), step, wrap=wrap)
        if cfg:
            if nv >= int(cfg.get("bat_warn_pct", 25)):
                nv = opts[0]
            cfg.set("bat_crit_pct", nv, save_now=True)
        return "BAT Crit: <={}%".format(nv), "ok"
    if aid == "set:time_fmt":
        cur = str(cfg.get("time_format", "24h") if cfg else "24h").lower()
        nxt = _step_from_tuple(("24h", "12h"), cur, step, wrap=True)
        if cfg:
            cfg.set("time_format", nxt, save_now=True)
        return "Time Format: " + nxt.upper(), "ok"
    if aid == "set:date_fmt":
        cur = str(cfg.get("date_format", "YMD") if cfg else "YMD").upper()
        nxt = _step_from_tuple(("YMD", "DMY", "MDY"), cur, step, wrap=True)
        if cfg:
            cfg.set("date_format", nxt, save_now=True)
        lbl = {"DMY": "EU (DD/MM/YYYY)", "MDY": "US (MM/DD/YYYY)"}.get(nxt, "ISO (YYYY-MM-DD)")
        return "Date Format: " + lbl, "ok"
    if aid == "ntp:auto":
        nxt = not bool(cfg.get("ntp_auto", True) if cfg else True)
        if cfg:
            cfg.set("ntp_auto", nxt, save_now=True)
        return "Auto-NTP: " + ("ON" if nxt else "OFF"), "ok"
    if aid == "ntp:resync":
        opts = (0, 1800, 3600, 10800, 21600)
        nxt = _step_from_tuple(opts, int(cfg.get("ntp_resync_s", 3600) if cfg else 3600), step, wrap=wrap)
        if cfg:
            cfg.set("ntp_resync_s", nxt, save_now=True)
        lbl = "OFF" if nxt <= 0 else ("{}h".format(nxt // 3600) if nxt >= 3600 else "{}m".format(nxt // 60))
        return "NTP Resync: " + lbl, "ok"
    if aid == "ntp:tz":
        opts = tuple(range(-12, 15))
        nxt = _step_from_tuple(opts, int(cfg.get("tz_offset_h", 0) if cfg else 0), step, wrap=wrap)
        if cfg:
            cfg.set("tz_offset_h", nxt, save_now=True)
        return "Timezone: UTC{}{}".format("+" if nxt >= 0 else "", nxt), "ok"
    if aid == "set:idle_dim":
        opts = (0, 30, 60, 120, 300, 600)
        nxt = _step_from_tuple(opts, int(cfg.get("idle_dim_s", 120) if cfg else 120), step, wrap=wrap)
        if cfg:
            cfg.set("idle_dim_s", nxt, save_now=True)
        if hasattr(board, "set_idle_dim_timeout"):
            board.set_idle_dim_timeout(nxt)
        lbl = "OFF" if nxt <= 0 else ("{}m".format(nxt // 60) if nxt >= 60 else "{}s".format(nxt))
        return "Auto-Dim (10%): " + lbl, "ok"
    if aid == "set:sleep_to":
        opts = (0, 60, 120, 300, 600)
        nxt = _step_from_tuple(opts, int(cfg.get("sleep_timeout_s", 300) if cfg else 300), step, wrap=wrap)
        if cfg:
            cfg.set("sleep_timeout_s", nxt, save_now=True)
        lbl = "OFF" if nxt <= 0 else "{} min".format(nxt // 60)
        return "Auto-Sleep: " + lbl, "ok"
    if aid == "set:swap_kb":
        opts = (0, 128, 256, 512, 1024, 2048, 4096)
        nxt = _step_from_tuple(opts, int(cfg.get("swap_max_kb", 512) if cfg else 512), step, wrap=wrap)
        if cfg:
            cfg.set("swap_max_kb", nxt, save_now=True)
            cfg.set("swap_enabled", nxt > 0, save_now=True)
        try:
            from core.swap import get_swap_manager
            get_swap_manager().set_max_kb(nxt)
        except Exception:
            pass
        lbl = "OFF" if nxt <= 0 else ("{} MB".format(nxt // 1024) if nxt >= 1024 else "{} KB".format(nxt))
        return "SD Swap Quota: " + lbl, "ok"
    if aid == "set:soft_wdt":
        opts = (0, 15, 30, 60)
        nxt = _step_from_tuple(opts, int(cfg.get("soft_wdt_s", 30) if cfg else 30), step, wrap=wrap)
        if cfg:
            cfg.set("soft_wdt_s", nxt, save_now=True)
        try:
            import sys as _sws
            _w = _sws.modules.get("__pinhos_wdt__")
            if _w is not None and hasattr(_w, "set_soft_timeout_s"):
                _w.set_soft_timeout_s(nxt)
        except Exception:
            pass
        lbl = "OFF" if nxt <= 0 else "{}s".format(nxt)
        return "Soft Watchdog: " + lbl, ("warn" if nxt <= 0 else "ok")
    if aid == "set:wdt_to":
        opts = (0, 4000, 6000, 8000)
        nxt = _step_from_tuple(opts, int(cfg.get("wdt_timeout_ms", 8000) if cfg else 8000), step, wrap=wrap)
        if cfg:
            cfg.set("wdt_timeout_ms", nxt, save_now=True)
        lbl = "OFF" if nxt <= 0 else "{}s (max 8.3s)".format(nxt // 1000)
        return "Watchdog: {} (next boot)".format(lbl), ("warn" if nxt <= 0 else "ok")
    if aid == "wifi:auto":
        from net.wifi import get_wifi_manager
        wm = get_wifi_manager()
        nxt = not wm.get_auto_connect()
        wm.set_auto_connect(nxt)
        return "Auto-Connect: " + ("ON" if nxt else "OFF"), "ok"
    if aid == "wifi:softap_fb":
        nxt = not bool(cfg.get("softap_fallback", True) if cfg else True)
        if cfg:
            cfg.set("softap_fallback", nxt, save_now=True)
        return "SoftAP Auto-Fallback: " + ("ON" if nxt else "OFF"), "ok"
    if aid == "web:auto":
        nxt = not bool(cfg.get("webportal_autostart", False) if cfg else False)
        if cfg:
            cfg.set("webportal_autostart", nxt, save_now=True)
        return "Auto-Start WebPortal: " + ("ON" if nxt else "OFF"), "ok"
    if aid == "set:lnk_auto":
        nxt = not bool(cfg.get("serial_link_autostart", False) if cfg else False)
        if cfg:
            cfg.set("serial_link_autostart", nxt, save_now=True)
        return "Auto-Start Serial Link: " + ("ON" if nxt else "OFF"), "ok"
    if aid == "ota:channel":
        cur = str(cfg.get("ota_channel", "stable") if cfg else "stable").lower()
        nxt = "beta" if cur != "beta" else "stable"
        if cfg:
            cfg.set("ota_channel", nxt, save_now=True)
        return "OTA Channel: " + ("BETA / NIGHTLY" if nxt == "beta" else "STABLE"), "ok"
    if aid == "set:fn_lock":
        cur = bool(getattr(board, "fn_lock", False)) if hasattr(board, "fn_lock") else bool(cfg.get("fn_lock", False) if cfg else False)
        nxt = not cur
        if cfg:
            cfg.set("fn_lock", nxt, save_now=True)
        if hasattr(board, "set_fn_lock"):
            board.set_fn_lock(nxt)
        return "Fn Lock: " + ("ON (Nav)" if nxt else "OFF"), "ok"
    return None
