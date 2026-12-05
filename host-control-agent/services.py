"""services.py -- wishlist W3.2 (A4): services the agent runs for a task, knows are ready, and stops (REQUIREMENTS 11eo).

Every look in that game project started a server and a client and waited for "ready" by reading logs; web and backend work is
the same: start the API, run the tests against it, stop it. A service is a job with three more things -- a name, a
readiness test and a lease:

- `service_start {name, script, language, cwd, ready, ready_timeout, lease_minutes, holds}` starts it as a job
  (job_start with `on_busy: refuse`: a service never waits in a queue) and RETURNS WHEN IT IS READY: `ready` is
  `{log: <regex>}` (a line in its log), `{port: <n>}` (a TCP port that accepts) or `{http: <loopback url>}` (any answer
  below 500). A port already open before the start is a 409 (someone else's server would look ready at once). If it
  exits first, or is not ready within `ready_timeout`, its whole tree is ended and the reply carries the end of its
  log -- nothing is left running half-started. One call waits at most 100 s (a client's HTTP timeout); past that it
  answers `still_starting` and `service_wait` goes on, while the agent's pump loop keeps the ready deadline.
- `service_status`, `service_logs {name, since}` (job_wait's reader, from a byte offset), `service_renew {name,
  lease_minutes}`, `service_stop {name}` (the job's tree, through its Job Object), `service_list`.
- **The lease.** A service runs until `service_stop` or until its lease ends (default 60 minutes, renewable): the
  agent's pump loop ends an expired service and logs `SERVICE <name> lease ended`. A task that forgets to stop what
  it started cannot leave it running.
- One running service per name per key: a second start is a 409 naming the running one. A scoped key sees and stops
  only its own services.

The record is the job's own (an annotation `service: {...}` on its job record), so the job tools see a service too.
"""
from __future__ import annotations

import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Literal, Optional

from pydantic import Field, model_validator

import host_jobs
import job_tools as JT
import tool_specs
from job_tools import ToolError

NAME = r"^[A-Za-z0-9][\w.\-]{0,63}$"
LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}
EXPIRE_EVERY_SECONDS = float(os.getenv("OPENFIST_SERVICE_CHECK_SECONDS", "") or 15)   # tests set 1
_last_expire = 0.0


class Ready(tool_specs.ToolArgs):
    log: str = Field("", description="a regular expression: ready when a line of the service's log matches")
    port: int = Field(0, ge=0, le=65535, description="ready when this TCP port on this machine accepts a connection")
    http: str = Field("", description="ready when this loopback URL answers with a status below 500")

    @model_validator(mode="after")
    def _one(self) -> "Ready":
        given = [k for k in ("log", "port", "http") if getattr(self, k)]
        if len(given) != 1:
            raise ValueError("ready needs exactly one of log, port or http")
        if self.log:
            try:
                re.compile(self.log)
            except re.error as exc:                        # not a ValueError: pydantic would let it out as a 500
                raise ValueError(f"ready.log is not a valid regular expression: {exc}") from None
        if self.http:
            u = urllib.parse.urlparse(self.http)
            if u.scheme not in {"http", "https"} or (u.hostname or "") not in LOOPBACK:
                raise ValueError("ready.http must be an http(s) URL on this machine (127.0.0.1, localhost, ::1)")
        return self


class ServiceStartArgs(tool_specs.ToolArgs):
    name: str = Field(..., pattern=NAME)
    script: str = Field(..., min_length=1)
    language: str = "auto"
    cwd: str = ""
    ready: Ready
    ready_timeout: float = Field(60.0, gt=0, le=1800, description="seconds to become ready; the call itself waits at most 100 s")
    lease_minutes: float = Field(60.0, gt=0, le=24 * 60)
    holds: List[str] = Field(default_factory=list)


class ServiceNameArgs(tool_specs.ToolArgs):
    name: str = Field(..., pattern=NAME)


class ServiceLogsArgs(ServiceNameArgs):
    since: int = Field(0, ge=0)
    max_chars: int = Field(10000, ge=500, le=200000)


