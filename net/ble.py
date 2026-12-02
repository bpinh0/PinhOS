# PinhOS Phase 6 — BLE 5.2 HID Host & Peripherals Manager (net/ble.py)
# Manages CYW43439 BTstack central scanning for HID over GATT (0x1812), pairing/bonding,
# atomic /sd/pinhos/ble.json (<= 1 KB) persistence, auto-reconnect, Wi-Fi coexistence,
# and normalized HID report injection into board.push_event(...).
# Zero hardcoded GPIO pins; strictly respects PinhOS display/serial HAL boundaries.

import gc
import json
import os
import sys
import time

from core.config import PINHOS_ROOT, atomic_write_json

BLE_CFG_PATH = PINHOS_ROOT + "/ble.json"
BLE_LOG_PATH = PINHOS_ROOT + "/logs/ble.log"
BLE_MAX_JSON_BYTES = 1024
MAX_BONDS = 6
MAX_RX_QUEUE = 32


def ble_log(msg, path=BLE_LOG_PATH):
    """Append a compact timestamped line to /sd/pinhos/logs/ble.log (16 KB rotating cap)."""
    try:
        try:
            st = os.stat(path)
            if st[6] > 16384:
                try:
                    os.remove(path + ".1")
                except OSError:
                    pass
                os.rename(path, path + ".1")
        except OSError:
            pass
        ts = _ticks_ms() // 1000
        with open(path, "a") as f:
            f.write("[+{}s] {}\n".format(ts, str(msg)[:120]))
    except Exception:
        pass

# Canonical BLE states
STATE_OFF        = "OFF"
STATE_IDLE       = "IDLE"
STATE_SCANNING   = "SCANNING"
STATE_CONNECTING = "CONNECTING"
STATE_CONNECTED  = "CONNECTED"

# Standard BLE HID over GATT (HOGP) 16-bit UUIDs
UUID_HID_SERVICE       = 0x1812
UUID_HID_REPORT        = 0x2A4D
UUID_HID_BOOT_KB_IN    = 0x2A22
UUID_HID_BOOT_MOUSE_IN = 0x2A33
UUID_HID_PROTOCOL_MODE = 0x2A4E
UUID_CCCD              = 0x2902

# MicroPython bluetooth / ubluetooth IRQ event IDs (v1.25.0 BTstack)
_IRQ_SCAN_RESULT                 = 5
_IRQ_SCAN_DONE                   = 6
_IRQ_PERIPHERAL_CONNECT          = 7
_IRQ_PERIPHERAL_DISCONNECT       = 8
_IRQ_GATTC_SERVICE_RESULT        = 9
_IRQ_GATTC_SERVICE_DONE          = 10
_IRQ_GATTC_CHARACTERISTIC_RESULT = 11
_IRQ_GATTC_CHARACTERISTIC_DONE   = 12
_IRQ_GATTC_DESCRIPTOR_RESULT     = 13
_IRQ_GATTC_DESCRIPTOR_DONE       = 14
_IRQ_GATTC_READ_RESULT           = 15
_IRQ_GATTC_READ_DONE             = 16
_IRQ_GATTC_WRITE_DONE            = 17
_IRQ_GATTC_NOTIFY                = 18
_IRQ_ENCRYPTION_UPDATE           = 28
_IRQ_GET_SECRET                  = 29
_IRQ_SET_SECRET                  = 30
_IRQ_PASSKEY_ACTION              = 31


def _ticks_ms():
    return time.ticks_ms() if hasattr(time, "ticks_ms") else int(time.time() * 1000)


def _ticks_diff(a, b):
    return time.ticks_diff(a, b) if hasattr(time, "ticks_diff") else int(a - b)


def _feed_wdt():
    try:
        w = sys.modules.get("__pinhos_wdt__")
        if w is not None:
            w.feed()
    except Exception:
        pass


def _sleep_ms(ms):
    _feed_wdt()
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(int(ms))
    else:
        time.sleep(ms / 1000.0)


def _norm_mac(mac):
    """Validate and normalize 'AA:BB:CC:DD:EE:FF' MAC string, or return '' if invalid."""
    if not isinstance(mac, str):
        return ""
    parts = mac.strip().upper().split(":")
    if len(parts) != 6:
        return ""
    out = []
    for p in parts:
        if len(p) != 2:
            return ""
        try:
            v = int(p, 16)
        except ValueError:
            return ""
        if v < 0 or v > 255:
            return ""
        out.append("{:02X}".format(v))
    return ":".join(out)


def _mac_to_bytes(mac):
    nm = _norm_mac(mac)
    if not nm:
        return None
    return bytes(int(p, 16) for p in nm.split(":"))


