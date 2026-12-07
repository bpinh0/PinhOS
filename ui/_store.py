# PinhOS Phase 5.3 — Transient GitHub App, Theme & Font Store (ui/_store.py)
# Browses remote catalog (store_index.json with GitHub dir auto-discovery fallback),
# streams assets in <= 1 KB chunks with SHA-256 verification via core.ota, validates
# apps via SandboxRunner strict policy gate, themes via Theme Schema v2, and fonts (570 B).
# Transient .mpy module; unloaded via MemGuard.reclaim(). Zero hardcoded GPIO pins.

import gc
import json
import os
import sys
import time

from core.config import PINHOS_ROOT, _mkdir_p

_CATEGORIES = ("all", "app", "theme", "font")
_DIR_MAP = {
    "app": "apps",
    "theme": "themes",
    "font": "fonts",
}
_EXT_MAP = {
    "app": ".py",
    "theme": ".json",
    "font": ".bin",
}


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


def _safe_filename(name, item_type):
    nm = str(name or "").strip().replace("\\", "/")
    if "/" in nm or ".." in nm or nm.startswith(".") or not nm:
        raise ValueError("Invalid store filename")
    ext = _EXT_MAP.get(item_type)
    if not ext or not nm.endswith(ext):
        raise ValueError("Expected {} file".format(ext or "?"))
    if item_type == "app" and nm.startswith("_"):
        raise ValueError("Private app module blocked")
    return nm


def _is_installed(item, root=PINHOS_ROOT):
    try:
        sub = _DIR_MAP.get(item.get("type", ""), "")
        nm = _safe_filename(item.get("filename") or item.get("name", ""), item.get("type", ""))
        os.stat(root.rstrip("/") + "/" + sub + "/" + nm)
        return True
    except Exception:
        return False


