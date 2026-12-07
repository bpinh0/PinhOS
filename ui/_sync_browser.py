# PinhOS — Interactive GitHub Sync & Package Browser (ui/_sync_browser.py)
# Dedicated dual-board (320x320 PicoCalc & 240x135 Cardputer-Adv) GUI/TUI browser
# for GitHub Apps and Themes with F1:Install, F2:Remove, F3:Details, F4:Filter, F5:Sync.
# Transient module; unloaded cleanly via core.memutil.unload_module("ui._sync_browser").

import gc
import sys
import time

from core.config import PINHOS_ROOT
from ui.widgets import (
    Dialog,
    FooterBar,
    ListMenu,
    StatusBar,
    confirm_dialog,
    dialog_bounds,
    viewport_metrics,
)

_HINTS_FULL = "F1:Inst F2:Rem F3:Info F4:Cat F5:Sync ESC"
_HINTS_COMPACT = "F1:In F2:Rm F3:Inf F4:Cat F5:Syn ESC"


def _feed_wdt():
    try:
        w = sys.modules.get("__pinhos_wdt__")
        if w is not None:
            w.feed()
    except Exception:
        pass


def _idle_wait(ms=25):
    _feed_wdt()
    try:
        m = sys.modules.get("main") or sys.modules.get("_pinhos_main")
        if m and getattr(m, "runtime_state", {}).get("web_active") and hasattr(m, "step_webportal"):
            m.step_webportal(15)
            return
    except Exception:
        pass
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(int(ms))
    else:
        time.sleep(ms / 1000.0)


def extract_categories(catalog, kind="apps"):
    """
    Return ['All', ...] with sorted unique categories discovered in the synced catalog.
    Uses APP_META['category'] / store_index category for apps and theme style/schema for themes.
    """
    cats = []
    seen = set()
    for it in (catalog or []):
        if not isinstance(it, dict):
            continue
        c = str(it.get("category") or "").strip()
        if not c:
            continue
        cl = c.lower()
        if cl != "all" and cl not in seen:
            seen.add(cl)
            cats.append(c)
    cats.sort(key=lambda s: s.lower())
    return ["All"] + cats


def filter_catalog(catalog, category="All"):
    """Filter catalog items by category ('All' returns all items)."""
    cat = str(category or "All").strip()
    if not cat or cat.lower() == "all":
        return list(catalog or [])
    cl = cat.lower()
    return [it for it in (catalog or []) if str(it.get("category") or "").strip().lower() == cl]


def format_catalog_row(item, compact=False):
    """
    Format a catalog item into a ListMenu row dict with clear installation status
    prefix/badge and concise metadata that fits both 320x320 and 240x135 widths.
    """
    prefix = str(item.get("prefix") or " ")
    badge = str(item.get("badge") or "[AVAIL]")
    name = str(item.get("name") or item.get("filename") or "?")
    ver = str(item.get("version") or "").strip()
    vtag = ("v" + ver) if (ver and not ver.startswith(("v", "V"))) else ver

    if compact:
        # 240x135: ~26 chars available for label beside [AVAIL]/[INST]/[UPD]
        nm_cap = 16 if vtag else 23
        lbl = "{} {} {}".format(prefix, name[:nm_cap], vtag[:7]).rstrip()
    else:
        # 320x320: ~38 chars available for label beside badge
        cat = str(item.get("category") or "").strip()
        ctag = "[{}]".format(cat[:8]) if cat else ""
        nm_cap = 18 if ctag else 26
        parts = [prefix, name[:nm_cap]]
        if ctag:
            parts.append(ctag)
        if vtag:
            parts.append(vtag[:8])
        lbl = " ".join(parts).rstrip()

    return {
        "id": str(item.get("id") or item.get("filename") or ""),
        "item": item,
        "label": lbl,
        "badge": badge,
    }


