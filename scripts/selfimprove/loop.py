"""Drive one self-improvement cycle: triage -> propose -> (bench runs) -> gate -> keep or revert.

Split into two commands on purpose, so the expensive part (running the bench) stays in the shell
script and this stays a pure, testable decision:

    python scripts/selfimprove/loop.py propose --triage t.json --env-out .env.selfimprove
    python scripts/selfimprove/loop.py gate --before a.json --after b.json --proposals p.json

`gate` exits 0 when the change was kept and 10 when it was reverted, so the caller can branch.
Nothing here writes source code. See openfist-service/self_improve.py for why that boundary exists.

11fr (PLAN 10au SI1) closes the loop: one command runs a whole night, started by the service's night action
(self_loop.py: the card is free and the owner is away) as a detached job on the host:

    python scripts/selfimprove/loop.py cycle [--dry-run] [--rollback-reason TEXT]
    python scripts/selfimprove/loop.py undo [--reason TEXT]

A night: the hands-off bench and this month's held-out tasks on the committed settings; triage; bounded proposals from
the FIXED set's failures only; the stack restarted with `--env-file .env --env-file .env.selfimprove`; both sets again;
the gate (ratchet on the fixed set, nothing lost on the held-out set); kept values move into a marked block at the end
of .env, so every later restart, by any path, keeps them; reverted ones leave nothing behind. If the owner comes back
(the host agent's owner_presence says present twice, or playing), the bench stops and the committed settings return.
The last line of the output is RESULT_MARK + one JSON object, which the service reads back from the job's log.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))
sys.path.insert(0, str(ROOT / "host-control-agent"))

import busy_guard  # noqa: E402  -- 11fz NG1: other sessions' jobs come first
import self_improve as si  # noqa: E402
from quiet_spawn import quiet_popen, quiet_run  # noqa: E402  -- 11r: nothing OpenFist runs flashes a window

DEFAULT_LEDGER = ROOT / "evaluation" / "self-improve-ledger.json"
DEFAULT_ENV = ROOT / ".env.selfimprove"
STATE_DIR = ROOT / "evaluation" / "self-improve"
RESULT_MARK = "=== self-improve result: "
ENV_BLOCK_START = ("# >>> self-improve: values kept by the night cycle (evaluation/self-improve-ledger.json says why; "
                   "\"undo the last self change\" reverts the newest)")
ENV_BLOCK_END = "# <<< self-improve"
DISABLED_PREFIX = "#[self-improve] "   # the owner's own line for a knob the block now sets; restored when the block lets go
LOCK_MAX_AGE_S = 4 * 3600


def _read_json(path: str) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def cmd_propose(args: argparse.Namespace) -> int:
    triage = _read_json(args.triage)
    findings = triage.get("findings") or []
    ledger = si.Ledger.load(Path(args.ledger))
    settings = ledger.effective_settings()
    proposals = si.propose(findings, settings, max_changes=args.max_changes, tried=ledger.recently_tried())   # 11fr SI3

    if not proposals:
        # Not a failure: it means nothing failed *every* repeat in a way the surface can address.
        print("no proposals: nothing is failing deterministically in a way a declared knob can address")
        Path(args.proposals_out).write_text(json.dumps([], indent=2), encoding="utf-8")
        return 0

    candidate, refused = si.apply_proposals(settings, proposals)
    for note in refused:
        print(f"refused: {note}")
    Path(args.env_out).write_text(si.render_env(candidate), encoding="utf-8")
    Path(args.proposals_out).write_text(json.dumps(
        {"proposals": proposals, "refused": refused, "settings_before": settings, "settings_after": candidate},
        indent=2), encoding="utf-8")

    print(f"{len(proposals)} proposal(s):")
    for p in proposals:
        print(f"  {p['knob']}: {p['from']} -> {p['to']}")
        print(f"     because {p['because']}")
    print(f"\nwrote {args.env_out} (restart the stack with it to try the change)")
    return 0


def cmd_gate(args: argparse.Namespace) -> int:
    before, after = _read_json(args.before), _read_json(args.after)
    verdict = si.gate(before, after)
    bundle = _read_json(args.proposals) if args.proposals and Path(args.proposals).is_file() else {}
    proposals = bundle.get("proposals") or []

    ledger = si.Ledger.load(Path(args.ledger))
    entry = ledger.record(
        proposals=proposals,
        verdict=verdict,
        settings_before=bundle.get("settings_before") or {},
        settings_after=bundle.get("settings_after") or {},
        refused=bundle.get("refused") or [],
        label=str(after.get("label") or ""),
    )
    ledger.save()

    env_path = Path(args.env_out)
    if verdict["keep"]:
        env_path.write_text(si.render_env(entry["settings_after"]), encoding="utf-8")
    elif env_path.is_file():
        env_path.unlink()          # reverting means the stack goes back to its committed settings

    print(f"cycle {entry['cycle']}: {verdict['reason']}")
    print(f"  pass count {verdict['before_pass']} -> {verdict['after_pass']}")
    if verdict["fixed"]:
        print(f"  fixed: {', '.join(verdict['fixed'])}")
    if verdict["regressions"]:
        print(f"  regressed: {', '.join(verdict['regressions'])}")
    print(f"  ledger: {args.ledger}")
    return 0 if verdict["keep"] else 10


def cmd_status(args: argparse.Namespace) -> int:
    ledger = si.Ledger.load(Path(args.ledger))
    kept = [e for e in ledger.entries if e.get("verdict", {}).get("keep")]
    print(f"{len(ledger.entries)} cycle(s), {len(kept)} kept")
    for entry in ledger.entries[-args.limit:]:
        mark = "kept    " if entry["verdict"].get("keep") else "reverted"
        knobs = ", ".join(f"{p['knob']} {p['from']}->{p['to']}" for p in entry.get("proposals") or []) or "(no change)"
        print(f"  #{entry['cycle']:>3} {mark} {knobs}")
        print(f"       {entry['verdict'].get('reason')}")
    print("\neffective surface:")
    for name, value in sorted(ledger.effective_settings().items()):
        print(f"  {name}={value}")
    return 0


# --------------------------------------------------------------------------- 11fr: the settings the container really has
_LINE_RE = re.compile(r"^\s*([A-Z][A-Z0-9_]*)\s*=(.*)$")


def _unquote(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v.split(" #", 1)[0].strip()


def split_env(text: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    """(the owner's own values, the block's values). The owner's include lines this tool disabled (they are still his)."""
    own: Dict[str, str] = {}
    block: Dict[str, str] = {}
    inside = False
    for raw in str(text or "").lstrip("\ufeff").splitlines():
        line = raw.rstrip("\r")
        if line.startswith(ENV_BLOCK_START[:24]):
            inside = True
            continue
        if line.startswith(ENV_BLOCK_END):
            inside = False
            continue
        if line.startswith(DISABLED_PREFIX):
            line = line[len(DISABLED_PREFIX):]
        elif line.lstrip().startswith("#"):
            continue
        m = _LINE_RE.match(line)
        if m:
            (block if inside else own)[m.group(1)] = _unquote(m.group(2))
    return own, block


