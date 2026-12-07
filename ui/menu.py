# PinhOS Phase 3 — Hierarchical Launcher Menu, Android-Style Settings Tree & Log Viewer (ui/menu.py)
# Declarative lightweight dicts/tuples; reuses 2-row dirty ListMenu for < 2 KB SRAM delta.
# Zero hardcoded GPIO pins; all input polled via board.poll_key().

import os
import gc
import time


def _sleep_ms(ms):
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(int(ms))
    else:
        time.sleep(ms / 1000.0)


from ui.widgets import (
    DASHBOARD_ACTIONS,
    TOOL_MAP,
    confirm_dialog,
    show_screenshot_toast,
    show_toast_dialog,
)

MENU_TREE = {
    "toolkit": ("Toolkit", (
        {"id": "tool:shell", "label": "BusyBox Shell (sh)", "badge": "[B]"},
        {"id": "tool:uart", "label": "UART Serial Console", "badge": "[U]"},
        {"id": "tool:net", "label": "Net Probes", "badge": "[N]"},
    )),
    "files": ("Files & Editor", (
        {"id": "tool:files", "label": "File Manager (/sd)", "badge": "[F]"},
        {"id": "tool:editor", "label": "Text / Config Editor", "badge": "[E]"},
    )),
    "system": ("System", (
        {"id": "tool:sysmon", "label": "System Monitor"},
        {"id": "cat:sys_alerts", "label": "Monitor Alerts", "badge": ">"},
        {"id": "act:logs", "label": "Logs"},
        {"id": "cat:sys_diag", "label": "Diagnostics", "badge": ">"},
        {"id": "cat:sys_storage", "label": "Storage & Backup", "badge": ">"},
        {"id": "cat:sys_about", "label": "About", "badge": ">"},
        {"id": "cat:sys_power", "label": "Power", "badge": ">"},
    )),
    "sys_alerts": ("Monitor Alerts", (
        {"id": "set:ram_warn", "label": "RAM Warn (Amber <)", "dyn": "ram_warn"},
        {"id": "set:ram_crit", "label": "RAM Crit (Red <)", "dyn": "ram_crit"},
        {"id": "set:cpu_warn", "label": "CPU Warn (Amber >=)", "dyn": "cpu_warn"},
        {"id": "set:cpu_crit", "label": "CPU Crit (Red >=)", "dyn": "cpu_crit"},
        {"id": "set:bat_warn", "label": "BAT Warn (Amber <=)", "dyn": "bat_warn"},
        {"id": "set:bat_crit", "label": "BAT Crit (Red <=)", "dyn": "bat_crit"},
    )),
    "sys_diag": ("Diagnostics", (
        {"id": "act:selftest", "label": "Run Self-Test"},
        {"id": "ota:tls_bench", "label": "TLS Headroom Benchmark"},
    )),
    "sys_storage": ("Storage & Backup", (
        {"id": "act:sd_diag", "label": "SD Diag & App Cleaner"},
        {"id": "set:swap_kb", "label": "SD Swap Quota", "dyn": "swap_kb"},
        {"id": "cfg:save_snap", "label": "Save Config Snapshot"},
        {"id": "act:swap_clr", "label": "Clear Swap Cache", "dyn": "swap_used"},
        {"id": "cfg:load_snap", "label": "Restore Config Snapshot", "dyn": "snap_st"},
    )),
    "sys_about": ("About", (
        {"id": "info:version", "label": "OS & UF2 Version", "dyn": "os_ver"},
        {"id": "info:board", "label": "Board & SRAM Summary", "dyn": "sram_kb"},
        {"id": "info:legal", "label": "License & Legal Notices"},
    )),
    "sys_power": ("Power", (
        {"id": "info:bat_rtc", "label": "Battery & RTC Info", "dyn": "bat_pct"},
        {"id": "act:sleep", "label": "Sleep Now"},
        {"id": "act:reboot", "label": "Reboot PinhOS"},
    )),
    "settings": ("Settings", (
        {"id": "goto:net", "label": "Wi-Fi & Network", "badge": "->"},
        {"id": "cat:set_display", "label": "Display & Sound", "badge": ">"},
        {"id": "cat:set_iface", "label": "Interface", "badge": ">"},
        {"id": "cat:set_time", "label": "Date & Time", "badge": ">"},
        {"id": "cat:set_power", "label": "Power & Performance", "badge": ">"},
    )),
    "set_display": ("Display & Sound", (
        {"id": "cat:set_theme", "label": "Theme", "dyn": "theme_name"},
        {"id": "set:lcd_bl", "label": "LCD Backlight", "dyn": "lcd_bl"},
        {"id": "set:kb_bl", "label": "KB Backlight", "dyn": "kb_bl"},
        {"id": "set:sound", "label": "Key Sound / Beep", "dyn": "sound"},
    )),
    "set_iface": ("Interface", (
        {"id": "set:mode", "label": "UI Mode", "dyn": "ui_mode"},
        {"id": "set:layout", "label": "App Drawer Style", "dyn": "layout"},
        {"id": "set:boot_scr", "label": "Boot Screen", "dyn": "boot_scr"},
        {"id": "set:fn_lock", "label": "Fn Lock (Nav Keys)", "dyn": "fn_lock", "cap": "fn_lock"},
        {"id": "set:wifi_ind", "label": "Wi-Fi Indicator", "dyn": "wifi_ind"},
        {"id": "set:bat_ind", "label": "Battery Indicator", "dyn": "bat_ind"},
    )),
    "set_time": ("Date & Time", (
        {"id": "ntp:tz", "label": "Timezone Offset", "dyn": "tz_off"},
        {"id": "set:time_fmt", "label": "Time Format", "dyn": "time_fmt"},
        {"id": "set:date_fmt", "label": "Date Format", "dyn": "date_fmt"},
        {"id": "ntp:auto", "label": "Auto-NTP", "dyn": "ntp_auto"},
        {"id": "ntp:resync", "label": "NTP Resync Interval", "dyn": "ntp_resync"},
        {"id": "ntp:sync", "label": "Sync NTP Clock Now"},
        {"id": "rtc:date", "label": "Set Date (Manual)", "dyn": "rtc_date"},
        {"id": "rtc:time", "label": "Set Time (Manual)", "dyn": "rtc_time"},
    )),
    "set_power": ("Power & Performance", (
        {"id": "set:idle_dim", "label": "Auto-Dim", "dyn": "idle_dim"},
        {"id": "set:sleep_to", "label": "Auto-Sleep Timer", "dyn": "sleep_to"},
        {"id": "set:cpu_mhz", "label": "CPU Clock Profile", "dyn": "cpu_mhz"},
        {"id": "set:soft_wdt", "label": "Soft Watchdog Timeout", "dyn": "soft_wdt"},
        {"id": "set:wdt_to", "label": "Hardware Watchdog", "dyn": "wdt_to"},
    )),
    "net": ("Network", (
        {"id": "cat:net_wifi", "label": "Wi-Fi", "badge": ">"},
        {"id": "ble:open", "label": "Bluetooth", "dyn": "ble_st"},
        {"id": "cat:net_remote", "label": "Remote Access", "badge": ">"},
        {"id": "cat:net_updates", "label": "Updates & Store", "badge": ">"},
    )),
    "net_wifi": ("Wi-Fi", (
        {"id": "wifi:scan", "label": "Scan & Connect"},
        {"id": "wifi:saved", "label": "Saved Networks"},
        {"id": "wifi:auto", "label": "Auto-Connect", "dyn": "wifi_auto"},
        {"id": "wifi:softap", "label": "SoftAP Setup Portal", "dyn": "softap_st"},
        {"id": "wifi:softap_fb", "label": "SoftAP Auto-Fallback", "dyn": "softap_fb"},
        {"id": "wifi:country", "label": "Wi-Fi Country Code", "dyn": "wifi_cc"},
        {"id": "wifi:off", "label": "Disconnect Wi-Fi"},
    )),
    "net_remote": ("Remote Access", (
        {"id": "web:toggle", "label": "WebPortal IDE", "dyn": "web_st"},
        {"id": "web:info", "label": "WebPortal URL & QR"},
        {"id": "web:auto", "label": "Auto-Start WebPortal", "dyn": "web_auto"},
        {"id": "act:repl", "label": "USB Serial Link", "dyn": "serial_link"},
        {"id": "set:lnk_auto", "label": "Auto-Start Serial Link", "dyn": "lnk_auto"},
    )),
    "net_updates": ("Updates & Store", (
        {"id": "ota:check_update", "label": "Check for Updates"},
        {"id": "ota:channel", "label": "Beta / Nightly Updates", "dyn": "ota_ch"},
        {"id": "store:open", "label": "App & Theme Store"},
        {"id": "sync:themes", "label": "GitHub: Sync Themes"},
        {"id": "sync:apps", "label": "GitHub: Sync Apps"},
        {"id": "ota:repo", "label": "Update Source", "dyn": "ota_repo"},
        {"id": "ota:repo_reset", "label": "Reset Source to Official"},
    )),
}

