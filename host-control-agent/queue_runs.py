"""queue_runs.py -- 10bf QR1 (REQUIREMENTS 11gd, PLAN 10bf): OpenFist runs the queue that builds it, on the owner's
Anthropic API key instead of his Claude plan.

The owner, 2026-12-15: "I want openfist to use the Claude API tokens ... instead of the Claude weekly desktop/code
tokens"; and, on the queue reading OpenFist's digests in place of raw logs: "Ok. Let's do it." Part 1, the host's half:

  queue_status {}                            the lock, this month's spend against its cap, the last runs, and why a
                                             start would wait now
  queue_start  {budget_usd, model, dry_run}  the guard, then headless Claude Code in the repo, as a job
  queue_result {id}                          running, or the outcome; its cost recorded once in the runs file

The run is `claude -p` in the repo itself, not a worktree and not `--bare`: the queue commits, pushes and deploys as the
scheduled queue did, and its Claude Code loads the repo's own hooks and MCP server (OpenFist's context manager: the
brief, digests, sections), so it reads digests, not raw logs (11fy's measure counts what that saves). The prompt is
the queue's own, a file in the repo (PROMPT). `--permission-mode bypassPermissions`: nothing prompts, as the scheduled
queue's runs never did; `--max-budget-usd` caps the run. The key reaches that process only, by name (`cloud_env:
"anthropic"`, as D3), never the script, a file or a log. `--output-format stream-json --verbose`: the first line says
which key paid (`apiKeySource`) and whether OpenFist's MCP server connected; the last says what it cost.

The guard: a start that would wait says why and starts nothing. In order: the queue's lock held by a fresh run (any
worker's, the claude.ai one's too); the quiet hours (the night's window); any host job running (his other sessions'
work, the night's steps); a Claude Code session open in the repo; his game, or the card lent; the cycle's spend
past its cap or its even pace (below). Unattended work
never reaches Claude (10au D3R); this tool is the one exception his words named, and the only door to it
(`tests/test_qr1_queue_runs.py` fails a second place that runs Claude Code with permissions bypassed).

10bf QR3 (the owner 2026-12-19, his API credit renews on the 25th: "Stay within $200"): the cap counts the credit's
cycle, not the calendar month (OPENFIST_QUEUE_CYCLE_DAY, 1 = the calendar month), and the service's own cloud spend
(its `cloud_spend` days, sent on the `queue_status` read it makes anyway) counts in the same cycle. A start without an
explicit budget (every scheduled one) is paced: by day N of the cycle it may bring the spend to cap x N / days, so a
missed day's share carries forward and the cycle never runs dry halfway; its budget is what fits, and it waits while
that is under PACE_MIN_USD, unless it is the cycle's first run. An explicit budget by hand checks the cap only.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import Field

import tool_specs
from job_tools import ToolError

TOOLS = ("queue_status", "queue_start", "queue_result")
PROMPT = "scripts/queue/PROMPT.md"          # the queue's prompt, written for a run on the PC itself
LOCK_FILE = "_queue_run.lock"               # the queue's own lock (git-ignored), shared with every queue worker
RUNS_FILE = "evaluation/queue-runs.jsonl"   # one line when a run starts, one when its outcome is first read
LOCK_FRESH_HOURS = 3.0
DONE = "=== queue run done"
SCRATCH = "evaluation/queue-scratch"        # 10bl HK1: each run's own work files, a folder a run
HOUSEKEEP = "python -B scripts/pyruntime.py run scripts/selfimprove/loop.py housekeep --files"   # HK1: what a run ends with
_ID_RE = re.compile(r"^qr-\d{8}-\d{6}-[0-9a-f]{4}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:\-\[\]]{1,80}$")
_QUIET_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")
DEFAULTS = {"OPENFIST_QUEUE_RUN_BUDGET_USD": 15.0, "OPENFIST_QUEUE_MONTHLY_BUDGET_USD": 300.0}
BUDGET_MIN, BUDGET_MAX = 0.5, 50.0
CYCLE_SETTING = "OPENFIST_QUEUE_CYCLE_DAY"  # QR3: the day of the month the API credit renews (1-28; 1 = calendar month)
PACE_MIN_USD = 2.0                          # QR3: a paced run smaller than this waits for the next day's share
SERVICE_SPEND_FILE = "evaluation/queue-service-spend.json"   # QR3: the service's cloud_spend days, as it last sent them
SERVICE_SPEND_DAYS = 62
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEFAULT_QUIET = "01:30-06:30"
_WRITE = threading.Lock()

_CTX: Dict[str, Any] = {"root": None, "jobs_dir": None, "start_job": None, "job_state": None, "running_jobs": None,
                        "open_sessions": None, "read_key": None, "find_claude": None, "game_check": None,
                        "setting": None, "now": time.time}


def bind(*, root: Path, jobs_dir: Path, start_job: Callable[[Dict[str, Any]], Dict[str, Any]],
         job_state: Callable[[str], Dict[str, Any]], running_jobs: Callable[[], List[Dict[str, Any]]],
         open_sessions: Callable[[str], List[str]], read_key: Callable[[str], Optional[str]],
         find_claude: Callable[[], str], game_check: Callable[[], str], setting: Callable[[str, str], str],
         now: Callable[[], float] = time.time) -> None:
    """The agent's hands. `game_check` answers '' when the card is clear, else why not (could-not-tell counts)."""
    _CTX.update(root=Path(root), jobs_dir=Path(jobs_dir), start_job=start_job, job_state=job_state,
                running_jobs=running_jobs, open_sessions=open_sessions, read_key=read_key, find_claude=find_claude,
                game_check=game_check, setting=setting, now=now)


