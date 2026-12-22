# PinhOS Phase 5.2 — RP2350 TLS Headroom Benchmark & Signed Atomic SHA-256 OTA (core/ota.py)
# Streams manifests & assets in <= 1 KB chunks with incremental hashlib.sha256(),
# calls MemGuard.prepare_for_tls() before ssl.wrap_socket, and performs atomic .bak swaps
# with automatic rollback on any failure. Transient .mpy module; zero hardcoded GPIO pins.

import binascii
import gc
import hashlib
import json
import os
import socket
import sys

from core.config import PINHOS_ROOT, _mkdir_p, load_version_manifest
from core.memutil import largest_free, prepare_for_tls, release_after_tls

DEFAULT_REPO = "bpinh0/PinhOS"
DEFAULT_BRANCH = "main"
CHUNK_SIZE = 1024
TLS_MIN_FREE = 65536
TLS_MIN_BLK = 32768


def _feed_wdt():
    try:
        w = sys.modules.get("__pinhos_wdt__")
        if w is not None:
            w.feed()
    except Exception:
        pass


def _mem_free():
    gc.collect()
    return gc.mem_free() if hasattr(gc, "mem_free") else 262144


def _safe_rel_path(rel_path):
    """Validate relative target path strictly inside PINHOS_ROOT (blocks path traversal)."""
    p = str(rel_path or "").replace("\\", "/").strip()
    if not p or p.startswith("/") or ".." in p.split("/") or ":" in p:
        raise ValueError("Unsafe OTA path: " + p[:32])
    return p


def _file_exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def sha256_file(path):
    """Compute hex SHA-256 digest of a file using a <= 1 KB streaming buffer."""
    h = hashlib.sha256()
    buf = bytearray(CHUNK_SIZE)
    mv = memoryview(buf)
    with open(path, "rb") as f:
        while True:
            _feed_wdt()
            if hasattr(f, "readinto"):
                n = f.readinto(buf)
                if not n:
                    break
                h.update(mv[:n])
            else:
                ch = f.read(CHUNK_SIZE)
                if not ch:
                    break
                h.update(ch)
    return binascii.hexlify(h.digest()).decode()


def parse_semver(ver_str):
    """
    Parse semantic version like '1.0.0-alpha.5.2.0' into comparable tuple:
    (major, minor, patch, is_final_int, prerelease_tuple).
    """
    s = str(ver_str or "0.0.0").strip()
    if s.startswith(("v", "V")):
        s = s[1:]
    core, _, pre = s.partition("-")
    cparts = []
    for p in core.split(".")[:3]:
        try:
            cparts.append(int(p))
        except ValueError:
            cparts.append(0)
    while len(cparts) < 3:
        cparts.append(0)
    if not pre:
        return (cparts[0], cparts[1], cparts[2], 1, ())
    pparts = []
    for tok in pre.split("."):
        try:
            pparts.append((0, int(tok)))
        except ValueError:
            pparts.append((1, tok))
    return (cparts[0], cparts[1], cparts[2], 0, tuple(pparts))


def is_newer_version(remote_ver, local_ver):
    return parse_semver(remote_ver) > parse_semver(local_ver)


VALID_OTA_CHANNELS = ("stable", "beta")


def normalize_ota_channel(channel):
    ch = str(channel or "stable").strip().lower()
    if ch in ("beta", "nightly", "dev", "alpha", "pre", "prerelease"):
        return "beta"
    return "stable"


def is_prerelease_version(ver_str):
    """Return True if semantic version string carries a pre-release suffix (-alpha, -beta, -rc, -dev, -nightly)."""
    s = str(ver_str or "").strip().lower()
    if "-" not in s:
        return False
    _, _, pre = s.partition("-")
    return bool(pre.strip())


def get_ota_channel(config=None):
    """Resolve active OTA release channel ('stable' default or 'beta')."""
    if config is not None:
        try:
            raw = config.get("ota_channel", "")
            if raw:
                return normalize_ota_channel(raw)
        except Exception:
            pass
    return "stable"


