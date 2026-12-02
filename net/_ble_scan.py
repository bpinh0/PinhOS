# PinhOS Phase 6 — Lazy-Loaded BLE 5.2 HID Advertisement Parser & Scan Helper (net/_ble_scan.py)
# Loaded on demand during BLE scanning and unloaded via core.memutil.unload_module()
# when scan completes to preserve RP2350 ~330 KB+ free SRAM headroom.
# Zero hardcoded GPIO pins; strictly respects PinhOS display/serial HAL boundaries.

import gc
import time

UUID_HID_16 = 0x1812

# Standard GAP Appearance values for HID peripherals (AD Type 0x19)
APPEARANCE_HID_GENERIC = 0x03C0
APPEARANCE_HID_KB      = 0x03C1
APPEARANCE_HID_MOUSE   = 0x03C2
APPEARANCE_HID_JOY     = 0x03C3
APPEARANCE_HID_GAMEPAD = 0x03C4

# GAP Advertising Data (AD) structure types
_AD_UUID16_INCOMPLETE = 0x02
_AD_UUID16_COMPLETE   = 0x03
_AD_NAME_SHORT        = 0x08
_AD_NAME_COMPLETE     = 0x09
_AD_APPEARANCE        = 0x19


def format_mac(addr_bytes):
    """Format 6-byte BLE address into uppercase 'AA:BB:CC:DD:EE:FF' string."""
    if not addr_bytes or len(addr_bytes) < 6:
        return "00:00:00:00:00:00"
    return ":".join("{:02X}".format(b & 0xFF) for b in addr_bytes[:6])


def parse_mac(mac_str):
    """Parse 'AA:BB:CC:DD:EE:FF' into 6-byte bytes object, or None if invalid."""
    if not isinstance(mac_str, str):
        return None
    parts = mac_str.strip().split(":")
    if len(parts) != 6:
        return None
    out = bytearray(6)
    try:
        for i in range(6):
            v = int(parts[i], 16)
            if v < 0 or v > 255:
                return None
            out[i] = v
    except ValueError:
        return None
    return bytes(out)


def parse_adv_payload(adv_data):
    """
    Parse raw BLE GAP advertising bytes into a compact dict:
    {"name": str, "uuids16": list[int], "appearance": int, "is_hid": bool, "kind": str}
    """
    name = ""
    uuids16 = []
    appearance = 0
    if adv_data:
        buf = bytes(adv_data)
        i = 0
        n = len(buf)
        while i + 1 < n:
            length = buf[i]
            if length == 0:
                break
            end = i + 1 + length
            if end > n:
                break
            ad_type = buf[i + 1]
            val = buf[i + 2:end]
            if ad_type in (_AD_NAME_SHORT, _AD_NAME_COMPLETE):
                try:
                    decoded = val.decode("utf-8", "ignore").strip()
                    if decoded and (ad_type == _AD_NAME_COMPLETE or not name):
                        name = decoded[:24]
                except Exception:
                    pass
            elif ad_type in (_AD_UUID16_INCOMPLETE, _AD_UUID16_COMPLETE):
                for j in range(0, len(val) - 1, 2):
                    u16 = val[j] | (val[j + 1] << 8)
                    if u16 not in uuids16:
                        uuids16.append(u16)
            elif ad_type == _AD_APPEARANCE and len(val) >= 2:
                appearance = val[0] | (val[1] << 8)
            i = end

    is_hid = (UUID_HID_16 in uuids16) or (0x03C0 <= appearance <= 0x03CF)
    kind = classify_hid_kind(appearance, name)
    return {
        "name": name,
        "uuids16": uuids16,
        "appearance": appearance,
        "is_hid": is_hid,
        "kind": kind,
    }


def classify_hid_kind(appearance=0, name=""):
    """Classify peripheral role as 'kb', 'mouse', 'scan', or 'hid'."""
    if appearance == APPEARANCE_HID_KB:
        return "kb"
    if appearance == APPEARANCE_HID_MOUSE:
        return "mouse"
    low = str(name or "").lower()
    if "mouse" in low or "track" in low or "ball" in low:
        return "mouse"
    if "scan" in low or "bar" in low or "rfid" in low:
        return "scan"
    if "key" in low or "kbd" in low or "kb" in low:
        return "kb"
    return "hid"


