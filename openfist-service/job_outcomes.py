"""11by -- outcome learning: which resume, which kind of job, which boards actually get replies.

The owner, 2026-09-27: "Let's go with phase 4" -- the last leg of the job work (11bv..11bx). Every
application OpenFist submitted or prepared is already a row in `job_applications`; this module
closes the loop when he says what happened next, and turns those outcomes into the two things that
feed back into the earlier phases:

  * the OUTCOME LADDER -- no_response < rejected < replied < interview < offer -- recorded from
    plain phrases ("Acme replied", "got an interview at Acme", "offer from Acme", "Acme rejected
    me", "no response from Acme"), attributed to the most recent APPLIED row whose company (or
    title) contains what he named. Ambiguity is a question, never a guess: if nothing matches, the
    reply says so and lists what he has applied to.
  * the REPORT -- "how are my applications doing", "which resume works best", "what have I applied
    to": the funnel, reply rate per resume / per board / per fit bucket, and deterministic
    recommendations (no model): lead with the resume whose reply rate is clearly better once both
    have enough applications; whether the fit score is predicting replies; and a nudge for every
    application past SILENCE_DAYS with no word back.
  * FEEDBACK -- `resume_priors` nudges job_apply.choose_resume toward the resume that gets replies;
    `job_discovery.learn_terms` moves the taste weights (title words) by outcome, so the queue
    ranks the kinds of jobs that led somewhere higher.

Memory-only: no host tool, no network. Nothing here leaves the machine.
"""
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

import job_apply
import job_discovery

LADDER: List[str] = ["no_response", "rejected", "replied", "interview", "offer"]
RANK: Dict[str, int] = {o: i for i, o in enumerate(LADDER)}
APPLIED_STATUSES: Tuple[str, ...] = ("submitted", "submitted (assisted)", "submit_unconfirmed", "applied")
# taste weight per outcome (title words): positive -> approvals, negative -> skips
TASTE_WEIGHT: Dict[str, int] = {"replied": 1, "interview": 2, "offer": 3, "rejected": -1, "no_response": -1}
SILENCE_DAYS = 14
MIN_APPS_FOR_PATTERN = 3       # per bucket before a rate is worth comparing
CLEAR_MARGIN = 1.5             # one rate must be this many times the other to be called out
FIT_BAR = 70                   # job_discovery score at/above which a candidate is a "strong fit"
PRIOR_SCALE = 3.0              # choose_resume bonus per 100% reply-rate advantage

_SCHEMA: List[str] = []       # job_outcomes is a view over campaign_events (kind='job', what='outcome') since 11ch -- see campaigns.py


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = job_apply._conn(db_path)          # job_applications + answers tables
    for stmt in job_discovery._SCHEMA:       # job_candidates (fit scores) + job_taste
        conn.execute(stmt)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    conn.commit()
    return conn


def _days_since(iso: str) -> Optional[float]:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(iso or ""))
    if not m:
        return None
    try:
        then = time.mktime((int(m.group(1)), int(m.group(2)), int(m.group(3)), 0, 0, 0, 0, 0, -1))
    except (OverflowError, ValueError):
        return None
    return max(0.0, (time.time() - then) / 86400.0)


def _basename(path: str) -> str:
    return str(path or "").replace("\\", "/").rsplit("/", 1)[-1]


# ------------------------------------------------------------------------- what he applied to, with outcomes
def applied(db_path: Any, limit: int = 300) -> List[Dict[str, Any]]:
    """Every applied row (newest first) with its best and latest outcome and the discovery fit score."""
    marks = ",".join("?" for _ in APPLIED_STATUSES)
    with _conn(db_path) as conn:
        rows = conn.execute(
            f"SELECT a.id, a.url, a.company, a.title, a.ats, a.resume, a.status, a.created_at, a.updated_at, c.score "
            f"FROM job_applications a LEFT JOIN job_candidates c ON c.url_norm = a.url_norm "
            f"WHERE a.status IN ({marks}) ORDER BY a.id DESC LIMIT ?", (*APPLIED_STATUSES, int(limit))).fetchall()
        events = conn.execute("SELECT app_id, outcome, note, at FROM job_outcomes ORDER BY id").fetchall()
    by_app: Dict[int, List[Dict[str, Any]]] = {}
    for app_id, outcome, note, at in events:
        by_app.setdefault(int(app_id), []).append({"outcome": outcome, "note": note or "", "at": at})
    out = []
    for r in rows:
        evs = by_app.get(int(r[0]), [])
        best = max((e["outcome"] for e in evs), key=RANK.get, default="")
        out.append({"id": int(r[0]), "url": r[1], "company": r[2] or "", "title": r[3] or "", "ats": r[4] or "",
                    "resume": _basename(r[5] or ""), "status": r[6], "created_at": r[7] or "", "updated_at": r[8] or "",
                    "fit": r[9], "events": evs, "best": best, "latest": evs[-1]["outcome"] if evs else "",
                    "days": _days_since(r[7] or "")})
    return out