def format_details_lines(item, compact=False):
    """
    Format full item metadata lines for the F3 Details Dialog:
    name, id, version, category, author/description, min_sram, ui_modes, and install status.
    Clamped to fit cleanly inside both 320x320 and 240x135 Dialog viewports.
    """
    max_w = 34 if compact else 44
    name = str(item.get("name") or "?")
    iid = str(item.get("id") or "?")
    ver = str(item.get("version") or "1.0")
    cat = str(item.get("category") or "General")
    author = str(item.get("author") or "bpinh0")
    desc = str(item.get("description") or "(No description)")
    sram_b = int(item.get("min_sram") or 0)
    sram_s = "{}KB".format(sram_b // 1024) if sram_b > 0 else "N/A"
    modes = item.get("ui_modes") or ["gui", "tui"]
    modes_s = "/".join([str(m) for m in modes])

    st = str(item.get("status") or "avail")
    lver = str(item.get("local_version") or "")
    if st == "inst":
        st_s = "Installed (v{})".format(lver or ver)
    elif st == "upd":
        st_s = "Update (v{}->v{})".format(lver or "?", ver)
    else:
        st_s = "Not installed"

    lines = [
        ("Name: " + name)[:max_w],
        ("ID  : {}  v{}".format(iid, ver))[:max_w],
        ("Cat : {}  By: {}".format(cat, author))[:max_w],
        ("SRAM: {}  UI: {}".format(sram_s, modes_s))[:max_w],
        ("Stat: " + st_s)[:max_w],
    ]

    # Wrap description cleanly across up to 2 lines
    d_prefix = "Desc: "
    rem = max(8, max_w - len(d_prefix))
    lines.append(d_prefix + desc[:rem])
    if len(desc) > rem:
        lines.append("  " + desc[rem:rem + max_w - 2])
    return lines


def _show_details_dialog(board, ui, item):
    """Open clamped F3 Details modal dialog; dismiss with ESC, ENTER, or BACK."""
    vp = viewport_metrics(board)
    compact = vp["compact"]
    dx, dy, dw, dh = dialog_bounds(
        board,
        pref_w=(232 if compact else 292),
        pref_h=(124 if compact else 188),
    )
    title = "DETAILS: " + str(item.get("name") or "Item")[:18]
    lines = format_details_lines(item, compact=compact)
    dlg = Dialog(
        dx, dy, dw, dh,
        title=title,
        lines=lines,
        footer="[ENT/ESC] Close",
        kind="info",
    )
    ui.add_widget(dlg)
    ui.render(force=True)
    board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)
    try:
        while True:
            _feed_wdt()
            k = poll_fn() if poll_fn else None
            if k:
                ku = str(k).upper()
                if ku in ("ESC", "ENTER", "RETURN", "BACK", "BACKSPACE", "SPACE", " ", "F3"):
                    board.beep(1000, 8)
                    break
            _idle_wait(25)
    except KeyboardInterrupt:
        pass
    ui.remove_widget(dlg)
    ui.mark_all_dirty(True)
    board.clear_input()


def _show_category_dialog(board, ui, categories, current_cat="All", prev_focus=None):
    """
    Open a compact clamped F4 Category Filter selection dialog.
    Returns selected category string, or None if cancelled.
    """
    vp = viewport_metrics(board)
    compact = vp["compact"]
    dx, dy, dw, dh = dialog_bounds(
        board,
        pref_w=(216 if compact else 244),
        pref_h=(118 if compact else 176),
    )
    sel_idx = 0
    for i, c in enumerate(categories):
        if c.lower() == str(current_cat or "All").lower():
            sel_idx = i
            break

    rows = []
    for c in categories:
        rows.append({
            "id": c,
            "label": c,
            "badge": "[*]" if c.lower() == str(current_cat or "All").lower() else "",
        })

    cat_lm = ListMenu(dx, dy, dw, dh, title="FILTER CATEGORY", items=rows, selected=sel_idx)
    ui.add_widget(cat_lm)
    ui.set_focus(cat_lm)
    ui.render(force=True)
    board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)
    chosen = None
    try:
        while True:
            _feed_wdt()
            k = poll_fn() if poll_fn else None
            if not k:
                _idle_wait(25)
                continue
            ku = str(k).upper()
            if ku in ("ESC", "BACK", "BACKSPACE"):
                board.beep(900, 8)
                break
            if ku in ("UP", "DOWN"):
                if cat_lm.handle_key(ku):
                    board.beep(1100, 6)
                    ui.render(force=False)
            elif ku in ("ENTER", "RETURN", "SPACE", " ", "F4"):
                it = cat_lm.get_selected_item()
                if isinstance(it, dict) and it.get("id"):
                    chosen = it["id"]
                board.beep(1300, 10)
                break
    except KeyboardInterrupt:
        chosen = None
    ui.remove_widget(cat_lm)
    if prev_focus is not None:
        ui.set_focus(prev_focus)
    ui.mark_all_dirty(True)
    board.clear_input()
    return chosen