def compose_defaults(compose_text: str, service: str = "openfist") -> Dict[str, str]:
    """`KEY: ${KEY:-default}` lines of one service in docker-compose.yml: what the container gets when .env is silent."""
    out: Dict[str, str] = {}
    inside = False
    for line in str(compose_text or "").splitlines():
        if re.match(r"^  [A-Za-z0-9_-]+:\s*$", line):
            inside = line.strip() == f"{service}:"
            continue
        if inside:
            m = re.match(r"^\s+([A-Z][A-Z0-9_]*):\s*\$\{\1:-([^}]*)\}", line)
            if m:
                out[m.group(1)] = m.group(2).strip()
    return out


def _surface(values: Dict[str, str], defaults: Dict[str, str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for knob in si.TUNING_SURFACE:
        raw = values.get(knob.name, defaults.get(knob.name))
        out[knob.name] = knob.coerce(raw) if raw not in (None, "") else knob.default
    return out


def live_settings(env_text: str, compose_text: str) -> Dict[str, Any]:
    """The surface as the running container sees it: the block, else the owner's .env, else the compose default."""
    own, block = split_env(env_text)
    return _surface({**own, **block}, compose_defaults(compose_text))


def owner_settings(env_text: str, compose_text: str) -> Dict[str, Any]:
    """The surface without anything the loop kept: what "undo everything" would return to."""
    own, _block = split_env(env_text)
    return _surface(own, compose_defaults(compose_text))


def _render(knob: si.Knob, value: Any) -> str:
    return ("true" if value else "false") if knob.kind == "bool" else str(value)


def block_values(effective: Dict[str, Any], baseline: Dict[str, Any]) -> Dict[str, str]:
    """The kept values that differ from the owner's own: only those go in the block."""
    out: Dict[str, str] = {}
    for knob in si.TUNING_SURFACE:
        if knob.name in effective and knob.coerce(effective[knob.name]) != knob.coerce(baseline.get(knob.name, knob.default)):
            out[knob.name] = _render(knob, knob.coerce(effective[knob.name]))
    return out


def kept_changes(ledger: si.Ledger) -> Dict[str, Any]:
    """Only what the loop changed and still keeps: each live kept cycle's proposed knobs, the later cycle winning. A knob
    the loop never moved stays the owner's, even if he edits it after a cycle (the ledger's full snapshots are evidence,
    not the block)."""
    out: Dict[str, Any] = {}
    for entry in ledger.entries:
        if not entry.get("verdict", {}).get("keep") or entry.get("undone"):
            continue
        after = entry.get("settings_after") or {}
        for proposal in entry.get("proposals") or []:
            name = str(proposal.get("knob") or "")
            if name in si.KNOBS_BY_NAME:
                out[name] = after.get(name, proposal.get("to"))
    return out


def apply_env_block(env_text: str, values: Dict[str, str]) -> str:
    """Rewrite .env so `values` are what every restart reads, and nothing else changes.

    One value per key, so no parser's "first or last wins" can matter: the owner's own line for a key the block sets is
    disabled with DISABLED_PREFIX, and restored when the block no longer sets it. Every other line, secrets included,
    is kept byte for byte (read and written by this function only; nothing is printed)."""
    text = str(env_text or "")
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    text = text[len(bom):]
    newline = "\r\n" if "\r\n" in text else "\n"
    out: List[str] = []
    inside = False
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if line.startswith(ENV_BLOCK_START[:24]):
            inside = True
            continue
        if line.startswith(ENV_BLOCK_END):
            inside = False
            continue
        if inside:
            continue
        if line.startswith(DISABLED_PREFIX):
            m = _LINE_RE.match(line[len(DISABLED_PREFIX):])
            if m and m.group(1) not in values:
                line = line[len(DISABLED_PREFIX):]
        else:
            m = _LINE_RE.match(line)
            if m and not line.lstrip().startswith("#") and m.group(1) in values:
                line = DISABLED_PREFIX + line
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    if values:
        out += ["", ENV_BLOCK_START] + [f"{k}={v}" for k, v in sorted(values.items())] + [ENV_BLOCK_END]
    return bom + newline.join(out) + newline


# --------------------------------------------------------------------------- 11fr: the bench, read as tasks
def bench_summary(report: Dict[str, Any]) -> Dict[str, Any]:
    """Per TASK (a task passes only when every repeat passed), so a two-repeat night reads like the 14/14 nightly."""
    tasks: Dict[str, Dict[str, Any]] = {}
    wall = 0.0
    for row in report.get("results", []) or []:
        t = tasks.setdefault(str(row.get("task")), {"class": str(row.get("class") or "?"), "ok": True, "steps": 0, "runs": 0})
        t["ok"] = t["ok"] and bool(row.get("passed"))
        t["steps"] += int(row.get("steps") or 0)
        t["runs"] += 1
        wall += float(row.get("wall_s") or 0.0)
    per_class: Dict[str, List[int]] = {}
    for t in tasks.values():
        agg = per_class.setdefault(t["class"], [0, 0])
        agg[0] += 1 if t["ok"] else 0
        agg[1] += 1
    return {"passed": sum(1 for t in tasks.values() if t["ok"]), "total": len(tasks), "per_class": per_class,
            "failed": sorted(k for k, t in tasks.items() if not t["ok"]), "wall_s": round(wall, 1),
            "label": str(report.get("label") or "")}


def verified_runs(*reports: Dict[str, Any], limit: int = 200) -> List[Dict[str, str]]:
    """Runs whose code checks passed (scripts/train/distill.py import-bench's rule): their transcripts are training pairs."""
    out: List[Dict[str, str]] = []
    for report in reports:
        for row in report.get("results", []) or []:
            if row.get("passed") and row.get("run_id") and len(out) < limit:
                out.append({"run_id": str(row["run_id"]), "task": str(row.get("task") or "")})
    return out


def heldout_file(now: Optional[datetime] = None) -> Path:
    """This month's held-out tasks, generated by task_gen.py's code templates (never a model) and never tuned on."""
    import task_gen  # scripts/bench, a protected path
    now = now or datetime.now(timezone.utc)
    path = STATE_DIR / f"heldout-{now.year:04d}{now.month:02d}.json"
    if not path.is_file():
        tasks = task_gen.generate(si.HELDOUT_COUNT, si.heldout_seed(now.year, now.month), si.HELDOUT_TEMPLATES)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"_doc": "11fr held-out tasks: the loop never tunes on these. Checks come from code.",
                                    "tasks": tasks}, indent=2) + "\n", encoding="utf-8")
    return path


