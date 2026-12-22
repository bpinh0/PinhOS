# PinhOS — GitHub Themes & Apps Sync (net/sync.py)
# Streams .json themes and .py apps from GitHub into /sd/pinhos/ in <=1KB chunks,
# validates themes (strict Theme schema) and apps (APP_META) before atomic install.
# Zero hardcoded GPIO pins; safe when offline.

import gc
import json
import os
import sys

from core.config import PINHOS_ROOT, _mkdir_p, load_version_manifest

DEFAULT_REPO = "bpinh0/PinhOS"
DEFAULT_BRANCH = "main"
DEFAULT_FALLBACK_THEME_ID = "cyber_amber"
CHUNK_SIZE = 1024


def get_repo_info(config=None):
    """Single source of truth for OTA/Store repo: config.json override -> version.json (#21, #94)."""
    try:
        from core.ota import get_ota_repo
        return get_ota_repo(config=config)
    except Exception:
        pass
    m = load_version_manifest()
    ota = m.get("ota", {}) if isinstance(m, dict) else {}
    repo = ota.get("repo") or DEFAULT_REPO
    branch = ota.get("branch") or DEFAULT_BRANCH
    return str(repo).strip(), str(branch).strip()


def _feed_wdt():
    try:
        import sys as _sy
        _w = _sy.modules.get("__pinhos_wdt__")
        if _w is not None:
            _w.feed()
    except Exception:
        pass


def _http_get_stream(url, dst_path=None, max_bytes=32768):
    """
    HTTPS GET using urequests/requests (if present) or raw socket+ssl.
    If dst_path is given, streams response in 1 KB chunks to dst_path and returns byte count.
    Otherwise returns decoded text (capped at max_bytes). Socket timeout capped <= 4s for WDT (Refs #28).
    """
    gc.collect()
    _feed_wdt()
    try:
        import urequests as req_mod
    except Exception:
        try:
            import requests as req_mod
        except Exception:
            req_mod = None

    headers = {"User-Agent": "PinhOS-PicoCalc/1.0"}
    if req_mod is not None:
        try:
            r = req_mod.get(url, headers=headers, timeout=4)
        except TypeError:
            r = req_mod.get(url, headers=headers)
        try:
            _feed_wdt()
            code = getattr(r, "status_code", 200)
            if code != 200:
                raise RuntimeError("HTTP {}".format(code))
            if dst_path is not None:
                raw = getattr(r, "raw", None)
                total = 0
                with open(dst_path, "wb") as f:
                    if raw is not None and hasattr(raw, "read"):
                        while total < max_bytes:
                            _feed_wdt()
                            ch = raw.read(1024)
                            if not ch:
                                break
                            f.write(ch)
                            total += len(ch)
                    else:
                        data = r.content
                        for i in range(0, len(data), 1024):
                            _feed_wdt()
                            f.write(data[i:i + 1024])
                        total = len(data)
                return total
            return r.text
        finally:
            try:
                r.close()
            except Exception:
                pass
            gc.collect()

    # Fallback raw TLS socket GET (zero external dependency, <=4s socket timeout for WDT)
    import socket
    import ssl
    if not url.startswith("https://"):
        raise RuntimeError("Only https:// supported")
    rest = url[8:]
    host, _, path = rest.partition("/")
    path = "/" + path
    s = socket.socket()
    s.settimeout(4)
    _feed_wdt()
    addr = socket.getaddrinfo(host, 443)[0][-1]
    _feed_wdt()
    s.connect(addr)
    _feed_wdt()
    if hasattr(ssl, "create_default_context"):
        ctx = ssl.create_default_context()
        ss = ctx.wrap_socket(s, server_hostname=host)
    elif hasattr(ssl, "CERT_REQUIRED"):
        ss = ssl.wrap_socket(s, server_hostname=host, cert_reqs=ssl.CERT_REQUIRED)
    else:
        ss = ssl.wrap_socket(s, server_hostname=host)
    _feed_wdt()
    try:
        req = "GET {} HTTP/1.0\r\nHost: {}\r\nUser-Agent: PinhOS/1.0\r\nConnection: close\r\n\r\n".format(path, host)
        ss.write(req.encode())
        # Read headers
        hdr = b""
        while b"\r\n\r\n" not in hdr and len(hdr) < 4096:
            _feed_wdt()
            ch = ss.read(256)
            if not ch:
                break
            hdr += ch
        hpart, _, body = hdr.partition(b"\r\n\r\n")
        first = hpart.split(b"\r\n", 1)[0]
        if b" 200 " not in first:
            raise RuntimeError(first.decode("utf-8", "ignore")[:28])
        if dst_path is not None:
            total = 0
            with open(dst_path, "wb") as f:
                if body:
                    f.write(body); total += len(body)
                while total < max_bytes:
                    _feed_wdt()
                    ch = ss.read(1024)
                    if not ch:
                        break
                    f.write(ch); total += len(ch)
            return total
        out = bytearray(body)
        while len(out) < max_bytes:
            _feed_wdt()
            ch = ss.read(1024)
            if not ch:
                break
            out.extend(ch)
        return bytes(out).decode("utf-8", "ignore")
    finally:
        try:
            ss.close()
        except Exception:
            pass
        try:
            s.close()
        except Exception:
            pass
        gc.collect()


