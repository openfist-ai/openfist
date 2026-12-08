"""claude_code.py -- 11fs D3 (PLAN 10at row D): Claude Code, run headless in a git worktree, for a code change.

The owner, 2026-12-06: OpenFist may "turn on and use claude code" when he says yes (once / always / deny / never,
the service's permission door). This module is the host's half: it knows whether Claude Code is installed, installs
it when he says so (a missing capability is an offer, not a refusal -- 11b), and runs one code change as a job:

  * a NEW worktree of the repo on its own branch (`openfist/claude-<id>`), never his working copy;
  * `claude --bare -p` in that worktree: no hooks, MCP servers or CLAUDE.md from the repo run (a repo is data);
    edits are accepted, shell commands only for his test command and read-only git; nothing prompts;
    `--max-budget-usd` caps the run at what the daily budget has left;
  * then HIS test command (the project's, set by him) runs in the worktree: green or red is the suite's word, not
    Claude's; whatever came out is committed on that branch -- never merged, never pushed. A red branch is reported.

The Anthropic key: the job's spec carries only the NAME of the key (`cloud_env: "anthropic"`); the agent reads it
from the OS credential store when the process starts and puts it in THAT process's environment
(`ANTHROPIC_API_KEY`). It is never in the script, the spec, a queue file or a log line (the job log is masked).

  claude_code_status  {}                                  installed? where, which version, and how to install
  claude_code_install {}                                  a job: winget / brew / npm, whichever this PC has
  claude_code_run     {repo, prompt, test_command, model, budget_usd, label}   a job; answers its id and branch
  claude_code_result  {id}                                running, or the outcome: tests, cost, diff, branch
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

TOOLS = ("claude_code_status", "claude_code_install", "claude_code_run", "claude_code_result")
KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY"}
MAX_PROMPT_CHARS = 200_000
BUDGET_MIN, BUDGET_MAX = 0.05, 50.0
READ_ONLY_GIT = ("git status", "git diff", "git log", "git show")
_ID_RE = re.compile(r"^cc-\d{8}-\d{6}-[0-9a-f]{4}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:\-\[\]]{1,80}$")
DONE = "=== claude code done"


class ClaudeCodeError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = int(status)
        self.detail = str(detail)


_CTX: Dict[str, Any] = {"start_job": None, "jobs_dir": None, "worktrees": None, "read_key": None, "run_quiet": None}


def bind(start_job: Callable[[Dict[str, Any]], Dict[str, Any]], jobs_dir: Path, worktrees: Path,
         read_key: Callable[[str], Optional[str]], run_quiet: Optional[Callable[..., Any]] = None) -> None:
    """The agent's hands: how a job starts, where jobs and worktrees live, how a stored key is read."""
    _CTX.update(start_job=start_job, jobs_dir=Path(jobs_dir), worktrees=Path(worktrees), read_key=read_key, run_quiet=run_quiet)


def windows() -> bool:
    return sys.platform.startswith("win")


# --------------------------------------------------------------------------- where it is, and how it gets here
def candidates() -> List[Path]:
    home = Path(os.path.expanduser("~"))
    if windows():
        local = Path(os.getenv("LOCALAPPDATA", "") or (home / "AppData" / "Local"))
        appdata = Path(os.getenv("APPDATA", "") or (home / "AppData" / "Roaming"))
        return [home / ".local" / "bin" / "claude.exe", local / "Microsoft" / "WinGet" / "Links" / "claude.exe",
                appdata / "npm" / "claude.cmd"]
    return [home / ".local" / "bin" / "claude", Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]


def find_claude(which: Callable[[str], Optional[str]] = shutil.which) -> str:
    found = which("claude")
    if found:
        return str(found)
    for p in candidates():
        if p.is_file():
            return str(p)
    return ""


def installer(which: Callable[[str], Optional[str]] = shutil.which) -> Optional[Dict[str, str]]:
    """The first install route this PC has: the signed package manager first, npm last. None: nothing to install with."""
    routes: List[Tuple[str, str]] = []
    if windows():
        routes.append(("winget", "winget install --id Anthropic.ClaudeCode -e --silent --accept-source-agreements --accept-package-agreements"))
    elif sys.platform == "darwin":
        routes.append(("brew", "brew install --cask claude-code"))
    routes.append(("npm", "npm install -g @anthropic-ai/claude-code@latest"))
    for tool, command in routes:
        if which(tool):
            return {"how": tool, "command": command}
    return None


