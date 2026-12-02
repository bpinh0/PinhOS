# PinhOS Phase 5.1 — Zero-Dependency Transient On-Screen QR Renderer (ui/qr.py)
# Supports ISO/IEC 18004 QR Code Versions 1-3 (plus V4-L fallback up to 78B), ECC-L,
# Byte Mode, crisp integer scaling centered on 320x320 GUI + TUI ASCII block fallback.
# Transient module: unloaded via MemGuard.reclaim() / sys.modules.pop('ui.qr', None).
# Zero hardcoded GPIO pins.

import gc
import sys
import time


# (version, size, data_codewords, ec_codewords, max_bytes, align_pos)
_VER_SPEC = (
    (1, 21, 19, 7, 17, 0),
    (2, 25, 34, 10, 32, 18),
    (3, 29, 55, 15, 53, 22),
    (4, 33, 80, 20, 78, 26),
)


def _sleep_ms(ms):
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(int(ms))
    else:
        time.sleep(ms / 1000.0)


def _gf_mul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a <<= 1
        if a & 0x100:
            a ^= 0x11D
        b >>= 1
    return r


def _rs_gen_poly(ec_len):
    poly = [1]
    exp = 1
    for _ in range(ec_len):
        nxt = [0] * (len(poly) + 1)
        for j in range(len(poly)):
            nxt[j] ^= poly[j]
            nxt[j + 1] ^= _gf_mul(poly[j], exp)
        poly = nxt
        exp = _gf_mul(exp, 2)
    return poly


def _rs_encode(data, ec_len):
    gen = _rs_gen_poly(ec_len)
    rem = bytearray(ec_len)
    for b in data:
        factor = b ^ rem[0]
        for j in range(ec_len - 1):
            rem[j] = rem[j + 1] ^ _gf_mul(gen[j + 1], factor)
        rem[ec_len - 1] = _gf_mul(gen[ec_len], factor)
    return rem


def _format_bits(mask):
    # ECC Level L = 0b01; 5-bit payload = (0b01 << 3) | mask
    d = (1 << 3) | (mask & 7)
    rem = d << 10
    for i in range(4, -1, -1):
        if rem & (1 << (i + 10)):
            rem ^= 0x537 << i
    return ((d << 10) | rem) ^ 0x5412