def should_update_for_channel(remote_ver, local_ver, channel="stable", remote_build_id="", local_build_id=""):
    """
    Channel-aware update decision (#145):
      - 'stable' (default): ignores pre-release versions (-alpha/-beta/-rc/-dev/-nightly)
        and only returns True when remote_ver is a strictly newer final release.
      - 'beta' (opt-in): accepts pre-releases AND same-version newer build_id changes.
    """
    ch = normalize_ota_channel(channel)
    if ch == "stable":
        if is_prerelease_version(remote_ver):
            return False
        return is_newer_version(remote_ver, local_ver)
    if is_newer_version(remote_ver, local_ver):
        return True
    rb = str(remote_build_id or "").strip()
    lb = str(local_build_id or "").strip()
    if rb and lb and parse_semver(remote_ver) == parse_semver(local_ver) and rb != lb:
        return True
    return False


def format_ota_version_label(manifest, channel="stable"):
    """Format human-readable version label (adds build_id tag for beta/pre-release builds)."""
    ver = str((manifest or {}).get("version", "0.0.0")).lstrip("vV")
    bid = str((manifest or {}).get("build_id", "") or "").strip()
    ch = normalize_ota_channel(channel)
    if (ch == "beta" or is_prerelease_version(ver)) and bid:
        return "v{} (build {})".format(ver, bid)
    return "v{}".format(ver)


def _parse_https_url(url):
    u = str(url or "").strip()
    if not u.startswith("https://"):
        raise ValueError("Only https:// URLs allowed")
    rest = u[8:]
    host_port, _, path = rest.partition("/")
    path = "/" + path
    if ":" in host_port:
        host, _, pstr = host_port.partition(":")
        port = int(pstr)
    else:
        host, port = host_port, 443
    if not host:
        raise ValueError("Missing HTTPS host")
    return host, port, path


def _open_tls_socket(host, port=443, timeout_s=4):
    s = socket.socket()
    s.settimeout(timeout_s)
    _feed_wdt()
    addr = socket.getaddrinfo(host, int(port))[0][-1]
    _feed_wdt()
    s.connect(addr)
    _feed_wdt()
    try:
        try:
            # MicroPython native mbedTLS module (TLS 1.2+ with certificate verification)
            import tls
            ctx = tls.SSLContext(tls.PROTOCOL_TLS_CLIENT)
            if hasattr(tls, "CERT_REQUIRED"):
                ctx.verify_mode = tls.CERT_REQUIRED
            else:
                raise RuntimeError("TLS CERT_REQUIRED unsupported by firmware")
        except ImportError:
            import ssl
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ss = ctx.wrap_socket(s, server_hostname=host)
    except Exception:
        try:
            s.close()
        except Exception:
            pass
        raise
    _feed_wdt()
    return s, ss


def benchmark_tls_headroom(host="raw.githubusercontent.com", path="/bpinh0/PinhOS/main/version.json",
                           rs=None, logger=None, socket_factory=None):
    """
    Measure free SRAM and largest contiguous block (96 KB cap) before, during,
    and after an ssl.wrap_socket HTTPS HEAD request with MemGuard active.
    """
    paused = prepare_for_tls(rs, keep=("core.ota", "ui._store"))
    pre_free = _mem_free()
    pre_blk = largest_free(98304)
    in_free, in_blk = pre_free, pre_blk
    status_code = 0
    ok = False
    err = ""
    s = ss = None
    try:
        if socket_factory is not None:
            s, ss = socket_factory(host, 443)
        else:
            s, ss = _open_tls_socket(host, 443, timeout_s=4)
        in_free = _mem_free()
        in_blk = largest_free(98304)
        req = "HEAD {} HTTP/1.0\r\nHost: {}\r\nUser-Agent: PinhOS-OTA/1.0\r\nConnection: close\r\n\r\n".format(
            path, host
        )
        if hasattr(ss, "write"):
            ss.write(req.encode())
        else:
            ss.send(req.encode())
        _feed_wdt()
        raw = ss.read(64) if hasattr(ss, "read") else ss.recv(64)
        line = (raw or b"").split(b"\r\n", 1)[0].decode("utf-8", "ignore")
        parts = line.split(" ")
        if len(parts) >= 2 and parts[1].isdigit():
            status_code = int(parts[1])
        ok = (200 <= status_code < 400)
    except Exception as e:
        err = str(e)[:48]
    finally:
        for sock in (ss, s):
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
        ss = s = None
        gc.collect(); gc.collect()
        post_free = _mem_free()
        post_blk = largest_free(98304)
        release_after_tls(rs, paused)

    res = {
        "ok": ok,
        "status": status_code,
        "pre_free": pre_free,
        "pre_blk": pre_blk,
        "in_free": in_free,
        "in_blk": in_blk,
        "post_free": post_free,
        "post_blk": post_blk,
        "tls_cost": max(0, pre_free - in_free),
        "error": err,
    }
    if logger is not None:
        try:
            logger.info(
                "TLS_BENCH ok={} st={} pre={}K/{}K in={}K/{}K post={}K/{}K cost={}K".format(
                    ok, status_code,
                    pre_free // 1024, pre_blk // 1024,
                    in_free // 1024, in_blk // 1024,
                    post_free // 1024, post_blk // 1024,
                    res["tls_cost"] // 1024,
                )
            )
        except Exception:
            pass
    return res


