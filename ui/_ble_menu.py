# PinhOS Phase 6 — Lazy-Loaded Bluetooth 5.2 HID Menu (ui/_ble_menu.py)
# Accessed via NET -> Bluetooth > with F1:Scan F2:Pair F3:Forget F4:Test F5:Back.
# Styled with PinhOS Obsidian Amber semantic tokens; unloaded cleanly on exit via
# core.memutil.unload_module("ui._ble_menu"). Zero hardcoded GPIO pins.

import gc
import sys
import time

from ui.widgets import Dialog, confirm_dialog

_BLE_HINTS = "F1:Scan F2:Pair F3:Forget F4:Test F5:Back"


def _feed_and_wait(ms=25):
    try:
        w = sys.modules.get("__pinhos_wdt__")
        if w is not None:
            w.feed()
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


def _kind_tag(kind):
    k = str(kind or "hid").lower()
    if k == "kb":
        return "KB"
    if k == "mouse":
        return "MS"
    if k == "scan":
        return "SC"
    return "HID"


def _build_device_items(ble, scan_results):
    """Merge connected, bonded, and scanned BLE HID devices into compact ListMenu rows."""
    st = ble.status()
    conn_mac = st.get("mac", "") if st.get("connected") else ""
    bonds = ble.list_bonds()
    bond_macs = {}
    for b in bonds:
        bond_macs[b["mac"]] = b

    items = []
    seen = set()

    # 1. Connected device first
    if conn_mac:
        seen.add(conn_mac)
        nm = st.get("name") or conn_mac[-8:]
        items.append({
            "id": "dev:" + conn_mac,
            "mac": conn_mac,
            "at": getattr(ble, "_conn_at", 0),
            "name": nm,
            "kind": st.get("kind", "hid"),
            "bonded": conn_mac in bond_macs,
            "connected": True,
            "label": "{} [{}]".format(nm[:16], _kind_tag(st.get("kind"))),
            "badge": "CONN",
        })

    # 2. Other bonded devices
    for b in bonds:
        mac = b["mac"]
        if mac in seen:
            continue
        seen.add(mac)
        nm = b.get("name") or mac[-8:]
        items.append({
            "id": "dev:" + mac,
            "mac": mac,
            "at": b.get("at", 0),
            "name": nm,
            "kind": b.get("kind", "hid"),
            "bonded": True,
            "connected": False,
            "label": "{} [{}]".format(nm[:16], _kind_tag(b.get("kind"))),
            "badge": "BOND",
        })

    # 3. Freshly scanned HID devices
    for d in (scan_results or []):
        mac = d.get("mac", "")
        if not mac or mac in seen:
            continue
        seen.add(mac)
        nm = d.get("name") or mac[-8:]
        rssi = int(d.get("rssi", -99))
        items.append({
            "id": "dev:" + mac,
            "mac": mac,
            "at": d.get("at", 0),
            "name": nm,
            "kind": d.get("kind", "hid"),
            "bonded": False,
            "connected": False,
            "label": "{} [{}]".format(nm[:16], _kind_tag(d.get("kind"))),
            "badge": "{}dB".format(rssi),
        })

    if not items:
        items.append({
            "id": "",
            "mac": "",
            "label": "Press F1 to scan BLE HID",
            "badge": st.get("state", "OFF"),
        })
    return items


def _mod_str(mods):
    from boards.base import MOD_SHIFT, MOD_CTRL, MOD_ALT, MOD_META
    parts = []
    if mods & MOD_CTRL:
        parts.append("CTL")
    if mods & MOD_SHIFT:
        parts.append("SHF")
    if mods & MOD_ALT:
        parts.append("ALT")
    if mods & MOD_META:
        parts.append("MET")
    return "+".join(parts) if parts else "NONE"


