#!/usr/bin/env python3
"""
PinhOS MODERN Android-Style Side OSD Overlay (linux/modern_shell/osd.py)
Strictly isolated under linux/modern_shell/ (zero MCU firmware/SRAM footprint).

Renders a sleek, non-focusing, click-through vertical Volume / Brightness HUD pill
anchored to the right edge of the screen via GtkLayerShell (Layer.OVERLAY), so it
appears above fullscreen web apps (YouTube / Chromium), menus, and the desktop.
"""

import json
import os
import socket
import time

OSD_SOCKET_PATH = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR") or ("/run/pinhos" if os.access("/run/pinhos", os.W_OK) else "/tmp"),
    "pinhos_osd.sock",
)
OSD_HIDE_DELAY_MS = 1800
OSD_BL_POLL_MS = 300

_OSD_CSS = b"""
window.pinhos-osd-win {
    background-color: transparent;
}
.pinhos-osd-pill {
    background-color: rgba(16, 20, 29, 0.92);
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 28px;
    padding: 14px 10px 14px 10px;
}
.pinhos-osd-val {
    color: #f1f5f9;
    font-family: sans-serif;
    font-size: 11px;
    font-weight: 700;
}
.pinhos-osd-val.muted {
    color: #f87171;
}
.pinhos-osd-bar trough {
    background-color: rgba(255, 255, 255, 0.14);
    border: none;
    border-radius: 9px;
    min-width: 16px;
    min-height: 142px;
}
.pinhos-osd-bar progress {
    border: none;
    border-radius: 9px;
    min-width: 16px;
}
.pinhos-osd-bar.kind-volume progress {
    background-image: linear-gradient(to top, #0ea5e9, #38bdf8);
}
.pinhos-osd-bar.kind-volume.muted progress {
    background-image: linear-gradient(to top, rgba(239, 68, 68, 0.45), rgba(248, 113, 113, 0.55));
}
.pinhos-osd-bar.kind-brightness progress {
    background-image: linear-gradient(to top, #f59e0b, #fbbf24);
}
.pinhos-osd-icon-lbl {
    color: #cbd5e1;
    font-family: sans-serif;
    font-size: 11px;
    font-weight: 700;
}
"""

_SVG_VOL_HIGH = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22" viewBox="0 0 24 24" '
    'fill="none" stroke="#38bdf8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" fill="#38bdf8" fill-opacity="0.22"/>'
    '<path d="M15.54 8.46a5 5 0 0 1 0 7.07"/>'
    '<path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>'
    '</svg>'
)

_SVG_VOL_LOW = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22" viewBox="0 0 24 24" '
    'fill="none" stroke="#38bdf8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" fill="#38bdf8" fill-opacity="0.22"/>'
    '<path d="M15.54 8.46a5 5 0 0 1 0 7.07"/>'
    '</svg>'
)

_SVG_VOL_MUTE = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22" viewBox="0 0 24 24" '
    'fill="none" stroke="#f87171" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" fill="#f87171" fill-opacity="0.20"/>'
    '<line x1="23" y1="9" x2="17" y2="15"/>'
    '<line x1="17" y1="9" x2="23" y2="15"/>'
    '</svg>'
)

_SVG_BRIGHTNESS = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22" viewBox="0 0 24 24" '
    'fill="none" stroke="#fbbf24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<circle cx="12" cy="12" r="4" fill="#fbbf24" fill-opacity="0.28"/>'
    '<line x1="12" y1="2" x2="12" y2="5"/>'
    '<line x1="12" y1="19" x2="12" y2="22"/>'
    '<line x1="4.93" y1="4.93" x2="7.05" y2="7.05"/>'
    '<line x1="16.95" y1="16.95" x2="19.07" y2="19.07"/>'
    '<line x1="2" y1="12" x2="5" y2="12"/>'
    '<line x1="19" y1="12" x2="22" y2="12"/>'
    '<line x1="4.93" y1="19.07" x2="7.05" y2="16.95"/>'
    '<line x1="16.95" y1="7.05" x2="19.07" y2="4.93"/>'
    '</svg>'
)