def _check_wifi():
    from net.wifi import get_wifi_manager
    st = get_wifi_manager().status()
    if not st.get("connected"):
        raise RuntimeError("Wi-Fi not connected")


def _list_github_dir(repo, branch, subdir):
    url = "https://api.github.com/repos/{}/contents/{}?ref={}".format(repo, subdir, branch)
    txt = _http_get_stream(url, dst_path=None, max_bytes=24576)
    items = json.loads(txt)
    if not isinstance(items, list):
        raise RuntimeError("Bad GitHub listing")
    return items


def sync_themes(config=None, theme_mgr=None, progress_cb=None):
    """Sync *.json themes from GitHub repo/themes/ with strict schema validation."""
    _check_wifi()
    repo, branch = get_repo_info(config)
    items = _list_github_dir(repo, branch, "themes")
    tdir = PINHOS_ROOT + "/themes"
    synced, skipped = 0, 0
    from core.theme import load_theme_file

    for it in items:
        nm = str(it.get("name", ""))
        dl = it.get("download_url")
        if not nm.endswith(".json") or not dl or nm.startswith("."):
            continue
        if progress_cb:
            progress_cb("Theme: " + nm[:24])
        dst = tdir + "/" + nm
        tmp = dst + ".tmp"
        try:
            _http_get_stream(dl, dst_path=tmp, max_bytes=4096)
            load_theme_file(tmp, strict=True)
            try:
                os.remove(dst)
            except OSError:
                pass
            os.rename(tmp, dst)
            synced += 1
        except Exception:
            skipped += 1
            try:
                os.remove(tmp)
            except OSError:
                pass
        gc.collect()

    if theme_mgr is not None:
        theme_mgr.refresh_catalog()
    return synced, skipped


def sync_apps(config=None, progress_cb=None):
    """Sync *.py sandboxed apps from GitHub repo/apps/ with APP_META validation."""
    _check_wifi()
    repo, branch = get_repo_info(config)
    items = _list_github_dir(repo, branch, "apps")
    adir = PINHOS_ROOT + "/apps"
    synced, skipped = 0, 0
    from core.sandbox import inspect_app

    for it in items:
        nm = str(it.get("name", ""))
        dl = it.get("download_url")
        if not nm.endswith(".py") or not dl or nm.startswith("_"):
            continue
        if progress_cb:
            progress_cb("App: " + nm[:26])
        dst = adir + "/" + nm
        tmp = dst + ".tmp"
        try:
            _http_get_stream(dl, dst_path=tmp, max_bytes=32768)
            inspect_app(tmp)
            try:
                os.remove(dst)
            except OSError:
                pass
            os.rename(tmp, dst)
            synced += 1
        except Exception:
            skipped += 1
            try:
                os.remove(tmp)
            except OSError:
                pass
        gc.collect()

    return synced, skipped


def check_remote_version(config=None):
    """Fetch remote version.json from GitHub and return (local_ver, remote_ver, repo)."""
    _check_wifi()
    repo, branch = get_repo_info(config)
    url = "https://raw.githubusercontent.com/{}/{}/version.json".format(repo, branch)
    txt = _http_get_stream(url, dst_path=None, max_bytes=4096)
    data = json.loads(txt)
    local_ver = str(load_version_manifest().get("version", "?"))
    remote_ver = str(data.get("version", "?")) if isinstance(data, dict) else "?"
    return local_ver, remote_ver, repo + "@" + branch