class Yielded(Exception):
    """The owner came back: stop, and put the committed settings back."""


def _dotenv_value(key: str) -> str:
    own, block = split_env(_read(ROOT / ".env"))
    return {**own, **block}.get(key, "")


def _host_call(tool: str, args: Dict[str, Any]) -> Any:
    """One call to the host agent on this machine; None when it cannot be asked."""
    url = os.getenv("OPENFIST_HOST_CONTROL_URL", "http://127.0.0.1:8091").rstrip("/").replace("host.docker.internal", "127.0.0.1")
    try:
        req = urllib.request.Request(url + "/control", data=json.dumps({"tool": tool, "args": args}).encode(),
                                     headers={"Content-Type": "application/json",
                                              "X-Openfist-Api-Key": _dotenv_value("OPENFIST_HOST_CONTROL_API_KEY")})
        with urllib.request.urlopen(req, timeout=15) as r:
            node: Any = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None
    for _ in range(3):
        if isinstance(node, dict) and isinstance(node.get("result"), dict) and "jobs" not in node:
            node = node["result"]
    return node


QUIET_GIVE_UP_S = 30 * 60      # before a trial: wait this long for other work, then yield with nothing changed
QUIET_POLL_S = 60


def wait_for_quiet(log: Callable[[str], None], give_up_s: Optional[float] = None,
                   listing: Callable[[], Any] = lambda: _host_call("job_list", {"running_only": True, "limit": 200}),
                   sleep: Callable[[float], None] = time.sleep) -> None:
    """11fz NG1: never restart the service while a host job that is not the night's own runs (his other sessions' ship
    and capture jobs, the `$t = 0` chains waiting on them). Before a trial: give up after `give_up_s` (Yielded, nothing
    changed). Before putting the committed settings back: wait as long as it takes for known work; when the host
    cannot be asked at all, the committed settings go back anyway (unknown blocks a trial, never a restore)."""
    waited, said = 0.0, ""
    while True:
        node = listing()
        if node is None and give_up_s is None:
            log("could not list the host's jobs; putting the committed settings back anyway")
            return
        why = "the host could not list its jobs" if node is None else busy_guard.why_busy(node)
        if not why:
            return
        if give_up_s is not None and waited >= give_up_s:
            raise Yielded(f"{why}; the trial was not started")
        if why != said or int(waited) % 600 == 0:
            log(f"waiting before a restart: {why}")
            said = why
        sleep(QUIET_POLL_S)
        waited += QUIET_POLL_S