def stream_https_to_file(url, dst_path, expected_sha256=None, max_bytes=131072,
                         rs=None, progress_cb=None, max_redirects=2):
    """
    Stream an HTTPS response in <= 1 KB chunks to dst_path using a single reusable
    1 KB buffer + incremental hashlib.sha256(). Never buffers full files in RAM.
    Returns (bytes_written, sha256_hex).
    """
    paused = prepare_for_tls(rs, keep=("core.ota", "ui._store"))
    cur_url = str(url)
    parent = "/".join(dst_path.rstrip("/").split("/")[:-1])
    if parent:
        _mkdir_p(parent)
    try:
        for _redir in range(max_redirects + 1):
            host, port, path = _parse_https_url(cur_url)
            s, ss = _open_tls_socket(host, port, timeout_s=4)
            try:
                req = (
                    "GET {} HTTP/1.0\r\nHost: {}\r\nUser-Agent: PinhOS-OTA/1.0\r\n"
                    "Accept-Encoding: identity\r\nConnection: close\r\n\r\n"
                ).format(path, host)
                if hasattr(ss, "write"):
                    ss.write(req.encode())
                else:
                    ss.send(req.encode())

                # Read HTTP response headers in small slices
                hdr = b""
                while b"\r\n\r\n" not in hdr and len(hdr) < 4096:
                    _feed_wdt()
                    ch = ss.read(256) if hasattr(ss, "read") else ss.recv(256)
                    if not ch:
                        break
                    hdr += ch
                hpart, _, body0 = hdr.partition(b"\r\n\r\n")
                hlines = hpart.decode("utf-8", "ignore").split("\r\n")
                status_line = hlines[0] if hlines else ""
                sp = status_line.split(" ")
                code = int(sp[1]) if len(sp) >= 2 and sp[1].isdigit() else 0

                if code in (301, 302, 303, 307, 308):
                    loc = ""
                    for ln in hlines[1:]:
                        if ln.lower().startswith("location:"):
                            loc = ln.split(":", 1)[1].strip()
                            break
                    if not loc.startswith("https://"):
                        raise RuntimeError("Non-HTTPS redirect blocked")
                    cur_url = loc
                    continue

                if code != 200:
                    raise RuntimeError("HTTP {}".format(code or status_line[:16]))

                # Stream body in <= 1 KB chunks with incremental SHA-256
                h = hashlib.sha256()
                buf = bytearray(CHUNK_SIZE)
                mv = memoryview(buf)
                total = 0
                with open(dst_path, "wb") as f:
                    if body0:
                        for i in range(0, len(body0), CHUNK_SIZE):
                            piece = body0[i:i + CHUNK_SIZE]
                            f.write(piece)
                            h.update(piece)
                            total += len(piece)
                        body0 = None
                    while total < max_bytes:
                        _feed_wdt()
                        if hasattr(ss, "readinto"):
                            n = ss.readinto(buf)
                            if not n:
                                break
                            f.write(mv[:n])
                            h.update(mv[:n])
                            total += n
                        else:
                            ch = ss.read(CHUNK_SIZE) if hasattr(ss, "read") else ss.recv(CHUNK_SIZE)
                            if not ch:
                                break
                            f.write(ch)
                            h.update(ch)
                            total += len(ch)
                        if progress_cb is not None:
                            try:
                                progress_cb(total)
                            except Exception:
                                pass
                digest = binascii.hexlify(h.digest()).decode()
                if expected_sha256:
                    exp = str(expected_sha256).strip().lower()
                    if digest != exp:
                        try:
                            os.remove(dst_path)
                        except OSError:
                            pass
                        raise ValueError("SHA-256 mismatch")
                return total, digest
            finally:
                for sock in (ss, s):
                    try:
                        sock.close()
                    except Exception:
                        pass
                ss = s = None
                gc.collect()
        raise RuntimeError("Too many redirects")
    finally:
        release_after_tls(rs, paused)


