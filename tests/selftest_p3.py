# PinhOS Phase 3 — On-Device Self-Test Gates 9 & 10 (tests/selftest_p3.py)
# Loaded on-demand by tests/selftest.py and purged immediately to keep peak SRAM low.

import os
import sys
import gc


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_busybox_shell(root="/sd/pinhos"):
    """
    Gate 9: BusyBox shell engine + streaming file commands.
    Tests ls, pwd, echo > file, cat | grep, head/tail/wc/hexdump, df, free, rm + safety,
    20-entry history ring, tab-completion, and < 2 KB SRAM delta.
    """
    from boards import get_board
    from tools.shell import Shell, LineInput, tokenize, parse, HIST_MAX
    from core.theme import ThemeManager

    board = get_board()
    root = root.rstrip("/")
    work = root + "/logs/_sh_gate"
    tmp = root + "/tmp_test.txt"

    def run(sh, line):
        lines = []
        rc = sh.run_line(line, out=lambda text, tag=" ": lines.append(text))
        return rc, lines

    def cleanup(sh):
        for ln in ("rm -f " + tmp, "rm -rf " + work):
            sh.run_line(ln, out=lambda text, tag=" ": None)

    def exercise(sh):
        toks = tokenize('echo "a b" \'c d\' ; ls | grep x >> out.txt')
        _assert([t[1] for t in toks if t[0] == "w"] == ["echo", "a b", "c d", "ls", "grep", "x", "out.txt"], "tokenize mismatch")
        pipes = parse(toks)
        _assert(len(pipes) == 2 and pipes[1][1]["redir"] == (">>", "out.txt"), "parse mismatch")

        rc, out = run(sh, "pwd")
        _assert(rc == 0 and out == [root], "pwd mismatch: " + repr(out))
        rc, out = run(sh, "ls")
        _assert(rc == 0 and any("main.py" in x for x in out), "ls missing main.py")
        rc, out = run(sh, "ls -l tools")
        _assert(rc == 0 and any("shell.py" in x for x in out), "ls -l tools missing shell.py")

        rc, out = run(sh, "echo hello pinhos > " + tmp)
        _assert(rc == 0 and out == [], "echo > failed")
        run(sh, 'echo "err: disk full" >> ' + tmp)
        run(sh, "echo fine >> " + tmp)
        rc, out = run(sh, "cat " + tmp + " | grep err")
        _assert(rc == 0 and out == ["err: disk full"], "cat | grep mismatch: " + repr(out))
        rc, out = run(sh, "cat " + tmp + " | grep -i HELLO | wc -l")
        _assert(out and out[0].strip() == "1", "pipe wc -l mismatch: " + repr(out))
        rc, out = run(sh, "echo one; echo two")
        _assert(out == ["one", "two"], "';' chain mismatch")

        big = work + "/big.txt"
        with open(big, "w") as f:
            for i in range(120):
                f.write("line {:03d} lorem ipsum\n".format(i))
        rc, out = run(sh, "head -n 2 " + big)
        _assert(out == ["line 000 lorem ipsum", "line 001 lorem ipsum"], "head mismatch")
        rc, out = run(sh, "tail -n 2 " + big)
        _assert(out == ["line 118 lorem ipsum", "line 119 lorem ipsum"], "tail mismatch")
        rc, out = run(sh, "hexdump -n 16 " + big)
        _assert(len(out) == 2 and all(len(x) <= 53 for x in out), "hexdump mismatch")

        rc, out = run(sh, "df")
        _assert(rc == 0 and any("/sd" in x for x in out), "df mismatch: " + repr(out))
        rc, out = run(sh, "free")
        _assert(rc == 0 and any(x.startswith("Mem:") for x in out), "free mismatch: " + repr(out))
        for cmd in ("uname -a", "ver", "uptime", "bat", "bl", "ps", "dmesg -n 3", "hwinfo", "i2cscan", "theme", "help"):
            rc, out = run(sh, cmd)
            _assert(rc == 0 and len(out) >= 1, "'{}' failed: {}".format(cmd, repr(out)))

        for victim in ("/", "/sd", "/sd/pinhos"):
            rc, out = run(sh, "rm -rf " + victim)
            _assert(rc == 1 and "refusing" in out[0], "rm guard failed on " + victim)
        rc, out = run(sh, "rm " + tmp)
        _assert(rc == 0, "rm tmp failed")

        li = LineInput()
        for i in range(25):
            li.push_history("cmd {}".format(i))
        _assert(len(li.hist) == HIST_MAX == 20 and li.hist[0] == "cmd 5", "history cap failed")
        nl, np_, _c = sh.complete("ca", 2)
        _assert(nl == "cat " and np_ == 4, "cmd tab-complete failed")
        nl, np_, _c = sh.complete("ls /sd/pinhos/to", 16)
        _assert(nl == "ls /sd/pinhos/tools/", "path tab-complete failed: " + repr(nl))

        # Regression test for sh.on_output / _sb_out (no MicroPython list.__setitem__ AttributeError)
        sc_test = [5]
        def _test_on_out():
            sc_test[0] = 0
        sh.on_output = _test_on_out
        sh.run_line("echo on_output_ok")
        sh.on_output = None
        _assert(sc_test[0] == 0 and any("on_output_ok" in r for r in sh.scrollback.lines), "sh.on_output regression failed")

    sh = Shell(board=board, theme_mgr=ThemeManager(themes_dir=root + "/themes", config=None, board=board), cwd=root)
    try:
        try:
            os.mkdir(work)
        except OSError:
            pass
        cleanup(sh)
        try:
            os.mkdir(work)
        except OSError:
            pass
        exercise(sh)
        gc.collect(); gc.collect()
        m0 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        exercise(sh)
        cleanup(sh)
        sh.scrollback.clear()
        del sh
        gc.collect(); gc.collect()
        m1 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        delta = max(0, m0 - m1)
        _assert(delta < 2048, "BusyBox SRAM delta {}B >= 2048B".format(delta))
    finally:
        for mn in ("tools.shell", "tools._shell_cmds"):
            sys.modules.pop(mn, None)
        gc.collect()
        board.ensure_serial_repl()

    return "ls/pwd/echo>/cat|grep/df/free/rm OK (d={}B)".format(delta)


