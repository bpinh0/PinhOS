#!/usr/bin/env python3
"""
PinhOS Linux FHS Safe OTA Updater with Automatic Rollback (scripts/pinhos_ota.py)
Invoked on uConsole CM5 via `/usr/local/bin/pinhos-ota <check|apply|status|rollback>`.
Strictly Linux user-space (zero code added to RP2350 .uf2 or ESP32-S3 .bin builds).

Atomic swap guarantees:
  - Verifies SHA-256 checksum before staging
  - Extracts safely (blocks tar path traversal) into /var/lib/pinhos/ota/staging
  - Snapshots previous /opt/pinhos -> /var/lib/pinhos/ota/prev
  - Swaps /opt/pinhos atomically without touching /etc/pinhos, /var/lib/pinhos, or /home/<user>
  - Verifies post-swap health; automatically rolls back from /var/lib/pinhos/ota/prev on failure
  - Logs all check/apply/rollback events to /var/log/pinhos/ota.log
"""

import argparse
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from linux.fhs import FHSPaths


def compute_sha256(file_path):
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_sha256(file_path, expected_hex):
    exp = str(expected_hex or "").strip().lower()
    if len(exp) != 64:
        return False, "Invalid SHA-256 digest length"
    actual = compute_sha256(file_path)
    if not hmac.compare_digest(actual, exp):
        return False, f"SHA-256 mismatch (expected {exp[:12]}..., got {actual[:12]}...)"
    return True, actual


def _safe_extract_tar(tar_path, dest_dir):
    """Extract tar archive into dest_dir while blocking path traversal and symlinks escaping dest_dir."""
    dest_abs = os.path.abspath(dest_dir)
    with tarfile.open(tar_path, "r:*") as tf:
        members = tf.getmembers()
        for m in members:
            target = os.path.abspath(os.path.join(dest_abs, m.name))
            if not (target == dest_abs or target.startswith(dest_abs + os.sep)):
                raise ValueError(f"Unsafe tar member path: {m.name!r}")
            if m.issym() or m.islnk():
                link_target = os.path.abspath(os.path.join(os.path.dirname(target), m.linkname))
                if not (link_target == dest_abs or link_target.startswith(dest_abs + os.sep)):
                    raise ValueError(f"Unsafe tar symlink: {m.name!r} -> {m.linkname!r}")
        tf.extractall(dest_abs, members=members)

    # If GitHub-style single top-level directory archive, return that inner dir as payload root
    entries = [e for e in os.listdir(dest_abs) if not e.startswith(".")]
    if len(entries) == 1:
        only = os.path.join(dest_abs, entries[0])
        if os.path.isdir(only):
            return only
    return dest_abs


def _atomic_write_json(path, data):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
        f.flush()
    os.replace(tmp, path)


