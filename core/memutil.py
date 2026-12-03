# PinhOS — Contiguous-Heap Diagnostics & Pressure Helper (core/memutil.py)
# Zero hardcoded GPIO pins; compiled to .mpy (-O2, v6.3) by picocalc.ps1.

import gc


def largest_free(cap=98304, step=1024):
    """
    Estimate the largest contiguous free SRAM block (bytes, default 96 KB cap) via
    gc.collect() + binary search with transient bytearray probes. Zero persistent heap.
    """
    gc.collect()
    free_b = gc.mem_free() if hasattr(gc, "mem_free") else int(cap)
    hi = min(int(cap), int(free_b))
    st = max(256, int(step))
    if hi < st:
        return 0
    # Quick fast-path check at ceiling
    try:
        b = bytearray(hi)
        b = None
        gc.collect()
        return hi
    except MemoryError:
        gc.collect()

    lo = 0
    best = 0
    while hi - lo >= st:
        mid = ((lo + hi) // (2 * st)) * st
        if mid <= lo:
            break
        try:
            b = bytearray(mid)
            b = None
            best = mid
            lo = mid + st
        except MemoryError:
            hi = mid - st
        gc.collect()
    return best


_TRANSIENT_MODS = (
    "ui.menu", "ui._menu_net", "ui._ble_menu", "ui._menu_adj", "ui._quick_settings", "ui._log_view", "ui._legal_view", "ui.qr",
    "ui._store", "ui._sync_browser", "ui._wizard", "core.ota", "net.sync", "net._ble_scan", "web.captive",
    "core.sandbox", "boards.generic_spi", "boards.cardputer_adv", "ui.fonts_ext",
)


def unload_module(name):
    """Unload a module from sys.modules AND detach it from its parent package."""
    import sys
    sys.modules.pop(name, None)
    dot = name.rfind(".")
    if dot > 0:
        parent = sys.modules.get(name[:dot])
        if parent is not None:
            try:
                delattr(parent, name[dot + 1:])
            except Exception:
                pass


def reclaim(level=1, rs=None, keep=()):
    """
    MemGuard reclaimer (call ONLY from safe points: idle tick / pre-flight, never mid-tool).
    L1: unload transient modules (menus, sandbox, tests.*) + gc.collect().
    L2: additionally stop an idle WebPortal (frees lwIP/uasyncio heap).
    Returns bytes freed.
    """
    import sys
    gc.collect()
    b0 = gc.mem_free() if hasattr(gc, "mem_free") else 0
    if level >= 1:
        for m in list(sys.modules.keys()):
            if m in keep:
                continue
            if m in _TRANSIENT_MODS or m == "tests" or m.startswith("tests."):
                unload_module(m)
        gc.collect()
    if level >= 2 and rs is not None:
        if rs.get("web_active"):
            ws = rs.get("web_server")
            if ws is not None and not getattr(ws, "pending_run", None):
                w = sys.modules.get("web")
                if w is not None:
                    try:
                        w.stop_portal(rs)
                    except Exception:
                        pass
        cp = rs.get("captive_portal")
        if cp is not None:
            try:
                cp.stop()
            except Exception:
                pass
            rs["captive_portal"] = None
            rs["softap_active"] = False
            unload_module("web.captive")
        gc.collect()
    return max(0, (gc.mem_free() if hasattr(gc, "mem_free") else 0) - b0)


def _mem_free(default=262144):
    return gc.mem_free() if hasattr(gc, "mem_free") else int(default)


def _mem_alloc(default=0):
    return gc.mem_alloc() if hasattr(gc, "mem_alloc") else int(default)


def mem_info(probe_cap=98304):
    """
    Return real heap statistics from gc.mem_free()/gc.mem_alloc() on MicroPython
    (both MCU and unix ports), with safe fallback on CPython hosts.
    """
    gc.collect()
    has_mp_gc = hasattr(gc, "mem_free") and hasattr(gc, "mem_alloc")
    free_b = _mem_free(default=262144)
    alloc_b = _mem_alloc(default=65536)
    total_b = free_b + alloc_b
    blk_b = largest_free(cap=probe_cap) if has_mp_gc else min(int(probe_cap), free_b)
    return {
        "free": free_b,
        "alloc": alloc_b,
        "total": total_b,
        "largest_free": blk_b,
        "free_kb": free_b // 1024,
        "alloc_kb": alloc_b // 1024,
        "total_kb": total_b // 1024,
        "micropython_gc": has_mp_gc,
    }


def ensure_heap(rs=None, min_free=98304, min_blk=32768, keep=()):
    """Pre-flight: guarantee free SRAM + contiguous block before heavy ops. Returns (free_bytes, ok)."""
    gc.collect()
    free_b = _mem_free(default=max(int(min_free), 262144))
    if free_b >= min_free and largest_free(min_blk) >= min_blk:
        return free_b, True
    reclaim(1, rs, keep)
    free_b = _mem_free(default=max(int(min_free), 262144))
    if free_b >= min_free and largest_free(min_blk) >= min_blk:
        return free_b, True
    reclaim(2, rs, keep)
    free_b = _mem_free(default=max(int(min_free), 262144))
    ok = free_b >= min_free // 2 and largest_free(min_blk) >= min_blk
    return free_b, ok


class MemGuard:
    """
    Context manager & helper wrapping reclaim()/ensure_heap()/mem_info() cleanly
    across RP2350, ESP32-S3, and MicroPython unix port.
    """

    def __init__(self, rs=None, min_free=65536, min_blk=16384, keep=(), level=1):
        self.rs = rs
        self.min_free = int(min_free)
        self.min_blk = int(min_blk)
        self.keep = tuple(keep or ())
        self.level = int(level)
        self.before = None
        self.after = None
        self.ok = True

    def __enter__(self):
        self.before = mem_info()
        _, self.ok = ensure_heap(rs=self.rs, min_free=self.min_free, min_blk=self.min_blk, keep=self.keep)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        reclaim(self.level, rs=self.rs, keep=self.keep)
        self.after = mem_info()
        return False


def prepare_for_tls(rs=None, keep=()):
    """
    Reclaim transient modules and pause any active WebPortal before opening
    mbedTLS ssl.wrap_socket() on RP2350 (520 KB SRAM).
    Returns a resume token to pass to release_after_tls(rs, token).
    """
    reclaim(1, rs=rs, keep=keep)
    paused_web = False
    if rs is not None and rs.get("web_active"):
        ws = rs.get("web_server")
        if ws is not None and hasattr(ws, "pause"):
            try:
                paused_web = bool(ws.pause())
            except Exception:
                paused_web = False
    gc.collect()
    return paused_web


def release_after_tls(rs=None, paused_web=False):
    """Resume a WebPortal that was paused by prepare_for_tls() and collect heap."""
    gc.collect()
    if paused_web and rs is not None:
        ws = rs.get("web_server")
        if ws is not None and hasattr(ws, "resume"):
            try:
                ws.resume()
            except Exception:
                pass


def heap_pressure(cfg=None, min_block=16384):
    """Return True if total free SRAM < swap_low_sram OR largest_free < min_block."""
    low_sram = 65536
    if cfg is not None:
        try:
            low_sram = int(cfg.get("swap_low_sram", 65536))
        except Exception:
            low_sram = 65536
    gc.collect()
    free_b = gc.mem_free() if hasattr(gc, "mem_free") else 262144
    if free_b < low_sram:
        return True
    return largest_free(cap=max(int(min_block), 16384)) < int(min_block)