def _norm_kind(kind):
    k = str(kind or "apps").strip().lower()
    if k in ("theme", "themes"):
        return "themes"
    return "apps"


def _safe_filename(name, kind):
    k = _norm_kind(kind)
    ext = ".py" if k == "apps" else ".json"
    nm = str(name or "").strip().replace("\\", "/")
    if not nm or "/" in nm or ".." in nm or nm.startswith("."):
        raise ValueError("Invalid filename")
    if not nm.endswith(ext):
        raise ValueError("Expected {} file".format(ext))
    if k == "apps" and nm.startswith("_"):
        raise ValueError("Private app blocked")
    return nm


def _ver_tuple(ver_str):
    """Normalize version strings ('2', '2.0', 'v1.0.1-alpha.1') into comparable tuples."""
    s = str(ver_str or "").strip()
    if not s:
        return ()
    if s.startswith(("v", "V")):
        s = s[1:]
    core, _, pre = s.partition("-")
    parts = []
    for tok in core.split(".")[:3]:
        try:
            parts.append(int(tok))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    if not pre:
        return (parts[0], parts[1], parts[2], 1, ())
    pp = []
    for tok in pre.split("."):
        try:
            pp.append((0, int(tok)))
        except ValueError:
            pp.append((1, tok))
    return (parts[0], parts[1], parts[2], 0, tuple(pp))


def _normalize_catalog_item(raw, kind, repo, branch):
    """Normalize a store_index.json or GitHub Contents item into a compact dict."""
    k = _norm_kind(kind)
    ext = ".py" if k == "apps" else ".json"
    subdir = "apps" if k == "apps" else "themes"
    fn = str(raw.get("filename") or raw.get("name") or "").strip()
    if not fn.endswith(ext):
        if raw.get("id"):
            fn = str(raw.get("id")).strip() + ext
    fn = _safe_filename(fn, k)
    stem = fn[:-len(ext)]
    item_id = str(raw.get("id") or stem).strip().lower()
    disp_name = str(raw.get("name") or stem.replace("_", " ").title()).strip()
    if disp_name.endswith(ext):
        disp_name = stem.replace("_", " ").title()
    ver = str(raw.get("version") or "1.0").strip()
    cat = str(raw.get("category") or "").strip()
    if not cat:
        if k == "themes":
            vt = _ver_tuple(ver)
            cat = "Schema v2" if (vt and vt[0] >= 2) else "Schema v1"
        else:
            cat = "General"
    url = str(raw.get("url") or raw.get("download_url") or "").strip()
    if not url:
        url = "https://raw.githubusercontent.com/{}/{}/{}/{}".format(repo, branch, subdir, fn)
    modes = raw.get("ui_modes")
    if isinstance(modes, (list, tuple)) and modes:
        ui_modes = [str(m) for m in modes]
    else:
        ui_modes = ["gui", "tui"]
    try:
        min_sram = int(raw.get("min_sram", 16384 if k == "apps" else 0))
    except Exception:
        min_sram = 16384 if k == "apps" else 0
    raw_targets = raw.get("targets")
    if isinstance(raw_targets, (list, tuple)) and raw_targets:
        targets = [str(t).strip().lower() for t in raw_targets if str(t).strip()]
    else:
        targets = ["all"]
    return {
        "type": "app" if k == "apps" else "theme",
        "id": item_id,
        "name": disp_name,
        "filename": fn,
        "version": ver,
        "category": cat,
        "author": str(raw.get("author") or "bpinh0").strip(),
        "description": str(raw.get("description") or "").strip(),
        "min_sram": min_sram,
        "ui_modes": ui_modes,
        "targets": targets,
        "url": url,
        "sha256": str(raw.get("sha256") or "").strip().lower(),
    }


def filter_catalog_for_board(items, board_id="picocalc", is_linux=False):
    """Filter catalog items by APP_META/store_index targets so Linux-only apps never appear on MCUs."""
    from core.sandbox import is_app_target_compatible
    out = []
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        if it.get("type") == "app" and not is_app_target_compatible(it, board_id=board_id, is_linux=is_linux):
            continue
        out.append(it)
    return out


