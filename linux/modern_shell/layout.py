"""
PinhOS MODERN Mode Declarative Widget Layout & Command Bar Engine (linux/modern_shell/layout.py)
Strictly isolated under linux/modern_shell/ (zero MCU firmware/SRAM footprint).
Portable JSON schema (modern_layout.json) decoupled from DOM internals so the same
widget definitions can be reused across Linux WebKitGTK and future ESP32-P4 LVGL renderers.
"""

import json
import os

VALID_WIDGET_TYPES = (
    "clock",
    "weather",
    "telemetry",
    "notes",
    "pinned_apps",
    "quick_controls",
)

# Singleton widget types deduplicated by default so widgets like pinned_apps never duplicate
SINGLETON_WIDGET_TYPES = (
    "clock",
    "weather",
    "telemetry",
    "notes",
    "pinned_apps",
    "quick_controls",
)

VALID_WALLPAPERS = (
    "obsidian_deck",
    "aurora_amber",
    "midnight_mesh",
    "emerald_pulse",
    "arctic_glass",
    "obsidian_minimal",
)

GRID_COLS = 12
GRID_ROWS = 6

DEFAULT_WIDGETS = [
    {"id": "w_clock", "type": "clock", "x": 0, "y": 0, "w": 4, "h": 2, "enabled": True, "config": {}},
    {"id": "w_weather", "type": "weather", "x": 4, "y": 0, "w": 3, "h": 2, "enabled": True, "config": {"city": "Local", "units": "C"}},
    {"id": "w_quick", "type": "quick_controls", "x": 7, "y": 0, "w": 5, "h": 2, "enabled": True, "config": {}},
    {"id": "w_telemetry", "type": "telemetry", "x": 0, "y": 2, "w": 7, "h": 4, "enabled": True, "config": {}},
    {"id": "w_notes", "type": "notes", "x": 7, "y": 2, "w": 5, "h": 4, "enabled": True, "config": {}},
]

VALID_SYSTEM_METRICS = ("cpu", "memory", "disk_io", "net_io")
VALID_PRIMARY_RINGS = ("free_ram", "cpu_load", "io_throughput")
VALID_WEATHER_MODES = ("compact", "tomorrow", "5day", "hidden")
VALID_OSK_MODES = ("auto", "on", "off")
VALID_SCREENSAVER_MODES = ("cyberdeck", "clock", "matrix", "black")

DEFAULT_PINNED_APPS = ["terminal", "files", "network", "settings", "store", "browser"]

VALID_POWER_MODES = ("performance", "balanced", "power_save")

DEFAULT_STATUS_BAR_ICONS = {
    "wifi": True,
    "bluetooth": True,
    "battery": True,
    "battery_pct": True,
    "volume": False,
    "cpu": False,
    "clock": True,
}

DEFAULT_SYSTEM_CARD = {
    "metrics": ["cpu", "memory", "disk_io", "net_io"],
    "primary_ring": "free_ram",
    "weather_mode": "5day",
    "osk_mode": "auto",
    "pinned_apps": list(DEFAULT_PINNED_APPS),
    "root_apps": [],
    "browser_mobile_default": True,
    "poll_ms": 2000,
    "glass_opacity": 0.92,
    "ui_scale": 1.0,
    "clock_24h": True,
    "timezone": "UTC",
    "auto_dim_enabled": False,
    "dim_timeout_s": 60,
    "sleep_timeout_s": 300,
    "power_mode": "balanced",
    "low_bat_warn_pct": 15,
    "auto_powersave_enabled": True,
    "critical_shutdown_pct": 4,
    "status_bar_icons": dict(DEFAULT_STATUS_BAR_ICONS),
    "screensaver_mode": "cyberdeck",
    "screensaver_timeout_s": 180,
    "screensaver_interval_s": 20,
    "screensaver_lock_after": False,
    "screensaver_show_clock": True,
    "screensaver_custom_urls": [],
    "com_auto_boot": False,
    "com_boot_port": "",
    "com_boot_baud": 115200,
    "com_boot_framing": "8N1",
}

DEFAULT_LAYOUT = {
    "version": 1,
    "wallpaper": "obsidian_deck",
    "cols": GRID_COLS,
    "rows": GRID_ROWS,
    "system_card": dict(DEFAULT_SYSTEM_CARD),
    "widgets": DEFAULT_WIDGETS,
}


