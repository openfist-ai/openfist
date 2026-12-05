"""looks.py -- wishlist W3.3 (B3): verification by running the real thing (REQUIREMENTS 11ep).

The decisive check in a long outside-agent game project was always a look: start the server (and a client), wait for the marker, read the
probe lines and the pictures together, stop everything. Two independent legs -- logs and pictures -- the same lesson
as OpenFist's own artifact gate. A look does all of it in one tool and hands back one digest:

- `look_start {label, services, run, collect, keep_services}` returns an id at once; the look runs in the agent:
  1. every service starts through `service_start` (named `look-<id>-<name>`, so two looks never collide) and must
     be ready by its own test; a service that fails stops the look and everything it started;
  2. `run` (the probe: a client, a test, a script) starts as a job, and the look waits for `run.wait_for` (a regex in
     its log) or its exit, up to `run.timeout`;
  3. collect: the lines of the run's and the services' logs that match `collect.log`, and the pictures matching
     `collect.pictures` (globs) written since the look began, as JPEG thumbnails through image_fetch;
  4. stop: the run (if it is still going) and every service, unless `keep_services`.
- `look_wait {id, timeout ≤ 110}` long-polls for the digest: whether the marker was seen, the run's exit, the matched
  lines (each with its source), the pictures (path, sha256, size, JPEG), each service's readiness and how it ended,
  and how long each phase took. `look_list` shows recent looks.

A look's background thread runs in the caller's context (its key: what it starts is the caller's, inside its roots);
the record (`<agent state>/looks/<id>.json`) says which phase it is in. If the agent restarts mid-look the record
says so, and the services' leases end what was left.
"""
from __future__ import annotations

import contextvars
import glob as globmod
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import Field, model_validator

import file_tools as FT
import host_jobs
import job_tools as JT
import services as SV
import tool_specs
from job_tools import ToolError

LOOK_ID = r"^lk-\d{8}-\d{6}-[0-9a-f]{4}$"
MAX_LINES = 200
LINE_CHARS = 400
_RUNNING: Dict[str, threading.Thread] = {}


class LookService(tool_specs.ToolArgs):
    name: str = Field(..., pattern=r"^[A-Za-z0-9][\w.\-]{0,31}$")
    script: str = Field(..., min_length=1)
    language: str = "auto"
    cwd: str = ""
    ready: SV.Ready
    ready_timeout: float = Field(120.0, gt=0, le=1800)


class LookRun(tool_specs.ToolArgs):
    script: str = Field(..., min_length=1)
    language: str = "auto"
    cwd: str = ""
    wait_for: str = Field("", description="a regex in the run's log that ends the wait; empty = wait for its exit")
    timeout: float = Field(300.0, gt=0, le=3600)

    @model_validator(mode="after")
    def _regex(self) -> "LookRun":
        if self.wait_for:
            try:
                re.compile(self.wait_for)
            except re.error as exc:
                raise ValueError(f"run.wait_for is not a valid regular expression: {exc}") from None
        return self


class Collect(tool_specs.ToolArgs):
    log: str = Field("", description="keep the log lines (run and services) that match this regex")
    pictures: List[str] = Field(default_factory=list, max_length=8, description="globs; files written since the look began")
    max_pictures: int = Field(8, ge=0, le=32)
    max_side: int = Field(800, ge=64, le=2048)

    @model_validator(mode="after")
    def _regex(self) -> "Collect":
        if self.log:
            try:
                re.compile(self.log)
            except re.error as exc:
                raise ValueError(f"collect.log is not a valid regular expression: {exc}") from None
        return self


class LookArgs(tool_specs.ToolArgs):
    label: str = Field("", max_length=200)
    services: List[LookService] = Field(default_factory=list, max_length=4)
    run: Optional[LookRun] = None
    collect: Collect = Field(default_factory=Collect)
    keep_services: bool = False

    @model_validator(mode="after")
    def _something(self) -> "LookArgs":
        if not self.services and self.run is None:
            raise ValueError("a look needs a run, services, or both")
        names = [s.name for s in self.services]
        if len(set(names)) != len(names):
            raise ValueError("two services in one look have the same name")
        return self


class LookIdArgs(tool_specs.ToolArgs):
    id: str = Field(..., pattern=LOOK_ID)


class LookWaitArgs(LookIdArgs):
    timeout: float = Field(60.0, ge=0, le=110)


class LookListArgs(tool_specs.ToolArgs):
    limit: int = Field(10, ge=1, le=100)


def _dir() -> Path:
    c = FT.ctx()
    if c.state_dir is None:
        raise ToolError(501, "this agent keeps no look records (no state folder)")
    return Path(c.state_dir) / "looks"


# 11ew.1: a record is written and read under one lock. On Windows a rename over a file another thread has open fails with
# "Access is denied" -- look_wait reading while the look saved killed the look's thread mid-"stopping" (seen in a full
# suite run, 2026-11-29), and the waiter then waited forever. Another process (an indexer) can hold it too: retry briefly.
_REC_LOCK = threading.Lock()
SAVE_TRIES = 20