def _cache_path(kind, root=PINHOS_ROOT):
    return root.rstrip("/") + "/logs/sync_cache_{}.json".format(_norm_kind(kind))


def save_cached_catalog(kind, items, root=PINHOS_ROOT):
    """Atomically cache compact catalog entries on SD for offline browsing."""
    try:
        r = root.rstrip("/")
        _mkdir_p(r + "/logs")
        dst = _cache_path(kind, root=r)
        tmp = dst + ".tmp"
        compact = []
        for it in (items or []):
            compact.append({
                "type": it.get("type", "app" if _norm_kind(kind) == "apps" else "theme"),
                "id": it.get("id", ""),
                "name": it.get("name", ""),
                "filename": it.get("filename", ""),
                "version": it.get("version", ""),
                "category": it.get("category", ""),
                "author": it.get("author", "bpinh0"),
                "description": it.get("description", ""),
                "min_sram": it.get("min_sram", 0),
                "ui_modes": it.get("ui_modes", ["gui", "tui"]),
                "url": it.get("url", ""),
                "sha256": it.get("sha256", ""),
            })
        with open(tmp, "w") as f:
            json.dump({"kind": _norm_kind(kind), "items": compact}, f)
        try:
            os.remove(dst)
        except OSError:
            pass
        os.rename(tmp, dst)
        return True
    except Exception:
        return False
    finally:
        gc.collect()


def load_cached_catalog(kind, root=PINHOS_ROOT):
    """Load cached catalog entries from SD (returns [] if missing or corrupt)."""
    try:
        with open(_cache_path(kind, root=root), "r") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return list(data["items"])
    except Exception:
        pass
    return []


def fetch_catalog(kind, config=None, root=PINHOS_ROOT, rs=None, use_cache_on_error=True):
    """
    Fetch remote Apps or Themes catalog from GitHub (store_index.json -> Contents API fallback).
    Streams in <= 1 KB chunks, feeds __pinhos_wdt__, caches on success, and falls back to
    cached catalog on offline/network errors when use_cache_on_error=True.
    Returns (items_list, from_cache_bool, error_str_or_None).
    """
    k = _norm_kind(kind)
    want_type = "app" if k == "apps" else "theme"
    subdir = "apps" if k == "apps" else "themes"
    ext = ".py" if k == "apps" else ".json"
    repo, branch = get_repo_info(config)

    _feed_wdt()
    gc.collect()
    try:
        _check_wifi()
        items = []

        # 1. Primary: compact store_index.json manifest
        idx_url = "https://raw.githubusercontent.com/{}/{}/store_index.json".format(repo, branch)
        try:
            _feed_wdt()
            txt = _http_get_stream(idx_url, dst_path=None, max_bytes=24576)
            data = json.loads(txt)
            txt = None
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                for raw in data["items"]:
                    if isinstance(raw, dict) and str(raw.get("type", "")).lower() == want_type:
                        try:
                            items.append(_normalize_catalog_item(raw, k, repo, branch))
                        except Exception:
                            pass
            data = None
            gc.collect()
        except Exception:
            items = []

        # 2. Fallback: GitHub Contents API directory listing
        if not items:
            _feed_wdt()
            raw_list = _list_github_dir(repo, branch, subdir)
            for ent in raw_list:
                if not isinstance(ent, dict):
                    continue
                nm = str(ent.get("name", ""))
                dl = ent.get("download_url")
                if not nm.endswith(ext) or not dl or nm.startswith("."):
                    continue
                if k == "apps" and nm.startswith("_"):
                    continue
                try:
                    items.append(_normalize_catalog_item({
                        "filename": nm,
                        "name": nm[:-len(ext)].replace("_", " ").title(),
                        "version": "1.0",
                        "url": str(dl),
                    }, k, repo, branch))
                except Exception:
                    pass
            raw_list = None
            gc.collect()

        if items:
            save_cached_catalog(k, items, root=root)
        return items, False, None
    except Exception as e:
        err_s = str(e) or "Sync failed"
        if use_cache_on_error:
            cached = load_cached_catalog(k, root=root)
            return cached, bool(cached), err_s
        return [], False, err_s
    finally:
        gc.collect()