def parse_osd_message(raw):
    """
    Parse a JSON datagram payload for the OSD overlay.
    Returns dict {kind, value (int|None), muted (bool|None)} or None if invalid.
    """
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8", errors="ignore")
        except Exception:
            return None
    if not raw:
        return None
    try:
        data = json.loads(str(raw).strip())
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    kind = str(data.get("kind", "")).strip().lower()
    if kind not in ("volume", "brightness", "lock"):
        return None
    val = data.get("value", None)
    if val is not None:
        try:
            val = max(0, min(100, int(round(float(val)))))
        except Exception:
            val = None
    muted = data.get("muted", None)
    if muted is not None:
        muted = bool(muted)
    return {"kind": kind, "value": val, "muted": muted}


def format_osd_payload(kind, value=None, muted=None):
    """Build compact JSON bytes for sending over the local OSD Unix datagram socket."""
    msg = {"kind": str(kind).strip().lower()}
    if value is not None:
        msg["value"] = max(0, min(100, int(round(float(value)))))
    if muted is not None:
        msg["muted"] = bool(muted)
    return json.dumps(msg, separators=(",", ":")).encode("utf-8")


def send_osd_trigger(kind, value=None, muted=None, sock_path=OSD_SOCKET_PATH):
    """Best-effort fire-and-forget trigger to the running ModernOsdOverlay."""
    if not hasattr(socket, "AF_UNIX"):
        return False
    payload = format_osd_payload(kind, value=value, muted=muted)
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        s.setblocking(False)
        try:
            s.sendto(payload, sock_path)
            return True
        finally:
            s.close()
    except Exception:
        return False


def _load_svg_pixbuf(svg_str):
    """Render an inline SVG string to a GdkPixbuf without requiring emoji fonts or icon themes."""
    try:
        from gi.repository import GdkPixbuf
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.write(svg_str.encode("utf-8"))
        loader.close()
        return loader.get_pixbuf()
    except Exception:
        return None


def _read_raw_backlight_sysfs():
    """Fast 1-file read of (cur, max) from /sys/class/backlight/*/brightness."""
    base = "/sys/class/backlight"
    try:
        names = sorted(os.listdir(base))
        if not names:
            return None
        dev = base + "/" + names[0]
        with open(dev + "/brightness", "r") as f:
            cur = int(f.read().strip())
        with open(dev + "/max_brightness", "r") as f:
            mx = max(1, int(f.read().strip()))
        return (cur, mx)
    except Exception:
        return None