def validate_system_card(raw):
    """Validate and clamp System Card & appearance config persisted in modern_layout.json."""
    out = dict(DEFAULT_SYSTEM_CARD)
    out["metrics"] = list(DEFAULT_SYSTEM_CARD["metrics"])
    out["pinned_apps"] = list(DEFAULT_PINNED_APPS)
    out["root_apps"] = []
    out["screensaver_custom_urls"] = []
    out["status_bar_icons"] = dict(DEFAULT_STATUS_BAR_ICONS)
    if not isinstance(raw, dict):
        return out
    raw_m = raw.get("metrics")
    if isinstance(raw_m, list):
        clean_m = [str(m).strip().lower() for m in raw_m if str(m).strip().lower() in VALID_SYSTEM_METRICS]
        seen = []
        for m in clean_m:
            if m not in seen:
                seen.append(m)
        if seen:
            out["metrics"] = seen
    pr = str(raw.get("primary_ring", out["primary_ring"])).strip().lower()
    if pr in VALID_PRIMARY_RINGS:
        out["primary_ring"] = pr
    wm = str(raw.get("weather_mode", out["weather_mode"])).strip().lower()
    if wm in VALID_WEATHER_MODES:
        out["weather_mode"] = wm
    om = str(raw.get("osk_mode", out["osk_mode"])).strip().lower()
    if om in VALID_OSK_MODES:
        out["osk_mode"] = om
    if "browser_mobile_default" in raw:
        out["browser_mobile_default"] = bool(raw.get("browser_mobile_default"))
    raw_pins = raw.get("pinned_apps")
    if isinstance(raw_pins, list):
        clean_p = []
        for pid in raw_pins[:16]:
            sp = str(pid or "").strip().lower()
            if sp and len(sp) <= 48 and sp not in clean_p and all(c.isalnum() or c in "_-" for c in sp):
                clean_p.append(sp)
        if clean_p:
            out["pinned_apps"] = clean_p
    raw_roots = raw.get("root_apps")
    if isinstance(raw_roots, list):
        clean_r = []
        for rid in raw_roots[:32]:
            sr = str(rid or "").strip().lower()
            if sr and len(sr) <= 64 and sr not in clean_r and all(c.isalnum() or c in "_-." for c in sr):
                clean_r.append(sr)
        out["root_apps"] = clean_r
    try:
        out["poll_ms"] = max(500, min(10000, int(raw.get("poll_ms", out["poll_ms"]))))
    except Exception:
        pass
    try:
        out["glass_opacity"] = round(max(0.55, min(1.0, float(raw.get("glass_opacity", out["glass_opacity"])))), 2)
    except Exception:
        pass
    try:
        out["ui_scale"] = round(max(0.85, min(1.25, float(raw.get("ui_scale", out["ui_scale"])))), 2)
    except Exception:
        pass
    if "clock_24h" in raw:
        out["clock_24h"] = bool(raw.get("clock_24h"))
    tz = str(raw.get("timezone", out["timezone"]) or "UTC").strip()[:48]
    if tz:
        out["timezone"] = tz
    if "auto_dim_enabled" in raw:
        out["auto_dim_enabled"] = bool(raw.get("auto_dim_enabled"))
    try:
        dt = int(raw.get("dim_timeout_s", out["dim_timeout_s"]))
        out["dim_timeout_s"] = 0 if dt <= 0 else max(15, min(1800, dt))
    except Exception:
        pass
    try:
        st = int(raw.get("sleep_timeout_s", out["sleep_timeout_s"]))
        out["sleep_timeout_s"] = 0 if st <= 0 else max(30, min(3600, st))
    except Exception:
        pass
    pm = str(raw.get("power_mode", out["power_mode"]) or "balanced").strip().lower()
    if pm in VALID_POWER_MODES:
        out["power_mode"] = pm
    try:
        lw = int(raw.get("low_bat_warn_pct", out["low_bat_warn_pct"]))
        out["low_bat_warn_pct"] = 0 if lw <= 0 else max(5, min(40, lw))
    except Exception:
        pass
    if "auto_powersave_enabled" in raw:
        out["auto_powersave_enabled"] = bool(raw.get("auto_powersave_enabled"))
    try:
        cs = int(raw.get("critical_shutdown_pct", out["critical_shutdown_pct"]))
        out["critical_shutdown_pct"] = 0 if cs <= 0 else max(2, min(15, cs))
    except Exception:
        pass
    raw_sbi = raw.get("status_bar_icons")
    if isinstance(raw_sbi, dict):
        sbi = dict(DEFAULT_STATUS_BAR_ICONS)
        for k in DEFAULT_STATUS_BAR_ICONS:
            if k in raw_sbi:
                sbi[k] = bool(raw_sbi[k])
        out["status_bar_icons"] = sbi
    sm = str(raw.get("screensaver_mode", out["screensaver_mode"]) or "cyberdeck").strip().lower()
    if sm in VALID_SCREENSAVER_MODES:
        out["screensaver_mode"] = sm
    try:
        sst = int(raw.get("screensaver_timeout_s", out["screensaver_timeout_s"]))
        out["screensaver_timeout_s"] = 0 if sst <= 0 else max(30, min(3600, sst))
    except Exception:
        pass
    try:
        ssi = int(raw.get("screensaver_interval_s", out["screensaver_interval_s"]))
        out["screensaver_interval_s"] = max(5, min(300, ssi))
    except Exception:
        pass
    if "screensaver_lock_after" in raw:
        out["screensaver_lock_after"] = bool(raw.get("screensaver_lock_after"))
    if "screensaver_show_clock" in raw:
        out["screensaver_show_clock"] = bool(raw.get("screensaver_show_clock"))
    raw_urls = raw.get("screensaver_custom_urls")
    if isinstance(raw_urls, list):
        clean_u = []
        for u in raw_urls[:12]:
            su = str(u or "").strip()
            if su.startswith("https://") and len(su) <= 512 and " " not in su:
                clean_u.append(su)
        out["screensaver_custom_urls"] = clean_u
    if "com_auto_boot" in raw:
        out["com_auto_boot"] = bool(raw.get("com_auto_boot"))
    bp = str(raw.get("com_boot_port", out["com_boot_port"]) or "").strip()[:64]
    out["com_boot_port"] = bp
    try:
        bb = int(raw.get("com_boot_baud", out["com_boot_baud"]))
        if bb in (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600):
            out["com_boot_baud"] = bb
    except Exception:
        pass
    bf = str(raw.get("com_boot_framing", out["com_boot_framing"]) or "8N1").strip().upper()
    if bf in ("8N1", "8E1", "8O1", "7E1"):
        out["com_boot_framing"] = bf
    return out