class ServiceRenewArgs(ServiceNameArgs):
    lease_minutes: float = Field(60.0, gt=0, le=24 * 60)


class ServiceListArgs(tool_specs.ToolArgs):
    all: bool = Field(False, description="also services that have ended (the last 50 jobs)")


def _services(running_only: bool = True) -> List[Dict[str, Any]]:
    c = JT.ctx()
    jobs = host_jobs.jobs(c.jobs_dir, limit=200 if running_only else 50, running_only=running_only, with_tail=False, boot=c.boot_id)
    return [j for j in jobs if isinstance(j.get("service"), dict) and JT._mine(j)]


def _find(name: str) -> Optional[Dict[str, Any]]:
    for j in _services(running_only=True):
        if j["service"].get("name") == name:
            return j
    return None


def _find_any(name: str) -> Dict[str, Any]:
    j = _find(name)
    if j is None:
        for k in _services(running_only=False):
            if k["service"].get("name") == name:
                return k
        raise ToolError(404, f"no service {name}")
    return j


def _brief(j: Dict[str, Any]) -> Dict[str, Any]:
    s = j.get("service") or {}
    now = time.time()
    return {"name": s.get("name"), "job": j["id"], "running": bool(j.get("running")), "ready": s.get("ready"),
            "ready_at": s.get("ready_at"), "lease_until": s.get("lease_until"),
            "lease_minutes_left": round(max(0.0, float(s.get("lease_until") or 0) - now) / 60, 1) if j.get("running") else 0,
            "exit_code": j.get("exit_code"), "minutes": j.get("minutes"), "ended_by": s.get("ended_by")}


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def http_answers(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout) as r:
            return r.status < 500
    except urllib.error.HTTPError as e:
        return e.code < 500
    except (OSError, ValueError):
        return False


def _tail(stamp: str, n: int = 4000) -> str:
    c = JT.ctx()
    path = host_jobs.log_path(c.jobs_dir, stamp)
    size = JT.read_from(path, 0, 0)["size"]
    return JT.read_from(path, max(0, size - n), n)["text"]


BLOCK_SECONDS = 100.0                       # one HTTP call never outlives a client's timeout; service_wait goes on


def ready_now(stamp: str, test: Dict[str, Any]) -> bool:
    """Is the service ready by its own test? Stateless, so any caller (service_wait, the pump loop) can ask."""
    if test.get("log"):
        text = JT.read_from(host_jobs.log_path(JT.ctx().jobs_dir, stamp), 0, 4 * 1024 * 1024)["text"]
        return bool(re.search(test["log"], text, re.M))
    if test.get("port"):
        return port_open(int(test["port"]))
    if test.get("http"):
        return http_answers(str(test["http"]))
    return False


def _svc(j: Dict[str, Any]) -> Dict[str, Any]:
    return dict(j.get("service") or {})


def _settle(stamp: str, deadline_kill: bool = True) -> Dict[str, Any]:
    """Look at a starting service once: mark it ready, or end it if it exited or its ready time is up."""
    c = JT.ctx()
    rec = host_jobs.get(c.jobs_dir, stamp, boot=c.boot_id) or {}
    svc = _svc(rec)
    if svc.get("ready") or svc.get("ended_by"):
        return {"state": "ready" if svc.get("ready") else "ended", "rec": rec}
    if ready_now(stamp, svc.get("ready_test") or {}):
        svc.update(ready=True, ready_at=time.time())
        host_jobs.annotate(c.jobs_dir, stamp, service=svc)
        print(f"SERVICE {svc.get('name')} ready in {svc['ready_at'] - float(svc.get('started') or svc['ready_at']):.1f} s "
              f"(job {stamp})", flush=True)
        return {"state": "ready", "rec": {**rec, "service": svc}}
    if rec and not rec.get("running"):
        svc["ended_by"] = f"exited with code {rec.get('exit_code')} before it was ready"
        host_jobs.annotate(c.jobs_dir, stamp, service=svc)
        return {"state": "exited", "rec": rec}
    if deadline_kill and time.time() >= float(svc.get("ready_deadline") or 0):
        try:
            JT.job_kill(tool_specs.validate("job_kill", {"id": stamp}))
        except ToolError:
            pass
        svc["ended_by"] = "not ready in time"
        host_jobs.annotate(c.jobs_dir, stamp, service=svc)
        print(f"SERVICE {svc.get('name')} not ready in time; stopped (job {stamp})", flush=True)
        return {"state": "timed_out", "rec": rec}
    return {"state": "starting", "rec": rec}


