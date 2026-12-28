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
    python scripts/selfimprove/loop.py ship-change --branch openfist/claude-<id> --request N [--dry-run]

A night: the hands-off bench and this month's held-out tasks on the committed settings; triage; bounded proposals from
the FIXED set's failures only; the stack restarted with `--env-file .env --env-file .env.selfimprove`; both sets again;
the gate (ratchet on the fixed set, nothing lost on the held-out set); kept values move into a marked block at the end
of .env, so every later restart, by any path, keeps them; reverted ones leave nothing behind. If the owner comes back
(the host agent's owner_presence says present twice, or playing), the bench stops and the committed settings return.
The last line of the output is RESULT_MARK + one JSON object, which the service reads back from the job's log.

11fr SI4 (PLAN 10au): `ship-change` is the ship gate for a self change -- a green Claude Code lane branch built for one
change request (openfist-service/self_change.py). It refuses a diff outside what a self change may write, a dirty tree or
a busy host; records HEAD; merges the branch (--no-ff); rebuilds and restarts the service; benches the fixed and held-out
sets against the same night's baseline (self_improve.gate_cycle); keeps it only when nothing that passed now fails and
the push's pre-push suite is green; anything red puts the recorded HEAD back and rebuilds. A kept change is a `code`
entry in the ledger, and `undo` on it is `git revert -m 1` of its merge, pushed, rebuilt.

10bc PU2 (REQUIREMENTS 11ga): `python` is the night's Python step, armed by the service after the cycle (and its ship
gate): scripts/pyruntime.py's `update` behind the night's guards -- his games, other sessions' jobs, uncommitted tracked
files -- with one result line like every other night step.

    python scripts/selfimprove/loop.py python [--dry-run]

10bc PU3 part 2: the same step then moves the host's Python packages, only on a night the interpreter did not move (one
change at a time): scripts/pylocks.py's night_step proposes the newest pins the requirements allow and proves them on a
candidate environment; green = the lock committed (with the image locks that follow it where they share a package, PU3
part 2c; when they moved, the images are rebuilt from them and benched first, kept only when nothing that passed now
fails) and pushed (the pre-push suite), the candidate activated, a `packages` ledger entry ("undo the last self change"
reverts the commit, puts the environment before it back and rebuilds the images it moved);
OPENFIST_PACKAGE_UPDATE=false keeps the packages where they are.

10bh LU6 (b): the same step ends with the training pass (train_night.py): a small model taught the code's own verdicts, in
the night window with the card free; OPENFIST_GRPO_NIGHT=false turns it off.

10bl HK1/HK2 (REQUIREMENTS 11gj): each night starts by cleaning up (housekeeping.py: old scratch, unused models, Docker's
build cache under a cap, OpenFist's own old images); a queue run ends with the files part:

    python scripts/selfimprove/loop.py housekeep [--files] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))
sys.path.insert(0, str(ROOT / "host-control-agent"))

import busy_guard  # noqa: E402  -- 11fz NG1: other sessions' jobs come first
import distill  # noqa: E402  -- 11fr SI5: what a bench run gives the training supply, one rule
import model_trial  # noqa: E402  -- 11fr SI5: a newer model in the catalog gets a bench night first
import self_change  # noqa: E402  -- 11fr SI4: where a self change may write (diff_refusal), one definition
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
    for knob in si.TRIAL_SURFACE:   # 11fr SI5: the main model too (it can be tried and kept; it is never proposed from a failure)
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
    for knob in si.TRIAL_SURFACE:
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
    hard = [(tid, t) for tid, t in tasks.items() if si.is_hard_task(tid)]      # 10bk NT1 (5): the hard set's rate
    return {"passed": sum(1 for t in tasks.values() if t["ok"]), "total": len(tasks), "per_class": per_class,
            "hard": [sum(1 for _, t in hard if t["ok"]), len(hard)],
            "failed": sorted(k for k, t in tasks.items() if not t["ok"]), "wall_s": round(wall, 1),
            "label": str(report.get("label") or "")}


def bench_outcomes(*reports: Dict[str, Any], limit: int = 400) -> List[Dict[str, Any]]:
    """Every fixed-bench run with what its code checks said (distill.bench_outcomes, the one rule): passes are policy
    supply, failures and passes both label the verdict specialist. A held-out report gives none (11fr req 3)."""
    out: List[Dict[str, Any]] = []
    for report in reports:
        out.extend(distill.bench_outcomes(report))
    return out[:limit]


class NightSelection:
    """What every bench of one night runs (10bk NT1): one answer per process, so a baseline and its candidate, the ship
    gate and the package proof all judge the same set."""

    def __init__(self, hard: bool, retired: Sequence[str] = (), why: str = "", full_week_night: bool = False):
        self.hard, self.retired, self.why, self.full_week_night = bool(hard), list(retired), why, bool(full_week_night)

    def only(self) -> List[str]:
        return [*si.BENCH_HANDS_OFF, *(si.NIGHT_HARD if self.hard else ())]

    def skip(self) -> List[str]:
        return [*si.BENCH_SKIP_HANDS_OFF, *self.retired]

    def summary(self) -> Dict[str, Any]:
        return {"hard": self.hard, "retired": len(self.retired), "full_week_night": self.full_week_night, "why": self.why}


_SELECTION: Optional[NightSelection] = None


def _desktop_takes_input() -> bool:
    try:
        import run_bench as rb  # scripts/bench, a protected path: read, never edited
        return bool(rb.desktop_session_is_interactive())
    except Exception:  # noqa: BLE001 -- unknown is not interactive: the hard set waits
        return False