def default_layout_copy():
    return {
        "version": 1,
        "wallpaper": DEFAULT_LAYOUT["wallpaper"],
        "cols": GRID_COLS,
        "rows": GRID_ROWS,
        "pages": 2,
        "system_card": validate_system_card(DEFAULT_SYSTEM_CARD),
        "widgets": [dict(w, page=1, config=dict(w.get("config", {}))) for w in DEFAULT_WIDGETS],
    }


def validate_widget(raw, idx=0):
    """Validate and clamp a single declarative widget dict. Returns sanitized dict or None."""
    if not isinstance(raw, dict):
        return None
    wtype = str(raw.get("type", "")).strip().lower()
    if wtype not in VALID_WIDGET_TYPES:
        return None
    wid = str(raw.get("id") or f"w_{wtype}_{idx}").strip()[:40]
    if not wid:
        wid = f"w_{wtype}_{idx}"
    try:
        w = max(2, min(GRID_COLS, int(raw.get("w", 4))))
        h = max(2, min(GRID_ROWS, int(raw.get("h", 2))))
        x = max(0, min(GRID_COLS - w, int(raw.get("x", 0))))
        y = max(0, min(GRID_ROWS - h, int(raw.get("y", 0))))
    except Exception:
        x, y, w, h = 0, 0, 4, 2
    enabled = bool(raw.get("enabled", True))
    try:
        page = max(1, min(4, int(raw.get("page", 1))))
    except Exception:
        page = 1
    cfg = raw.get("config") if isinstance(raw.get("config"), dict) else {}
    return {"id": wid, "type": wtype, "x": x, "y": y, "w": w, "h": h, "page": page, "enabled": enabled, "config": dict(cfg)}


def validate_widget_layout(raw, deduplicate_singletons=True):
    """
    Validate and sanitize a complete MODERN home canvas layout dict.
    Enforces unique widget IDs and deduplicates singleton widget types (e.g. pinned_apps).
    """
    if not isinstance(raw, dict):
        return default_layout_copy()
    wp = str(raw.get("wallpaper", DEFAULT_LAYOUT["wallpaper"])).strip().lower()
    if wp not in VALID_WALLPAPERS:
        wp = DEFAULT_LAYOUT["wallpaper"]
    sc = validate_system_card(raw.get("system_card"))
    try:
        pages = max(2, min(5, int(raw.get("pages", 2))))
    except Exception:
        pages = 2
    raw_widgets = raw.get("widgets")
    if not isinstance(raw_widgets, list):
        return dict(default_layout_copy(), wallpaper=wp, pages=pages, system_card=sc)
    seen_ids = set()
    seen_singletons = set()
    clean = []
    for idx, item in enumerate(raw_widgets[:24]):
        v = validate_widget(item, idx=idx)
        if v is None:
            continue
        if v["page"] >= pages:
            v["page"] = pages - 1
        if deduplicate_singletons and v["type"] in SINGLETON_WIDGET_TYPES:
            if v["type"] in seen_singletons:
                continue
            seen_singletons.add(v["type"])
        if v["id"] in seen_ids:
            v["id"] = f"{v['id']}_{idx}"
        seen_ids.add(v["id"])
        clean.append(v)
    return {
        "version": 1,
        "wallpaper": wp,
        "cols": GRID_COLS,
        "rows": GRID_ROWS,
        "pages": pages,
        "system_card": sc,
        "widgets": clean,
    }