def owner_presence() -> Dict[str, Any]:
    """The host agent's owner_presence (W2.3), asked on this machine. {} when it cannot be asked: unknown is not "back"."""
    url = os.getenv("OPENFIST_HOST_CONTROL_URL", "http://127.0.0.1:8091").rstrip("/")
    if "host.docker.internal" in url:
        url = url.replace("host.docker.internal", "127.0.0.1")
    key = _dotenv_value("OPENFIST_HOST_CONTROL_API_KEY")
    try:
        req = urllib.request.Request(url + "/control", data=json.dumps({"tool": "owner_presence", "args": {}}).encode(),
                                     headers={"Content-Type": "application/json", "X-Openfist-Api-Key": key})
        with urllib.request.urlopen(req, timeout=15) as r:
            node: Any = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return {}
    for _ in range(3):
        if isinstance(node, dict) and "level" in node:
            return node
        node = node.get("result") if isinstance(node, dict) else None
    return {}


class PresenceWatch:
    """He is back when presence says `playing` once, or `present` on two looks in a row (one stray input is not him)."""

    def __init__(self, ask: Callable[[], Dict[str, Any]] = owner_presence):
        self.ask = ask
        self.present_streak = 0
        self.why = ""

    def back(self) -> bool:
        level = str((self.ask() or {}).get("level") or "")
        if level == "playing":
            self.why = "the owner started playing"
            return True
        self.present_streak = self.present_streak + 1 if level == "present" else 0
        if self.present_streak >= 2:
            self.why = "the owner is back at the keyboard"
            return True
        return False


