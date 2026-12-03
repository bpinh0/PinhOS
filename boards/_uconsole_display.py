# PinhOS — ClockworkPi uConsole (RPi CM5) Linux Display Backend (boards/_uconsole_display.py)
# Encapsulates /dev/fb0 framebuffer blitting (RGB565 & XRGB8888 with integer scaling),
# optional SDL2 windowed dev preview (via ctypes/ffi), and software GS4_HMSB canvas fallback.
# Strictly isolated to boards/; zero core/ui dependencies on Linux display APIs.

import os
import sys

try:
    import mmap
except Exception:
    mmap = None

try:
    import ctypes
except Exception:
    ctypes = None


def decode_lut_rgb565_le(lut):
    """
    Decode 16-entry rgb565_swap() LUT into a list of 16 (lo_byte, hi_byte) tuples
    in native little-endian RGB565 order for Linux /dev/fb0 (16bpp).
    """
    out = []
    for i in range(16):
        e = int(lut[i]) & 0xFFFF
        # rgb565_swap stored high byte in low 8 bits and low byte in high 8 bits
        v = ((e & 0xFF) << 8) | ((e >> 8) & 0xFF)
        out.append((v & 0xFF, (v >> 8) & 0xFF))
    return out


def decode_lut_xrgb8888(lut):
    """
    Decode 16-entry rgb565_swap() LUT into a list of 16 4-byte BGRA bytes objects
    for Linux /dev/fb0 (32bpp XRGB8888) and SDL2 ARGB8888 textures.
    """
    out = []
    for i in range(16):
        e = int(lut[i]) & 0xFFFF
        v = ((e & 0xFF) << 8) | ((e >> 8) & 0xFF)
        r5 = (v >> 11) & 31
        g6 = (v >> 5) & 63
        b5 = v & 31
        r8 = (r5 << 3) | (r5 >> 2)
        g8 = (g6 << 2) | (g6 >> 4)
        b8 = (b5 << 3) | (b5 >> 2)
        out.append(bytes((b8, g8, r8, 0xFF)))
    return out