def _bytes_to_mac(addr):
    if not addr or len(addr) < 6:
        return "00:00:00:00:00:00"
    return ":".join("{:02X}".format(b & 0xFF) for b in addr[:6])


def _uuid_to_int(uuid_obj):
    """Extract 16-bit integer UUID from bluetooth.UUID, int, or 2-byte buffer."""
    if isinstance(uuid_obj, int):
        return uuid_obj
    try:
        raw = bytes(uuid_obj)
        if len(raw) == 2:
            return raw[0] | (raw[1] << 8)
    except Exception:
        pass
    try:
        s = str(uuid_obj)
        if "0x" in s:
            return int(s.split("0x", 1)[1].split(")", 1)[0].strip("'\""), 16)
    except Exception:
        pass
    return 0


def _coex_context():
    """Inspect active Wi-Fi STA / SoftAP / WebPortal state without importing heavy modules."""
    wifi_active = False
    softap_active = False
    web_active = False
    m = sys.modules.get("main") or sys.modules.get("_pinhos_main")
    if m is not None:
        rs = getattr(m, "runtime_state", None)
        if isinstance(rs, dict):
            web_active = bool(rs.get("web_active", False))
            softap_active = bool(rs.get("softap_active", False))
            sta = rs.get("_sta_wlan")
            if sta:
                try:
                    wifi_active = bool(sta.active())
                except Exception:
                    pass
    wmod = sys.modules.get("net.wifi")
    if wmod is not None and hasattr(wmod, "get_wifi_manager"):
        try:
            wm = wmod.get_wifi_manager()
            if getattr(wm, "softap_active", False):
                softap_active = True
            if getattr(wm, "_wlan", None) is not None and wm._wlan.active():
                wifi_active = True
        except Exception:
            pass
    return wifi_active, softap_active, web_active


def _coex_yield_step():
    """Cooperatively pump WebPortal / Wi-Fi RX during BLE scan or GATT discovery."""
    _feed_wdt()
    m = sys.modules.get("main") or sys.modules.get("_pinhos_main")
    if m is None:
        return
    rs = getattr(m, "runtime_state", None)
    if not isinstance(rs, dict):
        return
    if rs.get("web_active") and hasattr(m, "step_webportal"):
        try:
            m.step_webportal(10)
            return
        except Exception:
            pass
    sta = rs.get("_sta_wlan")
    if sta:
        try:
            if sta.active() and sta.isconnected():
                sta.status("rssi")
        except Exception:
            pass