def _mask_bit(mask, r, c):
    if mask == 0:
        return ((r + c) & 1) == 0
    if mask == 1:
        return (r & 1) == 0
    if mask == 2:
        return (c % 3) == 0
    if mask == 3:
        return ((r + c) % 3) == 0
    if mask == 4:
        return (((r >> 1) + (c // 3)) & 1) == 0
    if mask == 5:
        return ((r * c) & 1) + ((r * c) % 3) == 0
    if mask == 6:
        return ((((r * c) & 1) + ((r * c) % 3)) & 1) == 0
    return ((((r + c) & 1) + ((r * c) % 3)) & 1) == 0


def _place_finder(mat, func, size, r0, c0):
    for dr in range(-1, 8):
        r = r0 + dr
        if r < 0 or r >= size:
            continue
        for dc in range(-1, 8):
            c = c0 + dc
            if c < 0 or c >= size:
                continue
            if 0 <= dr <= 6 and 0 <= dc <= 6:
                dark = (
                    dr in (0, 6) or dc in (0, 6) or
                    (2 <= dr <= 4 and 2 <= dc <= 4)
                )
            else:
                dark = False
            mat[r][c] = 1 if dark else 0
            func[r][c] = 1


def _place_align(mat, func, cr, cc):
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            dark = (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0))
            mat[cr + dr][cc + dc] = 1 if dark else 0
            func[cr + dr][cc + dc] = 1


def _write_format(mat, size, fmt):
    # Bit 14 is MSB, Bit 0 is LSB
    coords1 = (
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    )
    coords2 = (
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    )
    for i in range(15):
        bit = (fmt >> (14 - i)) & 1
        r1, c1 = coords1[i]
        r2, c2 = coords2[i]
        mat[r1][c1] = bit
        mat[r2][c2] = bit


def _penalty(mat, size):
    score = 0
    # Rule 1: runs of 5+ identical modules in rows & cols
    for r in range(size):
        row = mat[r]
        run = 1
        for c in range(1, size):
            if row[c] == row[c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for c in range(size):
        run = 1
        for r in range(1, size):
            if mat[r][c] == mat[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    # Rule 2: 2x2 blocks of same color
    for r in range(size - 1):
        r0 = mat[r]
        r1 = mat[r + 1]
        for c in range(size - 1):
            v = r0[c]
            if v == r0[c + 1] == r1[c] == r1[c + 1]:
                score += 3
    # Rule 4: balance of dark modules
    dark = 0
    for r in range(size):
        for c in range(size):
            dark += mat[r][c]
    pct = (dark * 100) // (size * size)
    score += (abs(pct - 50) // 5) * 10
    return score


def encode_qr(text):
    """
    Encode UTF-8 text into a Version 1-3 (or V4-L fallback) ECC-L QR matrix.
    Returns (version, size, rows) where rows is a list of `size` bytearrays (0/1).
    """
    raw = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    n = len(raw)
    spec = None
    for s in _VER_SPEC:
        if n <= s[4]:
            spec = s
            break
    if spec is None:
        raise ValueError("QR payload too long ({}B > 78B)".format(n))

    ver, size, data_cw, ec_cw, _max_b, align = spec

    # Build Byte-mode bit buffer: 0100 + 8-bit length + payload + terminator + pad
    bits = []
    for i in range(3, -1, -1):
        bits.append((0x4 >> i) & 1)
    for i in range(7, -1, -1):
        bits.append((n >> i) & 1)
    for b in raw:
        for i in range(7, -1, -1):
            bits.append((b >> i) & 1)

    max_bits = data_cw * 8
    term = min(4, max_bits - len(bits))
    for _ in range(term):
        bits.append(0)
    while len(bits) & 7:
        bits.append(0)

    cw = bytearray()
    for i in range(0, len(bits), 8):
        val = 0
        for j in range(8):
            val = (val << 1) | bits[i + j]
        cw.append(val)
    bits = None

    pad_idx = 0
    while len(cw) < data_cw:
        cw.append(0xEC if (pad_idx & 1) == 0 else 0x11)
        pad_idx += 1

    ec = _rs_encode(cw, ec_cw)
    all_cw = bytes(cw) + bytes(ec)

    # Allocate base matrix + function-pattern mask
    base = [bytearray(size) for _ in range(size)]
    func = [bytearray(size) for _ in range(size)]

    _place_finder(base, func, size, 0, 0)
    _place_finder(base, func, size, 0, size - 7)
    _place_finder(base, func, size, size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        v = 1 if (i & 1) == 0 else 0
        if not func[6][i]:
            base[6][i] = v
            func[6][i] = 1
        if not func[i][6]:
            base[i][6] = v
            func[i][6] = 1

    # Alignment pattern (V2+)
    if align:
        _place_align(base, func, align, align)

    # Dark module + reserve format info cells
    base[size - 8][8] = 1
    func[size - 8][8] = 1
    for i in range(9):
        if i != 6:
            func[8][i] = 1
            func[i][8] = 1
    for i in range(8):
        func[8][size - 1 - i] = 1
    for i in range(7):
        func[size - 1 - i][8] = 1

    # Zig-zag data + EC bit placement
    total_bits = len(all_cw) * 8
    bit_i = 0
    up = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        r_range = range(size - 1, -1, -1) if up else range(size)
        for r in r_range:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    if bit_i < total_bits:
                        b = (all_cw[bit_i >> 3] >> (7 - (bit_i & 7))) & 1
                    else:
                        b = 0
                    base[r][c] = b
                    bit_i += 1
        up = not up
        col -= 2

    # Choose best mask (0..7)
    best_mask = 0
    best_score = 1 << 30
    best_mat = None
    for m in range(8):
        cand = [bytearray(row) for row in base]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and _mask_bit(m, r, c):
                    cand[r][c] ^= 1
        _write_format(cand, size, _format_bits(m))
        sc = _penalty(cand, size)
        if sc < best_score:
            best_score = sc
            best_mask = m
            best_mat = cand

    base = None
    func = None
    gc.collect()
    return ver, size, best_mat


def qr_to_ascii(rows, dark="##", light="  ", quiet=1):
    """Render QR matrix into ASCII block lines for TUI or serial fallback."""
    size = len(rows)
    w = size + 2 * quiet
    lines = []
    blank = light * w
    for _ in range(quiet):
        lines.append(blank)
    for row in rows:
        parts = [light * quiet]
        for v in row:
            parts.append(dark if v else light)
        parts.append(light * quiet)
        lines.append("".join(parts))
    for _ in range(quiet):
        lines.append(blank)
    return lines


def _qr_colors(theme):
    """Pick high-contrast (dark_idx, light_idx, bg_idx, accent_idx, text_idx) for any theme."""
    if theme is None:
        return 0, 15, 0, 3, 15
    try:
        bg_c = theme.color("bg")
        txt_c = theme.color("text")
        acc_c = theme.color("accent")
        bg_r = theme.rgb565("bg")
        txt_r = theme.rgb565("text")
        # Approximate luminance from RGB565 (R:5, G:6, B:5)
        def _lum(v):
            r = (v >> 11) & 31
            g = (v >> 5) & 63
            b = v & 31
            return r * 2 + g * 3 + b
        if _lum(bg_r) > _lum(txt_r):
            # Light theme (e.g. arctic_daylight): bg is light, text is dark
            return txt_c, bg_c, bg_c, acc_c, txt_c
        return bg_c, txt_c, bg_c, acc_c, txt_c
    except Exception:
        return 0, 15, 0, 3, 15


def render_qr_on_board(board, rows, title="QR CODE", subtitle="", footer="[ENT/ESC] Close", theme=None, tui=False):
    """
    Render a QR matrix centered on the board display (320x320).
    GUI mode: crisp integer pixel scaling with high-contrast quiet zone.
    TUI mode: ASCII block fallback centered on screen.
    Returns scale (px/module in GUI, 1 in TUI).
    """
    w = getattr(board, "display_width", 320)
    h = getattr(board, "display_height", 320)
    compact = (w < 280) or (h < 200)
    dark_c, light_c, bg_c, acc_c, txt_c = _qr_colors(theme)
    size = len(rows)

    hdr_h = 14 if compact else 22
    ftr_h = 14 if compact else 18
    sub_h = 10 if (subtitle and compact) else (16 if subtitle else 0)
    max_ch = max(8, (w - 8) // 6)

    board.fill(bg_c)
    # Header bar
    board.fill_rect(0, 0, w, hdr_h, acc_c)
    hdr_fg = bg_c if acc_c != bg_c else txt_c
    board.text(str(title)[:max_ch], 4 if compact else 8, max(2, (hdr_h - 8) // 2), hdr_fg)

    if tui:
        lines = qr_to_ascii(rows, dark="#", light=" ", quiet=1)
        lh = 8
        y0 = max(hdr_h + 2, (h - ftr_h - sub_h - len(lines) * lh) // 2 + hdr_h // 2)
        for i, ln in enumerate(lines):
            ly = y0 + i * lh
            if ly + lh > h - ftr_h - sub_h - 2:
                break
            x0 = max(2, (w - len(ln) * 6) // 2)
            board.text(ln[:max_ch], x0, ly, txt_c)
        scale = 1
    else:
        quiet = 1 if compact else 2
        avail_w = max(24, w - (8 if compact else 24))
        avail_h = max(24, h - hdr_h - ftr_h - sub_h - (4 if compact else 36))
        total_mod = size + 2 * quiet
        min_sc = 1 if compact else 2
        scale = max(min_sc, min(avail_w // total_mod, avail_h // total_mod))
        box_px = total_mod * scale
        bx = max(0, (w - box_px) // 2)
        by = hdr_h + (2 if compact else 4) + max(0, (avail_h - box_px) // 2)
        # Light quiet zone
        board.fill_rect(bx, by, box_px, box_px, light_c)
        ox = bx + quiet * scale
        oy = by + quiet * scale
        for r in range(size):
            row = rows[r]
            ry = oy + r * scale
            for c in range(size):
                if row[c]:
                    board.fill_rect(ox + c * scale, ry, scale, scale, dark_c)

    if subtitle:
        s = str(subtitle)[:max_ch]
        sx = max(2, (w - len(s) * 6) // 2)
        board.text(s, sx, h - ftr_h - (10 if compact else 14), txt_c)
    if footer:
        board.fill_rect(0, h - ftr_h, w, ftr_h, acc_c)
        f = str(footer)[:max_ch]
        fx = max(2, (w - len(f) * 6) // 2)
        board.text(f, fx, h - ftr_h + max(2, (ftr_h - 8) // 2), hdr_fg)
    board.show()
    return scale


def show_qr_modal(board, ui, text, title="SCAN QR CODE", subtitle="", footer="[ENT/ESC] Close", idle_cb=None):
    """
    Display a transient full-screen QR modal (GUI pixel-scaled or TUI ASCII fallback)
    and wait until dismissed. Keeps WDT fed and optional idle_cb() stepped.
    """
    ver, size, rows = encode_qr(text)
    theme = ui.theme if ui is not None else None
    is_tui = bool(ui is not None and getattr(ui, "mode", "gui") == "tui")
    sub = subtitle or str(text)[:50]
    render_qr_on_board(
        board, rows,
        title="{} (V{})".format(title, ver),
        subtitle=sub,
        footer=footer,
        theme=theme,
        tui=is_tui,
    )
    rows = None
    gc.collect()

    board.clear_input()
    poll_fn = getattr(board, "poll_key", None) or getattr(board, "read_key", None)
    try:
        while True:
            try:
                _w = sys.modules.get("__pinhos_wdt__")
                if _w is not None:
                    _w.feed()
            except Exception:
                pass
            if idle_cb is not None:
                try:
                    if idle_cb() is True:
                        break
                except Exception:
                    pass
            k = poll_fn() if poll_fn else None
            if k:
                ku = str(k).upper()
                if ku in ("ENTER", "RETURN", "ESC", "SPACE", " ", "Q", "BACK", "BACKSPACE"):
                    board.beep(1100, 10)
                    break
            _sleep_ms(25)
    except KeyboardInterrupt:
        pass

    if ui is not None:
        ui.mark_all_dirty(True)
    board.clear_input()
    gc.collect()
    return True
