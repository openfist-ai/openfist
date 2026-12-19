"""11cc -- the brief: one page, every morning, that says what happened while the owner was away.

The owner, 2026-09-27: "Go. Implement the new plan with more 'loved' features... ledger, the tray and brief."
The single most-loved thing people report about always-on assistants is the briefing that arrives
before they ask. OpenFist's is composed from its own records and nothing else -- the ledger, the
tray, the schedules, the job funnel and queue, the inbox sync, and the egress log -- so it needs no
model and no network, and it can say "nothing left this machine" as a fact.

Sections, in the order a phone shows them: the headline; what needs you; what ran on its own;
what changed (the ledger); jobs; inbox; privacy (what left the machine, what was blocked). A
scheduled brief notifies with the headline; the full text is a chat away ("brief me").
"""
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional

import activity
import campaigns
import cloud_lane
import corrections   # 11fj.16 (T2 nightly): each brief replays his corrections through the compile step
import fleet
import job_outcomes
import learned_skills
import ledger
import reliability
import scheduler
import self_loop   # 11fr: the self-improvement scoreboard and nights
import task_engine
import semantic_index

WINDOW_HOURS = 24.0


def _cutoff(hours: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600.0))


def _count(db_path: Any, sql: str, params: tuple) -> int:
    try:
        with sqlite_conn.connect(str(db_path), timeout=10) as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row[0] or 0) if row else 0
    except sqlite3.Error:
        return 0


def _rows(db_path: Any, sql: str, params: tuple) -> List[tuple]:
    try:
        with sqlite_conn.connect(str(db_path), timeout=10) as conn:
            return conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []


def _egress_window(entries: List[Dict[str, Any]], hours: float) -> Dict[str, Any]:
    since = time.time() - hours * 3600.0
    recent = [e for e in entries if isinstance(e, dict) and float(e.get("at") or 0) >= since]
    allowed = [e for e in recent if e.get("allowed")]
    blocked = [e for e in recent if not e.get("allowed")]
    return {"allowed": len(allowed), "blocked": len(blocked),
            "destinations": sorted({str(e.get("server") or "?") for e in allowed}),
            "blocked_recent": [{"server": e.get("server"), "tool": e.get("tool"), "reason": str(e.get("reason") or "")[:80]} for e in blocked[:5]]}


def compose(db_path: Any, *, egress_entries: Optional[List[Dict[str, Any]]] = None, hours: float = WINDOW_HOURS,
            live_runs: Optional[set] = None) -> Dict[str, Any]:
    """Everything the brief says, as data. Deterministic; nothing leaves the machine to make it."""
    since = _cutoff(hours)
    ledger.tray_expire(db_path)
    tray = ledger.tray_items(db_path, group="needs_you")        # 11gg: updates are not "need you"
    acts = ledger.recent(db_path, hours)
    acts_summary = ledger.summarize(acts)
    schedules = scheduler.list_schedules(db_path)
    ticker = scheduler.ticker_alive(db_path) if schedules else None
    sched_runs = [r for r in schedules if r.get("last_run") and str(r["last_run"]) >= since]
    sched_failed = [r for r in schedules if r.get("last_run") and str(r["last_run"]) >= since and not r.get("last_ok")]
    # jobs
    queue_new = _count(db_path, "SELECT COUNT(*) FROM job_candidates WHERE status='new'", ()) if _table(db_path, "job_candidates") else 0
    queue_added = _count(db_path, "SELECT COUNT(*) FROM job_candidates WHERE first_seen >= ?", (since,)) if _table(db_path, "job_candidates") else 0
    applied_recent = _count(db_path, "SELECT COUNT(*) FROM job_applications WHERE updated_at >= ? AND status LIKE 'submitted%'", (since,)) if _table(db_path, "job_applications") else 0
    outcomes_recent = [f"{co}: {job_outcomes._phrase(o)}" for co, o in _rows(
        db_path, "SELECT a.company, o.outcome FROM job_outcomes o JOIN job_applications a ON a.id=o.app_id WHERE o.at >= ? ORDER BY o.id DESC LIMIT 8",
        (since,))] if _table(db_path, "job_outcomes") else []
    funnel = job_outcomes.report(db_path) if _table(db_path, "job_applications") else {"total": 0, "recommendations": [], "silent": []}
    nudges = [r for r in funnel.get("recommendations", []) if r.startswith("No word from")][:3]
    # inbox
    mail = {}
    if _table(db_path, "job_mail_seen"):
        for kind, n in _rows(db_path, "SELECT kind, COUNT(*) FROM job_mail_seen WHERE at >= ? GROUP BY kind", (since,)):
            mail[str(kind)] = int(n)
    egress = _egress_window(egress_entries or [], hours)
    bench_runs = reliability.history(db_path, limit=reliability.BENCH_HISTORY) if _table(db_path, "bench_runs") else []
    bench_latest = None
    for r in bench_runs:
        if r.get("status") == "done":
            bench_latest = r
            break
    campaigns_view = campaigns.overview(db_path) if _table(db_path, "campaign_items") else []       # 11co: every kind, one line
    skills = _skills_summary()
    semantic = semantic_index.status_line(db_path)
    day = activity.brief_line(db_path)                                                          # 11cs: yesterday at the keyboard
    cloud = cloud_lane.brief_line(db_path)                                                       # 11cx: only when a provider is connected
    fleet_line = fleet.brief_line(db_path)                                                       # 11da: only when there are members
    work = work_line(db_path, since)                                                             # E1 (11ff): what the night shift (any task) finished
    fixes = corrections_line(db_path)                                                            # T2 (11fj.16): the corrections that still go the old way
    improve = self_loop.brief_line(db_path)                                                      # 11fr SI0/SI1: the scoreboard and last night's tuning
    return {"hours": hours, "since": since, "tray": tray, "acts": acts_summary, "acts_rows": acts[:10],
            "campaigns": campaigns_view, "skills": skills, "semantic": semantic, "day": day, "cloud": cloud, "fleet": fleet_line, "work": work, "corrections": fixes, "improve": improve,
            "bench_latest": bench_latest, "bench_trend": reliability.trend(bench_runs), "bench_recent": [r for r in bench_runs if str(r.get("finished_at") or "") >= since],
            "schedules": schedules, "ticker_alive": ticker, "sched_runs": len(sched_runs), "sched_failed": sched_failed,
            "queue_new": queue_new, "queue_added": queue_added, "applied_recent": applied_recent, "outcomes_recent": outcomes_recent,
            "funnel_total": int(funnel.get("total") or 0), "nudges": nudges, "mail": mail, "egress": egress,
            "live_runs": sorted(live_runs or set())}