def _read_local_meta(item, kind, root=PINHOS_ROOT, inspect_fn=None):
    """Read local installed app APP_META or theme JSON metadata (returns dict or None)."""
    k = _norm_kind(kind)
    subdir = "apps" if k == "apps" else "themes"
    try:
        fn = _safe_filename(item.get("filename") or item.get("name", ""), k)
    except Exception:
        return None
    lpath = root.rstrip("/") + "/" + subdir + "/" + fn
    try:
        os.stat(lpath)
    except OSError:
        return None

    if k == "apps":
        if inspect_fn is None:
            from core.sandbox import inspect_app
            inspect_fn = inspect_app
        try:
            meta = inspect_fn(lpath)
            return meta if isinstance(meta, dict) else {}
        except Exception:
            return {}
    else:
        try:
            with open(lpath, "r") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def classify_item(item, kind=None, root=PINHOS_ROOT, inspect_fn=None):
    """
    Classify a catalog item against local /sd/pinhos/{apps,themes}/ state:
      - 'inst'  -> badge '[INST]', prefix '*'
      - 'upd'   -> badge '[UPD]',  prefix '^'  (remote version differs from local)
      - 'avail' -> badge '[AVAIL]', prefix ' '
    Also enriches missing metadata from local APP_META / theme JSON when installed.
    """
    k = _norm_kind(kind or ("themes" if item.get("type") == "theme" else "apps"))
    local_meta = _read_local_meta(item, k, root=root, inspect_fn=inspect_fn)
    if local_meta is None:
        info = {
            "status": "avail",
            "badge": "[AVAIL]",
            "prefix": " ",
            "local_version": None,
        }
        item.update(info)
        return info

    # Enrich item metadata from local file when remote manifest omitted fields
    if local_meta:
        if not item.get("id") and local_meta.get("id"):
            item["id"] = str(local_meta["id"])
        if local_meta.get("category") and item.get("category") in ("", "General"):
            item["category"] = str(local_meta["category"])
        if local_meta.get("author") and item.get("author") in ("", "bpinh0"):
            item["author"] = str(local_meta["author"])
        if local_meta.get("description") and not item.get("description"):
            item["description"] = str(local_meta["description"])
        if local_meta.get("min_sram") and not item.get("min_sram"):
            try:
                item["min_sram"] = int(local_meta["min_sram"])
            except Exception:
                pass
        if isinstance(local_meta.get("ui_modes"), (list, tuple)) and local_meta["ui_modes"]:
            item["ui_modes"] = [str(m) for m in local_meta["ui_modes"]]

    lver = str(local_meta.get("version") or "").strip() if local_meta else ""
    rver = str(item.get("version") or "").strip()
    if lver and rver and _ver_tuple(rver) != _ver_tuple(lver):
        info = {
            "status": "upd",
            "badge": "[UPD]",
            "prefix": "^",
            "local_version": lver,
        }
    else:
        info = {
            "status": "inst",
            "badge": "[INST]",
            "prefix": "*",
            "local_version": lver or rver or "1.0",
        }
    item.update(info)
    return info


def classify_catalog(items, kind, root=PINHOS_ROOT):
    """Classify all items in a catalog in one pass, unloading core.sandbox afterwards."""
    k = _norm_kind(kind)
    inspect_fn = None
    loaded_sbx = False
    if k == "apps" and items:
        was_loaded = "core.sandbox" in sys.modules
        try:
            from core.sandbox import inspect_app
            inspect_fn = inspect_app
            loaded_sbx = not was_loaded
        except Exception:
            inspect_fn = None
    try:
        for it in (items or []):
            classify_item(it, kind=k, root=root, inspect_fn=inspect_fn)
    finally:
        if loaded_sbx:
            inspect_fn = None
            try:
                from core.memutil import unload_module
                unload_module("core.sandbox")
            except Exception:
                sys.modules.pop("core.sandbox", None)
            gc.collect()
    return items