def test_phase3_field_tools(root="/sd/pinhos"):
    """
    Gate 10: Static APP_META inspection of all 6 tools/*.py + streaming File Manager,
    Text Editor, Net Probes WoL, HAL UART1 open/close, and SysMon SD benchmark (< 2 KB delta).
    """
    from boards import get_board
    from core.sandbox import inspect_app

    board = get_board()
    root = root.rstrip("/")
    for rel in ("tools/shell.py", "tools/editor.py", "tools/files.py",
                "tools/net_tools.py", "tools/uart_term.py", "tools/sysmon.py"):
        meta = inspect_app(root + "/" + rel)
        _assert(meta.get("entry") == "main" and meta.get("min_sram", 0) >= 16384, "Bad APP_META in " + rel)

    tmp_f = root + "/logs/_gate10_ed.json"
    bres = {"write_kbps": 0, "read_kbps": 0}
    try:
        def _run_one(mod_name, fn):
            gc.collect()
            m = __import__(mod_name, None, None, ("*",))
            try:
                return fn(m)
            finally:
                m = None
                sys.modules.pop(mod_name, None)
                gc.collect()

        def _exercise():
            def _t_files(tf):
                ents = tf.list_dir_entries(root + "/tools")
                _assert(any(e["name"] == "shell.py" for e in ents), "files list missing shell.py")
                lns, nb = tf.read_text_preview(root + "/version.json", max_bytes=1024)
                _assert(nb > 20 and len(lns) >= 3, "files text preview failed")
                hx = tf.read_hex_preview(root + "/version.json", max_bytes=32)
                _assert(len(hx) == 4 and all(len(r) <= 53 for r in hx), "files hex preview failed")
            _run_one("tools.files", _t_files)

            def _t_ed(te):
                with open(tmp_f, "w") as f:
                    f.write('{"gate": 10}\n')
                ed = te.Editor(board, None, tmp_f)
                ed.load()
                _assert(ed.lines and '"gate": 10' in ed.lines[0], "Editor.load failed")
                ed.lines = ['{"gate": 10, "ok": true}']
                _assert(ed.save(), "Editor.save valid JSON failed")
                ed.lines = ['{broken']
                _assert(not ed.save(), "Editor.save should warn on bad JSON")
            _run_one("tools.editor", _t_ed)

            def _t_net(tn):
                pkt = tn.build_wol_packet("AA:BB:CC:DD:EE:FF")
                _assert(len(pkt) == 102 and pkt[:6] == b"\xff" * 6, "WoL packet invalid")
                _assert(isinstance(tn.get_wifi_status(), dict), "wifi status failed")
            _run_one("tools.net_tools", _t_net)

            def _t_uart(tu):
                board.open_aux_uart(115200)
                board.close_aux_uart()
                _assert(tu.format_rx_chunk(b"AB", hex_mode=True)[0].startswith("41 42"), "UART hex fmt failed")
            _run_one("tools.uart_term", _t_uart)

            def _t_sys(ts):
                r = ts.run_sd_benchmark(8)
                _assert(r["ok"] and r["write_kbps"] > 0 and r["read_kbps"] > 0, "SD bench failed")
                return r
            res_sys = _run_one("tools.sysmon", _t_sys)
            return res_sys

        _exercise()
        gc.collect(); gc.collect()
        m0 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        bres = _exercise()
        gc.collect(); gc.collect()
        m1 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        delta = max(0, m0 - m1)
        _assert(delta < 2048, "Field tools SRAM delta {}B >= 2048B".format(delta))

        # Verify CTRL+P screenshot + confirmation toast and non-blocking CTRL+Q LNK mode
        for _um in (
            "core.sandbox", "core.theme", "ui.widgets", "ui.gui", "ui.tui", "ui.engine",
            "tools.files", "tools.editor", "tools.net_tools", "tools.uart_term", "tools.sysmon",
        ):
            sys.modules.pop(_um, None)
        gc.collect(); gc.collect()
        import main as _pm
        _ui = _pm.runtime_state.get("ui")
        if _ui is None:
            _, _ui = _pm._ensure_ui_services(board)
        shot_p = board.screenshot()
        _assert(shot_p and shot_p.endswith(".bmp"), "screenshot capture failed")
        on1, m1_s = _pm.toggle_serial_link(board, enable=True)
        _assert(on1 and _pm.runtime_state.get("serial_link") is True and "LNK ON" in m1_s, "LNK enable failed")
        _assert(getattr(board, "_serial_link_enabled", True) is True, "HAL serial link not enabled")
        _assert(_pm._enter_sleep_mode(board, _ui, None, countdown_s=1) is False, "LNK should suppress sleep")
        on2, m2_s = _pm.toggle_serial_link(board, enable=False)
        _assert((not on2) and _pm.runtime_state.get("serial_link") is False, "LNK disable failed")
        _assert(getattr(board, "_serial_link_enabled", False) is False, "HAL serial link not locked when OFF")
        # Restore COM4 dupterm immediately so automated COM4 selftest output continues cleanly
        if hasattr(board, "set_serial_link"):
            board.set_serial_link(True)
        _pm = None
        sys.modules.pop("main", None)
        sys.modules.pop("_pinhos_main", None)
        gc.collect(); gc.collect()
        from ui.widgets import show_screenshot_toast
        fn, smsg = show_screenshot_toast(board, _ui, path=shot_p, timeout_ticks=1)
        _assert(fn and fn.startswith("shot_") and "Saved:" in str(smsg), "screenshot toast failed")
        try:
            os.remove(shot_p)
        except OSError:
            pass
        # Verify PWM WAV Audio HAL hooks + apps/audio_player.py strict policy & clean stop_audio()
        from core.sandbox import inspect_app
        ap_meta = inspect_app(root.rstrip("/") + "/apps/audio_player.py", strict=True)
        _assert(ap_meta.get("id") == "audio_player" and ap_meta.get("min_sram", 0) >= 24576, "audio_player meta fail")
        sys.modules.pop("core.sandbox", None)
        for _ah in ("play_audio", "step_audio", "stop_audio", "audio_playing"):
            _assert(hasattr(board, _ah), "Board missing audio HAL hook: " + _ah)
        _assert(board.audio_playing() is False, "audio_playing should be False initially")
        board.stop_audio()
        gc.collect()
    finally:
        try:
            os.remove(tmp_f)
        except OSError:
            pass
        board.close_aux_uart()
        if hasattr(board, "set_serial_link"):
            board.set_serial_link(True)
        board.ensure_serial_repl()

    return "6 tools OK | SD W:{}K/s R:{}K/s (d={}B)".format(bres["write_kbps"], bres["read_kbps"], delta)