_SEARCH_NODES = (
    ("system", "SYS"), ("sys_alerts", "SYS>Alerts"), ("sys_diag", "SYS>Diag"),
    ("sys_storage", "SYS>Store"), ("sys_about", "SYS>About"), ("sys_power", "SYS>Power"),
    ("settings", "CFG"), ("set_display", "CFG>Disp"), ("set_iface", "CFG>UI"),
    ("set_time", "CFG>Time"), ("set_power", "CFG>Power"),
    ("net", "NET"), ("net_wifi", "NET>WiFi"), ("net_remote", "NET>Rem"), ("net_updates", "NET>Upd"),
)

_SEARCH_ALIASES = (
    ("brightness", "backlight"),
    ("restart", "reboot"),
    ("clock", "time"),
    ("volume", "sound"),
    ("update", "ota"),
    ("ble", "bluetooth"),
    ("hid", "bluetooth"),
)

_SEARCH_CAP = 8


def _norm_search(s):
    return str(s).lower().replace("-", "").replace(" ", "")


def _search_matches_label(nq, label):
    if not nq:
        return True
    nl = _norm_search(label)
    if nq in nl:
        return True
    if len(nq) >= 3:
        for alias, target in _SEARCH_ALIASES:
            if (alias.startswith(nq) or nq in alias) and target in nl:
                return True
    return False

def _idle_wait(ms=30):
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
    _sleep_ms(ms)


def show_info_dialog(board, ui, title, lines, kind="info"):
    """Modal informational Dialog dismissed by ENTER/ESC/BACKSPACE."""
    from ui.widgets import Dialog, dialog_bounds
    dx, dy, dw, dh = dialog_bounds(board, pref_w=288, pref_h=176)
    dlg = Dialog(dx, dy, dw, dh, title=title, lines=lines, footer="[ENTER/ESC/BS] Back", kind=kind)
    ui.add_widget(dlg)
    ui.render(force=False)
    board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)
    try:
        while True:
            k = poll_fn() if poll_fn else None
            if k and str(k).upper() in ("ENTER", "ESC", "SPACE", " ", "BACK", "BACKSPACE"):
                board.beep(1000, 10); break
            _idle_wait(30)
    except KeyboardInterrupt:
        pass
    ui.remove_widget(dlg)
    ui.mark_all_dirty(True)
    board.clear_input()


def open_log_viewer(board, ui, logger, kind="system"):
    import sys
    gc.collect()
    import ui._log_view as _lv
    try:
        return _lv.open_log_viewer(board, ui, logger, kind=kind)
    finally:
        _lv = None
        sys.modules.pop("ui._log_view", None)
        gc.collect()


def _scan_apps(sandbox, apps_dir="/sd/pinhos/apps"):
    import sys
    items = []
    try:
        names = sorted([f for f in os.listdir(apps_dir) if f.endswith(".py") and not f.startswith("_")])
    except OSError:
        names = []
    inspect_fn = sandbox.inspect if sandbox is not None else None
    loaded_sbx = False
    if inspect_fn is None and names:
        try:
            from core.sandbox import inspect_app
            inspect_fn = inspect_app
            loaded_sbx = True
        except Exception:
            inspect_fn = None
    for fname in names:
        fpath = apps_dir.rstrip("/") + "/" + fname
        label, badge = fname[:-3], "[APP]"
        if inspect_fn is not None:
            try:
                meta = inspect_fn(fpath)
                label = str(meta.get("name", label))[:26]
                badge = "v" + str(meta.get("version", "1.0"))[:6]
            except Exception:
                badge = "[RAW]"
        items.append({"id": "app:" + fpath, "label": label, "badge": badge})
    if loaded_sbx:
        inspect_fn = None
        sys.modules.pop("core.sandbox", None)
        gc.collect()
    return items or [{"id": "", "label": "(No apps in /sd/pinhos/apps)", "badge": ""}]