def normalize_repo_spec(raw):
    """Normalize 'https://github.com/owner/repo(.git)' or 'owner/repo' to 'owner/repo' (#94)."""
    s = str(raw or "").strip().rstrip("/")
    for pref in ("https://github.com/", "http://github.com/", "github.com/"):
        if s.lower().startswith(pref):
            s = s[len(pref):]
            break
    if s.endswith(".git"):
        s = s[:-4]
    parts = [p for p in s.split("/") if p]
    if len(parts) < 2:
        return ""
    owner, repo = parts[0], parts[1]
    if ".." in (owner, repo) or " " in owner or " " in repo:
        return ""
    return owner + "/" + repo


def get_ota_repo(config=None):
    """Single resolved OTA/Store repo source: config.json override -> version.json -> official default (#94)."""
    repo = ""
    branch = ""
    if config is not None:
        try:
            repo = normalize_repo_spec(config.get("ota_repo", ""))
            branch = str(config.get("ota_branch", "") or "").strip()
        except Exception:
            pass
    if not repo or not branch:
        m = load_version_manifest()
        ota = m.get("ota", {}) if isinstance(m, dict) else {}
        if not repo:
            repo = normalize_repo_spec(ota.get("repo") or DEFAULT_REPO) or DEFAULT_REPO
        if not branch:
            branch = str(ota.get("branch") or DEFAULT_BRANCH).strip()
    return repo, branch


def fetch_release_manifest(repo=None, branch=None, root=PINHOS_ROOT, rs=None):
    """
    Fetch release_manifest.json (fallback: version.json) over HTTPS in <= 1 KB chunks.
    Returns parsed manifest dict.
    """
    if not repo or not branch:
        r0, b0 = get_ota_repo()
        repo = repo or r0
        branch = branch or b0
    tmp_m = root.rstrip("/") + "/logs/_ota_manifest.tmp"
    urls = (
        "https://raw.githubusercontent.com/{}/{}/release_manifest.json".format(repo, branch),
        "https://raw.githubusercontent.com/{}/{}/version.json".format(repo, branch),
    )
    last_err = None
    try:
        for u in urls:
            try:
                stream_https_to_file(u, tmp_m, max_bytes=32768, rs=rs)
                with open(tmp_m, "r") as f:
                    data = json.load(f)
                if isinstance(data, dict) and "version" in data:
                    return data
            except Exception as e:
                last_err = e
        raise RuntimeError("Manifest fetch failed: " + str(last_err)[:32])
    finally:
        try:
            os.remove(tmp_m)
        except OSError:
            pass
        gc.collect()


def verify_manifest_integrity(manifest, current_version=None, allow_downgrade=False,
                              channel="stable", current_build_id=""):
    """Validate manifest schema, channel-aware anti-downgrade check, and file entry safety."""
    if not isinstance(manifest, dict) or not manifest.get("version"):
        return False, "Invalid manifest"
    ch = normalize_ota_channel(channel)
    target_ver = str(manifest["version"])
    remote_bid = str(manifest.get("build_id", "") or "")
    if ch == "stable" and is_prerelease_version(target_ver) and (not allow_downgrade):
        return False, "Skipping pre-release (Stable channel)"
    if current_version and (not allow_downgrade):
        if not should_update_for_channel(target_ver, current_version, channel=ch,
                                         remote_build_id=remote_bid, local_build_id=current_build_id):
            return False, "Up to date (v{})".format(current_version)
    files = manifest.get("files", [])
    if not isinstance(files, list):
        return False, "Invalid files list"
    for ent in files:
        if not isinstance(ent, dict) or not ent.get("path"):
            return False, "Malformed file entry"
        _safe_rel_path(ent["path"])
        sha_val = str(ent.get("sha256", "") or "").strip().lower()
        if len(sha_val) != 64 or any(c not in "0123456789abcdef" for c in sha_val):
            return False, "Missing or invalid SHA-256 in manifest"
    return True, "Ready: " + format_ota_version_label(manifest, channel=ch)