def merge_scan_result(results_map, addr_type, addr_bytes, rssi, adv_data, hid_only=True, max_devices=12):
    """
    Parse one GAP scan result and merge it into results_map keyed by MAC string.
    Preserves strongest RSSI and non-empty name/HID metadata across adv + scan_rsp packets.
    Returns updated entry dict if accepted, else None.
    """
    mac = format_mac(addr_bytes)
    parsed = parse_adv_payload(adv_data)
    prev = results_map.get(mac)

    is_hid = parsed["is_hid"] or (prev.get("is_hid", False) if prev else False)
    if hid_only and not is_hid:
        # Keep non-HID scan_rsp only if device was already seen as HID
        if prev is None:
            return None

    if prev is None and len(results_map) >= int(max_devices):
        # Evict weakest RSSI entry if new device is stronger
        weakest_mac = None
        weakest_rssi = 127
        for k, v in results_map.items():
            if v.get("rssi", -127) < weakest_rssi:
                weakest_rssi = v.get("rssi", -127)
                weakest_mac = k
        if weakest_mac is not None and int(rssi) > weakest_rssi:
            results_map.pop(weakest_mac, None)
        else:
            return None

    name = parsed["name"] or (prev.get("name", "") if prev else "")
    kind = parsed["kind"]
    if kind == "hid" and prev and prev.get("kind", "hid") != "hid":
        kind = prev["kind"]
    best_rssi = int(rssi) if prev is None else max(int(rssi), int(prev.get("rssi", -127)))

    entry = {
        "mac": mac,
        "at": int(addr_type) & 0xFF,
        "name": (name or ("BLE-" + mac[-5:].replace(":", "")))[:20],
        "rssi": best_rssi,
        "is_hid": bool(is_hid),
        "kind": kind,
        "appearance": parsed["appearance"] or (prev.get("appearance", 0) if prev else 0),
    }
    results_map[mac] = entry
    return entry


def sorted_scan_list(results_map, max_devices=12):
    """Return scan results sorted by HID-first, then strongest RSSI."""
    vals = list(results_map.values())
    vals.sort(key=lambda d: (1 if d.get("is_hid") else 0, int(d.get("rssi", -127))), reverse=True)
    return vals[:int(max_devices)]


def select_coex_scan_params(wifi_active=False, softap_active=False, web_active=False):
    """
    Compute CYW43439 Wi-Fi + BLE coexistence-safe scan window/interval (microseconds)
    and duration (milliseconds). Narrower duty cycle when Wi-Fi/WebPortal/SoftAP is active
    so 2.4 GHz gSPI RX and beacons never starve.
    """
    if softap_active or web_active:
        # ~25% BLE scan duty cycle (20ms window / 80ms interval), 3s bounded window
        return {"duration_ms": 3000, "interval_us": 80000, "window_us": 20000}
    if wifi_active:
        # ~33% BLE scan duty cycle (25ms window / 75ms interval), 4s bounded window
        return {"duration_ms": 4000, "interval_us": 75000, "window_us": 25000}
    # Standalone BLE: 50% duty cycle (30ms window / 60ms interval), 5s window
    return {"duration_ms": 5000, "interval_us": 60000, "window_us": 30000}


def feed_watchdog_and_yield(ms=25, coex_step_cb=None):
    """Feed two-stage watchdog and cooperatively yield for Wi-Fi/WebPortal coexistence."""
    try:
        import sys
        w = sys.modules.get("__pinhos_wdt__")
        if w is not None:
            w.feed()
    except Exception:
        pass
    if coex_step_cb is not None:
        try:
            coex_step_cb()
        except Exception:
            pass
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(int(ms))
    else:
        time.sleep(ms / 1000.0)


def unload_self():
    """Convenience helper to purge net._ble_scan via core.memutil.unload_module()."""
    try:
        from core.memutil import unload_module
        unload_module("net._ble_scan")
    except Exception:
        import sys
        sys.modules.pop("net._ble_scan", None)
    gc.collect()
