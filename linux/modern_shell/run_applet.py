#!/usr/bin/env python3
"""
PinhOS MODERN Applet Runner (linux/modern_shell/run_applet.py)
Executes any app_template.py-compliant PinhOS applet (`apps/<id>.py`) inside a
native Wayland terminal window (foot) on uConsole CM5, wiring UConsoleBoard,
ConfigManager, ThemeManager, UIEngine (TUI), and AppContext.open_url().
Strictly isolated under linux/modern_shell/ (zero MCU firmware footprint).
"""

import importlib.util
import os
import sys
import traceback

SHELL_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SHELL_DIR, "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from boards.uconsole import UConsoleBoard
from core.config import ConfigManager, PINHOS_ROOT
from core.sandbox import AppContext
from core.theme import ThemeManager
from linux.modern_shell.sys_tools import open_url_safe
from ui.engine import UIEngine


def run_applet_file(app_path):
    abs_path = os.path.abspath(app_path)
    if not os.path.isfile(abs_path):
        print(f"[PinhOS] Applet not found: {abs_path}", file=sys.stderr)
        return 1

    storage_root = (os.environ.get("PINHOS_ROOT") or PINHOS_ROOT).rstrip("/") or "/"
    board = UConsoleBoard({"virtual_only": True, "storage_root": storage_root})
    board.init()
    board.mount_sd()
    cfg = ConfigManager(config_path=os.path.join(storage_root, "config.json"))
    themes_dir = os.path.join(storage_root, "themes")
    if not os.path.isdir(themes_dir) or not os.listdir(themes_dir):
        themes_dir = os.path.join(REPO_ROOT, "themes")
    theme_mgr = ThemeManager(themes_dir=themes_dir, config=cfg, board=board)
    ui = UIEngine(board=board, theme_mgr=theme_mgr, config=cfg, mode="tui")
    ctx = AppContext(
        board=board,
        ui=ui,
        config=cfg,
        theme_mgr=theme_mgr,
        open_url_fn=lambda url: open_url_safe(url).get("ok", False),
    )

    spec = importlib.util.spec_from_file_location("pinhos_applet", abs_path)
    if spec is None or spec.loader is None:
        print(f"[PinhOS] Failed to load applet spec: {abs_path}", file=sys.stderr)
        return 1
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        meta = getattr(mod, "APP_META", None)
        entry_name = meta.get("entry", "main") if isinstance(meta, dict) else "main"
        run_fn = getattr(mod, entry_name, None) or getattr(mod, "main", None) or getattr(mod, "run", None)
        if not callable(run_fn):
            print(f"[PinhOS] Applet missing {entry_name}(ctx): {abs_path}", file=sys.stderr)
            return 1
        ctx.app_meta = meta if isinstance(meta, dict) else {}
        run_fn(ctx)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        traceback.print_exc()
        if sys.stdin.isatty():
            try:
                input("\n[PinhOS] Press Enter to close...")
            except Exception:
                pass
        return 1
    finally:
        try:
            board.deinit()
        except Exception:
            pass


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("Usage: run_applet.py <path/to/app.py>", file=sys.stderr)
        return 2
    return run_applet_file(args[0])


if __name__ == "__main__":
    raise SystemExit(main())
