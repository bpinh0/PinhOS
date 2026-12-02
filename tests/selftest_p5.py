# PinhOS Phase 5.1+5.2+5.3+5.5 — On-Demand Self-Test Module (tests/selftest_p5.py)
# Loaded transiently AFTER Gate 11 purges ui.* to keep RP2350 peak SRAM minimal.

import gc
import os
import sys


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _sweep_mods(keep=("tests.selftest_p5",)):
    for k in list(sys.modules):
        if k in keep:
            continue
        if k in ("ui", "core", "tools", "net", "web", "main", "_pinhos_main") or k.startswith(("ui.", "core.", "tools.", "net.", "web.")):
            sys.modules.pop(k, None)
            dot = k.rfind(".")
            if dot > 0:
                p = sys.modules.get(k[:dot])
                if p is not None:
                    try:
                        delattr(p, k[dot + 1:])
                    except Exception:
                        pass
    gc.collect(); gc.collect()


def test_softap_and_qr(root="/sd/pinhos"):
    """Phase 5.1: QR V1-V3 + SoftAP fallback + CaptiveDNS + <=1KB encrypted PSK + MemGuard."""
    _sweep_mods()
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

        v1, s1, m1 = _qr.encode_qr("PINHOS")
        _assert(v1 == 1 and s1 == 21 and len(m1) == 21, "QR V1 size mismatch")
        v2, s2, m2 = _qr.encode_qr(SOFTAP_QR)
        _assert(v2 == 2 and s2 == 25 and len(m2) == 25, "QR V2 SoftAP mismatch")
        v3, s3, m3 = _qr.encode_qr("http://192.168.1.100:8080/?token=0123456789abcdef")
        _assert(v3 == 3 and s3 == 29 and len(m3) == 29, "QR V3 WebPortal mismatch")
        _assert(m2[0][0] == 1 and m2[0][s2 - 1] == 1 and m2[s2 - 1][0] == 1, "QR finder corners invalid")
        _assert(m2[s2 - 8][8] == 1, "QR dark module missing")
        asc = _qr.qr_to_ascii(m1, dark="#", light=" ", quiet=1)
        _assert(len(asc) == 23 and "#" in asc[1], "QR ASCII TUI fallback failed")
        sc_gui = _qr.render_qr_on_board(board, m2, title="SOFTAP QR", subtitle=SOFTAP_IP, tui=False)
        _assert(sc_gui >= 2, "QR GUI integer scale invalid")
        _qr.render_qr_on_board(board, m1, title="TUI QR", tui=True)
        m1 = m2 = m3 = asc = None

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
        wm._bg["last_try"] -= 5000
        st_r, _ = wm.step_bg_connect()
        _assert(st_r == "connecting" and wm._bg["retries"] == 1, "BG STA retry transition failed")
        wm._bg["last_try"] -= 5000
        st_f, _ = wm.step_bg_connect()
        _assert(st_f == "fallback_ap" and (not wm.bg_active) and wm.state == "fallback_ap", "STA exhaustion did not trigger fallback_ap")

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
        _assert("ui.qr" not in sys.modules and "web.captive" not in sys.modules, "Transient modules not unloaded")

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
        _sweep_mods()

    return "QR+SoftAP(d={}B)".format(delta)


def test_ota_and_store(root="/sd/pinhos"):
    """Phase 5.2+5.3: TLS bench + SHA-256 atomic .bak rollback + Store policy validation."""
    _sweep_mods()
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

        mw = _MockWeb()
        fake_rs = {"web_active": True, "web_server": mw}
        tb = _ota.benchmark_tls_headroom(
            rs=fake_rs,
            socket_factory=lambda _h, _p: (_MockTlsSock(), _MockTlsSock()),
        )
        _assert(tb["ok"] and tb["status"] == 200 and tb["pre_free"] > 0 and tb["post_free"] > 0, "TLS bench failed")
        _assert(mw.paused == 1 and mw.resumed == 1, "MemGuard did not pause/resume WebPortal around TLS")

        _assert(_ota.is_newer_version("1.0.0-alpha.5.2.0", "1.0.0-alpha.5.1.3"), "Semver alpha compare failed")
        _assert(_ota.is_newer_version("1.0.0", "1.0.0-alpha.5.2.0"), "Semver final > alpha failed")
        _assert(not _ota.is_newer_version("1.0.0-alpha.5.1.0", "1.0.0-alpha.5.1.3"), "Anti-downgrade failed")
        ok_m, _ = _ota.verify_manifest_integrity({"version": "1.0.0-alpha.5.2.0", "files": []}, current_version="1.0.0-alpha.5.1.3")
        _assert(ok_m, "Valid manifest rejected")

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

        ok_bad, _ = _ota.apply_atomic_swap([("a.txt", tmp_a, "0" * 64)], root=work)
        _assert(not ok_bad, "Bad SHA-256 should fail")
        with open(orig_a, "r") as f:
            _assert(f.read() == "OLD_A", "Live file modified on bad SHA-256")

        ok_rb, _ = _ota.apply_atomic_swap([("a.txt", tmp_a, sha_a), ("version.json", tmp_v, sha_v)], root=work, fail_at_idx=1)
        _assert(not ok_rb, "Simulated swap fault should fail")
        with open(orig_a, "r") as f:
            _assert(f.read() == "OLD_A", "Atomic rollback did not restore a.txt from .bak")
        with open(orig_v, "r") as f:
            _assert("5.1.3" in f.read(), "version.json changed during rolled-back swap")

        with open(tmp_a, "w") as f:
            f.write("NEW_A")
        with open(tmp_v, "w") as f:
            f.write('{"version":"1.0.0-alpha.5.2.0"}')
        ok_sw, _ = _ota.apply_atomic_swap([("a.txt", tmp_a, sha_a), ("version.json", tmp_v, sha_v)], root=work)
        _assert(ok_sw, "Clean atomic swap failed")
        with open(orig_a, "r") as f:
            _assert(f.read() == "NEW_A", "Swapped a.txt mismatch")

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
        _assert("core.ota" not in sys.modules and "ui._store" not in sys.modules, "OTA/Store modules not unloaded")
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
        _sweep_mods()

    return "OTA+Store(d={}B)".format(delta)


