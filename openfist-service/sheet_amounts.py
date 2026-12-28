"""sheet_amounts.py -- 10bg CAP4 N5: the amount his words change a spreadsheet's numbers by ("raise ... by 10%", "halve ..."),
read by code and never by the model, and the new number written as the cell wrote the old one. `own_sheets` uses both."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Dict, Optional

import table_ask as T

# a number changed by an amount: "raise ... by 10%", "add 5 to every price", "take 10% off", "double ..."
_N = r"(?<![@\w.])(?:[$€£]\s?)?(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<pct>%|per\s*cent\b|percent\b)?(?![\w%]|[.,]\d)"
_UP_BY_RE = re.compile(r"^(?:raise|increase|bump|up|put|mark)\b.*?\bby\s+(?:an?\s+extra\s+)?" + _N, re.I)
_DOWN_BY_RE = re.compile(r"^(?:lower|reduce|decrease|cut|drop|discount|mark\s+down|bring\s+down)\b.*?\bby\s+" + _N, re.I)
_ADD_TO_RE = re.compile(r"^(?:add|put)\s+" + _N + r"\s+(?:on\s*to|to|on)\s+(?!(?:the\s+|my\s+)?(?:" + T.HERE + r"|@\d))", re.I)
_TAKE_OFF_RE = re.compile(r"^(?:take|knock|cut|deduct|subtract)\s+" + _N + r"\s+(?:off|from)\s+(?!(?:the\s+|my\s+)?(?:" + T.HERE + r"|@\d))", re.I)
_TIMES_RE = re.compile(r"^(?P<do>multiply|divide)\b.*?\bby\s+" + _N, re.I)
_FOLD_RE = re.compile(r"^(?P<do>double|triple|treble|quadruple|halve)\s+(?!(?:check|click|space|sided)\b)|^(?:cut|reduce)\b.*?\b(?P<half>in\s+half|by\s+half)\b", re.I)
_FOLDS = {"double": 2, "triple": 3, "treble": 3, "quadruple": 4}


def amount(words: str) -> Optional[Dict[str, Any]]:
    """What his words do to a number, read by code and never by the model: new = old * times + plus. None = no such change, or two of them."""
    t = words.strip()
    fold = _FOLD_RE.match(t)
    if len(re.findall(r"\bby\s+(?:an?\s+extra\s+)?[$€£]?\s?\d", t, re.I)) + (1 if fold else 0) > 1:
        return None
    if fold:
        do = (fold.group("do") or "halve").lower()
        return {"times": Decimal(_FOLDS[do]) if do in _FOLDS else Decimal("0.5"), "plus": Decimal(0), "said": {"halve": "halved", "double": "doubled"}.get(do, f"times {_FOLDS.get(do)}"), "n": ""}
    for rx, sign in ((_UP_BY_RE, 1), (_ADD_TO_RE, 1), (_DOWN_BY_RE, -1), (_TAKE_OFF_RE, -1), (_TIMES_RE, 0)):
        m = rx.match(t)
        if not m:
            continue
        if rx is _UP_BY_RE and re.match(r"(?:put|mark)\b", t, re.I):          # "put the prices up by 5", "mark them down by 5": the word decides
            way = re.search(r"\b(up|down)\b", t[:m.start("n")], re.I)
            if not way:
                return None
            sign = 1 if way.group(1).lower() == "up" else -1
        n = T.money(m.group("n"))
        if not n:
            return None
        if sign == 0:
            if m.group("pct"):
                return None
            times = n if m.group("do").lower() == "multiply" else 1 / n
            return {"times": times, "plus": Decimal(0), "said": f"{'multiplied' if m.group('do').lower() == 'multiply' else 'divided'} by {T.plain(n)}", "n": m.group("n")}
        said = f"{'raised' if sign > 0 else 'lowered'} by {T.plain(n)}{'%' if m.group('pct') else ''}"
        return {"times": 1 + sign * n / 100, "plus": Decimal(0), "said": said, "n": m.group("n")} if m.group("pct") else {"times": Decimal(1), "plus": sign * n, "said": said, "n": m.group("n")}
    return None


def written_like(was: str, value: Decimal) -> str:
    """The new number as the cell wrote the old one: its $, its thousands commas, at least its decimals."""
    m = re.search(r"\d[\d,]*(?:\.(\d+))?|\.(\d+)", was)
    if not m or "(" in was or value < 0 or was.strip().startswith("-"):
        return T.plain(value)
    now = T.plain(value)
    least = 2 if "." in now and re.search(r"[$€£]", was) else 0             # $5.50, never $5.5
    short = max(least, len(m.group(1) or m.group(2) or "")) - len(now.partition(".")[2])
    if short > 0:
        now += ("" if "." in now else ".") + "0" * short
    if "," in m.group(0):
        now = f"{int(now.partition('.')[0]):,}" + (f".{now.partition('.')[2]}" if "." in now else "")
    return was[:m.start()] + now + was[m.end():]