def load_widget_layout(path):
    """Load persisted MODERN widget layout from JSON file, falling back cleanly to defaults."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return validate_widget_layout(raw)
    except Exception:
        return default_layout_copy()


def save_widget_layout(path, layout):
    """Validate and atomically save MODERN widget layout JSON."""
    clean = validate_widget_layout(layout)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    payload = json.dumps(clean, indent=2)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(payload)
        f.flush()
    os.replace(tmp, path)
    return clean


SYSTEM_COMMANDS = (
    {"id": "cmd:terminal", "title": "Open Terminal", "category": "System", "action": "window:terminal", "keywords": "bash shell cli repl micropython foot"},
    {"id": "cmd:native_term", "title": "Launch Native Terminal (Wayland)", "category": "Native", "action": "launch:terminal", "keywords": "foot alacritty lxterminal wayland labwc"},
    {"id": "cmd:files", "title": "Open File Manager", "category": "System", "action": "window:files", "keywords": "browse explorer storage sd"},
    {"id": "cmd:apps", "title": "Open App Launcher", "category": "System", "action": "window:apps", "keywords": "applets programs drawer"},
    {"id": "cmd:store", "title": "Open App Store (Community Packages)", "category": "Store", "action": "window:store", "keywords": "install remove update github packages themes apps"},
    {"id": "cmd:themes", "title": "Themes & Appearance", "category": "Settings", "action": "window:themes", "keywords": "colors dark light amber wallpaper"},
    {"id": "cmd:settings", "title": "System Settings & UI Mode", "category": "Settings", "action": "window:settings", "keywords": "config mode modern gui tui"},
    {"id": "cmd:quick", "title": "Toggle Quick Control Panel", "category": "System", "action": "quick:toggle", "keywords": "wifi bluetooth brightness volume power"},
    {"id": "cmd:add_widget", "title": "Customize Widgets (Add / Reset)", "category": "Desktop", "action": "window:widgets", "keywords": "canvas clock weather notes telemetry drag"},
    {"id": "cmd:mode_gui", "title": "Switch to Classic GUI Mode", "category": "Session", "action": "mode:gui", "keywords": "retro framebuffer picocalc"},
    {"id": "cmd:mode_tui", "title": "Switch to TUI Terminal Mode", "category": "Session", "action": "mode:tui", "keywords": "text console ssh"},
    {"id": "cmd:cloud_dex", "title": "Open Cloud DeX / WebPortal", "category": "Cloud", "action": "cloud:dex", "keywords": "pinhos.cloud ide web"},
)


def build_command_index(apps=None):
    """Build unified command-bar index combining PinhOS APP_META applets and system actions."""
    items = []
    for app in (apps or []):
        if not isinstance(app, dict):
            continue
        aid = str(app.get("id", "")).strip()
        if not aid:
            continue
        items.append({
            "id": "app:" + aid,
            "title": str(app.get("name") or aid),
            "category": str(app.get("category") or "App").title(),
            "action": "app:" + aid,
            "subtitle": str(app.get("description") or f"v{app.get('version', '1.0')}"),
            "keywords": f"{aid} {app.get('description', '')} {app.get('category', '')}".lower(),
        })
    for cmd in SYSTEM_COMMANDS:
        items.append(dict(cmd, subtitle=cmd["category"]))
    return items


def filter_commands(query, items, limit=12):
    """
    Case-insensitive prefix + token-substring ranker for the MODERN Command Bar.
    Prioritizes exact/prefix title matches, then substring title matches, then keyword matches.
    """
    q = str(query or "").strip().lower()
    if not q:
        return list(items[:limit])
    tokens = [t for t in q.split() if t]
    scored = []
    for item in items:
        title = str(item.get("title", "")).lower()
        cat = str(item.get("category", "")).lower()
        kw = str(item.get("keywords", "")).lower()
        hay = f"{title} {cat} {kw}"
        if not all(tok in hay for tok in tokens):
            continue
        if title.startswith(q):
            rank = 0
        elif q in title:
            rank = 1
        elif any(title.startswith(tok) for tok in tokens):
            rank = 2
        else:
            rank = 3
        scored.append((rank, title, item))
    scored.sort(key=lambda pair: (pair[0], pair[1]))
    return [pair[2] for pair in scored[:limit]]
