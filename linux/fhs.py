"""
PinhOS Linux Filesystem Hierarchy Standard (FHS) Path Definitions (linux/fhs.py)
Strictly isolated under linux/ (zero RP2350 / ESP32-S3 firmware footprint).

Canonical Linux FHS layout for ClockworkPi uConsole CM5:
  /opt/pinhos/                     Managed OS payload (atomically swapped on OTA)
  /usr/local/bin/                  Thin CLI wrappers (pinhos-ota, pinhos-firstboot, pinhos-modern, pinhos-mode)
  /usr/local/share/pinhos/         Read-only shared assets, default widget schemas & templates
  /etc/pinhos/                     System-wide admin config (pinhos.conf, ota.conf, modern_layout.json)
  /etc/systemd/system/             Systemd unit files (pinhos-*.service)
  /var/lib/pinhos/                 Persistent OS state, OTA staging/prev/current.json, firstboot.pending
  /var/log/pinhos/                 Persistent bounded logs (firstboot.log, ota.log, pinhos.log)
  /run/pinhos/                     Ephemeral runtime state (PIDs, IPC locks, per-boot tokens)
  /home/<user>/                    User-owned config (~/.config/pinhos) & data (~/.local/share/pinhos)
"""

import os

OPT_DIR = "/opt/pinhos"
BIN_DIR = "/usr/local/bin"
SHARE_DIR = "/usr/local/share/pinhos"
ETC_DIR = "/etc/pinhos"
SYSTEMD_DIR = "/etc/systemd/system"
VAR_LIB_DIR = "/var/lib/pinhos"
OTA_DIR = "/var/lib/pinhos/ota"
OTA_STAGING_DIR = "/var/lib/pinhos/ota/staging"
OTA_PREV_DIR = "/var/lib/pinhos/ota/prev"
OTA_CURRENT_JSON = "/var/lib/pinhos/ota/current.json"
STATE_DIR = "/var/lib/pinhos/state"
FIRSTBOOT_PENDING = "/var/lib/pinhos/state/firstboot.pending"
LOG_DIR = "/var/log/pinhos"
FIRSTBOOT_LOG = "/var/log/pinhos/firstboot.log"
OTA_LOG = "/var/log/pinhos/ota.log"
RUN_DIR = "/run/pinhos"

CLI_WRAPPERS = (
    "pinhos-ota",
    "pinhos-firstboot",
    "pinhos-modern",
    "pinhos-mode",
)


def _join_prefix(prefix, abs_path):
    if not prefix:
        return abs_path
    return os.path.join(os.path.abspath(prefix), abs_path.lstrip("/"))


class FHSPaths:
    """
    Resolves all canonical PinhOS FHS paths relative to an optional root_prefix
    (empty string '/' on real uConsole CM5, or a TemporaryDirectory in unit tests).
    """

    def __init__(self, root_prefix=""):
        self.root_prefix = str(root_prefix or "")
        self.opt_dir = _join_prefix(self.root_prefix, OPT_DIR)
        self.bin_dir = _join_prefix(self.root_prefix, BIN_DIR)
        self.share_dir = _join_prefix(self.root_prefix, SHARE_DIR)
        self.etc_dir = _join_prefix(self.root_prefix, ETC_DIR)
        self.systemd_dir = _join_prefix(self.root_prefix, SYSTEMD_DIR)
        self.var_lib_dir = _join_prefix(self.root_prefix, VAR_LIB_DIR)
        self.ota_dir = _join_prefix(self.root_prefix, OTA_DIR)
        self.ota_staging_dir = _join_prefix(self.root_prefix, OTA_STAGING_DIR)
        self.ota_prev_dir = _join_prefix(self.root_prefix, OTA_PREV_DIR)
        self.ota_current_json = _join_prefix(self.root_prefix, OTA_CURRENT_JSON)
        self.state_dir = _join_prefix(self.root_prefix, STATE_DIR)
        self.firstboot_pending = _join_prefix(self.root_prefix, FIRSTBOOT_PENDING)
        self.log_dir = _join_prefix(self.root_prefix, LOG_DIR)
        self.firstboot_log = _join_prefix(self.root_prefix, FIRSTBOOT_LOG)
        self.ota_log = _join_prefix(self.root_prefix, OTA_LOG)
        self.run_dir = _join_prefix(self.root_prefix, RUN_DIR)

    def ensure_dirs(self):
        for d in (
            self.opt_dir,
            self.bin_dir,
            self.share_dir,
            self.etc_dir,
            self.var_lib_dir,
            self.ota_dir,
            self.ota_staging_dir,
            self.state_dir,
            self.log_dir,
            self.run_dir,
        ):
            os.makedirs(d, exist_ok=True)

    def as_dict(self):
        return {
            "opt_dir": self.opt_dir,
            "bin_dir": self.bin_dir,
            "share_dir": self.share_dir,
            "etc_dir": self.etc_dir,
            "systemd_dir": self.systemd_dir,
            "var_lib_dir": self.var_lib_dir,
            "ota_dir": self.ota_dir,
            "ota_staging_dir": self.ota_staging_dir,
            "ota_prev_dir": self.ota_prev_dir,
            "ota_current_json": self.ota_current_json,
            "state_dir": self.state_dir,
            "firstboot_pending": self.firstboot_pending,
            "log_dir": self.log_dir,
            "firstboot_log": self.firstboot_log,
            "ota_log": self.ota_log,
            "run_dir": self.run_dir,
        }