class BleManager:
    """
    CYW43439 BLE 5.2 HID Central Manager.
    Lazy-activates ubluetooth/bluetooth and net._ble_scan to keep idle SRAM overhead near zero.
    """

    def __init__(self, cfg_path=BLE_CFG_PATH, board=None, ble_iface=None):
        self.cfg_path = cfg_path
        self._board = board
        self._ble = ble_iface
        self._bt_mod = None
        self._state = STATE_OFF
        self._conn_handle = None
        self._conn_mac = ""
        self._conn_name = ""
        self._conn_kind = "hid"
        self._conn_at = 0
        self._bonded = False
        self._encrypted = False

        # Transient scan & discovery state
        self._scan_done = True
        self._scan_map = {}
        self._scan_hid_only = True
        self._last_scan = []

        self._hid_start = None
        self._hid_end = None
        self._svc_done = True
        self._char_done = True
        self._dsc_done = True
        self._write_done = True
        self._write_status = 0
        self._report_handles = {}  # value_handle -> "kb" | "mouse" | "hid"
        self._proto_handle = None
        self._cccd_handles = []

        # Bounded IRQ-safe RX queue: list of (value_handle, bytes)
        self._rx_reports = []
        self._rx_count = 0
        self._last_error = ""

        # Pairing secrets (in-memory session cache for BTstack _IRQ_GET_SECRET/_IRQ_SET_SECRET)
        self._secrets = {}

        # Non-blocking auto-reconnect state
        self._reconn_at_ms = 0
        self._reconn_backoff_ms = 5000
        self._reconn_idx = 0
        self._reconn_active = False
        self._in_connect = False
        self._needs_setup = False

        if self._ble is not None:
            try:
                self._ble.irq(self._irq)
            except Exception:
                pass

    @property
    def state(self):
        return self._state

    @property
    def connected(self):
        return self._state == STATE_CONNECTED and self._conn_handle is not None

    @property
    def last_error(self):
        return self._last_error

    def attach_board(self, board):
        self._board = board
        if self.connected and board is not None and hasattr(board, "set_ble_pump"):
            board.set_ble_pump(self.drain_reports)

    # --- Atomic /sd/pinhos/ble.json (<= 1 KB) Bond Persistence ---

    def _default_store(self):
        return {"v": 1, "auto": True, "bonds": []}

    def _sanitize_store(self, raw):
        st = self._default_store()
        if not isinstance(raw, dict):
            return st
        st["auto"] = bool(raw.get("auto", True))
        raw_bonds = raw.get("bonds")
        if not isinstance(raw_bonds, list):
            return st
        seen = set()
        clean = []
        for item in raw_bonds:
            if not isinstance(item, dict):
                continue
            mac = _norm_mac(item.get("mac", ""))
            if not mac or mac in seen:
                continue
            seen.add(mac)
            kind = str(item.get("kind", "hid")).lower()
            if kind not in ("kb", "mouse", "scan", "hid"):
                kind = "hid"
            clean.append({
                "mac": mac,
                "at": int(item.get("at", 0)) & 0xFF,
                "name": str(item.get("name", ""))[:18],
                "kind": kind,
                "last": int(item.get("last", 0)),
            })
            if len(clean) >= MAX_BONDS:
                break
        st["bonds"] = clean
        return st

    def load_store(self):
        """Load bonded devices store from /sd/pinhos/ble.json with corruption tolerance."""
        try:
            with open(self.cfg_path, "r") as f:
                data = json.load(f)
            return self._sanitize_store(data)
        except Exception:
            return self._default_store()

    def save_store(self, store):
        """Atomically persist bonded devices to /sd/pinhos/ble.json (strictly <= 1 KB)."""
        clean = self._sanitize_store(store)
        # Guarantee <= 1024 bytes by trimming oldest entries if needed
        while True:
            try:
                raw = json.dumps(clean, separators=(",", ":"))
            except TypeError:
                raw = json.dumps(clean)
            if len(raw.encode("utf-8")) <= BLE_MAX_JSON_BYTES:
                break
            if clean["bonds"]:
                clean["bonds"].pop()
            else:
                break
        return atomic_write_json(self.cfg_path, clean, max_bytes=BLE_MAX_JSON_BYTES)

    def list_bonds(self):
        return list(self.load_store().get("bonds", []))

    def add_bond(self, mac, addr_type=0, name="", kind="hid"):
        nm = _norm_mac(mac)
        if not nm:
            return False
        st = self.load_store()
        bonds = [b for b in st["bonds"] if b.get("mac") != nm]
        k = str(kind or "hid").lower()
        if k not in ("kb", "mouse", "scan", "hid"):
            k = "hid"
        entry = {
            "mac": nm,
            "at": int(addr_type) & 0xFF,
            "name": (str(name or "").strip() or ("BLE-" + nm[-5:].replace(":", "")))[:18],
            "kind": k,
            "last": int(time.time()),
        }
        bonds.insert(0, entry)
        st["bonds"] = bonds[:MAX_BONDS]
        return self.save_store(st)

    def forget_bond(self, mac):
        nm = _norm_mac(mac)
        if not nm:
            return False
        if self._conn_mac == nm and self._conn_handle is not None:
            self.disconnect()
        st = self.load_store()
        before = len(st["bonds"])
        st["bonds"] = [b for b in st["bonds"] if b.get("mac") != nm]
        if len(st["bonds"]) == before:
            return False
        return self.save_store(st)

    def clear_bonds(self):
        if self._conn_handle is not None:
            self.disconnect()
        st = self.load_store()
        st["bonds"] = []
        return self.save_store(st)

    def get_auto_reconnect(self):
        return bool(self.load_store().get("auto", True))

    def set_auto_reconnect(self, enabled):
        st = self.load_store()
        st["auto"] = bool(enabled)
        return self.save_store(st)

    # --- Radio Lifecycle ---

    def _load_bt(self):
        if self._bt_mod is None:
            try:
                import bluetooth as _bt
                self._bt_mod = _bt
            except ImportError:
                try:
                    import ubluetooth as _bt
                    self._bt_mod = _bt
                except ImportError:
                    self._bt_mod = False
        return self._bt_mod if self._bt_mod is not False else None

    def _make_uuid(self, u16):
        bt = self._load_bt()
        if bt is not None and hasattr(bt, "UUID"):
            return bt.UUID(int(u16))
        return int(u16)

    def _ensure_ble(self):
        if self._ble is not None:
            return self._ble
        bt = self._load_bt()
        if bt is None or not hasattr(bt, "BLE"):
            return None
        try:
            self._ble = bt.BLE()
            self._ble.irq(self._irq)
            return self._ble
        except Exception as e:
            self._last_error = "BLE init: " + str(e)[:28]
            return None

    def enable(self):
        """Activate BLE radio in central mode. Returns (ok, msg)."""
        ble = self._ensure_ble()
        if ble is None:
            self._state = STATE_OFF
            self._last_error = "No BLE hardware"
            return False, "No BLE hardware"
        try:
            if not ble.active():
                ble.active(True)
            # Enable bonding + MITM/SC if supported by BTstack build
            try:
                ble.config(bond=True, mitm=False, le_secure=True, io=3)
            except Exception:
                try:
                    ble.config(bond=True)
                except Exception:
                    pass
            if self._state == STATE_OFF:
                self._state = STATE_IDLE
            self._last_error = ""
            return True, "BLE ready"
        except Exception as e:
            self._state = STATE_OFF
            self._last_error = "BLE on err: " + str(e)[:24]
            return False, self._last_error

    def disable(self):
        """Disconnect active peripheral, clear BLE modifiers, and power off BLE radio."""
        if self._conn_handle is not None:
            self.disconnect()
        else:
            self._on_disconnect_cleanup()
        ble = self._ble
        if ble is not None:
            try:
                if self._state == STATE_SCANNING:
                    ble.gap_scan(None)
            except Exception:
                pass
            try:
                if ble.active():
                    ble.active(False)
            except Exception:
                pass
        self._scan_done = True
        self._scan_map.clear()
        self._reconn_active = False
        self._state = STATE_OFF
        gc.collect()
        return True

    def coex_status(self):
        """Return CYW43439 Wi-Fi + BLE coexistence snapshot."""
        wf, ap, wb = _coex_context()
        if ap or wb:
            win_us, int_us = 20000, 80000
        elif wf:
            win_us, int_us = 25000, 75000
        else:
            win_us, int_us = 30000, 60000
        return {
            "wifi_active": wf,
            "softap_active": ap,
            "web_active": wb,
            "ble_state": self._state,
            "scan_window_us": win_us,
            "scan_interval_us": int_us,
        }

    def status(self):
        """Return compact BLE status dict for UI/telemetry/WebPortal."""
        bonds = self.list_bonds()
        return {
            "state": self._state,
            "connected": self.connected,
            "mac": self._conn_mac if self.connected else "",
            "name": self._conn_name if self.connected else "",
            "kind": self._conn_kind if self.connected else "",
            "bonded": bool(self._bonded),
            "encrypted": bool(self._encrypted),
            "bond_count": len(bonds),
            "rx_reports": self._rx_count,
            "error": self._last_error,
        }

    # --- BLE IRQ Handler (Keep Minimal & Allocation-Light) ---

    def _irq(self, event, data):
        if event == _IRQ_SCAN_RESULT:
            addr_type, addr, _adv_type, rssi, adv_data = data
            scan_mod = sys.modules.get("net._ble_scan")
            if scan_mod is not None:
                try:
                    scan_mod.merge_scan_result(
                        self._scan_map,
                        int(addr_type),
                        bytes(addr),
                        int(rssi),
                        bytes(adv_data),
                        hid_only=self._scan_hid_only,
                        max_devices=12,
                    )
                except Exception:
                    pass
            return

        if event == _IRQ_SCAN_DONE:
            self._scan_done = True
            if self._state == STATE_SCANNING:
                self._state = STATE_CONNECTED if self._conn_handle is not None else STATE_IDLE
            return

        if event == _IRQ_PERIPHERAL_CONNECT:
            conn_handle, addr_type, addr = data
            self._conn_handle = int(conn_handle)
            self._conn_at = int(addr_type) & 0xFF
            self._conn_mac = _bytes_to_mac(bytes(addr))
            self._last_error = ""
            self._reconn_active = False
            self._reconn_backoff_ms = 5000
            self._state = STATE_CONNECTED
            if not self._in_connect:
                self._needs_setup = True
            if self._board is not None and hasattr(self._board, "set_ble_pump"):
                self._board.set_ble_pump(self.drain_reports)
            return

        if event == _IRQ_PERIPHERAL_DISCONNECT:
            self._on_disconnect_cleanup()
            self._state = STATE_IDLE if (self._ble is not None and self._ble.active()) else STATE_OFF
            # Schedule gentle auto-reconnect backoff
            self._reconn_at_ms = _ticks_ms() + self._reconn_backoff_ms
            return

        if event == _IRQ_GATTC_SERVICE_RESULT:
            conn_handle, start_handle, end_handle, uuid = data
            if conn_handle == self._conn_handle and _uuid_to_int(uuid) == UUID_HID_SERVICE:
                self._hid_start = int(start_handle)
                self._hid_end = int(end_handle)
            return

        if event == _IRQ_GATTC_SERVICE_DONE:
            self._svc_done = True
            return

        if event == _IRQ_GATTC_CHARACTERISTIC_RESULT:
            conn_handle, _def_h, val_h, props, uuid = data
            if conn_handle != self._conn_handle:
                return
            u16 = _uuid_to_int(uuid)
            vh = int(val_h)
            if u16 == UUID_HID_BOOT_KB_IN:
                self._report_handles[vh] = "kb"
            elif u16 == UUID_HID_BOOT_MOUSE_IN:
                self._report_handles[vh] = "mouse"
            elif u16 == UUID_HID_REPORT and (int(props) & 0x10):
                # Standard notify HID report characteristic
                self._report_handles[vh] = self._conn_kind if self._conn_kind in ("kb", "mouse") else "hid"
            elif u16 == UUID_HID_PROTOCOL_MODE:
                self._proto_handle = vh
            return

        if event == _IRQ_GATTC_CHARACTERISTIC_DONE:
            self._char_done = True
            return

        if event == _IRQ_GATTC_DESCRIPTOR_RESULT:
            conn_handle, dsc_h, uuid = data
            if conn_handle == self._conn_handle and _uuid_to_int(uuid) == UUID_CCCD:
                dh = int(dsc_h)
                if dh not in self._cccd_handles:
                    self._cccd_handles.append(dh)
            return

        if event == _IRQ_GATTC_DESCRIPTOR_DONE:
            self._dsc_done = True
            return

        if event == _IRQ_GATTC_WRITE_DONE:
            try:
                self._write_status = int(data[2]) if len(data) > 2 else 0
            except Exception:
                self._write_status = 0
            self._write_done = True
            return

        if event == _IRQ_GATTC_NOTIFY:
            conn_handle, val_h, notify_data = data
            if conn_handle != self._conn_handle:
                return
            vh = int(val_h)
            if self._report_handles and vh not in self._report_handles:
                return
            if len(self._rx_reports) >= MAX_RX_QUEUE:
                self._rx_reports.pop(0)
            self._rx_reports.append((vh, bytes(notify_data)))
            return

        if event == _IRQ_ENCRYPTION_UPDATE:
            conn_handle, encrypted, _auth, bonded, _key_size = data
            if conn_handle == self._conn_handle:
                self._encrypted = bool(encrypted)
                self._bonded = bool(bonded)
            return

        if event == _IRQ_SET_SECRET:
            sec_type, key, value = data
            k = (int(sec_type), bytes(key))
            if value is None:
                self._secrets.pop(k, None)
            else:
                if len(self._secrets) < 16:
                    self._secrets[k] = bytes(value)
            return True

        if event == _IRQ_GET_SECRET:
            sec_type, index, key = data
            if key is not None:
                return self._secrets.get((int(sec_type), bytes(key)))
            matches = [v for (st, _k), v in self._secrets.items() if st == int(sec_type)]
            idx = int(index)
            return matches[idx] if 0 <= idx < len(matches) else None

    def _on_disconnect_cleanup(self):
        """Immediately clear connection handles, pending reports, and BLE-held modifiers."""
        self._conn_handle = None
        self._bonded = False
        self._encrypted = False
        self._hid_start = None
        self._hid_end = None
        self._report_handles.clear()
        self._cccd_handles.clear()
        self._proto_handle = None
        self._rx_reports.clear()
        if self._board is not None:
            try:
                if hasattr(self._board, "set_ble_pump"):
                    self._board.set_ble_pump(None)
                if hasattr(self._board, "clear_ble_input"):
                    self._board.clear_ble_input()
            except Exception:
                pass

    # --- Windowed Coexistence-Aware Scanning (Lazy net._ble_scan) ---

    def scan(self, duration_ms=None, hid_only=True, cancel_cb=None, status_cb=None):
        """
        Scan for BLE HID over GATT (0x1812) peripherals with Wi-Fi coexistence windows,
        watchdog feeding, and lazy-loaded net._ble_scan unloaded on exit.
        Returns list of device dicts sorted by HID-first, strongest RSSI.
        """
        ok, msg = self.enable()
        if not ok:
            return []

        gc.collect()
        import net._ble_scan as _sc
        prev_state = self._state
        try:
            wf, ap, wb = _coex_context()
            params = _sc.select_coex_scan_params(wifi_active=wf, softap_active=ap, web_active=wb)
            dur = int(duration_ms) if duration_ms is not None else params["duration_ms"]
            dur = max(500, min(10000, dur))
            interval_us = params["interval_us"]
            window_us = params["window_us"]

            self._scan_map = {}
            self._scan_hid_only = bool(hid_only)
            self._scan_done = False
            self._state = STATE_SCANNING

            if status_cb:
                try:
                    status_cb("Scanning BLE HID...", 0)
                except Exception:
                    pass

            try:
                self._ble.gap_scan(dur, interval_us, window_us, True)
            except TypeError:
                self._ble.gap_scan(dur, interval_us, window_us)

            t0 = _ticks_ms()
            while not self._scan_done:
                el = _ticks_diff(_ticks_ms(), t0)
                if el >= dur + 400:
                    try:
                        self._ble.gap_scan(None)
                    except Exception:
                        pass
                    self._scan_done = True
                    break
                if cancel_cb is not None:
                    try:
                        if cancel_cb():
                            self._ble.gap_scan(None)
                            self._scan_done = True
                            break
                    except Exception:
                        pass
                if status_cb:
                    try:
                        status_cb("Found {} device(s)".format(len(self._scan_map)), len(self._scan_map))
                    except Exception:
                        pass
                _sc.feed_watchdog_and_yield(30, coex_step_cb=_coex_yield_step)

            results = _sc.sorted_scan_list(self._scan_map, max_devices=12)
            self._last_scan = results
            return results
        except Exception as e:
            self._last_error = "Scan err: " + str(e)[:24]
            return []
        finally:
            self._scan_done = True
            self._scan_map.clear()
            if self._conn_handle is not None:
                self._state = STATE_CONNECTED
            elif prev_state != STATE_OFF and self._ble is not None and self._ble.active():
                self._state = STATE_IDLE
            else:
                self._state = STATE_IDLE if (self._ble is not None and self._ble.active()) else STATE_OFF
            _sc = None
            try:
                from core.memutil import unload_module
                unload_module("net._ble_scan")
            except Exception:
                sys.modules.pop("net._ble_scan", None)
            gc.collect()

    def get_last_scan(self):
        return list(self._last_scan)

    # --- Connect, Pair/Bond & GATT HID Discovery ---

    def _wait_flag(self, attr_name, timeout_ms=2500, cancel_cb=None):
        t0 = _ticks_ms()
        while not getattr(self, attr_name, True):
            if _ticks_diff(_ticks_ms(), t0) >= timeout_ms:
                return False
            if cancel_cb is not None:
                try:
                    if cancel_cb():
                        return False
                except Exception:
                    pass
            _coex_yield_step()
            _sleep_ms(20)
        return True

    def _discover_hid_gatt(self, cancel_cb=None, status_cb=None):
        """Discover HID Service (0x1812), report characteristics, and enable CCCD notifications."""
        ble = self._ble
        ch = self._conn_handle
        if ble is None or ch is None:
            return False

        self._hid_start = None
        self._hid_end = None
        self._report_handles.clear()
        self._cccd_handles.clear()
        self._proto_handle = None

        # 1. Discover HID over GATT service (0x1812)
        if status_cb:
            try:
                status_cb("Discovering HID 0x1812...")
            except Exception:
                pass
        self._svc_done = False
        try:
            ble.gattc_discover_services(ch, self._make_uuid(UUID_HID_SERVICE))
        except TypeError:
            ble.gattc_discover_services(ch)
        except Exception:
            self._svc_done = True
            return False
        self._wait_flag("_svc_done", timeout_ms=2500, cancel_cb=cancel_cb)

        if self._hid_start is None or self._hid_end is None:
            return False

        # 2. Discover HID characteristics in [hid_start .. hid_end]
        if status_cb:
            try:
                status_cb("Reading HID reports...")
            except Exception:
                pass
        self._char_done = False
        try:
            ble.gattc_discover_characteristics(ch, self._hid_start, self._hid_end)
        except Exception:
            self._char_done = True
            return False
        self._wait_flag("_char_done", timeout_ms=2500, cancel_cb=cancel_cb)

        # 3. Switch to Boot Protocol (0x00) when Boot KB/Mouse characteristic is present
        if self._proto_handle is not None and any(v in ("kb", "mouse") for v in self._report_handles.values()):
            try:
                ble.gattc_write(ch, self._proto_handle, b"\x00", 0)
                _sleep_ms(30)
            except Exception:
                pass

        # 4. Discover CCCD (0x2902) descriptors inside HID service range
        if self._report_handles:
            self._dsc_done = False
            try:
                ble.gattc_discover_descriptors(ch, self._hid_start, self._hid_end)
            except Exception:
                self._dsc_done = True
            self._wait_flag("_dsc_done", timeout_ms=2500, cancel_cb=cancel_cb)

            # Enable notifications on all discovered CCCDs
            if status_cb:
                try:
                    status_cb("Enabling HID notify...")
                except Exception:
                    pass
            ok_cccd = 0
            err_cccd = []
            for cccd_h in self._cccd_handles:
                _feed_wdt()
                self._write_done = False
                self._write_status = 0
                try:
                    ble.gattc_write(ch, cccd_h, b"\x01\x00", 1)
                    self._wait_flag("_write_done", timeout_ms=1000, cancel_cb=cancel_cb)
                    if self._write_status == 0:
                        ok_cccd += 1
                    else:
                        err_cccd.append((cccd_h, self._write_status))
                except Exception:
                    try:
                        ble.gattc_write(ch, cccd_h, b"\x01\x00", 0)
                        ok_cccd += 1
                    except Exception:
                        pass
            ble_log("GATT hid={}..{} rpt={} cccd_ok={}/{} err={}".format(
                self._hid_start, self._hid_end, len(self._report_handles), ok_cccd, len(self._cccd_handles), err_cccd[:4]
            ))

        return bool(self._report_handles)

    def _pair_and_setup(self, pair=True, cancel_cb=None, status_cb=None):
        """Run SMP Just-Works pairing/encryption then HID GATT discovery & CCCD subscribe."""
        if pair and self._ble is not None and hasattr(self._ble, "gap_pair") and self._conn_handle is not None:
            if status_cb:
                try:
                    status_cb("Pairing / encrypting...")
                except Exception:
                    pass
            try:
                self._encrypted = False
                self._ble.gap_pair(self._conn_handle)
                t_pair = _ticks_ms()
                while (not self._encrypted) and (self._conn_handle is not None) and _ticks_diff(_ticks_ms(), t_pair) < 3500:
                    if cancel_cb is not None:
                        try:
                            if cancel_cb():
                                break
                        except Exception:
                            pass
                    _coex_yield_step()
                    _sleep_ms(30)
                ble_log("PAIR ch={} enc={} bond={}".format(self._conn_handle, self._encrypted, self._bonded))
            except Exception as e:
                ble_log("PAIR err: " + str(e)[:40])
        return self._discover_hid_gatt(cancel_cb=cancel_cb, status_cb=status_cb)

    def connect(self, mac, addr_type=0, name="", kind="hid", timeout_ms=8000,
                pair=True, save_bond=True, cancel_cb=None, status_cb=None):
        """
        Connect to a BLE HID peripheral, pair/bond, discover GATT 0x1812 reports,
        and persist the bond atomically to /sd/pinhos/ble.json.
        Returns (ok, msg).
        """
        nm = _norm_mac(mac)
        addr_bytes = _mac_to_bytes(nm)
        if not nm or addr_bytes is None:
            return False, "Invalid MAC"

        ok, msg = self.enable()
        if not ok:
            return False, msg

        if self._conn_handle is not None:
            self.disconnect()

        self._conn_mac = nm
        self._conn_at = int(addr_type) & 0xFF
        self._conn_name = (str(name or "").strip() or ("BLE-" + nm[-5:].replace(":", "")))[:18]
        self._conn_kind = str(kind or "hid").lower()
        self._state = STATE_CONNECTING
        self._last_error = ""
        self._in_connect = True
        self._needs_setup = False
        ble_log("CONN start mac={} at={} name={}".format(nm, self._conn_at, self._conn_name))

        if status_cb:
            try:
                status_cb("Connecting {}...".format(self._conn_name[:14]))
            except Exception:
                pass

        try:
            try:
                self._ble.gap_connect(self._conn_at, addr_bytes, int(timeout_ms))
            except TypeError:
                self._ble.gap_connect(self._conn_at, addr_bytes)
            except Exception as e:
                self._state = STATE_IDLE
                self._last_error = "Connect err: " + str(e)[:22]
                ble_log("CONN err: " + self._last_error)
                return False, self._last_error

            t0 = _ticks_ms()
            while self._conn_handle is None:
                if _ticks_diff(_ticks_ms(), t0) >= int(timeout_ms):
                    try:
                        self._ble.gap_connect(None)
                    except Exception:
                        pass
                    self._state = STATE_IDLE
                    self._last_error = "Connect timeout"
                    ble_log("CONN timeout mac={}".format(nm))
                    return False, "Connect timeout"
                if cancel_cb is not None:
                    try:
                        if cancel_cb():
                            self._ble.gap_connect(None)
                            self._state = STATE_IDLE
                            ble_log("CONN cancelled mac={}".format(nm))
                            return False, "Cancelled"
                    except Exception:
                        pass
                _coex_yield_step()
                _sleep_ms(25)

            ble_log("CONN ok ch={} mac={}".format(self._conn_handle, nm))
            hid_ok = self._pair_and_setup(pair=pair, cancel_cb=cancel_cb, status_cb=status_cb)

            if save_bond:
                self.add_bond(nm, addr_type=self._conn_at, name=self._conn_name, kind=self._conn_kind)
                self._bonded = True

            if self._board is not None and hasattr(self._board, "set_ble_pump"):
                self._board.set_ble_pump(self.drain_reports)

            if hid_ok:
                return True, "Connected: " + self._conn_name
            return True, "Connected (no HID notify)"
        finally:
            self._in_connect = False

    def disconnect(self):
        """Disconnect active peripheral and immediately clear BLE modifier/key state."""
        ch = self._conn_handle
        ble = self._ble
        self._on_disconnect_cleanup()
        if ble is not None and ch is not None:
            try:
                ble.gap_disconnect(ch)
            except Exception:
                pass
        self._state = STATE_IDLE if (ble is not None and ble.active()) else STATE_OFF
        return True

    # --- HID Report Injection into Unified Board Input Queue ---

    def inject_hid_report(self, report, kind="auto", board=None):
        """
        Normalize a raw BLE HID keyboard or mouse report and inject into board.push_event().
        Works both from live GATT notifications and unit/selftest suites.
        """
        b = board or self._board
        if b is None or not report:
            return 0
        raw = bytes(report)
        k = str(kind or "auto").lower()
        if k == "auto" or k == "hid":
            k = "mouse" if len(raw) in (3, 4, 5) else "kb"
        self._rx_count += 1
        if k == "mouse":
            if hasattr(b, "push_ble_hid_mouse"):
                return b.push_ble_hid_mouse(raw)
            return 0
        if hasattr(b, "push_ble_hid_keyboard"):
            return b.push_ble_hid_keyboard(raw)
        return 0

    def drain_reports(self, board=None):
        """Drain queued BLE GATT notifications into board.push_event(). Non-blocking."""
        if not self._rx_reports:
            return 0
        b = board or self._board
        if b is None:
            return 0
        total = 0
        while self._rx_reports:
            val_h, payload = self._rx_reports.pop(0)
            kind = self._report_handles.get(val_h, "auto")
            total += self.inject_hid_report(payload, kind=kind, board=b)
        return total

    # --- Cooperative Step & Auto-Reconnect ---

    def step(self, board=None):
        """
        Non-blocking cooperative tick called from ui_loop().
        Completes setup after background reconnect, drains HID notifications,
        and handles bounded auto-reconnect for bonded devices.
        """
        if board is not None and self._board is None:
            self._board = board
        if self._needs_setup and self._conn_handle is not None:
            self._needs_setup = False
            ble_log("BG_RECONN setup ch={} mac={}".format(self._conn_handle, self._conn_mac))
            self._pair_and_setup(pair=True)
        if self._rx_reports:
            self.drain_reports(board=board)
        if self._state != STATE_IDLE or self._conn_handle is not None or self._reconn_active:
            return
        if not self.get_auto_reconnect():
            return
        now = _ticks_ms()
        if self._reconn_at_ms and _ticks_diff(now, self._reconn_at_ms) < 0:
            return
        # Defer auto-reconnect if SoftAP is active to avoid 2.4 GHz radio contention
        _wf, ap, _wb = _coex_context()
        if ap:
            self._reconn_at_ms = now + 10000
            return
        bonds = self.list_bonds()
        if not bonds:
            self._reconn_at_ms = now + 30000
            return
        target = bonds[self._reconn_idx % len(bonds)]
        self._reconn_idx += 1
        addr_bytes = _mac_to_bytes(target.get("mac", ""))
        if addr_bytes is None or self._ble is None:
            self._reconn_at_ms = now + 15000
            return
        try:
            self._conn_mac = target["mac"]
            self._conn_at = int(target.get("at", 0)) & 0xFF
            self._conn_name = target.get("name", "")
            self._conn_kind = target.get("kind", "hid")
            self._reconn_active = True
            self._state = STATE_CONNECTING
            try:
                self._ble.gap_connect(self._conn_at, addr_bytes, 2500)
            except TypeError:
                self._ble.gap_connect(self._conn_at, addr_bytes)
        except Exception:
            self._reconn_active = False
            self._state = STATE_IDLE
        # Bounded exponential backoff: 5s -> 10s -> 20s -> 30s
        self._reconn_backoff_ms = min(30000, self._reconn_backoff_ms * 2)
        self._reconn_at_ms = now + self._reconn_backoff_ms


_ble_mgr = None


def get_ble_manager(cfg_path=BLE_CFG_PATH, board=None):
    """Return active singleton BleManager (does NOT power on BLE radio until requested)."""
    global _ble_mgr
    if _ble_mgr is None:
        _ble_mgr = BleManager(cfg_path=cfg_path, board=board)
    elif board is not None and _ble_mgr._board is None:
        _ble_mgr.attach_board(board)
    return _ble_mgr


def get_ble_badge_state():
    """Fast zero-allocation BLE state query for StatusBar (returns 'OFF' if never initialized)."""
    if _ble_mgr is None:
        return STATE_OFF
    return _ble_mgr.state
