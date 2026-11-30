# PinhOS Phase 5.1 — Transient SoftAP Captive Portal (web/captive.py)
# Lightweight non-blocking DNS responder + minimal HTML Wi-Fi setup portal for
# PinhOS-Setup (192.168.4.1). Imported on demand and unloaded via MemGuard.reclaim().
# Zero hardcoded GPIO pins; <= 1 KB atomic writes to wifi.json & config.json.

import gc
import socket
import sys
import time


_CAPTIVE_PROBES = (
    "/generate_204",
    "/gen_204",
    "/hotspot-detect.html",
    "/library/test/success.html",
    "/ncsi.txt",
    "/connecttest.txt",
    "/fwlink",
    "/redirect",
    "/canonical.html",
    "/success.txt",
)


def _ticks_ms():
    return time.ticks_ms() if hasattr(time, "ticks_ms") else int(time.time() * 1000)


def _ticks_diff(a, b):
    return time.ticks_diff(a, b) if hasattr(time, "ticks_diff") else int(a - b)


def _ip_to_bytes(ip_str):
    parts = [int(x) & 0xFF for x in str(ip_str or "192.168.4.1").split(".")]
    if len(parts) != 4:
        return b"\xc0\xa8\x04\x01"
    return bytes(parts)


def build_dns_reply(query, ip_str="192.168.4.1"):
    """
    Build a minimal RFC 1035 DNS A-record response pointing any queried domain
    to ip_str (default 192.168.4.1). Returns bytes or None if malformed.
    """
    if not query or len(query) < 12:
        return None
    # Locate end of first question (QNAME + QTYPE(2) + QCLASS(2))
    idx = 12
    n = len(query)
    while idx < n:
        ln = query[idx]
        idx += 1
        if ln == 0:
            break
        if (ln & 0xC0) == 0xC0:
            idx += 1
            break
        idx += ln
    q_end = idx + 4
    if q_end > n:
        return None
    txid = query[0:2]
    question = query[12:q_end]
    # Flags: QR=1, AA=1, RD=1, RA=1 (0x8580) | QDCOUNT=1 | ANCOUNT=1 | NS=0 | AR=0
    hdr = txid + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00"
    # Answer: Name ptr 0xC00C, Type A (1), Class IN (1), TTL 60s, RDLEN 4, IPv4
    ans = b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + _ip_to_bytes(ip_str)
    return hdr + question + ans


def _url_unquote(s):
    s = str(s or "").replace("+", " ")
    out = bytearray()
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "%" and i + 2 < n:
            try:
                out.append(int(s[i + 1:i + 3], 16))
                i += 3
                continue
            except ValueError:
                pass
        out.extend(ch.encode("utf-8"))
        i += 1
    try:
        return out.decode("utf-8", "ignore")
    except Exception:
        return out.decode()


def parse_form_urlencoded(body):
    """Parse application/x-www-form-urlencoded key=value pairs without urllib."""
    res = {}
    if not body:
        return res
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8", "ignore")
    for pair in str(body).split("&"):
        if not pair:
            continue
        if "=" in pair:
            k, v = pair.split("=", 1)
            res[_url_unquote(k).strip()] = _url_unquote(v)
        else:
            res[_url_unquote(pair).strip()] = ""
    return res