def open_sync_browser(
    board,
    ui,
    kind="apps",
    theme_mgr=None,
    cfg=None,
    logger=None,
    rs=None,
    root=PINHOS_ROOT,
):
    """
    Interactive GitHub Sync & Package Browser for Apps or Themes.
    F1: Install/Update | F2: Remove | F3: Details | F4: Category Filter | F5: Refresh | ESC: Back.
    Works identically across 320x320 (PicoCalc) and 240x135 (Cardputer-Adv) in GUI & TUI.
    """
    import net.sync as _ns

    k = _ns._norm_kind(kind)
    is_apps = (k == "apps")
    head_tag = "APPS" if is_apps else "THEMES"
    sb_base = "Sync Apps" if is_apps else "Sync Themes"

    vp = viewport_metrics(board)
    compact = vp["compact"]
    hints = _HINTS_COMPACT if compact else _HINTS_FULL

    sb = StatusBar(0, 0, vp["w"], vp["sb_h"], title=sb_base, mode_label=ui.mode_badge)
    lm = ListMenu(
        vp["body_x"], vp["body_y"], vp["body_w"], vp["body_h"],
        title=head_tag,
        items=[{"id": "", "item": None, "label": "Syncing from GitHub...", "badge": ""}],
        selected=0,
    )
    fb = FooterBar(
        0, vp["fb_y"], vp["w"], vp["fb_h"],
        status="Fetching GitHub catalog...",
        status_kind="warn",
        hints=hints,
    )

    ui.clear_widgets()
    ui.add_widget(sb)
    ui.add_widget(lm)
    ui.add_widget(fb)
    ui.set_focus(lm)
    ui.render(force=True)

    catalog = []
    active_cat = "All"
    status_msg = "Catalog ready"
    status_kind = "info"

    def _header_title():
        if active_cat and active_cat.lower() != "all":
            return "{} [{}]".format(head_tag, active_cat[:14])
        return "{} [All]".format(head_tag)

    def _refresh_view(keep_sel=True, force=True):
        prev_sel = lm.selected if keep_sel else 0
        filtered = filter_catalog(catalog, active_cat)
        rows = [format_catalog_row(it, compact=compact) for it in filtered]
        if not rows:
            empty_lbl = "(No items - F5:Sync)" if not catalog else "(No items in filter)"
            rows = [{"id": "", "item": None, "label": empty_lbl, "badge": ""}]
        sel = max(0, min(prev_sel, len(rows) - 1))
        sb.update(
            title=_header_title() if compact else sb_base,
            mode_label=ui.mode_badge,
            right_text="{} pkg".format(len(filtered)),
        )
        lm.title = _header_title()
        lm.set_items(rows, selected=sel)
        fb.update(status=status_msg, status_kind=status_kind, hints=hints)
        ui.render(force=force)

    def _do_sync(initial=False):
        nonlocal catalog, active_cat, status_msg, status_kind
        fb.update(status="Syncing {} from GitHub...".format(k), status_kind="warn", hints=hints)
        ui.render(force=False)
        pw = False
        try:
            from core.memutil import prepare_for_tls, release_after_tls
            pw = prepare_for_tls(rs, keep=("ui._sync_browser", "net.sync", "boards.cardputer_adv"))
        except Exception:
            pw = False
        try:
            _feed_wdt()
            items, from_cache, err = _ns.fetch_catalog(
                k, config=cfg, root=root, rs=rs, use_cache_on_error=True
            )
            bid = str(getattr(board, "id", "picocalc") or "picocalc").lower()
            is_lin = bool(hasattr(board, "has_capability") and board.has_capability("is_linux_host"))
            items = _ns.filter_catalog_for_board(items, board_id=bid, is_linux=is_lin)
            _ns.classify_catalog(items, k, root=root)
            catalog = items
            cats = extract_categories(catalog, k)
            if active_cat not in cats:
                active_cat = "All"
            if err:
                if from_cache and catalog:
                    status_msg = "OFFLINE (cache): " + str(err)[:22]
                    status_kind = "warn"
                else:
                    status_msg = "OFFLINE: " + str(err)[:28]
                    status_kind = "err"
            else:
                status_msg = "Synced {} {} item(s)".format(len(catalog), head_tag.lower())
                status_kind = "ok"
        except Exception as e:
            status_msg = "Sync err: " + str(e)[:28]
            status_kind = "err"
        finally:
            try:
                from core.memutil import release_after_tls
                release_after_tls(rs, pw)
            except Exception:
                pass
            gc.collect()
        _refresh_view(keep_sel=(not initial), force=True)

    _do_sync(initial=True)
    board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)

    try:
        while True:
            _feed_wdt()
            key = poll_fn() if poll_fn else None
            if key is None:
                _idle_wait(25)
                continue
            ku = str(key).upper()

            if ku in ("ESC", "BACK", "BACKSPACE"):
                board.beep(950, 10)
                break

            if ku in ("UP", "DOWN"):
                if ui.handle_key(ku, allow_hotkeys=False):
                    board.beep(1100, 6)
                    ui.render(force=False)
                continue

            if ku == "F1":
                sel = lm.get_selected_item()
                it = sel.get("item") if isinstance(sel, dict) else None
                if not it:
                    continue
                def _on_prog(msg):
                    fb.update(status=msg, status_kind="warn", hints=hints)
                    ui.render(force=False)
                pw = False
                try:
                    from core.memutil import prepare_for_tls, release_after_tls
                    pw = prepare_for_tls(rs, keep=("ui._sync_browser", "net.sync", "boards.cardputer_adv"))
                except Exception:
                    pw = False
                try:
                    ok, msg = _ns.install_catalog_item(
                        it, kind=k, config=cfg, root=root, theme_mgr=theme_mgr, progress_cb=_on_prog
                    )
                finally:
                    try:
                        from core.memutil import release_after_tls
                        release_after_tls(rs, pw)
                    except Exception:
                        pass
                board.beep(1500 if ok else 700, 14)
                status_msg, status_kind = msg, ("ok" if ok else "err")
                if logger:
                    try:
                        logger.info("SYNC {}: {}".format(head_tag, msg))
                    except Exception:
                        pass
                _refresh_view(keep_sel=True, force=True)
                continue

            if ku == "F2":
                sel = lm.get_selected_item()
                it = sel.get("item") if isinstance(sel, dict) else None
                if not it:
                    continue
                if it.get("status") == "avail":
                    status_msg, status_kind = "Not installed", "info"
                    _refresh_view(keep_sel=True, force=False)
                    continue
                fn = str(it.get("filename") or it.get("name") or "")
                if not is_apps and fn[:-5].lower() == _ns.DEFAULT_FALLBACK_THEME_ID:
                    board.beep(700, 12)
                    status_msg, status_kind = "Cannot remove default theme", "warn"
                    _refresh_view(keep_sel=True, force=False)
                    continue
                if confirm_dialog(
                    board, ui,
                    "REMOVE PACKAGE?",
                    ["Delete local file:", fn[:28] + "?"],
                    kind="warn",
                ):
                    ok, msg = _ns.remove_catalog_item(
                        it, kind=k, root=root, theme_mgr=theme_mgr
                    )
                    board.beep(1250 if ok else 700, 12)
                    status_msg, status_kind = msg, ("warn" if ok else "err")
                    if ok and not is_apps and theme_mgr is not None:
                        try:
                            theme_mgr._push_to_board(theme_mgr.active)
                        except Exception:
                            pass
                    if logger and ok:
                        try:
                            logger.info("SYNC {}: {}".format(head_tag, msg))
                        except Exception:
                            pass
                _refresh_view(keep_sel=True, force=True)
                continue

            if ku in ("F3", "ENTER", "RETURN"):
                sel = lm.get_selected_item()
                it = sel.get("item") if isinstance(sel, dict) else None
                if not it:
                    continue
                board.beep(1200, 8)
                _show_details_dialog(board, ui, it)
                _refresh_view(keep_sel=True, force=True)
                continue

            if ku == "F4":
                cats = extract_categories(catalog, k)
                board.beep(1200, 8)
                picked = _show_category_dialog(board, ui, cats, current_cat=active_cat, prev_focus=lm)
                if picked is not None:
                    active_cat = picked
                    status_msg = "Filter: " + active_cat
                    status_kind = "info"
                _refresh_view(keep_sel=False, force=True)
                continue

            if ku == "F5":
                board.beep(1300, 10)
                _do_sync(initial=False)
                continue
    except KeyboardInterrupt:
        pass
    finally:
        catalog = None
        ui.clear_widgets()
        gc.collect()

    return status_msg, status_kind