def test_desktop_home(root="/sd/pinhos"):
    """Gate 11: Desktop Home (GUI+TUI), L/R Quick-Strip, [F1] Help, Theme Schema v2 + 6x8 Fonts & Notes <= 1 KB."""
    # 1. Verify 6-category Settings tree + NTP resync & WDT log picker on a clean heap, then unload ui.menu
    for _k in list(sys.modules):
        if _k in ("ui", "core", "tools", "net", "web", "main", "_pinhos_main") or _k.startswith(("ui.", "core.", "tools.", "net.", "web.")):
            sys.modules.pop(_k, None)
    gc.collect(); gc.collect()
    from ui.menu import MENU_TREE
    set_entry = MENU_TREE.get("settings", ("", ()))
    set_items = set_entry[1] if isinstance(set_entry, tuple) and len(set_entry) >= 2 else ()
    set_ids = [it.get("id") for it in set_items if isinstance(it, dict)]
    for req in ("cat:set_conn", "cat:set_time", "cat:set_display", "cat:set_bar_snd", "cat:set_power", "cat:set_about"):
        _assert(req in set_ids, "Missing settings category: " + req)
    _assert(len(set_items) == 6, "Expected 6 settings categories, got {}".format(len(set_items)))
    time_items = MENU_TREE.get("set_time", ("", ()))[1]
    _assert(any(it.get("id") == "ntp:resync" for it in time_items), "Missing ntp:resync in set_time")
    conn_items = MENU_TREE.get("set_conn", ("", ()))[1]
    _assert(any(it.get("id") == "wifi:softap" for it in conn_items), "Missing wifi:softap in set_conn")
    _assert(any(it.get("id") == "wifi:softap_fb" for it in conn_items), "Missing wifi:softap_fb in set_conn")
    _assert(any(it.get("id") == "ota:update" for it in conn_items), "Missing ota:update in set_conn")
    _assert(any(it.get("id") == "store:open" for it in conn_items), "Missing store:open in set_conn")
    MENU_TREE = None
    set_items = None
    time_items = None
    conn_items = None
    for _um in ("ui", "ui.menu", "ui._menu_net", "ui._legal_view"):
        sys.modules.pop(_um, None)

    import ui._log_view as _lv
    log_names = [it.get("name") for it in _lv._list_logs(root.rstrip("/") + "/logs")]
    _assert("wdt.log" in log_names and "softap.log" in log_names, "wdt.log or softap.log missing from _log_view._list_logs")
    _lv = None
    sys.modules.pop("ui._log_view", None)
    gc.collect(); gc.collect()

    from boards import get_board
    from core.config import ConfigManager
    from core.theme import Theme, ThemeManager
    from ui.fonts import get_font, FONT_BYTES
    from ui.engine import UIEngine
    from ui.desktop import DesktopHome, show_help_dialog, load_notes, save_notes, append_note, NOTES_MAX_BYTES

    board = get_board()
    board.ensure_serial_repl()

    # Verify all 3 built-in 6x8 fonts are exact 570 B & missing .bin falls back safely
    for fname in ("default", "bold", "retro"):
        mv, rname = get_font(fname, fonts_dir=root.rstrip("/") + "/fonts")
        _assert(rname == fname and len(mv) == FONT_BYTES, "Font '{}' invalid size {}".format(fname, len(mv)))
    mv_fb, r_fb = get_font("nonexistent_custom_font", fonts_dir=root.rstrip("/") + "/fonts")
    _assert(r_fb == "default" and len(mv_fb) == FONT_BYTES, "Missing font did not fall back to default")

    # 2. Quick Notes streaming R/W roundtrip + <= 1 KB cap enforcement
    tmp_notes = root.rstrip("/") + "/logs/_gate11_notes.txt"
    tmp_cfg = root.rstrip("/") + "/logs/_gate11_cfg.json"
    delta = 0
    try:
        _assert(save_notes(["Alpha note", "Beta note"], path=tmp_notes), "save_notes failed")
        _assert(append_note("Gamma note", path=tmp_notes), "append_note failed")
        got = load_notes(path=tmp_notes)
        _assert(got == ["Alpha note", "Beta note", "Gamma note"], "notes roundtrip mismatch: " + repr(got))

        # Enforce <= 1024 B streaming cap
        big = ["Note line {:02d} {}".format(i, "X" * 60) for i in range(25)]
        _assert(save_notes(big, path=tmp_notes), "save_notes cap failed")
        st = os.stat(tmp_notes)
        _assert(st[6] <= NOTES_MAX_BYTES, "notes.txt exceeded 1024B cap: {}B".format(st[6]))
        capped = load_notes(path=tmp_notes)
        _assert(len(capped) >= 5 and "Note line 24" in capped[-1], "newest note lost under cap")

        # 3. DesktopHome GUI + TUI, L/R Quick-Strip partial redraw, [F1] Help & Theme Schema v2 (< 2048 B delta)
        def _render_once():
            cfg = ConfigManager(config_path=tmp_cfg)
            tm = ThemeManager(themes_dir=root.rstrip("/") + "/themes", config=cfg, board=board)
            ui = UIEngine(board=board, theme_manager=tm, config=cfg)
            dh = DesktopHome(0, 22, 320, 252, notes_path=tmp_notes)
            ui.add_widget(dh)
            ui.set_focus(dh)

            # Render both WEB ON and WEB OFF telemetry states in GUI & TUI
            dh.sync_telemetry(board, ui_mode="GUI", drawer_layout="GRID", stabilized=True, web_active=True)
            ui.set_mode("gui", persist=False)
            ui.render(force=True)

            # Verify idle sync_telemetry() uses partial telemetry redraw (never clears Quick Notes / Quick Strip)
            dh.sync_telemetry(board, ui_mode="GUI", drawer_layout="GRID", stabilized=True, web_active=True)
            ui.render(force=False)
            _assert(not ui.last_render_full and dh.last_partial_telem and not dh.last_partial_strip, "Telemetry tick did not partial-redraw")

            # Exercise LEFT/RIGHT quick-strip cycling (0 <-> 5 wrap-around) + partial strip redraw
            _assert(dh.strip_sel is None, "Initial strip_sel must be None")
            _assert(ui.handle_key("RIGHT", allow_hotkeys=False) == "handled" and dh.strip_sel == 0, "RIGHT->0 failed")
            ui.render(force=False)
            _assert(not ui.last_render_full and dh.last_partial_strip, "Quick-strip RIGHT did not partial-redraw")
            _assert(dh.get_selected_action() == "cat:toolkit", "Pill 0 action mismatch")
            _assert(ui.handle_key("LEFT", allow_hotkeys=False) == "handled" and dh.strip_sel == 5, "LEFT wrap 0->5 failed")
            ui.render(force=False)
            _assert(not ui.last_render_full and dh.get_selected_action() == "cat:set_conn", "Pill 5 wrap mismatch")
            _assert(ui.handle_key("RIGHT", allow_hotkeys=False) == "handled" and dh.strip_sel == 0, "RIGHT wrap 5->0 failed")
            _assert(ui.handle_key("DOWN", allow_hotkeys=False) == "handled" and dh.strip_sel is None, "DOWN unselect failed")
            ui.render(force=False)

            # Exercise [F1] Help dialog open + dismiss via queued F1 key
            board.clear_input()
            board.push_event({"type": "key", "key": "F1", "modifiers": 0})
            _assert(show_help_dialog(board, ui), "show_help_dialog failed")
            ui.render(force=False)

            # Exercise Theme Schema v2 (Obsidian Amber bold font + custom retro/rounded/banner theme)
            tm.apply("obsidian_amber", persist=False)
            ui.render(force=False)
            custom_v2 = Theme({
                "id": "retro_test",
                "name": "Retro Test",
                "version": 2,
                "font": "retro",
                "uppercase_headers": True,
                "colors": {"bg": "#090A0D", "surface": "#111318", "text": "#F4F5F7", "accent": "#10B981"},
                "style": {"border_style": "rounded", "bar_style": "striped", "card_header": "tinted", "quick_strip": "tabs"},
                "banner": ["=== PINHOS V2 ===", "RETRO BANNER OK"],
            })
            tm.active = custom_v2
            tm._push_to_board(custom_v2)
            dh.set_strip_sel(2)
            ui.mark_all_dirty(True)
            ui.render(force=True)

            dh.sync_telemetry(board, ui_mode="TUI", drawer_layout="LIST", stabilized=True, web_active=False)
            ui.set_mode("tui", persist=False)
            ui.render(force=True)

            tm.apply("cyber_amber", persist=False)
            ui.deinit()

        _render_once()
        gc.collect(); gc.collect()
        m0 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        _render_once()
        gc.collect(); gc.collect()
        m1 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        delta = max(0, m0 - m1)
        _assert(delta < 2048, "DesktopHome SRAM delta {}B >= 2048B".format(delta))
    finally:
        for p in (tmp_notes, tmp_notes + ".tmp", tmp_cfg):
            try:
                os.remove(p)
            except OSError:
                pass
        board.ensure_serial_repl()

    p51_res = test_softap_and_qr(root=root)
    p52_res = test_ota_and_store(root=root)
    p55_res = test_phase55_polish(root=root)
    return "Home+{}+{}+{} (d={}B)".format(p51_res, p52_res, p55_res, delta)