def _wait_ready(stamp: str, name: str, block: float) -> Dict[str, Any]:
    began = time.time()
    while True:
        r = _settle(stamp)
        rec = host_jobs.get(JT.ctx().jobs_dir, stamp, boot=JT.ctx().boot_id) or {}
        svc = _svc(rec)
        if r["state"] == "ready":
            return {"ok": True, "name": name, "job": stamp, "ready": True, "ready_at": svc.get("ready_at"),
                    "ready_after_seconds": round(float(svc.get("ready_at") or 0) - float(svc.get("started") or 0), 2),
                    "lease_until": svc.get("lease_until")}
        if r["state"] == "exited":
            raise ToolError(409, f"service {name} exited with code {rec.get('exit_code')} before it was ready",
                            job=stamp, exit_code=rec.get("exit_code"), log_tail=_tail(stamp))
        if r["state"] in {"timed_out", "ended"}:
            raise ToolError(504, f"service {name} was not ready in time; it was stopped", job=stamp, log_tail=_tail(stamp))
        if time.time() - began >= block:
            return {"ok": True, "name": name, "job": stamp, "ready": False, "still_starting": True,
                    "ready_deadline": svc.get("ready_deadline"),
                    "note": "still starting: service_wait goes on waiting (the agent stops it at its ready deadline)"}
        time.sleep(0.25)


@tool_specs.register("service_start", ServiceStartArgs, "Start a named service (a server for a task) and return once it is "
                     "ready (a log line, a port or a loopback URL); its lease ends it if nobody stops it.", group="services")
def service_start(a: ServiceStartArgs) -> Dict[str, Any]:
    c = JT.ctx()
    running = _find(a.name)
    if running is not None:
        raise ToolError(409, f"service {a.name} is already running (job {running['id']}); stop it or use another name",
                        job=running["id"])
    if a.ready.port and port_open(a.ready.port):              # someone else's server would look ready at once
        raise ToolError(409, f"port {a.ready.port} is already in use on this machine; {a.name} was not started")
    started = JT.job_start(tool_specs.validate("job_start", {
        "script": a.script, "language": a.language, "cwd": a.cwd, "label": f"service {a.name}", "holds": a.holds,
        "on_busy": "refuse"}))
    stamp = started["job"]
    now = time.time()
    test = {k: v for k, v in a.ready.model_dump().items() if v}
    host_jobs.annotate(c.jobs_dir, stamp, service={"name": a.name, "ready": False, "ready_test": test, "started": now,
                                                   "ready_deadline": now + a.ready_timeout,
                                                   "lease_until": now + a.lease_minutes * 60, "key": c.caller()})
    return _wait_ready(stamp, a.name, min(a.ready_timeout, BLOCK_SECONDS))


class ServiceWaitArgs(ServiceNameArgs):
    timeout: float = Field(60.0, ge=0, le=110)


@tool_specs.register("service_wait", ServiceWaitArgs, "Wait (up to 110 s a call) for a service that is still starting.",
                     group="services", read_only=True)
def service_wait(a: ServiceWaitArgs) -> Dict[str, Any]:
    j = _find_any(a.name)
    return _wait_ready(j["id"], a.name, a.timeout)


def _mark_ended(stamp: str, why: Optional[str]) -> None:
    c = JT.ctx()
    rec = host_jobs.get(c.jobs_dir, stamp, boot=c.boot_id) or {}
    svc = dict(rec.get("service") or {})
    svc["ended_by"] = why
    host_jobs.annotate(c.jobs_dir, stamp, service=svc)