def _run_hid_test_modal(board, ui, ble):
    """Live BLE HID input tester (F4:Test) displaying normalized keys, modifiers & pointer deltas."""
    st = ble.status()
    last_key = "(waiting...)"
    last_src = "-"
    last_mod = "NONE"
    last_ptr = "dx=0 dy=0 btn=0"
    evt_count = 0

    def _lines():
        return [
            "BLE   : {} ({})".format(st.get("state", "OFF"), st.get("name") or "none")[:32],
            "Key   : {} [{}]".format(last_key, last_src)[:32],
            "Mods  : {}".format(last_mod)[:32],
            "Ptr   : {}".format(last_ptr)[:32],
            "Events: {}".format(evt_count),
        ]

    from ui.widgets import dialog_bounds
    dx, dy, dw, dh = dialog_bounds(board, pref_w=292, pref_h=184)
    dlg = Dialog(
        dx, dy, dw, dh,
        title="BLE HID INPUT TEST",
        lines=_lines(),
        footer="[F5/ESC] Exit Test",
        kind="ok" if st.get("connected") else "info",
    )
    ui.add_widget(dlg)
    ui.render(force=False)
    board.clear_input()

    try:
        while True:
            ble.drain_reports(board=board)
            evt = board.get_event()
            if evt:
                et = evt.get("type")
                if et == "key":
                    k = str(evt.get("key", ""))
                    ku = k.upper()
                    src = evt.get("source", "kbd")
                    if ku in ("ESC", "F5"):
                        board.beep(950, 10)
                        break
                    last_key = k[:14]
                    last_src = str(src)[:6]
                    last_mod = _mod_str(board.get_modifiers())
                    evt_count += 1
                    board.beep(1300, 6)
                elif et == "pointer":
                    last_ptr = "dx={} dy={} b={}".format(
                        evt.get("dx", 0), evt.get("dy", 0), evt.get("buttons", 0)
                    )
                    evt_count += 1
                dlg.set_content(lines=_lines(), kind="ok" if st.get("connected") else "info")
                ui.render(force=False)
            _feed_and_wait(20)
    except KeyboardInterrupt:
        pass
    finally:
        ui.remove_widget(dlg)
        ui.mark_all_dirty(True)
        board.clear_input()
        ui.render(force=True)
    return "HID Test ({} events)".format(evt_count), "info"