def blit_gs4_to_rgb565_scaled(src_buf, src_w, src_h, lut, dst_buf, dst_w, dst_h, scale=1, dst_stride_bytes=None):
    """
    Blit a 4-bit GS4_HMSB canvas (src_w x src_h) into a 16bpp little-endian RGB565
    destination buffer (dst_w x dst_h) with integer pixel scaling.
    Returns number of destination rows written.
    """
    sc = max(1, int(scale))
    sw = int(src_w)
    sh = int(src_h)
    dw = int(dst_w)
    dh = int(dst_h)
    stride_dst = int(dst_stride_bytes) if dst_stride_bytes is not None else (dw * 2)
    src_stride = (sw + 1) // 2

    scaled_w = min(dw, sw * sc)
    scaled_h = min(dh, sh * sc)
    off_x = max(0, (dw - scaled_w) // 2)
    off_y = max(0, (dh - scaled_h) // 2)
    vis_src_w = min(sw, scaled_w // sc)
    vis_src_h = min(sh, scaled_h // sc)

    pal = decode_lut_rgb565_le(lut)
    # Pre-expand each color entry to `sc` repeated RGB565 pixels for fast row assembly
    pal_scaled = [bytes((lo, hi)) * sc for (lo, hi) in pal]
    row_bytes = vis_src_w * sc * 2
    row_out = bytearray(row_bytes)
    px_step = sc * 2

    rows_written = 0
    for sy in range(vis_src_h):
        s_off = sy * src_stride
        di = 0
        x = 0
        while x < vis_src_w:
            b = src_buf[s_off + (x >> 1)]
            c0 = (b >> 4) & 0x0F
            row_out[di:di + px_step] = pal_scaled[c0]
            di += px_step
            x += 1
            if x < vis_src_w:
                c1 = b & 0x0F
                row_out[di:di + px_step] = pal_scaled[c1]
                di += px_step
                x += 1
        dy0 = off_y + sy * sc
        for r in range(sc):
            dy = dy0 + r
            if dy >= dh:
                break
            d_off = dy * stride_dst + off_x * 2
            dst_buf[d_off:d_off + row_bytes] = row_out
            rows_written += 1
    return rows_written


def blit_gs4_to_xrgb8888_scaled(src_buf, src_w, src_h, lut, dst_buf, dst_w, dst_h, scale=1, dst_stride_bytes=None):
    """
    Blit a 4-bit GS4_HMSB canvas (src_w x src_h) into a 32bpp XRGB8888/BGRA
    destination buffer (dst_w x dst_h) with integer pixel scaling.
    Returns number of destination rows written.
    """
    sc = max(1, int(scale))
    sw = int(src_w)
    sh = int(src_h)
    dw = int(dst_w)
    dh = int(dst_h)
    stride_dst = int(dst_stride_bytes) if dst_stride_bytes is not None else (dw * 4)
    src_stride = (sw + 1) // 2

    scaled_w = min(dw, sw * sc)
    scaled_h = min(dh, sh * sc)
    off_x = max(0, (dw - scaled_w) // 2)
    off_y = max(0, (dh - scaled_h) // 2)
    vis_src_w = min(sw, scaled_w // sc)
    vis_src_h = min(sh, scaled_h // sc)

    pal = decode_lut_xrgb8888(lut)
    pal_scaled = [entry * sc for entry in pal]
    row_bytes = vis_src_w * sc * 4
    row_out = bytearray(row_bytes)
    px_step = sc * 4

    rows_written = 0
    for sy in range(vis_src_h):
        s_off = sy * src_stride
        di = 0
        x = 0
        while x < vis_src_w:
            b = src_buf[s_off + (x >> 1)]
            c0 = (b >> 4) & 0x0F
            row_out[di:di + px_step] = pal_scaled[c0]
            di += px_step
            x += 1
            if x < vis_src_w:
                c1 = b & 0x0F
                row_out[di:di + px_step] = pal_scaled[c1]
                di += px_step
                x += 1
        dy0 = off_y + sy * sc
        for r in range(sc):
            dy = dy0 + r
            if dy >= dh:
                break
            d_off = dy * stride_dst + off_x * 4
            dst_buf[d_off:d_off + row_bytes] = row_out
            rows_written += 1
    return rows_written


class GS4SoftwareCanvas:
    """
    Pure-Python 4-bit indexed (GS4_HMSB) software framebuffer fallback for hosts
    where MicroPython's C `framebuf` module is unavailable (e.g. CPython tests).
    """

    def __init__(self, buf, width, height):
        self.buf = buf
        self.width = int(width)
        self.height = int(height)
        self.stride = (self.width + 1) // 2

    def fill(self, color):
        c = int(color) & 0x0F
        packed = (c << 4) | c
        row = bytes((packed,)) * self.stride
        for y in range(self.height):
            off = y * self.stride
            self.buf[off:off + self.stride] = row

    def pixel(self, x, y, color=None):
        ix = int(x)
        iy = int(y)
        if ix < 0 or iy < 0 or ix >= self.width or iy >= self.height:
            return 0
        idx = iy * self.stride + (ix >> 1)
        if color is None:
            b = self.buf[idx]
            return (b >> 4) & 0x0F if (ix & 1) == 0 else (b & 0x0F)
        c = int(color) & 0x0F
        if (ix & 1) == 0:
            self.buf[idx] = (self.buf[idx] & 0x0F) | (c << 4)
        else:
            self.buf[idx] = (self.buf[idx] & 0xF0) | c
        return c

    def hline(self, x, y, w, color):
        ix = int(x)
        iy = int(y)
        iw = int(w)
        if iy < 0 or iy >= self.height or iw <= 0:
            return
        x0 = max(0, ix)
        x1 = min(self.width, ix + iw)
        if x0 >= x1:
            return
        c = int(color) & 0x0F
        row_off = iy * self.stride
        # Leading odd pixel
        if x0 & 1:
            idx = row_off + (x0 >> 1)
            self.buf[idx] = (self.buf[idx] & 0xF0) | c
            x0 += 1
        # Middle byte-aligned pairs
        pair_end = x1 & ~1
        if pair_end > x0:
            packed = (c << 4) | c
            b0 = row_off + (x0 >> 1)
            b1 = row_off + (pair_end >> 1)
            self.buf[b0:b1] = bytes((packed,)) * (b1 - b0)
        # Trailing even pixel
        if x1 & 1 and pair_end < x1:
            idx = row_off + (pair_end >> 1)
            self.buf[idx] = (self.buf[idx] & 0x0F) | (c << 4)

    def vline(self, x, y, h, color):
        ix = int(x)
        iy = int(y)
        ih = int(h)
        if ix < 0 or ix >= self.width or ih <= 0:
            return
        y0 = max(0, iy)
        y1 = min(self.height, iy + ih)
        c = int(color) & 0x0F
        if (ix & 1) == 0:
            hi = c << 4
            for cy in range(y0, y1):
                idx = cy * self.stride + (ix >> 1)
                self.buf[idx] = (self.buf[idx] & 0x0F) | hi
        else:
            for cy in range(y0, y1):
                idx = cy * self.stride + (ix >> 1)
                self.buf[idx] = (self.buf[idx] & 0xF0) | c

    def fill_rect(self, x, y, w, h, color):
        ix, iy, iw, ih = int(x), int(y), int(w), int(h)
        if iw <= 0 or ih <= 0:
            return
        y0 = max(0, iy)
        y1 = min(self.height, iy + ih)
        for cy in range(y0, y1):
            self.hline(ix, cy, iw, color)

    def rect(self, x, y, w, h, color):
        ix, iy, iw, ih = int(x), int(y), int(w), int(h)
        if iw <= 0 or ih <= 0:
            return
        self.hline(ix, iy, iw, color)
        if ih > 1:
            self.hline(ix, iy + ih - 1, iw, color)
        if ih > 2:
            self.vline(ix, iy + 1, ih - 2, color)
            if iw > 1:
                self.vline(ix + iw - 1, iy + 1, ih - 2, color)

    def line(self, x0, y0, x1, y1, color):
        ix0, iy0, ix1, iy1 = int(x0), int(y0), int(x1), int(y1)
        dx = abs(ix1 - ix0)
        dy = -abs(iy1 - iy0)
        sx = 1 if ix0 < ix1 else -1
        sy = 1 if iy0 < iy1 else -1
        err = dx + dy
        while True:
            self.pixel(ix0, iy0, color)
            if ix0 == ix1 and iy0 == iy1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                ix0 += sx
            if e2 <= dx:
                err += dx
                iy0 += sy

    def text(self, s, x, y, color):
        # Fallback if ui.fonts is unavailable: draw minimal 5x7 glyph blocks
        try:
            from ui.fonts import FONT_DEFAULT, draw_text_6x8
            draw_text_6x8(self, str(s), int(x), int(y), int(color) & 0x0F, memoryview(FONT_DEFAULT))
        except Exception:
            pass

    def blit(self, src_buf, x, y, w=None, h=None):
        if isinstance(src_buf, GS4SoftwareCanvas):
            sw, sh, sb = src_buf.width, src_buf.height, src_buf.buf
        else:
            if w is None or h is None:
                return
            sw, sh, sb = int(w), int(h), src_buf
        s_stride = (sw + 1) // 2
        ix, iy = int(x), int(y)
        for sy in range(sh):
            dy = iy + sy
            if dy < 0 or dy >= self.height:
                continue
            for sx in range(sw):
                dx = ix + sx
                if dx < 0 or dx >= self.width:
                    continue
                b = sb[sy * s_stride + (sx >> 1)]
                c = (b >> 4) & 0x0F if (sx & 1) == 0 else (b & 0x0F)
                self.pixel(dx, dy, c)


class NullDisplayBackend:
    """Headless/CI display backend (no physical device required)."""

    name = "null"

    def __init__(self, width=1280, height=720, bpp=16):
        self.width = int(width)
        self.height = int(height)
        self.bpp = int(bpp)
        self.available = True
        self.flush_count = 0

    def open(self):
        return True

    def flush(self, src_buf, src_w, src_h, lut, scale=1):
        self.flush_count += 1
        return True

    def close(self):
        pass


class LinuxFbBackend:
    """
    Direct Linux framebuffer (/dev/fb0) backend supporting 16bpp RGB565 and 32bpp XRGB8888
    via mmap (with seek+write fallback). Also supports an injected mock bytearray for tests.
    """

    name = "fbdev"

    def __init__(self, fb_path="/dev/fb0", width=1280, height=720, bpp=None, sysfs_fb_dir="/sys/class/graphics/fb0", mock_buf=None):
        self.fb_path = fb_path
        self.sysfs_fb_dir = sysfs_fb_dir
        self.width = int(width)
        self.height = int(height)
        self.bpp = int(bpp) if bpp is not None else 32
        self.stride = self.width * (self.bpp // 8)
        self._mock_buf = mock_buf
        self._fd = None
        self._mm = None
        self._shadow = None
        self.available = False
        self.flush_count = 0

    def _probe_sysfs_geometry(self):
        if self._mock_buf is not None:
            return
        try:
            with open(self.sysfs_fb_dir + "/virtual_size", "r") as f:
                parts = f.read().strip().split(",")
                if len(parts) == 2:
                    self.width = int(parts[0])
                    self.height = int(parts[1])
        except Exception:
            pass
        try:
            with open(self.sysfs_fb_dir + "/bits_per_pixel", "r") as f:
                b = int(f.read().strip())
                if b in (16, 32):
                    self.bpp = b
        except Exception:
            pass
        self.stride = self.width * (self.bpp // 8)
        try:
            with open(self.sysfs_fb_dir + "/stride", "r") as f:
                st = int(f.read().strip())
                if st >= self.stride:
                    self.stride = st
        except Exception:
            pass

    def open(self):
        if self._mock_buf is not None:
            self.stride = self.width * (self.bpp // 8)
            self.available = True
            return True
        if getattr(sys, "platform", "") != "linux":
            return False
        self._probe_sysfs_geometry()
        try:
            flags = getattr(os, "O_RDWR", 2)
            self._fd = os.open(self.fb_path, flags)
            fb_size = self.stride * self.height
            if mmap is not None:
                try:
                    self._mm = mmap.mmap(self._fd, fb_size)
                except Exception:
                    self._mm = None
            if self._mm is None:
                self._shadow = bytearray(fb_size)
            self.available = True
            return True
        except Exception:
            self.close()
            return False

    def flush(self, src_buf, src_w, src_h, lut, scale=1):
        if not self.available:
            return False
        target = self._mock_buf if self._mock_buf is not None else (self._mm if self._mm is not None else self._shadow)
        if target is None:
            return False
        if self.bpp == 16:
            blit_gs4_to_rgb565_scaled(
                src_buf, src_w, src_h, lut, target,
                self.width, self.height, scale=scale, dst_stride_bytes=self.stride,
            )
        else:
            blit_gs4_to_xrgb8888_scaled(
                src_buf, src_w, src_h, lut, target,
                self.width, self.height, scale=scale, dst_stride_bytes=self.stride,
            )
        if self._mock_buf is None and self._mm is None and self._fd is not None and self._shadow is not None:
            try:
                os.lseek(self._fd, 0, 0)
                os.write(self._fd, self._shadow)
            except Exception:
                return False
        self.flush_count += 1
        return True

    def close(self):
        if self._mm is not None:
            try:
                self._mm.close()
            except Exception:
                pass
            self._mm = None
        if self._fd is not None:
            try:
                os.close(self._fd)
            except Exception:
                pass
            self._fd = None
        self._shadow = None
        self.available = False


class Sdl2WindowBackend:
    """
    Optional SDL2 windowed dev preview backend via ctypes (for desktop Linux / WSL2 hosts
    when /dev/fb0 is absent). Silently unavailable if libSDL2 cannot be loaded.
    """

    name = "sdl2"

    SDL_INIT_VIDEO = 0x00000020
    SDL_WINDOW_SHOWN = 0x00000004
    SDL_WINDOWPOS_CENTERED = 0x2FFF0000
    SDL_PIXELFORMAT_ARGB8888 = 0x16362004
    SDL_TEXTUREACCESS_STREAMING = 1

    SDL_QUIT = 0x100
    SDL_KEYDOWN = 0x300
    SDL_KEYUP = 0x301
    SDL_MOUSEMOTION = 0x400
    SDL_MOUSEBUTTONDOWN = 0x401

    _SDLK_SPECIAL = {
        13: "ENTER",
        27: "ESC",
        8: "BACKSPACE",
        9: "TAB",
        32: "SPACE",
        127: "DEL",
        0x4000003A: "F1",
        0x4000003B: "F2",
        0x4000003C: "F3",
        0x4000003D: "F4",
        0x4000003E: "F5",
        0x4000003F: "F6",
        0x40000040: "F7",
        0x40000041: "F8",
        0x40000042: "F9",
        0x40000043: "F10",
        0x4000004F: "RIGHT",
        0x40000050: "LEFT",
        0x40000051: "DOWN",
        0x40000052: "UP",
        0x40000058: "ENTER",  # KP_ENTER
    }
    _SHIFT_MAP = {
        "1": "!", "2": "@", "3": "#", "4": "$", "5": "%", "6": "^", "7": "&", "8": "*", "9": "(", "0": ")",
        "-": "_", "=": "+", "[": "{", "]": "}", "\\": "|", ";": ":", "'": '"', "`": "~", ",": "<", ".": ">", "/": "?",
    }

    def __init__(self, width=1280, height=720, title="PinhOS uConsole CM5"):
        self.width = int(width)
        self.height = int(height)
        self.bpp = 32
        self.title = str(title)
        self._sdl = None
        self._win = None
        self._ren = None
        self._tex = None
        self._rgba_buf = None
        self._ev_buf = None
        self.available = False
        self.flush_count = 0
        self.quit_requested = False

    def open(self):
        if ctypes is None:
            return False
        sdl = None
        for lib_name in ("libSDL2-2.0.so.0", "libSDL2.so", "SDL2.dll"):
            try:
                sdl = ctypes.CDLL(lib_name)
                break
            except Exception:
                sdl = None
        if sdl is None:
            return False
        try:
            sdl.SDL_Init.argtypes = [ctypes.c_uint32]
            sdl.SDL_Init.restype = ctypes.c_int
            if sdl.SDL_Init(self.SDL_INIT_VIDEO) != 0:
                return False

            sdl.SDL_CreateWindow.argtypes = [
                ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_uint32,
            ]
            sdl.SDL_CreateWindow.restype = ctypes.c_void_p
            win = sdl.SDL_CreateWindow(
                self.title.encode("utf-8"),
                self.SDL_WINDOWPOS_CENTERED,
                self.SDL_WINDOWPOS_CENTERED,
                self.width,
                self.height,
                self.SDL_WINDOW_SHOWN,
            )
            if not win:
                return False

            sdl.SDL_CreateRenderer.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32]
            sdl.SDL_CreateRenderer.restype = ctypes.c_void_p
            ren = sdl.SDL_CreateRenderer(win, -1, 0)
            if not ren:
                sdl.SDL_DestroyWindow(win)
                return False

            sdl.SDL_CreateTexture.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ]
            sdl.SDL_CreateTexture.restype = ctypes.c_void_p
            tex = sdl.SDL_CreateTexture(
                ren,
                self.SDL_PIXELFORMAT_ARGB8888,
                self.SDL_TEXTUREACCESS_STREAMING,
                self.width,
                self.height,
            )
            if not tex:
                sdl.SDL_DestroyRenderer(ren)
                sdl.SDL_DestroyWindow(win)
                return False

            sdl.SDL_UpdateTexture.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
            sdl.SDL_RenderClear.argtypes = [ctypes.c_void_p]
            sdl.SDL_RenderCopy.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            sdl.SDL_RenderPresent.argtypes = [ctypes.c_void_p]
            sdl.SDL_DestroyTexture.argtypes = [ctypes.c_void_p]
            sdl.SDL_DestroyRenderer.argtypes = [ctypes.c_void_p]
            sdl.SDL_DestroyWindow.argtypes = [ctypes.c_void_p]
            sdl.SDL_Quit.argtypes = []
            sdl.SDL_PumpEvents.argtypes = []
            sdl.SDL_PollEvent.argtypes = [ctypes.c_void_p]
            sdl.SDL_PollEvent.restype = ctypes.c_int

            self._sdl = sdl
            self._win = win
            self._ren = ren
            self._tex = tex
            self._rgba_buf = bytearray(self.width * self.height * 4)
            self._rgba_ptr = (ctypes.c_uint8 * len(self._rgba_buf)).from_buffer(self._rgba_buf)
            self._ev_buf = (ctypes.c_uint8 * 64)()
            self.available = True
            return True
        except Exception:
            self.close()
            return False

    def poll_events(self, scale=1):
        """Drain SDL2 window keyboard/mouse/quit events into PinhOS event dicts."""
        if not self.available or self._sdl is None or self._ev_buf is None:
            return []
        import struct
        from boards.base import MOD_NONE, MOD_SHIFT, MOD_CTRL, MOD_ALT, MOD_META

        out = []
        sc = max(1, int(scale))
        for _ in range(32):
            if self._sdl.SDL_PollEvent(ctypes.byref(self._ev_buf)) == 0:
                break
            raw = bytes(self._ev_buf)
            ev_type = struct.unpack_from("<I", raw, 0)[0]
            if ev_type == self.SDL_QUIT:
                self.quit_requested = True
                raise KeyboardInterrupt("SDL2 window closed")
            if ev_type == self.SDL_KEYDOWN:
                # SDL_KeyboardEvent: type(0), ts(4), winID(8), state(12), repeat(13), pad(14,15),
                # keysym.scancode(16), keysym.sym(20), keysym.mod(24)
                sym = struct.unpack_from("<I", raw, 20)[0]
                kmod = struct.unpack_from("<H", raw, 24)[0]
                mods = MOD_NONE
                if kmod & 0x0003:  # KMOD_LSHIFT | KMOD_RSHIFT
                    mods |= MOD_SHIFT
                if kmod & 0x00C0:  # KMOD_LCTRL | KMOD_RCTRL
                    mods |= MOD_CTRL
                if kmod & 0x0300:  # KMOD_LALT | KMOD_RALT
                    mods |= MOD_ALT
                if kmod & 0x0C00:  # KMOD_LGUI | KMOD_RGUI
                    mods |= MOD_META

                key_name = self._SDLK_SPECIAL.get(sym)
                if key_name is None and 33 <= sym <= 126:
                    ch = chr(sym)
                    if (mods & MOD_CTRL) and "a" <= ch <= "z":
                        key_name = ch.upper()
                    elif mods & MOD_SHIFT:
                        key_name = ch.upper() if ("a" <= ch <= "z") else self._SHIFT_MAP.get(ch, ch)
                    else:
                        key_name = ch
                if key_name is not None:
                    out.append({"type": "key", "key": key_name, "modifiers": mods, "source": "sdl2"})
            elif ev_type == self.SDL_MOUSEBUTTONDOWN:
                # SDL_MouseButtonEvent: button at offset 16 (1=left, 3=right)
                btn = raw[16]
                if btn == 1:
                    out.append({"type": "key", "key": "ENTER", "modifiers": MOD_NONE, "source": "sdl2"})
                elif btn == 3:
                    out.append({"type": "key", "key": "ESC", "modifiers": MOD_NONE, "source": "sdl2"})
            elif ev_type == self.SDL_MOUSEMOTION:
                # SDL_MouseMotionEvent: x(20), y(24), xrel(28), yrel(32)
                mx, my, dx, dy = struct.unpack_from("<iiii", raw, 20)
                out.append({
                    "type": "pointer",
                    "x": max(0, mx // sc),
                    "y": max(0, my // sc),
                    "dx": dx,
                    "dy": dy,
                    "buttons": 0,
                    "source": "sdl2",
                })
        return out

    def flush(self, src_buf, src_w, src_h, lut, scale=1):
        if not self.available or self._sdl is None or self._rgba_buf is None:
            return False
        blit_gs4_to_xrgb8888_scaled(
            src_buf, src_w, src_h, lut, self._rgba_buf,
            self.width, self.height, scale=scale, dst_stride_bytes=self.width * 4,
        )
        try:
            self._sdl.SDL_PumpEvents()
            self._sdl.SDL_UpdateTexture(self._tex, None, ctypes.byref(self._rgba_ptr), self.width * 4)
            self._sdl.SDL_RenderClear(self._ren)
            self._sdl.SDL_RenderCopy(self._ren, self._tex, None, None)
            self._sdl.SDL_RenderPresent(self._ren)
            self.flush_count += 1
            return True
        except Exception:
            return False

    def close(self):
        if self._sdl is not None:
            try:
                if self._tex:
                    self._sdl.SDL_DestroyTexture(self._tex)
                if self._ren:
                    self._sdl.SDL_DestroyRenderer(self._ren)
                if self._win:
                    self._sdl.SDL_DestroyWindow(self._win)
                self._sdl.SDL_Quit()
            except Exception:
                pass
        self._sdl = None
        self._win = None
        self._ren = None
        self._tex = None
        self._rgba_buf = None
        self.available = False


def create_display_backend(mode="auto", width=1280, height=720, fb_path="/dev/fb0", mock_fb_buf=None, mock_fb_bpp=16):
    """
    Factory for the uConsole Linux display backend:
      - 'null' / 'virtual': NullDisplayBackend (headless/CI)
      - 'fbdev': LinuxFbBackend (/dev/fb0 or mock_fb_buf)
      - 'sdl2': Sdl2WindowBackend (desktop Linux/WSL2 preview, falls back to NullDisplayBackend)
      - 'auto': tries fbdev -> sdl2 (if DISPLAY/WAYLAND_DISPLAY set) -> null
    """
    m = str(mode or "auto").strip().lower()
    if mock_fb_buf is not None:
        be = LinuxFbBackend(fb_path=fb_path, width=width, height=height, bpp=mock_fb_bpp, mock_buf=mock_fb_buf)
        be.open()
        return be

    if m in ("null", "virtual", "headless", "none"):
        be = NullDisplayBackend(width=width, height=height)
        be.open()
        return be

    if m in ("fbdev", "fb", "fb0"):
        be = LinuxFbBackend(fb_path=fb_path, width=width, height=height)
        if be.open():
            return be
        return NullDisplayBackend(width=width, height=height)

    if m == "sdl2":
        be = Sdl2WindowBackend(width=width, height=height)
        if be.open():
            return be
        return NullDisplayBackend(width=width, height=height)

    # Auto mode: prefer /dev/fb0 on real Linux uConsole, then SDL2 if GUI session present
    fb = LinuxFbBackend(fb_path=fb_path, width=width, height=height)
    if fb.open():
        return fb

    has_gui_env = False
    if hasattr(os, "getenv"):
        try:
            has_gui_env = bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))
        except Exception:
            has_gui_env = False
    if has_gui_env:
        sdl = Sdl2WindowBackend(width=width, height=height)
        if sdl.open():
            return sdl

    be = NullDisplayBackend(width=width, height=height)
    be.open()
    return be