class LinuxOtaManager:
    """FHS-compliant atomic OTA updater with automatic rollback for uConsole CM5."""

    def __init__(self, root_prefix="", health_check_fn=None, service_restart_fn=None, dry_run=False):
        self.fhs = FHSPaths(root_prefix=root_prefix)
        self.health_check_fn = health_check_fn
        self.service_restart_fn = service_restart_fn
        self.dry_run = bool(dry_run)

    def _log(self, msg):
        try:
            os.makedirs(self.fhs.log_dir, exist_ok=True)
            ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            with open(self.fhs.ota_log, "a", encoding="utf-8") as f:
                f.write(f"[{ts}] {msg}\n")
        except Exception:
            pass

    def load_ota_conf(self):
        p = os.path.join(self.fhs.etc_dir, "ota.conf")
        defaults = {
            "channel": "stable",
            "repo": "bpinh0/PinhOS",
            "branch": "main",
            "manifest_url": "https://raw.githubusercontent.com/bpinh0/PinhOS/main/version.json",
            "service_modern": "pinhos-uconsole-modern.service",
            "service_classic": "pinhos-uconsole.service",
            "health_timeout_s": 12,
        }
        try:
            with open(p, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                defaults.update(loaded)
        except Exception:
            pass
        return defaults

    def get_installed_version(self):
        vp = os.path.join(self.fhs.opt_dir, "version.json")
        try:
            with open(vp, "r", encoding="utf-8") as f:
                data = json.load(f)
            return str(data.get("version", "0.0.0"))
        except Exception:
            return "0.0.0"

    def status(self):
        cur = {}
        try:
            with open(self.fhs.ota_current_json, "r", encoding="utf-8") as f:
                cur = json.load(f)
        except Exception:
            cur = {}
        return {
            "installed_version": self.get_installed_version(),
            "opt_dir": self.fhs.opt_dir,
            "has_rollback_snapshot": os.path.isdir(self.fhs.ota_prev_dir),
            "current_record": cur,
        }

    def check(self, manifest_url=None):
        conf = self.load_ota_conf()
        url = manifest_url or conf["manifest_url"]
        installed = self.get_installed_version()
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                remote = json.loads(resp.read().decode("utf-8"))
            remote_ver = str(remote.get("version", "0.0.0"))
            update_avail = remote_ver != installed
            rn = remote.get("release_notes") if isinstance(remote.get("release_notes"), (dict, list, str)) else {}
            self._log(f"CHECK installed={installed} remote={remote_ver} update={update_avail}")
            return {
                "ok": True,
                "installed_version": installed,
                "remote_version": remote_ver,
                "update_available": update_avail,
                "release_notes": rn,
                "manifest": remote,
            }
        except Exception as exc:
            self._log(f"CHECK_ERR {exc}")
            return {"ok": False, "installed_version": installed, "error": str(exc)}

    def _restart_services(self):
        if self.service_restart_fn is not None:
            return bool(self.service_restart_fn())
        if self.dry_run or not shutil.which("systemctl"):
            return True
        conf = self.load_ota_conf()
        for svc in (conf["service_modern"], conf["service_classic"]):
            try:
                is_act = subprocess.run(["systemctl", "is-active", "--quiet", svc], timeout=5)
                if is_act.returncode == 0:
                    subprocess.run(["systemctl", "restart", svc], check=True, timeout=15)
            except Exception:
                return False
        return True

    def _verify_health(self):
        if self.health_check_fn is not None:
            return bool(self.health_check_fn(self.fhs.opt_dir))
        # Default sanity check: core entrypoints exist inside /opt/pinhos
        return (
            os.path.isfile(os.path.join(self.fhs.opt_dir, "main.py"))
            and os.path.isfile(os.path.join(self.fhs.opt_dir, "version.json"))
        )

    def rollback(self, reason="manual"):
        """Restore previous /opt/pinhos snapshot from /var/lib/pinhos/ota/prev."""
        if not os.path.isdir(self.fhs.ota_prev_dir):
            self._log(f"ROLLBACK_FAILED no snapshot in {self.fhs.ota_prev_dir}")
            return {"ok": False, "error": "No previous snapshot available for rollback"}

        failed_dir = self.fhs.opt_dir + ".failed"
        try:
            if os.path.exists(failed_dir):
                shutil.rmtree(failed_dir, ignore_errors=True)
            if os.path.exists(self.fhs.opt_dir):
                os.replace(self.fhs.opt_dir, failed_dir)
            os.replace(self.fhs.ota_prev_dir, self.fhs.opt_dir)
            if os.path.exists(failed_dir):
                shutil.rmtree(failed_dir, ignore_errors=True)
            self._restart_services()
            ver = self.get_installed_version()
            _atomic_write_json(self.fhs.ota_current_json, {
                "version": ver,
                "status": "rolled_back",
                "reason": str(reason),
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            self._log(f"ROLLBACK_OK version={ver} reason={reason}")
            return {"ok": True, "version": ver, "reason": str(reason)}
        except Exception as exc:
            self._log(f"ROLLBACK_ERR {exc}")
            return {"ok": False, "error": str(exc)}

    def apply(self, tarball_path, expected_sha256):
        """
        Verify SHA-256, stage in /var/lib/pinhos/ota/staging, snapshot /opt/pinhos -> /var/lib/pinhos/ota/prev,
        atomically swap /opt/pinhos, restart service, and verify health (auto-rolling back on failure).
        """
        self.fhs.ensure_dirs()
        ok_hash, hash_info = verify_sha256(tarball_path, expected_sha256)
        if not ok_hash:
            self._log(f"APPLY_REJECT {hash_info}")
            return {"ok": False, "error": hash_info, "rolled_back": False}

        # Clean staging directory and extract safely
        if os.path.exists(self.fhs.ota_staging_dir):
            shutil.rmtree(self.fhs.ota_staging_dir)
        os.makedirs(self.fhs.ota_staging_dir, exist_ok=True)
        try:
            staged_root = _safe_extract_tar(tarball_path, self.fhs.ota_staging_dir)
        except Exception as exc:
            self._log(f"APPLY_EXTRACT_ERR {exc}")
            return {"ok": False, "error": str(exc), "rolled_back": False}

        # Prepare sibling temp dir beside /opt/pinhos for atomic os.replace()
        new_opt = self.fhs.opt_dir + ".new"
        if os.path.exists(new_opt):
            shutil.rmtree(new_opt)
        shutil.copytree(staged_root, new_opt)

        # Snapshot current /opt/pinhos -> /var/lib/pinhos/ota/prev
        if os.path.exists(self.fhs.ota_prev_dir):
            shutil.rmtree(self.fhs.ota_prev_dir)
        if os.path.isdir(self.fhs.opt_dir):
            shutil.copytree(self.fhs.opt_dir, self.fhs.ota_prev_dir)

        old_opt = self.fhs.opt_dir + ".old"
        if os.path.exists(old_opt):
            shutil.rmtree(old_opt)

        try:
            if os.path.exists(self.fhs.opt_dir):
                os.replace(self.fhs.opt_dir, old_opt)
            os.replace(new_opt, self.fhs.opt_dir)
            if os.path.exists(old_opt):
                shutil.rmtree(old_opt, ignore_errors=True)
        except Exception as exc:
            self._log(f"APPLY_SWAP_ERR {exc}")
            rb = self.rollback(reason=f"swap_error:{exc}")
            return {"ok": False, "error": str(exc), "rolled_back": bool(rb.get("ok"))}

        # Restart service and verify health; roll back automatically on failure
        svc_ok = self._restart_services()
        health_ok = self._verify_health() if svc_ok else False
        if not (svc_ok and health_ok):
            reason = "service_restart_failed" if not svc_ok else "health_check_failed"
            self._log(f"APPLY_UNHEALTHY reason={reason} -> rolling back")
            rb = self.rollback(reason=reason)
            return {
                "ok": False,
                "error": reason,
                "rolled_back": bool(rb.get("ok")),
                "version": self.get_installed_version(),
            }

        new_ver = self.get_installed_version()
        _atomic_write_json(self.fhs.ota_current_json, {
            "version": new_ver,
            "sha256": hash_info,
            "status": "applied",
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
        shutil.rmtree(self.fhs.ota_staging_dir, ignore_errors=True)
        os.makedirs(self.fhs.ota_staging_dir, exist_ok=True)
        self._log(f"APPLY_OK version={new_ver} sha256={hash_info[:12]}")
        return {"ok": True, "version": new_ver, "sha256": hash_info, "rolled_back": False}


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="pinhos-ota", description="PinhOS uConsole CM5 Safe Atomic OTA Updater")
    p.add_argument("--root-prefix", default="", help="Optional FHS root prefix (for testing)")
    p.add_argument("--dry-run", action="store_true", help="Do not restart systemd services")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show installed version and rollback snapshot status")
    sub.add_parser("check", help="Check remote manifest for newer PinhOS version")
    p_app = sub.add_parser("apply", help="Verify SHA-256 and atomically apply a release tarball")
    p_app.add_argument("--tarball", required=True, help="Path to local release .tar.gz archive")
    p_app.add_argument("--sha256", required=True, help="Expected 64-char hex SHA-256 digest")
    sub.add_parser("rollback", help="Roll back /opt/pinhos to /var/lib/pinhos/ota/prev")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    mgr = LinuxOtaManager(root_prefix=args.root_prefix, dry_run=args.dry_run)
    if args.cmd == "status":
        res = mgr.status()
    elif args.cmd == "check":
        res = mgr.check()
    elif args.cmd == "apply":
        res = mgr.apply(args.tarball, args.sha256)
    elif args.cmd == "rollback":
        res = mgr.rollback(reason="cli")
    else:
        res = {"ok": False, "error": "Unknown command"}
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