def _need(name: str) -> Any:
    if _CTX.get(name) is None:
        raise ToolError(503, f"the queue runner is not bound ({name})")
    return _CTX[name]


def _setting(name: str, default: str = "") -> str:
    fn = _CTX.get("setting")
    try:
        return str(fn(name, default) if fn else default).strip()
    except Exception:  # noqa: BLE001 - an unreadable setting is its default
        return default


def money(name: str) -> float:
    default = DEFAULTS[name]
    try:
        value = float(_setting(name, str(default)) or default)
    except ValueError:
        return default
    return value if value > 0 else default


def quiet_hours() -> str:
    spec = _setting("OPENFIST_QUEUE_QUIET_HOURS", DEFAULT_QUIET) or DEFAULT_QUIET
    return spec if _QUIET_RE.match(spec) or spec.lower() == "off" else DEFAULT_QUIET


def in_quiet_hours(spec: str, local: datetime) -> bool:
    """'01:30-06:30' (local time; a span may cross midnight); 'off' = never."""
    m = _QUIET_RE.match(spec or "")
    if not m:
        return False
    a, b = int(m.group(1)) * 60 + int(m.group(2)), int(m.group(3)) * 60 + int(m.group(4))
    t = local.hour * 60 + local.minute
    return a <= t < b if a <= b else (t >= a or t < b)


# --------------------------------------------------------------------------- the records
def _root() -> Path:
    return Path(_need("root"))