def test_softap_and_qr(root="/sd/pinhos"):
    """
    Phase 5.1 Self-Test:
    - Zero-dependency QR matrix generation (V1, V2 SoftAP, V3 WebPortal URL+token) + GUI/TUI render
    - Non-blocking STA -> SoftAP fallback state transitions (empty creds & retry exhaustion)
    - CaptiveDNS A-record builder & CaptivePortal <= 1 KB atomic credential/config save
    - MemGuard.reclaim() module unload & < 2 KB SRAM leak verification
    """
    from boards import get_board
    from core.config import ConfigManager
    from core.memutil import reclaim

    board = get_board()
    r = root.rstrip("/")
    tmp_wifi = r + "/logs/_p51_wifi.json"
    tmp_cfg = r + "/logs/_p51_cfg.json"

    class _MockSta:
        def __init__(self, st_code=-2):
            self._act = False
            self._st = st_code
            self.connects = 0

        def active(self, v=None):
            if v is not None:
                self._act = bool(v)
            return self._act

        def isconnected(self):
            return False

        def ifconfig(self):
            return ("0.0.0.0", "0.0.0.0", "0.0.0.0", "0.0.0.0")

        def status(self, *_a):
            return self._st

        def config(self, **_kw):
            return None

        def connect(self, _s, _p):
            self.connects += 1

        def disconnect(self):
            return None

    def _run_once():
        import ui.qr as _qr
        from net.wifi import WifiManager, SOFTAP_QR, SOFTAP_IP
        import web.captive as _cap

        # 1. QR V1, V2 (SoftAP), V3 (WebPortal URL+token)
        v1, s1, m1 = _qr.encode_qr("PINHOS")
        _assert(v1 == 1 and s1 == 21 and len(m1) == 21, "QR V1 size mismatch")
        v2, s2, m2 = _qr.encode_qr(SOFTAP_QR)
        _assert(v2 == 2 and s2 == 25 and len(m2) == 25, "QR V2 SoftAP mismatch")
        v3, s3, m3 = _qr.encode_qr("http://192.168.1.100:8080/?token=0123456789abcdef")
        _assert(v3 == 3 and s3 == 29 and len(m3) == 29, "QR V3 WebPortal mismatch")
        # Verify finder corners, dark module, timing & ASCII TUI output
        _assert(m2[0][0] == 1 and m2[0][s2 - 1] == 1 and m2[s2 - 1][0] == 1, "QR finder corners invalid")
        _assert(m2[s2 - 8][8] == 1, "QR dark module missing")
        asc = _qr.qr_to_ascii(m1, dark="#", light=" ", quiet=1)
        _assert(len(asc) == 23 and "#" in asc[1], "QR ASCII TUI fallback failed")
        sc_gui = _qr.render_qr_on_board(board, m2, title="SOFTAP QR", subtitle=SOFTAP_IP, tui=False)
        _assert(sc_gui >= 2, "QR GUI integer scale invalid")
        _qr.render_qr_on_board(board, m1, title="TUI QR", tui=True)
        m1 = m2 = m3 = asc = None

        # 2. SoftAP fallback state transitions (no creds -> fallback_ap; STA retry fail -> fallback_ap)
        for p in (tmp_wifi, tmp_wifi + ".tmp", tmp_cfg, tmp_cfg + ".tmp"):
            try:
                os.remove(p)
            except OSError:
                pass
        wm = WifiManager(cfg_path=tmp_wifi)
        wm._wlan = _MockSta(st_code=-2)
        ok0, _ = wm.start_bg_connect(fallback_ap=True)
        _assert((not ok0) and wm.state == "fallback_ap", "Empty creds did not transition to fallback_ap")

        _assert(wm.save_network("BadAP", "wrongpass"), "save_network failed")
        ok1, _ = wm.start_bg_connect(fallback_ap=True, max_retries=1)
        _assert(ok1 and wm.bg_active and wm.state == "connecting", "BG STA start failed")
        # Force retry window elapsed -> first retry, then fallback_ap
        wm._bg["last_try"] -= 5000
        st_r, _ = wm.step_bg_connect()
        _assert(st_r == "connecting" and wm._bg["retries"] == 1, "BG STA retry transition failed")
        wm._bg["last_try"] -= 5000
        st_f, _ = wm.step_bg_connect()
        _assert(st_f == "fallback_ap" and (not wm.bg_active) and wm.state == "fallback_ap", "STA exhaustion did not trigger fallback_ap")

        # 3. CaptiveDNS A-record + CaptivePortal <= 1 KB atomic credential & config save
        dns_q = b"\xab\xcd\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01"
        dns_r = _cap.build_dns_reply(dns_q, SOFTAP_IP)
        _assert(dns_r is not None and dns_r[:2] == b"\xab\xcd" and dns_r[-4:] == b"\xc0\xa8\x04\x01", "CaptiveDNS reply invalid")
        parsed = _cap.parse_form_urlencoded("ssid=Field+Net&password=p%40ss%261&country=pt")
        _assert(parsed.get("ssid") == "Field Net" and parsed.get("password") == "p@ss&1", "Form decode failed")

        cfg = ConfigManager(config_path=tmp_cfg)
        cp = _cap.CaptivePortal(wifi_mgr=wm, config=cfg, enable_dns=False)
        ok_sv, _ = cp._save_credentials("FieldNet", "secret123", "PT")
        _assert(ok_sv and cp.pending_sta == ("FieldNet", "secret123"), "CaptivePortal save failed")
        _assert(os.stat(tmp_cfg)[6] <= 1024 and os.stat(tmp_wifi)[6] <= 1024, "Atomic JSON write exceeded 1 KB")
        with open(tmp_wifi, "r") as _wf:
            _wraw = _wf.read()
        _assert("secret123" not in _wraw and "psk_enc" in _wraw, "Wi-Fi PSK stored in cleartext!")
        _assert(cfg.get("wifi_country") == "PT" and wm.get_saved_password("FieldNet") == "secret123", "Saved creds mismatch")

        cp.stop()
        wm.stop_softap()
        cp = wm = cfg = _qr = _cap = None
        reclaim(1)
        _assert("ui.qr" not in sys.modules and "web.captive" not in sys.modules, "Transient modules not unloaded by MemGuard")

    delta = 0
    try:
        _run_once()
        gc.collect(); gc.collect()
        m0 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        _run_once()
        gc.collect(); gc.collect()
        m1 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        delta = max(0, m0 - m1)
        _assert(delta < 2048, "Phase 5.1 QR+SoftAP SRAM leak {}B >= 2048B".format(delta))
    finally:
        for p in (tmp_wifi, tmp_wifi + ".tmp", tmp_cfg, tmp_cfg + ".tmp"):
            try:
                os.remove(p)
            except OSError:
                pass
        reclaim(1)
        gc.collect()

    return "QR+SoftAP(d={}B)".format(delta)