def _dyn_badge(tag, board, ui, manifest, cfg=None):
    if tag == "net_link":
        return "[NET ->]"
    if tag == "iface_badge":
        return ui.mode_badge + " >"
    if tag == "perf_badge":
        try:
            import machine
            mhz = machine.freq() // 1000000
        except Exception:
            mhz = int(cfg.get("cpu_freq_mhz", 150) if cfg else 150)
        return "{}MHz >".format(mhz)
    if tag == "remote_badge":
        try:
            import sys
            m = sys.modules.get("main") or sys.modules.get("_pinhos_main")
            rs = getattr(m, "runtime_state", {}) if m else {}
            if rs.get("web_active"):
                return "WEB >"
            if rs.get("serial_link"):
                return "LNK >"
        except Exception:
            pass
        return "OFF >"
    if tag == "power_badge":
        return "{}% >".format(board.get_battery().get("percent", 0))
    if tag == "boot_scr":
        return "HOME" if str(cfg.get("boot_screen", "desktop") if cfg else "desktop").lower() == "desktop" else "DRAWER"
    if tag == "wifi_st":
        try:
            from net.wifi import get_wifi_manager
            st = get_wifi_manager().status()
            if st.get("ap_active"):
                return "AP " + str(st.get("ap_ip", "192.168.4.1"))[:11]
            return st["ip"][:15] if st.get("connected") else "OFF"
        except Exception:
            return "OFF"
    if tag == "ble_st":
        try:
            import sys
            bmod = sys.modules.get("net.ble")
            if bmod is not None and hasattr(bmod, "get_ble_badge_state"):
                bst = str(bmod.get_ble_badge_state() or "OFF").upper()
                if bst == "CONNECTED":
                    return "CONN >"
                if bst == "SCANNING":
                    return "SCAN >"
                if bst == "CONNECTING":
                    return "PAIR >"
                if bst == "IDLE":
                    return "IDLE >"
        except Exception:
            pass
        return ">"
    if tag == "softap_st":
        try:
            from net.wifi import get_wifi_manager
            return "ON [QR]" if get_wifi_manager().softap_active else "[AP]"
        except Exception:
            return "[AP]"
    if tag == "softap_fb":
        return "ON" if (cfg.get("softap_fallback", True) if cfg else True) else "OFF"
    if tag == "ota_repo":
        rp = str(cfg.get("ota_repo", "bpinh0/PinhOS") if cfg else "bpinh0/PinhOS")
        return rp[-14:]
    if tag == "ota_ch":
        ch = str(cfg.get("ota_channel", "stable") if cfg else "stable").lower()
        return "BETA" if ch == "beta" else "STABLE"
    if tag == "fn_lock":
        on = bool(getattr(board, "fn_lock", False)) if hasattr(board, "fn_lock") else bool(cfg.get("fn_lock", False) if cfg else False)
        return "ON" if on else "OFF"
    if tag == "idle_dim":
        sec = int(cfg.get("idle_dim_s", 120) if cfg else 120)
        if sec <= 0:
            return "OFF"
        return "{}m".format(sec // 60) if sec >= 60 else "{}s".format(sec)
    if tag == "ui_summary":
        return "{} / {}%".format(ui.mode_badge, board.get_backlight())
    if tag == "bat_pct":
        return "{}%".format(board.get_battery().get("percent", 0))
    if tag == "os_ver":
        return "v" + str(manifest.get("version", "1.0.0-alpha.5.0"))[:11]
    if tag == "theme_name":
        return ui.theme.name.split()[0][:10] + " >"
    if tag == "ui_mode":
        return ui.mode_badge
    if tag == "wifi_auto":
        try:
            from net.wifi import get_wifi_manager
            return "ON" if get_wifi_manager().get_auto_connect() else "OFF"
        except Exception:
            return "OFF"
    if tag == "wifi_cc":
        cc = str(cfg.get("wifi_country", "XX") if cfg else "XX").strip().upper()
        return "XX!" if (len(cc) != 2 or cc == "XX") else cc
    if tag == "ntp_auto":
        return "ON" if (cfg.get("ntp_auto", True) if cfg else True) else "OFF"
    if tag == "ntp_resync":
        sec = int(cfg.get("ntp_resync_s", 3600) if cfg else 3600)
        if sec <= 0:
            return "OFF"
        return "{}h".format(sec // 3600) if sec >= 3600 else "{}m".format(sec // 60)
    if tag == "tz_off":
        tz = int(cfg.get("tz_offset_h", 0) if cfg else 0)
        return "UTC{}{}".format("+" if tz >= 0 else "", tz)
    if tag == "snap_st":
        try:
            return "READY" if (cfg and cfg.has_snapshot()) else "NONE"
        except Exception:
            return "NONE"
    if tag == "cpu_mhz":
        try:
            import machine
            mhz = machine.freq() // 1000000
        except Exception:
            mhz = int(cfg.get("cpu_freq_mhz", 150) if cfg else 150)
        return "{}MHz".format(mhz)
    if tag == "wifi_ind":
        return str(cfg.get("wifi_indicator", "bars") if cfg else "bars").upper().replace("_", "+")
    if tag == "bat_ind":
        return str(cfg.get("battery_indicator", "both") if cfg else "both").upper()
    if tag == "sleep_to":
        sec = int(cfg.get("sleep_timeout_s", 300) if cfg else 300)
        return "OFF" if sec <= 0 else "{}m".format(sec // 60)
    if tag == "soft_wdt":
        sec = int(cfg.get("soft_wdt_s", 30) if cfg else 30)
        return "OFF" if sec <= 0 else "{}s".format(sec)
    if tag == "wdt_to":
        ms = int(cfg.get("wdt_timeout_ms", 8000) if cfg else 8000)
        return "OFF" if ms <= 0 else "{}s".format(ms // 1000)
    if tag == "lnk_auto":
        return "ON" if (cfg.get("serial_link_autostart", False) if cfg else False) else "OFF"
    if tag == "sound":
        return "ON" if (cfg.get("sound", True) if cfg else True) else "OFF"
    if tag == "layout":
        return str(cfg.get("launcher_layout", "grid") if cfg else "grid").upper()
    if tag == "lcd_bl":
        return "{}%".format(board.get_backlight())
    if tag == "kb_bl":
        return "{}%".format(board.get_kb_backlight())
    if tag == "ram_warn":
        return "{}%".format(int(cfg.get("ram_warn_pct", 40) if cfg else 40))
    if tag == "ram_crit":
        return "{}%".format(int(cfg.get("ram_crit_pct", 25) if cfg else 25))
    if tag == "cpu_warn":
        return "{}%".format(int(cfg.get("cpu_warn_pct", 50) if cfg else 50))
    if tag == "cpu_crit":
        return "{}%".format(int(cfg.get("cpu_crit_pct", 80) if cfg else 80))
    if tag == "bat_warn":
        return "{}%".format(int(cfg.get("bat_warn_pct", 25) if cfg else 25))
    if tag == "bat_crit":
        return "{}%".format(int(cfg.get("bat_crit_pct", 10) if cfg else 10))
    if tag == "sram_kb":
        return "{}KB free".format((gc.mem_free() // 1024) if hasattr(gc, "mem_free") else 256)
    if tag == "serial_link":
        try:
            import sys
            m = sys.modules.get("main")
            rs = getattr(m, "runtime_state", {}) if m else {}
            return "LNK ON" if rs.get("serial_link") else "OFF"
        except Exception:
            return "OFF"
    if tag == "web_st":
        try:
            import sys
            m = sys.modules.get("main")
            rs = getattr(m, "runtime_state", {}) if m else {}
            if rs.get("web_active"):
                ws = rs.get("web_server")
                return "ON :{}".format(getattr(ws, "port", 8080))
            return "OFF"
        except Exception:
            return "OFF"
    if tag == "web_auto":
        return "ON" if (cfg.get("webportal_autostart", False) if cfg else False) else "OFF"
    if tag == "time_badge":
        from core.config import format_time
        return format_time(board, cfg, with_sec=False) + " >"
    if tag == "time_fmt":
        return str(cfg.get("time_format", "24h") if cfg else "24h").upper()
    if tag == "date_fmt":
        df = str(cfg.get("date_format", "YMD") if cfg else "YMD").upper()
        return {"DMY": "EU D/M/Y", "MDY": "US M/D/Y"}.get(df, "ISO Y-M-D")
    if tag == "rtc_date":
        from core.config import format_date
        return format_date(board, cfg)
    if tag == "rtc_time":
        from core.config import format_time
        return format_time(board, cfg, with_sec=True)
    if tag == "swap_kb":
        kb = int(cfg.get("swap_max_kb", 512) if cfg else 512)
        return "OFF" if kb <= 0 else ("{}MB".format(kb // 1024) if kb >= 1024 else "{}KB".format(kb))
    if tag == "swap_used":
        try:
            from core.swap import get_swap_manager
            st = get_swap_manager().stats()
            return "{}K ({})".format(st.get("used_kb", 0), st.get("files", 0))
        except Exception:
            return "0K"
    return ""


def _prompt_line(board, ui, fb, label, initial="", allowed=None, max_len=16):
    buf = str(initial)
    board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)
    while True:
        fb.update(status="{}: {}_".format(label, buf), status_kind="info", hints="ENT:Save  BKSP:Del  ESC:Cancel")
        ui.render(force=False)
        k = poll_fn() if poll_fn else None
        if k is None:
            _idle_wait(30); continue
        ku = str(k).upper()
        if ku in ("ESC", "BACK"):
            return None
        if ku in ("ENTER", "RETURN"):
            return buf.strip()
        if ku == "BACKSPACE":
            buf = buf[:-1]
        elif len(k) == 1 and len(buf) < max_len:
            if allowed is None or k in allowed:
                buf += k


def _wifi_scan_and_connect(board, ui, sb, lm, fb, cfg=None):
    import sys
    gc.collect()
    import ui._menu_net as _mn
    try:
        return _mn.wifi_scan_and_connect(board, ui, sb, lm, fb, cfg=cfg)
    finally:
        _mn = None
        sys.modules.pop("ui._menu_net", None)
        gc.collect()


def _wifi_saved_menu(board, ui, sb, lm, fb, cfg=None):
    import sys
    gc.collect()
    import ui._menu_net as _mn
    try:
        return _mn.wifi_saved_menu(board, ui, sb, lm, fb, cfg=cfg)
    finally:
        _mn = None
        sys.modules.pop("ui._menu_net", None)
        gc.collect()


def _open_ble_menu(board, ui, sb, lm, fb, cfg=None):
    import sys
    gc.collect()
    import ui._ble_menu as _bm
    try:
        return _bm.open_ble_menu(board, ui, sb, lm, fb, cfg=cfg)
    finally:
        _bm = None
        try:
            from core.memutil import unload_module
            unload_module("ui._ble_menu")
        except Exception:
            sys.modules.pop("ui._ble_menu", None)
        gc.collect()


def step_menu_option(aid, step, board, ui, cfg=None, wrap=False):
    import sys
    import ui._menu_adj as _ma
    try:
        return _ma.step_menu_option(aid, step, board, ui, cfg=cfg, wrap=wrap)
    finally:
        _ma = None
        sys.modules.pop("ui._menu_adj", None)
        gc.collect()


def open_menu_tree(board, ui, theme_mgr, cfg, logger, sandbox, manifest, root_cat, run_tool_cb):
    """
    Android-style breadcrumb-backed hierarchical drill-down menu & Settings tree.
    UP/DOWN: 2-row dirty ListMenu nav | ENTER/RIGHT: open | ESC/LEFT: back one level.
    """
    from ui.widgets import StatusBar, ListMenu, FooterBar, viewport_metrics
    vp = viewport_metrics(board)
    sb = StatusBar(0, 0, vp["w"], vp["sb_h"], title="", mode_label=ui.mode_badge)
    lm = ListMenu(vp["body_x"], vp["body_y"], vp["body_w"], vp["body_h"], title="", items=[], selected=0)
    hints = "UP/DN:Sel  ENT:Open  ESC/BS:Back"
    fb = FooterBar(0, vp["fb_y"], vp["w"], vp["fb_h"], status="", status_kind="info", hints=hints)

    stack = [[root_cat, 0]]
    status_msg, status_kind = "", "info"
    chg_phase = 0
    menu_ticks = 0
    search_q = None  # None = normal menu mode, str = active "/" filter query
    search_sel = 0

    def _title(nid):
        if nid == "apps":
            return "Apps & Studio"
        if nid == "set_theme":
            return "Theme"
        ent = MENU_TREE.get(nid)
        return ent[0] if ent else nid

    def _row_hidden(nid, rid, ntp_on=None, ap_on=None):
        if nid == "set_time" and rid in ("rtc:date", "rtc:time"):
            if ntp_on is None:
                ntp_on = bool(cfg.get("ntp_auto", True) if cfg else True)
            return ntp_on
        if nid == "net_wifi" and rid == "wifi:softap_fb":
            if ap_on is None:
                try:
                    from net.wifi import get_wifi_manager
                    ap_on = bool(get_wifi_manager().softap_active)
                except Exception:
                    ap_on = False
            return not ap_on
        return False

    def _search_items(query):
        nq = _norm_search(query)
        ntp_on = bool(cfg.get("ntp_auto", True) if cfg else True)
        ap_on = False
        try:
            from net.wifi import get_wifi_manager
            ap_on = bool(get_wifi_manager().softap_active)
        except Exception:
            ap_on = False
        found = []
        for nid, crumb in _SEARCH_NODES:
            ent = MENU_TREE.get(nid)
            if not ent:
                continue
            for r in ent[1]:
                rid = r["id"]
                if r.get("cap") and not (hasattr(board, "has_capability") and board.has_capability(r["cap"])):
                    continue
                if rid.startswith("goto:") or (rid.startswith("cat:") and rid != "cat:set_theme"):
                    continue
                if _row_hidden(nid, rid, ntp_on=ntp_on, ap_on=ap_on):
                    continue
                lbl = r["label"]
                if _search_matches_label(nq, lbl):
                    b_val = _dyn_badge(r["dyn"], board, ui, manifest, cfg) if "dyn" in r else crumb
                    found.append({"id": rid, "label": lbl, "badge": b_val, "_crumb": crumb})
                    if len(found) >= _SEARCH_CAP:
                        break
            if len(found) >= _SEARCH_CAP:
                break
        # Disambiguate identical labels by showing breadcrumb for both
        lbl_counts = {}
        for item in found:
            lbl_counts[item["label"]] = lbl_counts.get(item["label"], 0) + 1
        for item in found:
            if lbl_counts.get(item["label"], 0) > 1:
                item["badge"] = item["_crumb"]
            item.pop("_crumb", None)
        return found or [{"id": "", "label": "(No matching items)", "badge": ""}]

    def _items(nid):
        if nid == "apps":
            return _scan_apps(sandbox)
        if nid == "set_theme":
            act = theme_mgr.active.id
            rows = []
            for t in theme_mgr.list_themes():
                lbl = " ".join([w[0].upper() + w[1:] for w in str(t).split("_") if w])
                rows.append({"id": "theme:" + str(t), "label": lbl, "badge": "[*]" if t == act else ""})
            rows.append({"id": "sync:themes", "label": "Sync Themes (GitHub)", "badge": ""})
            return rows
        ent = MENU_TREE.get(nid)
        if not ent:
            return []
        ntp_on = bool(cfg.get("ntp_auto", True) if cfg else True) if nid == "set_time" else None
        ap_on = None
        if nid == "net_wifi":
            try:
                from net.wifi import get_wifi_manager
                ap_on = bool(get_wifi_manager().softap_active)
            except Exception:
                ap_on = False
        rows = []
        for r in ent[1]:
            rid = r["id"]
            if r.get("cap") and not (hasattr(board, "has_capability") and board.has_capability(r["cap"])):
                continue
            if _row_hidden(nid, rid, ntp_on=ntp_on, ap_on=ap_on):
                continue
            rows.append({
                "id": rid,
                "label": r["label"],
                "badge": _dyn_badge(r["dyn"], board, ui, manifest, cfg) if "dyn" in r else r.get("badge", ""),
            })
        return rows

    def _update_sb(crumb):
        wf_mode = str(cfg.get("wifi_indicator", "bars") if cfg else "bars").lower()
        wf_lvl, wf_txt = None, ""
        if wf_mode != "off":
            try:
                from net.wifi import get_wifi_bar_info
                wf_lvl, wf_txt = get_wifi_bar_info(wf_mode)
            except Exception:
                wf_lvl, wf_txt = None, ""
        bat = board.get_battery()
        bm = str(cfg.get("battery_indicator", "both") if cfg else "both").lower()
        bat_icon = (bat["percent"], bat["charging"], chg_phase if bat["charging"] else 0) if bm in ("both", "icon") else None
        bat_txt = "{}%".format(bat["percent"]) if bm in ("both", "pct") else ""
        fn_txt = "FN" if (hasattr(board, "has_capability") and board.has_capability("fn_lock") and getattr(board, "fn_lock", False)) else ""
        right_s = " ".join([x for x in (fn_txt, wf_txt, bat_txt) if x])
        lnk = False
        web_on = False
        ble_st = "OFF"
        try:
            import sys
            m = sys.modules.get("main")
            if m and isinstance(getattr(m, "runtime_state", None), dict):
                lnk = bool(m.runtime_state.get("serial_link"))
                web_on = bool(m.runtime_state.get("web_active"))
            bmod = sys.modules.get("net.ble")
            if bmod is not None and hasattr(bmod, "get_ble_badge_state"):
                ble_st = bmod.get_ble_badge_state()
        except Exception:
            pass
        sb.update(title=crumb, mode_label=ui.mode_badge, right_text=right_s, wifi_level=wf_lvl, bat_info=bat_icon, serial_link=lnk, web_active=web_on, ble_state=ble_st)
        return bat

    def _net_header():
        try:
            from net.wifi import get_wifi_manager
            st = get_wifi_manager().status()
            if st.get("ap_active"):
                return "AP | {} {}".format(str(st.get("ap_ssid", "PinhOS-Setup"))[:12], str(st.get("ap_ip", "192.168.4.1")))
            if st.get("connected"):
                ssid = str(st.get("ssid", ""))[:10]
                ip = str(st.get("ip", ""))[:15]
                return ("Connected | {} | {}".format(ssid, ip) if ssid else "Connected | " + ip)[:34]
        except Exception:
            pass
        return "Network | Disconnected"

    def _sync(force=True):
        nonlocal search_sel
        nid, sel = stack[-1]
        crumb = " > ".join([_title(f[0]) for f in stack])
        ui.clear_widgets(); ui.add_widget(sb); ui.add_widget(lm); ui.add_widget(fb); ui.set_focus(lm)
        if search_q is not None:
            its = _search_items(search_q)
            search_sel = max(0, min(search_sel, max(0, len(its) - 1)))
            _update_sb("Search")
            lm.title = ("SEARCH: " + search_q)[:34] if search_q else "SEARCH MENU"
            lm.set_items(its, selected=search_sel)
            fb.update(status="FILTER: {}_".format(search_q[-24:]), status_kind="info", hints="Type:Filter  ENT:Run  ESC:Close")
        else:
            its = _items(nid)
            sel = max(0, min(sel, max(0, len(its) - 1)))
            stack[-1][1] = sel
            _update_sb(crumb)
            lm.title = _net_header() if nid == "net" else _title(nid).upper()
            lm.set_items(its, selected=sel)
            fb.update(status=status_msg or crumb, status_kind=status_kind, hints="UP/DN:Sel ENT:Open /:Find ESC:Back")
        ui.render(force=force)

    _sync(force=True); board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)

    try:
        while stack:
            k = poll_fn() if poll_fn else None
            if not k:
                menu_ticks += 1
                if menu_ticks >= 20:
                    menu_ticks = 0
                    bat = board.get_battery()
                    if bat.get("charging") and bat.get("percent", 0) < 100:
                        chg_phase = (chg_phase + 1) & 3
                        crumb = " > ".join([_title(f[0]) for f in stack])
                        _update_sb(crumb)
                        ui.render(force=False)
                try:
                    import sys
                    _w = sys.modules.get("__pinhos_wdt__")
                    if _w is not None:
                        _w.feed()
                    m = sys.modules.get("main") or sys.modules.get("_pinhos_main")
                    if m and getattr(m, "runtime_state", {}).get("web_active") and hasattr(m, "step_webportal"):
                        m.step_webportal(20)
                        continue
                except Exception:
                    pass
                _sleep_ms(30); continue
            ku = str(k).upper()
            try:
                from boards.base import MOD_CTRL
                ctrl = bool(board.get_modifiers() & MOD_CTRL)
            except Exception:
                ctrl = False
            if (ctrl and ku == "P") or getattr(board, "pending_screenshot", None):
                _, smsg = show_screenshot_toast(board, ui, fb)
                if smsg:
                    status_msg, status_kind = smsg, "ok"
                continue
            if ctrl and ku == "Q":
                try:
                    import sys
                    m = sys.modules.get("main") or sys.modules.get("_pinhos_main")
                    if m and hasattr(m, "toggle_serial_link"):
                        on, smsg = m.toggle_serial_link(board, logger)
                        status_msg, status_kind = smsg, ("ok" if on else "info")
                        _sync(force=True)
                        if on and hasattr(m, "show_serial_link_dialog"):
                            m.show_serial_link_dialog(board, ui)
                            _sync(force=True)
                except Exception:
                    pass
                continue
            if search_q is None and k == "/" and not ctrl:
                search_q = ""
                search_sel = 0
                board.beep(1200, 8)
                _sync(force=True)
                continue
            if search_q is not None:
                if ku == "ESC":
                    board.beep(900, 10)
                    search_q = None
                    search_sel = 0
                    status_msg, status_kind = "", "info"
                    _sync(force=True)
                    continue
                if ku == "BACKSPACE":
                    if search_q:
                        search_q = search_q[:-1]
                        search_sel = 0
                        _sync(force=True)
                    continue
                if ku in ("UP", "DOWN"):
                    if ui.handle_key(ku, allow_hotkeys=False):
                        search_sel = lm.selected; board.beep(1100, 8); ui.render(force=False)
                    continue
                if ku in ("LEFT", "RIGHT"):
                    it = lm.get_selected_item()
                    if isinstance(it, dict) and it.get("id"):
                        _adj = step_menu_option(it["id"], (-1 if ku == "LEFT" else 1), board, ui, cfg=cfg, wrap=False)
                        if _adj is not None:
                            board.beep(1250 if ku == "RIGHT" else 1050, 8)
                            status_msg, status_kind = _adj
                            _sync(force=True)
                    continue
                if ku not in ("ENTER", "RETURN") and len(k) == 1 and " " <= k <= "~" and not ctrl:
                    if len(search_q) < 20:
                        search_q += k
                        search_sel = 0
                        _sync(force=True)
                    continue
                if ku not in ("ENTER", "RETURN"):
                    continue
                # ENTER on a search match: close search mode, then fall through to normal handler
                search_q = None
                search_sel = 0
            if ku in ("ESC", "BACK", "BACKSPACE"):
                board.beep(900, 10); stack.pop(); status_msg, status_kind = "", "info"
                if stack:
                    _sync(force=True)
                continue
            if ku in ("UP", "DOWN"):
                if ui.handle_key(ku, allow_hotkeys=False):
                    stack[-1][1] = lm.selected; board.beep(1100, 8); ui.render(force=False)
                continue
            if ku in ("LEFT", "RIGHT"):
                it = lm.get_selected_item()
                if isinstance(it, dict) and it.get("id"):
                    _adj = step_menu_option(it["id"], (-1 if ku == "LEFT" else 1), board, ui, cfg=cfg, wrap=False)
                    if _adj is not None:
                        board.beep(1250 if ku == "RIGHT" else 1050, 8)
                        status_msg, status_kind = _adj
                        _sync(force=True)
                continue
            if ku in ("ENTER", "RETURN", "SPACE", " "):
                it = lm.get_selected_item()
                if not isinstance(it, dict) or not it.get("id"):
                    _sync(force=True)
                    continue
                aid = it["id"]; board.beep(1350, 12)
                _adj = step_menu_option(aid, 1, board, ui, cfg=cfg, wrap=True)
                if _adj is not None:
                    status_msg, status_kind = _adj; _sync(force=True)
                    continue
                if aid == "ota:repo":
                    cur_r = str(cfg.get("ota_repo", "bpinh0/PinhOS") if cfg else "bpinh0/PinhOS")
                    val = _prompt_line(board, ui, fb, "REPO(owner/repo)", cur_r, max_len=48)
                    if val is not None:
                        from core.ota import normalize_repo_spec
                        norm = normalize_repo_spec(val)
                        if norm and cfg:
                            cfg.set("ota_repo", norm, save_now=True)
                            status_msg, status_kind = "Repo: " + norm[:28], "ok"
                        else:
                            status_msg, status_kind = "Use owner/repo or GitHub URL", "err"
                    _sync(force=True)
                elif aid == "ota:repo_reset":
                    if confirm_dialog(board, ui, "RESET UPDATE SOURCE?", ["Reset GitHub repository URL to", "bpinh0/PinhOS (main)?"]):
                        if cfg:
                            cfg.set("ota_repo", "bpinh0/PinhOS", save_now=True)
                            cfg.set("ota_branch", "main", save_now=True)
                        status_msg, status_kind = "Source reset: bpinh0/PinhOS", "ok"
                    _sync(force=True)
                elif aid == "act:sd_diag":
                    from core.config import PINHOS_ROOT
                    sd = board.get_sd_stats()
                    sw_dir = PINHOS_ROOT + "/.swap"
                    try:
                        sw_files = [f for f in os.listdir(sw_dir) if not f.startswith(".")]
                    except OSError:
                        sw_files = []
                    cr_txt = "none"
                    try:
                        with open(PINHOS_ROOT + "/last_crash.txt", "r") as _cf:
                            cr_txt = _cf.readline().strip()[:28] or "none"
                    except OSError:
                        pass
                    show_info_dialog(board, ui, "SD DIAG & CLEANER", [
                        "SD Free : {}MB / {}MB".format(sd.get("free_kb", 0) // 1024, sd.get("total_kb", 0) // 1024),
                        "AppSwap : {} saved state(s)".format(len(sw_files)),
                        "Crash   : " + cr_txt,
                        "Tip: Use 'Clear Swap Cache'",
                        "to reset all saved app states.",
                    ])
                    _sync(force=True)
                elif aid.startswith("goto:"):
                    stack[:] = [[aid[5:], 0]]; status_msg, status_kind = "", "info"; _sync(force=True)
                elif aid.startswith("cat:"):
                    stack.append([aid[4:], 0]); status_msg, status_kind = "", "info"; _sync(force=True)
                elif aid.startswith("tool:") and aid[5:] in TOOL_MAP:
                    p, lbl, wt = TOOL_MAP[aid[5:]]
                    return ("RUN_SANDBOX", p, lbl, wt)
                elif aid.startswith("app:"):
                    ap = aid[4:]
                    return ("RUN_SANDBOX", ap, it.get("label", "App"), ap.endswith("hello_world.py"))
                elif aid.startswith("theme:"):
                    t = theme_mgr.apply(aid[6:], persist=True)
                    status_msg, status_kind = "Theme: " + t.name, "ok"; _sync(force=True)
                elif aid == "info:bat_rtc":
                    from core.config import format_datetime
                    b = board.get_battery()
                    show_info_dialog(board, ui, "BATTERY & RTC", [
                        "Battery : {}% ({}mV)".format(b["percent"], b["voltage_mv"]),
                        "State   : {}".format("CHARGING" if b["charging"] else "On Battery"),
                        "RTC     : " + format_datetime(board, cfg, with_sec=True),
                        "Die Temp: {}C".format(board.get_cpu_temp_c()),
                    ]); _sync(force=True)
                elif aid == "info:legal":
                    import sys as _sys
                    gc.collect()
                    import ui._legal_view as _leg
                    try:
                        _leg.open_legal_viewer(board, ui)
                    finally:
                        _leg = None
                        _sys.modules.pop("ui._legal_view", None)
                        gc.collect()
                    _sync(force=True)
                elif aid == "info:version":
                    show_info_dialog(board, ui, "ABOUT PINHOS", [
                        "OS Ver  : v{}".format(manifest.get("version", "1.0.0-alpha.5.0")),
                        "UF2 Fw  : {}".format(manifest.get("firmware_version", "?")),
                        "Arch/MCU: {} / {}".format(manifest.get("arch", "?"), manifest.get("mcu", "RP2350")),
                        "Build   : {}".format(manifest.get("build_id", "?")),
                    ]); _sync(force=True)
                elif aid == "info:board":
                    gc.collect()
                    fk = (gc.mem_free() // 1024) if hasattr(gc, "mem_free") else 256
                    uk = (gc.mem_alloc() // 1024) if hasattr(gc, "mem_alloc") else 64
                    sd = board.get_sd_stats()
                    devs = board.i2c_scan() if hasattr(board, "i2c_scan") else []
                    show_info_dialog(board, ui, "BOARD & SRAM", [
                        "Board : " + board.name[:32],
                        "SRAM  : {}KB free / {}KB used".format(fk, uk),
                        "SD    : {}MB free".format(sd["free_kb"] // 1024) if sd.get("mounted") else "SD    : Unmounted",
                        "I2C   : {}".format(" ".join(["0x{:02x}".format(d) for d in devs]) or "none"),
                    ]); _sync(force=True)
                elif aid == "act:logs":
                    open_log_viewer(board, ui, logger, kind="system"); _sync(force=True)
                elif aid == "act:selftest":
                    return "RUN_SELFTEST"
                elif aid == "act:reboot":
                    if confirm_dialog(board, ui, "REBOOT PINHOS?", ["Write clean breadcrumb and", "perform hardware reset?"]):
                        try:
                            from core.config import save_rtc_state
                            save_rtc_state(board)
                        except Exception:
                            pass
                        if logger:
                            logger.info("UI: Clean reboot"); logger.clear_breadcrumb("CLEAN_EXIT")
                        import machine; machine.reset()
                    _sync(force=True)
                elif aid == "wifi:status":
                    from net.wifi import get_wifi_manager
                    st = get_wifi_manager().status()
                    st_lbl = "SOFTAP (PinhOS-Setup)" if st.get("ap_active") else (
                        "CONNECTED" if st["connected"] else ("ON (Idle)" if st["active"] else "OFF")
                    )
                    show_info_dialog(board, ui, "WI-FI STATUS", [
                        "State : {}".format(st_lbl),
                        "SSID  : {}".format(st["ssid"] or "(none)"),
                        "IP    : {}".format(st["ip"]),
                        "GW/Sig: {} | {}dBm".format(st["gw"], st["rssi"]),
                    ]); _sync(force=True)
                elif aid == "wifi:scan":
                    status_msg, status_kind = _wifi_scan_and_connect(board, ui, sb, lm, fb, cfg=cfg); _sync(force=True)
                elif aid == "wifi:saved":
                    status_msg, status_kind = _wifi_saved_menu(board, ui, sb, lm, fb, cfg=cfg); _sync(force=True)
                elif aid == "ble:open":
                    status_msg, status_kind = _open_ble_menu(board, ui, sb, lm, fb, cfg=cfg); _sync(force=True)
                elif aid == "wifi:auto":
                    from net.wifi import get_wifi_manager
                    wm = get_wifi_manager()
                    nxt = not wm.get_auto_connect()
                    wm.set_auto_connect(nxt)
                    status_msg, status_kind = "Auto-Connect: " + ("ON" if nxt else "OFF"), "ok"; _sync(force=True)
                elif aid == "wifi:softap":
                    return "OPEN_SOFTAP"
                elif aid == "wifi:softap_fb":
                    cur = bool(cfg.get("softap_fallback", True) if cfg else True)
                    nxt = not cur
                    if cfg:
                        cfg.set("softap_fallback", nxt, save_now=True)
                    status_msg, status_kind = "SoftAP Auto-Fallback: " + ("ON" if nxt else "OFF"), "ok"; _sync(force=True)
                elif aid == "wifi:country":
                    import sys
                    gc.collect()
                    import ui._menu_net as _mn
                    try:
                        cc = _mn.wifi_prompt_country(board, ui, fb, cfg=cfg)
                    finally:
                        _mn = None
                        sys.modules.pop("ui._menu_net", None)
                        gc.collect()
                    status_msg = ("Wi-Fi Country: " + cc) if cc else "Country unchanged"
                    status_kind = "ok" if cc else "info"
                    _sync(force=True)
                elif aid == "ntp:sync":
                    from net.wifi import get_wifi_manager, sync_ntp
                    st_wf = get_wifi_manager().status()
                    if not st_wf.get("connected") or str(st_wf.get("ip", "0.0.0.0")) in ("0.0.0.0", "N/A", "ERR", ""):
                        status_msg, status_kind = "Wi-Fi offline (Scan & Connect first)", "warn"
                        _sync(force=True)
                        continue
                    fb.update(status="Syncing RTC via NTP (ESC:Cancel)...", status_kind="warn"); ui.render(force=False)
                    tz = int(cfg.get("tz_offset_h", 0) if cfg else 0)
                    host = str(cfg.get("ntp_server", "162.159.200.1") if cfg else "162.159.200.1")
                    ok, msg = sync_ntp(
                        board=board,
                        tz_offset_h=tz,
                        host=host,
                        timeout_s=5,
                        cancel_cb=lambda: (poll_fn() if poll_fn else None) in ("ESC", "Q", "BACK", "BACKSPACE"),
                        status_cb=lambda ph: (fb.update(status=ph, status_kind="warn"), ui.render(force=False)),
                    )
                    if ok:
                        try:
                            from core.config import save_rtc_state
                            save_rtc_state(board)
                        except Exception:
                            pass
                    status_msg, status_kind = msg, ("ok" if ok else "err"); _sync(force=True)
                elif aid == "rtc:date":
                    dt = board.get_rtc_datetime()
                    cur_s = "{:04d}-{:02d}-{:02d}".format(dt[0], dt[1], dt[2])
                    val = _prompt_line(board, ui, fb, "DATE(Y-M-D)", cur_s, allowed="0123456789-", max_len=10)
                    if val is not None:
                        try:
                            yr, mo, dy = [int(x) for x in val.split("-")]
                            if 2020 <= yr <= 2099 and 1 <= mo <= 12 and 1 <= dy <= 31:
                                board.set_rtc_datetime((yr, mo, dy, dt[3], dt[4], dt[5], dt[6], 0))
                                try:
                                    from core.config import save_rtc_state
                                    save_rtc_state(board)
                                except Exception:
                                    pass
                                status_msg, status_kind = "Date set: {:04d}-{:02d}-{:02d}".format(yr, mo, dy), "ok"
                            else:
                                status_msg, status_kind = "Invalid date range", "err"
                        except Exception:
                            status_msg, status_kind = "Use YYYY-MM-DD format", "err"
                    _sync(force=True)
                elif aid == "rtc:time":
                    dt = board.get_rtc_datetime()
                    cur_s = "{:02d}:{:02d}:{:02d}".format(dt[4], dt[5], dt[6])
                    val = _prompt_line(board, ui, fb, "TIME(H:M:S)", cur_s, allowed="0123456789:", max_len=8)
                    if val is not None:
                        try:
                            pts = [int(x) for x in val.split(":")]
                            hh, mm = pts[0], pts[1]
                            ss = pts[2] if len(pts) > 2 else 0
                            if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
                                board.set_rtc_datetime((dt[0], dt[1], dt[2], dt[3], hh, mm, ss, 0))
                                try:
                                    from core.config import save_rtc_state
                                    save_rtc_state(board)
                                except Exception:
                                    pass
                                status_msg, status_kind = "Time set: {:02d}:{:02d}:{:02d}".format(hh, mm, ss), "ok"
                            else:
                                status_msg, status_kind = "Invalid time range", "err"
                        except Exception:
                            status_msg, status_kind = "Use HH:MM or HH:MM:SS", "err"
                    _sync(force=True)
                elif aid == "cfg:save_snap":
                    if cfg and cfg.save_snapshot():
                        try:
                            os.remove("/sd/pinhos/config_snapshot.json")
                        except OSError:
                            pass
                        status_msg, status_kind = "Saved /sd/pinhos/config.snap.json", "ok"
                    else:
                        status_msg, status_kind = "Snapshot save failed", "err"
                    _sync(force=True)
                elif aid == "cfg:load_snap":
                    if not cfg or not cfg.has_snapshot():
                        status_msg, status_kind = "No config.snap.json on SD yet", "warn"
                    elif confirm_dialog(board, ui, "LOAD CONFIG SNAPSHOT?", ["Overwrite active config.json", "from /sd/pinhos/config.snap.json?"]):
                        ok, msg = cfg.load_snapshot(save_now=True)
                        if ok:
                            try:
                                os.remove("/sd/pinhos/config_snapshot.json")
                            except OSError:
                                pass
                            theme_mgr.apply(cfg.get("theme", "cyber_amber"), persist=False)
                            ui.set_mode(cfg.get("ui_mode", "gui"), persist=False)
                            board.set_backlight(cfg.get("lcd_brightness", 80))
                            board.set_kb_backlight(cfg.get("kb_brightness", 60))
                            if hasattr(board, "config") and isinstance(board.config, dict):
                                board.config["sound"] = bool(cfg.get("sound", True))
                            try:
                                import machine
                                machine.freq(int(cfg.get("cpu_freq_mhz", 150)) * 1000000)
                                if hasattr(board, "init_uart_bridge"):
                                    board.init_uart_bridge(rebind=True)
                            except Exception:
                                pass
                        status_msg, status_kind = msg, ("ok" if ok else "err")
                    _sync(force=True)
                elif aid == "ota:check_update":
                    return "CHECK_FOR_UPDATES"
                elif aid == "ota:update":
                    return "OPEN_OTA"
                elif aid == "ota:tls_bench":
                    return "RUN_TLS_BENCH"
                elif aid == "store:open":
                    return "OPEN_STORE"
                elif aid == "sync:themes":
                    return "SYNC_THEMES"
                elif aid == "sync:apps":
                    return "SYNC_APPS"
                elif aid == "sync:check":
                    return "SYNC_CHECK"
                elif aid == "wifi:off":
                    import sys as _syw
                    _mm = _syw.modules.get("main") or _syw.modules.get("_pinhos_main")
                    if _mm and hasattr(_mm, "stop_softap_portal"):
                        _mm.stop_softap_portal(logger=logger)
                    from net.wifi import get_wifi_manager
                    get_wifi_manager().disconnect()
                    status_msg, status_kind = "Wi-Fi / SoftAP disconnected", "warn"; _sync(force=True)
                elif aid == "web:toggle":
                    return "TOGGLE_WEBPORTAL"
                elif aid == "web:info":
                    import sys as _sys
                    _mm = _sys.modules.get("main") or _sys.modules.get("_pinhos_main")
                    _rs = getattr(_mm, "runtime_state", {}) if _mm else {}
                    _ws = _rs.get("web_server")
                    if _ws is not None and getattr(_ws, "running", False):
                        try:
                            from web import portal_url
                            _url = portal_url(_ws.port)
                        except Exception:
                            _url = "http://0.0.0.0:{}".format(getattr(_ws, "port", 8080))
                        _tok = str(getattr(_ws, "token", ""))
                        from ui.widgets import Dialog
                        _dlg = Dialog(
                            16, 70, 288, 176,
                            title="WEBPORTAL URL & QR",
                            lines=[
                                "Status: ACTIVE",
                                "URL   : " + str(_url)[:28],
                                "Token : " + _tok,
                                "",
                                "Press [Q] to display QR code",
                                "or enter token in browser.",
                            ],
                            footer="[Q] QR Code  [ENT/ESC] Back",
                            kind="ok",
                        )
                        ui.add_widget(_dlg)
                        ui.render(force=False)
                        board.clear_input()
                        _want_qr = False
                        try:
                            while True:
                                _k = poll_fn() if poll_fn else None
                                if _k:
                                    _ku = str(_k).upper()
                                    if _ku == "Q":
                                        board.beep(1300, 10)
                                        _want_qr = True
                                        break
                                    if _ku in ("ENTER", "ESC", "SPACE", " ", "BACK", "BACKSPACE"):
                                        board.beep(1000, 10)
                                        break
                                _idle_wait(30)
                        except KeyboardInterrupt:
                            pass
                        ui.remove_widget(_dlg)
                        _dlg = None
                        ui.mark_all_dirty(True)
                        board.clear_input()
                        if _want_qr:
                            gc.collect()
                            import ui.qr as _qr
                            try:
                                _qr.show_qr_modal(
                                    board, ui,
                                    "{}/?token={}".format(str(_url).rstrip("/"), _tok),
                                    title="WEBPORTAL QR",
                                    subtitle=str(_url),
                                    footer="[ENT/ESC] Close QR",
                                    idle_cb=lambda: (_idle_wait(20), False)[1],
                                )
                            finally:
                                _qr = None
                                _sys.modules.pop("ui.qr", None)
                                gc.collect()
                    else:
                        show_info_dialog(board, ui, "WEBPORTAL URL & QR", [
                            "Status: STOPPED",
                            "Enable 'WebPortal IDE' first",
                            "to generate URL, token & QR.",
                        ], kind="info")
                    _sync(force=True)
                elif aid == "act:swap_clr":
                    if confirm_dialog(board, ui, "CLEAR SWAP CACHE?", ["Delete all saved app state", "files in /sd/pinhos/.swap/?"]):
                        try:
                            from core.swap import get_swap_manager
                            n = get_swap_manager().clear_all()
                            status_msg, status_kind = "Cleared {} swap file(s)".format(n), "ok"
                        except Exception as e:
                            status_msg, status_kind = "Swap clear err: " + str(e)[:20], "err"
                    _sync(force=True)
                elif aid == "set:cpu_mhz":
                    opts = (100, 150, 200, 240, 250)
                    try:
                        import machine
                        cur = machine.freq() // 1000000
                    except Exception:
                        cur = int(cfg.get("cpu_freq_mhz", 150) if cfg else 150)
                    nxt = opts[0]
                    for v in opts:
                        if v > cur:
                            nxt = v
                            break
                    try:
                        import machine
                        machine.freq(nxt * 1000000)
                        if hasattr(board, "init_uart_bridge"):
                            board.init_uart_bridge(rebind=True)
                        if cfg:
                            cfg.set("cpu_freq_mhz", nxt, save_now=True)
                        tag = {100: "Eco", 150: "Stock", 200: "Fast", 240: "Turbo", 250: "Max"}.get(nxt, "")
                        status_msg, status_kind = "CPU Clock: {} MHz ({})".format(nxt, tag), "warn" if nxt > 150 else "ok"
                    except Exception as e:
                        status_msg, status_kind = "CPU Clock err: " + str(e)[:20], "err"
                    _sync(force=True)
                elif aid == "act:sleep":
                    return "SLEEP_NOW"
                elif aid == "act:repl":
                    on = False
                    try:
                        import sys
                        m = sys.modules.get("main") or sys.modules.get("_pinhos_main")
                        if m and hasattr(m, "toggle_serial_link"):
                            on, smsg = m.toggle_serial_link(board, logger)
                            status_msg, status_kind = smsg, ("ok" if on else "info")
                        else:
                            status_msg, status_kind = "COM4 Serial Link active", "ok"
                    except Exception:
                        status_msg, status_kind = "COM4 Serial Link toggled", "ok"
                    _sync(force=True)
                    if on:
                        try:
                            import sys as _s_lnk
                            _ml = _s_lnk.modules.get("main") or _s_lnk.modules.get("_pinhos_main")
                            if _ml and hasattr(_ml, "show_serial_link_dialog"):
                                _ml.show_serial_link_dialog(board, ui)
                                _sync(force=True)
                        except Exception:
                            pass
    except KeyboardInterrupt:
        pass
    gc.collect()
    return None