def _read(path: Path) -> str:
    """The file as it is on disk: line endings and a byte-order mark kept, so a rewrite changes only what it means to."""
    try:
        with open(path, "r", encoding="utf-8", newline="") as fh:
            return fh.read()
    except OSError:
        return ""


def run_bench(label: str, repeats: int, tasks: Optional[Path], watch: Optional[PresenceWatch], log: Callable[[str], None],
              poll_s: float = 60.0) -> Dict[str, Any]:
    """One bench run on the host (the bench is a protected path: it is run, never edited). Returns the results report."""
    cmd = [sys.executable, str(ROOT / "scripts" / "bench" / "run_bench.py"), "--repeats", str(repeats), "--agent-timeout", "180",
           "--label", label]
    if tasks is None:
        cmd += ["--only", *si.BENCH_HANDS_OFF, "--skip", *si.BENCH_SKIP_HANDS_OFF]
    else:
        cmd += ["--tasks", str(tasks)]
    proc = quiet_popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    lines: List[str] = []
    reader = threading.Thread(target=lambda: lines.extend(proc.stdout), daemon=True)
    reader.start()
    last = time.time()
    while proc.poll() is None:
        time.sleep(1.0)
        if watch is not None and time.time() - last >= poll_s:
            last = time.time()
            if watch.back():
                proc.terminate()
                try:
                    proc.wait(timeout=20)
                except Exception:  # noqa: BLE001
                    proc.kill()
                raise Yielded(watch.why)
    reader.join(timeout=10)
    text = "".join(lines)
    m = re.search(r"^Saved\s+(.+\.json)\s*$", text, re.M)
    if not m:
        tail = text.strip().splitlines()[-3:]
        raise RuntimeError(f"the bench ({label}) wrote no results: " + " | ".join(tail)[:300])
    log(f"bench {label}: saved {m.group(1).strip()}")
    return json.loads(Path(m.group(1).strip()).read_text(encoding="utf-8"))


