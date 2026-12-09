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


_CTX: Dict[str, Any] = {"start_job": None, "jobs_dir": None, "worktrees": None, "read_key": None, "run_quiet": None,
                        "open_sessions": None, "running_jobs": None}


def bind(start_job: Callable[[Dict[str, Any]], Dict[str, Any]], jobs_dir: Path, worktrees: Path,
         read_key: Callable[[str], Optional[str]], run_quiet: Optional[Callable[..., Any]] = None,
         open_sessions: Optional[Callable[[str], List[str]]] = None,
         running_jobs: Optional[Callable[[], List[Dict[str, Any]]]] = None) -> None:
    """The agent's hands: how a job starts, where jobs and worktrees live, how a stored key is read, and (11fz) which
    Claude Code sessions are open in a repo (the context manager's hooks)."""
    _CTX.update(start_job=start_job, jobs_dir=Path(jobs_dir), worktrees=Path(worktrees), read_key=read_key, run_quiet=run_quiet,
                open_sessions=open_sessions, running_jobs=running_jobs)


def repo_busy(repo: str) -> str:
    """11fz NG2: '' when nobody is working in this repo; else why it is busy. Busy = a Claude Code session is open in it
    (SessionStart without SessionEnd, recent activity), or its working folder has changes to tracked files (untracked
    scratch files do not count). A check that cannot run counts as busy."""
    sessions = []
    if _CTX.get("open_sessions"):
        try:
            sessions = list(_CTX["open_sessions"](repo) or [])
        except Exception as exc:  # noqa: BLE001
            return f"could not ask which Claude Code sessions are open: {str(exc)[:120]}"
    if sessions:
        return f"a Claude Code session is open in it ({len(sessions)})"
    want = "repo:" + str(repo).replace("\\", "/").rstrip("/").lower()
    for job in (_CTX["running_jobs"]() if _CTX.get("running_jobs") else []) or []:
        if want in [str(h).lower() for h in (job.get("holds") or [])]:
            return f"another job holds it: {str(job.get('label') or job.get('id'))[:80]}"
    run = _CTX.get("run_quiet")
    if not run:
        return "cannot check its working folder here"
    try:
        cp = run(["git", "-C", str(repo), "-c", "core.quotepath=off", "status", "--porcelain", "--untracked-files=no"], timeout=30)
    except Exception as exc:  # noqa: BLE001
        return f"could not read its working folder: {str(exc)[:120]}"
    if getattr(cp, "returncode", 1) != 0:
        return "could not read its working folder (git status failed)"
    changed = [ln for ln in str(getattr(cp, "stdout", "") or "").splitlines() if ln.strip()]
    return f"its working folder has uncommitted changes ({len(changed)} file(s))" if changed else ""


def windows() -> bool:
    return sys.platform.startswith("win")


# --------------------------------------------------------------------------- where it is (11fw: one lookup, every time)
# The owner, 2026-12-08: "Claude code is already installed on <his PC>." It was -- as the copy the Claude desktop app
# keeps (%LOCALAPPDATA%\Claude-Data\claude_<package>\claude-code\<version>\<hash>\claude.exe), which is on no PATH,
# so `claude code status` and D3 said "not installed". `locate()` is the only place that looks for Claude Code
# (tests/test_claude_code_locate.py fails any other lookup). It is asked again every time, never cached: the desktop
# app updates its copy and the version folder changes under it.
#
# Order: the process PATH; the user and machine PATH as the registry has them now (this agent's environment can be
# older than an install); the standalone install places (native installer, npm, winget, scoop, pnpm, bun, Volta,
# Homebrew); then the desktop app's own copy, newest version first. A standalone install wins over the app's copy.
# Each candidate must answer `--version` (a stale version folder that no longer runs is skipped, and said so).

Env = Dict[str, str]
SYSTEM_BIN_DIRS = (("Homebrew", "/opt/homebrew/bin"), ("Homebrew or npm", "/usr/local/bin"))   # Mac/Linux, outside the home


def _os() -> str:
    """windows | darwin | linux -- the one place the layouts below branch on (tests fake it)."""
    return "windows" if windows() else ("darwin" if sys.platform == "darwin" else "linux")


def _exe_names() -> Tuple[str, ...]:
    return ("claude.exe", "claude.cmd") if _os() == "windows" else ("claude",)


