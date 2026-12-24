"""script_exec.py -- one way to run a script, honest about time (wishlist W1: F6, F7, F8 -- A7).

Before W1 the host agent ran scripts two ways. Detached jobs were written to a file and run with -File; sync scripts
went on the command line (`powershell -Command <script>`, `python -c <script>`), where Windows argv quoting and
PowerShell's parser fought over quotes and newlines ("run_script drops lines after the 1st", "multi-line python via
run_script fails on PowerShell quoting -- write a script file and run it"), under a 32,767-character cap. And a sync
timeout killed only the shell: a `dotnet` it had started kept the pipes open, `communicate()` blocked past the timeout,
and the caller got a 504 with no output at all. A build or test run prints its answer LAST, and the reply kept only
the first 8,000 characters.

Now every script, sync or detached:

  * is a FILE (`script_file`), with the shell's own semantics kept: PowerShell keeps -Command's exit rule (a failing
    last statement is exit 1, which -File alone would report as 0), python keeps the working directory first on
    sys.path (as -c did), cmd runs with echo off (as /c did);
  * runs as a TREE (proc_tree): suspended until it is inside its Job Object, so a timeout ends every process it
    started;
  * writes its output to FILES, not pipes, so nothing it leaves behind can hold the call open, and a timeout still
    returns what it had printed;
  * comes back as head + tail (`clip`): the first 2,000 and the last 6,000 characters, with the elided count and the
    full output's path when anything was cut.

Pure apart from the spawn, which goes through quiet_spawn like every other process the agent starts.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import proc_tree
    from quiet_spawn import quiet_popen
except ImportError:  # pragma: no cover - imported as a package in some tests
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import proc_tree  # noqa: E402
    from quiet_spawn import quiet_popen  # noqa: E402

HEAD, TAIL = 2000, 6000            # stdout: the first lines say what ran, the last say how it ended
ERR_HEAD, ERR_TAIL = 1000, 3000
EXTENSIONS = {"powershell": ".ps1", "ps1": ".ps1", "pwsh": ".ps1", "cmd": ".cmd", "bat": ".cmd",
              "python": ".py", "bash": ".sh", "sh": ".sh", "zsh": ".zsh"}
# -Command's rule, kept for a script run with -File: a last statement that failed makes the exit code 1. With -File
# alone a script that ends normally always exits 0, so a failed `git push` on the last line would read as success.
PS_EXIT_RULE = "\n\n# openfist: keep -Command's exit rule under -File\nif (-not $?) { exit 1 }\n"
# python -c put the working directory first on sys.path; a script FILE would put its own folder there instead
PY_LOADER = "import runpy,sys;p=sys.argv[1];sys.argv=sys.argv[1:];runpy.run_path(p,run_name='__main__')"
KEEP_OUTPUT_SECONDS = 2 * 86400
# `python` is the owner's own, or none at all; a script that needs OpenFist's packages (Pillow, pypdf) finds them by this
os.environ["OPENFIST_PYTHON"] = sys.executable


def normalize_language(language: str, native_shell: str = "") -> str:
    lang = (language or "auto").strip().lower()
    if lang == "auto":
        lang = native_shell or ("powershell" if os.name == "nt" else "bash")
    if lang == "ps1":
        lang = "powershell"
    if lang == "bat":
        lang = "cmd"
    if lang == "sh":
        lang = "bash"
    if lang not in {"powershell", "pwsh", "cmd", "python", "bash", "zsh"}:
        raise ValueError(f"unsupported script language: {language}")
    return lang


def script_text(language: str, script: str) -> Tuple[str, str]:
    """(file text, encoding) for a script about to be saved. PowerShell 5.1 reads a BOM-less .ps1 as the ANSI code
    page, so a .ps1 is written with a BOM; cmd cannot read a BOM at all."""
    lang = normalize_language(language)
    body = str(script)
    if lang in {"powershell", "pwsh"}:
        return body + PS_EXIT_RULE, "utf-8-sig"
    if lang == "cmd":
        return "@echo off\r\n" + body.replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n", "utf-8"
    return body if body.endswith("\n") else body + "\n", "utf-8"


def write_script(language: str, script: str, folder: Path, stem: str, *, exit_rule: bool = True) -> Path:
    """Save a script as a file the shell will run. `exit_rule=False` saves a detached job's script byte-for-byte as
    the caller wrote it (a detached job has always been -File, so its exit semantics do not change)."""
    lang = normalize_language(language)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stem}{EXTENSIONS.get(lang, '.txt')}"
    if exit_rule:
        text, enc = script_text(lang, script)
    else:
        text, enc = str(script), ("utf-8-sig" if lang in {"powershell", "pwsh"} else "utf-8")
    with open(path, "w", encoding=enc, newline="") as f:
        f.write(text)
    return path


def command_for(language: str, path: Path) -> List[str]:
    """The argv that runs a saved script file."""
    lang = normalize_language(language)
    p = str(path)
    if lang == "powershell":
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", p]
    if lang == "pwsh":
        return ["pwsh", "-NoProfile", "-File", p]
    if lang == "cmd":
        return ["cmd", "/c", p]
    if lang == "python":
        return [shutil.which("python") or sys.executable, "-c", PY_LOADER, p]
    if lang == "zsh":
        return [shutil.which("zsh") or "zsh", p]
    return [shutil.which("bash") or "bash", p]


def clip(text: str, head: int = HEAD, tail: int = TAIL) -> Tuple[str, int]:
    """(head + marker + tail, how many characters were left out)."""
    text = str(text or "")
    if len(text) <= head + tail:
        return text, 0
    elided = len(text) - head - tail
    return f"{text[:head]}\n… {elided} characters elided …\n{text[-tail:]}", elided


def _read(path: Path) -> str:
    try:
        return Path(path).read_bytes().decode("utf-8", "replace")
    except OSError:
        return ""


class Outcome:
    def __init__(self) -> None:
        self.returncode: Optional[int] = None
        self.timed_out = False
        self.killed = 0
        self.tree = False
        self.accounting: Dict[str, Any] = {}
        self.stdout = ""
        self.stderr = ""
        self.out_path: Optional[Path] = None
        self.err_path: Optional[Path] = None
        self.duration = 0.0


def run(argv: List[str], *, cwd: Optional[str], timeout_seconds: float, out_path: Path, err_path: Path,
        spawn: Callable[..., Any] = quiet_popen) -> Outcome:
    """Run argv as a tree with output to files; on timeout end the whole tree and keep what it printed."""
    res = Outcome()
    res.out_path, res.err_path = Path(out_path), Path(err_path)
    started = time.perf_counter()
    tree = proc_tree.Tree(None, kill_on_close=True)
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        try:
            proc = spawn(argv, cwd=cwd or None, stdin=subprocess.DEVNULL, stdout=out, stderr=err, **proc_tree.spawn_flags())
        except FileNotFoundError as exc:
            tree.release()
            raise RuntimeError(f"required executable not found: {argv[0]}") from exc
    res.tree = tree.attach(proc.pid)
    proc_tree.resume(proc.pid)
    try:
        res.returncode = proc.wait(timeout=max(0.1, float(timeout_seconds)))
    except subprocess.TimeoutExpired:
        res.timed_out = True
        res.killed = tree.kill() if res.tree else proc_tree.kill_by_walk(proc.pid)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    res.accounting = tree.accounting()
    tree.release()
    res.duration = round(time.perf_counter() - started, 3)
    res.stdout, res.stderr = _read(out_path), _read(err_path)
    return res


def shape(res: Outcome, keep_dir: Optional[Path] = None) -> Dict[str, Any]:
    """The reply fields for a finished sync run: head + tail, and the full output's path when anything was cut."""
    stdout, out_cut = clip(res.stdout, HEAD, TAIL)
    stderr, err_cut = clip(res.stderr, ERR_HEAD, ERR_TAIL)
    out: Dict[str, Any] = {"stdout": stdout, "stderr": stderr}
    if out_cut:
        out["stdout_elided"] = out_cut
        out["stdout_path"] = str(res.out_path)
    if err_cut:
        out["stderr_elided"] = err_cut
        out["stderr_path"] = str(res.err_path)
    if res.accounting:
        out["accounting"] = res.accounting
    return out