def _health(timeout_s: float = 180.0) -> bool:
    url = os.getenv("OPENFIST_URL", "http://127.0.0.1:8080").rstrip("/") + "/health"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=8) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(5)
    return False


def restart_command(candidate: bool) -> List[str]:
    """nightly.ps1's restart, the one way: compose reads .env (and, for a trial, .env.selfimprove after it)."""
    files = ["--env-file", ".env"] + (["--env-file", DEFAULT_ENV.name] if candidate else [])
    return ["docker", "compose", "-f", "docker-compose.yml", *files, "up", "-d", "--no-deps", "--force-recreate", "openfist"]


def restart(candidate: bool, log: Callable[[str], None]) -> None:
    wait_for_quiet(log, give_up_s=QUIET_GIVE_UP_S if candidate else None)   # 11fz NG1
    res = quiet_run(restart_command(candidate), cwd=str(ROOT), capture_output=True, text=True, timeout=600)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose up failed ({res.returncode}): {(res.stderr or res.stdout or '').strip()[-300:]}")
    if not _health():
        raise RuntimeError("the service did not answer /health within 3 minutes of the restart")
    log("restarted openfist " + ("with the candidate settings" if candidate else "on the committed settings"))


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_state(state: Dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "night.json").write_text(json.dumps(state, indent=2), encoding="utf-8")


def _finish(state: Dict[str, Any]) -> int:
    state["finished"] = _now()
    _write_state(state)
    print(RESULT_MARK + json.dumps(state, separators=(",", ":")), flush=True)
    return 0 if state.get("state") not in ("failed",) else 1


def _commit_block(ledger: si.Ledger, log: Callable[[str], None]) -> Dict[str, str]:
    """Make .env say what the ledger has kept (and nothing more), then drop the trial file."""
    env_path = ROOT / ".env"
    env_text = _read(env_path)
    baseline = owner_settings(env_text, _read(ROOT / "docker-compose.yml"))
    values = block_values({**baseline, **kept_changes(ledger)}, baseline)
    new_text = apply_env_block(env_text, values)
    if new_text != env_text:
        with open(env_path, "w", encoding="utf-8", newline="") as fh:   # Python 3.9 on the host: no write_text(newline=)
            fh.write(new_text)
        log(f".env block now sets {len(values)} value(s)")
    if DEFAULT_ENV.is_file():
        DEFAULT_ENV.unlink()
    return values


def _acquire_lock() -> bool:
    lock = STATE_DIR / "cycle.lock"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if lock.is_file() and time.time() - lock.stat().st_mtime < LOCK_MAX_AGE_S:
        return False
    lock.write_text(str(os.getpid()), encoding="utf-8")
    return True


def _release_lock() -> None:
    try:
        (STATE_DIR / "cycle.lock").unlink()
    except OSError:
        pass