def lock_busy(now: float) -> str:
    """'' unless the queue's lock says a run started less than LOCK_FRESH_HOURS ago and has not stopped."""
    try:
        lock = json.loads((_root() / LOCK_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    if not isinstance(lock, dict) or str(lock.get("state")) != "running":
        return ""
    try:
        started = datetime.fromisoformat(str(lock.get("started", "")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return ""
    age_h = (now - started) / 3600.0
    if 0 <= age_h < LOCK_FRESH_HOURS:
        return f"another queue run holds the lock (started {age_h * 60:.0f} minutes ago by {lock.get('by') or 'a worker'})"
    return ""


def read_runs() -> List[Dict[str, Any]]:
    try:
        lines = (_root() / RUNS_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and _ID_RE.match(str(rec.get("id", ""))):
            out.append(rec)
    return out


def _append(rec: Dict[str, Any]) -> None:
    path = _root() / RUNS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE, open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


def runs_by_id(records: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    merged: Dict[str, Dict[str, Any]] = {}
    for rec in records:
        merged.setdefault(str(rec["id"]), {}).update(rec)
    return merged


def cycle_day() -> int:
    """QR3: the day of the month the queue's cycle starts (the API credit's renewal day); 1 when unset or not 1-28."""
    try:
        day = int(_setting(CYCLE_SETTING, "1") or 1)
    except ValueError:
        return 1
    return day if 1 <= day <= 28 else 1


def cycle(now: float) -> Tuple[float, float]:
    """(start, end) timestamps of the cycle holding `now`: local midnight on the cycle day, to the next one."""
    local, day = datetime.fromtimestamp(now), cycle_day()
    y, m = local.year, local.month
    if local.day < day:
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return datetime(y, m, day).timestamp(), datetime(ny, nm, day).timestamp()


def month_spend(records: List[Dict[str, Any]], now: float) -> float:
    """The queue's spend in the cycle holding `now` (QR3; with the cycle day 1, the calendar month): an ended run's own
    reported cost; a run not yet ended counts its whole budget, so two starts cannot both fit under the cap. A run
    belongs to the cycle it started in."""
    start, end = cycle(now)
    total = 0.0
    for run in runs_by_id(records).values():
        if not start <= float(run.get("started") or 0) < end:
            continue
        total += float(run.get("cost_usd") or 0.0) if run.get("ended") else float(run.get("budget_usd") or 0.0)
    return round(total, 4)


def record_service_spend(days: Dict[str, Any], now: float) -> int:
    """QR3: the service's own cloud spend per day (its `cloud_spend` table), replaced whole on each send; malformed
    days are dropped. Returns how many were kept."""
    clean: Dict[str, float] = {}
    for day, usd in sorted((days or {}).items(), reverse=True):
        try:
            value = float(usd)
        except (TypeError, ValueError):
            continue
        if _DAY_RE.match(str(day)) and 0 <= value < 100000 and len(clean) < SERVICE_SPEND_DAYS:
            clean[str(day)] = round(value, 4)
    path = _root() / SERVICE_SPEND_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": now, "days": clean}, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    return len(clean)


def service_spend(now: float) -> float:
    """The service's cloud spend in the cycle holding `now`, from its last send (none yet = 0)."""
    try:
        days = json.loads((_root() / SERVICE_SPEND_FILE).read_text(encoding="utf-8")).get("days") or {}
    except (OSError, ValueError, AttributeError):
        return 0.0
    start, end = (date.fromtimestamp(t).isoformat() for t in cycle(now))
    total = 0.0
    for day, usd in days.items():
        if start <= str(day) < end:
            try:
                total += float(usd)
            except (TypeError, ValueError):
                continue
    return round(total, 4)


def cycle_status(now: float, budget: float, explicit: bool, records: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """QR3: the cycle, its spend (the queue's and the service's), the even share by today, and what a start may spend.
    `budget`: the setting's (paced: `budget_usd` is what fits) or an explicit one (the cap only). `why` '' = it fits."""
    records = read_runs() if records is None else records
    start, end = cycle(now)
    days = max(1, round((end - start) / 86400.0))
    day_no = min(days, int((now - start) // 86400) + 1)
    cap = money("OPENFIST_QUEUE_MONTHLY_BUDGET_USD")
    queue, service = month_spend(records, now), service_spend(now)
    spent = round(queue + service, 4)
    share = round(cap * day_no / days, 2)
    first = not any(start <= float(r.get("started") or 0) < end for r in runs_by_id(records).values())
    cap_room = cap - spent
    pace_room = cap_room if first else min(cap_room, share - spent)
    since = date.fromtimestamp(start).isoformat()
    out = {"start": since, "end": date.fromtimestamp(end).isoformat(), "day": day_no, "days": days, "cap_usd": cap,
           "spent_usd": spent, "queue_usd": queue, "service_usd": service, "share_by_today_usd": share,
           "daily_share_usd": round(cap / days, 2), "first_run": first, "why": ""}
    spend_why = f"this cycle's queue spend is ${spent:.2f} of ${cap:.2f} (since {since}, the service's ${service:.2f} included)"
    if explicit:
        out["budget_usd"] = round(budget, 2)
        if spent + budget > cap + 1e-9:
            out["why"] = f"{spend_why}; a run of up to ${budget:.2f} would pass it (OPENFIST_QUEUE_MONTHLY_BUDGET_USD)"
        return out
    fit = int(max(0.0, min(budget, pace_room)) * 100) / 100.0
    out["budget_usd"] = fit
    if fit < min(PACE_MIN_USD, budget):
        if cap_room < PACE_MIN_USD:
            out["why"] = f"{spend_why}; under ${PACE_MIN_USD:.2f} is left (OPENFIST_QUEUE_MONTHLY_BUDGET_USD)"
        else:
            nxt = (date.fromtimestamp(start) + timedelta(days=day_no)).isoformat()
            out["why"] = (f"today's share is spent: ${spent:.2f} of ${share:.2f} by day {day_no} of {days} "
                          f"(an even ${cap / days:.2f} a day); the next share opens {nxt}")
    return out


# --------------------------------------------------------------------------- the guard
def why_wait(budget: float, now: float, explicit: bool = True) -> str:
    """'' = a run may start now; else the first reason it waits (nothing is started). `explicit=False`: the budget is
    the setting's, and the run gets what of it fits the cycle's even pace (`cycle_status`, QR3)."""
    why = lock_busy(now)
    if why:
        return why
    spec = quiet_hours()
    if in_quiet_hours(spec, datetime.fromtimestamp(now)):
        return f"the quiet hours ({spec}, the night's window)"
    for job in (_need("running_jobs")() or []):
        return f"a host job is running: {str(job.get('label') or job.get('id'))[:100]}"
    try:
        sessions = list(_need("open_sessions")(str(_root())) or [])
    except Exception as exc:  # noqa: BLE001 - a check that cannot run counts as busy
        return f"could not ask which Claude Code sessions are open: {str(exc)[:120]}"
    if sessions:
        return f"a Claude Code session is open in the repo ({len(sessions)})"
    spend = cycle_status(now, budget, explicit)
    if spend["why"]:
        return spend["why"]
    try:
        game = str(_need("game_check")() or "")
    except Exception as exc:  # noqa: BLE001
        game = f"the game check could not run: {str(exc)[:120]}"
    return f"the graphics card: {game}" if game else ""


# --------------------------------------------------------------------------- the run
def claude_argv(claude: str, budget: float, model: str) -> List[str]:
    argv = [claude, "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions",
            "--max-budget-usd", f"{float(budget):.2f}"]
    return argv + (["--model", model] if model else [])


def _ps(text: Any) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def _sh(text: Any) -> str:
    return "'" + str(text).replace("'", "'\"'\"'") + "'"


def script_for(*, root: str, prompt: str, out: str, argv: List[str], powershell: bool, scratch: str = "") -> str:
    """The job: Claude Code in the repo, the prompt on its stdin, its stream into `out`. No key anywhere in it. `scratch`:
    the run's own folder for work files, made first and named to it (10bl HK1); old ones go when the run has ended."""
    if powershell:
        return "\n".join([
            "$ErrorActionPreference = 'Continue'",
            "$OutputEncoding = New-Object Text.UTF8Encoding $false   # the prompt reaches claude's stdin as UTF-8",
            "try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }",
            f"Set-Location -LiteralPath {_ps(root)}",
            "$env:OPENFIST_QUEUE_RUN = '1'   # QK1: the run's client tells the agent; job_kill then ends only queue jobs",
            *([f"New-Item -ItemType Directory -Force -Path {_ps(scratch)} | Out-Null",
               f"$env:OPENFIST_QUEUE_SCRATCH = {_ps(scratch)}"] if scratch else []),
            "'QUEUE_STAGE claude'",
            f"Get-Content -Raw -LiteralPath {_ps(prompt)} | & {' '.join(_ps(a) for a in argv)} | "
            f"Set-Content -LiteralPath {_ps(out)} -Encoding utf8",
            "\"QUEUE_EXIT $LASTEXITCODE\"",
            HOUSEKEEP,
            f"'{DONE}'"]) + "\n"
    return "\n".join([f"cd {_sh(root)} || exit 3", "export OPENFIST_QUEUE_RUN=1",
                      *([f"mkdir -p {_sh(scratch)}", f"export OPENFIST_QUEUE_SCRATCH={_sh(scratch)}"] if scratch else []),
                      "echo 'QUEUE_STAGE claude'",
                      f"{' '.join(_sh(a) for a in argv)} < {_sh(prompt)} > {_sh(out)}",
                      "echo \"QUEUE_EXIT $?\"", HOUSEKEEP, f"echo '{DONE}'"]) + "\n"


def _out_path(run_id: str) -> Path:
    return Path(_need("jobs_dir")) / f"{run_id}.queue.jsonl"


def start(budget_usd: Optional[float] = None, model: str = "", dry_run: bool = False, by: str = "hand") -> Dict[str, Any]:
    """`by`: "hand" (queue_start) or "schedule" (queue_schedule.py, part 3); recorded with the run."""
    root = _root()
    prompt = root / PROMPT
    if not prompt.is_file():
        raise ToolError(409, f"the queue's prompt is missing: {PROMPT}")
    explicit = bool(budget_usd)
    budget = float(budget_usd) if explicit else money("OPENFIST_QUEUE_RUN_BUDGET_USD")
    if not BUDGET_MIN <= budget <= BUDGET_MAX:
        raise ToolError(400, f"budget_usd must be between {BUDGET_MIN} and {BUDGET_MAX}")
    model = (model or _setting("OPENFIST_QUEUE_MODEL", "")).strip()
    if model and not _MODEL_RE.match(model):
        raise ToolError(400, "not a model name")
    claude = str(_need("find_claude")() or "")
    if not claude:
        raise ToolError(404, "Claude Code is not installed on this PC; claude_code_install installs it")
    if not _need("read_key")("anthropic"):
        raise ToolError(409, "no Anthropic key is stored on this PC (say \"add my anthropic key\")")
    now = float(_CTX["now"]())
    why = why_wait(budget, now, explicit)
    if not explicit:   # QR3: the run's budget is what fits the cycle's even pace
        budget = float(cycle_status(now, budget, False)["budget_usd"])
    argv = claude_argv(claude, budget, model)
    if why or dry_run:
        return {"ok": True, "started": False, "waits": why, "dry_run": bool(dry_run), "budget_usd": budget,
                "model": model, "argv": argv[1:]}
    run_id = "qr-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + uuid.uuid4().hex[:4]
    out = _out_path(run_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    script = script_for(root=str(root), prompt=str(prompt), out=str(out), argv=argv, powershell=sys.platform.startswith("win"),
                        scratch=f"{SCRATCH}/{run_id}")
    started = _need("start_job")({"script": script, "language": "powershell" if sys.platform.startswith("win") else "bash",
                                  "cwd": str(root), "label": "OpenFist queue run (10bf QR1)", "cloud_env": "anthropic",
                                  "holds": [f"repo:{root}"]})
    rec = {"id": run_id, "job": started.get("job"), "started": now, "budget_usd": budget, "model": model,
           "by": "schedule" if by == "schedule" else "hand"}
    _append(rec)
    return {"ok": True, "started": True, **rec}


def parse_stream(text: str) -> Dict[str, Any]:
    """Claude Code's stream-json: the init line (which key paid, the model, the MCP servers) and the result line."""
    out: Dict[str, Any] = {"api_key_source": "", "model": "", "mcp": {}, "is_error": True, "cost_usd": 0.0,
                           "num_turns": 0, "subtype": "", "result": ""}
    for line in (text or "").splitlines():
        line = line.strip().lstrip("﻿")
        if not line.startswith("{"):
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get("type") == "system" and msg.get("subtype") == "init" and not out["model"]:
            out["api_key_source"] = str(msg.get("apiKeySource") or "")
            out["model"] = str(msg.get("model") or "")
            out["mcp"] = {str(s.get("name")): str(s.get("status")) for s in (msg.get("mcp_servers") or []) if isinstance(s, dict)}
        elif msg.get("type") == "result":
            out.update(is_error=bool(msg.get("is_error")), cost_usd=float(msg.get("total_cost_usd") or 0.0),
                       num_turns=int(msg.get("num_turns") or 0), subtype=str(msg.get("subtype") or ""),
                       result=str(msg.get("result") or "")[:2000])
    return out


def _exit(log: str) -> Optional[int]:
    for line in reversed((log or "").splitlines()):
        if line.strip().startswith("QUEUE_EXIT "):
            try:
                return int(line.split()[-1])
            except ValueError:
                return None
    return None


def result(run_id: str) -> Dict[str, Any]:
    if not _ID_RE.match(run_id or ""):
        raise ToolError(400, "not a queue run id")
    run = runs_by_id(read_runs()).get(run_id)
    if not run:
        raise ToolError(404, f"no queue run {run_id}")
    job = _need("job_state")(str(run.get("job") or ""))
    if job.get("running"):
        return {"ok": True, "id": run_id, "running": True, "job": run.get("job")}
    if run.get("ended"):
        return {"ok": True, "running": False, **run}
    log = str(job.get("log_text") or "")
    try:
        raw = _out_path(run_id).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        raw = ""
    parsed = parse_stream(raw)
    exit_code = _exit(log)
    rec = {"id": run_id, "ended": float(_CTX["now"]()), "exit": exit_code, "done": DONE in log,
           "green": bool(DONE in log and exit_code == 0 and not parsed["is_error"]),
           **{k: parsed[k] for k in ("api_key_source", "model", "mcp", "is_error", "cost_usd", "num_turns", "subtype")}}
    rec.update(report_fields(parsed["result"]))
    _append(rec)
    return {"ok": True, "running": False, **run, **rec, "result": rec["report"]}


# --------------------------------------------------------------------------- QR2: each run says what it built
REPORT_CHARS = 2000      # the run's final report, kept in the runs file (PROMPT.md section 4 asks for under 2,000)
NO_REPORT = "the run left no report"
HEADLINE_CHARS = 120     # its first line: the tray note's title and the chat answer's line


def _mask(text: str) -> str:
    """Known secret values (the vault's), then anything secret-shaped, never kept in the runs file."""
    try:
        import secret_vault  # noqa: PLC0415 -- the agent's own; absent in a bare test import
        text = str(secret_vault.mask(text) or "")
    except Exception:  # noqa: BLE001
        pass
    return re.sub(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|[A-Za-z0-9]{40,})\b", "<masked>", text)


def report_fields(report: str) -> Dict[str, str]:
    """10bf QR2 (REQUIREMENTS 11gf.1): the run's report (masked, at most REPORT_CHARS) and its headline (the first
    line that says something, markdown stripped, at most HEADLINE_CHARS). A code fence or a rule says nothing: the run
    of 2026-12-21 opened its report with one and was noted as having left no report. A run that left none says so."""
    text = _mask(str(report or "").strip())[:REPORT_CHARS]
    lines = (re.sub(r"^[#>*\-\s]+|\*\*|`", "", ln).strip() for ln in text.splitlines()
             if not re.match(r"\s*(?:```|~~~)", ln))
    first = next((ln for ln in lines if re.search(r"\w", ln)), "")
    if len(first) > HEADLINE_CHARS:
        first = first[:HEADLINE_CHARS - 3].rstrip() + "..."
    return {"report": text, "headline": first or NO_REPORT}


def backfill_reports(runs: List[Dict[str, Any]]) -> int:
    """An ended run read before QR2 has no report in the runs file: read its stream once and add one line, so the
    chat answer covers the runs already done. Returns how many were added."""
    added = 0
    for run in runs:
        rid = str(run.get("id") or "")
        if not run.get("ended") or not _ID_RE.match(rid):
            continue
        if "report" in run:   # a headline an older reading got wrong is read again from the report it kept
            fresh = report_fields(run["report"])["headline"]
            if run.get("headline") == NO_REPORT and fresh != NO_REPORT:
                _append({"id": rid, "headline": fresh})
                run["headline"] = fresh
                added += 1
            continue
        try:   # only a stream actually read is written: an agent whose jobs folder is another's (staging) adds nothing
            raw = _out_path(rid).read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        rec = {"id": rid, **report_fields(parse_stream(raw)["result"])}
        _append(rec)
        run.update(rec)
        added += 1
    return added


def status(service_days: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """`service_days`: the service's cloud_spend days (QR3), kept before the cycle is counted."""
    now = float(_CTX["now"]())
    if service_days:
        record_service_spend(service_days, now)
    records = read_runs()
    budget = money("OPENFIST_QUEUE_RUN_BUDGET_USD")
    cyc = cycle_status(now, budget, False, records)
    runs = sorted(runs_by_id(records).values(), key=lambda r: float(r.get("started") or 0), reverse=True)[:10]
    backfill_reports(runs)   # QR2: once per run ended before reports were kept
    return {"ok": True, "lock": lock_busy(now), "quiet_hours": quiet_hours(), "run_budget_usd": budget,
            "monthly_budget_usd": cyc["cap_usd"], "month_spend_usd": cyc["spent_usd"], "cycle": cyc,
            "prompt": PROMPT, "prompt_present": (_root() / PROMPT).is_file(),
            "waits": why_wait(budget, now, False), "runs": runs,
            "schedule": _schedule_status()}


def _schedule_status() -> Dict[str, Any]:
    """Part 3's clock, as the agent runs it (queue_schedule imports this module, so it is asked late)."""
    try:
        import queue_schedule  # noqa: PLC0415
        return queue_schedule.SCHEDULE.status()
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:120]}


# --------------------------------------------------------------------------- the typed tools (master key only)
class QueueStatusArgs(tool_specs.ToolArgs):
    service_spend: Dict[str, float] = Field(default_factory=dict, max_length=SERVICE_SPEND_DAYS,
                                            description="the service's cloud spend per day (YYYY-MM-DD: USD), QR3")


class QueueStartArgs(tool_specs.ToolArgs):
    budget_usd: Optional[float] = Field(None, ge=BUDGET_MIN, le=BUDGET_MAX, description="this run's cap; default the setting")
    model: str = Field("", max_length=80)
    dry_run: bool = False


class QueueResultArgs(tool_specs.ToolArgs):
    id: str = Field(..., max_length=40)


@tool_specs.register("queue_status", QueueStatusArgs, "The queue run's lock, this cycle's spend and why a start would wait.",
                     group="queue", read_only=True, owner_only=True)
def queue_status(a: QueueStatusArgs) -> Dict[str, Any]:
    return status(a.service_spend)


@tool_specs.register("queue_start", QueueStartArgs, "Start one queue run: headless Claude Code in the repo on the stored "
                     "Anthropic key, after the guard (master key only).", group="queue", owner_only=True)
def queue_start(a: QueueStartArgs) -> Dict[str, Any]:
    return start(a.budget_usd, a.model, a.dry_run)


@tool_specs.register("queue_result", QueueResultArgs, "A queue run's outcome: running, or its exit, cost and which key paid.",
                     group="queue", owner_only=True)
def queue_result(a: QueueResultArgs) -> Dict[str, Any]:
    return result(a.id)