def find_target(db_path: Any, hint: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """The most recent applied row whose company (then title) contains the hint; (None, candidates) otherwise."""
    rows = applied(db_path)
    needle = re.sub(r"\s+", " ", str(hint or "")).strip().lower()
    if not needle:
        return (rows[0] if rows else None), rows
    words = needle.split()
    for n in range(len(words), 0, -1):           # "gamma next week" -> "gamma next" -> "gamma"
        part = " ".join(words[:n])
        for r in rows:
            if part in r["company"].lower():
                return r, rows
        for r in rows:
            if part in r["title"].lower():
                return r, rows
    return None, rows


def record_outcome(db_path: Any, hint: str, outcome: str, note: str = "") -> Dict[str, Any]:
    """Attribute the outcome, store it, and move the taste weights for that job's title words."""
    outcome = str(outcome or "").strip().lower()
    if outcome not in RANK:
        return {"ok": False, "message": f"Unknown outcome '{outcome}'. I track: {', '.join(LADDER)}."}
    target, rows = find_target(db_path, hint)
    if target is None:
        if not rows:
            return {"ok": False, "message": "I have no applications logged yet, so there's nothing to attach that to."}
        names = ", ".join(sorted({r["company"] for r in rows if r["company"]})[:12])
        return {"ok": False, "message": f"I couldn't match \"{hint}\" to anything you applied to. Companies I have: {names}."}
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO job_outcomes(app_id, outcome, note, at) VALUES(?,?,?,?)",
                     (target["id"], outcome, note or "", _now()))
    weight = TASTE_WEIGHT.get(outcome, 0)
    if weight and target["title"]:
        terms = [t for t in job_discovery.taste_terms({"title": target["title"]}) if not t.startswith(("loc:", "remote:"))]
        job_discovery.learn_terms(db_path, terms, weight)
    label = f"{target['company'] or 'that company'}" + (f" — {target['title']}" if target["title"] else "")
    return {"ok": True, "app_id": target["id"], "outcome": outcome, "company": target["company"],
            "title": target["title"], "resume": target["resume"],
            "message": f"Logged: {_phrase(outcome)} for {label}" + (f" (resume: {target['resume']})." if target["resume"] else ".")}


def _phrase(outcome: str) -> str:
    return {"no_response": "no response", "rejected": "rejected", "replied": "they replied",
            "interview": "interview", "offer": "offer"}.get(outcome, outcome)


# ------------------------------------------------------------------------- the report
def _rate(rows: List[Dict[str, Any]]) -> float:
    if not rows:
        return 0.0
    return sum(1 for r in rows if RANK.get(r["best"], -1) >= RANK["replied"]) / float(len(rows))


def _bucket(rows: List[Dict[str, Any]], key: str) -> Dict[str, Dict[str, Any]]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(str(r.get(key) or "unknown"), []).append(r)
    out = {}
    for name, items in groups.items():
        out[name] = {"apps": len(items), "replies": sum(1 for r in items if RANK.get(r["best"], -1) >= RANK["replied"]),
                     "interviews": sum(1 for r in items if RANK.get(r["best"], -1) >= RANK["interview"]),
                     "offers": sum(1 for r in items if r["best"] == "offer"), "rate": _rate(items)}
    return out


def _fit_bucket(r: Dict[str, Any]) -> str:
    fit = r.get("fit")
    if fit is None:
        return "unscored"
    return "strong fit" if int(fit) >= FIT_BAR else "weaker fit"