@tool_specs.register("service_status", ServiceNameArgs, "A service: running, ready, its job, and how much lease is left.",
                     group="services", read_only=True)
def service_status(a: ServiceNameArgs) -> Dict[str, Any]:
    return {"ok": True, **_brief(_find_any(a.name))}


@tool_specs.register("service_logs", ServiceLogsArgs, "A service's log from a byte offset (next_offset for the next call).",
                     group="services", read_only=True)
def service_logs(a: ServiceLogsArgs) -> Dict[str, Any]:
    j = _find_any(a.name)
    chunk = JT.read_from(host_jobs.log_path(JT.ctx().jobs_dir, j["id"]), a.since, a.max_chars)
    return {"ok": True, "name": a.name, "job": j["id"], "running": bool(j.get("running")), "text": chunk["text"],
            "next_offset": chunk["next_offset"], "more": chunk["more"]}


@tool_specs.register("service_renew", ServiceRenewArgs, "Give a running service a new lease (from now).", group="services")
def service_renew(a: ServiceRenewArgs) -> Dict[str, Any]:
    j = _find(a.name)
    if j is None:
        raise ToolError(404, f"no running service {a.name}")
    svc = dict(j["service"])
    svc["lease_until"] = time.time() + a.lease_minutes * 60
    host_jobs.annotate(JT.ctx().jobs_dir, j["id"], service=svc)
    return {"ok": True, **_brief({**j, "service": svc})}


@tool_specs.register("service_stop", ServiceNameArgs, "Stop a service and everything it started.", group="services")
def service_stop(a: ServiceNameArgs) -> Dict[str, Any]:
    j = _find(a.name)
    if j is None:
        raise ToolError(404, f"no running service {a.name}")
    _mark_ended(j["id"], "service_stop")           # 11fj.5: the reason first, then the kill (see expire_once)
    k = JT.job_kill(tool_specs.validate("job_kill", {"id": j["id"]}))
    print(f"SERVICE {a.name} stopped (job {j['id']}, {k.get('processes_ended')} process(es))", flush=True)
    return {"ok": bool(k.get("ok")), "name": a.name, "job": j["id"], "processes_ended": k.get("processes_ended")}


@tool_specs.register("service_list", ServiceListArgs, "The caller's services: running ones, or with all, recent ones too.",
                     group="services", read_only=True)
def service_list(a: ServiceListArgs) -> Dict[str, Any]:
    return {"ok": True, "services": [_brief(j) for j in _services(running_only=not a.all)]}


def expire_once(now: Optional[float] = None) -> List[str]:
    """The agent calls this from its pump loop: end every running service whose lease has run out."""
    global _last_expire
    now = time.time() if now is None else now
    if now - _last_expire < EXPIRE_EVERY_SECONDS:
        return []
    _last_expire = now
    c = JT.ctx()
    ended = []
    for j in host_jobs.jobs(c.jobs_dir, limit=200, running_only=True, with_tail=False, boot=c.boot_id):
        svc = j.get("service")
        if isinstance(svc, dict) and not svc.get("ready") and not svc.get("ended_by"):
            if _settle(j["id"])["state"] == "timed_out":          # nobody waiting: the agent keeps the ready deadline
                ended.append(j["id"])
                continue
        if isinstance(svc, dict) and float(svc.get("lease_until") or 0) and float(svc["lease_until"]) <= now:
            # 11fj.5: the reason is written BEFORE the kill -- the port closes the moment the tree dies, and a status read
            # in that gap saw "not running" with no reason (the lease test's flake, reproduced on the cloud copy)
            _mark_ended(j["id"], "lease ended")
            try:
                JT.job_kill(tool_specs.validate("job_kill", {"id": j["id"]}))
            except ToolError:
                _mark_ended(j["id"], None)            # it is still running: the next pass tries again
                continue
            print(f"SERVICE {svc.get('name')} lease ended (job {j['id']})", flush=True)
            ended.append(j["id"])
    return ended