def test_ota_and_store(root="/sd/pinhos"):
    """
    Phase 5.2 + 5.3 Self-Test:
    - TLS headroom benchmark with MemGuard.reclaim() + mock WebPortal pause/resume
    - Semver comparison, <= 1 KB streaming SHA-256 verification, atomic .bak swap & rollback
    - Store installer: valid app passes SandboxRunner strict policy, forbidden-API app rejected,
      Theme Schema v2 JSON & 570 B font validated, and MemGuard.reclaim(1) frees module SRAM.
    """
    from core.memutil import reclaim

    r = root.rstrip("/")
    work = r + "/logs/_p52_work"

    def _rm_tree(base):
        for sub in ("apps", "themes", "fonts", ""):
            d = (base + "/" + sub) if sub else base
            try:
                for fn in os.listdir(d):
                    try:
                        os.remove(d + "/" + fn)
                    except OSError:
                        pass
                if sub:
                    os.rmdir(d)
            except OSError:
                pass
        try:
            os.rmdir(base)
        except OSError:
            pass

    class _MockWeb:
        def __init__(self):
            self.paused = 0
            self.resumed = 0

        def pause(self):
            self.paused += 1
            return True

        def resume(self):
            self.resumed += 1
            return True

    class _MockTlsSock:
        def write(self, _b):
            return len(_b)

        def read(self, _n=64):
            return b"HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n"

        def close(self):
            pass

    def _run_once():
        import core.ota as _ota
        import ui._store as _st

        _rm_tree(work)
        for sub in ("", "/apps", "/themes", "/fonts"):
            try:
                os.mkdir(work + sub)
            except OSError:
                pass

        # 1. TLS headroom benchmark + MemGuard WebPortal pause/resume
        mw = _MockWeb()
        fake_rs = {"web_active": True, "web_server": mw}
        tb = _ota.benchmark_tls_headroom(
            rs=fake_rs,
            socket_factory=lambda _h, _p: (_MockTlsSock(), _MockTlsSock()),
        )
        _assert(tb["ok"] and tb["status"] == 200 and tb["pre_free"] > 0 and tb["post_free"] > 0, "TLS bench failed")
        _assert(mw.paused == 1 and mw.resumed == 1, "MemGuard did not pause/resume WebPortal around TLS")

        # 2. Semver & manifest integrity checks
        _assert(_ota.is_newer_version("1.0.0-alpha.5.2.0", "1.0.0-alpha.5.1.3"), "Semver alpha compare failed")
        _assert(_ota.is_newer_version("1.0.0", "1.0.0-alpha.5.2.0"), "Semver final > alpha failed")
        _assert(not _ota.is_newer_version("1.0.0-alpha.5.1.0", "1.0.0-alpha.5.1.3"), "Anti-downgrade failed")
        ok_m, _ = _ota.verify_manifest_integrity({"version": "1.0.0-alpha.5.2.0", "files": []}, current_version="1.0.0-alpha.5.1.3")
        _assert(ok_m, "Valid manifest rejected")

        # 3. Atomic SHA-256 swap + automatic .bak rollback on mid-swap failure
        orig_a = work + "/a.txt"
        orig_v = work + "/version.json"
        with open(orig_a, "w") as f:
            f.write("OLD_A")
        with open(orig_v, "w") as f:
            f.write('{"version":"1.0.0-alpha.5.1.3"}')

        tmp_a = work + "/a.txt.tmp"
        tmp_v = work + "/version.json.tmp"
        with open(tmp_a, "w") as f:
            f.write("NEW_A")
        with open(tmp_v, "w") as f:
            f.write('{"version":"1.0.0-alpha.5.2.0"}')
        sha_a = _ota.sha256_file(tmp_a)
        sha_v = _ota.sha256_file(tmp_v)

        # Bad SHA-256 must abort BEFORE touching live files
        ok_bad, _ = _ota.apply_atomic_swap([("a.txt", tmp_a, "0" * 64)], root=work)
        _assert(not ok_bad, "Bad SHA-256 should fail")
        with open(orig_a, "r") as f:
            _assert(f.read() == "OLD_A", "Live file modified on bad SHA-256")

        # Simulated fault at idx=1 (version.json) must roll back a.txt from .bak!
        ok_rb, _ = _ota.apply_atomic_swap([("a.txt", tmp_a, sha_a), ("version.json", tmp_v, sha_v)], root=work, fail_at_idx=1)
        _assert(not ok_rb, "Simulated swap fault should fail")
        with open(orig_a, "r") as f:
            _assert(f.read() == "OLD_A", "Atomic rollback did not restore a.txt from .bak")
        with open(orig_v, "r") as f:
            _assert("5.1.3" in f.read(), "version.json changed during rolled-back swap")

        # Clean swap must succeed & remove .bak files
        with open(tmp_a, "w") as f:
            f.write("NEW_A")
        with open(tmp_v, "w") as f:
            f.write('{"version":"1.0.0-alpha.5.2.0"}')
        ok_sw, _ = _ota.apply_atomic_swap([("a.txt", tmp_a, sha_a), ("version.json", tmp_v, sha_v)], root=work)
        _assert(ok_sw, "Clean atomic swap failed")
        with open(orig_a, "r") as f:
            _assert(f.read() == "NEW_A", "Swapped a.txt mismatch")

        # 4. Store installer: valid app, forbidden-API app, Theme Schema v2, and 570 B font
        src_good_app = work + "/good_app.src"
        with open(src_good_app, "w") as f:
            f.write('APP_META = {"id":"good","name":"Good","version":"1.0.0","category":"System","entry":"main","min_sram":16384,"ui_modes":["gui","tui"]}\ndef main(ctx):\n return {"ok":True}\n')
        ok_ga, _mga = _st.install_store_item(
            {"type": "app", "filename": "good_app.py", "sha256": _ota.sha256_file(src_good_app)},
            root=work, local_src=src_good_app,
        )
        _assert(ok_ga, "Store valid app install failed: " + str(_mga))

        src_bad_app = work + "/bad_app.src"
        with open(src_bad_app, "w") as f:
            f.write('APP_META = {"id":"bad","name":"Bad","version":"1.0.0","entry":"main","min_sram":16384}\nimport machine\ndef main(ctx):\n p = machine.Pin(1)\n')
        ok_ba, _ = _st.install_store_item(
            {"type": "app", "filename": "bad_app.py"},
            root=work, local_src=src_bad_app,
        )
        _assert(not ok_ba, "Store failed to reject forbidden-API app")

        src_thm = work + "/v2_thm.src"
        with open(src_thm, "w") as f:
            f.write('{"id":"store_v2","name":"Store V2","version":2,"font":"default","colors":{"bg":"#0A0A0C","surface":"#141619","border":"#4D3500","text":"#FFB000","text_muted":"#996A00","accent":"#FFB000","accent_fg":"#0A0A0C","ok":"#39FF14","warn":"#FF9500","err":"#FF2A55"}}')
        ok_th, _ = _st.install_store_item({"type": "theme", "filename": "store_v2.json"}, root=work, local_src=src_thm)
        _assert(ok_th, "Store Theme Schema v2 install failed")

        src_fnt = work + "/good_fnt.src"
        with open(src_fnt, "wb") as f:
            f.write(b"\x00" * 570)
        ok_fn, _ = _st.install_store_item({"type": "font", "filename": "test_6x8.bin"}, root=work, local_src=src_fnt)
        _assert(ok_fn, "Store 570B font install failed")

        src_bfnt = work + "/bad_fnt.src"
        with open(src_bfnt, "wb") as f:
            f.write(b"\x00" * 128)
        ok_bf, _ = _st.install_store_item({"type": "font", "filename": "bad_6x8.bin"}, root=work, local_src=src_bfnt)
        _assert(not ok_bf, "Store accepted invalid font size")

        _ota = _st = None
        reclaim(1)
        _assert("core.ota" not in sys.modules and "ui._store" not in sys.modules, "OTA/Store modules not unloaded by MemGuard")
        _rm_tree(work)

    delta = 0
    try:
        _run_once()
        gc.collect(); gc.collect()
        m0 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        _run_once()
        gc.collect(); gc.collect()
        m1 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        delta = max(0, m0 - m1)
        _assert(delta < 2048, "Phase 5.2/5.3 OTA+Store SRAM leak {}B >= 2048B".format(delta))
    finally:
        _rm_tree(work)
        reclaim(1)
        gc.collect()

    return "OTA+Store(d={}B)".format(delta)