def validate_staged_item(item_type, tmp_path):
    """
    Validate a downloaded .tmp Store asset before atomic install:
      - app   : SandboxRunner strict policy gate + APP_META inspection
      - theme : Strict Theme Schema v1/v2 JSON validation
      - font  : Exact 570-byte 6x8 bitmap font size validation
    Returns (ok_bool, detail_str).
    """
    t = str(item_type or "").lower()
    if t == "app":
        from core.sandbox import inspect_app
        try:
            meta = inspect_app(tmp_path, strict=True)
            return True, "v{} ({}K)".format(meta.get("version", "1.0"), int(meta.get("min_sram", 16384)) // 1024)
        finally:
            sys.modules.pop("core.sandbox", None)
            gc.collect()
    if t == "theme":
        from core.theme import load_theme_file
        th = load_theme_file(tmp_path, strict=True)
        return True, "v{} {}".format(getattr(th, "schema_version", 1), th.name[:16])
    if t == "font":
        from ui.fonts import FONT_BYTES
        sz = int(os.stat(tmp_path)[6])
        if sz != FONT_BYTES:
            raise ValueError("Font must be {}B (got {}B)".format(FONT_BYTES, sz))
        return True, "{}B 6x8".format(sz)
    raise ValueError("Unknown store item type: " + t)


def install_store_item(item, root=PINHOS_ROOT, rs=None, theme_mgr=None, progress_cb=None, local_src=None):
    """
    Stream, SHA-256 verify, policy-validate, and atomically install a Store item
    (app -> apps/, theme -> themes/, font -> fonts/) with .bak rollback safety.
    Returns (ok_bool, message_str).
    """
    import core.ota as _ota
    t = str(item.get("type", "")).lower()
    if t not in _DIR_MAP:
        return False, "Unsupported type: " + t
    try:
        nm = _safe_filename(item.get("filename") or item.get("name", ""), t)
    except Exception as e:
        return False, str(e)[:32]

    rel_path = _DIR_MAP[t] + "/" + nm
    r = root.rstrip("/")
    _mkdir_p(r + "/" + _DIR_MAP[t])
    tmp_path = r + "/" + rel_path + ".tmp"
    exp_sha = str(item.get("sha256", "") or "").strip().lower()

    try:
        if local_src is not None:
            # Copy local_src to tmp_path in <= 1 KB chunks (used by offline self-tests)
            with open(local_src, "rb") as src_f, open(tmp_path, "wb") as dst_f:
                while True:
                    ch = src_f.read(1024)
                    if not ch:
                        break
                    dst_f.write(ch)
            if exp_sha:
                got = _ota.sha256_file(tmp_path)
                if got != exp_sha:
                    raise ValueError("SHA-256 mismatch")
        else:
            url = str(item.get("url", "") or "").strip()
            if not url:
                cfg = rs.get("config") if isinstance(rs, dict) else None
                repo, branch = _ota.get_ota_repo(config=cfg)
                url = "https://raw.githubusercontent.com/{}/{}/{}".format(repo, branch, rel_path)
            if progress_cb:
                progress_cb("Downloading " + nm[:22])
            _ota.stream_https_to_file(
                url, tmp_path,
                expected_sha256=(exp_sha or None),
                max_bytes=65536 if t == "app" else 8192,
                rs=rs,
            )

        if progress_cb:
            progress_cb("Validating " + nm[:22])
        _ok_v, v_det = validate_staged_item(t, tmp_path)

        ok_sw, sw_msg = _ota.apply_atomic_swap([(rel_path, tmp_path, exp_sha)], root=r)
        if not ok_sw:
            return False, sw_msg
        if t == "theme" and theme_mgr is not None:
            try:
                theme_mgr.refresh_catalog()
            except Exception:
                pass
        return True, "Installed {} ({})".format(nm[:18], v_det[:14])
    except Exception as e:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        return False, "Install err: " + str(e)[:30]
    finally:
        gc.collect()


def fetch_store_catalog(repo=None, branch=None, root=PINHOS_ROOT, rs=None):
    """
    Fetch remote store_index.json (<= 1 KB streamed HTTPS) or fall back to
    auto-discovering apps/, themes/, and fonts/ from GitHub Contents API.
    Returns list of item dicts: {type, name, filename, version, url, sha256, min_sram}.
    """
    import core.ota as _ota
    if not repo or not branch:
        cfg = rs.get("config") if isinstance(rs, dict) else None
        r0, b0 = _ota.get_ota_repo(config=cfg)
        repo = repo or r0
        branch = branch or b0

    tmp_idx = root.rstrip("/") + "/logs/_store_idx.tmp"
    items = []
    try:
        idx_url = "https://raw.githubusercontent.com/{}/{}/store_index.json".format(repo, branch)
        try:
            _ota.stream_https_to_file(idx_url, tmp_idx, max_bytes=24576, rs=rs)
            with open(tmp_idx, "r") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                from core.sandbox import is_app_target_compatible
                b_obj = rs.get("board") if isinstance(rs, dict) else None
                bid = str(getattr(b_obj, "id", "picocalc") or "picocalc").lower()
                is_lin = bool(b_obj is not None and hasattr(b_obj, "has_capability") and b_obj.has_capability("is_linux_host"))
                for it in data["items"]:
                    if isinstance(it, dict) and it.get("type") in _DIR_MAP:
                        if it.get("type") == "app" and not is_app_target_compatible(it, board_id=bid, is_linux=is_lin):
                            continue
                        items.append(it)
                if items:
                    return items
        except Exception:
            pass

        # Fallback: discover apps/, themes/, fonts/ directly from GitHub Contents API
        for itype, subdir in (("app", "apps"), ("theme", "themes"), ("font", "fonts")):
            ext = _EXT_MAP[itype]
            api_url = "https://api.github.com/repos/{}/contents/{}?ref={}".format(repo, subdir, branch)
            try:
                _ota.stream_https_to_file(api_url, tmp_idx, max_bytes=24576, rs=rs)
                with open(tmp_idx, "r") as f:
                    arr = json.load(f)
                if not isinstance(arr, list):
                    continue
                for ent in arr:
                    nm = str(ent.get("name", ""))
                    dl = ent.get("download_url")
                    if not nm.endswith(ext) or not dl or nm.startswith("."):
                        continue
                    if itype == "app" and nm.startswith("_"):
                        continue
                    items.append({
                        "type": itype,
                        "name": nm[:-len(ext)],
                        "filename": nm,
                        "version": "1.0",
                        "url": str(dl),
                        "sha256": "",
                        "min_sram": 24576 if itype == "app" else 0,
                    })
            except Exception:
                pass
        return items
    finally:
        try:
            os.remove(tmp_idx)
        except OSError:
            pass
        gc.collect()


def open_store_ui(board, ui, theme_mgr=None, cfg=None, logger=None, rs=None):
    """Dual-UI GitHub App, Theme & Font Store browser."""
    from ui.widgets import StatusBar, ListMenu, FooterBar, confirm_dialog
    from net.wifi import get_wifi_manager

    if not get_wifi_manager().status().get("connected"):
        return "Wi-Fi offline (connect STA first)", "warn"

    sb = StatusBar(0, 0, 320, 20, title="PinhOS Store", mode_label=ui.mode_badge)
    lm = ListMenu(4, 23, 312, 249, title="APP & THEME STORE", items=[{"id": "", "label": "Loading catalog...", "badge": ""}])
    fb = FooterBar(0, 276, 320, 44, status="Fetching GitHub catalog...", status_kind="warn", hints="TAB:Filter ENT:Install D:Del ESC:Back")
    ui.clear_widgets()
    ui.add_widget(sb); ui.add_widget(lm); ui.add_widget(fb)
    ui.set_focus(lm)
    ui.render(force=True)

    catalog = []
    cat_idx = 0
    status_msg = "Catalog ready"
    status_kind = "info"

    def _refresh_list():
        nonlocal catalog
        cat = _CATEGORIES[cat_idx]
        filtered = [it for it in catalog if cat == "all" or it.get("type") == cat]
        rows = []
        for idx, it in enumerate(filtered):
            tag = {"app": "APP", "theme": "THM", "font": "FNT"}.get(it.get("type", ""), "?")
            inst = "*" if _is_installed(it) else ""
            rows.append({
                "id": idx,
                "item": it,
                "label": "[{}] {}".format(tag, str(it.get("name", "?"))[:20]),
                "badge": ("INST" if inst else "GET"),
            })
        if not rows:
            rows = [{"id": -1, "item": None, "label": "(No items in filter)", "badge": ""}]
        sb.update(title="Store [{}]".format(cat.upper()), mode_label=ui.mode_badge, right_text="{} items".format(len(filtered)))
        lm.title = "STORE ({})".format(cat.upper())
        lm.set_items(rows, selected=0)
        fb.update(status=status_msg, status_kind=status_kind, hints="TAB:Filter ENT:Install D:Del ESC:Back")
        ui.render(force=True)

    try:
        catalog = fetch_store_catalog(rs=rs, repo=None, branch=None)
        status_msg = "Loaded {} item(s)".format(len(catalog)) if catalog else "Catalog empty or unreachable"
        status_kind = "ok" if catalog else "warn"
    except Exception as e:
        status_msg = "Catalog err: " + str(e)[:26]
        status_kind = "err"
    _refresh_list()

    board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)
    try:
        while True:
            _feed_wdt()
            k = poll_fn() if poll_fn else None
            if k is None:
                _sleep_ms(30)
                continue
            ku = str(k).upper()
            if ku in ("ESC", "BACK", "BACKSPACE", "Q"):
                board.beep(950, 10)
                break
            if ku in ("UP", "DOWN"):
                if ui.handle_key(ku, allow_hotkeys=False):
                    board.beep(1100, 8)
                    ui.render(force=False)
            elif ku in ("TAB", "F"):
                cat_idx = (cat_idx + 1) % len(_CATEGORIES)
                board.beep(1250, 10)
                _refresh_list()
            elif ku == "ENTER":
                sel = lm.get_selected_item()
                it = sel.get("item") if isinstance(sel, dict) else None
                if not it:
                    continue
                def _on_prog(m):
                    fb.update(status=m, status_kind="warn")
                    ui.render(force=False)
                ok, msg = install_store_item(it, rs=rs, theme_mgr=theme_mgr, progress_cb=_on_prog)
                board.beep(1500 if ok else 700, 15)
                status_msg, status_kind = msg, ("ok" if ok else "err")
                if logger:
                    try:
                        logger.info("STORE: " + msg)
                    except Exception:
                        pass
                _refresh_list()
            elif ku == "D":
                sel = lm.get_selected_item()
                it = sel.get("item") if isinstance(sel, dict) else None
                if it and _is_installed(it):
                    nm = str(it.get("filename") or it.get("name", ""))
                    if confirm_dialog(board, ui, "REMOVE ITEM?", ["Delete installed file:", nm[:28] + "?"]):
                        try:
                            sub = _DIR_MAP[it["type"]]
                            os.remove(PINHOS_ROOT.rstrip("/") + "/" + sub + "/" + nm)
                            status_msg, status_kind = "Removed " + nm[:20], "warn"
                        except Exception as e:
                            status_msg, status_kind = "Del err: " + str(e)[:22], "err"
                    _refresh_list()
    except KeyboardInterrupt:
        pass
    ui.clear_widgets()
    gc.collect()
    return status_msg, status_kind