def test_phase55_polish(root="/sd/pinhos"):
    """Phase 5.5 (#89, #91, #94, #95, #98): Auto-dim, L/R menu adjust, custom repo & SDK gate."""
    _sweep_mods()
    from boards.base import BoardBase
    from core.config import ConfigManager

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
        db = _DummyBoard()
        db.set_idle_dim_timeout(60)
        _assert(db.get_backlight() == 80 and not db._dimmed, "Initial backlight mismatch")
        _assert(db.check_idle_dim(now_ms=db._last_activity_ms + 61000), "Auto-dim did not trigger")
        _assert(db._dimmed and db.get_backlight() == 10, "Backlight did not dim to 10%")
        db.push_event({"type": "key", "key": "ENTER", "modifiers": 0})
        _assert(db.read_key() is None, "Wake keypress was not swallowed")
        _assert((not db._dimmed) and db.get_backlight() == 80, "Backlight did not restore to 80%")
        db.push_event({"type": "key", "key": "UP", "modifiers": 0})
        _assert(db.read_key() == "UP", "Post-wake key failed")

        try:
            os.remove(tmp_cfg)
        except OSError:
            pass
        cfg = ConfigManager(config_path=tmp_cfg)
        _assert(os.stat(tmp_cfg)[6] <= 1024, "config.json exceeded 1024 B")

        import ui._menu_adj as _um
        res_r = _um.step_menu_option("set:lcd_bl", 1, db, None, cfg=cfg, wrap=False)
        _assert(res_r and db.get_backlight() == 90, "RIGHT lcd_bl failed")
        res_l = _um.step_menu_option("set:lcd_bl", -1, db, None, cfg=cfg, wrap=False)
        _assert(res_l and db.get_backlight() == 80, "LEFT lcd_bl failed")
        cfg.set("idle_dim_s", 0, save_now=False)
        _um.step_menu_option("set:idle_dim", -1, db, None, cfg=cfg, wrap=False)
        _assert(cfg.get("idle_dim_s") == 0, "LEFT did not clamp idle_dim_s at 0")
        _um.step_menu_option("set:idle_dim", 1, db, None, cfg=cfg, wrap=False)
        _assert(cfg.get("idle_dim_s") == 30, "RIGHT did not step idle_dim_s to 30")
        _assert(_um.step_menu_option("cat:net", 1, db, None, cfg=cfg) is None, "Submenu row should no-op on L/R")
        _assert(_um.step_menu_option("goto:net", 1, db, None, cfg=cfg) is None, "Link row should no-op on L/R")
        _um = None
        sys.modules.pop("ui._menu_adj", None)
        sys.modules.pop("ui", None)
        gc.collect()

        import core.ota as _ota
        _assert(_ota.normalize_repo_spec("https://github.com/myfork/PinhOS.git") == "myfork/PinhOS", "Repo URL normalize failed")
        cfg.set("ota_repo", "myfork/PinhOS", save_now=True)
        rp, br = _ota.get_ota_repo(config=cfg)
        _assert(rp == "myfork/PinhOS" and br == "main", "Custom ota_repo override failed")
        _ota = None
        sys.modules.pop("core.ota", None)
        gc.collect()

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
        _sweep_mods()

    return "P5.5(Dim+LR+Repo+SDK)"


def run_phase5_gates(root="/sd/pinhos"):
    r1 = test_softap_and_qr(root=root)
    r2 = test_ota_and_store(root=root)
    r3 = test_phase55_polish(root=root)
    return "{}+{}+{}".format(r1, r2, r3)