def discard(res: Outcome, *paths: Optional[Path]) -> None:
    """Remove the run's own temp files, keeping an output file that a reply pointed at."""
    keep = set()
    if len(res.stdout) > HEAD + TAIL:
        keep.add(str(res.out_path))
    if len(res.stderr) > ERR_HEAD + ERR_TAIL:
        keep.add(str(res.err_path))
    for p in [res.out_path, res.err_path, *paths]:
        if p is not None and str(p) not in keep:
            try:
                Path(p).unlink()
            except OSError:
                pass


def timeout_detail(res: Outcome, timeout_seconds: float) -> str:
    """The 504's text: what was killed, the last of what it printed, and where the rest is."""
    tail = (res.stdout or "")[-2000:]
    err_tail = (res.stderr or "")[-1000:]
    parts = [f"run_script timed out after {timeout_seconds:g}s; ended {res.killed} process(es) in its tree"]
    if tail.strip():
        parts.append("last output:\n" + tail)
    if err_tail.strip():
        parts.append("last errors:\n" + err_tail)
    parts.append(f"full output: {res.out_path}")
    return "\n".join(parts)


def sweep(folder: Path, now: Optional[float] = None, keep_seconds: float = KEEP_OUTPUT_SECONDS) -> int:
    """Old sync scratch (kept outputs, scripts a crash left behind) goes after two days. Only this module's own files."""
    now = time.time() if now is None else now
    n = 0
    try:
        entries = list(Path(folder).glob("run-*"))
    except OSError:
        return 0
    for p in entries:
        try:
            if now - p.stat().st_mtime > keep_seconds:
                p.unlink()
                n += 1
        except OSError:
            pass
    return n
