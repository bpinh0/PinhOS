# PinhOS Phase 6 — On-Demand BLE 5.2 HID & Coexistence Self-Test (tests/selftest_p6.py)
# Loaded transiently and purged after execution to preserve RP2350 SRAM headroom.

import gc
import os
import sys


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _make_adv(name, uuid16=None, appearance=None):
    buf = bytearray()
    if uuid16 is not None:
        buf.extend(bytes([3, 0x03, uuid16 & 0xFF, (uuid16 >> 8) & 0xFF]))
    if appearance is not None:
        buf.extend(bytes([3, 0x19, appearance & 0xFF, (appearance >> 8) & 0xFF]))
    if name:
        nb = name.encode("utf-8")
        buf.extend(bytes([len(nb) + 1, 0x09]) + nb)
    return bytes(buf)


class _MockBleRadio:
    """Deterministic BTstack central mock for on-device & host BLE HID verification."""

    def __init__(self, adv_items=None):
        self._act = False
        self._irq_cb = None
        self._adv_items = list(adv_items or [])
        self.writes = []
        self.paired = 0
        self.disconnected = 0
        self.last_scan_args = None

    def irq(self, cb):
        self._irq_cb = cb

    def active(self, v=None):
        if v is not None:
            self._act = bool(v)
        return self._act

    def config(self, **_kw):
        return None

    def gap_scan(self, duration_ms, interval_us=60000, window_us=30000, active=False):
        if duration_ms is None:
            if self._irq_cb:
                self._irq_cb(6, ())
            return
        self.last_scan_args = (duration_ms, interval_us, window_us, active)
        if self._irq_cb:
            for item in self._adv_items:
                self._irq_cb(5, item)
            self._irq_cb(6, ())

    def gap_connect(self, addr_type, addr, scan_duration_ms=2000):
        if addr_type is None:
            return
        if self._irq_cb:
            self._irq_cb(7, (1, addr_type, bytes(addr)))

    def gap_disconnect(self, conn_handle):
        self.disconnected += 1
        if self._irq_cb:
            self._irq_cb(8, (conn_handle, 0, b"\xAA\xBB\xCC\xDD\xEE\x01"))

    def gap_pair(self, _conn_handle):
        self.paired += 1
        if self._irq_cb:
            self._irq_cb(28, (1, 1, 1, 1, 16))

    def gattc_discover_services(self, conn_handle, uuid=None):
        if self._irq_cb:
            self._irq_cb(9, (conn_handle, 10, 30, 0x1812))
            self._irq_cb(10, (conn_handle, 0))

    def gattc_discover_characteristics(self, conn_handle, start_h, end_h):
        if self._irq_cb:
            self._irq_cb(11, (conn_handle, 11, 12, 0x10, 0x2A22))  # Boot KB In
            self._irq_cb(11, (conn_handle, 14, 15, 0x10, 0x2A33))  # Boot Mouse In
            self._irq_cb(12, (conn_handle, 0))

    def gattc_discover_descriptors(self, conn_handle, start_h, end_h):
        if self._irq_cb:
            self._irq_cb(13, (conn_handle, 13, 0x2902))
            self._irq_cb(13, (conn_handle, 16, 0x2902))
            self._irq_cb(14, (conn_handle, 0))

    def gattc_write(self, conn_handle, val_handle, data, mode=0):
        self.writes.append((conn_handle, val_handle, bytes(data), mode))
        if self._irq_cb and mode == 1:
            self._irq_cb(17, (conn_handle, val_handle, 0))

    def emit_notify(self, val_handle, payload):
        if self._irq_cb:
            self._irq_cb(18, (1, val_handle, bytes(payload)))

    def emit_disconnect(self):
        if self._irq_cb:
            self._irq_cb(8, (1, 0, b"\xAA\xBB\xCC\xDD\xEE\x01"))