class ModernOsdOverlay:
    """
    Android-style right-edge vertical Volume & Brightness overlay for PinhOS MODERN.
    Runs inside host.py's existing GTK3 main loop with zero idle CPU usage.
    """

    def __init__(self, state=None, sock_path=OSD_SOCKET_PATH):
        self.state = state
        self.sock_path = sock_path
        self._win = None
        self._val_lbl = None
        self._bar = None
        self._icon_img = None
        self._icon_lbl = None
        self._pixbufs = {}
        self._sock = None
        self._watch_id = None
        self._hide_timer_id = None
        self._bl_poll_id = None
        self._last_bl_raw = None
        self._GLib = None

    def start(self, Gtk, Gdk, GtkLayerShell):
        """Initialize the transparent Wayland overlay window and Unix socket listener."""
        from gi.repository import GLib
        self._GLib = GLib

        # Register OSD CSS globally on default screen
        try:
            css = Gtk.CssProvider()
            css.load_from_data(_OSD_CSS)
            screen = Gdk.Screen.get_default()
            if screen is not None:
                Gtk.StyleContext.add_provider_for_screen(
                    screen, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )
        except Exception:
            pass

        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_title("PinhOS OSD")
        win.set_decorated(False)
        win.set_resizable(False)
        win.set_accept_focus(False)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_app_paintable(True)
        win.get_style_context().add_class("pinhos-osd-win")

        try:
            screen = win.get_screen()
            visual = screen.get_rgba_visual() if screen is not None else None
            if visual is not None:
                win.set_visual(visual)
        except Exception:
            pass

        if GtkLayerShell is not None:
            try:
                GtkLayerShell.init_for_window(win)
                GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
                GtkLayerShell.set_namespace(win, "pinhos-osd")
                GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.RIGHT, True)
                GtkLayerShell.set_margin(win, GtkLayerShell.Edge.RIGHT, 18)
                GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.NONE)
            except Exception:
                pass
        else:
            try:
                win.set_keep_above(True)
            except Exception:
                pass

        # Click-through input region when pycairo is available
        def _apply_click_through(_w):
            try:
                import cairo
                _w.input_shape_combine_region(cairo.Region())
            except Exception:
                pass

        win.connect("realize", _apply_click_through)

        # Build vertical Android-style pill layout
        pill = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        pill.set_size_request(56, 224)
        pill.get_style_context().add_class("pinhos-osd-pill")

        val_lbl = Gtk.Label(label="100%")
        val_lbl.get_style_context().add_class("pinhos-osd-val")
        pill.pack_start(val_lbl, False, False, 0)

        bar = Gtk.ProgressBar()
        bar.set_orientation(Gtk.Orientation.VERTICAL)
        bar.set_inverted(True)
        bar.set_halign(Gtk.Align.CENTER)
        bar.set_vexpand(True)
        bar.set_fraction(0.5)
        bar.get_style_context().add_class("pinhos-osd-bar")
        pill.pack_start(bar, True, True, 0)

        # Preload crisp inline SVG icons (fallback to text label if SVG loader unavailable)
        self._pixbufs = {
            "vol_high": _load_svg_pixbuf(_SVG_VOL_HIGH),
            "vol_low": _load_svg_pixbuf(_SVG_VOL_LOW),
            "vol_mute": _load_svg_pixbuf(_SVG_VOL_MUTE),
            "brightness": _load_svg_pixbuf(_SVG_BRIGHTNESS),
        }
        icon_img = Gtk.Image()
        icon_lbl = Gtk.Label(label="")
        icon_lbl.get_style_context().add_class("pinhos-osd-icon-lbl")
        if any(self._pixbufs.values()):
            pill.pack_start(icon_img, False, False, 0)
        else:
            pill.pack_start(icon_lbl, False, False, 0)

        win.add(pill)
        win.show_all()
        win.hide()

        self._win = win
        self._val_lbl = val_lbl
        self._bar = bar
        self._icon_img = icon_img
        self._icon_lbl = icon_lbl

        # Bind Unix datagram socket for instant zero-CPU triggers from pinhos_media_key.sh
        if hasattr(socket, "AF_UNIX"):
            try:
                if os.path.exists(self.sock_path):
                    os.unlink(self.sock_path)
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                sock.bind(self.sock_path)
                try:
                    os.chmod(self.sock_path, 0o666)
                except Exception:
                    pass
                sock.setblocking(False)
                self._sock = sock
                self._watch_id = GLib.io_add_watch(
                    sock.fileno(), GLib.IO_IN, self._on_socket_readable
                )
            except Exception:
                self._sock = None

        # Baseline hardware backlight value and start lightweight external-change watcher
        # (catches hardware Fn+< / Fn+> even when STM32/kernel adjusts sysfs directly)
        self._last_bl_raw = _read_raw_backlight_sysfs()
        if self._last_bl_raw is not None:
            self._bl_poll_id = GLib.timeout_add(OSD_BL_POLL_MS, self._poll_backlight_sysfs)

    def stop(self):
        """Clean up timers, socket, and overlay window."""
        if self._GLib is not None:
            for tid in (self._hide_timer_id, self._bl_poll_id, self._watch_id):
                if tid is not None:
                    try:
                        self._GLib.source_remove(tid)
                    except Exception:
                        pass
        self._hide_timer_id = None
        self._bl_poll_id = None
        self._watch_id = None
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        try:
            if self.sock_path and os.path.exists(self.sock_path):
                os.unlink(self.sock_path)
        except Exception:
            pass
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None

    def _on_socket_readable(self, _fd, _cond):
        if self._sock is None:
            return False
        try:
            while True:
                data = self._sock.recv(512)
                if not data:
                    break
                msg = parse_osd_message(data)
                if msg is not None:
                    self._handle_trigger(msg["kind"], msg["value"], msg["muted"])
        except BlockingIOError:
            pass
        except Exception:
            pass
        return True

    def _poll_backlight_sysfs(self):
        cur = _read_raw_backlight_sysfs()
        if cur is not None and self._last_bl_raw is not None and cur != self._last_bl_raw:
            self._last_bl_raw = cur
            # Suppress OSD if brightness was just changed via the Notification Shade slider
            last_ui = getattr(self.state, "last_ui_bl_ts", 0.0) if self.state is not None else 0.0
            if (time.monotonic() - last_ui) > 0.8:
                pct = max(0, min(100, int(round((cur[0] * 100.0) / cur[1]))))
                self.show_osd("brightness", pct, muted=False)
        elif cur is not None:
            self._last_bl_raw = cur
        return True

    def _handle_trigger(self, kind, value=None, muted=None):
        if kind == "lock":
            if self.state is not None and hasattr(self.state, "trigger_lock_screen"):
                try:
                    self.state.trigger_lock_screen()
                except Exception:
                    pass
            return
        if kind == "volume":
            if value is None or muted is None:
                try:
                    from linux.modern_shell.sys_tools import get_audio_volume
                    info = get_audio_volume()
                    if value is None:
                        value = int(info.get("volume", info.get("percent", 0)))
                    if muted is None:
                        muted = bool(info.get("muted", False))
                except Exception:
                    value = 0 if value is None else value
                    muted = False if muted is None else muted
            self.show_osd("volume", value, muted=muted)
        elif kind == "brightness":
            cur = _read_raw_backlight_sysfs()
            if cur is not None:
                self._last_bl_raw = cur
                if value is None:
                    value = max(0, min(100, int(round((cur[0] * 100.0) / cur[1]))))
            if value is None and self.state is not None:
                try:
                    value = int(self.state.board.get_backlight())
                except Exception:
                    value = 50
            self.show_osd("brightness", 0 if value is None else value, muted=False)

    def show_osd(self, kind, value, muted=False):
        """Update OSD pill contents, show overlay without stealing focus, and reset hide timer."""
        if self._win is None or self._GLib is None:
            return
        pct = max(0, min(100, int(value)))
        is_muted = bool(muted) and kind == "volume"

        val_ctx = self._val_lbl.get_style_context()
        bar_ctx = self._bar.get_style_context()
        for cls in ("kind-volume", "kind-brightness", "muted"):
            bar_ctx.remove_class(cls)
        val_ctx.remove_class("muted")

        if kind == "brightness":
            self._val_lbl.set_text(f"{pct}%")
            bar_ctx.add_class("kind-brightness")
            self._bar.set_fraction(pct / 100.0)
            pb = self._pixbufs.get("brightness")
            if pb is not None:
                self._icon_img.set_from_pixbuf(pb)
            else:
                self._icon_lbl.set_text("SUN")
        else:
            bar_ctx.add_class("kind-volume")
            if is_muted:
                self._val_lbl.set_text("MUTE")
                val_ctx.add_class("muted")
                bar_ctx.add_class("muted")
                self._bar.set_fraction(0.0 if pct == 0 else pct / 100.0)
                pb = self._pixbufs.get("vol_mute")
                fallback = "MUT"
            else:
                self._val_lbl.set_text(f"{pct}%")
                self._bar.set_fraction(pct / 100.0)
                pb = self._pixbufs.get("vol_high" if pct >= 50 else ("vol_low" if pct > 0 else "vol_mute"))
                fallback = "VOL"
            if pb is not None:
                self._icon_img.set_from_pixbuf(pb)
            else:
                self._icon_lbl.set_text(fallback)

        self._win.show()

        if self._hide_timer_id is not None:
            try:
                self._GLib.source_remove(self._hide_timer_id)
            except Exception:
                pass
        self._hide_timer_id = self._GLib.timeout_add(OSD_HIDE_DELAY_MS, self._hide_osd)

    def _hide_osd(self):
        self._hide_timer_id = None
        if self._win is not None:
            self._win.hide()
        return False
