# PinhOS Sideloaded App — Web Browser Launcher (apps/web_browser.py)
# Compliant with docs/templates/app_template.py (targets: uconsole / linux).
# Launches https:// bookmarks and custom URLs via ctx.open_url() (Chromium/Firefox/xdg-open).

import gc
import time

APP_META = {
    "id": "web_browser",
    "name": "Web Browser",
    "version": "1.0.0",
    "category": "Network",
    "description": "Launch websites & web apps via Wayland browser on uConsole CM5 / Linux",
    "entry": "main",
    "min_sram": 24576,
    "min_block": 16384,
    "needs_radio": True,
    "ui_modes": ["gui", "tui", "native"],
    "targets": ["uconsole", "linux"],
    "mobile_view": True,
    "native_libs": [],
}

DEFAULT_BOOKMARKS = [
    {"title": "PinhOS Cloud DeX", "url": "https://pinhos.cloud/"},
    {"title": "DuckDuckGo Search", "url": "https://duckduckgo.com/"},
    {"title": "GitHub (bpinh0/PinhOS)", "url": "https://github.com/bpinh0/PinhOS"},
    {"title": "Wikipedia", "url": "https://en.wikipedia.org/"},
    {"title": "ClockworkPi Forum", "url": "https://forum.clockworkpi.com/"},
]


def _tok(theme, name, fallback):
    if theme is not None and hasattr(theme, "color"):
        return theme.color(name)
    return fallback


def _is_supported_board(board):
    if board is None:
        return False
    bid = str(getattr(board, "id", "") or "").lower()
    if bid in ("uconsole", "linux"):
        return True
    if hasattr(board, "has_capability") and board.has_capability("is_linux_host"):
        return True
    return False


def _draw_unsupported(board, theme):
    w = getattr(board, "display_width", 320)
    h = getattr(board, "display_height", 240)
    c_bg = _tok(theme, "bg", 0)
    c_acc = _tok(theme, "accent", 3)
    c_txt = _tok(theme, "text", 15)
    c_warn = _tok(theme, "warn", 11)
    board.fill(c_bg)
    board.fill_rect(0, 0, w, 20, c_acc)
    board.text("WEB BROWSER", 8, 6, _tok(theme, "accent_fg", 0))
    board.text("Unsupported on this board", 8, 36, c_warn)
    board.text("Requires: uConsole / Linux", 8, 54, c_txt)
    board.text("Press [ESC] to exit", 8, min(h - 16, 86), c_txt)
    board.show()


def _draw(board, theme, items, sel, status_msg):
    w = getattr(board, "display_width", 320)
    h = getattr(board, "display_height", 240)
    c_bg = _tok(theme, "bg", 0)
    c_surf = _tok(theme, "surface", 1)
    c_acc = _tok(theme, "accent", 3)
    c_afg = _tok(theme, "accent_fg", 0)
    c_txt = _tok(theme, "text", 15)
    c_ok = _tok(theme, "ok", 10)

    board.fill(c_bg)
    board.fill_rect(0, 0, w, 22, c_acc)
    board.text("WEB BROWSER (uConsole)", 10, 7, c_afg)

    y = 34
    for idx, it in enumerate(items):
        if y + 24 > h - 38:
            break
        if idx == sel:
            board.fill_rect(10, y, w - 20, 22, c_surf)
            board.rect(10, y, w - 20, 22, c_acc)
            board.text("> " + str(it.get("title", ""))[:32], 16, y + 7, c_acc)
        else:
            board.text("  " + str(it.get("title", ""))[:32], 16, y + 7, c_txt)
        y += 26

    if status_msg:
        board.text(str(status_msg)[:38], 10, h - 34, c_ok)
    board.text("[UP/DN] Select  [ENTER] Open  [ESC] Exit", 10, h - 16, c_txt)
    board.show()


def main(ctx):
    board = ctx.board
    theme = getattr(ctx, "theme", None)
    if board is None:
        return {"ok": False, "reason": "no_board"}

    if not _is_supported_board(board):
        _draw_unsupported(board, theme)
        return {"ok": False, "reason": "unsupported_target", "targets": APP_META["targets"]}

    state = ctx.load_state(default={"sel": 0, "bookmarks": list(DEFAULT_BOOKMARKS)}) or {}
    items = state.get("bookmarks") or list(DEFAULT_BOOKMARKS)
    sel = max(0, min(len(items) - 1, int(state.get("sel", 0))))
    status_msg = "Ready (Wayland Browser)"
    launched = []

    _draw(board, theme, items, sel, status_msg)
    if hasattr(board, "clear_input"):
        board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)

    try:
        while True:
            if hasattr(ctx, "yield_"):
                ctx.yield_(step_web=True)
            key = poll_fn() if poll_fn else None
            if not key:
                if hasattr(time, "sleep_ms"):
                    time.sleep_ms(30)
                else:
                    time.sleep(0.03)
                continue

            ku = str(key).upper()
            if ku in ("ESC", "Q", "BACK"):
                break
            elif ku == "UP":
                sel = (sel - 1) % len(items)
                _draw(board, theme, items, sel, status_msg)
            elif ku == "DOWN":
                sel = (sel + 1) % len(items)
                _draw(board, theme, items, sel, status_msg)
            elif ku in ("ENTER", "SPACE", " "):
                url = items[sel].get("url", "")
                res = ctx.open_url(url) if hasattr(ctx, "open_url") else {"ok": False, "error": "no open_url"}
                if isinstance(res, dict) and res.get("ok"):
                    launched.append(url)
                    status_msg = "Opened: " + str(items[sel].get("title", ""))
                else:
                    err = res.get("error", "failed") if isinstance(res, dict) else "failed"
                    status_msg = "Error: " + str(err)
                _draw(board, theme, items, sel, status_msg)
    finally:
        ctx.save_state({"sel": sel, "bookmarks": items})
        gc.collect()

    return {"ok": True, "app_id": ctx.app_id, "launched": launched}
