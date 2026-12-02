# PinhOS Frozen Blank-SD First-Time Network Installer (firmware/frozen/pinhos_installer.py)
# Refs #96: Zero-PC first-time installation from a fresh RP2350 UF2 + blank FAT32 microSD.
# Reuses frozen core OS modules (boards, core.config, core.ota, net.wifi, web.captive, ui.qr)
# directly from XIP Flash so SRAM usage stays minimal.

import gc
import json
import os
import sys
import time

DEFAULT_REPO = "bpinh0/PinhOS"
DEFAULT_BRANCH = "main"

# SD-resident files required on a Blank-SD install (core OS packages are frozen in XIP Flash)
BOOTSTRAP_FILES = (
    "LICENSE",
    "NOTICE",
    "store_index.json",
    "web/static/index.html",
    "web/static/style.css",
    "web/static/app.js",
    "themes/cyber_amber.json",
    "themes/obsidian_amber.json",
    "themes/phosphor_green.json",
    "themes/arctic_daylight.json",
    "themes/synthwave_pulse.json",
    "tools/shell.py",
    "tools/_shell_cmds.py",
    "tools/editor.py",
    "tools/files.py",
    "tools/net_tools.py",
    "tools/uart_term.py",
    "tools/sysmon.py",
    "apps/hello_world.py",
    "apps/matrix_deck.py",
    "apps/wifi_spectrum.py",
    "apps/audio_player.py",
    "apps/quick_calc.py",
)

# Minimal SD entry shim (imports frozen _pinhos_main from XIP Flash)
SD_MAIN_SHIM = (
    "# PinhOS SD Entry Shim (frozen _pinhos_main in XIP Flash)\n"
    "import sys\n"
    "if '/sd/pinhos' not in sys.path:\n"
    "    sys.path.insert(0, '/sd/pinhos')\n"
    "from _pinhos_main import *\n"
    "if __name__ == '__main__':\n"
    "    start(wait_for_stability=True, interactive=True)\n"
)


def _sleep_ms(ms):
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(int(ms))
    else:
        time.sleep(ms / 1000.0)


def _ensure_parent_dirs(path):
    parts = path.strip("/").split("/")[:-1]
    cur = ""
    for p in parts:
        cur += "/" + p
        try:
            os.mkdir(cur)
        except OSError:
            pass