def _skills_summary() -> Dict[str, int]:
    """Learned skills: how many are enabled, how many were taught by showing (11ci), how many disabled by strikes."""
    try:
        rows = learned_skills.list_skills(include_disabled=True)
    except Exception:  # noqa: BLE001 - no skills table yet
        return {"enabled": 0, "recorded": 0, "disabled": 0}
    return {"enabled": sum(1 for r in rows if r.get("enabled")), "recorded": sum(1 for r in rows if str(r.get("task_class") or "") == "recorded"),
            "disabled": sum(1 for r in rows if not r.get("enabled"))}


def campaigns_line(b: Dict[str, Any]) -> str:
    """11co: what is being watched across every campaign kind, in one line."""
    rows = b.get("campaigns") or []
    if not rows:
        return ""
    parts = []
    for r in rows:
        kind = str(r.get("kind") or "")
        name = {"job": "jobs", "mod": "Arma mods", "feed": "feeds"}.get(kind, kind)
        parts.append(f"{name} {int(r.get('items') or 0)} open" + (f", {int(r.get('outcomes') or 0)} outcome(s)" if r.get("outcomes") else ""))
    return "Watching: " + "; ".join(parts) + "."


def skills_line(b: Dict[str, Any]) -> str:
    s = b.get("skills") or {}
    if not any(s.values()):
        return ""
    line = f"Skills: {int(s.get('enabled') or 0)} learned skill(s) enabled"
    if s.get("recorded"):
        line += f" ({int(s['recorded'])} taught by showing)"
    if s.get("disabled"):
        line += f", {int(s['disabled'])} disabled after failing"
    return line + "."


def reliability_line(b: Dict[str, Any]) -> str:
    """11ce: reliability as a number -- how many acts proved themselves, and the bench's pass rate with its trend."""
    v = (b.get("acts") or {}).get("verification") or {}
    judged = sum(int(v.get(k) or 0) for k in ("verified", "unverified", "contradicted"))
    if judged:
        acts = (f"{v.get('verified', 0)}/{judged} act(s) verified by their own evidence"
                + (f", {v['contradicted']} contradicted" if v.get("contradicted") else "")
                + (f", {v['unverified']} unverified" if v.get("unverified") else ""))
    else:
        acts = "no effectful acts to verify"
    latest = b.get("bench_latest")
    if latest:
        when = "last night" if b.get("bench_recent") else f"on {str(latest.get('finished_at') or '')[:10]}"
        bench = f"bench {when} {reliability.pass_rate(latest)}" + (f" — failed: {', '.join(latest['failed'][:4])}" if latest.get("failed") else "")
        if b.get("bench_trend") and "→" in str(b.get("bench_trend")):
            bench += f"; trend {b['bench_trend']}"
    else:
        bench = "bench never run (\"bench me every night at 2\")"
    return f"Reliability: {acts}; {bench}."


