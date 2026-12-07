#!/usr/bin/env python3
"""
PinhOS MODERN Native WebKitGTK Shell Host (linux/modern_shell/host.py)
Strictly isolated under linux/modern_shell/ (zero MCU firmware/SRAM footprint).

Runs PinhOS MODERN as a frameless, fullscreen, kiosk-hardened native GTK3 + WebKit2
desktop shell under labwc (Wayland stacking compositor) on ClockworkPi uConsole CM5,
with optional --windowed / --dev mode for WSL2 / desktop Linux development.
"""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
from urllib.parse import urlparse

SHELL_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SHELL_DIR, "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# Approved external URL schemes delegated to an external browser process (never inside shell frame)
_EXTERNAL_SCHEMES = ("http", "https")

# Browser-like accelerators blocked in production kiosk mode (relaxed only with --dev)
_BLOCKED_CTRL_KEYS = frozenset(("r", "t", "w", "n", "l", "u", "p"))
_BLOCKED_BARE_KEYS = frozenset(("F5", "F12"))


def is_allowed_navigation_url(url, allowed_host="127.0.0.1", allowed_port=8765):
    """
    Strict origin lock for the main PinhOS MODERN WebKitGTK frame.
    Allows ONLY http://127.0.0.1:<allowed_port>[/...] (and about:blank during init).
    Blocks all external domains, file://, javascript:, data:, and mismatched ports.
    """
    if not url:
        return False
    s = str(url).strip()
    if s == "about:blank":
        return True
    try:
        parsed = urlparse(s)
    except Exception:
        return False
    if parsed.scheme != "http":
        return False
    if parsed.hostname != str(allowed_host):
        return False
    if parsed.port != int(allowed_port):
        return False
    return True


def is_blocked_accelerator(key_name, ctrl=False, alt=False, dev_mode=False):
    """
    Return True if a browser-like keyboard shortcut should be suppressed in production mode.
    All shortcuts are allowed when dev_mode=True.
    """
    if dev_mode:
        return False
    k = str(key_name or "")
    if ctrl and k.lower() in _BLOCKED_CTRL_KEYS:
        return True
    if (not ctrl) and (not alt) and k in _BLOCKED_BARE_KEYS:
        return True
    return False


def build_token_injection_js(token):
    """Build read-only JS snippet injected via WebKit2.UserContentManager at DOCUMENT_START."""
    return (
        "Object.defineProperty(window, '__PINHOS_TOKEN__', {"
        f"value: {json.dumps(str(token))}, writable: false, configurable: false, enumerable: false"
        "});"
    )