def registry_path_dirs() -> List[str]:
    """The user and machine PATH as the registry holds them now (Windows); [] elsewhere."""
    if _os() != "windows":
        return []
    try:
        import winreg  # noqa: PLC0415 - Windows only
    except ImportError:
        return []
    out: List[str] = []
    for hive, sub in ((winreg.HKEY_CURRENT_USER, "Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(hive, sub) as key:
                value = winreg.QueryValueEx(key, "Path")[0]
        except OSError:
            continue
        out += [os.path.expandvars(p.strip()) for p in str(value or "").split(";") if p.strip()]
    return out


def _env_path(env: Env, name: str, default: Path) -> Path:
    value = str(env.get(name) or "").strip()
    return Path(value) if value else default


def standalone_candidates(env: Optional[Env] = None, home: Optional[Path] = None) -> List[Tuple[str, Path]]:
    """(how it was installed, where its launcher would be), in the order they are tried."""
    env = dict(os.environ if env is None else env)
    home = Path(home or os.path.expanduser("~"))
    out: List[Tuple[str, Path]] = []
    if _os() == "windows":
        local = _env_path(env, "LOCALAPPDATA", home / "AppData" / "Local")
        roaming = _env_path(env, "APPDATA", home / "AppData" / "Roaming")
        out.append(("native installer", home / ".local" / "bin" / "claude.exe"))
        npm = _env_path(env, "NPM_CONFIG_PREFIX", roaming / "npm")
        out += [("npm", npm / "claude.cmd"), ("npm", npm / "claude.exe")]
        out.append(("winget", local / "Microsoft" / "WinGet" / "Links" / "claude.exe"))
        packages = local / "Microsoft" / "WinGet" / "Packages"
        if packages.is_dir():
            out += [("winget", p / "claude.exe") for p in sorted(packages.glob("Anthropic.ClaudeCode*"), reverse=True)]
        scoop = _env_path(env, "SCOOP", home / "scoop")
        out.append(("scoop", scoop / "shims" / "claude.exe"))
        pnpm = _env_path(env, "PNPM_HOME", local / "pnpm")
        out += [("pnpm", pnpm / "claude.cmd"), ("pnpm", pnpm / "claude.exe")]
        out.append(("bun", _env_path(env, "BUN_INSTALL", home / ".bun") / "bin" / "claude.exe"))
        out.append(("Volta", _env_path(env, "VOLTA_HOME", local / "Volta") / "bin" / "claude.exe"))
        return out
    out.append(("native installer", home / ".local" / "bin" / "claude"))
    out.append(("native installer", home / ".claude" / "local" / "claude"))
    out += [(how, Path(folder) / "claude") for how, folder in SYSTEM_BIN_DIRS]
    if str(env.get("NPM_CONFIG_PREFIX") or "").strip():
        out.append(("npm", Path(env["NPM_CONFIG_PREFIX"]) / "bin" / "claude"))
    out.append(("npm", home / ".npm-global" / "bin" / "claude"))
    if str(env.get("PNPM_HOME") or "").strip():
        out.append(("pnpm", Path(env["PNPM_HOME"]) / "claude"))
    out.append(("bun", _env_path(env, "BUN_INSTALL", home / ".bun") / "bin" / "claude"))
    out.append(("Volta", _env_path(env, "VOLTA_HOME", home / ".volta") / "bin" / "claude"))
    return out


def desktop_app_roots(env: Optional[Env] = None, home: Optional[Path] = None) -> List[Path]:
    """The desktop app's `claude-code` folders (its application-data directory holds `claude-code/`)."""
    env = dict(os.environ if env is None else env)
    home = Path(home or os.path.expanduser("~"))
    roots: List[Path] = []
    if _os() == "windows":
        local = _env_path(env, "LOCALAPPDATA", home / "AppData" / "Local")
        roaming = _env_path(env, "APPDATA", home / "AppData" / "Roaming")
        data = local / "Claude-Data"
        if data.is_dir():
            roots += sorted(data.glob("claude_*/claude-code"))
        roots += [local / "Claude-3p" / "claude-code", roaming / "Claude" / "claude-code", roaming / "Claude-3p" / "claude-code"]
        packages = local / "Packages"
        if packages.is_dir():
            roots += sorted(packages.glob("Claude_*/LocalCache/Roaming/Claude/claude-code"))
    elif _os() == "darwin":
        support = home / "Library" / "Application Support"
        roots += [support / "Claude" / "claude-code", support / "Claude-3p" / "claude-code"]
    else:
        config = _env_path(env, "XDG_CONFIG_HOME", home / ".config")
        roots += [config / "Claude" / "claude-code", config / "Claude-3p" / "claude-code"]
    return [r for r in roots if r.is_dir()]


def _version_key(name: str) -> Tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", name)[:4])


def desktop_app_candidates(env: Optional[Env] = None, home: Optional[Path] = None) -> List[Tuple[str, Path]]:
    """The app's copies, newest version first; inside a version, the newest build folder first. The layout below the
    version folder is not fixed (Windows: <hash>\\claude.exe; a Mac bundle may be claude.app/Contents/MacOS/claude),
    so each version folder is walked a few levels for the launcher by name."""
    names = set(_exe_names())
    found: List[Tuple[Tuple[int, ...], float, Path]] = []
    for root in desktop_app_roots(env, home):
        for version in root.iterdir():
            if not version.is_dir() or not _version_key(version.name):
                continue
            base = len(version.parts)
            for folder, dirs, files in os.walk(version):
                if len(Path(folder).parts) - base >= 4:
                    dirs[:] = []                          # deep enough: a launcher is never further down
                for name in files:
                    if name in names:
                        path = Path(folder) / name
                        try:
                            mtime = path.stat().st_mtime
                        except OSError:
                            mtime = 0.0
                        found.append((_version_key(version.name), mtime, path))
    found.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [("the Claude desktop app's copy", p) for _, _, p in found]


def _answers(path: str) -> Tuple[bool, str]:
    """Does it run? (True, its version line) -- or (False, why). With no runner bound, being there is enough."""
    run = _CTX.get("run_quiet")
    if not run:
        return True, ""
    try:
        cp = run([path, "--version"], timeout=30)
    except Exception as exc:  # noqa: BLE001 - a launcher that does not start is skipped, with the reason
        return False, f"--version failed: {str(exc)[:120]}"
    out = str(getattr(cp, "stdout", "") or "").strip()
    if getattr(cp, "returncode", 0) != 0 or not out:
        return False, f"--version answered {getattr(cp, 'returncode', '?')} with no version"
    return True, out.splitlines()[0][:80]


def locate(which: Callable[[str], Optional[str]] = shutil.which, *, env: Optional[Env] = None, home: Optional[Path] = None,
           registry: Optional[Callable[[], List[str]]] = None,
           answers: Optional[Callable[[str], Tuple[bool, str]]] = None) -> Dict[str, Any]:
    """Where Claude Code is right now: {path, kind (standalone | desktop-app | ""), how, version, skipped}."""
    answers = answers or _answers
    registry = registry or registry_path_dirs
    skipped: List[Dict[str, str]] = []
    seen = set()

    def take(kind: str, how: str, path: Any) -> Optional[Dict[str, Any]]:
        key = os.path.normcase(str(path))
        if not path or key in seen:
            return None
        seen.add(key)
        ok, said = answers(str(path))
        if not ok:
            skipped.append({"path": str(path), "why": said})
            return None
        return {"path": str(path), "kind": kind, "how": how, "version": said, "skipped": skipped}

    first = which("claude")
    if first:
        hit = take("standalone", "on PATH", first)
        if hit:
            return hit
    for folder in registry():
        for name in _exe_names():
            p = Path(folder) / name
            if p.is_file():
                hit = take("standalone", "on the PATH in the registry", p)
                if hit:
                    return hit
    for how, p in standalone_candidates(env, home):
        if p.is_file():
            hit = take("standalone", how, p)
            if hit:
                return hit
    for how, p in desktop_app_candidates(env, home):
        hit = take("desktop-app", how, p)
        if hit:
            return hit
    return {"path": "", "kind": "", "how": "", "version": "", "skipped": skipped}


def find_claude(which: Callable[[str], Optional[str]] = shutil.which) -> str:
    return str(locate(which)["path"])


def where_text(found: Dict[str, Any]) -> str:
    """'version 2.1.335 (Claude Code), the Claude desktop app's copy, at <path>' -- for the status line."""
    if not found.get("path"):
        return ""
    how = str(found.get("how") or "")
    source = how if found.get("kind") == "desktop-app" else f"a standalone install ({how})"
    version = str(found.get("version") or "").strip()
    return (f"version {version}, " if version else "") + f"{source}, at {found['path']}"


def installer(which: Callable[[str], Optional[str]] = shutil.which) -> Optional[Dict[str, str]]:
    """The first install route this PC has: the signed package manager first, npm last. None: nothing to install with."""
    routes: List[Tuple[str, str]] = []
    if _os() == "windows":
        routes.append(("winget", "winget install --id Anthropic.ClaudeCode -e --silent --accept-source-agreements --accept-package-agreements"))
    elif _os() == "darwin":
        routes.append(("brew", "brew install --cask claude-code"))
    routes.append(("npm", "npm install -g @anthropic-ai/claude-code@latest"))
    for tool, command in routes:
        if which(tool):
            return {"how": tool, "command": command}
    return None


def status(which: Callable[[str], Optional[str]] = shutil.which) -> Dict[str, Any]:
    """claude_code_status: which copy it found, where, and its version; the install offer only when there is none."""
    found = locate(which)
    path = str(found.get("path") or "")
    return {"ok": True, "installed": bool(path), "path": path, "version": str(found.get("version") or ""),
            "kind": str(found.get("kind") or ""), "how": str(found.get("how") or ""), "where": where_text(found),
            "skipped": list(found.get("skipped") or [])[:6], "install": None if path else installer(which), "git": bool(which("git"))}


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
    quiet_only = bool(args.get("quiet_only"))
    if quiet_only:   # 11fz NG2: unattended (the night, SI4): never in a repo someone is working in
        busy = repo_busy(str(repo))
        if busy:
            raise ClaudeCodeError(423, f"the repo is busy: {busy}; this waits for the next night")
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
                      "label": f"Claude Code: {label}"[:80], "cloud_env": "anthropic",
                      "holds": [f"repo:{repo}"] if quiet_only else []})   # 11fz NG2: others queue behind it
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