def _draw_screen(board, title, lines, pct=None, qr_data=None, footer="[ESC] Exit to REPL"):
    """Render clean installer UI on both 320x320 (PicoCalc) and 240x135 (Cardputer-Adv)."""
    try:
        w = int(getattr(board, "display_width", 320))
        h = int(getattr(board, "display_height", 320))
        compact = (w < 280) or (h < 200)
        hdr_h = 14 if compact else 22
        ftr_h = 14 if compact else 26
        line_h = 10 if compact else 14
        char_w = 8 if compact else 6
        max_ch = max(10, (w - 8) // char_w)

        board.fill(0)
        board.fill_rect(0, 0, w, hdr_h, 15)
        board.text(str(title)[:max_ch], 4 if compact else 10, max(2, (hdr_h - 8) // 2), 0)

        y = hdr_h + (4 if compact else 8)
        text_x = 4 if compact else 10
        text_ch = max_ch

        if qr_data:
            try:
                from ui.qr import encode_qr
                _ver, size, mat = encode_qr(qr_data)
                if mat and size > 0:
                    if compact:
                        avail_h = max(24, h - hdr_h - ftr_h - 6)
                        scale = max(1, min(3, avail_h // (size + 2)))
                        qz = scale
                        box = size * scale + 2 * qz
                        ox = 4
                        oy = hdr_h + max(2, (h - hdr_h - ftr_h - box) // 2)
                        text_x = ox + box + 4
                        text_ch = max(6, (w - text_x - 2) // char_w)
                    else:
                        scale = max(2, min(4, 148 // (size + 4)))
                        qz = 2 * scale
                        box = size * scale + 2 * qz
                        ox = (w - box) // 2
                        oy = 28
                        y = oy + box + 8
                    board.fill_rect(ox, oy, box, box, 15)
                    for r in range(size):
                        row = mat[r]
                        ry = oy + qz + r * scale
                        for c in range(size):
                            if row[c]:
                                board.fill_rect(ox + qz + c * scale, ry, scale, scale, 0)
            except Exception as e:
                board.text(("QR err: " + str(e))[:max_ch], text_x, y, 7)
                y += line_h

        lim_y = h - ftr_h - (20 if (pct is not None and compact) else (52 if pct is not None else 4))
        for raw_ln in (lines or ()):
            s = str(raw_ln)
            if not s:
                y += line_h // 2
                continue
            # Wrap long lines cleanly inside text_ch (especially on 240x135)
            pos = 0
            while pos < len(s):
                if y + 8 > lim_y:
                    break
                board.text(s[pos:pos + text_ch], text_x, y, 15)
                y += line_h
                pos += text_ch
            if y + 8 > lim_y:
                break

        if pct is not None:
            p = max(0, min(100, int(pct)))
            bar_y = h - ftr_h - (16 if compact else 46)
            bar_x = 6 if compact else 14
            bar_w = w - bar_x * 2
            bar_h = 10 if compact else 14
            board.rect(bar_x, bar_y, bar_w, bar_h, 15)
            fw = (p * (bar_w - 4)) // 100
            if fw > 0:
                board.fill_rect(bar_x + 2, bar_y + 2, fw, bar_h - 4, 15)
            if not compact:
                ptxt = "{}%".format(p)
                board.text(ptxt, (w - len(ptxt) * 8) // 2, bar_y + 18, 15)

        board.fill_rect(0, h - ftr_h, w, ftr_h, 8)
        board.text(str(footer)[:max_ch], 4 if compact else 10, h - ftr_h + max(2, (ftr_h - 8) // 2), 15)
        board.show()
    except Exception as e:
        print("[INSTALLER_DRAW_ERR]", repr(e))


def _connect_wifi_or_softap(board, root="/sd/pinhos"):
    """
    Attempt saved Wi-Fi STA connect; if none or unreachable, start PinhOS-Setup
    SoftAP Captive Portal with on-screen Wi-Fi QR code until credentials arrive.
    Returns (ok_bool, ip_or_err).
    """
    from net.wifi import get_wifi_manager
    from core.config import ConfigManager

    wm = get_wifi_manager()
    cfg = ConfigManager(config_path=root.rstrip("/") + "/config.json")
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)

    # 1. Try existing saved credentials first (if any)
    saved = wm.load_networks() if hasattr(wm, "load_networks") else []
    if saved:
        _draw_screen(board, "PinhOS NETWORK INSTALLER", [
            "Saved Wi-Fi found.",
            "Connecting to saved network...",
            "",
            "Press [ESC] to cancel.",
        ], pct=10)
        try:
            ok, msg = wm.connect_saved(timeout_s=12)
            if ok:
                st = wm.status()
                return True, str(st.get("ip", "OK"))
        except Exception:
            pass

    # 2. Bring up PinhOS-Setup SoftAP Captive Portal + QR code
    _draw_screen(board, "PinhOS FIRST-TIME SETUP", [
        "Starting PinhOS-Setup Wi-Fi...",
    ], pct=5)

    ok_ap, ap_msg = wm.start_softap(prescan=True)
    if not ok_ap:
        return False, "SoftAP err: " + str(ap_msg)

    from web.captive import CaptivePortal
    cp = CaptivePortal(wifi_mgr=wm, config=cfg, logger=None)
    if not cp.start():
        wm.stop_softap()
        return False, "CaptivePortal start failed"

    qr_payload = "WIFI:S:PinhOS-Setup;T:nopass;;"
    _draw_screen(
        board,
        "PinhOS FIRST-TIME SETUP",
        [
            "1. Scan QR -> Join PinhOS-Setup",
            "2. Open http://192.168.4.1",
            "3. Enter Wi-Fi SSID & Password",
            "Waiting for phone setup...",
        ],
        qr_data=qr_payload,
        footer="[ESC] Abort to COM4 REPL",
    )

    creds = None
    try:
        while True:
            cp.step()
            pending = getattr(cp, "pending_sta", None)
            if pending:
                creds = pending
                break
            k = poll_fn() if poll_fn else None
            if k:
                ku = str(k).upper()
                if ku in ("ESC", "Q", "CTRL_C"):
                    return False, "Cancelled by user"
            _sleep_ms(20)
    finally:
        try:
            cp.stop()
        except Exception:
            pass
        try:
            wm.stop_softap()
        except Exception:
            pass
        gc.collect()

    ssid = creds[0] if isinstance(creds, (tuple, list)) and len(creds) >= 1 else ""
    pwd = creds[1] if isinstance(creds, (tuple, list)) and len(creds) >= 2 else ""
    _draw_screen(board, "PinhOS NETWORK INSTALLER", [
        "Wi-Fi credentials received!",
        "SSID: " + str(ssid)[:28],
        "Connecting to Wi-Fi...",
    ], pct=15)

    ok_sta, sta_msg = wm.connect(ssid, pwd, timeout_s=18, save=True)
    if not ok_sta:
        return False, "Wi-Fi failed: " + str(sta_msg)
    st = wm.status()
    return True, str(st.get("ip", "Connected"))


def bootstrap_sd_from_github(board=None, root="/sd/pinhos", repo=DEFAULT_REPO, branch=DEFAULT_BRANCH, fetcher=None):
    """
    Download PinhOS SD-resident assets (themes, tools, apps, web/static, main.py,
    version.json) from GitHub in <= 1 KB streamed chunks into /sd/pinhos/.
    `fetcher(url, dst_path)` can be injected for offline unit testing.
    Returns (ok_bool, summary_msg).
    """
    from core.config import ensure_canonical_dirs

    root = root.rstrip("/")
    res_dirs = ensure_canonical_dirs(root=root)
    if not res_dirs.get("ok"):
        return False, "Failed to create /sd/pinhos dirs"

    if fetcher is None:
        from core.ota import stream_https_to_file
        def _dl(url, dst):
            try:
                stream_https_to_file(url, dst)
                return True, ""
            except Exception as e:
                return False, str(e)[:48]
        fetcher = _dl

    base_url = "https://raw.githubusercontent.com/{}/{}/".format(repo.strip("/"), branch.strip("/"))
    total = len(BOOTSTRAP_FILES) + 2  # + main.py shim + version.json (last)
    done = 0

    for rel in BOOTSTRAP_FILES:
        done += 1
        pct = 20 + ((done * 70) // total)
        if board is not None:
            _draw_screen(board, "DOWNLOADING PinhOS OS", [
                "Repo: " + repo[:30],
                "File [{}/{}]:".format(done, total),
                " " + rel[:36],
            ], pct=pct, footer="Streaming <=1KB chunks to SD...")
        dst = root + "/" + rel
        tmp = dst + ".tmp"
        _ensure_parent_dirs(dst)
        gc.collect()
        ok, err = fetcher(base_url + rel, tmp)
        if not ok:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False, "DL fail {}: {}".format(rel, err)
        try:
            try:
                os.remove(dst)
            except OSError:
                pass
            os.rename(tmp, dst)
        except Exception as e:
            return False, "Save fail {}: {}".format(rel, e)

    # Write minimal SD entry shim (/sd/pinhos/main.py -> frozen _pinhos_main)
    done += 1
    main_dst = root + "/main.py"
    with open(main_dst, "w") as f:
        f.write(SD_MAIN_SHIM)

    # Commit version.json LAST so partial installs are never treated as complete
    done += 1
    if board is not None:
        _draw_screen(board, "FINALIZING INSTALL", [
            "Downloading version.json...",
        ], pct=95, footer="Almost done...")
    ver_dst = root + "/version.json"
    ver_tmp = ver_dst + ".tmp"
    ok_v, err_v = fetcher(base_url + "version.json", ver_tmp)
    if not ok_v:
        try:
            os.remove(ver_tmp)
        except OSError:
            pass
        return False, "DL fail version.json: " + str(err_v)
    try:
        try:
            os.remove(ver_dst)
        except OSError:
            pass
        os.rename(ver_tmp, ver_dst)
    except Exception as e:
        return False, "Save fail version.json: " + str(e)

    return True, "Installed {} files to {}".format(total, root)


def run_network_installer(root="/sd/pinhos", repo=DEFAULT_REPO, branch=DEFAULT_BRANCH, board=None):
    """Full interactive Blank-SD First-Time Network Installer flow (#96)."""
    gc.collect()
    if board is None:
        from boards import get_board
        board = get_board()
    if hasattr(board, "ensure_serial_repl"):
        board.ensure_serial_repl()

    _draw_screen(board, "PinhOS BLANK-SD INSTALLER", [
        "No OS installation found on /sd.",
        "Starting First-Time Network Setup",
        "to download PinhOS from GitHub.",
        "",
        "Repo: " + repo,
    ], pct=0, footer="[ESC] Exit to COM4 REPL")
    _sleep_ms(1200)

    ok_w, w_info = _connect_wifi_or_softap(board, root=root)
    if not ok_w:
        _draw_screen(board, "INSTALLER ABORTED", [
            str(w_info)[:36],
            "",
            "COM4 Serial REPL is active.",
        ], footer="Reboot or run picocalc.ps1")
        return False, w_info

    _draw_screen(board, "WI-FI CONNECTED", [
        "IP: " + str(w_info)[:32],
        "Starting GitHub OS download...",
    ], pct=20, footer="Do not power off...")
    _sleep_ms(500)

    ok_dl, dl_msg = bootstrap_sd_from_github(board=board, root=root, repo=repo, branch=branch)
    if not ok_dl:
        _draw_screen(board, "INSTALL FAILED", [
            str(dl_msg)[:36],
            "",
            "Press [R] to retry or [ESC] REPL.",
        ], footer="[R] Retry   [ESC] COM4 REPL")
        poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)
        while True:
            k = poll_fn() if poll_fn else None
            if k:
                ku = str(k).upper()
                if ku == "R":
                    return run_network_installer(root=root, repo=repo, branch=branch)
                if ku in ("ESC", "Q", "CTRL_C"):
                    return False, dl_msg
            _sleep_ms(30)

    _draw_screen(board, "PinhOS INSTALL COMPLETE!", [
        str(dl_msg)[:36],
        "",
        "Booting PinhOS now...",
    ], pct=100, footer="Starting Desktop Home...")
    _sleep_ms(1200)
    return True, dl_msg
