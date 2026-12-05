"""kill_switch.py -- wishlist S13 (REQUIREMENTS 11fd): one kill switch.

"Always" (11fa) is only safe to hand an agent that can be stopped at once. The wishlist's S13: "something going wrong
fast -- one kill switch ('stop everything', a button, the phone): cancel tasks, kill AI-started jobs as trees, revoke
temporary keys, pause schedules, then show what was stopped." Its done-means: the drill stops a running project and
its jobs in under 5 s and lists what it stopped.

  * "stop everything" (the header's Stop-all button sends the same words; the phone too): every open task is stopped
    (its in-flight sub-run cancelled), every host job OpenFist's own runner started is killed as a tree (jobs the
    owner or an outside agent started are listed, not touched -- they are not OpenFist's), and schedules and watchers
    are paused. Starting this run already cancelled any chat run before it (one run at a time).
  * "resume schedules" (or "resume everything") turns the schedules back on; tasks stay stopped until he says
    "continue task N".
  * "lock everything down" also revokes every scoped key (outside agents lose their access until a new key).
The answer lists exactly what was stopped and how long it took.
"""
import re
import time
from typing import Any, Dict, List, Optional

import scheduler
import task_engine
import tasks

WORKFLOW = "owner.kill_switch"
_STOP_RE = re.compile(r"^\s*(?:openfist,?\s+)?(?:stop\s+everything(?:\s+now)?|stop\s+it\s+all|stop\s+all\s+of\s+it|emergency\s+stop|kill\s*switch|"
                      r"halt\s+everything|stop\s+all\s+(?:tasks|work|jobs)(?:\s+and\s+(?:tasks|jobs|work))?)\s*[.!]*\s*$", re.I)
_LOCK_RE = re.compile(r"^\s*(?:lock\s+(?:everything|it\s+all)\s+down|lockdown|revoke\s+(?:all\s+)?(?:the\s+)?(?:outside|temporary|scoped)\s+keys)\s*[.!]*\s*$", re.I)
_RESUME_RE = re.compile(r"^\s*(?:resume|unpause|restart|turn\s+on)\s+(?:everything|(?:the\s+|my\s+)?schedules?|(?:the\s+|my\s+)?scheduled\s+(?:things|tasks))(?:\s+again)?\s*[.!]*\s*$", re.I)


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if _STOP_RE.match(text):
        return {"op": "stop"}
    if _LOCK_RE.match(text):
        return {"op": "lockdown"}
    if _RESUME_RE.match(text):
        return {"op": "resume"}
    return None


def compile_kill_switch(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__kill_switch__", "args": parsed}]}


def _inner(reply: Any) -> Dict[str, Any]:
    r = reply if isinstance(reply, dict) else {}
    for _ in range(3):
        if isinstance(r.get("result"), dict):
            r = r["result"]
        else:
            break
    return r


async def stop_everything(ports: Any, *, revoke_keys: bool = False) -> Dict[str, Any]:
    started = time.monotonic()
    db = getattr(ports, "db_path", "")
    out: Dict[str, Any] = {"tasks": [], "jobs": [], "left": [], "keys": [], "schedules_paused": False, "errors": []}
    for t in task_engine.all_tasks(db, limit=200):                   # 1. every open task
        if t.get("status") in task_engine.OPEN and t.get("status") not in ("stopping",):
            ok, _msg = tasks.control(db, int(t["id"]), "stop")
            if ok:
                out["tasks"].append({"id": t["id"], "goal": str(t.get("goal") or "")[:80]})
    scheduler.set_paused(db, True, "stop everything")                 # 2. schedules and watchers
    out["schedules_paused"] = True
    try:                                                               # 3. the host jobs OpenFist's runner started
        listing = _inner(await ports.execute_tool(tool="jobs_list", args={"running_only": True}, timeout_seconds=20))
        for job in listing.get("jobs") or []:
            if str(job.get("via") or "") == "runner":
                res = _inner(await ports.execute_tool(tool="job_kill", args={"id": job.get("id")}, timeout_seconds=20))
                (out["jobs"] if res.get("ok", True) else out["errors"]).append({"id": job.get("id"), "label": str(job.get("label") or "")[:80]})
            else:
                out["left"].append({"id": job.get("id"), "label": str(job.get("label") or "")[:80]})
    except Exception as exc:  # noqa: BLE001 -- the host may be down; everything on this side is already stopped
        out["errors"].append({"id": "", "label": f"could not reach the host agent's jobs: {str(exc)[:160]}"})
    if revoke_keys:                                                    # 4. outside agents' keys, only on "lock everything down"
        try:
            keys = _inner(await ports.execute_tool(tool="key_list", args={}, timeout_seconds=20))
            for k in keys.get("keys") or []:
                if k.get("id") and not k.get("revoked") and str(k.get("id")) != "master":
                    _inner(await ports.execute_tool(tool="key_revoke", args={"id": k["id"]}, timeout_seconds=20))
                    out["keys"].append({"id": k["id"], "name": str(k.get("name") or "")[:60]})
        except Exception as exc:  # noqa: BLE001
            out["errors"].append({"id": "", "label": f"could not revoke keys: {str(exc)[:160]}"})
    out["seconds"] = round(time.monotonic() - started, 2)
    return out


def render(out: Dict[str, Any], op: str) -> str:
    lines = [f"Stopped everything OpenFist was doing ({out.get('seconds', 0)} s):"]
    lines.append(f"- Tasks stopped: " + (", ".join(f"task {t['id']} ({t['goal']})" for t in out["tasks"]) if out["tasks"] else "none were running"))
    lines.append(f"- OpenFist's jobs killed: " + (", ".join(f"{j['label'] or j['id']}" for j in out["jobs"]) if out["jobs"] else "none were running"))
    lines.append("- Schedules and watchers: paused (say “resume schedules” to turn them back on)")
    if op == "lockdown":
        lines.append(f"- Outside keys revoked: " + (", ".join(f"{k['name'] or k['id']}" for k in out["keys"]) if out["keys"] else "none"))
    if out["left"]:
        lines.append("- Still running, not started by OpenFist (left alone): " + ", ".join(j["label"] or str(j["id"]) for j in out["left"][:6]))
    if out["errors"]:
        lines.append("- Could not stop: " + "; ".join(e["label"] for e in out["errors"][:4]))
    return "\n".join(lines)


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = raw_step.get("args") if isinstance(raw_step.get("args"), dict) else {}
    op = str(args.get("op") or "stop")
    db = getattr(ports, "db_path", "")
    if op == "resume":
        was = scheduler.paused(db)
        scheduler.set_paused(db, False)
        summary = ("Schedules and watchers are back on." if was else "Schedules were already on.") + \
            " Stopped tasks stay stopped; say “continue task N” for one."
        return {"key": "kill_switch", "ok": True, "result": {"resumed": bool(was)}, "public": {"resumed": bool(was)}, "summary": summary}
    out = await stop_everything(ports, revoke_keys=(op == "lockdown"))
    public = {k: (len(v) if isinstance(v, list) else v) for k, v in out.items()}
    return {"key": "kill_switch", "ok": not out["errors"], "result": public, "public": public, "summary": render(out, op)}