def status(which: Callable[[str], Optional[str]] = shutil.which) -> Dict[str, Any]:
    path = find_claude(which)
    version = ""
    if path and _CTX.get("run_quiet"):
        try:
            cp = _CTX["run_quiet"]([path, "--version"], timeout=20)
            version = str(getattr(cp, "stdout", "") or "").strip().splitlines()[0][:80] if getattr(cp, "stdout", "") else ""
        except Exception:  # noqa: BLE001 - a version we cannot read is not a missing install
            version = ""
    return {"ok": True, "installed": bool(path), "path": path, "version": version,
            "install": None if path else installer(which), "git": bool(which("git"))}


# --------------------------------------------------------------------------- the job's script
def ps_quote(text: Any) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def sh_quote(text: Any) -> str:
    return "'" + str(text).replace("'", "'\"'\"'") + "'"


def allowed_tools(test_command: str) -> str:
    """Edits, and only HIS test command and read-only git in a shell (the permission rule syntax: `Bash(cmd *)`)."""
    tools = ["Read", "Edit", "Write", "Glob", "Grep"] + [f"Bash({g} *)" for g in READ_ONLY_GIT]
    cmd = re.sub(r"\s+", " ", str(test_command or "")).strip()
    if cmd and "," not in cmd and ")" not in cmd:
        tools += [f"Bash({cmd})", f"Bash({cmd} *)"]
    return ",".join(tools)


def claude_args(claude: str, budget_usd: float, model: str, test_command: str) -> List[str]:
    args = [claude, "--bare", "-p", "--output-format", "json", "--permission-mode", "acceptEdits",
            "--permission-prompts", "none", "--allowedTools", allowed_tools(test_command), "--max-budget-usd", f"{float(budget_usd):.2f}"]
    if model:
        args += ["--model", model]
    return args


def script_for(*, repo: str, worktree: str, branch: str, prompt_file: str, out_file: str, claude: str, budget_usd: float,
               model: str, test_command: str, label: str, powershell: bool) -> str:
    argv = claude_args(claude, budget_usd, model, test_command)
    message = f"Claude Code: {label}"[:120]
    if powershell:
        call = "& " + " ".join(ps_quote(a) for a in argv)
        lines = [
            "$ErrorActionPreference = 'Continue'",
            "$OutputEncoding = New-Object Text.UTF8Encoding $false   # the prompt reaches claude's stdin as UTF-8, not ASCII",
            "try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }",
            f"git -C {ps_quote(repo)} worktree add -b {ps_quote(branch)} {ps_quote(worktree)} HEAD 2>&1 | Out-String | Write-Output",
            "if ($LASTEXITCODE -ne 0) { 'CLAUDE_CODE_STAGE worktree failed'; exit 3 }",
            f"Set-Location -LiteralPath {ps_quote(worktree)}",
            "'CLAUDE_CODE_STAGE claude'",
            f"Get-Content -Raw -LiteralPath {ps_quote(prompt_file)} | {call} | Set-Content -LiteralPath {ps_quote(out_file)} -Encoding utf8",
            "\"CLAUDE_CODE_EXIT $LASTEXITCODE\"",
        ]
        if test_command:
            lines += ["'CLAUDE_CODE_STAGE tests'", "& { " + test_command + " } 2>&1 | Select-Object -Last 80 | Out-String | Write-Output",
                      "\"CLAUDE_CODE_TESTS $LASTEXITCODE\""]
        lines += ["git add -A 2>&1 | Out-Null",
                  f"git -c user.name=OpenFist -c user.email=openfist@localhost commit -q -m {ps_quote(message)} 2>&1 | Out-String | Write-Output",
                  "git diff --stat HEAD~1 HEAD 2>&1 | Out-String | Write-Output", f"'{DONE}'"]
        return "\n".join(lines) + "\n"
    call = " ".join(sh_quote(a) for a in argv)
    lines = [
        f"git -C {sh_quote(repo)} worktree add -b {sh_quote(branch)} {sh_quote(worktree)} HEAD 2>&1 || {{ echo 'CLAUDE_CODE_STAGE worktree failed'; exit 3; }}",
        f"cd {sh_quote(worktree)} || exit 3",
        "echo 'CLAUDE_CODE_STAGE claude'",
        f"{call} < {sh_quote(prompt_file)} > {sh_quote(out_file)}",
        "echo \"CLAUDE_CODE_EXIT $?\"",
    ]
    if test_command:
        lines += ["echo 'CLAUDE_CODE_STAGE tests'", f"( {test_command} ) > .openfist-tests.log 2>&1; rc=$?; tail -n 80 .openfist-tests.log; rm -f .openfist-tests.log",
                  "echo \"CLAUDE_CODE_TESTS $rc\""]
    lines += ["git add -A >/dev/null 2>&1", f"git -c user.name=OpenFist -c user.email=openfist@localhost commit -q -m {sh_quote(message)} 2>&1",
              "git diff --stat HEAD~1 HEAD 2>&1", f"echo '{DONE}'"]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- the tools
