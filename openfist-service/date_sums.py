"""date_sums.py -- 10bg CAP4 N2: days between dates, the weekday of a date, a date so many days on: by the calendar, not by a model.

"How many days are there from 3 March 2027 to 19 June 2027", "how many weeks until 14 August", "what day of the week is
2027-08-14", "what date is 90 days from today". Read from the whole question or not at all. A date in figures alone that
two countries read two ways (3/4/2027) is not guessed at. "Today" is his day, in the scheduler's own time zone.
Nothing here imports openfist_main."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, Optional, Tuple

import scheduler

WORKFLOW, STEP = "info.dates", "__date_sums__"
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_M = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_DAYS = r"(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+)?"
_D = (r"(?P<{0}>" + _DAYS + r"(?:the\s+)?(?:\d{{4}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?" + _M + r"(?:,?\s+\d{{4}})?|"
      + _M + r"\s+(?:the\s+)?\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?|today|now|tomorrow|yesterday|christmas(?:\s+day)?|new\s+year'?s\s+day))")
_UNIT = r"(?P<unit>days|weeks)"
_LEAD_RE = re.compile(r"^\s*(?:(?:hey|ok(?:ay)?|openfist|please|can you|could you|tell me|work out|calculate|do you know|and|so)\b[,:]?\s+)*", re.I)
_BETWEEN_RE = re.compile(r"^how\s+many\s+" + _UNIT + r"\s+(?:(?:are|is|were|will)\s+(?:there\s+|it\s+)?(?:be\s+)?)?(?:from|between)\s+" + _D.format("a")
                         + r"\s+(?:to|and|until|till|through)\s+" + _D.format("b") + "$", re.I)
_UNTIL_RE = re.compile(r"^how\s+(?:many\s+" + _UNIT + r"|long)\s+(?:(?:are|is)\s+(?:there|it)\s+|(?:are|is)\s+)?(?:left\s+|to\s+go\s+)?(?P<way>until|till|to|before|since)\s+" + _D.format("a") + "$", re.I)
_WEEKDAY_RE = re.compile(r"^(?:what|which)\s+(?:day(?:\s+of\s+the\s+week)?|weekday)\s+(?:is|was|will|does|did)\s+" + _D.format("a") + r"(?:\s+(?:be|fall\s+on|on))?$", re.I)
_ON_RE = re.compile(r"^what(?:'s|\s+is|\s+will|\s+was)?\s+(?:the\s+)?(?:date|day)\s*(?:is|will\s+be|was|be)?\s+(?:it\s+)?(?:be\s+)?(?P<n>\d{1,5})\s+" + _UNIT + r"\s+(?P<way>from|after|before)\s+"
                    + _D.format("a") + "$", re.I)


def today() -> date:
    return datetime.now(scheduler.configured_timezone()[0]).date()


def read_date(text: str, now: date) -> Tuple[Optional[date], bool]:
    """(the date, whether he gave its year). Without one it is this year's."""
    t = re.sub(r"\s+", " ", str(text or "").lower()).strip()
    near = {"today": 0, "now": 0, "tomorrow": 1, "yesterday": -1}
    if t in near:
        return now + timedelta(days=near[t]), True
    if t.startswith("christmas"):
        return date(now.year, 12, 25), False
    if t.startswith("new year"):
        return date(now.year, 1, 1), False
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})$", t)
    month = re.search(r"(?<![a-z])(" + "|".join(x[:3] for x in _MONTHS) + ")", re.sub(r"^(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\\s+", "", t))
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), True
        day = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b", t)
        year = re.search(r"\b(\d{4})\b", t)
        if month and day:
            return date(int(year.group(1)) if year else now.year, [x[:3] for x in _MONTHS].index(month.group(1)) + 1, int(day.group(1))), bool(year)
    except ValueError:
        pass                                   # 31 June: no such day
    return None, False


def _year_on(d: date, by: int) -> date:
    try:
        return d.replace(year=d.year + by)
    except ValueError:                         # 29 February
        return d + timedelta(days=365 * by)


def said(d: date) -> str:
    return f"{d:%A}, {d.day} {_MONTHS[d.month - 1].capitalize()} {d.year}"


def _span(n: int, unit: str) -> str:
    days = f"**{n:,} day{'' if n == 1 else 's'}**"
    if unit != "weeks":
        return days
    w, d = divmod(n, 7)
    return f"**{w:,} week{'' if w == 1 else 's'}{f' and {d} day' + ('' if d == 1 else 's') if d else ''}** ({n:,} days)"


def answer(goal: Any, now: Optional[date] = None) -> Optional[str]:
    """The answer, or None when this is no question about dates that the calendar settles."""
    t = re.sub(r"\s+", " ", str(goal or "")).strip()
    if len(t) > 160:
        return None
    t = t[_LEAD_RE.match(t).end():].strip(" ?.!")
    now = now or today()
    m = _BETWEEN_RE.match(t)
    if m:
        a, a_year = read_date(m.group("a"), now)
        b, b_year = read_date(m.group("b"), now)
        if not a or not b:
            return None
        if not a_year and b_year:
            a = _year_on(a, b.year - a.year)
            a = _year_on(a, -1) if a > b else a
        elif a_year and not b_year:
            b = _year_on(b, a.year - b.year)
        if b < a and not b_year:
            b = _year_on(b, 1)
        a, b = min(a, b), max(a, b)
        n = (b - a).days
        return f"{_span(n, m.group('unit').lower())} from {said(a)} to {said(b)}" + (f"; {n + 1:,} days if you count both the first and the last." if n else ".")
    m = _UNTIL_RE.match(t)
    if m:
        d, had = read_date(m.group("a"), now)
        since = m.group("way").lower() == "since"
        if d and not had and (d > now if since else d < now):
            d = _year_on(d, -1 if since else 1)
        if not d or m.group("a").lower() in ("today", "now"):
            return None
        n = (now - d).days if since else (d - now).days
        if n < 0:
            return f"{said(d)} {'is still to come: in' if since else 'has passed:'} {_span(-n, 'days')}{'.' if since else ' ago.'}"
        return f"{_span(n, (m.group('unit') or 'days').lower())} {'since' if since else 'until'} {said(d)}, counted from today, {said(now)}."
    m = _WEEKDAY_RE.match(t)
    if m:
        d, had = read_date(m.group("a"), now)
        if not d or m.group("a").lower() == "now":
            return None
        return f"{said(d)}." + ("" if had else " (You gave no year, so I took this one.)")
    m = _ON_RE.match(t)
    if m:
        d, _had = read_date(m.group("a"), now)
        if not d:
            return None
        n = int(m.group("n")) * (7 if m.group("unit").lower() == "weeks" else 1) * (-1 if m.group("way").lower() == "before" else 1)
        try:
            return f"{said(d + timedelta(days=n))}: {m.group('n')} {m.group('unit').lower()} {m.group('way').lower()} {said(d)}."
        except OverflowError:
            return None
    return None


def compile_goal(goal: Any) -> Optional[Dict[str, Any]]:
    if answer(goal) is None:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "inputs": {"goal": str(goal)}, "steps": [{"tool": STEP, "args": {"goal": str(goal)}}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    words = answer((raw_step.get("args") or {}).get("goal"))
    return {"key": "dates", "ok": bool(words), "result": {}, "public": {}, "summary": words or "I couldn't read those dates."}