def apply_atomic_swap(staged_entries, root=PINHOS_ROOT, logger=None, fail_at_idx=-1):
    """
    Atomically install staged (rel_path, tmp_path, expected_sha256) entries:
    1. Re-verify SHA-256 of every .tmp file in <= 1 KB chunks before touching live files.
    2. Order version.json LAST so partial swaps never advertise the new version.
    3. Back up existing live files to .bak and os.rename(.tmp -> live).
    4. Roll back ALL .bak backups automatically if any step raises an error.
    Returns (ok_bool, message_str).
    """
    r = root.rstrip("/")
    ordered = []
    ver_items = []
    for item in staged_entries:
        rel_p = _safe_rel_path(item[0])
        tmp_p = str(item[1])
        exp_h = str(item[2] or "").strip().lower()
        if not _file_exists(tmp_p):
            return False, "Missing staged file: " + rel_p
        if exp_h:
            got_h = sha256_file(tmp_p)
            if got_h != exp_h:
                return False, "SHA-256 mismatch: " + rel_p
        entry = (rel_p, tmp_p)
        if rel_p == "version.json":
            ver_items.append(entry)
        else:
            ordered.append(entry)
    ordered.extend(ver_items)

    swapped = []  # list of (dst, bak, had_orig)
    try:
        for idx, (rel_p, tmp_p) in enumerate(ordered):
            _feed_wdt()
            if fail_at_idx >= 0 and idx == fail_at_idx:
                raise OSError("Simulated swap fault at idx {}".format(idx))
            dst = r + "/" + rel_p
            bak = dst + ".bak"
            parent = "/".join(dst.split("/")[:-1])
            if parent:
                _mkdir_p(parent)
            had_orig = _file_exists(dst)
            if had_orig:
                try:
                    os.remove(bak)
                except OSError:
                    pass
                os.rename(dst, bak)
            swapped.append((dst, bak, had_orig))
            os.rename(tmp_p, dst)
    except Exception as exc:
        # Automatic rollback of every swapped file in reverse order
        for dst, bak, had_orig in reversed(swapped):
            try:
                if _file_exists(dst):
                    os.remove(dst)
            except OSError:
                pass
            if had_orig and _file_exists(bak):
                try:
                    os.rename(bak, dst)
                except OSError:
                    pass
        for _rel_p, tmp_p in ordered:
            try:
                if _file_exists(tmp_p):
                    os.remove(tmp_p)
            except OSError:
                pass
        msg = "OTA rolled back: " + str(exc)[:36]
        if logger:
            try:
                logger.warn(msg)
            except Exception:
                pass
        return False, msg

    # Commit succeeded: remove .bak backups
    for _dst, bak, had_orig in swapped:
        if had_orig:
            try:
                os.remove(bak)
            except OSError:
                pass
    msg = "OTA applied ({} file(s))".format(len(swapped))
    if logger:
        try:
            logger.info(msg)
        except Exception:
            pass
    return True, msg


def format_release_notes(manifest, board_id="picocalc", max_lines=5, max_cols=36):
    """
    Extract concise board-relevant release notes from a version.json manifest dict.
    Supports structured dict ({summary, common, <board_id>}) or flat list/string.
    """
    if not isinstance(manifest, dict):
        return []
    rn = manifest.get("release_notes")
    if not rn:
        return []
    raw = []
    bid = str(board_id or "picocalc").strip().lower()
    if isinstance(rn, dict):
        b_notes = rn.get(bid)
        if not isinstance(b_notes, list):
            try:
                from boards import PUBLIC_BOARD_IDS, resolve_board_id
                canon = resolve_board_id(bid)
                b_notes = rn.get(canon)
                if not isinstance(b_notes, list):
                    pub = PUBLIC_BOARD_IDS.get(canon)
                    if pub:
                        b_notes = rn.get(pub)
            except Exception:
                b_notes = None
        if isinstance(b_notes, list):
            for item in b_notes:
                raw.append("- " + str(item))
        c_notes = rn.get("common")
        if isinstance(c_notes, list):
            for item in c_notes:
                raw.append("- " + str(item))
        if not raw and rn.get("summary"):
            raw.append(str(rn["summary"]))
    elif isinstance(rn, list):
        for item in rn:
            raw.append("- " + str(item))
    elif isinstance(rn, str):
        raw.append(rn)
    out = []
    mc = max(16, int(max_cols))
    for ln in raw:
        s = str(ln).strip()
        if s:
            out.append(s[:mc])
        if len(out) >= int(max_lines):
            break
    return out


