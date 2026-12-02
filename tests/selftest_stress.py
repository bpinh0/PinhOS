# PinhOS — Stress & Concurrency Self-Test Gates 13-14 (tests/selftest_stress.py)
# Loaded on demand and purged immediately to preserve RP2350 SRAM (Refs #11).

import gc
import json
import os
import sys

for _p in (".", "/", "/sd/pinhos"):
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)
if ".frozen" in sys.path:
    try:
        os.stat("/sd/pinhos/_pinhos_main.mpy")
        _sd_overlay = True
    except OSError:
        _sd_overlay = False
    if not _sd_overlay:
        sys.path.remove(".frozen")
        sys.path.insert(0, ".frozen")

try:
    import uasyncio as asyncio
except ImportError:
    import asyncio

CAP_96K = 96 * 1024

_REAL_TOOLS = (
    "tools/files.py",
    "tools/editor.py",
    "tools/net_tools.py",
    "tools/sysmon.py",
    "tools/uart_term.py",
    "tools/shell.py",
    "apps/hello_world.py",
)


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _quiesce_web():
    """Stop any autostarted WebPortal and close orphaned listeners so port 8080/lwIP memory is free."""
    import sys
    for mn in ("main", "_pinhos_main"):
        m = sys.modules.get(mn)
        if m is not None and hasattr(m, "stop_webportal"):
            try:
                m.stop_webportal()
            except Exception:
                pass
    gc.collect()


def _start_ws(ws):
    """Start WebServer; on lwIP ENOMEM, collect and retry once."""
    import time
    try:
        ws.start()
    except OSError:
        _quiesce_web()
        time.sleep_ms(500) if hasattr(time, "sleep_ms") else time.sleep(0.5)
        gc.collect()
        ws.start()


def test_stress_sandbox_20x(root="/sd/pinhos", iters=20):
    """Gate 13: Launch real tools via SandboxRunner.run_file() 20x with WebPortal up; assert largest_free(96KB) >= 16 KB."""
    from boards import get_board
    from core.config import ConfigManager, load_version_manifest
    from core.memutil import largest_free
    from core.sandbox import SandboxRunner
    from core.theme import get_theme_manager
    from ui.engine import UIEngine
    from web.server import WebServer

    board = get_board()
    cfg = ConfigManager()
    manifest = load_version_manifest(root=root)
    tm = get_theme_manager(config=cfg, board=board)
    ui = UIEngine(board=board, theme_manager=tm, config=cfg)

    ws = WebServer(board=board, config=cfg, manifest=manifest, root=root, host="0.0.0.0", port=8080)
    _quiesce_web()
    _start_ws(ws)
    orig_poll = board.poll_key
    min_blk = CAP_96K
    free0 = gc.mem_free() if hasattr(gc, "mem_free") else 0
    blk0 = largest_free(CAP_96K)
    try:
        # Return ESC immediately so interactive tools execute full init + render + cleanup cleanly
        board.poll_key = lambda: "ESC"
        sbx = SandboxRunner(board=board, config=cfg, theme=tm, ui=ui)
        base = root.rstrip("/") + "/"
        for i in range(int(iters)):
            rel = _REAL_TOOLS[i % len(_REAL_TOOLS)]
            args = {"path": base + "notes.txt"} if rel == "tools/editor.py" else None
            res = sbx.run_file(base + rel, args=args, wait_on_error=False)
            _assert(res.get("ok"), "iter {} ({}) failed: {}".format(i, rel, res.get("error")))
            blk = largest_free(CAP_96K)
            if blk < min_blk:
                min_blk = blk
        _assert(min_blk >= 16384, "largest_free dropped to {}B (<16KB)".format(min_blk))
    finally:
        board.poll_key = orig_poll
        ws.stop()
        gc.collect()
        gc.collect()
    free1 = gc.mem_free() if hasattr(gc, "mem_free") else 0
    blk1 = largest_free(CAP_96K)
    return "{}x real tools OK (free {}K->{}K, min_blk={}KB, end_blk={}KB)".format(
        iters, free0 // 1024, free1 // 1024, min_blk // 1024, blk1 // 1024
    )


