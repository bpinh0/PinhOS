# PinhOS Reference Showcase App — Quick Programmer Calculator (apps/quick_calc.py)
# Utility reference template demonstrating App SDK v1 (min_os, sdk_version, Dual-UI,
# zero hardcoded GPIO pins, strict SandboxPolicy compliance).

APP_META = {
    "id": "quick_calc",
    "name": "Quick Calc",
    "version": "1.0.0",
    "category": "Utility",
    "description": "Field DEC/HEX/BIN expression & bitwise calculator",
    "entry": "main",
    "min_sram": 16384,
    "min_block": 8192,
    "targets": ["picocalc", "cardputer_adv"],
    "min_os": "1.0.0-alpha.5.0",
    "sdk_version": 1,
    "ui_modes": ["gui", "tui"],
    "native_libs": [],
}

import gc
import time


def _sleep_ms(ms):
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(int(ms))
    else:
        time.sleep(ms / 1000.0)


def _eval_expr(expr):
    """Safe recursive-descent arithmetic evaluator (+, -, *, /, //, %, &, |, ^, <<, >>, 0x, 0b)."""
    s = str(expr or "").strip()
    if not s:
        return 0
    toks = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == " ":
            i += 1
            continue
        if ch in "+-*/%()&|^":
            if ch == "/" and i + 1 < n and s[i + 1] == "/":
                toks.append("//"); i += 2; continue
            toks.append(ch); i += 1; continue
        if ch in "<>" and i + 1 < n and s[i + 1] == ch:
            toks.append(ch + ch); i += 2; continue
        if ("0" <= ch <= "9") or (ch == "."):
            j = i
            if s[i:i + 2].lower() in ("0x", "0b"):
                j += 2
                while j < n and (s[j].lower() in "0123456789abcdef"):
                    j += 1
                toks.append(int(s[i:j], 0))
            else:
                has_dot = False
                while j < n and (("0" <= s[j] <= "9") or (s[j] == "." and not has_dot)):
                    if s[j] == ".":
                        has_dot = True
                    j += 1
                toks.append(float(s[i:j]) if has_dot else int(s[i:j]))
            i = j
            continue
        raise ValueError("Bad char: " + ch)

    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def take():
        v = toks[pos[0]]
        pos[0] += 1
        return v

    def parse_or():
        v = parse_xor()
        while peek() == "|":
            take(); v = int(v) | int(parse_xor())
        return v

    def parse_xor():
        v = parse_and()
        while peek() == "^":
            take(); v = int(v) ^ int(parse_and())
        return v

    def parse_and():
        v = parse_shift()
        while peek() == "&":
            take(); v = int(v) & int(parse_shift())
        return v

    def parse_shift():
        v = parse_add()
        while peek() in ("<<", ">>"):
            op = take(); r = int(parse_add())
            v = (int(v) << r) if op == "<<" else (int(v) >> r)
        return v

    def parse_add():
        v = parse_mul()
        while peek() in ("+", "-"):
            op = take(); r = parse_mul()
            v = (v + r) if op == "+" else (v - r)
        return v

    def parse_mul():
        v = parse_unary()
        while peek() in ("*", "/", "//", "%"):
            op = take(); r = parse_unary()
            if op == "*":
                v = v * r
            elif op == "/":
                v = v / r
            elif op == "//":
                v = v // r
            else:
                v = v % r
        return v

    def parse_unary():
        if peek() == "-":
            take(); return -parse_unary()
        if peek() == "+":
            take(); return parse_unary()
        if peek() == "(":
            take(); v = parse_or()
            if peek() != ")":
                raise ValueError("Missing ')'")
            take(); return v
        v = take()
        if not isinstance(v, (int, float)):
            raise ValueError("Expected number")
        return v

    res = parse_or()
    if pos[0] != len(toks):
        raise ValueError("Trailing token")
    return res


def main(ctx):
    board, ui = ctx.board, ctx.ui
    if board is None or ui is None:
        return {"error": "no board/ui"}

    from ui.widgets import StatusBar, Panel, TextView, FooterBar

    sb = StatusBar(0, 0, 320, 20, title="Quick Calc", mode_label=ui.mode_badge, right_text="DEC/HEX")
    pnl = Panel(4, 23, 312, 92, title="RESULT", rows=[
        ("DEC :", "0", "accent"),
        ("HEX :", "0x0", "ok"),
        ("BIN :", "0b0", "info"),
    ])
    tv = TextView(4, 118, 312, 154, title="HISTORY", lines=["Type expr e.g. 0xFF & 0x0F", "Ops: + - * / // % & | ^ << >>"])
    fb = FooterBar(0, 276, 320, 44, status="> _", status_kind="info", hints="ENT:Eval BKSP:Del C:Clr ESC:Exit")

    ui.clear_widgets()
    ui.add_widget(sb); ui.add_widget(pnl); ui.add_widget(tv); ui.add_widget(fb)
    ui.render(force=True)
    board.clear_input()

    buf = ""
    hist = []
    allowed = "0123456789abcdefABCDEFxXbB.+-*/%()&|^<> "
    try:
        while True:
            ctx.yield_()
            k = board.poll_key()
            if k is None:
                _sleep_ms(25)
                continue
            ku = str(k).upper()
            if ku in ("ESC", "Q"):
                break
            if ku == "BACKSPACE":
                buf = buf[:-1]
            elif ku == "C":
                buf = ""
            elif ku in ("ENTER", "RETURN"):
                if buf.strip():
                    try:
                        val = _eval_expr(buf)
                        iv = int(val)
                        dec_s = str(iv) if val == iv else "{:.4f}".format(val)
                        pnl.set_rows([
                            ("DEC :", dec_s[:28], "accent"),
                            ("HEX :", hex(iv)[:28], "ok"),
                            ("BIN :", bin(iv & 0xFFFF)[:28], "info"),
                        ])
                        hist.append("{} = {}".format(buf[:24], dec_s[:14]))
                        hist = hist[-10:]
                        tv.set_lines(hist, reset_scroll=False)
                        buf = dec_s
                        board.beep(1450, 10)
                    except Exception as e:
                        fb.update(status="ERR: " + str(e)[:32], status_kind="err")
                        board.beep(700, 15)
                        ui.render(force=False)
                        continue
            elif ku == "SPACE":
                if len(buf) < 40:
                    buf += " "
            elif len(k) == 1 and k in allowed and len(buf) < 40:
                buf += k
            fb.update(status="> {}_".format(buf[-36:]), status_kind="info")
            ui.render(force=False)
        return {"ok": True}
    finally:
        ui.clear_widgets()
        gc.collect()