def test_ble_hid_and_coex(root="/sd/pinhos"):
    """Phase 6 Gate 13: BLE HID scan/bond <=1KB, board.push_event() injection, modifier reset, unload & coex."""
    from boards import get_board, MOD_SHIFT, MOD_CTRL, MOD_ALT, MOD_NONE
    from core.memutil import unload_module
    from net.ble import BleManager, STATE_OFF, STATE_IDLE, STATE_CONNECTED, MAX_BONDS

    board = get_board()
    board.clear_input()
    r = root.rstrip("/")
    tmp_ble = r + "/logs/_p6_ble.json"

    def _cleanup_files():
        for p in (tmp_ble, tmp_ble + ".tmp"):
            try:
                os.remove(p)
            except OSError:
                pass

    _cleanup_files()

    adv_kb = (1, b"\xAA\xBB\xCC\xDD\xEE\x01", 0, -52, _make_adv("Keychron K3", 0x1812, 0x03C1))
    adv_ms = (1, b"\xAA\xBB\xCC\xDD\xEE\x02", 0, -64, _make_adv("Mini Trackball", 0x1812, 0x03C2))
    adv_non = (0, b"\x11\x22\x33\x44\x55\x66", 0, -40, _make_adv("TempSensor", 0x1809, 0x0300))

    def _run_cycle():
        radio = _MockBleRadio(adv_items=[adv_non, adv_ms, adv_kb])
        ble = BleManager(cfg_path=tmp_ble, board=board, ble_iface=radio)
        _assert(ble.state == STATE_OFF, "BLE initial state must be OFF")

        # 1. Windowed scan filters for HID 0x1812, sorts by RSSI, and unloads net._ble_scan
        found = ble.scan(duration_ms=1000, hid_only=True)
        _assert(len(found) == 2, "Expected 2 HID devices, got {}".format(len(found)))
        _assert(found[0]["mac"] == "AA:BB:CC:DD:EE:01" and found[0]["kind"] == "kb", "Top HID device mismatch")
        _assert(found[1]["kind"] == "mouse", "Second HID device mismatch")
        _assert("net._ble_scan" not in sys.modules, "net._ble_scan was not unloaded after scan")
        _assert(ble.state == STATE_IDLE, "BLE state after scan must be IDLE")

        # 2. Connect + pair + GATT 0x1812 + CCCD notify + atomic <=1KB ble.json persistence
        ok, _msg = ble.connect(found[0]["mac"], addr_type=1, name=found[0]["name"], kind="kb")
        _assert(ok and ble.state == STATE_CONNECTED and ble.connected, "BLE connect failed")
        _assert(radio.paired >= 1 and len(radio.writes) >= 2, "Expected pairing + CCCD notify writes")
        _assert(os.stat(tmp_ble)[6] <= 1024, "ble.json exceeded 1 KB cap")

        # 3. HID keyboard report injection (Shift+A, Ctrl+C, F1, arrows, barcode burst) + mouse delta
        radio.emit_notify(12, bytes([0x02, 0, 0x04, 0, 0, 0, 0, 0]))  # Shift + 'A'
        k1 = board.read_key()
        _assert(k1 == "A" and (board.get_modifiers() & MOD_SHIFT), "Shift+A HID decode failed: {}".format(k1))

        radio.emit_notify(12, bytes([0x00, 0, 0x3A, 0, 0, 0, 0, 0]))  # F1
        _assert(board.read_key() == "F1", "F1 HID decode failed")

        radio.emit_notify(12, bytes([0x01, 0, 0x06, 0, 0, 0, 0, 0]))  # Ctrl + C (held)
        _assert(board.read_key() == "C" and (board.get_modifiers() & MOD_CTRL), "Ctrl+C HID decode failed")

        # Mouse pointer delta report (buttons=1, dx=-5, dy=12, wheel=1)
        radio.emit_notify(15, bytes([0x01, 0xFB, 0x0C, 0x01]))
        ble.drain_reports(board=board)
        pevt = board.get_last_pointer()
        _assert(pevt is not None and pevt["dx"] == -5 and pevt["dy"] == 12 and pevt["buttons"] == 1, "Mouse delta decode failed")

        # 4. Disconnect while Ctrl+Alt held -> modifiers MUST clear immediately (never stick)
        radio.emit_notify(12, bytes([0x05, 0, 0x00, 0, 0, 0, 0, 0]))  # LCtrl | LAlt held
        ble.drain_reports(board=board)
        _assert((board.get_modifiers() & (MOD_CTRL | MOD_ALT)) == (MOD_CTRL | MOD_ALT), "Held modifiers not set")
        radio.emit_disconnect()
        _assert(ble.state == STATE_IDLE and not ble.connected, "Disconnect state transition failed")
        _assert(board.get_modifiers() == MOD_NONE, "BLE modifiers stuck after disconnect!")

        # 5. Corruption tolerance + bounded MAX_BONDS (<= 1 KB)
        with open(tmp_ble, "w") as f:
            f.write("{corrupt json!!!")
        _assert(ble.list_bonds() == [], "Corrupt ble.json did not recover cleanly")
        for i in range(MAX_BONDS + 3):
            _assert(ble.add_bond("AA:BB:CC:DD:EE:{:02X}".format(i), 1, "Device-{}".format(i), "kb"), "add_bond failed")
        _assert(len(ble.list_bonds()) == MAX_BONDS, "Bond count not bounded to MAX_BONDS")
        _assert(os.stat(tmp_ble)[6] <= 1024, "Bounded ble.json exceeded 1 KB")

        # 6. Coexistence status & clean disable
        cx = ble.coex_status()
        _assert("scan_window_us" in cx and cx["scan_window_us"] <= cx["scan_interval_us"], "Invalid coex scan window")
        ble.disable()
        _assert(ble.state == STATE_OFF, "BLE disable failed")
        board.clear_input()

    delta = 0
    try:
        _run_cycle()
        gc.collect(); gc.collect()
        m0 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        _run_cycle()
        gc.collect(); gc.collect()
        m1 = gc.mem_free() if hasattr(gc, "mem_free") else 262144
        delta = max(0, m0 - m1)
        _assert(delta < 2048, "Phase 6 BLE SRAM delta {}B >= 2048B".format(delta))
    finally:
        _cleanup_files()
        board.clear_input()
        for mod_name in ("net._ble_scan", "ui._ble_menu", "boards.hid", "net.ble"):
            unload_module(mod_name)
        gc.collect()

    return "BLE HID+Bond<=1KB+Coex(d={}B)".format(delta)