def _table(db_path: Any, name: str) -> bool:
    return _count(db_path, "SELECT COUNT(*) FROM sqlite_master WHERE type IN ('table', 'view') AND name=?", (name,)) > 0   # 11ch: the job tables are views


def headline(b: Dict[str, Any]) -> str:
    bits = []
    if b["tray"]:
        bits.append(f"{len(b['tray'])} thing(s) need you")
    if b["acts"]["total"]:
        bits.append(f"{b['acts']['total']} act(s)" + (f", {len(b['acts']['failures'])} failed" if b["acts"]["failures"] else ""))
    if b["sched_failed"]:
        bits.append(f"{len(b['sched_failed'])} schedule(s) FAILED")
    if b["queue_added"]:
        bits.append(f"{b['queue_added']} new job(s) in your queue")
    if b["outcomes_recent"]:
        bits.append("; ".join(b["outcomes_recent"][:2]))
    if b["egress"]["blocked"]:
        bits.append(f"{b['egress']['blocked']} outbound call(s) BLOCKED")
    if not bits:
        return f"Quiet {int(b['hours'])} hours: nothing changed, nothing failed, nothing needs you."
    return "Since yesterday: " + "; ".join(bits) + "."


def corrections_line(db_path: Any) -> str:
    """T2 nightly (11fj.16): every correction he made, replayed through the compile step (no tool runs) each brief.
    Silent when there are none or all are fixed; names the ones whose words still take the road he corrected."""
    if not _table(db_path, "corrections"):
        return ""
    try:
        results = corrections.check(db_path)
    except Exception:  # noqa: BLE001 -- the brief never fails over a check
        return ""
    still = [r for r in results if r.get("state") == "still"]
    if not still:
        return ""
    shown = "; ".join(f"\u201c{str(r.get('goal') or '')[:70]}\u201d still goes to {r.get('route')}" for r in still[:3])
    more = f" (+{len(still) - 3} more)" if len(still) > 3 else ""
    return (f"Corrections: {len(still)} of {len(results)} still take the road you corrected \u2014 {shown}{more}. "
            "\u201ccheck my corrections\u201d for all of them.")


def work_line(db_path: Any, since: str) -> str:
    """E1 (11ff): the tasks that finished in the window -- a night shift's results, said in the morning brief."""
    if not _table(db_path, "tasks"):
        return ""
    done = [t for t in task_engine.all_tasks(db_path, limit=40)
            if str(t.get("finished_at") or "") >= since and t.get("status") in ("done", "failed", "stopped")]
    if not done:
        return ""
    names = dict(_rows(db_path, "SELECT t.id, p.name FROM tasks t JOIN projects p ON p.id=t.project_id", ())) if _table(db_path, "projects") else {}
    groups: Dict[str, List[str]] = {}
    for t in done[:5]:
        first = re.sub(r"\s+", " ", str(t.get("report") or t.get("error") or "")).strip()[:140]
        groups.setdefault(str(names.get(t["id"]) or ""), []).append(
            f"task {t['id']} ({str(t.get('title') or t.get('goal') or '')[:50]}) {t['status']}" + (f" \u2014 {first}" if first else ""))
    more = f" (+{len(done) - 5} more)" if len(done) > 5 else ""
    if len(groups) == 1 and "" in groups:
        return "Work finished while you were away: " + "; ".join(groups[""]) + more + ". \u201cshow task N\u201d for the report."
    # 11fj.15: a night that worked on projects says each project on its own line
    lines = ["Work finished while you were away" + more + ":"]
    for name, parts in groups.items():
        lines.append(f"- {name or 'other'}: " + "; ".join(parts))
    return "\n".join(lines) + "\n\u201cshow task N\u201d for the report."