def cmd_cycle(args: argparse.Namespace) -> int:
    def log(msg: str) -> None:
        print(f"[{_now()}] {msg}", flush=True)

    state: Dict[str, Any] = {"state": "running", "phase": "start", "started": _now(), "dry_run": bool(args.dry_run),
                             "baseline": {}, "candidate": {}, "proposals": [], "unanswered": [], "verdict": {}, "cycle": None, "summary": ""}
    if not _acquire_lock():
        state.update(state="failed", summary="another self-improvement cycle is still running (evaluation/self-improve/cycle.lock)")
        return _finish(state)
    ledger = si.Ledger.load(Path(args.ledger))
    trial = False
    try:
        if not _health(30):
            state.update(state="failed", summary="the service was not healthy, so nothing was measured")
            return _finish(state)
        if DEFAULT_ENV.is_file() and not args.dry_run:   # an earlier night that died mid-trial: committed settings first
            DEFAULT_ENV.unlink()
            restart(False, log)
        if args.rollback_reason:                      # 11fr req 6: real runs said the last kept change made things worse
            line = ledger.undo_last(args.rollback_reason)
            if line is None:
                state.update(state="nothing_to_undo", summary="nothing kept to roll back")
                return _finish(state)
            if not args.dry_run:
                ledger.save()
                state["kept_values"] = _commit_block(ledger, log)
                restart(False, log)
            state.update(state="rolled_back", cycle=line["cycle"], summary=f"rolled back cycle {line['undoes']}: {args.rollback_reason}"[:300])
            return _finish(state)
        watch = None if args.no_yield else PresenceWatch()
        held = heldout_file()
        state["phase"] = "baseline"
        _write_state(state)
        base_fixed = run_bench("si-base", args.repeats, None, watch, log)
        base_held = run_bench("si-heldout", args.repeats, held, watch, log)
        state["baseline"] = {"fixed": bench_summary(base_fixed), "heldout": bench_summary(base_held)}
        state["verified"] = verified_runs(base_fixed, base_held)   # 11fr SI5: passed bench runs feed the distillation gate
        import triage  # scripts/bench, a protected path
        findings = triage.triage(base_fixed).get("findings") or []
        settings = live_settings(_read(ROOT / ".env"), _read(ROOT / "docker-compose.yml"))
        proposals = si.propose(findings, settings, max_changes=args.max_changes, tried=ledger.recently_tried())   # 11fr SI3: a reverted guess waits; the next idea gets its turn
        state["proposals"] = proposals
        state["unanswered"] = si.unanswered(findings, proposals)   # 11fr SI4: what no setting answers may become a change request
        b = state["baseline"]
        measured = (f"bench {b['fixed']['passed']}/{b['fixed']['total']}, held-out {b['heldout']['passed']}/{b['heldout']['total']}")
        if not proposals:
            state.update(state="nothing_to_try", summary=f"{measured}; nothing failed every repeat in a way a setting on the surface addresses")
            return _finish(state)
        if args.dry_run:
            state.update(state="measured", summary=f"{measured}; dry run: would try " + ", ".join(f"{p['knob']} {p['from']}->{p['to']}" for p in proposals))
            return _finish(state)
        candidate, refused = si.apply_proposals(settings, proposals)
        wait_for_quiet(log, give_up_s=QUIET_GIVE_UP_S)   # 11fz NG1: yields here, before anything changes, if other work runs
        DEFAULT_ENV.write_text(si.render_env({p["knob"]: candidate[p["knob"]] for p in proposals if p["knob"] in candidate}), encoding="utf-8")
        trial = True
        state["phase"] = "candidate"
        _write_state(state)
        restart(True, log)
        cand_fixed = run_bench("si-cand", args.repeats, None, watch, log)
        cand_held = run_bench("si-cand-heldout", args.repeats, held, watch, log)
        state["candidate"] = {"fixed": bench_summary(cand_fixed), "heldout": bench_summary(cand_held)}
        verdict = si.gate_cycle(base_fixed, cand_fixed, base_held, cand_held)
        entry = ledger.record(proposals, verdict, settings, candidate, refused, label=f"night {_now()[:10]}")
        entry["kind"] = "settings"
        entry["evidence"] = {"baseline": state["baseline"], "candidate": state["candidate"]}
        ledger.save()
        state["verdict"] = {k: verdict.get(k) for k in ("keep", "reason", "fixed", "regressions", "heldout")}
        state["cycle"] = entry["cycle"]
        state["kept_values"] = _commit_block(ledger, log)
        trial = False
        restart(False, log)                           # proves the kept state is what a plain restart gives
        knobs = ", ".join(f"{p['knob']} {p['from']}->{p['to']}" for p in proposals)
        state.update(state="kept" if verdict["keep"] else "reverted", summary=f"{knobs}: {verdict['reason']}"[:400])
        return _finish(state)
    except Yielded as why:
        if trial:
            DEFAULT_ENV.unlink(missing_ok=True)
            try:
                restart(False, log)
            except Exception as exc:  # noqa: BLE001
                state["restore_error"] = str(exc)[:200]
        state.update(state="yielded", summary=f"stopped: {why}; the committed settings are in place")
        return _finish(state)
    except Exception as exc:  # noqa: BLE001 -- the night must end with a result line and the committed settings
        if trial:
            try:
                DEFAULT_ENV.unlink()
            except OSError:
                pass
            try:
                restart(False, log)
            except Exception as exc2:  # noqa: BLE001
                state["restore_error"] = str(exc2)[:200]
        state.update(state="failed", summary=f"{type(exc).__name__}: {exc}"[:400])
        return _finish(state)
    finally:
        _release_lock()