def _save(rec: Dict[str, Any]) -> None:
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{rec['id']}.tmp"
    with _REC_LOCK:
        tmp.write_text(json.dumps(rec), encoding="utf-8")
        for attempt in range(SAVE_TRIES):
            try:
                os.replace(tmp, d / f"{rec['id']}.json")
                return
            except PermissionError:
                if attempt == SAVE_TRIES - 1:
                    raise
                time.sleep(0.05)


def _load(lid: str) -> Dict[str, Any]:
    try:
        with _REC_LOCK:
            rec = json.loads((_dir() / f"{lid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ToolError(404, f"no look {lid}") from None
    who = FT.ctx().caller()
    if who != "owner" and str(rec.get("key") or "") != who:
        raise ToolError(404, f"no look {lid}")
    return rec


def _phase(rec: Dict[str, Any], phase: str) -> None:
    now = time.time()
    if rec.get("phase") and rec.get("phase_started"):
        rec.setdefault("phases", []).append({"phase": rec["phase"], "seconds": round(now - rec["phase_started"], 2)})
    rec["phase"], rec["phase_started"] = phase, now
    _save(rec)


def _matching_lines(stamp: str, source: str, pattern: Optional[re.Pattern]) -> List[Dict[str, str]]:
    if pattern is None:
        return []
    text = JT.read_from(host_jobs.log_path(JT.ctx().jobs_dir, stamp), 0, 8 * 1024 * 1024)["text"]
    return [{"source": source, "line": ln[:LINE_CHARS]} for ln in text.splitlines() if pattern.search(ln)]


def _pictures(c: Collect, since: float) -> List[Dict[str, Any]]:
    found: List[Path] = []
    for pattern in c.pictures:
        resolved = FT.ctx().resolve_read(str(Path(pattern).parent)) / Path(pattern).name   # the key's roots
        for p in globmod.glob(str(resolved)):
            q = Path(p)
            try:
                if q.is_file() and q.stat().st_mtime >= since - 1:
                    found.append(q)
            except OSError:
                continue
    found = sorted(set(found), key=lambda q: q.stat().st_mtime)[: c.max_pictures]
    out = []
    for q in found:
        try:
            got = FT.image_fetch(tool_specs.validate("image_fetch", {"path": str(q), "max_side": c.max_side}))
            out.extend(got.get("images", []))
        except ToolError as exc:
            out.append({"path": str(q), "error": exc.detail})
    return out


def _run_look(lid: str, a: LookArgs) -> None:
    rec = _load(lid)
    began = float(rec["created"])
    started_services: List[str] = []
    run_stamp = None
    try:
        _phase(rec, "starting services")
        for s in a.services:
            name = f"look-{lid[-4:]}-{s.name}"
            r = SV.service_start(tool_specs.validate("service_start", {
                "name": name, "script": s.script, "language": s.language, "cwd": s.cwd,
                "ready": {k: v for k, v in s.ready.model_dump().items() if v}, "ready_timeout": s.ready_timeout,
                "lease_minutes": max(5.0, (s.ready_timeout + (a.run.timeout if a.run else 0)) / 60 + 5)}))
            started_services.append(name)
            while not r.get("ready"):                               # a long start: keep waiting to its deadline
                r = SV._wait_ready(r["job"], name, 100)
            rec.setdefault("services", []).append({"name": s.name, "service": name, "job": r["job"],
                                                    "ready_after_seconds": r.get("ready_after_seconds")})
            _save(rec)
        if a.run is not None:
            _phase(rec, "running")
            run_stamp = JT.job_start(tool_specs.validate("job_start", {
                "script": a.run.script, "language": a.run.language, "cwd": a.run.cwd,
                "label": f"look {a.label or lid}", "on_busy": "run"}))["job"]
            rec["run"] = {"job": run_stamp}
            deadline = time.time() + a.run.timeout
            reason = "timeout"
            offset = 0
            while time.time() < deadline:
                w = JT.job_wait(tool_specs.validate("job_wait", {"id": run_stamp, "until": a.run.wait_for or "exit",
                                                                 "since": offset, "timeout": min(110.0, max(0.1, deadline - time.time()))}))
                offset = int(w.get("next_offset") or offset)
                if w.get("reason") in {"match", "exit"}:
                    reason = w["reason"]
                    break
            if a.run.wait_for:
                # a probe that prints its marker and exits at once comes back from job_wait as "exit", not "match"
                # (the exit wins); the marker counts wherever it is in the run's log (2026-11-28, the client check)
                full = JT.read_from(host_jobs.log_path(JT.ctx().jobs_dir, run_stamp), 0, 8 * 1024 * 1024)["text"]
                seen = reason == "match" or bool(re.search(a.run.wait_for, full, re.M))
            else:
                seen = reason == "exit"
            rec["run"].update({"ended_by": reason, "marker_seen": seen})
        _phase(rec, "collecting")
        pattern = re.compile(a.collect.log) if a.collect.log else None
        lines: List[Dict[str, str]] = []
        if run_stamp:
            lines += _matching_lines(run_stamp, "run", pattern)
        for s in rec.get("services", []):
            lines += _matching_lines(s["job"], s["name"], pattern)
        rec["lines"], rec["lines_cut"] = lines[:MAX_LINES], max(0, len(lines) - MAX_LINES)
        rec["pictures"] = _pictures(a.collect, began)
        rec["ok"] = (rec.get("run") or {}).get("marker_seen", True)
    except ToolError as exc:
        rec["ok"], rec["error"] = False, {"status": exc.status, "detail": exc.detail, **{k: v for k, v in exc.extra.items() if k != "log_tail"}}
        if exc.extra.get("log_tail"):
            rec["error"]["log_tail"] = str(exc.extra["log_tail"])[-3000:]
    except Exception as exc:  # noqa: BLE001 - a look that breaks reports it; it never takes the agent down
        rec["ok"], rec["error"] = False, {"status": 500, "detail": f"{type(exc).__name__}: {exc}"[:500]}
    finally:
        _phase(rec, "stopping")
        if run_stamp:
            try:
                r = host_jobs.get(JT.ctx().jobs_dir, run_stamp, boot=JT.ctx().boot_id) or {}
                if r.get("running"):
                    JT.job_kill(tool_specs.validate("job_kill", {"id": run_stamp}))
                r = host_jobs.get(JT.ctx().jobs_dir, run_stamp, boot=JT.ctx().boot_id) or {}
                rec.setdefault("run", {}).update({"exit_code": r.get("exit_code"), "minutes": r.get("minutes")})
            except ToolError:
                pass
        if not a.keep_services:
            for name in started_services:
                try:
                    SV.service_stop(tool_specs.validate("service_stop", {"name": name}))
                except ToolError:
                    pass
        rec["kept_services"] = started_services if a.keep_services else []
        rec["seconds"] = round(time.time() - began, 2)
        _phase(rec, "done")
        rec.pop("phase_started", None)
        _save(rec)
        FT.ctx().log(f"LOOK {lid} done in {rec['seconds']} s: ok={rec.get('ok')} lines={len(rec.get('lines', []))} "
                     f"pictures={len(rec.get('pictures', []))}")
        _RUNNING.pop(lid, None)


@tool_specs.register("look_start", LookArgs, "Run a look: start services until ready, run the probe until its marker, "
                     "collect matching log lines and new pictures, stop everything; look_wait for the digest.", group="looks")
def look_start(a: LookArgs) -> Dict[str, Any]:
    c = FT.ctx()
    t = time.time()
    lid = "lk-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(t)) + "-" + uuid.uuid4().hex[:4]
    _save({"id": lid, "label": a.label, "created": t, "key": c.caller(), "phase": "queued", "phase_started": t})
    ctxcopy = contextvars.copy_context()                            # the caller's key travels with the look
    th = threading.Thread(target=ctxcopy.run, args=(_run_look, lid, a), name=f"look-{lid}", daemon=True)
    _RUNNING[lid] = th
    th.start()
    return {"ok": True, "id": lid, "note": "look_wait for the digest"}


@tool_specs.register("look_wait", LookWaitArgs, "Wait (up to 110 s a call) for a look's digest.", group="looks", read_only=True)
def look_wait(a: LookWaitArgs) -> Dict[str, Any]:
    deadline = time.time() + a.timeout
    while True:
        rec = _load(a.id)
        if rec.get("phase") == "done":
            return {"done": True, **{k: v for k, v in rec.items() if k not in {"key"}}}
        th = _RUNNING.get(a.id)
        if (th is None or not th.is_alive()) and time.time() - float(rec.get("phase_started") or 0) > 5:
            # gone without finishing: the agent restarted, or the look's own thread failed (agent.log has why). Never
            # leave the waiter waiting; services' leases end whatever the look left running.
            _RUNNING.pop(a.id, None)
            return {"done": True, "ok": False, "id": a.id, "phase": rec.get("phase"),
                    "error": {"status": 500, "detail": "the look stopped before it finished (the agent restarted, or its "
                                                       "thread failed: see agent.log); services' leases end what it left"}}
        if time.time() >= deadline:
            return {"done": False, "id": a.id, "phase": rec.get("phase"), "label": rec.get("label")}
        time.sleep(0.25)


@tool_specs.register("look_list", LookListArgs, "Recent looks: label, phase, ok, how long.", group="looks", read_only=True)
def look_list(a: LookListArgs) -> Dict[str, Any]:
    d = _dir()
    out = []
    if d.is_dir():
        for f in sorted(d.glob("lk-*.json"), key=lambda p: p.name, reverse=True):
            if len(out) >= a.limit:
                break
            try:
                rec = _load(f.stem)
            except ToolError:
                continue
            out.append({"id": rec["id"], "label": rec.get("label"), "phase": rec.get("phase"), "ok": rec.get("ok"),
                        "seconds": rec.get("seconds"), "lines": len(rec.get("lines", [])), "pictures": len(rec.get("pictures", []))})
    return {"ok": True, "looks": out}