def base_history(results_dir: Optional[Path] = None, label: str = "si-base") -> List[Tuple[datetime, Dict[str, Any]]]:
    """The night's base-bench reports on disk (scripts/bench/results/<stamp>-si-base.json), oldest first."""
    out: List[Tuple[datetime, Dict[str, Any]]] = []
    folder = results_dir or (ROOT / "scripts" / "bench" / "results")
    for path in sorted(folder.glob(f"*-{label}.json")):
        m = re.match(r"(\d{8}-\d{6})-", path.name)
        if not m:
            continue
        try:
            when = datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
            out.append((when, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    return out


def bench_task_ids(only: Sequence[str], skip: Sequence[str] = ()) -> List[str]:
    import fnmatch
    spec = _read_json(str(ROOT / "scripts" / "bench" / "tasks.json"))
    ids = [str(t.get("id")) for t in spec.get("tasks") or []]
    return [i for i in ids if any(fnmatch.fnmatch(i, g) for g in only) and not any(fnmatch.fnmatch(i, g) for g in skip)]


def undeployed() -> bool:
    """10bm: does the service run other code than this checkout, whose tests the bench reads? Then a test of work not deployed yet fails
    whatever the settings are. Could not tell = False: the night goes on as before."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("which_build", ROOT / "scripts" / "which-build.py")
        which = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(which)
        live, disk = which.running_fingerprint(os.getenv("OPENFIST_URL", "http://127.0.0.1:8080")), which.repo_fingerprint()
        return any((live.get(k) or {}).get("sha256") not in (None, "", disk[k]["sha256"]) for k in ("source", "modules"))
    except Exception:  # noqa: BLE001 -- a check that cannot run never stops the night
        return False


def night_selection(now: Optional[datetime] = None, interactive: Optional[Callable[[], bool]] = None,
                    history: Optional[List[Tuple[datetime, Dict[str, Any]]]] = None) -> NightSelection:
    """The night's set (11gi): the hands-off classes plus the hard ones when the desktop takes input, minus the tasks
    retired for passing every recent night -- except on the week's first night (Monday, UTC), when everything runs."""
    global _SELECTION
    if _SELECTION is not None and now is None:
        return _SELECTION
    stamp = now is None                 # the real night: its answer is kept for the day, so a later step (the ship
    now = now or datetime.now(timezone.utc)   # gate, a separate process) judges the very same set
    saved = STATE_DIR / f"selection-{now:%Y%m%d}.json"
    if stamp and saved.is_file():
        d = _read_json(str(saved))
        _SELECTION = NightSelection(bool(d.get("hard")), d.get("retired_ids") or [], str(d.get("why") or ""), bool(d.get("full_week_night")))
        return _SELECTION
    hard = (interactive or _desktop_takes_input)()
    why = "" if hard else "the desktop session does not take input (locked or disconnected), so the hard classes wait"
    sel = NightSelection(hard, why=why)
    if now.weekday() == 0:
        sel.full_week_night = True
    else:
        pool = bench_task_ids(sel.only(), si.BENCH_SKIP_HANDS_OFF)
        sel.retired = si.retired_tasks(base_history() if history is None else history, now, pool)
    if stamp:
        _SELECTION = sel
        try:
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_text(json.dumps({**sel.summary(), "retired_ids": sel.retired}, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
    return sel


def heldout_file(now: Optional[datetime] = None, hard: Optional[bool] = None) -> Path:
    """This month's held-out tasks, generated by task_gen.py's code templates (never a model) and never tuned on.
    With the hard classes on (10bk NT1), its own file adds the desktop templates' variants."""
    import task_gen  # scripts/bench, a protected path
    now = now or datetime.now(timezone.utc)
    hard = night_selection().hard if hard is None else hard
    path = STATE_DIR / f"heldout{'-hard' if hard else ''}-{now.year:04d}{now.month:02d}.json"
    if not path.is_file():
        tasks = task_gen.generate(si.HELDOUT_COUNT, si.heldout_seed(now.year, now.month), si.HELDOUT_TEMPLATES)
        if hard:
            tasks += task_gen.generate(si.HELDOUT_HARD_COUNT, si.heldout_seed(now.year, now.month) + 50, si.HELDOUT_HARD_TEMPLATES)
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


def _beat_state() -> Dict[str, Any]:
    """10bd GW3: the last beat the host agent heard from the service's game check (the agent's state file, beside its
    jobs folder: the same place the agent writes it). {} when there is none."""
    jobs = os.getenv("OPENFIST_HOST_JOBS_DIR", "") or str(ROOT / "evaluation" / "detached")
    try:
        node = json.loads((Path(jobs).parent / "gpu-backstop.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return node if isinstance(node, dict) else {}


def host_game_check(call: Optional[Callable[[str, Dict[str, Any]], Any]] = None, state: Optional[Dict[str, Any]] = None,
                    now: Optional[float] = None) -> str:
    """10bd GW3: busy_guard's game check, from this machine: the card lent (the last beat, while fresh), a program he
    named running, or one of his programs using the card. '' = clear; busy_guard.unknown(...) = could not tell."""
    lent, names, pct = busy_guard.beat_view(_beat_state() if state is None else state, time.time() if now is None else now)
    return busy_guard.game_check(call or _host_call, lent, names, pct)


def wait_for_quiet(log: Callable[[str], None], give_up_s: Optional[float] = None,
                   listing: Callable[[], Any] = lambda: _host_call("job_list", {"running_only": True, "limit": 200}),
                   sleep: Callable[[float], None] = time.sleep, game: Optional[Callable[[], str]] = None) -> None:
    """11fz NG1: never restart the service while a host job that is not the night's own runs (his other sessions' ship
    and capture jobs, the `$t = 0` chains waiting on them). Before a trial: give up after `give_up_s` (Yielded, nothing
    changed). Before putting the committed settings back: wait as long as it takes for known work; when the host
    cannot be asked at all, the committed settings go back anyway (unknown blocks a trial, never a restore).
    10bd GW3: before a trial his games count as other work (a restore is quick, and the courtesy keeps the model off
    the card while he plays, so it never waits on a game)."""
    waited, said = 0.0, ""
    while True:
        node = listing()
        if node is None and give_up_s is None:
            log("could not list the host's jobs; putting the committed settings back anyway")
            return
        why = "the host could not list its jobs" if node is None else busy_guard.why_busy(node)
        if not why and give_up_s is not None:
            why = (game or host_game_check)()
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

    def back(self, own_input: bool = False) -> bool:
        """`own_input`: the bench is driving the desktop itself (10bk NT1's hard classes), so input is no sign of him and
        only `playing` counts here; the bench's own --away-only rule (input newer than its last act) decides between
        tasks. The first hard night (12-21) stopped itself after two minutes on its own typing."""
        level = str((self.ask() or {}).get("level") or "")
        if level == "playing":
            self.why = "the owner started playing"
            return True
        if own_input:
            self.present_streak = 0
            return False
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


def sweep_leftovers(log: Callable[[str], None]) -> List[str]:
    """10bk NT2: OpenFist disposes what a test left (a window, a Notepad tab), by the bench's own marks, never his."""
    import leftovers  # scripts/bench, a protected path: run, never edited
    done = leftovers.sweep()
    if done:
        log(f"swept what an earlier test left: {', '.join(done)[:300]}")
    return done


def housekeeping_step(log: Callable[[str], None], dry_run: bool = False, files_only: bool = False) -> Dict[str, Any]:
    """10bl HK1/HK2: OpenFist cleans up after itself (housekeeping.py holds the rules). Models and Docker wait for other
    host jobs and his games. Never raises: a night is never lost to its cleaning."""
    if os.environ.get("PYTEST_CURRENT_TEST"):      # as training_step: no test ever cleans the real folders or Docker
        return {"command": "housekeeping", "state": "skipped", "why": "tests never clean", "summary": ""}
    try:
        import housekeeping  # beside this file, a protected path
        sys.path.insert(0, str(ROOT / "scripts"))   # engines.py, for the drive behind Docker's disk
        node = _host_call("job_list", {"running_only": True, "limit": 200})
        jobs = [j for j in node["jobs"] if isinstance(j, dict)] if isinstance(node, dict) and isinstance(node.get("jobs"), list) else None
        wait = "" if files_only or dry_run or jobs is None else busy_guard.why_busy(node) or host_game_check()
        out = housekeeping.housekeep(ROOT, STATE_DIR, quiet_run, jobs, wait, setting=lambda k: _dotenv_value(k) or os.getenv(k, ""),
                                     files_only=files_only, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        out = {"command": "housekeeping", "state": "failed", "why": f"{type(exc).__name__}: {exc}"[:300], "summary": ""}
    log("housekeeping: " + str(out.get("summary") or out.get("why") or out.get("waits") or "nothing to clean"))
    return out


def cmd_housekeep(args: argparse.Namespace) -> int:
    out = housekeeping_step(lambda msg: print(f"[{_now()}] {msg}", flush=True), dry_run=bool(args.dry_run), files_only=bool(args.files))
    print(json.dumps(out, indent=1), flush=True)
    return 1 if out.get("state") == "failed" else 0


_QUIET: Dict[str, Optional[float]] = {"since": None}    # when this process's last hard bench stopped acting on the desktop


def run_bench(label: str, repeats: int, tasks: Optional[Path], watch: Optional[PresenceWatch], log: Callable[[str], None],
              poll_s: float = 60.0) -> Dict[str, Any]:
    """One bench run on the host (the bench is a protected path: it is run, never edited). Returns the results report."""
    cmd = [sys.executable, str(ROOT / "scripts" / "bench" / "run_bench.py"), "--repeats", str(repeats), "--agent-timeout", "180",
           "--label", label]
    sel = night_selection()
    if tasks is None:
        cmd += ["--only", *sel.only(), "--skip", *sel.skip()]
    else:
        cmd += ["--tasks", str(tasks)]
    if sel.hard:
        cmd += ["--away-only"]          # 10bk NT1: the hard classes drive his desktop, so never while he is at it
        if _QUIET["since"]:             # the bench before this one typed and clicked: that input is not him
            cmd += ["--quiet-since", f"{_QUIET['since']:.1f}"]
    proc = quiet_popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    lines: List[str] = []
    reader = threading.Thread(target=lambda: lines.extend(proc.stdout), daemon=True)
    reader.start()
    last = time.time()
    while proc.poll() is None:
        time.sleep(1.0)
        if watch is not None and time.time() - last >= poll_s:
            last = time.time()
            if watch.back(own_input=sel.hard):   # 10bk NT1: its own typing is not him coming back
                proc.terminate()
                try:
                    proc.wait(timeout=20)
                except Exception:  # noqa: BLE001
                    proc.kill()
                sweep_leftovers(log)    # 10bk NT2: a cut-off task never reached its teardown; its windows go now
                raise Yielded(watch.why)
    reader.join(timeout=10)
    text = "".join(lines)
    m = re.search(r"^Saved\s+(.+\.json)\s*$", text, re.M)
    away = re.search(r"^(?:Not started|Stopped before \S+(?: #\d+)?): (.+?)(?: \(--away-only\)\.|\. The results so far are kept\.)\s*$", text, re.M)
    if away:                            # 10bk NT1: he came back; a partial bench is never judged
        raise Yielded(away.group(1).strip())
    if not m:
        tail = text.strip().splitlines()[-3:]
        raise RuntimeError(f"the bench ({label}) wrote no results: " + " | ".join(tail)[:300])
    log(f"bench {label}: saved {m.group(1).strip()}")
    report = json.loads(Path(m.group(1).strip()).read_text(encoding="utf-8"))
    if sel.hard and report.get("quiet_at"):
        _QUIET["since"] = float(report["quiet_at"])
    report["_saved"] = m.group(1).strip()      # 11fr SI4: the ship gate reuses the same night's baseline from this file
    return report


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


SERVICE = "openfist"   # the compose service the bench talks to; restart() recreates it, and waits for its /health


def restart_command(candidate: bool, service: str = SERVICE) -> List[str]:
    """nightly.ps1's restart, the one way: compose reads .env (and, for a trial, .env.selfimprove after it)."""
    files = ["--env-file", ".env"] + (["--env-file", DEFAULT_ENV.name] if candidate else [])
    return ["docker", "compose", "-f", "docker-compose.yml", *files, "up", "-d", "--no-deps", "--force-recreate", service]


HEALTH_FORMAT = "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}"


def _container_healthy(service: str, timeout_s: float = 180.0) -> bool:
    """A compose service other than the service itself is ready when docker says so: its own healthcheck's `healthy`,
    or `running` for one without a healthcheck (PU3 part 2c: the runner)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        ids = quiet_run(["docker", "compose", "-f", "docker-compose.yml", "ps", "-q", service], cwd=str(ROOT),
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        cid = (str(getattr(ids, "stdout", "") or "").strip().splitlines() or [""])[0]
        if cid:
            st = quiet_run(["docker", "inspect", "--format", HEALTH_FORMAT, cid], cwd=str(ROOT), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60)
            if str(getattr(st, "stdout", "") or "").strip() in ("healthy", "running"):
                return True
        time.sleep(5)
    return False


def recreate(service: str, log: Callable[[str], None]) -> None:
    """Another compose service (the runner) recreated on its new image; done when docker says it is healthy."""
    res = quiet_run(restart_command(False, service), cwd=str(ROOT), capture_output=True, text=True, timeout=600)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose up {service} failed ({res.returncode}): {(res.stderr or res.stdout or '').strip()[-300:]}")
    if not _container_healthy(service):
        raise RuntimeError(f"{service} was not healthy within 3 minutes of its restart")
    log(f"restarted {service}")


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


def _write_state(state: Dict[str, Any], name: str = "night.json") -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / name).write_text(json.dumps(state, indent=2), encoding="utf-8")


def _finish(state: Dict[str, Any], name: str = "night.json") -> int:
    state["finished"] = _now()
    _write_state(state, name)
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


# --------------------------------------------------------------------------- 11fr SI5: the newer-model bench night
def _ollama_url() -> str:
    url = (_dotenv_value("OPENFIST_OLLAMA_URL") or os.getenv("OPENFIST_OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
    return url.replace("host.docker.internal", "127.0.0.1").replace("//llm:", "//127.0.0.1:")   # this runs on the host


def _ollama(path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 15.0) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(_ollama_url() + path, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def installed_models() -> Optional[Dict[str, int]]:
    """{model: size} from the model runtime, or None when it cannot be asked (then nothing is tried)."""
    try:
        return model_trial.installed_from_tags(_ollama("/api/tags"))
    except Exception:  # noqa: BLE001
        return None


def model_plan(ledger: si.Ledger, settings: Dict[str, Any]) -> Dict[str, Any]:
    """What tonight does about the main model (model_trial.plan). The runtime is asked only when the catalog has a
    newer model at all, so a night with nothing newer makes no extra call."""
    main = str(settings.get(model_trial.KNOB) or "")
    if not model_trial.enabled(_dotenv_value("OPENFIST_MODEL_TRIALS") or os.getenv("OPENFIST_MODEL_TRIALS")):
        return {"main": model_trial.norm(main), "try": None, "waiting": [], "candidates": [],
                "why": "model trials are off (OPENFIST_MODEL_TRIALS=false)"}
    by_hand = [k for k in ("OPENFIST_AGENT_PLANNING_MODEL", "OPENFIST_AGENT_FINAL_MODEL") if _dotenv_value(k).strip()]
    if by_hand:   # those calls would stay on his model: a trial would measure a mix, so the main model is not tried
        return {"main": model_trial.norm(main), "try": None, "waiting": [], "candidates": [],
                "why": f"{' and '.join(by_hand)} set by hand, so a main-model night would measure a mix; nothing is tried"}
    catalog = model_trial.read_catalog(_read(ROOT / "model-catalog.json"))
    disabled = (_dotenv_value("OPENFIST_MODELS_DISABLED") or "").split(",")
    tried = model_trial.tried(ledger.entries)
    first = model_trial.plan(catalog, main, {}, disabled=disabled, tried_models=tried)
    if not first["candidates"]:
        return first
    return model_trial.plan(catalog, main, installed_models(), disabled=disabled, tried_models=tried)


def swap_loaded(unload: str, load: str, log: Callable[[str], None]) -> None:
    """Before a model night's bench: the old main out of the card, the candidate in, so its load time and a crowded card
    are not what the bench measures. Best effort: Ollama loads on the first call anyway."""
    for model, keep in ((unload, 0), (load, "30m")):
        if not model:
            continue
        try:
            _ollama("/api/generate", {"model": model, "keep_alive": keep}, timeout=600)
            log(("unloaded " if keep == 0 else "loaded ") + model)
        except Exception as exc:  # noqa: BLE001
            log(f"could not {'unload' if keep == 0 else 'load'} {model}: {str(exc)[:120]}")


def cmd_models(args: argparse.Namespace) -> int:
    """11fr SI5: what the next night would do about the main model. Reads only (the catalog, the runtime's list, the ledger)."""
    ledger = si.Ledger.load(Path(args.ledger))
    plan = model_plan(ledger, live_settings(_read(ROOT / ".env"), _read(ROOT / "docker-compose.yml")))
    print(json.dumps(plan, indent=1))
    return 0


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
            line, extra = undo_newest(ledger, args.rollback_reason, log, dry_run=bool(args.dry_run))   # settings or code (SI4)
            if line is None:
                state.update(state="nothing_to_undo", summary="nothing kept to roll back")
                return _finish(state)
            state.update(extra)
            state.update(state="rolled_back", cycle=line["cycle"], summary=f"rolled back cycle {line['undoes']}: {args.rollback_reason}"[:300])
            return _finish(state)
        watch = None if args.no_yield else PresenceWatch()
        sweep_leftovers(log)                                     # 10bk NT2: the night starts on a clean desktop
        state["housekeeping"] = housekeeping_step(log, dry_run=bool(args.dry_run))   # 10bl HK1/HK2: and on clean folders
        state["selection"] = night_selection().summary()        # 10bk NT1: what the night ran, and why
        held = heldout_file()
        state["phase"] = "baseline"
        _write_state(state)
        base_fixed = run_bench("si-base", args.repeats, None, watch, log)
        base_held = run_bench("si-heldout", args.repeats, held, watch, log)
        state["baseline"] = {"fixed": bench_summary(base_fixed), "heldout": bench_summary(base_held)}
        state["head"] = head()                                   # 11fr SI4: the ship gate reuses this baseline only at this commit
        state["baseline_files"] = {"fixed": base_fixed.get("_saved"), "heldout": base_held.get("_saved")}
        state["outcomes"] = bench_outcomes(base_fixed)   # 11fr SI5: the training supply; the held-out bench is the judge's
        import triage  # scripts/bench, a protected path
        findings = triage.triage(base_fixed).get("findings") or []
        state["undeployed"] = undeployed()
        if state["undeployed"]:                                  # 10bm: a failure of work that waits for its deploy says nothing about a setting
            findings = []
        settings = live_settings(_read(ROOT / ".env"), _read(ROOT / "docker-compose.yml"))
        tuned = si.propose(findings, settings, max_changes=args.max_changes, tried=ledger.recently_tried())   # 11fr SI3: a reverted guess waits; the next idea gets its turn
        state["unanswered"] = si.unanswered(findings, tuned)   # 11fr SI4: what no setting answers may become a change request
        model = model_plan(ledger, settings)                    # 11fr SI5: a newer model on this PC gets the night to itself
        state["model"] = model
        proposals = [model_trial.proposal(model)] if model.get("try") else tuned   # one variable a night: the model alone
        state["proposals"] = proposals
        b = state["baseline"]
        measured = (f"bench {b['fixed']['passed']}/{b['fixed']['total']}, held-out {b['heldout']['passed']}/{b['heldout']['total']}")
        sel = state["selection"]                                 # 10bk NT1: the night says what it tested
        measured += (" with the desktop and browser tasks" if sel["hard"] else " (hands-off only: desktop locked)")
        measured += f", {sel['retired']} retired" if sel["retired"] else ""
        measured += "; the service runs older code than the tests, so no failure was used" if state["undeployed"] else ""
        said = f"; model: {model['why']}" if args.dry_run and model.get("why") else ""
        if not proposals:
            state.update(state="nothing_to_try", summary=f"{measured}; nothing failed every repeat in a way a setting on the surface addresses{said}")
            return _finish(state)
        if args.dry_run:
            state.update(state="measured", summary=f"{measured}; dry run: would try " + ", ".join(f"{p['knob']} {p['from']}->{p['to']}" for p in proposals) + said)
            return _finish(state)
        candidate, refused = si.apply_proposals(settings, proposals)
        wait_for_quiet(log, give_up_s=QUIET_GIVE_UP_S)   # 11fz NG1: yields here, before anything changes, if other work runs
        DEFAULT_ENV.write_text(si.render_env({p["knob"]: candidate[p["knob"]] for p in proposals if p["knob"] in candidate}), encoding="utf-8")
        trial = True
        state["phase"] = "candidate"
        _write_state(state)
        restart(True, log)
        if model.get("try"):
            swap_loaded(model["main"], model["try"], log)
        cand_fixed = run_bench("si-cand", args.repeats, None, watch, log)
        cand_held = run_bench("si-cand-heldout", args.repeats, held, watch, log)
        state["candidate"] = {"fixed": bench_summary(cand_fixed), "heldout": bench_summary(cand_held)}
        state["outcomes"] = bench_outcomes(base_fixed, cand_fixed)   # a candidate's runs are judged by the same code
        judge = si.gate_model if model.get("try") else si.gate_cycle   # 11fr SI5: a model also answers for its time
        verdict = judge(base_fixed, cand_fixed, base_held, cand_held)
        if model.get("try"):   # 10bd GW4: a winner is kept by itself (auto, his choice) or waits for his OK (ask)
            verdict = model_trial.held_for_ok(verdict, model_trial.switch_mode(
                _dotenv_value(model_trial.SWITCH_KEY) or os.getenv(model_trial.SWITCH_KEY)))
        entry = ledger.record(proposals, verdict, settings, candidate, refused, label=f"night {_now()[:10]}")
        entry["kind"] = "settings"                    # the .env block keeps it and undoes it, a model as any setting
        entry["evidence"] = {"baseline": state["baseline"], "candidate": state["candidate"]}
        if model.get("try"):
            entry["model"] = {"from": model["main"], "to": model["try"], "seconds": verdict.get("seconds")}
        ledger.save()
        state["verdict"] = {k: verdict.get(k) for k in ("keep", "reason", "fixed", "regressions", "heldout", "seconds", "awaiting_ok")}
        state["cycle"] = entry["cycle"]
        state["kept_values"] = _commit_block(ledger, log)
        trial = False
        restart(False, log)                           # proves the kept state is what a plain restart gives
        if model.get("try") and not verdict["keep"]:
            swap_loaded(model["try"], "", log)        # the candidate out of the card; the main loads on its next call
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
    try:
        line, extra = undo_newest(ledger, args.reason or "the owner asked", log, dry_run=bool(args.dry_run))
    except Yielded as why:
        state.update(state="yielded", summary=f"stopped: {why}; nothing was undone")
        return _finish(state)
    except Exception as exc:  # noqa: BLE001
        state.update(state="failed", summary=f"{type(exc).__name__}: {exc}"[:400])
        return _finish(state)
    if line is None:
        state.update(state="nothing_to_undo", summary="nothing the loop kept is still in effect")
        return _finish(state)
    state.update(extra)
    if args.dry_run:
        state.update(state="undone", cycle=line["cycle"], summary=f"dry run: would undo cycle {line['undoes']}")
        return _finish(state)
    state.update(state="undone", cycle=line["cycle"], summary=f"undid cycle {line['undoes']} ({args.reason or 'the owner asked'})")
    return _finish(state)


# --------------------------------------------------------------------------- 11fr SI4: the ship gate for a self change
BRANCH_RE = self_change.SHIP_BRANCH_RE      # only a Claude Code lane branch is ever merged by the loop
SHIP_STATE = "ship.json"                    # its own state file: night.json keeps the night's baseline for reuse
BASELINE_MAX_AGE_H = 12.0
PUSH_TIMEOUT_S = 1800                       # the pre-push hook runs the full suite


def git(*args: str, timeout: int = 120) -> Any:
    """One git command in this repo, windowless (11r). Never raises for a non-zero exit: the caller reads returncode."""
    return quiet_run(["git", "-c", "core.quotepath=off", *args], cwd=str(ROOT), capture_output=True, text=True,
                     encoding="utf-8", errors="replace", timeout=timeout)


def _git_out(res: Any) -> str:
    return str(getattr(res, "stdout", "") or "").strip()


def _git_tail(res: Any, n: int = 300) -> str:
    return (str(getattr(res, "stderr", "") or "") + " " + str(getattr(res, "stdout", "") or "")).strip()[-n:]


def head() -> str:
    """The commit checked out now; '' when git cannot say (not a repo, git missing)."""
    try:
        res = git("rev-parse", "HEAD", timeout=30)
    except Exception:  # noqa: BLE001
        return ""
    return _git_out(res) if getattr(res, "returncode", 1) == 0 else ""


def branch_changes(base: str, branch: str) -> List[Tuple[str, str]]:
    """(status, path) for what the branch changed since it left `base`'s line; a rename reads as a delete and an add."""
    res = git("diff", "--name-status", "--no-renames", f"{base}...{branch}")
    if res.returncode != 0:
        raise RuntimeError(f"git diff failed: {_git_tail(res)}")
    out: List[Tuple[str, str]] = []
    for line in _git_out(res).splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) >= 2 and parts[0]:
            out.append((parts[0], parts[-1]))
    return out


def dirty_files() -> List[str]:
    """Tracked files with uncommitted changes (untracked scratch files do not count, as for 11fz's busy repo)."""
    res = git("status", "--porcelain", "--untracked-files=no")
    if res.returncode != 0:
        return ["(git status failed)"]
    return [ln[3:].strip() for ln in _git_out(res).splitlines() if ln.strip()]


def rebuild(log: Callable[[str], None], services: Sequence[str] = (SERVICE,)) -> None:
    """A code change (or a moved image lock, PU3 part 2c) reaches a container only through a new image: build each named
    compose service's image, recreate the others (the runner) on theirs, then the plain restart of the service on the
    committed settings (restart() waits for other host jobs first, 11fz NG1)."""
    names = list(dict.fromkeys(str(s) for s in services if s)) or [SERVICE]
    wait_for_quiet(log, give_up_s=None)
    res = quiet_run(["docker", "compose", "-f", "docker-compose.yml", "build", *names], cwd=str(ROOT), capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=1800)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose build failed ({res.returncode}): {_git_tail(res)}")
    log("rebuilt the " + ", ".join(names) + (" images" if len(names) > 1 else " image"))
    for name in names:
        if name != SERVICE:
            recreate(name, log)
    if SERVICE in names:
        restart(False, log)


def _push_once() -> Tuple[bool, str]:
    res = git("push", timeout=PUSH_TIMEOUT_S)
    return res.returncode == 0, (str(getattr(res, "stdout", "") or "") + "\n" + str(getattr(res, "stderr", "") or "")).strip()


def recheck_red_push(text: str, log: Callable[[str], None]) -> List[str]:
    """10bc PU3 part 2 (PU2c's rule, for the pre-push hook): the tests a refused push names, run again alone on the
    Python the hook runs on (pyruntime's one pytest door). All pass = flaky: they are returned and the push is tried once
    more; anything else (none named, one red again, no answer) = [] and the refusal stands."""
    try:      # 10bg: a re-check that cannot even start (no pyruntime to import) is one that cannot run: the refusal stands
        rt = _pyruntime()
        tests = rt.failed_tests([ln.strip() for ln in text.splitlines()])
    except Exception:  # noqa: BLE001
        return []
    if not tests:
        return []
    try:
        again = rt._pytest(quiet_run, rt.own_python(), tests[:5], rt.RERUN_TIMEOUT_S)
    except Exception:  # noqa: BLE001 -- a re-check that cannot run blames nothing new: the refusal stands
        return []
    if getattr(again, "returncode", 1) != 0:
        return []
    log("the refused push's failed tests passed alone: " + ", ".join(tests[:5]))
    return tests[:5]


def push(log: Callable[[str], None]) -> Tuple[bool, str]:
    """git push; its pre-push hook is the full suite. The whole output is kept beside the state file. One door for every
    push the night makes (the ship gate, the package step, an undo): a refusal whose failed tests pass alone is flaky,
    and the push is tried once more; that second verdict stands (before 2026-12-11 one flaky test reverted the change)."""
    ok, text = _push_once()
    flaky: List[str] = []
    if not ok:
        flaky = recheck_red_push(text, log)
        if flaky:
            first = text
            ok, text = _push_once()
            text = "=== first push (refused; its failed tests passed alone: " + ", ".join(flaky) + ")\n" + first + \
                   "\n=== the push again\n" + text
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "ship-push.log").write_text(text + "\n", encoding="utf-8")
    except OSError:
        pass
    log("pushed" if ok else "the push was refused")
    tail = " | ".join(ln.strip() for ln in text.splitlines()[-3:] if ln.strip())
    return ok, (("flaky, pushed on the second try: " + ", ".join(flaky) + "; ") if ok and flaky else "") + tail[:300]


def _parse_iso(value: Any) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def night_baseline(base: str, now: Optional[datetime] = None) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """The same night's baseline reports (fixed, held-out), when that night measured this very commit, not long ago, and
    kept nothing (a kept setting or model runs now, and the baseline was measured before it). Anything else (another
    commit, an old night, a kept night, a missing file) is None: the gate measures a fresh baseline first."""
    try:
        night = json.loads((STATE_DIR / "night.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    files = night.get("baseline_files") or {}
    if not base or night.get("head") != base or not files.get("fixed") or not files.get("heldout"):
        return None
    if night.get("state") == "kept":      # PU3 part 2c: measured before the values it kept, which run now
        return None
    finished = _parse_iso(night.get("finished"))
    now = now or datetime.now(timezone.utc)
    if finished is None or (now - finished).total_seconds() > BASELINE_MAX_AGE_H * 3600:
        return None
    try:
        return _read_json(files["fixed"]), _read_json(files["heldout"])
    except (OSError, ValueError):
        return None


def roll_back_merge(base: str, rebuild_needed: bool, log: Callable[[str], None],
                    services: Optional[Sequence[str]] = None) -> str:
    """Red at any step: back to the recorded HEAD. `reset --keep` never throws away a file someone changed meanwhile;
    when it refuses, the merge (or the package commit) stays checked out and the owner is told (returned as the reason).
    `services`: the images to rebuild (the service's alone when not named)."""
    res = git("reset", "--keep", base)
    if res.returncode != 0:
        return f"could not put {base[:9]} back ({_git_tail(res, 200)}); the commit is still checked out"
    log(f"put {base[:9]} back")
    if rebuild_needed:
        if services is None:
            rebuild(log)
        else:
            rebuild(log, services)
    return ""


def cmd_ship_change(args: argparse.Namespace) -> int:
    def log(msg: str) -> None:
        print(f"[{_now()}] {msg}", flush=True)

    branch, request = str(args.branch or ""), int(args.request or 0)
    state: Dict[str, Any] = {"state": "running", "phase": "ship", "kind": "code", "request": request, "branch": branch,
                             "dry_run": bool(args.dry_run), "started": _now(), "base": "", "merge": "", "changes": [],
                             "checks": [], "ship_baseline": {}, "ship_candidate": {}, "verdict": {}, "cycle": None,
                             "pushed": False, "summary": ""}

    def check(name: str, ok: bool, said: str) -> bool:
        state["checks"].append({"check": name, "ok": bool(ok), "said": said})
        return bool(ok)

    def done(st: str, summary: str) -> int:
        state.update(state=st, summary=summary[:400])
        return _finish(state, SHIP_STATE)

    if not check("lane branch", bool(BRANCH_RE.match(branch)), f"branch {branch}" if BRANCH_RE.match(branch) else
                 "only a Claude Code lane branch (openfist/claude-<id>) is shipped by the loop"):
        return done("refused", state["checks"][-1]["said"])
    if not args.dry_run and not _acquire_lock():
        return done("waiting", "another self-improvement cycle is still running (evaluation/self-improve/cycle.lock)")
    ledger = si.Ledger.load(Path(args.ledger))
    merged = built = False
    base = ""
    try:
        if git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode != 0:
            check("branch exists", False, f"there is no branch {branch}")
            return done("refused", f"there is no branch {branch}")
        base = head()
        state["base"] = base
        on = _git_out(git("rev-parse", "--abbrev-ref", "HEAD"))
        if not check("on a branch", bool(base) and on not in ("", "HEAD"), f"on {on} at {base[:9]}" if base and on not in ("", "HEAD")
                     else "the repo is not on a branch (detached HEAD), so nothing is merged"):
            return done("refused", state["checks"][-1]["said"])
        changes = branch_changes(base, branch)
        state["changes"] = [f"{s} {p}" for s, p in changes][:40]
        why = self_change.diff_refusal(changes)
        if not check("where it writes", not why, why or f"{len(changes)} file(s), all where a self change may write, with a new test"):
            return done("refused", why)
        dirty = dirty_files()
        if not check("clean tree", not dirty, "no uncommitted changes" if not dirty else
                     f"uncommitted changes in {len(dirty)} file(s): " + ", ".join(dirty[:3])):
            return done("refused" if args.dry_run else "waiting", state["checks"][-1]["said"])
        listing = _host_call("job_list", {"running_only": True, "limit": 200})
        busy = "the host could not list its jobs" if listing is None else busy_guard.why_busy(listing)
        check("quiet host", not busy, busy or "no other host job is running")
        game = host_game_check()                                        # 10bd GW3: his games come first
        check("his games", not game, game or "no program of yours is using the graphics card")
        busy = busy or game
        reuse = night_baseline(base)
        check("baseline", True, "tonight's baseline measured this commit; it is reused" if reuse else
              "no baseline at this commit from tonight: the gate measures one first")
        if args.dry_run:
            plan = (f"would merge {branch} into {on} at {base[:9]} (--no-ff), rebuild and restart the service, bench the fixed "
                    f"and held-out sets, keep only if nothing that passed now fails and the push's pre-push suite is green; "
                    f"red = reset to {base[:9]} and rebuild")
            return done("dry_run", ("dry run: " + plan + (f"; it would wait first: {busy}" if busy else ""))[:400])
        if busy:
            wait_for_quiet(log, give_up_s=QUIET_GIVE_UP_S)
        watch = None if args.no_yield else PresenceWatch()
        held = heldout_file()
        if reuse is None:
            base_fixed = run_bench("si-ship-base", args.repeats, None, watch, log)
            base_held = run_bench("si-ship-base-heldout", args.repeats, held, watch, log)
        else:
            base_fixed, base_held = reuse
        state["ship_baseline"] = {"fixed": bench_summary(base_fixed), "heldout": bench_summary(base_held)}
        wait_for_quiet(log, give_up_s=QUIET_GIVE_UP_S)       # 11fz NG1: yields here, before anything changes
        if dirty_files() or head() != base:
            return done("waiting", "the repo changed while the baseline ran; the change waits for another night")
        state["phase"] = "merge"
        _write_state(state, SHIP_STATE)
        res = git("merge", "--no-ff", "--no-edit", "-m", f"Self change {request}: merge {branch} (SI4 ship gate)", branch)
        if res.returncode != 0:
            git("merge", "--abort")
            return done("refused", f"the branch does not merge cleanly onto {base[:9]}: {_git_tail(res, 200)}")
        merged = True
        state["merge"] = head()
        log(f"merged {branch} as {state['merge'][:9]}")
        built = True                                          # a half-built image is rebuilt from the recorded HEAD too
        rebuild(log)
        state["phase"] = "bench"
        _write_state(state, SHIP_STATE)
        cand_fixed = run_bench("si-ship", args.repeats, None, watch, log)
        cand_held = run_bench("si-ship-heldout", args.repeats, held, watch, log)
        state["ship_candidate"] = {"fixed": bench_summary(cand_fixed), "heldout": bench_summary(cand_held)}
        verdict = si.gate_cycle(base_fixed, cand_fixed, base_held, cand_held)
        if verdict["keep"]:
            state["phase"] = "push"
            ok, tail = push(log)
            state["pushed"] = ok
            if not ok:
                verdict = dict(verdict, keep=False, reason=f"reverted: the bench was green but the pre-push suite was red ({tail})"[:300])
        entry = ledger.record([], verdict, {}, {}, [], label=f"code {_now()[:10]} request {request}")
        entry["kind"] = "code"
        entry["code"] = {"request": request, "branch": branch, "base": base, "merge": state["merge"], "pushed": state["pushed"]}
        entry["evidence"] = {"baseline": state["ship_baseline"], "candidate": state["ship_candidate"]}
        ledger.save()
        state["cycle"] = entry["cycle"]
        state["verdict"] = {k: verdict.get(k) for k in ("keep", "reason", "fixed", "regressions", "heldout")}
        if verdict["keep"]:
            return done("kept", f"request {request}: shipped {state['merge'][:9]} ({branch}): {verdict['reason']}")
        merged = False
        stuck = roll_back_merge(base, built, log)
        if stuck:
            state["restore_error"] = stuck
        return done("reverted", f"request {request}: {verdict['reason']}" + (f"; {stuck}" if stuck else ""))
    except Yielded as why:
        if merged:
            try:
                stuck = roll_back_merge(base, built, log)
                if stuck:
                    state["restore_error"] = stuck
            except Exception as exc:  # noqa: BLE001
                state["restore_error"] = str(exc)[:200]
        return done("yielded", f"stopped: {why}; " + ("the recorded HEAD is back" if merged else "nothing was changed"))
    except Exception as exc:  # noqa: BLE001 -- the gate must end with a result line and the recorded HEAD
        if merged:
            try:
                stuck = roll_back_merge(base, built, log)
                if stuck:
                    state["restore_error"] = stuck
            except Exception as exc2:  # noqa: BLE001
                state["restore_error"] = str(exc2)[:200]
        return done("failed", f"{type(exc).__name__}: {exc}")
    finally:
        if not args.dry_run:
            _release_lock()


def _entry(ledger: si.Ledger, cycle: Any) -> Dict[str, Any]:
    return next((e for e in ledger.entries if e.get("cycle") == cycle), {})


def revert_code(entry: Dict[str, Any], log: Callable[[str], None]) -> str:
    """Undo a kept code entry: `git revert -m 1` of its merge, pushed (the pre-push suite again)."""
    return revert_commit(str((entry.get("code") or {}).get("merge") or ""), log, merge=True)


def revert_commit(commit: str, log: Callable[[str], None], merge: bool = False) -> str:
    """One way a kept commit is taken back (a code change's merge, a package update's commit): `git revert` of it, pushed
    (the pre-push suite again). Raises with the repo as it was when anything refuses: a dirty tree, a revert that
    conflicts, or a red push."""
    if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
        raise RuntimeError("the ledger entry names no " + ("merge commit" if merge else "commit"))
    dirty = dirty_files()
    if dirty:
        raise RuntimeError(f"the working folder has uncommitted changes ({', '.join(dirty[:3])}); nothing was undone")
    wait_for_quiet(log, give_up_s=QUIET_GIVE_UP_S)
    res = git("revert", "--no-edit", *(("-m", "1") if merge else ()), commit)
    if res.returncode != 0:
        git("revert", "--abort")
        raise RuntimeError(f"git revert of {commit[:9]} did not apply cleanly ({_git_tail(res, 200)}); nothing was undone")
    revert = head()
    ok, tail = push(log)
    if not ok:
        git("reset", "--keep", "HEAD~1")
        raise RuntimeError(f"the pre-push suite was red on the revert ({tail}); nothing was undone")
    log(f"reverted {commit[:9]} as {revert[:9]}")
    return revert


def undo_newest(ledger: si.Ledger, reason: str, log: Callable[[str], None], dry_run: bool = False
                ) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """The one undo, for "undo the last self change" and a rollback night alike: the newest live kept entry. Settings come
    out of the .env block; a code entry (SI4) is reverted in git and the image rebuilt. The ledger is saved only once the
    change is really gone, so a refused revert leaves the entry live."""
    line = ledger.undo_last(reason)
    if line is None:
        return None, {}
    entry = _entry(ledger, line.get("undoes"))
    extra: Dict[str, Any] = {"kind": str(entry.get("kind") or "settings")}
    if extra["kind"] == "code":
        extra["request"] = (entry.get("code") or {}).get("request")
    if dry_run:
        return line, extra
    if extra["kind"] == "code":
        extra["revert"] = revert_code(entry, log)
        ledger.save()
        rebuild(log)
    elif extra["kind"] == "packages":     # 10bc PU3 part 2: the lock back in git, the environment before it active again
        pk = entry.get("packages") or {}
        extra["revert"] = revert_commit(str(pk.get("commit") or ""), log)
        ledger.save()
        if pk.get("env"):                 # PU3 part 2c third step: an image-only update never moved the host environment
            back = _pylocks().env_back(str(pk.get("previous") or ""))
            extra["env"] = back.get("env") or back.get("why")
        else:
            extra["env"] = "unchanged (an image-only update)"
        log(f"the host environment: {extra['env']}")
        services = image_services(pk.get("images"))   # PU3 part 2c: the images the night rebuilt go back with their locks
        if services:
            rebuild(log, services)
            extra["rebuilt"] = services
    else:
        ledger.save()
        extra["kept_values"] = _commit_block(ledger, log)
        restart(False, log)
    return line, extra


def cmd_playing(args: argparse.Namespace) -> int:
    """10bd GW3: the check the scheduled queue runs at its guard (and anything else on the host that is about to build,
    run the whole suite, rebuild, restart or push). Exit 0 = no program of his has the card, 1 = one has it, or the card
    is lent (a game a host job runs, a capture, counts too: that job makes the night wait anyway), 2 = it could not
    tell. Reads only."""
    why = host_game_check()
    if not why:
        print("clear: no program of yours is using the graphics card")
        return 0
    print(("unknown: " if busy_guard.unknown(why) else "in use: ") + why)
    return 2 if busy_guard.unknown(why) else 1


# --------------------------------------------------------------------------- 10bc PU2: OpenFist's own Python, by itself
PY_STATE = "python.json"


def _pyruntime() -> Any:
    """scripts/pyruntime.py, a protected path (nothing the night or SI4 builds can change which Python judges it)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # this checkout's scripts/, wherever a caller moved the root
    import pyruntime  # noqa: WPS433
    return pyruntime


def cmd_python(args: argparse.Namespace) -> int:
    """The night's Python step: pyruntime.update -- the newest patch beside the running one, the pre-push suite on it,
    switched to only on green -- behind the night's guards: his games and other sessions' jobs (it waits as a trial waits,
    then yields with nothing changed), and uncommitted tracked files (a suite on a tree mid-edit says nothing about the
    interpreter). A dry run only reads."""
    def log(msg: str) -> None:
        print(f"[{_now()}] {msg}", flush=True)

    state: Dict[str, Any] = {"state": "running", "phase": "python", "started": _now(), "dry_run": bool(args.dry_run), "summary": ""}
    try:
        if not args.dry_run:
            why = host_game_check()
            if why:
                raise Yielded(why)
            wait_for_quiet(log, give_up_s=QUIET_GIVE_UP_S)
            dirty = dirty_files()
            if dirty:
                raise Yielded("tracked files have uncommitted changes (" + ", ".join(dirty[:3]) + ")")
        out = _pyruntime().update(dry_run=bool(args.dry_run))
    except Yielded as why:
        state.update(state="yielded", summary=f"stopped: {why}; OpenFist's Python is where it was"[:400])
        return _finish(state, PY_STATE)
    except Exception as exc:  # noqa: BLE001 -- the step must end with a result line
        state.update(state="failed", summary=f"{type(exc).__name__}: {exc}"[:400])
        return _finish(state, PY_STATE)
    log(str(out.get("summary") or out.get("state")))
    egress = out.pop("egress", None) or []   # PU2b: the run's egress lines, at the top where the service looks for them
    state.update(state=str(out.get("state") or "failed"), summary=str(out.get("summary") or "")[:400], python=out, egress=egress)
    if str(out.get("state")) in PACKAGES_AFTER and packages_enabled():   # PU3 part 2: one change a night
        try:
            pk = packages_step(log, bool(args.dry_run), str(args.ledger), repeats=int(args.repeats),
                               yield_to_owner=not args.no_yield)
        except Exception as exc:  # noqa: BLE001 -- the interpreter step's result stands
            pk = {"command": "packages", "state": "failed", "summary": f"{type(exc).__name__}: {exc}"[:400]}
        log("packages: " + str(pk.get("summary") or pk.get("state")))
        egress += pk.pop("egress", None) or []
        state["packages"] = pk
    native = native_step(log, bool(args.dry_run))   # PU5 part 3: the launcher's native venvs follow OpenFist's Python
    egress += native.pop("egress", None) or []
    state["native"] = native
    state["training"] = training_step(log, bool(args.dry_run), yield_to_owner=not args.no_yield)   # 10bh LU6 (b), last: nothing waits for it
    return _finish(state, PY_STATE)


def training_step(log: Callable[[str], None], dry_run: bool, yield_to_owner: bool = True) -> Dict[str, Any]:
    """10bh LU6 (b): the training rounds on what the code has decided (train_night.py holds their guards). What they leave
    is used by nothing until LU6 (c)'s gate."""
    if os.environ.get("PYTEST_CURRENT_TEST"):      # 12-23: a fixture did this, and missed a test that imported this file itself; children inherit it
        return {"command": "training", "state": "skipped", "summary": "tests never train"}
    try:
        import train_night  # beside this file, a protected path
        out = train_night.night_step(sys.modules[__name__], log, dry_run=dry_run, yield_to_owner=yield_to_owner)
    except Exception as exc:  # noqa: BLE001 -- the steps before it stand
        out = {"command": "training", "state": "failed", "summary": f"{type(exc).__name__}: {exc}"[:400]}
    log("training: " + str(out.get("summary") or out.get("state")))
    return out


# --------------------------------------------------------------------------- 10bc PU5 part 3: the launcher's native venvs
def _pyvenvs() -> Any:
    """scripts/pyvenvs.py, a protected path (what moves the native venvs is out of the night's and SI4's reach)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import pyvenvs  # noqa: WPS433
    return pyvenvs


def native_step(log: Callable[[str], None], dry_run: bool) -> Dict[str, Any]:
    """The native venvs (.venv-service, .venv-runner: start-stack's fallback when Docker is down) follow OpenFist's own
    Python: one made from the PC's Python, or on another minor, is made again on the active environment's interpreter
    from the host lock, the one before kept a week (scripts/pyvenvs.py). Nothing in the tree moves, so it is not the
    night's one change; a venv a program runs from waits. Its egress lines join the step's."""
    try:
        out = _pyvenvs().night_step(dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001 -- the interpreter's and the packages' results stand
        out = {"command": "native", "state": "failed", "summary": f"{type(exc).__name__}: {exc}"[:400]}
    if out.get("state") not in ("current", "skipped"):
        log("native venvs: " + str(out.get("summary") or out.get("state")))
    return out


# --------------------------------------------------------------------------- 10bc PU3 part 2: the host's packages
PACKAGES_AFTER = ("current", "waiting", "dry_run")   # the interpreter did not move tonight (or a dry run): packages may
PACKAGE_KEY = "OPENFIST_PACKAGE_UPDATE"


def packages_enabled() -> bool:
    """On by default (11ga: autonomous by default); OPENFIST_PACKAGE_UPDATE=false keeps the packages where they are."""
    value = _dotenv_value(PACKAGE_KEY) or os.getenv(PACKAGE_KEY) or "true"
    return value.strip().lower() not in ("0", "off", "false", "no")


def _pylocks() -> Any:
    """scripts/pylocks.py, a protected path (what moves a dependency is out of the night's and SI4's reach)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import pylocks  # noqa: WPS433
    return pylocks


def _message(changed: List[str], env: str, suite: str, images: Optional[List[Dict[str, Any]]] = None,
             kind: str = "") -> Tuple[str, str]:
    if kind == "base":                     # 10bc PU4: the images' base Python, no host environment
        moves = sorted({f"{i['from']} -> {i['to']}" for i in images or [] if i.get("from") and i.get("to")})
        title = f"Package update (10bc PU4, the night's package step): the images' base Python moved ({'; '.join(moves)})"
        body = ("The host lock and the images' own pins were current. Pushed only after the images rebuilt from these "
                "Dockerfiles (and, for a new minor, their locks compiled for it against the host lock, so every pin they "
                "share stays the host's) passed the bench (nothing that passed before fails):\n\n" + "\n".join(changed[:60]) +
                ("\n..." if len(changed) > 60 else "") +
                "\n\nUndo: \"undo the last self change\" reverts this commit and rebuilds the images.")
        return title, body
    if not env:                            # PU3 part 2c third step: the pins only an image has, no host environment
        title = f"Package update (10bc PU3, the night's package step): {len(changed)} image-only package(s) moved"
        body = ("The host lock was current; these pins are the images' own (the ones they share with the host lock stay "
                "the host's, what the suite proves). Pushed only after the images rebuilt from these locks passed the "
                "bench (nothing that passed before fails):\n\n" + "\n".join(changed[:60]) +
                ("\n..." if len(changed) > 60 else "") +
                "\n\nUndo: \"undo the last self change\" reverts this commit and rebuilds the images.")
        return title, body
    title = f"Package update (10bc PU3, the night's package step): {len(changed)} host package(s) moved"
    follow = "".join(f"\n{i['file']}: " + ", ".join(i.get("changed") or []) for i in images or [])
    body = ("Proven before it was committed: the pre-push suite was green on " + env + " (" + str(suite or "") + "), built "
            "from this lock on the interpreter in use.\n\n" + "\n".join(changed[:60]) +
            ("\n..." if len(changed) > 60 else "") +
            ("\n\nThe image locks follow where they share a package (PU3 part 2c); pushed only after the images rebuilt from "
             "them passed the bench (nothing that passed before fails):" + follow if follow else "") +
            "\n\nUndo: \"undo the last self change\" reverts this commit and puts the environment before it back.")
    return title, body


def image_services(images: Optional[List[Dict[str, Any]]]) -> List[str]:
    """PU3 part 2c: the compose services built from the image locks named (pylocks.LOCKS' `compose`). An image lock that
    names none raises: a moved image is never kept without its bench."""
    pl, out = _pylocks(), []
    for i in images or []:
        name = str(i.get("name") or "")
        try:
            svc = str(pl.entry(name).get("compose") or "")
        except KeyError:
            svc = ""
        if not svc:
            raise RuntimeError(f"the image lock {name or '?'} names no compose service to rebuild and bench it in")
        out.append(svc)
    return list(dict.fromkeys(out))


def _benches(label: str, repeats: int, watch: Optional[PresenceWatch], log: Callable[[str], None]
             ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Both sets, the fixed one first (the ship gate's pair)."""
    return run_bench(label, repeats, None, watch, log), run_bench(label + "-heldout", repeats, heldout_file(), watch, log)


def prove_images(services: List[str], baseline: Tuple[Dict[str, Any], Dict[str, Any]], repeats: int,
                 watch: Optional[PresenceWatch], log: Callable[[str], None], proof: Dict[str, Any]) -> Dict[str, Any]:
    """PU3 part 2c: the images rebuilt from the committed image locks and benched against what ran before them, through
    the ship gate's path with the upkeep gate (si.gate_upkeep: nothing that passed may fail, no gain asked). A red verdict
    is benched once more and that run's verdict stands (PU2c's rule: a flaky task is not the packages'). `proof` is filled
    as it goes (`built` before the first build), so a caller cut short knows what to put back. Raises Yielded."""
    base_fixed, base_held = baseline
    proof["built"] = True                      # a half-built image is rebuilt from the recorded HEAD too
    rebuild(log, services)
    cand_fixed, cand_held = _benches("si-pkg", repeats, watch, log)
    proof["candidate"] = {"fixed": bench_summary(cand_fixed), "heldout": bench_summary(cand_held)}
    verdict = si.gate_upkeep(base_fixed, cand_fixed, base_held, cand_held)
    if not verdict["keep"]:
        log("the images' bench: " + str(verdict.get("reason")) + "; benched once more before the packages are blamed")
        proof["first"] = {k: verdict.get(k) for k in ("reason", "regressions", "heldout")}
        cand_fixed, cand_held = _benches("si-pkg-again", repeats, watch, log)
        proof["again"] = {"fixed": bench_summary(cand_fixed), "heldout": bench_summary(cand_held)}
        verdict = si.gate_upkeep(base_fixed, cand_fixed, base_held, cand_held)
    proof["verdict"] = {k: verdict.get(k) for k in ("keep", "reason", "regressions", "heldout")}
    return verdict


def packages_step(log: Callable[[str], None], dry_run: bool, ledger_path: str, repeats: int = 2,
                  yield_to_owner: bool = True) -> Dict[str, Any]:
    """The night's package step: pylocks.night_step proves a candidate; a proven one is committed (the host lock, and the
    image locks that follow it where they share a package: PU3 part 2c, so the suite's check of the shared pins holds),
    pushed through the pre-push suite and activated, with a `packages` ledger entry. When image locks moved, the images
    are proven first, in the ship gate's order (PU3 part 2c second step): a baseline on the images running, the commit,
    the images rebuilt from it, both sets benched, kept only when nothing that passed now fails, then the push. Anything
    that refuses puts the recorded HEAD, the locks and the images back and removes the candidate environment (never the
    active one); a bench the images lose marks the candidate red, like a red suite. PU3 part 2c third step: state
    `images` (the host lock current, pins only an image has moved) takes the same path with no host environment: the
    image locks committed alone, the images' bench the proof. 10bc PU4: state `base` (the images' base Python, on a
    night everything else is current) takes the same path: the Dockerfiles and, for a new minor, the image locks in one
    commit."""
    pl = _pylocks()
    py = pl.pyruntime
    out = pl.night_step(dry_run=dry_run)
    if out.get("state") not in ("proven", "images", "base"):
        return out
    host = out.get("state") == "proven"
    name, d, changed = str(out["env"]) if host else "", str(out["digest"]), list(out.get("changed") or [])
    lock_rel = pl.lock_path(pl.entry("host")).relative_to(ROOT).as_posix()

    def drop(st: str, why: str, **more: Any) -> Dict[str, Any]:
        if name:                           # an image-only candidate built no environment
            py.discard(py.ROOT, name, why, red=False)
        shutil.rmtree(str(py.ROOT / pl.CANDIDATE_DIR), ignore_errors=True)
        return {**out, **more, "state": st, "summary": why[:400]}
    images = [i for i in (out.get("images") or []) if i.get("file") and i.get("candidate")]
    try:
        services = image_services(images)
    except RuntimeError as exc:
        return drop("failed", f"{exc}; the packages are where they were")
    if not host and not services:          # never a commit nothing proves
        return drop("failed", "the image-only candidate names no image lock to prove; the packages are where they were")
    try:
        wait_for_quiet(log, give_up_s=QUIET_GIVE_UP_S)
    except Yielded as why:
        return drop("yielded", f"stopped before the commit: {why}; the packages are where they were")
    dirty, base = dirty_files(), head()
    if dirty or not base:
        return drop("waiting", "tracked files have uncommitted changes (" + ", ".join(dirty[:3]) + "); the packages wait"
                    if dirty else "git could not say which commit is checked out; the packages wait")
    if services and not _acquire_lock():
        return drop("waiting", "another self-improvement cycle is still running (evaluation/self-improve/cycle.lock); "
                               "the packages wait")
    try:
        return _commit_prove_push(out, name, d, changed, lock_rel, images, services, base, repeats, yield_to_owner,
                                  ledger_path, drop, log)
    finally:
        if services:
            _release_lock()


def _commit_prove_push(out: Dict[str, Any], name: str, d: str, changed: List[str], lock_rel: str,
                       images: List[Dict[str, Any]], services: List[str], base: str, repeats: int, yield_to_owner: bool,
                       ledger_path: str, drop: Callable[..., Dict[str, Any]], log: Callable[[str], None]) -> Dict[str, Any]:
    pl = _pylocks()
    py = pl.pyruntime
    watch = PresenceWatch() if services and yield_to_owner else None
    proof: Dict[str, Any] = {"services": services} if services else {}
    if services:                               # the baseline: what runs now, before anything changes
        try:
            reuse = night_baseline(base)
            proof["reused_baseline"] = reuse is not None
            baseline = reuse or _benches("si-pkg-base", repeats, watch, log)
            proof["baseline"] = {"fixed": bench_summary(baseline[0]), "heldout": bench_summary(baseline[1])}
            wait_for_quiet(log, give_up_s=QUIET_GIVE_UP_S)
        except Yielded as why:
            return drop("yielded", f"stopped before the commit: {why}; the packages are where they were", images_proof=proof)
        except Exception as exc:  # noqa: BLE001 -- a baseline that cannot be measured changes nothing
            return drop("failed", f"the images' baseline could not be measured ({type(exc).__name__}: {exc}); the packages "
                                  f"are where they were", images_proof=proof)
        if dirty_files() or head() != base:
            return drop("waiting", "the repo changed while the baseline ran; the packages wait", images_proof=proof)
    moves = (([(lock_rel, Path(str(out["lock"])))] if name else []) +    # image-only: the image locks alone
             [(str(i["file"]), Path(str(i["candidate"]))) for i in images])
    before = {rel: (ROOT / rel).read_bytes() for rel, _src in moves}
    for rel, src in moves:
        (ROOT / rel).write_bytes(src.read_bytes())
    kind = "host" if name else ("base" if out.get("kind") == "base" else "images")
    title, body = _message(changed, name, str(out.get("suite") or ""), images, kind)
    rels = [rel for rel, _src in moves]
    res = git("commit", "-q", "-m", title, "-m", body, "--", *rels)
    if res.returncode != 0:
        for rel, data in before.items():
            (ROOT / rel).write_bytes(data)
        return drop("failed", f"git commit of {', '.join(rels)} was refused ({_git_tail(res, 200)}); the packages are where "
                              f"they were")
    commit = head()
    log(f"committed {', '.join(rels)} as {commit[:9]}")

    def put_back() -> str:
        stuck = roll_back_merge(base, bool(proof.get("built")), log, services)
        return f"; {stuck}" if stuck else ""
    if services:
        try:
            verdict = prove_images(services, baseline, repeats, watch, log, proof)
        except Yielded as why:
            return drop("yielded", f"stopped while the images were proven: {why}; {base[:9]} is back{put_back()}",
                        images_proof=proof)
        except Exception as exc:  # noqa: BLE001 -- the step ends with the recorded HEAD and its images
            try:
                back = put_back()
            except Exception as exc2:  # noqa: BLE001
                back = f"; putting {base[:9]} back failed too ({exc2})"
            return drop("failed", f"the images' proof failed ({type(exc).__name__}: {exc}); {base[:9]} is back{back}",
                        images_proof=proof)
        if not verdict["keep"]:
            why = "the images' bench: " + str(verdict.get("reason") or "")
            back = put_back()
            lost = list(verdict.get("regressions") or []) + list((verdict.get("heldout") or {}).get("regressions") or [])
            pl.mark_red(py.ROOT, d, why, lost)
            return drop("red", f"{len(changed)} package(s) not used: {why}; {base[:9]} and its images are back{back}, "
                               f"tried again in {pl.RED_WAIT_DAYS} days", images_proof=proof)
    ok, tail = push(log)
    if not ok:
        back = put_back()
        pl.held_head(py.ROOT, d, base, tail)
        return drop("push_refused", f"the pre-push suite refused the push ({tail}); {base[:9]} is back, the packages wait "
                                    f"until the code changes{back}", **({"images_proof": proof} if proof else {}))
    act: Dict[str, Any] = py.activate(py.ROOT, name) if name else {}   # image-only: the host environment is untouched
    sync = py.release_sync(quiet_run, act.get("python")) if name else None
    shutil.rmtree(str(py.ROOT / pl.CANDIDATE_DIR), ignore_errors=True)
    ledger = si.Ledger.load(Path(ledger_path))
    what = (f"the images' base Python moved ({', '.join(changed[:4])}{', ...' if len(changed) > 4 else ''})"
            if kind == "base" else
            f"{len(changed)} image-only package(s) moved ({', '.join(changed[:4])}{', ...' if len(changed) > 4 else ''})")
    said = (f"{len(changed)} host package(s) moved; the suite was green on {name} ({out.get('suite')})" if name else
            ("the images' base Python moved; the host lock and the images' own pins were current" if kind == "base" else
             f"{len(changed)} image-only package(s) moved; the host lock was current"))
    verdict = {"keep": True, "reason": (said + (f"; the images: {proof['verdict']['reason']}"
                                                if proof.get("verdict") else ""))[:300]}
    entry = ledger.record([], verdict, {}, {}, [], label=f"packages {_now()[:10]}")
    entry["kind"] = "packages"
    entry["packages"] = {"commit": commit, "base": base, "lock": lock_rel if name else "", "env": name,
                         "previous": act.get("previous"), "digest": d, "changed": changed[:60], "pushed": True,
                         "kind": kind, "locks": [rel for rel, _src in moves],
                         "images": [{"name": i.get("name"), "changed": (i.get("changed") or [])[:20]} for i in images]}
    if proof:
        entry["packages"]["images_proof"] = {k: proof.get(k) for k in ("services", "reused_baseline", "verdict")}
        entry["evidence"] = {"baseline": proof.get("baseline"), "candidate": proof.get("again") or proof.get("candidate")}
    ledger.save()
    if not name:
        return {**out, "state": "updated", "commit": commit, "cycle": entry["cycle"], "images_proof": proof,
                "summary": (f"{what}: the {', '.join(services)} image(s) rebuilt and "
                            f"benched ({proof['verdict']['reason']}); committed {commit[:9]} and pushed; the host lock and "
                            f"environment unchanged; \"undo the last self change\" takes it back")[:400]}
    return {**out, "state": "updated", "commit": commit, "previous": act.get("previous"), "release_sync": sync,
            "cycle": entry["cycle"], **({"images_proof": proof} if proof else {}),
            "summary": (f"{len(changed)} host package(s) moved ({', '.join(changed[:4])}{', ...' if len(changed) > 4 else ''}): "
                        f"green on {name}" +
                        (f"; the {', '.join(services)} image(s) rebuilt with the locks that follow and benched "
                         f"({proof['verdict']['reason']})" if services else "") +
                        f"; committed {commit[:9]} and pushed; the night's scripts and the pre-push suite run on it now, "
                        f"the host agent from a quiet minute; \"undo the last self change\" takes it back")[:400]}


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

    sc = sub.add_parser("ship-change", help="11fr SI4: the ship gate for a green self-change branch (merge, rebuild, bench, keep or roll back)")
    sc.add_argument("--branch", required=True, help="the Claude Code lane branch, openfist/claude-<id>")
    sc.add_argument("--request", type=int, required=True, help="the change request it was built for")
    sc.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    sc.add_argument("--repeats", type=int, default=2)
    sc.add_argument("--dry-run", action="store_true", help="every check and the plan; no git write, no restart, no bench")
    sc.add_argument("--no-yield", action="store_true", help="do not stop when the owner comes back (asked for by the owner)")
    sc.set_defaults(func=cmd_ship_change)

    m = sub.add_parser("models", help="11fr SI5: what the next night would do about the main model (reads only)")
    m.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    m.set_defaults(func=cmd_models)

    pl = sub.add_parser("playing", help="10bd GW3: is a program of the owner's using the graphics card? exit 0 no, 1 yes, 2 unknown (reads only)")
    pl.set_defaults(func=cmd_playing)

    py = sub.add_parser("python", help="10bc PU2: the night's Python step (the newest patch, proven by the suite, switched to only on green)")
    py.add_argument("--dry-run", action="store_true", help="say what it would do; no guard waits, no download")
    py.add_argument("--ledger", default=str(DEFAULT_LEDGER), help="PU3 part 2: where a package update is recorded")
    py.add_argument("--repeats", type=int, default=2, help="PU3 part 2c: bench repeats when moved image locks are proven")
    py.add_argument("--no-yield", action="store_true", help="do not stop the images' bench when the owner comes back")
    py.set_defaults(func=cmd_python)

    hk = sub.add_parser("housekeep", help="10bl HK1/HK2: remove OpenFist's own old scratch, unused models, old Docker cache and images")
    hk.add_argument("--files", action="store_true", help="only the scratch files (what a queue run ends with)")
    hk.add_argument("--dry-run", action="store_true", help="say what would go; remove and record nothing")
    hk.set_defaults(func=cmd_housekeep)

    s = sub.add_parser("status", help="what the loop has changed so far, and why")
    s.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    s.add_argument("--limit", type=int, default=10)
    s.set_defaults(func=cmd_status)

    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