def cmd_undo(args: argparse.Namespace) -> int:
    """11fr req 6: "undo the last self change". The newest live kept change is undone and the stack restarted."""
    def log(msg: str) -> None:
        print(f"[{_now()}] {msg}", flush=True)

    state: Dict[str, Any] = {"state": "running", "phase": "undo", "started": _now(), "dry_run": bool(args.dry_run), "summary": ""}
    ledger = si.Ledger.load(Path(args.ledger))
    line = ledger.undo_last(args.reason or "the owner asked")
    if line is None:
        state.update(state="nothing_to_undo", summary="nothing the loop kept is still in effect")
        return _finish(state)
    if args.dry_run:
        state.update(state="undone", cycle=line["cycle"], summary=f"dry run: would undo cycle {line['undoes']}")
        return _finish(state)
    try:
        ledger.save()
        state["kept_values"] = _commit_block(ledger, log)
        restart(False, log)
    except Exception as exc:  # noqa: BLE001
        state.update(state="failed", summary=f"{type(exc).__name__}: {exc}"[:400])
        return _finish(state)
    state.update(state="undone", cycle=line["cycle"], summary=f"undid cycle {line['undoes']} ({args.reason or 'the owner asked'})")
    return _finish(state)


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="One bounded self-improvement cycle.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("propose", help="turn a triage report into bounded knob changes")
    p.add_argument("--triage", required=True, help="triage.py --json output")
    p.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    p.add_argument("--env-out", default=str(DEFAULT_ENV))
    p.add_argument("--proposals-out", default=str(ROOT / "evaluation" / "self-improve-proposals.json"))
    p.add_argument("--max-changes", type=int, default=si.MAX_CHANGES_PER_CYCLE)
    p.set_defaults(func=cmd_propose)

    g = sub.add_parser("gate", help="keep the change only if nothing that passed now fails")
    g.add_argument("--before", required=True)
    g.add_argument("--after", required=True)
    g.add_argument("--proposals", default=str(ROOT / "evaluation" / "self-improve-proposals.json"))
    g.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    g.add_argument("--env-out", default=str(DEFAULT_ENV))
    g.set_defaults(func=cmd_gate)

    c = sub.add_parser("cycle", help="11fr: one whole night (bench, held-out, propose, trial, gate, keep or revert)")
    c.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    c.add_argument("--repeats", type=int, default=2)
    c.add_argument("--max-changes", type=int, default=si.MAX_CHANGES_PER_CYCLE)
    c.add_argument("--dry-run", action="store_true", help="measure and propose; change nothing")
    c.add_argument("--no-yield", action="store_true", help="do not stop when the owner comes back (asked for by the owner)")
    c.add_argument("--rollback-reason", default="", help="undo the newest kept change for this reason, then stop")
    c.set_defaults(func=cmd_cycle)

    u = sub.add_parser("undo", help="11fr: undo the newest kept change and restart on what is left")
    u.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    u.add_argument("--reason", default="")
    u.add_argument("--dry-run", action="store_true")
    u.set_defaults(func=cmd_undo)

    s = sub.add_parser("status", help="what the loop has changed so far, and why")
    s.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    s.add_argument("--limit", type=int, default=10)
    s.set_defaults(func=cmd_status)

    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
