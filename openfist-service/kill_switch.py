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

The keys, after the safety review of 10ba KS1 (2026-12-09; the runner refused key_list / key_revoke with 403, so
"lock everything down" could not revoke anything from chat):
  * revoke only: the switch lists and revokes; it never mints a key (the runner never forwards key_create at all);
  * the owner's lane only: key_list / key_revoke go through `ports.execute_owner_tool` (the owner-lane mark), and the
    service's chokepoint refuses them on any other path, so a planner never holds them;
  * not from the phone: a lockdown said on the phone channel stops everything but revokes nothing, and says to say it
    in the OpenFist window;
  * every revoke is a ledger line (source "owner", action "kill_switch.key_revoke"), and so is a revoke that failed;
  * what the switch keeps of a key is its id, name, the tools it may call and whether it is revoked -- never a secret,
    a hash or a signing value, even if a host ever sent one.
"""
import re
import time
from typing import Any, Dict, List, Optional

import ledger
import scheduler
import task_engine
import tasks

KEY_FIELDS = ("id", "name", "tools", "revoked")    # what the switch keeps of a key: names and scopes, never a secret
PHONE_NO_REVOKE = "Outside keys: not revoked from the phone. Say \u201clock everything down\u201d in the OpenFist window to revoke them."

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


def compile_kill_switch(goal: str, host_tools_set: set, via_channel: bool = False) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    if via_channel:
        parsed = {**parsed, "via_channel": True}    # KS1: the phone can stop everything; it cannot revoke keys
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__kill_switch__", "args": parsed}]}


def public_key(k: Any) -> Dict[str, Any]:
    """KS1: a key as the switch keeps and shows it -- names and scopes only."""
    k = k if isinstance(k, dict) else {}
    return {f: k.get(f) for f in KEY_FIELDS if f in k}


async def revoke_scoped_keys(ports: Any, run_id: str = "") -> Dict[str, Any]:
    """KS1: every live scoped key revoked through the owner's lane, one ledger line each. {keys, errors}."""
    out: Dict[str, Any] = {"keys": [], "errors": []}
    db = getattr(ports, "db_path", "")
    if getattr(ports, "execute_owner_tool", None) is None:   # never the planner's door: without the owner's lane there is no revoke
        out["errors"].append({"id": "", "label": "could not revoke keys: the owner's lane is not available here"})
        return out
    listing = _inner(await ports.execute_owner_tool(tool="key_list", args={}, timeout_seconds=20))
    for k in (public_key(x) for x in (listing.get("keys") or [])):
        if not k.get("id") or k.get("revoked") or str(k.get("id")) == "master":
            continue
        res = _inner(await ports.execute_owner_tool(tool="key_revoke", args={"id": k["id"]}, timeout_seconds=20))
        ok = bool(res.get("ok", True)) and res.get("revoked", True) is not False
        name = str(k.get("name") or "")[:60]
        ledger.record(db, source="owner", action="kill_switch.key_revoke", target=f"{k['id']} ({name})"[:200], ok=ok, run_id=str(run_id or ""),
                      summary=(f"revoked scoped key {k['id']} ({name}) on lock everything down" if ok else
                               f"could not revoke scoped key {k['id']} ({name}): {str(res.get('detail') or res.get('error') or 'no answer')[:160]}"),
                      detail={"tools": list(k.get("tools") or [])[:20]})
        (out["keys"] if ok else out["errors"]).append({"id": k["id"], "name": name, "label": f"key {name or k['id']}"})
    return out


def _inner(reply: Any) -> Dict[str, Any]:
    r = reply if isinstance(reply, dict) else {}
    for _ in range(3):
        if isinstance(r.get("result"), dict):
            r = r["result"]
        else:
            break
    return r


async def stop_everything(ports: Any, *, revoke_keys: bool = False, run_id: str = "") -> Dict[str, Any]:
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
    if revoke_keys:                                                    # 4. outside agents' keys, only on "lock everything down" (KS1)
        try:
            got = await revoke_scoped_keys(ports, run_id)
            out["keys"], out["errors"] = got["keys"], out["errors"] + got["errors"]
        except Exception as exc:  # noqa: BLE001
            out["errors"].append({"id": "", "label": f"could not revoke keys: {str(exc)[:160]}"})
    out["seconds"] = round(time.monotonic() - started, 2)
    return out


def render(out: Dict[str, Any], op: str) -> str:
    lines = [f"Stopped everything OpenFist was doing ({out.get('seconds', 0)} s):"]
    lines.append(f"- Tasks stopped: " + (", ".join(f"task {t['id']} ({t['goal']})" for t in out["tasks"]) if out["tasks"] else "none were running"))
    lines.append(f"- OpenFist's jobs killed: " + (", ".join(f"{j['label'] or j['id']}" for j in out["jobs"]) if out["jobs"] else "none were running"))
    lines.append("- Schedules and watchers: paused (say “resume schedules” to turn them back on)")
    if op == "lockdown" and out.get("phone"):
        lines.append("- " + PHONE_NO_REVOKE)
    elif op == "lockdown":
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
    phone = bool(args.get("via_channel"))
    out = await stop_everything(ports, revoke_keys=(op == "lockdown" and not phone), run_id=str(run_id))
    out["phone"] = phone and op == "lockdown"
    public = {k: (len(v) if isinstance(v, list) else v) for k, v in out.items()}
    return {"key": "kill_switch", "ok": not out["errors"], "result": public, "public": public, "summary": render(out, op)}