def test_stress_wifi_web_concurrent(root="/sd/pinhos"):
    """Gate 14: Run Wi-Fi scan while WebServer actively serves HTTP requests, plus pause/resume check."""
    from boards import get_board
    from core.config import load_version_manifest
    from core.memutil import largest_free
    from net.wifi import get_wifi_manager
    from tests.selftest_p4 import _req_pipe
    from web.server import WebServer

    board = get_board()
    manifest = load_version_manifest(root=root)
    ws = WebServer(board=board, manifest=manifest, root=root, host="0.0.0.0", port=8080)
    _quiesce_web()
    _start_ws(ws)
    lp = asyncio.get_event_loop()
    nets_found = 0
    th = {"X-PinhOS-Token": ws.token}  # /api/* requires token (Refs #23)
    try:
        # Serve HTTP request before scan
        c1, b1 = lp.run_until_complete(_req_pipe(ws, "GET", "/api/status", hdrs=th))
        _assert(c1 == 200 and json.loads(b1.decode("utf-8")).get("ok"), "pre-scan status failed: {}".format(c1))

        # Run single-pass Wi-Fi scan while WebServer is active (non-fatal if no Wi-Fi HW in sim)
        wm = get_wifi_manager()
        try:
            nets = wm.scan()
            nets_found = len(nets) if isinstance(nets, list) else 0
        except Exception:
            nets_found = 0

        # Serve HTTP requests immediately after/concurrent with scan & step server
        ws.step(10)
        c2, b2 = lp.run_until_complete(_req_pipe(ws, "GET", "/api/status", hdrs=th))
        st2 = json.loads(b2.decode("utf-8"))
        _assert(c2 == 200 and st2.get("ok") and "sram_largest" in st2, "post-scan status failed: {}".format(c2))

        # Verify pause/resume cycle leaves listener healthy
        _assert(ws.pause(), "ws.pause() failed")
        _assert(not ws.running, "ws still running after pause")
        _assert(ws.resume(), "ws.resume() failed")
        _assert(ws.running, "ws not running after resume")
        c3, _ = lp.run_until_complete(_req_pipe(ws, "GET", "/api/status", hdrs=th))
        _assert(c3 == 200, "post-resume status failed: {}".format(c3))

        blk = largest_free(CAP_96K)
        _assert(blk >= 16384, "largest_free {}B < 16KB after scan+web".format(blk))
    finally:
        ws.stop()
        gc.collect()
        gc.collect()
    return "scan({} APs)+HTTP 200+pause/resume OK (blk={}KB)".format(nets_found, blk // 1024)


def test_stress_menu_walk(root="/sd/pinhos"):
    """Deep Stress: Walk all 6 Settings/Launcher categories via UI menu tree + theme/mode toggles."""
    from boards import get_board
    from core.config import ConfigManager, load_version_manifest
    from core.memutil import largest_free
    from core.theme import get_theme_manager
    from ui.engine import UIEngine

    board = get_board()
    cfg = ConfigManager()
    manifest = load_version_manifest(root=root)
    tm = get_theme_manager(config=cfg, board=board)
    ui = UIEngine(board=board, theme_manager=tm, config=cfg)

    orig_poll = board.poll_key
    min_blk = CAP_96K
    try:
        board.poll_key = lambda: "ESC"
        import ui.menu as um
        for cat in ("toolkit", "files", "apps", "system", "settings", "net", "set_time"):
            um.open_menu_tree(board, ui, tm, cfg, None, None, manifest, cat, None)
            blk = largest_free(CAP_96K)
            if blk < min_blk:
                min_blk = blk
        for _ in range(5):
            tm.cycle(step=1, persist=True)
            ui.toggle_mode(persist=False)
        _assert(min_blk >= 16384, "menu walk largest_free {}B < 16KB".format(min_blk))
    finally:
        board.poll_key = orig_poll
        import sys
        um = None
        for _m in ("ui.menu", "ui._menu_net", "ui._log_view", "net.sync"):
            sys.modules.pop(_m, None)
        gc.collect()
        gc.collect()
    # Verify App Drawer / DASHBOARD_ACTIONS & theme toggle after menu unload do NOT re-import ui.menu
    import sys as _s2
    from ui.widgets import DASHBOARD_ACTIONS
    _assert(len(DASHBOARD_ACTIONS) == 6 and "ui.menu" not in _s2.modules, "DASHBOARD_ACTIONS leaked ui.menu")
    for _ in range(5):
        ui.cycle_theme(step=1, persist=True)
        ui.render(force=True)
    tm.apply("cyber_amber", persist=True)
    return "7 menus+5x theme/mode OK (min_blk={}KB)".format(min_blk // 1024)


def test_stress_ble_wifi_coex(root="/sd/pinhos"):
    """Gate 15: BLE 5.2 HID windowed scan + burst injection + disconnect while WebServer serves HTTP."""
    import os
    import sys
    from boards import get_board, MOD_NONE
    from core.config import load_version_manifest
    from core.memutil import largest_free, unload_module
    from net.ble import BleManager
    from tests.selftest_p4 import _req_pipe
    from tests.selftest_p6 import _MockBleRadio, _make_adv
    from web.server import WebServer

    board = get_board()
    board.clear_input()
    manifest = load_version_manifest(root=root)
    ws = WebServer(board=board, manifest=manifest, root=root, host="0.0.0.0", port=8080)
    tmp_ble = root.rstrip("/") + "/logs/_stress_ble.json"
    _quiesce_web()
    _start_ws(ws)
    lp = asyncio.get_event_loop()
    th = {"X-PinhOS-Token": ws.token}
    try:
        adv_kb = (1, b"\xAA\xBB\xCC\xDD\xEE\x11", 0, -55, _make_adv("StressKB", 0x1812, 0x03C1))
        radio = _MockBleRadio(adv_items=[adv_kb])
        ble = BleManager(cfg_path=tmp_ble, board=board, ble_iface=radio)
        found = ble.scan(duration_ms=800, hid_only=True)
        _assert(len(found) == 1 and "net._ble_scan" not in sys.modules, "BLE coex scan/unload failed")

        c1, b1 = lp.run_until_complete(_req_pipe(ws, "GET", "/api/status", hdrs=th))
        _assert(c1 == 200 and json.loads(b1.decode("utf-8")).get("ok"), "HTTP status during BLE failed")

        ok, _ = ble.connect(found[0]["mac"], addr_type=1, name="StressKB", kind="kb")
        _assert(ok and ble.connected, "BLE stress connect failed")

        # 24-key barcode burst (3x8-key bursts drained cooperatively, <= MAX_RX_QUEUE=32) + modifier hold + sudden disconnect
        got = 0
        for idx in range(24):
            u = 0x1E + (idx % 10)  # digits 1..0
            radio.emit_notify(12, bytes([0x00, 0, u, 0, 0, 0, 0, 0]))
            radio.emit_notify(12, bytes([0x00, 0, 0, 0, 0, 0, 0, 0]))
            if (idx & 7) == 7:
                while board.read_key() is not None:
                    got += 1
        while board.read_key() is not None:
            got += 1
        _assert(got == 24, "Expected 24 barcode keys, got {}".format(got))

        radio.emit_notify(12, bytes([0x03, 0, 0, 0, 0, 0, 0, 0]))  # Ctrl+Shift held
        ble.drain_reports(board=board)
        radio.emit_disconnect()
        _assert(board.get_modifiers() == MOD_NONE, "Modifiers stuck after stress BLE disconnect")

        ws.step(10)
        c2, _ = lp.run_until_complete(_req_pipe(ws, "GET", "/api/status", hdrs=th))
        _assert(c2 == 200, "Post-BLE HTTP status failed: {}".format(c2))
        ble.disable()
        blk = largest_free(CAP_96K)
        _assert(blk >= 16384, "largest_free {}B < 16KB after BLE+WiFi coex".format(blk))
    finally:
        ws.stop()
        board.clear_input()
        for p in (tmp_ble, tmp_ble + ".tmp"):
            try:
                os.remove(p)
            except OSError:
                pass
        for mod_name in ("net._ble_scan", "boards.hid", "net.ble", "tests.selftest_p6"):
            unload_module(mod_name)
        gc.collect()
        gc.collect()
    return "BLE+HTTP coex 24-key burst OK (blk={}KB)".format(blk // 1024)


def run_stress(root="/sd/pinhos", deep=False):
    r13 = test_stress_sandbox_20x(root=root)
    gc.collect()
    r14 = test_stress_wifi_web_concurrent(root=root)
    gc.collect()
    r15 = test_stress_ble_wifi_coex(root=root)
    gc.collect()
    res = {"gate13": r13, "gate14": r14, "gate15": r15}
    if deep:
        res["menu_walk"] = test_stress_menu_walk(root=root)
        gc.collect()
    return res