def _paths(run_id: str) -> Dict[str, Path]:
    jobs = Path(_CTX["jobs_dir"])
    return {"prompt": jobs / f"{run_id}.prompt.txt", "out": jobs / f"{run_id}.claude.json", "meta": jobs / f"{run_id}.meta.json"}


def _start(spec: Dict[str, Any]) -> Dict[str, Any]:
    if _CTX.get("start_job") is None:
        raise ClaudeCodeError(503, "the job runner is not bound")
    return _CTX["start_job"](spec)


def install(args: Dict[str, Any]) -> Dict[str, Any]:
    st = status()
    if st["installed"]:
        return {"ok": True, "installed": True, "path": st["path"], "version": st["version"], "note": "already installed"}
    how = st.get("install")
    if not how:
        raise ClaudeCodeError(409, "nothing to install Claude Code with on this PC (no winget, brew or npm)")
    started = _start({"script": how["command"] + "\n", "language": "powershell" if windows() else "bash",
                      "cwd": str(_CTX["jobs_dir"]), "label": "install Claude Code", "holds": []})
    return {"ok": True, "installed": False, "job": started.get("job"), "how": how["how"], "command": how["command"]}


def run(args: Dict[str, Any]) -> Dict[str, Any]:
    repo = Path(str(args.get("repo") or "")).expanduser()
    prompt = str(args.get("prompt") or "")
    test_command = re.sub(r"[\r\n]+", " ", str(args.get("test_command") or "")).strip()[:400]
    model = str(args.get("model") or "").strip()
    label = re.sub(r"[\r\n]+", " ", str(args.get("label") or "a code change")).strip()[:100]
    try:
        budget = float(args.get("budget_usd") or 1.0)
    except (TypeError, ValueError):
        raise ClaudeCodeError(400, "budget_usd is not a number") from None
    if not repo.is_dir() or not (repo / ".git").exists():
        raise ClaudeCodeError(400, f"not a git repository: {repo}")
    if not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ClaudeCodeError(400, "the prompt is empty or too long")
    if model and not _MODEL_RE.match(model):
        raise ClaudeCodeError(400, "not a model name")
    if not BUDGET_MIN <= budget <= BUDGET_MAX:
        raise ClaudeCodeError(400, f"budget_usd must be between {BUDGET_MIN} and {BUDGET_MAX}")
    claude = find_claude()
    if not claude:
        raise ClaudeCodeError(404, "Claude Code is not installed on this PC; claude_code_install installs it")
    if _CTX.get("read_key") is None or not _CTX["read_key"]("anthropic"):
        raise ClaudeCodeError(409, "no Anthropic key is stored on this PC (say \"add my anthropic key\")")
    run_id = "cc-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    worktree = Path(_CTX["worktrees"]) / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', repo.name)[:40]}-{run_id}"
    worktree.parent.mkdir(parents=True, exist_ok=True)
    branch = f"openfist/claude-{run_id[3:]}"
    p = _paths(run_id)
    p["prompt"].parent.mkdir(parents=True, exist_ok=True)
    p["prompt"].write_text(prompt, encoding="utf-8")
    meta = {"id": run_id, "repo": str(repo), "worktree": str(worktree), "branch": branch, "test_command": test_command,
            "budget_usd": budget, "model": model, "label": label, "started": time.time()}
    script = script_for(repo=str(repo), worktree=str(worktree), branch=branch, prompt_file=str(p["prompt"]), out_file=str(p["out"]),
                        claude=claude, budget_usd=budget, model=model, test_command=test_command, label=label, powershell=windows())
    started = _start({"script": script, "language": "powershell" if windows() else "bash", "cwd": str(repo),
                      "label": f"Claude Code: {label}"[:80], "holds": [], "cloud_env": "anthropic"})
    meta["job"] = started.get("job")
    p["meta"].write_text(json.dumps(meta), encoding="utf-8")
    return {"ok": True, "id": run_id, "job": meta["job"], "branch": branch, "worktree": str(worktree), "budget_usd": budget}