def open_ble_menu(board, ui, sb, lm, fb, cfg=None):
    """
    Open the interactive NET -> Bluetooth > management screen.
    Keys: F1:Scan | F2/ENT:Pair/Connect | F3:Forget | F4:Test | F5/ESC:Back.
    Returns (status_msg, status_kind).
    """
    from net.ble import get_ble_manager, STATE_CONNECTED, STATE_SCANNING, STATE_CONNECTING

    ble = get_ble_manager(board=board)
    ble.attach_board(board)
    scan_results = ble.get_last_scan()
    status_msg = "BLE {} | Bonds: {}".format(ble.state, len(ble.list_bonds()))
    status_kind = "ok" if ble.connected else "info"

    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)

    def _sync(force=False):
        st = ble.status()
        items = _build_device_items(ble, scan_results)
        sb.update(
            title="Network > Bluetooth",
            mode_label=ui.mode_badge,
            ble_state=st.get("state", "OFF"),
        )
        hdr = "BLE {} | {}".format(
            st.get("state", "OFF"),
            st.get("name")[:14] if st.get("connected") else ("{} BONDED".format(st.get("bond_count", 0))),
        )
        lm.title = hdr[:34]
        sel = max(0, min(lm.selected, max(0, len(items) - 1)))
        lm.set_items(items, selected=sel)
        fb.update(status=status_msg, status_kind=status_kind, hints=_BLE_HINTS)
        ui.render(force=force)

    _sync(force=True)
    board.clear_input()

    try:
        while True:
            ble.step(board=board)
            k = poll_fn() if poll_fn else None
            if not k:
                _feed_and_wait(25)
                continue
            ku = str(k).upper()

            # F5 / ESC / BACKSPACE -> Exit cleanly
            if ku in ("F5", "ESC", "BACK", "BACKSPACE"):
                board.beep(900, 10)
                return "Bluetooth: " + ble.state, ("ok" if ble.connected else "info")

            if ku in ("UP", "DOWN"):
                if ui.handle_key(ku, allow_hotkeys=False):
                    board.beep(1100, 8)
                    ui.render(force=False)
                continue

            # F1 -> Windowed Coexistence-Safe BLE HID Scan
            if ku == "F1":
                board.beep(1250, 10)
                sb.update(ble_state=STATE_SCANNING)
                fb.update(status="Scanning BLE HID (0x1812)...", status_kind="warn", hints="ESC:Cancel scan")
                ui.render(force=False)

                def _cancel_scan():
                    ck = poll_fn() if poll_fn else None
                    return ck is not None and str(ck).upper() in ("ESC", "F5")

                def _on_scan(msg, _cnt):
                    fb.update(status=str(msg)[:36], status_kind="warn")
                    ui.render(force=False)

                scan_results = ble.scan(hid_only=True, cancel_cb=_cancel_scan, status_cb=_on_scan)
                if scan_results:
                    status_msg = "Found {} HID peripheral(s)".format(len(scan_results))
                    status_kind = "ok"
                elif ble.last_error:
                    status_msg = ble.last_error
                    status_kind = "err"
                else:
                    status_msg = "No BLE HID devices found"
                    status_kind = "warn"
                _sync(force=True)
                continue

            # F2 / ENTER -> Pair / Connect (or Disconnect if already connected)
            if ku in ("F2", "ENTER", "RETURN"):
                it = lm.get_selected_item()
                if not isinstance(it, dict) or not it.get("mac"):
                    status_msg, status_kind = "Press F1 to scan first", "warn"
                    _sync(force=False)
                    continue
                if it.get("connected"):
                    if confirm_dialog(board, ui, "DISCONNECT BLE?", ["Disconnect " + str(it.get("name", ""))[:22] + "?"]):
                        ble.disconnect()
                        status_msg, status_kind = "Disconnected BLE device", "warn"
                    _sync(force=True)
                    continue

                board.beep(1350, 12)
                sb.update(ble_state=STATE_CONNECTING)
                fb.update(status="Pairing " + str(it.get("name", ""))[:20] + "...", status_kind="warn", hints="ESC:Cancel")
                ui.render(force=False)

                def _cancel_conn():
                    ck = poll_fn() if poll_fn else None
                    return ck is not None and str(ck).upper() in ("ESC", "F5")

                def _on_conn(msg):
                    fb.update(status=str(msg)[:36], status_kind="warn")
                    ui.render(force=False)

                ok, msg = ble.connect(
                    it["mac"],
                    addr_type=it.get("at", 0),
                    name=it.get("name", ""),
                    kind=it.get("kind", "hid"),
                    pair=True,
                    save_bond=True,
                    cancel_cb=_cancel_conn,
                    status_cb=_on_conn,
                )
                status_msg = msg
                status_kind = "ok" if ok else "err"
                board.beep(1500 if ok else 700, 14)
                _sync(force=True)
                continue

            # F3 -> Forget Bonded Device
            if ku == "F3":
                it = lm.get_selected_item()
                if not isinstance(it, dict) or not it.get("mac") or not it.get("bonded"):
                    status_msg, status_kind = "Select a [BOND] device to forget", "warn"
                    _sync(force=False)
                    continue
                if confirm_dialog(board, ui, "FORGET BLE DEVICE?", ["Remove bond for", str(it.get("name", ""))[:24] + "?"]):
                    ble.forget_bond(it["mac"])
                    status_msg, status_kind = "Forgot " + str(it.get("name", ""))[:18], "warn"
                _sync(force=True)
                continue

            # F4 -> Live HID Input Test Modal
            if ku == "F4":
                board.beep(1300, 10)
                status_msg, status_kind = _run_hid_test_modal(board, ui, ble)
                _sync(force=True)
                continue
    except KeyboardInterrupt:
        return "Bluetooth closed", "info"
    finally:
        gc.collect()