def _pct(x: float) -> str:
    return f"{int(round(x * 100))}%"


def _clear_winner(bucket: Dict[str, Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """(winner, runner-up) when both have enough applications and the winner's rate is clearly higher."""
    ranked = sorted((v["rate"], k) for k, v in bucket.items() if v["apps"] >= MIN_APPS_FOR_PATTERN and k != "unknown")
    if len(ranked) < 2:
        return None
    (lo_rate, lo), (hi_rate, hi) = ranked[-2], ranked[-1]
    if hi_rate > 0 and hi_rate >= CLEAR_MARGIN * max(lo_rate, 0.0) and hi_rate > lo_rate:
        return hi, lo
    return None


def recommendations(rows: List[Dict[str, Any]], by_resume: Dict[str, Dict[str, Any]],
                    by_fit: Dict[str, Dict[str, Any]], silent: List[Dict[str, Any]]) -> List[str]:
    recs: List[str] = []
    if len(rows) < MIN_APPS_FOR_PATTERN:
        recs.append("Too few applications to see a pattern yet; keep going and tell me what comes back.")
    win = _clear_winner(by_resume)
    if win:
        hi, lo = win
        recs.append(f"Lead with {hi}: {_pct(by_resume[hi]['rate'])} reply rate over {by_resume[hi]['apps']} applications, "
                    f"vs {_pct(by_resume[lo]['rate'])} for {lo}. I'll prefer it when the coverage is close.")
    elif len([k for k, v in by_resume.items() if v["apps"] >= MIN_APPS_FOR_PATTERN and k != "unknown"]) >= 2:
        recs.append("No resume is clearly beating the others yet; the pick stays on coverage of the posting.")
    strong, weak = by_fit.get("strong fit"), by_fit.get("weaker fit")
    if strong and weak and strong["apps"] >= MIN_APPS_FOR_PATTERN and weak["apps"] >= MIN_APPS_FOR_PATTERN:
        if strong["rate"] > 0 and strong["rate"] >= CLEAR_MARGIN * weak["rate"]:
            recs.append(f"The fit score is earning its keep: {_pct(strong['rate'])} of jobs scored {FIT_BAR}+ replied vs "
                        f"{_pct(weak['rate'])} below. Skip the weaker ones.")
        elif weak["rate"] >= strong["rate"]:
            recs.append(f"The fit score is NOT predicting replies ({_pct(strong['rate'])} at {FIT_BAR}+ vs "
                        f"{_pct(weak['rate'])} below); keep applying broadly and tell me what you prefer.")
    for r in silent[:5]:
        recs.append(f"No word from {r['company'] or 'one employer'}" + (f" ({r['title']})" if r["title"] else "") +
                    f" in {int(r['days'])} days -- follow up, or say \"no response from {r['company'] or 'them'}\" and I'll log it.")
    return recs


def report(db_path: Any) -> Dict[str, Any]:
    rows = applied(db_path)
    funnel = {o: 0 for o in LADDER}
    for r in rows:
        if r["best"]:
            funnel[r["best"]] += 1
    waiting = [r for r in rows if not r["best"]]
    silent = [r for r in waiting if (r["days"] or 0) >= SILENCE_DAYS]
    silent.sort(key=_days_key, reverse=True)
    for r in rows:
        r["fit_bucket"] = _fit_bucket(r)
    by_resume = _bucket([r for r in rows if r["resume"]], "resume")
    by_ats = _bucket(rows, "ats")
    by_fit = _bucket(rows, "fit_bucket")
    return {"total": len(rows), "waiting": len(waiting), "funnel": funnel, "reply_rate": _rate(rows),
            "by_resume": by_resume, "by_ats": by_ats, "by_fit": by_fit, "silent": silent,
            "recommendations": recommendations(rows, by_resume, by_fit, silent), "rows": rows}


def _days_key(r: Dict[str, Any]) -> float:
    return float(r.get("days") or 0.0)


def render_report(rep: Dict[str, Any], *, list_all: bool = False) -> str:
    if not rep["total"]:
        return ("You haven't applied to anything through me yet. Say \"apply to <link>\", \"find new jobs\", or "
                "\"help me apply\" with a pasted posting, and I'll start keeping score.")
    f = rep["funnel"]
    lines = [f"{rep['total']} application(s): {f['replied'] + f['interview'] + f['offer']} got a reply "
             f"({_pct(rep['reply_rate'])}), {f['interview'] + f['offer']} reached an interview, {f['offer']} offer(s), "
             f"{f['rejected']} rejected, {f['no_response']} logged as no response, {rep['waiting']} still waiting."]
    if rep["by_resume"]:
        parts = [f"{k}: {_pct(v['rate'])} of {v['apps']}" for k, v in sorted(rep["by_resume"].items(), key=_rate_key, reverse=True)]
        lines.append("By resume -- " + "; ".join(parts) + ".")
    if len(rep["by_ats"]) > 1:
        parts = [f"{k}: {_pct(v['rate'])} of {v['apps']}" for k, v in sorted(rep["by_ats"].items(), key=_rate_key, reverse=True)]
        lines.append("By board -- " + "; ".join(parts) + ".")
    scored = {k: v for k, v in rep["by_fit"].items() if k != "unscored"}
    if len(scored) > 1:
        parts = [f"{k}: {_pct(v['rate'])} of {v['apps']}" for k, v in sorted(scored.items(), key=_rate_key, reverse=True)]
        lines.append("By fit -- " + "; ".join(parts) + ".")
    for rec in rep["recommendations"]:
        lines.append("- " + rec)
    if list_all:
        lines.append("Applications:")
        for r in rep["rows"][:40]:
            when = str(r["created_at"])[:10]
            state = _phrase(r["best"]) if r["best"] else "waiting"
            lines.append(f"  {when}  {r['company'] or '?'} — {r['title'] or '?'}" + (f" [{r['resume']}]" if r["resume"] else "") + f": {state}")
    return "\n".join(lines)


def _rate_key(item: Tuple[str, Dict[str, Any]]) -> Tuple[float, int]:
    return (item[1]["rate"], item[1]["apps"])


# ------------------------------------------------------------------------- feedback into the earlier phases
def resume_priors(db_path: Any) -> Dict[str, float]:
    """basename -> bonus for job_apply.choose_resume: reply-rate advantage over the field, once each has enough apps."""
    try:
        by_resume = _bucket([r for r in applied(db_path) if r["resume"]], "resume")
    except sqlite3.Error:
        return {}
    eligible = {k: v for k, v in by_resume.items() if v["apps"] >= MIN_APPS_FOR_PATTERN}
    if len(eligible) < 2:
        return {}
    overall = sum(v["replies"] for v in eligible.values()) / float(sum(v["apps"] for v in eligible.values()))
    return {k: round(PRIOR_SCALE * (v["rate"] - overall), 2) for k, v in eligible.items()}


# ------------------------------------------------------------------------- recognising the request
_REPORT_RE = re.compile(
    r"\b(how (are|is) my (job )?(applications?|job (search|hunt)) (doing|going)|(job|application) (report|stats|status|funnel)|"
    r"which resume (works|is working|does) (best|better)|what have i applied (to|for)|what did i apply (to|for)|"
    r"(show|list) (me )?(my )?(job )?applications|how('s| is) the job (search|hunt)( going)?)\b", re.I)
_LIST_RE = re.compile(r"\b(what (have|did) i appl(y|ied)|(show|list) (me )?(my )?(job )?applications)\b", re.I)

# (regex with a named group 'co', outcome)
_OUTCOME_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"^(?:i )?(?:(?:got|have|received|landed) )?(?:an? )?(?:job )?offer (?:from|at|with) (?P<co>.+?)[.!]?$", re.I), "offer"),
    (re.compile(r"^(?P<co>.+?) (?:made|gave|sent) me an? (?:job )?offer[.!]?$", re.I), "offer"),
    (re.compile(r"^(?:i )?(?:(?:got|have|landed|scheduled|booked) )?(?:an? )?(?:phone |video |on-?site )?(?:interview|screen)s? (?:at|with|from) (?P<co>.+?)[.!]?$", re.I), "interview"),
    (re.compile(r"^(?P<co>.+?) (?:invited me to|scheduled|set up|wants) (?:an? )?(?:phone |video |on-?site )?(?:interview|screen|call)[.!]?$", re.I), "interview"),
    (re.compile(r"^(?:i )?(?:(?:got|was) )?(?:rejected|declined|turned down|a rejection|rejection|passed over) (?:by|from|at) (?P<co>.+?)[.!]?$", re.I), "rejected"),
    (re.compile(r"^(?P<co>.+?) (?:rejected|declined|passed on|turned down) (?:me|my application)(?: (?:for|about|regarding) .*)?[.!]?$", re.I), "rejected"),
    (re.compile(r"^(?:still )?(?:(?:i )?(?:haven'?t|have not|never|didn'?t|did not) (?:heard|hear|got|gotten|received) (?:anything |any |a |back )*"
                r"(?:response |reply |word |answer )?(?:back )?(?:from|at) |no (?:response|reply|word|answer) (?:back )?(?:from|at) )(?P<co>.+?)[.!]?$", re.I), "no_response"),
    (re.compile(r"^(?P<co>.+?) (?:never (?:replied|responded|got back|wrote back)|ghosted me|didn'?t (?:reply|respond|get back))[.!]?$", re.I), "no_response"),
    (re.compile(r"^(?:i )?heard (?:back )?from (?P<co>.+?)[.!]?$", re.I), "replied"),
    (re.compile(r"^(?P<co>.+?) (?:replied|responded|got back to me|wrote back|reached out|emailed me back)(?: (?:about|regarding|re|on|to|with) .*)?[.!]?$", re.I), "replied"),
]
_NOT_A_COMPANY = {"they", "them", "he", "she", "it", "someone", "anyone", "nobody", "the recruiter", "a recruiter", "you"}


