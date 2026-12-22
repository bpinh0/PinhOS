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
import fnmatch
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

# Hardware-critical CM5 packages automatically held before Debian security upgrades
HELD_HW_PATTERNS = (
    "linux-image-*",
    "linux-headers-*",
    "raspi-firmware",
    "raspberrypi-kernel*",
    "raspberrypi-bootloader*",
    "clockworkpi-*",
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from core.ota import (
    format_ota_version_label,
    is_prerelease_version,
    normalize_ota_channel,
    should_update_for_channel,
)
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
            if m.isdev() or m.isfifo():
                raise ValueError(f"Unsafe special tar member: {m.name!r}")
            target = os.path.abspath(os.path.join(dest_abs, m.name))
            if not (target == dest_abs or target.startswith(dest_abs + os.sep)):
                raise ValueError(f"Unsafe tar member path: {m.name!r}")
            if m.issym() or m.islnk():
                link_target = os.path.abspath(os.path.join(os.path.dirname(target), m.linkname))
                if not (link_target == dest_abs or link_target.startswith(dest_abs + os.sep)):
                    raise ValueError(f"Unsafe tar symlink: {m.name!r} -> {m.linkname!r}")
        try:
            tf.extractall(dest_abs, members=members, filter="data")
        except TypeError:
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

    def __init__(
        self,
        root_prefix="",
        health_check_fn=None,
        service_restart_fn=None,
        cmd_runner=None,
        dry_run=False,
    ):
        self.fhs = FHSPaths(root_prefix=root_prefix)
        self.health_check_fn = health_check_fn
        self.service_restart_fn = service_restart_fn
        self.cmd_runner = cmd_runner
        self.dry_run = bool(dry_run)
        self.apt_snapshot_path = os.path.join(self.fhs.ota_dir, "apt_pre_upgrade.json")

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

    def get_installed_manifest(self):
        vp = os.path.join(self.fhs.opt_dir, "version.json")
        try:
            with open(vp, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}

    def get_installed_version(self):
        return str(self.get_installed_manifest().get("version", "0.0.0"))

    def get_installed_build_id(self):
        return str(self.get_installed_manifest().get("build_id", "") or "")

    def set_channel(self, channel):
        ch = normalize_ota_channel(channel)
        conf = self.load_ota_conf()
        conf["channel"] = ch
        p = os.path.join(self.fhs.etc_dir, "ota.conf")
        try:
            _atomic_write_json(p, conf)
            self._log(f"CHANNEL_SET channel={ch}")
            return {"ok": True, "channel": ch, "path": p}
        except Exception as exc:
            return {"ok": False, "channel": ch, "error": str(exc)}

    def status(self):
        cur = {}
        try:
            with open(self.fhs.ota_current_json, "r", encoding="utf-8") as f:
                cur = json.load(f)
        except Exception:
            cur = {}
        conf = self.load_ota_conf()
        return {
            "installed_version": self.get_installed_version(),
            "installed_build_id": self.get_installed_build_id(),
            "channel": normalize_ota_channel(conf.get("channel", "stable")),
            "opt_dir": self.fhs.opt_dir,
            "has_rollback_snapshot": os.path.isdir(self.fhs.ota_prev_dir),
            "has_apt_snapshot": os.path.isfile(self.apt_snapshot_path),
            "current_record": cur,
        }

    def check(self, manifest_url=None, channel=None, opener=None):
        conf = self.load_ota_conf()
        ch = normalize_ota_channel(channel if channel is not None else conf.get("channel", "stable"))
        url = manifest_url or conf["manifest_url"]
        installed = self.get_installed_version()
        installed_bid = self.get_installed_build_id()
        fetch = opener or urllib.request.urlopen
        try:
            remote = None
            if ch == "stable" and not manifest_url:
                # Prefer official non-prerelease GitHub release tag when reachable
                repo = conf.get("repo", "bpinh0/PinhOS")
                api_url = f"https://api.github.com/repos/{repo}/releases/latest"
                try:
                    req = urllib.request.Request(api_url, headers={"User-Agent": "PinhOS-OTA/1.1"})
                    with fetch(req, timeout=8) as r_rel:
                        rel_data = json.loads(r_rel.read().decode("utf-8"))
                    tag = str(rel_data.get("tag_name") or "").strip()
                    if tag and not rel_data.get("prerelease", False):
                        tag_url = f"https://raw.githubusercontent.com/{repo}/{tag}/version.json"
                        with fetch(tag_url, timeout=8) as r_man:
                            remote = json.loads(r_man.read().decode("utf-8"))
                except Exception:
                    remote = None
            if remote is None:
                with fetch(url, timeout=10) as resp:
                    remote = json.loads(resp.read().decode("utf-8"))
            remote_ver = str(remote.get("version", "0.0.0"))
            remote_bid = str(remote.get("build_id", "") or "")
            update_avail = should_update_for_channel(
                remote_ver,
                installed,
                channel=ch,
                remote_build_id=remote_bid,
                local_build_id=installed_bid,
            )
            rn = remote.get("release_notes") if isinstance(remote.get("release_notes"), (dict, list, str)) else {}
            display_ver = format_ota_version_label(remote, channel=ch)
            self._log(f"CHECK channel={ch} installed={installed}({installed_bid}) remote={remote_ver}({remote_bid}) update={update_avail}")
            return {
                "ok": True,
                "channel": ch,
                "installed_version": installed,
                "installed_build_id": installed_bid,
                "remote_version": remote_ver,
                "remote_build_id": remote_bid,
                "display_version": display_ver,
                "is_prerelease": is_prerelease_version(remote_ver),
                "update_available": update_avail,
                "release_notes": rn,
                "manifest": remote,
            }
        except Exception as exc:
            self._log(f"CHECK_ERR channel={ch} {exc}")
            return {"ok": False, "channel": ch, "installed_version": installed, "error": str(exc)}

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
                    # Verify the service stays active after startup (catches exit-126 / immediate crash)
                    time.sleep(1.5)
                    still_act = subprocess.run(["systemctl", "is-active", "--quiet", svc], timeout=5)
                    if still_act.returncode != 0:
                        return False
            except Exception:
                return False
        return True

    def _ensure_executable_bits(self, opt_root):
        """Ensure shell/python entrypoints remain executable after extracting GitHub tarballs."""
        targets = []
        scripts_dir = os.path.join(opt_root, "scripts")
        if os.path.isdir(scripts_dir):
            for fname in os.listdir(scripts_dir):
                if fname.endswith((".sh", ".py")):
                    targets.append(os.path.join(scripts_dir, fname))
        autostart = os.path.join(opt_root, "linux", "labwc", "autostart")
        if os.path.isfile(autostart):
            targets.append(autostart)
        for p in targets:
            try:
                os.chmod(p, 0o755)
            except Exception:
                pass
        # Install uConsole STM32 keyboard/trackball no-autosuspend udev rule when running as root
        if (not self.dry_run) and hasattr(os, "geteuid") and os.geteuid() == 0:
            src_rule = os.path.join(opt_root, "linux", "etc", "99-uconsole-kbd-no-autosuspend.rules")
            dst_dir = "/etc/udev/rules.d"
            if os.path.isfile(src_rule) and os.path.isdir(dst_dir):
                try:
                    dst_rule = os.path.join(dst_dir, "99-uconsole-kbd-no-autosuspend.rules")
                    shutil.copy2(src_rule, dst_rule)
                    os.chmod(dst_rule, 0o644)
                    if shutil.which("udevadm"):
                        subprocess.run(["udevadm", "control", "--reload-rules"], timeout=5)
                        subprocess.run(["udevadm", "trigger", "--subsystem-match=usb"], timeout=5)
                except Exception:
                    pass
        return targets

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
        self._ensure_executable_bits(new_opt)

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

    def apply_remote(self, tarball_url=None, expected_sha256=None):
        """Download latest PinhOS release tarball from GitHub and apply it atomically."""
        self.fhs.ensure_dirs()
        conf = self.load_ota_conf()
        repo = str(conf.get("repo") or "bpinh0/PinhOS").strip()
        branch = str(conf.get("branch") or "main").strip()
        url = tarball_url or f"https://github.com/{repo}/archive/refs/heads/{branch}.tar.gz"
        dl_dir = os.path.join(self.fhs.ota_dir, "downloads")
        os.makedirs(dl_dir, exist_ok=True)
        tar_path = os.path.join(dl_dir, "pinhos-remote.tar.gz")
        self._log(f"DOWNLOAD_START url={url}")
        try:
            with urllib.request.urlopen(url, timeout=30) as resp, open(tar_path, "wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
        except Exception as exc:
            self._log(f"DOWNLOAD_ERR {exc}")
            return {"ok": False, "error": f"Download failed: {exc}", "rolled_back": False}

        if not expected_sha256 or len(str(expected_sha256).strip()) != 64:
            self._log("APPLY_REMOTE_ABORT missing expected_sha256")
            return {
                "ok": False,
                "error": "Remote OTA refused: missing mandatory 64-hex expected_sha256 (unsigned/unpinned tarballs are blocked).",
                "rolled_back": False,
            }
        return self.apply(tar_path, str(expected_sha256).strip().lower())

    # ------------------------------------------------------------------
    # Guarded Debian Security Updates (apt-check / apt-apply / apt-rollback)
    # ------------------------------------------------------------------
    def _run_cmd(self, argv, timeout=120, env=None):
        if self.cmd_runner is not None:
            return self.cmd_runner(argv, timeout=timeout, env=env)
        proc_env = os.environ.copy()
        if env:
            proc_env.update(env)
        cp = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=proc_env)
        return cp.returncode, cp.stdout or "", cp.stderr or ""

    def _query_dpkg_versions(self):
        rc, out, _ = self._run_cmd(
            ["dpkg-query", "-W", "-f=${Package}\t${Version}\n"],
            timeout=30,
        )
        if rc != 0:
            return {}
        pkgs = {}
        for line in out.splitlines():
            if "\t" in line:
                name, ver = line.split("\t", 1)
                name = name.strip()
                if name:
                    pkgs[name] = ver.strip()
        return pkgs

    def _hold_hardware_packages(self, installed_pkgs):
        held = []
        for name in sorted(installed_pkgs.keys()):
            if any(fnmatch.fnmatch(name, pat) for pat in HELD_HW_PATTERNS):
                held.append(name)
        if held:
            self._run_cmd(["apt-mark", "hold"] + held, timeout=30)
        return held

    def apt_check(self):
        """Refresh apt package lists and return pending upgradable packages + held hardware guard list."""
        rc, _, err = self._run_cmd(["apt-get", "update", "-qq"], timeout=60)
        if rc != 0:
            self._log(f"APT_CHECK_ERR {err.strip()}")
            return {
                "ok": False,
                "error": (err.strip() or "apt-get update failed"),
                "packages": [],
                "has_apt_snapshot": os.path.isfile(self.apt_snapshot_path),
            }
        rc_l, out_l, err_l = self._run_cmd(["apt", "list", "--upgradable"], timeout=30)
        if rc_l != 0:
            return {
                "ok": False,
                "error": (err_l.strip() or "apt list failed"),
                "packages": [],
                "has_apt_snapshot": os.path.isfile(self.apt_snapshot_path),
            }
        packages = []
        held_skipped = []
        for raw in out_l.splitlines():
            line = raw.strip()
            if not line or line.startswith("Listing"):
                continue
            # Format: pkg/suite new_ver arch [upgradable from: old_ver]
            pkg_name = line.split("/", 1)[0].strip()
            if not pkg_name:
                continue
            if any(fnmatch.fnmatch(pkg_name, pat) for pat in HELD_HW_PATTERNS):
                held_skipped.append(pkg_name)
                continue
            packages.append({"name": pkg_name, "summary": line})
        self._log(f"APT_CHECK upgradable={len(packages)} held_hw={len(held_skipped)}")
        return {
            "ok": True,
            "count": len(packages),
            "packages": packages,
            "held_hardware": held_skipped,
            "has_apt_snapshot": os.path.isfile(self.apt_snapshot_path),
        }

    def apt_apply(self):
        """
        Guarded Debian security/package upgrade:
          1. Hold CM5 hardware/kernel/DSI packages automatically
          2. Snapshot exact dpkg package versions to /var/lib/pinhos/ota/apt_pre_upgrade.json
          3. Run non-interactive apt-get upgrade (preserving /var/cache/apt/archives)
        """
        self.fhs.ensure_dirs()
        before = self._query_dpkg_versions()
        held = self._hold_hardware_packages(before)
        _atomic_write_json(self.apt_snapshot_path, {
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "held_hardware": held,
            "packages": before,
        })
        self._log(f"APT_SNAPSHOT saved={len(before)} held_hw={len(held)}")

        rc, out, err = self._run_cmd(
            [
                "apt-get", "upgrade", "-y",
                "-o", "Dpkg::Options::=--force-confdef",
                "-o", "Dpkg::Options::=--force-confold",
            ],
            timeout=600,
            env={"DEBIAN_FRONTEND": "noninteractive"},
        )
        after = self._query_dpkg_versions()
        changed = []
        for name, new_ver in sorted(after.items()):
            old_ver = before.get(name)
            if old_ver and old_ver != new_ver:
                changed.append({"name": name, "from": old_ver, "to": new_ver})
        if rc != 0:
            self._log(f"APT_APPLY_ERR rc={rc} changed={len(changed)} err={err.strip()[:160]}")
            return {
                "ok": False,
                "error": (err.strip() or out.strip() or f"apt-get upgrade exited {rc}")[-240:],
                "held_hardware": held,
                "upgraded": changed,
                "has_apt_snapshot": True,
            }
        self._log(f"APT_APPLY_OK upgraded={len(changed)} held_hw={len(held)}")
        return {
            "ok": True,
            "upgraded_count": len(changed),
            "upgraded": changed,
            "held_hardware": held,
            "has_apt_snapshot": True,
        }

    def apt_rollback(self):
        """Attempt to downgrade Debian packages modified since the last apt_pre_upgrade.json snapshot."""
        if not os.path.isfile(self.apt_snapshot_path):
            return {"ok": False, "error": "No pre-upgrade apt snapshot found"}
        try:
            with open(self.apt_snapshot_path, "r", encoding="utf-8") as f:
                snap = json.load(f)
            before = snap.get("packages") or {}
        except Exception as exc:
            return {"ok": False, "error": f"Invalid apt snapshot: {exc}"}

        current = self._query_dpkg_versions()
        specs = []
        for name, cur_ver in sorted(current.items()):
            old_ver = before.get(name)
            if old_ver and old_ver != cur_ver:
                specs.append(f"{name}={old_ver}")
        if not specs:
            return {"ok": True, "downgraded_count": 0, "message": "No packages differ from pre-upgrade snapshot"}

        rc, out, err = self._run_cmd(
            ["apt-get", "install", "-y", "--allow-downgrades"] + specs,
            timeout=600,
            env={"DEBIAN_FRONTEND": "noninteractive"},
        )
        if rc != 0:
            self._log(f"APT_ROLLBACK_ERR rc={rc} specs={len(specs)}")
            return {
                "ok": False,
                "error": (err.strip() or out.strip() or f"apt-get downgrade exited {rc}")[-240:],
                "attempted": specs,
            }
        self._log(f"APT_ROLLBACK_OK downgraded={len(specs)}")
        return {"ok": True, "downgraded_count": len(specs), "downgraded": specs}


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="pinhos-ota", description="PinhOS uConsole CM5 Safe Atomic OTA Updater")
    p.add_argument("--root-prefix", default="", help="Optional FHS root prefix (for testing)")
    p.add_argument("--dry-run", action="store_true", help="Do not restart systemd services")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show installed version and rollback snapshot status")
    p_chk = sub.add_parser("check", help="Check remote manifest for newer PinhOS version")
    p_chk.add_argument("--channel", default=None, choices=("stable", "beta"), help="Override release channel")
    p_ch = sub.add_parser("channel", help="Set persistent OTA release channel (stable or beta)")
    p_ch.add_argument("value", choices=("stable", "beta"), help="Release channel")
    p_app = sub.add_parser("apply", help="Download latest release (or verify local tarball) and apply atomically")
    p_app.add_argument("--tarball", default="", help="Optional path to local release .tar.gz archive")
    p_app.add_argument("--sha256", default="", help="Optional expected 64-char hex SHA-256 digest")
    sub.add_parser("rollback", help="Roll back /opt/pinhos to /var/lib/pinhos/ota/prev")
    sub.add_parser("apt-check", help="Check pending Debian security/package updates")
    sub.add_parser("apt-apply", help="Apply guarded Debian security updates (holds CM5 hardware packages)")
    sub.add_parser("apt-rollback", help="Attempt to downgrade packages changed since last apt-apply")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    mgr = LinuxOtaManager(root_prefix=args.root_prefix, dry_run=args.dry_run)
    if args.cmd == "status":
        res = mgr.status()
    elif args.cmd == "check":
        res = mgr.check(channel=args.channel)
    elif args.cmd == "channel":
        res = mgr.set_channel(args.value)
    elif args.cmd == "apply":
        if args.tarball:
            res = mgr.apply(args.tarball, args.sha256)
        else:
            res = mgr.apply_remote()
    elif args.cmd == "rollback":
        res = mgr.rollback(reason="cli")
    elif args.cmd == "apt-check":
        res = mgr.apt_check()
    elif args.cmd == "apt-apply":
        res = mgr.apt_apply()
    elif args.cmd == "apt-rollback":
        res = mgr.apt_rollback()
    else:
        res = {"ok": False, "error": "Unknown command"}
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