def render(b: Dict[str, Any]) -> str:
    lines = [headline(b)]
    if b["tray"]:
        lines.append("")
        lines.append("Needs you:")
        for it in b["tray"][:5]:
            lines.append(f"- [{it['kind'].replace('_', ' ')}] {it['title']}" + (f" — say \"{it['say']}\"" if it.get("say") else ""))
    lines.append("")
    if b["schedules"]:
        state = "" if b["ticker_alive"] else " — WARNING: the scheduler is not running"
        lines.append(f"On its own: {b['sched_runs']} scheduled run(s){state}.")
        for r in b["schedules"]:
            last = ("ok" if r.get("last_ok") else "FAILED") if r.get("last_run") else "not run yet"
            lines.append(f"- {scheduler.describe(r)}: {last}" + (f" — {str(r.get('last_summary') or '')[:120]}" if r.get("last_summary") else ""))
    else:
        lines.append("On its own: nothing is scheduled. (\"check for new jobs every morning at 7\", \"brief me every morning at 7\")")
    lines.append("")
    a = b["acts"]
    if a["total"]:
        top = sorted(a["by_action"].items(), key=_count_key, reverse=True)[:6]
        lines.append(f"Changed: {a['total']} act(s) — " + "; ".join(f"{k} ×{n}" for k, n in top) + ".")
        for f in a["failures"][:3]:
            lines.append(f"- ✗ {f['action']}" + (f" — {f['target']}" if f.get("target") else "") + (f": {f['summary']}" if f.get("summary") else ""))
    else:
        lines.append("Changed: nothing — no files, keys, clicks, scripts or restarts.")
    lines.append("")
    lines.append(reliability_line(b))
    for extra in (campaigns_line(b), skills_line(b), str(b.get("semantic") or ""), str(b.get("day") or ""), str(b.get("cloud") or ""), str(b.get("fleet") or ""), str(b.get("work") or ""), str(b.get("corrections") or ""), str(b.get("improve") or "")):   # 11co, 11cs, 11cx, 11da, 11ff, 11fj.16, 11fr
        if extra:
            lines.append(extra)
    lines.append("")
    if b["funnel_total"] or b["queue_new"] or b["queue_added"]:
        jl = f"Jobs: {b['queue_new']} waiting in your queue" + (f" ({b['queue_added']} new)" if b["queue_added"] else "")
        if b["applied_recent"]:
            jl += f"; {b['applied_recent']} application(s) sent"
        if b["outcomes_recent"]:
            jl += "; heard back: " + "; ".join(b["outcomes_recent"])
        lines.append(jl + ".")
        for n in b["nudges"]:
            lines.append("- " + n)
    if b["mail"]:
        m = b["mail"]
        lines.append(f"Inbox: {sum(m.values())} thread(s) read — " + ", ".join(f"{k.replace('_', ' ')} {n}" for k, n in sorted(m.items())) + ".")
    e = b["egress"]
    lines.append("")
    if e["allowed"] or e["blocked"]:
        lines.append(f"Privacy: {e['allowed']} outbound call(s) to {len(e['destinations'])} destination(s)"
                     + (" (" + ", ".join(e["destinations"][:6]) + ")" if e["destinations"] else "") + f"; {e['blocked']} blocked.")
        for bl in e["blocked_recent"][:3]:
            lines.append(f"- blocked: {bl.get('tool')} → {bl.get('server')} ({bl.get('reason')})")
    else:
        lines.append("Privacy: nothing left this machine.")
    return "\n".join(lines).strip()


def _count_key(item: Any) -> int:
    return int(item[1])


# ------------------------------------------------------------------------- the step and the schedule
_BRIEF_RE = re.compile(r"\b(morning brief|daily brief|brief me|(give me |the )?brief(ing)?( please)?$|what happened (overnight|while i was (away|out|asleep))|"
                       r"what did i miss|catch me up|status report|how did (last night|the night) go)\b", re.I)


def parse_brief_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 120:
        return None
    if re.search(r"\b(every|each)\b|\bat \d", text, re.I) and scheduler.parse_schedule_request(text):
        return None                                      # "brief me every morning at 7" is a schedule; "daily brief" is a brief
    if _BRIEF_RE.search(text):
        return {"action": "brief"}
    return None


def compile_brief(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_brief_request(goal)
    if not parsed:
        return None
    return {"workflow": "owner.brief", "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__brief__", "args": parsed}]}


def _compose_from_ports(ports: Any) -> Dict[str, Any]:
    db = getattr(ports, "db_path", "") or ""
    eg = getattr(ports, "egress_entries", None)
    live = getattr(ports, "live_runs", None)
    return compose(db, egress_entries=list(eg()) if callable(eg) else [], live_runs=set(live()) if callable(live) else set())


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    if not (getattr(ports, "db_path", "") or ""):
        return {"key": "brief", "ok": False, "result": {}, "public": {}, "summary": "No memory database is configured."}
    b = _compose_from_ports(ports)
    public = {"tray": len(b["tray"]), "acts": b["acts"]["total"], "failed": len(b["acts"]["failures"]), "queue_new": b["queue_new"],
              "egress_blocked": b["egress"]["blocked"]}
    return {"key": "brief", "ok": True, "result": public, "public": public, "summary": render(b)}


async def brief_scheduled(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The scheduled brief IS a notification: the headline goes to the phone, the page waits in chat."""
    b = _compose_from_ports(ports)
    return {"ok": True, "summary": render(b), "notify": "Morning brief — " + headline(b)}