def _clean_hint(raw: str) -> str:
    hint = re.sub(r"^(the|a|an|my)\s+", "", str(raw or "").strip(), flags=re.I)
    hint = re.sub(r"\s+(today|yesterday|tomorrow|(this|next|last) (morning|afternoon|week|month|monday|tuesday|wednesday|thursday|friday)|"
                  r"on (monday|tuesday|wednesday|thursday|friday|saturday|sunday)|last night|just now|again|finally)$", "", hint, flags=re.I)
    hint = re.sub(r"\s+(about|for|regarding|re:?)\s+.*$", "", hint, flags=re.I)
    return hint.strip(" .,!\"'")


def parse_outcome_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text:
        return None
    if _REPORT_RE.search(text):
        return {"action": "report", "list": bool(_LIST_RE.search(text))}
    if len(text) > 160 or "\n" in str(goal or ""):
        return None
    for pattern, outcome in _OUTCOME_PATTERNS:
        m = pattern.match(text)
        if not m:
            continue
        hint = _clean_hint(m.group("co"))
        if not hint or hint.lower() in _NOT_A_COMPANY or len(hint.split()) > 5 or "http" in hint.lower():
            return None
        return {"action": "outcome", "outcome": outcome, "hint": hint}
    return None


def compile_job_outcomes(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    """Memory-only: compiles whether or not any host tool is enabled."""
    parsed = parse_outcome_request(goal)
    if not parsed:
        return None
    return {"workflow": "job.outcomes", "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__job_outcomes__", "args": parsed}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return {"key": "job_outcomes", "ok": False, "result": {}, "public": {}, "summary": "No memory database is configured."}
    if args.get("action") == "report":
        rep = report(db)
        public = {"total": rep["total"], "waiting": rep["waiting"], "funnel": rep["funnel"], "reply_rate": round(rep["reply_rate"], 3),
                  "recommendations": len(rep["recommendations"])}
        return {"key": "job_outcomes", "ok": True, "result": public, "public": public,
                "summary": render_report(rep, list_all=bool(args.get("list")))}
    r = record_outcome(db, str(args.get("hint") or ""), str(args.get("outcome") or ""), str(args.get("note") or ""))
    public = {k: r.get(k) for k in ("ok", "outcome", "company", "title", "resume") if k in r}
    return {"key": "job_outcomes", "ok": bool(r.get("ok")), "result": public, "public": public, "summary": str(r.get("message") or "")}