def open_external_url(url):
    """Delegate an approved external http(s) URL to a separate browser process."""
    try:
        parsed = urlparse(str(url or ""))
        if parsed.scheme not in _EXTERNAL_SCHEMES:
            return False
    except Exception:
        return False
    for opener in ("gio", "xdg-open"):
        exe = shutil.which(opener)
        if exe:
            argv = [exe, "open", url] if opener == "gio" else [exe, url]
            try:
                subprocess.Popen(
                    argv,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True
            except Exception:
                pass
    return False


def _load_gtk_webkit():
    """Import PyGObject Gtk 3.0 + WebKit2 (4.1 preferred, 4.0 fallback) + optional GtkLayerShell."""
    try:
        import gi
    except ImportError as exc:
        raise RuntimeError(
            "PyGObject (python3-gi) is not installed.\n"
            "Install on Debian / uConsole CM5 with:\n"
            "  sudo apt install --no-install-recommends labwc python3-gi gir1.2-webkit2-4.1 foot"
        ) from exc

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    webkit_ver = None
    for ver in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", ver)
            webkit_ver = ver
            break
        except ValueError:
            continue
    if webkit_ver is None:
        raise RuntimeError(
            "WebKit2GTK GIR typelib (4.1 or 4.0) is not installed.\n"
            "Install on Debian / uConsole CM5 with:\n"
            "  sudo apt install --no-install-recommends labwc python3-gi gir1.2-webkit2-4.1 foot"
        )

    from gi.repository import Gdk, Gtk, WebKit2

    layer_shell = None
    try:
        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell as _gls
        if _gls.is_supported():
            layer_shell = _gls
    except Exception:
        layer_shell = None

    return Gtk, Gdk, WebKit2, layer_shell, webkit_ver


class ModernWebKitHost:
    """Frameless, kiosk-hardened WebKitGTK native desktop host for PinhOS MODERN."""

    def __init__(self, port=0, dev_mode=False, windowed=False, width=1280, height=720, storage_root=None, use_layer_shell=False):
        self.requested_port = int(port)
        self.dev_mode = bool(dev_mode)
        self.windowed = bool(windowed or dev_mode)
        self.use_layer_shell = bool(use_layer_shell)
        self.width = int(width)
        self.height = int(height)
        self.storage_root = storage_root
        self.session_token = secrets.token_urlsafe(32)
        self.server = None
        self.state = None
        self.bound_port = None
        self._srv_thread = None
        self._osd = None
        self._watchdog = None

    def start_backend(self):
        from linux.modern_shell.server import ModernShellState, create_server
        self.state = ModernShellState(
            storage_root=self.storage_root,
            session_token=self.session_token,
            dev_mode=False,  # Token injected strictly via UserContentManager
        )
        self.server, _ = create_server(
            host="127.0.0.1",
            port=self.requested_port,
            state=self.state,
            dev_mode=False,
        )
        self.bound_port = int(self.server.server_address[1])
        self._srv_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._srv_thread.start()
        return self.bound_port

    def stop_backend(self):
        if self._watchdog is not None:
            try:
                self._watchdog.stop()
            except Exception:
                pass
            self._watchdog = None
        if self._osd is not None:
            try:
                self._osd.stop()
            except Exception:
                pass
            self._osd = None
        if self.server is not None:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                pass
            self.server = None
        if self.state is not None:
            try:
                self.state.stop_power_monitor()
            except Exception:
                pass
            try:
                self.state.board.deinit()
            except Exception:
                pass

    def run(self):
        Gtk, Gdk, WebKit2, GtkLayerShell, webkit_ver = _load_gtk_webkit()
        try:
            gtk_settings = Gtk.Settings.get_default()
            if gtk_settings is not None:
                gtk_settings.set_property("gtk-application-prefer-dark-theme", True)
        except Exception:
            pass
        port = self.start_backend()
        url = f"http://127.0.0.1:{port}/"
        dark_bg = Gdk.RGBA(0.04, 0.05, 0.08, 1.0)

        win = Gtk.Window(title="PinhOS MODERN")
        win.set_default_size(self.width, self.height)
        win.override_background_color(Gtk.StateFlags.NORMAL, dark_bg)
        win.set_decorated(False)

        if self.use_layer_shell and GtkLayerShell is not None and not self.windowed:
            GtkLayerShell.init_for_window(win)
            GtkLayerShell.set_layer(win, GtkLayerShell.Layer.BOTTOM)
            GtkLayerShell.set_namespace(win, "pinhos-modern-shell")
            for edge in (
                GtkLayerShell.Edge.TOP,
                GtkLayerShell.Edge.BOTTOM,
                GtkLayerShell.Edge.LEFT,
                GtkLayerShell.Edge.RIGHT,
            ):
                GtkLayerShell.set_anchor(win, edge, True)
            GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        elif not self.windowed:
            win.fullscreen()

        # Secure per-boot token injection via UserContentManager (DOCUMENT_START, TOP_FRAME)
        ucm = WebKit2.UserContentManager()
        script = WebKit2.UserScript(
            build_token_injection_js(self.session_token),
            WebKit2.UserContentInjectedFrames.TOP_FRAME,
            WebKit2.UserScriptInjectionTime.START,
            None,
            None,
        )
        ucm.add_script(script)

        settings = WebKit2.Settings()
        settings.set_enable_javascript(True)
        settings.set_enable_developer_extras(self.dev_mode)
        if hasattr(settings, "set_enable_write_console_messages_to_stdout"):
            settings.set_enable_write_console_messages_to_stdout(self.dev_mode)

        webview = WebKit2.WebView.new_with_user_content_manager(ucm)
        webview.set_settings(settings)
        webview.set_background_color(dark_bg)

        def _on_context_menu(_wv, _menu, _ev, _hit):
            # Block browser right-click context menu unless --dev
            return not self.dev_mode

        def _on_decide_policy(_wv, decision, decision_type):
            if decision_type in (
                WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
                WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION,
            ):
                nav = decision.get_navigation_action()
                req = nav.get_request() if nav is not None else None
                uri = req.get_uri() if req is not None else ""
                if is_allowed_navigation_url(uri, allowed_host="127.0.0.1", allowed_port=port):
                    if decision_type == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
                        decision.ignore()
                        return True
                    decision.use()
                    return True
                # Block untrusted navigation in main desktop frame; delegate approved external links
                decision.ignore()
                if uri.startswith(("http://", "https://")):
                    open_external_url(uri)
                return True
            return False

        def _on_key_press(_widget, event):
            key_name = Gdk.keyval_name(event.keyval) or ""
            ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
            alt = bool(event.state & Gdk.ModifierType.MOD1_MASK)
            if is_blocked_accelerator(key_name, ctrl=ctrl, alt=alt, dev_mode=self.dev_mode):
                return True  # Suppress browser shortcut
            return False

        def _on_destroy(_w):
            self.stop_backend()
            Gtk.main_quit()

        def _on_load_changed(_wv, load_event):
            if load_event == WebKit2.LoadEvent.FINISHED:
                try:
                    win.present()
                    webview.grab_focus()
                except Exception:
                    pass

        def _on_web_process_terminated(_wv, reason):
            try:
                from gi.repository import GLib
                from linux.modern_shell.diagnostics import log_event
                log_event("webkit", f"Web process terminated (reason={reason}) — auto-reloading shell", level="ERROR", storage_root=self.state.storage_root)
                GLib.timeout_add(400, lambda: (webview.load_uri(url), False)[1])
            except Exception:
                pass

        webview.connect("context-menu", _on_context_menu)
        webview.connect("decide-policy", _on_decide_policy)
        webview.connect("load-changed", _on_load_changed)
        try:
            webview.connect("web-process-terminated", _on_web_process_terminated)
        except Exception:
            pass
        win.connect("key-press-event", _on_key_press)
        win.connect("destroy", _on_destroy)

        win.add(webview)
        win.show_all()
        win.present()
        webview.grab_focus()
        webview.load_uri(url)

        # Start Android-style right-edge Volume & Brightness OSD overlay (Layer.OVERLAY)
        try:
            from linux.modern_shell.osd import ModernOsdOverlay
            self._osd = ModernOsdOverlay(state=self.state)
            self._osd.start(Gtk, Gdk, GtkLayerShell if not self.windowed else None)
        except Exception:
            self._osd = None

        # Start physical power button evdev monitor (axp20x-pek / pwr_button on uConsole CM5)
        try:
            from gi.repository import GLib
            self.state.on_power_dialog_open = lambda: GLib.idle_add(win.present)
            self.state.on_lock_requested = lambda: GLib.idle_add(win.present)
            self.state.start_power_monitor()
        except Exception:
            pass

        # Start self-healing UI/WebKit heartbeat watchdog (auto-recovers freezes & crashes)
        if not self.dev_mode:
            try:
                from gi.repository import GLib
                from linux.modern_shell.diagnostics import ShellWatchdog

                def _soft_recover():
                    try:
                        webview.load_uri(url)
                        win.present()
                        webview.grab_focus()
                    except Exception:
                        pass
                    return False

                def _hard_recover():
                    os._exit(2)

                self._watchdog = ShellWatchdog(
                    soft_timeout_s=25.0,
                    hard_timeout_s=55.0,
                    poll_interval_s=5.0,
                    on_soft_recover=lambda: GLib.idle_add(_soft_recover),
                    on_hard_recover=_hard_recover,
                    is_paused_fn=lambda: bool(self.state and self.state.screen_asleep),
                    storage_root=self.state.storage_root,
                )
                self.state.watchdog = self._watchdog
                self._watchdog.start()
            except Exception:
                self._watchdog = None

        print(
            f"[PinhOS MODERN WebKitGTK {webkit_ver}] {url} "
            f"(layer_shell={GtkLayerShell is not None and not self.windowed}, dev={self.dev_mode})",
            flush=True,
        )
        try:
            Gtk.main()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop_backend()


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="PinhOS MODERN Native WebKitGTK Shell Host")
    p.add_argument("--port", type=int, default=int(os.environ.get("PINHOS_MODERN_PORT", "0")), help="Localhost port (0=ephemeral)")
    p.add_argument("--dev", action="store_true", help="Enable developer tools, context menu, and windowed mode")
    p.add_argument("--windowed", action="store_true", help="Run in a 1280x720 frameless window instead of fullscreen")
    p.add_argument("--width", type=int, default=1280, help="Window width (default 1280)")
    p.add_argument("--height", type=int, default=720, help="Window height (default 720)")
    p.add_argument("--root", type=str, default=None, help="Override PINHOS_ROOT storage directory")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    host = ModernWebKitHost(
        port=args.port,
        dev_mode=args.dev,
        windowed=args.windowed,
        width=args.width,
        height=args.height,
        storage_root=args.root,
    )
    host.run()


if __name__ == "__main__":
    main()