def test_phase55_polish(root="/sd/pinhos"):
    """
    Phase 5.5 Self-Test (#89, #91, #94, #95, #98):
    - Auto-dim to 10% after idle timeout + any-key wake & swallow (#98)
    - Left/Right arrow clamped menu value adjustment (#91)
    - Configurable GitHub repo URL normalization & config override (#94)
    - min_os / sdk_version SandboxRunner gate & quick_calc showcase app (#95)
    - config.json <= 1024 B atomic budget
    """
    from boards.base import BoardBase
    from core.config import ConfigManager
    from core.memutil import reclaim

    r = root.rstrip("/")
    tmp_cfg = r + "/logs/_p55_cfg.json"
    tmp_app = r + "/logs/_p55_future_app.py"

    class _DummyBoard(BoardBase):
        def __init__(self):
            super().__init__()
            self._bl = 80
            self._kbl = 60

        def get_backlight(self):
            return self._bl

        def set_backlight(self, pct):
            self._bl = int(pct)

        def get_kb_backlight(self):
            return self._kbl

        def set_kb_backlight(self, pct):
            self._kbl = int(pct)

        def poll_input(self):
            return []

    try:
        # 1. Auto-dim to 10% & wake-swallow (#98)
        db = _DummyBoard()
        db.set_idle_dim_timeout(60)
        _assert(db.get_backlight() == 80 and not db._dimmed, "Initial backlight mismatch")
        _assert(db.check_idle_dim(now_ms=db._last_activity_ms + 61000), "Auto-dim did not trigger")
        _assert(db._dimmed and db.get_backlight() == 10, "Backlight did not dim to 10%")
        # Push a key: first read_key() MUST wake, restore 80%, and swallow the key (return None)
        db.push_event({"type": "key", "key": "ENTER", "modifiers": 0})
        _assert(db.read_key() is None, "Wake keypress was not swallowed")
        _assert((not db._dimmed) and db.get_backlight() == 80, "Backlight did not restore to 80%")
        # Next key passes through normally
        db.push_event({"type": "key", "key": "UP", "modifiers": 0})
        _assert(db.read_key() == "UP", "Post-wake key failed")

        # 2. Left/Right clamped menu adjustment (#91) + config.json <= 1 KB
        try:
            os.remove(tmp_cfg)
        except OSError:
            pass
        cfg = ConfigManager(config_path=tmp_cfg)
        _assert(os.stat(tmp_cfg)[6] <= 1024, "config.json exceeded 1024 B")
        import ui.menu as _um
        res_r = _um.step_menu_option("set:lcd_bl", 1, db, None, cfg=cfg, wrap=False)
        _assert(res_r and db.get_backlight() == 90, "RIGHT lcd_bl failed")
        res_l = _um.step_menu_option("set:lcd_bl", -1, db, None, cfg=cfg, wrap=False)
        _assert(res_l and db.get_backlight() == 80, "LEFT lcd_bl failed")
        # Clamp at 0 on LEFT for idle_dim
        cfg.set("idle_dim_s", 0, save_now=False)
        _um.step_menu_option("set:idle_dim", -1, db, None, cfg=cfg, wrap=False)
        _assert(cfg.get("idle_dim_s") == 0, "LEFT did not clamp idle_dim_s at 0")
        _um.step_menu_option("set:idle_dim", 1, db, None, cfg=cfg, wrap=False)
        _assert(cfg.get("idle_dim_s") == 30, "RIGHT did not step idle_dim_s to 30")
        _assert(_um.step_menu_option("cat:set_conn", 1, db, None, cfg=cfg) is None, "Submenu row should no-op on L/R")
        _um = None

        # 3. Configurable GitHub repo URL (#94)
        import core.ota as _ota
        _assert(_ota.normalize_repo_spec("https://github.com/myfork/PinhOS.git") == "myfork/PinhOS", "Repo URL normalize failed")
        cfg.set("ota_repo", "myfork/PinhOS", save_now=True)
        rp, br = _ota.get_ota_repo(config=cfg)
        _assert(rp == "myfork/PinhOS" and br == "main", "Custom ota_repo override failed")
        _ota = None

        # 4. min_os / sdk_version SandboxRunner gate (#95)
        from core.sandbox import inspect_app, SandboxPolicyError
        with open(tmp_app, "w") as f:
            f.write('APP_META = {"id":"fut","name":"Fut","version":"1.0.0","category":"System","entry":"main","min_sram":16384,"min_os":"9.9.9","ui_modes":["gui"]}\ndef main(ctx): pass\n')
        got_err = False
        try:
            inspect_app(tmp_app, strict=True)
        except SandboxPolicyError:
            got_err = True
        _assert(got_err, "min_os 9.9.9 was not rejected by SandboxRunner")

        with open(tmp_app, "w") as f:
            f.write('APP_META = {"id":"fut","name":"Fut","version":"1.0.0","category":"System","entry":"main","min_sram":16384,"sdk_version":9,"ui_modes":["gui"]}\ndef main(ctx): pass\n')
        got_err2 = False
        try:
            inspect_app(tmp_app, strict=True)
        except SandboxPolicyError:
            got_err2 = True
        _assert(got_err2, "sdk_version 9 was not rejected by SandboxRunner")
    finally:
        for p in (tmp_cfg, tmp_cfg + ".tmp", tmp_app):
            try:
                os.remove(p)
            except OSError:
                pass
        reclaim(1)
        gc.collect()

    return "P5.5(Dim+LR+Repo+SDK)"