def install_catalog_item(item, kind=None, config=None, root=PINHOS_ROOT, theme_mgr=None, progress_cb=None, local_src=None):
    """
    Stream (<= 1 KB chunks), validate, and atomically install (.tmp -> os.rename) a
    single app or theme into /sd/pinhos/{apps,themes}/. Feeds __pinhos_wdt__ & calls gc.collect().
    Returns (ok_bool, message_str).
    """
    k = _norm_kind(kind or ("themes" if item.get("type") == "theme" else "apps"))
    subdir = "apps" if k == "apps" else "themes"
    try:
        fn = _safe_filename(item.get("filename") or item.get("name", ""), k)
    except Exception as e:
        return False, "Bad name: " + str(e)[:24]

    r = root.rstrip("/")
    tdir = r + "/" + subdir
    _mkdir_p(tdir)
    dst = tdir + "/" + fn
    tmp = dst + ".tmp"
    _feed_wdt()
    gc.collect()

    try:
        if local_src is not None:
            if progress_cb:
                progress_cb("Staging " + fn[:22])
            with open(local_src, "rb") as sf, open(tmp, "wb") as df:
                while True:
                    _feed_wdt()
                    ch = sf.read(CHUNK_SIZE)
                    if not ch:
                        break
                    df.write(ch)
        else:
            _check_wifi()
            url = str(item.get("url") or "").strip()
            if not url:
                repo, branch = get_repo_info(config)
                url = "https://raw.githubusercontent.com/{}/{}/{}/{}".format(repo, branch, subdir, fn)
            if progress_cb:
                progress_cb("Downloading " + fn[:20])
            _http_get_stream(url, dst_path=tmp, max_bytes=32768 if k == "apps" else 8192)

        if progress_cb:
            progress_cb("Validating " + fn[:20])
        _feed_wdt()

        if k == "apps":
            was_sbx = "core.sandbox" in sys.modules
            from core.sandbox import inspect_app
            try:
                meta = inspect_app(tmp, strict=True)
                if meta.get("version"):
                    item["version"] = str(meta["version"])
            finally:
                if not was_sbx:
                    try:
                        from core.memutil import unload_module
                        unload_module("core.sandbox")
                    except Exception:
                        sys.modules.pop("core.sandbox", None)
        else:
            from core.theme import load_theme_file
            load_theme_file(tmp, strict=True)

        # Atomic swap (.tmp -> dst)
        try:
            os.remove(dst)
        except OSError:
            pass
        os.rename(tmp, dst)

        if k == "themes" and theme_mgr is not None:
            try:
                theme_mgr.refresh_catalog()
            except Exception:
                pass

        classify_item(item, kind=k, root=r)
        return True, "Installed {}".format(str(item.get("name", fn))[:22])
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False, "Install err: " + str(e)[:26]
    finally:
        gc.collect()


def remove_catalog_item(item, kind=None, root=PINHOS_ROOT, theme_mgr=None, fallback_theme=DEFAULT_FALLBACK_THEME_ID):
    """
    Safely remove an installed app or theme from /sd/pinhos/{apps,themes}/.
    Protects the built-in fallback theme ('cyber_amber') from deletion and falls back
    to the default theme if the currently active theme is removed.
    Returns (ok_bool, message_str).
    """
    k = _norm_kind(kind or ("themes" if item.get("type") == "theme" else "apps"))
    subdir = "apps" if k == "apps" else "themes"
    try:
        fn = _safe_filename(item.get("filename") or item.get("name", ""), k)
    except Exception as e:
        return False, "Bad name: " + str(e)[:24]

    r = root.rstrip("/")
    dst = r + "/" + subdir + "/" + fn

    if k == "themes":
        tid = fn[:-5].lower()
        fb_id = str(fallback_theme or DEFAULT_FALLBACK_THEME_ID).strip().lower()
        if tid == fb_id:
            return False, "Cannot remove default theme"

    try:
        os.stat(dst)
    except OSError:
        classify_item(item, kind=k, root=r)
        return False, "Not installed"

    try:
        os.remove(dst)
        if k == "themes" and theme_mgr is not None:
            fb_id = str(fallback_theme or DEFAULT_FALLBACK_THEME_ID).strip().lower()
            act_id = str(getattr(getattr(theme_mgr, "active", None), "id", "") or "").lower()
            try:
                theme_mgr.refresh_catalog()
            except Exception:
                pass
            if act_id == fn[:-5].lower():
                try:
                    theme_mgr.apply(fb_id, persist=True)
                except Exception:
                    pass
        classify_item(item, kind=k, root=r)
        return True, "Removed {}".format(str(item.get("name", fn))[:22])
    except Exception as e:
        return False, "Remove err: " + str(e)[:26]
    finally:
        gc.collect()