def _html_esc(s):
    return (
        str(s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _ap_log(msg):
    try:
        from net.wifi import softap_log
        softap_log(msg)
    except Exception:
        pass


class CaptiveDNS:
    """Non-blocking UDP port 53 wildcard A-record responder for captive portal."""

    def __init__(self, ip="192.168.4.1", port=53):
        self.ip = str(ip or "192.168.4.1")
        self.port = int(port)
        self._sock = None
        self.queries = 0

    @property
    def active(self):
        return self._sock is not None

    def start(self):
        self.stop()
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            except Exception:
                pass
            s.bind((self.ip, self.port))
            s.setblocking(False)
            self._sock = s
            _ap_log("DNS listening {}:{}".format(self.ip, self.port))
            return True
        except Exception as e:
            _ap_log("DNS bind ERR ({}:{}): {}".format(self.ip, self.port, str(e)[:48]))
            self.stop()
            return False

    def step(self, max_pkts=4):
        s = self._sock
        if s is None:
            return 0
        handled = 0
        for _ in range(max_pkts):
            try:
                data, addr = s.recvfrom(512)
            except OSError:
                break
            if not data:
                break
            rep = build_dns_reply(data, self.ip)
            if rep is not None:
                try:
                    s.sendto(rep, addr)
                    handled += 1
                    self.queries += 1
                    if self.queries <= 5 or (self.queries % 20) == 0:
                        _ap_log("DNS reply #{} -> {}".format(self.queries, addr[0] if addr else "?"))
                except OSError:
                    pass
        return handled

    def stop(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None


class CaptivePortal:
    """
    Lightweight non-blocking HTTP + DNS SoftAP provisioning server.
    Saves Wi-Fi credentials atomically (<= 1 KB) and signals pending_sta=(ssid, pw).
    """

    def __init__(self, wifi_mgr=None, config=None, logger=None,
                 ip="192.168.4.1", http_port=80, dns_port=53, enable_dns=True):
        self.wifi_mgr = wifi_mgr
        self.config = config
        self.logger = logger
        self.ip = str(ip or "192.168.4.1")
        self.http_port = int(http_port)
        self.dns = CaptiveDNS(ip=self.ip, port=dns_port) if enable_dns else None
        self._srv = None
        self.running = False
        self.pending_sta = None
        self.last_msg = "Waiting for client..."

    def start(self):
        self.stop()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except Exception:
            pass
        s.bind((self.ip, self.http_port))
        s.listen(2)
        s.setblocking(False)
        self._srv = s
        _ap_log("HTTP listening {}:{}".format(self.ip, self.http_port))
        if self.dns is not None:
            self.dns.start()
        self.running = True
        self.pending_sta = None
        self.last_msg = "Portal http://{}".format(self.ip)
        return True

    def stop(self):
        self.running = False
        if self.dns is not None:
            self.dns.stop()
        if self._srv is not None:
            try:
                self._srv.close()
            except Exception:
                pass
            self._srv = None
        gc.collect()

    def _pump(self):
        if self.wifi_mgr is not None and hasattr(self.wifi_mgr, "poll_ap_rx"):
            try:
                self.wifi_mgr.poll_ap_rx()
            except Exception:
                pass
        try:
            _w = sys.modules.get("__pinhos_wdt__")
            if _w is not None:
                _w.feed()
        except Exception:
            pass

    def _send_all(self, conn, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        sent = 0
        total = len(data)
        t0 = _ticks_ms()
        while sent < total and _ticks_diff(_ticks_ms(), t0) < 2000:
            try:
                n = conn.send(data[sent:sent + 512])
                if n is None:
                    self._pump()
                    time.sleep_ms(10) if hasattr(time, "sleep_ms") else time.sleep(0.01)
                    continue
                if n == 0:
                    break
                sent += n
            except OSError:
                self._pump()
                time.sleep_ms(10) if hasattr(time, "sleep_ms") else time.sleep(0.01)
        return sent == total

    def _render_setup_html(self, notice=""):
        nets = self.wifi_mgr.get_cached_scan() if self.wifi_mgr is not None else []
        cc = "XX"
        if self.config is not None:
            cc = str(self.config.get("wifi_country", "XX") or "XX").upper()
        if cc == "XX":
            cc = ""
        rows = []
        for ap in nets[:10]:
            ss = _html_esc(ap.get("ssid", ""))
            rs = int(ap.get("rssi", 0))
            rows.append(
                "<button type=button class=ap onclick=\"document.getElementById('s').value=this.dataset.s\" "
                "data-s=\"{}\">{} <span>{}dB</span></button>".format(ss, ss, rs)
            )
        ap_html = "".join(rows) if rows else "<p class=m>No cached scan. Enter SSID manually.</p>"
        msg_html = "<div class=ok>{}</div>".format(_html_esc(notice)) if notice else ""
        return (
            "<!doctype html><html><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>PinhOS Wi-Fi Setup</title>"
            "<style>body{background:#0b0c10;color:#ffb000;font-family:monospace;margin:14px;max-width:420px}"
            "h2{margin:0 0 8px;border-bottom:1px solid #4d3500;padding-bottom:6px}"
            "input,button{width:100%;box-sizing:border-box;padding:9px;margin:5px 0;background:#141619;"
            "color:#ffb000;border:1px solid #664600;border-radius:4px;font-family:monospace}"
            ".btn{background:#ffb000;color:#0b0c10;font-weight:bold;cursor:pointer}"
            ".ap{display:flex;justify-content:space-between;text-align:left;cursor:pointer}"
            ".m{color:#996a00;font-size:12px}.ok{padding:8px;border:1px solid #39ff14;color:#39ff14;margin:8px 0}</style>"
            "</head><body><h2>PinhOS-Setup Wi-Fi</h2>"
            + msg_html
            + "<form method=POST action=/save>"
            "<label>SSID</label><input id=s name=ssid required maxlength=32 placeholder='Wi-Fi Name'>"
            "<label>Password</label><input name=password type=password maxlength=64 placeholder='WPA2 Password'>"
            "<label>Country (2-ltr, optional)</label><input name=country maxlength=2 value='"
            + _html_esc(cc)
            + "' placeholder='US / GB / PT'>"
            "<button class=btn type=submit>Save &amp; Connect STA</button></form>"
            "<p class=m>Nearby 2.4 GHz Networks (<a style='color:#00e5ff' href=/scan>Refresh</a>):</p>"
            + ap_html
            + "</body></html>"
        )

    def _save_credentials(self, ssid, password, country=""):
        ssid = str(ssid or "").strip()[:32]
        password = str(password or "")[:64]
        if not ssid:
            return False, "SSID required"
        ok_wf = True
        if self.wifi_mgr is not None:
            ok_wf = bool(self.wifi_mgr.save_network(ssid, password))
        ok_cfg = True
        if self.config is not None:
            cc = str(country or "").strip().upper()
            if len(cc) == 2 and cc != "XX" and ("A" <= cc[0] <= "Z") and ("A" <= cc[1] <= "Z"):
                ok_cfg = bool(self.config.set("wifi_country", cc, save_now=True))
            else:
                ok_cfg = bool(self.config.save())
        if not (ok_wf and ok_cfg):
            return False, "Save failed (>1KB or SD err)"
        self.pending_sta = (ssid, password)
        self.last_msg = "Saved: " + ssid[:18]
        _ap_log("SAVED ssid={} -> STA".format(ssid[:24]))
        if self.logger:
            try:
                self.logger.info("SOFTAP: Saved credentials for '{}', switching to STA".format(ssid[:24]))
            except Exception:
                pass
        return True, "Saved '{}'. Switching to STA...".format(ssid)

    def _handle_conn(self, conn):
        try:
            try:
                conn.settimeout(0.05)
            except Exception:
                conn.setblocking(False)
            buf = b""
            t0 = _ticks_ms()
            while len(buf) < 2048 and _ticks_diff(_ticks_ms(), t0) < 1200:
                try:
                    ch = conn.recv(512)
                    if not ch:
                        break
                    buf += ch
                    if b"\r\n\r\n" in buf:
                        hdr_end = buf.find(b"\r\n\r\n")
                        hdr_txt = buf[:hdr_end].decode("utf-8", "ignore")
                        clen = 0
                        for ln in hdr_txt.split("\r\n"):
                            if ln.lower().startswith("content-length:"):
                                try:
                                    clen = int(ln.split(":", 1)[1].strip())
                                except Exception:
                                    clen = 0
                        if len(buf) - (hdr_end + 4) >= clen:
                            break
                except OSError:
                    if b"\r\n\r\n" in buf:
                        hdr_end = buf.find(b"\r\n\r\n")
                        hdr_txt = buf[:hdr_end].decode("utf-8", "ignore")
                        if "content-length:" not in hdr_txt.lower():
                            break
                    self._pump()
                    time.sleep_ms(10) if hasattr(time, "sleep_ms") else time.sleep(0.01)
            if not buf:
                _ap_log("HTTP empty req (timeout)")
                return
            sep = buf.find(b"\r\n\r\n")
            head = (buf[:sep] if sep >= 0 else buf).decode("utf-8", "ignore")
            body = buf[sep + 4:] if sep >= 0 else b""
            req_line = head.split("\r\n", 1)[0].split(" ")
            method = req_line[0].upper() if len(req_line) >= 1 else "GET"
            path = (req_line[1] if len(req_line) >= 2 else "/").split("?", 1)[0]
            _ap_log("HTTP {} {}".format(method, path[:40]))

            if path in _CAPTIVE_PROBES:
                resp = "HTTP/1.1 302 Found\r\nLocation: http://{}/\r\nConnection: close\r\n\r\n".format(self.ip)
                self._send_all(conn, resp)
                return

            if method == "POST" and path == "/save":
                form = parse_form_urlencoded(body)
                ok, msg = self._save_credentials(
                    form.get("ssid", ""),
                    form.get("password", ""),
                    form.get("country", ""),
                )
                html = self._render_setup_html(notice=msg) if not ok else (
                    "<!doctype html><html><head><meta charset=utf-8>"
                    "<meta name=viewport content='width=device-width,initial-scale=1'>"
                    "<style>body{background:#0b0c10;color:#39ff14;font-family:monospace;padding:18px}</style>"
                    "</head><body><h3>PinhOS Wi-Fi Saved</h3><p>" + _html_esc(msg)
                    + "</p><p>You may close this window.</p></body></html>"
                )
                hdr = "HTTP/1.1 {} OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n".format(
                    200 if ok else 400, len(html.encode("utf-8"))
                )
                self._send_all(conn, hdr)
                self._send_all(conn, html)
                return

            if path == "/scan":
                if self.wifi_mgr is not None and not self.wifi_mgr.softap_active:
                    try:
                        self.wifi_mgr._cached_scan = self.wifi_mgr.scan()[:12]
                    except Exception:
                        pass
                resp = "HTTP/1.1 302 Found\r\nLocation: /\r\nConnection: close\r\n\r\n"
                self._send_all(conn, resp)
                return

            if path == "/" or path == "/index.html":
                html = self._render_setup_html()
                hdr = "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n".format(
                    len(html.encode("utf-8"))
                )
                self._send_all(conn, hdr)
                self._send_all(conn, html)
                return

            resp = "HTTP/1.1 302 Found\r\nLocation: http://{}/\r\nConnection: close\r\n\r\n".format(self.ip)
            self._send_all(conn, resp)
        except Exception as e:
            _ap_log("HTTP ERR: " + str(e)[:48])
        finally:
            self._pump()
            time.sleep_ms(20) if hasattr(time, "sleep_ms") else time.sleep(0.02)
            try:
                conn.close()
            except Exception:
                pass

    def step(self):
        """Non-blocking single tick for AP RX pump + DNS + HTTP captive portal."""
        if not self.running:
            return False
        if self.wifi_mgr is not None and hasattr(self.wifi_mgr, "poll_ap_rx"):
            self.wifi_mgr.poll_ap_rx()
        if self.dns is not None:
            self.dns.step(max_pkts=4)
        if self._srv is not None:
            try:
                conn, _addr = self._srv.accept()
                self._handle_conn(conn)
                return True
            except OSError:
                pass
        return False


def start_captive_portal(rs, wifi_mgr=None, cfg=None, logger=None, prescan=True, http_port=80, dns_port=53, enable_dns=True):
    """Bring up PinhOS-Setup SoftAP and start the transient CaptivePortal."""
    if wifi_mgr is None:
        from net.wifi import get_wifi_manager
        wifi_mgr = get_wifi_manager()
    cfg = cfg or (rs.get("config") if isinstance(rs, dict) else None)
    logger = logger or (rs.get("logger") if isinstance(rs, dict) else None)
    ok, msg = wifi_mgr.start_softap(prescan=prescan)
    if not ok:
        return False, msg
    info = wifi_mgr.softap_info()
    cp = CaptivePortal(
        wifi_mgr=wifi_mgr,
        config=cfg,
        logger=logger,
        ip=info["ip"],
        http_port=http_port,
        dns_port=dns_port,
        enable_dns=enable_dns,
    )
    try:
        cp.start()
    except Exception as e:
        wifi_mgr.stop_softap()
        return False, "Captive err: " + str(e)[:24]
    if isinstance(rs, dict):
        rs["captive_portal"] = cp
        rs["softap_active"] = True
    if logger:
        try:
            logger.info("SOFTAP: Started {} at http://{}".format(info["ssid"], info["ip"]))
        except Exception:
            pass
    return True, "SoftAP {} ({})".format(info["ssid"], info["ip"])


def stop_captive_portal(rs, wifi_mgr=None):
    """Stop CaptivePortal, tear down SoftAP, and purge transient module SRAM."""
    cp = rs.get("captive_portal") if isinstance(rs, dict) else None
    if isinstance(rs, dict):
        rs["captive_portal"] = None
        rs["softap_active"] = False
    if cp is not None:
        try:
            cp.stop()
        except Exception:
            pass
    if wifi_mgr is None:
        try:
            from net.wifi import get_wifi_manager
            wifi_mgr = get_wifi_manager()
        except Exception:
            wifi_mgr = None
    if wifi_mgr is not None:
        try:
            wifi_mgr.stop_softap()
        except Exception:
            pass
    gc.collect()
    return True, "SoftAP stopped"


def step_captive_portal(rs):
    """Step active CaptivePortal non-blockingly; returns pending_sta tuple or None."""
    cp = rs.get("captive_portal") if isinstance(rs, dict) else None
    if cp is None or not cp.running:
        return None
    cp.step()
    return cp.pending_sta