def parse_log(text: str) -> Dict[str, Any]:
    """What the job's log says: Claude's exit, the tests' exit, the diff stat, whether it finished."""
    out: Dict[str, Any] = {"claude_exit": None, "tests_exit": None, "done": DONE in (text or ""), "stage": ""}
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("CLAUDE_CODE_EXIT "):
            out["claude_exit"] = _int(s.split()[-1])
        elif s.startswith("CLAUDE_CODE_TESTS "):
            out["tests_exit"] = _int(s.split()[-1])
        elif s.startswith("CLAUDE_CODE_STAGE "):
            out["stage"] = s[len("CLAUDE_CODE_STAGE "):]
    stat = [ln.rstrip() for ln in (text or "").splitlines() if re.search(r"\|\s+\d+\s*[+-]*$|files? changed", ln)]
    out["diff_stat"] = "\n".join(stat[-30:])
    return out


def _int(v: str) -> Optional[int]:
    try:
        return int(v)
    except ValueError:
        return None


def parse_claude(raw: str) -> Dict[str, Any]:
    try:
        data = json.loads((raw or "").lstrip("﻿").strip() or "{}")
    except ValueError:
        return {"is_error": True, "result": (raw or "")[:2000], "total_cost_usd": 0.0}
    if not isinstance(data, dict):
        return {"is_error": True, "result": str(data)[:2000], "total_cost_usd": 0.0}
    return {"is_error": bool(data.get("is_error")), "result": str(data.get("result") or "")[:6000],
            "total_cost_usd": float(data.get("total_cost_usd") or 0.0), "num_turns": int(data.get("num_turns") or 0),
            "session_id": str(data.get("session_id") or "")}


def result(args: Dict[str, Any], job_state: Callable[[str], Dict[str, Any]]) -> Dict[str, Any]:
    run_id = str(args.get("id") or "")
    if not _ID_RE.match(run_id):
        raise ClaudeCodeError(400, "not a Claude Code run id")
    p = _paths(run_id)
    if not p["meta"].is_file():
        raise ClaudeCodeError(404, f"no Claude Code run {run_id}")
    meta = json.loads(p["meta"].read_text(encoding="utf-8"))
    job = job_state(str(meta.get("job") or ""))
    out = {"ok": True, "id": run_id, "branch": meta.get("branch"), "worktree": meta.get("worktree"), "repo": meta.get("repo"),
           "running": bool(job.get("running")), "job": meta.get("job")}
    if out["running"]:
        return out
    log = parse_log(str(job.get("log_text") or ""))
    claude = parse_claude(p["out"].read_text(encoding="utf-8-sig", errors="replace") if p["out"].is_file() else "")
    tests = log["tests_exit"]
    green = bool(log["done"] and log["claude_exit"] == 0 and not claude["is_error"] and (tests == 0 if meta.get("test_command") else True))
    out.update(log)
    out.update({"claude": claude, "cost_usd": claude["total_cost_usd"], "tested": bool(meta.get("test_command")),
                "green": green, "exit_code": job.get("exit_code")})
    return out


def key_env(provider: str) -> Dict[str, str]:
    """For the job starter: the key, by name, into the process environment at the moment it starts."""
    var = KEY_ENV.get(str(provider or ""))
    if not var:
        raise ClaudeCodeError(400, f"no key named {provider!r} for a job")
    key = _CTX["read_key"](provider) if _CTX.get("read_key") else None
    if not key:
        raise ClaudeCodeError(409, f"no {provider} key is stored on this PC")
    return {var: key}


def handle(tool: str, args: Dict[str, Any], job_state: Callable[[str], Dict[str, Any]]) -> Dict[str, Any]:
    if tool == "claude_code_status":
        return status()
    if tool == "claude_code_install":
        return install(args)
    if tool == "claude_code_run":
        return run(args)
    if tool == "claude_code_result":
        return result(args, job_state)
    raise ClaudeCodeError(404, f"unknown tool {tool}")