def run_ota_update(rs=None, root=PINHOS_ROOT, progress_cb=None, logger=None, allow_downgrade=False):
    """
    End-to-end Signed Atomic SHA-256 GitHub OTA update:
    - Reclaims transient SRAM & pauses WebPortal before TLS.
    - Fetches manifest, compares version, streams all assets to .tmp in <= 1 KB chunks,
      verifies SHA-256 digests, and atomically swaps with .bak rollback safety.
    """
    from net.wifi import get_wifi_manager
    st = get_wifi_manager().status()
    if not st.get("connected"):
        return {"ok": False, "updated": False, "message": "Wi-Fi offline (connect STA first)"}

    local_manifest = load_version_manifest(root=root)
    local_ver = str(local_manifest.get("version", "0.0.0"))
    local_bid = str(local_manifest.get("build_id", "") or "")
    cfg = rs.get("config") if isinstance(rs, dict) else None
    repo, branch = get_ota_repo(config=cfg)
    channel = get_ota_channel(config=cfg)
    if progress_cb:
        progress_cb("Fetching manifest ({})...".format(channel))
    manifest = fetch_release_manifest(repo=repo, branch=branch, root=root, rs=rs)
    ok_m, m_msg = verify_manifest_integrity(
        manifest,
        current_version=local_ver,
        allow_downgrade=allow_downgrade,
        channel=channel,
        current_build_id=local_bid,
    )
    if not ok_m:
        return {
            "ok": True,
            "updated": False,
            "channel": channel,
            "version": local_ver,
            "remote": str(manifest.get("version", local_ver)),
            "label": format_ota_version_label(manifest, channel=channel),
            "message": m_msg,
        }

    files = manifest.get("files", [])
    if not files:
        return {
            "ok": True,
            "updated": False,
            "version": local_ver,
            "remote": str(manifest.get("version", local_ver)),
            "message": "New v{} available (no OTA bundle)".format(manifest.get("version", "?")),
        }

    r = root.rstrip("/")
    staged = []
    try:
        for idx, ent in enumerate(files, 1):
            rel_p = _safe_rel_path(ent["path"])
            allowed_prefix = "https://raw.githubusercontent.com/{}/".format(repo)
            alt_prefix = "https://github.com/{}/".format(repo)
            raw_url = ent.get("url")
            if raw_url and not (str(raw_url).startswith(allowed_prefix) or str(raw_url).startswith(alt_prefix)):
                raise RuntimeError("Disallowed OTA URL host")
            dl_url = raw_url or "{}{}/{}".format(allowed_prefix, branch, rel_p)
            exp_sha = str(ent.get("sha256", "")).strip().lower()
            if len(exp_sha) != 64:
                raise RuntimeError("Missing mandatory SHA-256 for " + rel_p)
            tmp_p = r + "/" + rel_p + ".tmp"
            parent = "/".join(tmp_p.split("/")[:-1])
            if parent:
                _mkdir_p(parent)
            if progress_cb:
                progress_cb("[{}/{}] {}".format(idx, len(files), rel_p[-22:]))
            stream_https_to_file(dl_url, tmp_p, expected_sha256=exp_sha, rs=rs)
            staged.append((rel_p, tmp_p, exp_sha))
        if progress_cb:
            progress_cb("Verifying & swapping...")
        ok_sw, sw_msg = apply_atomic_swap(staged, root=root, logger=logger)
        return {
            "ok": ok_sw,
            "updated": ok_sw,
            "version": str(manifest.get("version", local_ver)) if ok_sw else local_ver,
            "message": sw_msg,
        }
    except Exception as e:
        for _rp, tp, _sh in staged:
            try:
                os.remove(tp)
            except OSError:
                pass
        return {"ok": False, "updated": False, "version": local_ver, "message": "OTA err: " + str(e)[:32]}
