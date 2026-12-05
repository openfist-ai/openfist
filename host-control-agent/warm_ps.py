"""warm_ps.py -- A9 (REQUIREMENTS 11ek): a warm PowerShell for small sync scripts, opt-in with run_script `warm: true`.

A cold powershell.exe costs about 300 ms before the first line of a script runs (desk-pc, 2026-11-28: p50 299 ms for
`Write-Output 1`, against 34 ms for cmd, 76 ms for python and 4 ms for a call that spawns nothing). A warm host is a
powershell.exe that is already running; it runs each script in a fresh runspace (about 8 ms) and keeps the cold path's
meaning, which was probed case by case before this was written:

- the script is still a FILE with the cold path's exit-rule trailer, plus `exit 0` at the end, run as `& <file>`. A
  bare AddScript loses `exit N`; run as a file it keeps it, and the explicit `exit 0` makes a normal end 0 whatever a
  native command left in $LASTEXITCODE -- exactly what `powershell -File` reports;
- a fresh runspace per script: no variable, function or $LASTEXITCODE survives into the next one;
- the environment, [Environment]::CurrentDirectory and [Console]::Out/Error are process-wide, so the host puts them
  back after each script;
- output goes, line by line, to the same .out/.err files the cold path uses (a timeout keeps what was printed):
  Write-Host and warnings on stdout as the console shows them, errors and native stderr on stderr;
- the agent talks to the host over two named pipes (requests in, answers out). Pipe handles are not inherited, so
  nothing a script starts can read a request or forge an answer; the host's own stdin and stdout are nul;
- each host has its own Job Object, armed only while it runs a script: a timeout ends the host and everything in its
  tree (the next call gets a new host), the agent dying mid-script ends it too, and what a finished script left
  running on purpose survives, as it does cold. A host is retired after RECYCLE_AFTER scripts;
- `[Environment]::Exit(N)` ends the host, and N is the script's exit code -- as it is cold;
- the file is parsed before it runs: a parse error is exit 1 with the errors on stderr and nothing run, as cold.

Not warm, by design: a standard-user run (it needs its own token), anything but Windows PowerShell, and scripts that
use the console host itself (`$host.`, `Read-Host`, `SetShouldExit`), which a hosted runspace does not have. A busy or
broken pool falls back to the cold path; the reply's `warm` says which ran.
"""
from __future__ import annotations

import json
import os
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import proc_tree
    import script_exec
    from quiet_spawn import quiet_popen
except ImportError:  # pragma: no cover - imported as a package in some tests
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import proc_tree  # noqa: E402
    import script_exec  # noqa: E402
    from quiet_spawn import quiet_popen  # noqa: E402

RECYCLE_AFTER = 200
START_SECONDS = 20.0
COLD_ONLY = re.compile(r"\$host\b|\bRead-Host\b|SetShouldExit|\[Console\]::(Read|ReadLine|ReadKey|KeyAvailable)\b", re.I)
# A top-level `return` ends the script without the closing `exit 0`, and the host would then read whatever a native
# command left in $LASTEXITCODE where -File says 0. Rare in a small script; such a script simply runs cold.
TOP_LEVEL_RETURN = re.compile(r"(?m)^[ \t]*return\b", re.I)
WARM_END = "\nexit 0\n"

HOST_PS = r'''# OpenFist warm PowerShell host (A9, warm_ps.py writes this file; do not edit it here)
param([string]$PipeName)
$utf8 = New-Object System.Text.UTF8Encoding($false)
$inPipe = New-Object System.IO.Pipes.NamedPipeServerStream(($PipeName + '-in'), [System.IO.Pipes.PipeDirection]::In, 1)
$outPipe = New-Object System.IO.Pipes.NamedPipeServerStream(($PipeName + '-out'), [System.IO.Pipes.PipeDirection]::Out, 1)
$inPipe.WaitForConnection(); $outPipe.WaitForConnection()
$reader = New-Object System.IO.StreamReader($inPipe, $utf8)
$writer = New-Object System.IO.StreamWriter($outPipe, $utf8); $writer.AutoFlush = $true
$pristine = @{}
foreach ($e in [Environment]::GetEnvironmentVariables().GetEnumerator()) { $pristine[[string]$e.Key] = [string]$e.Value }
$startDir = [Environment]::CurrentDirectory
$inner = @'
param($__ofScript, $__ofOut, $__ofErr)
& $__ofScript *>&1 | ForEach-Object {
  if ($_ -is [System.Management.Automation.ErrorRecord]) {
    if ([string]$_.FullyQualifiedErrorId -like 'NativeCommandError*') { $__ofErr.WriteLine($_.ToString()) }
    else { $__ofErr.WriteLine(($_ | Out-String -Width 4096).TrimEnd()) }
  }
  elseif ($_ -is [System.Management.Automation.WarningRecord]) { $__ofOut.WriteLine('WARNING: ' + $_.Message) }
  elseif ($_ -is [System.Management.Automation.VerboseRecord]) { $__ofOut.WriteLine('VERBOSE: ' + $_.Message) }
  elseif ($_ -is [System.Management.Automation.DebugRecord]) { $__ofOut.WriteLine('DEBUG: ' + $_.Message) }
  else { $_ }
} | Out-String -Stream -Width 4096 | ForEach-Object { $__ofOut.WriteLine($_) }
$LASTEXITCODE
'@
$writer.WriteLine('{"ready":true,"pid":' + $PID + '}')
while ($true) {
  $line = $reader.ReadLine()
  if ($line -eq $null) { break }
  try { $req = $line | ConvertFrom-Json } catch { continue }
  $code = $null; $why = ''
  $o = $null; $e2 = $null; $rs = $null; $ps = $null
  $oldOut = [Console]::Out; $oldErr = [Console]::Error
  try {
    $o = New-Object System.IO.StreamWriter([string]$req.out, $false, $utf8); $o.AutoFlush = $true
    $e2 = New-Object System.IO.StreamWriter([string]$req.err, $false, $utf8); $e2.AutoFlush = $true
    [Console]::SetOut($o); [Console]::SetError($e2)
    [Environment]::CurrentDirectory = [string]$req.cwd
    $tokens = $null; $bad = $null
    $null = [System.Management.Automation.Language.Parser]::ParseFile([string]$req.script, [ref]$tokens, [ref]$bad)
    if ($bad -and $bad.Count) {                    # cold: the parse errors on stderr, exit 1, nothing run
      foreach ($pe in $bad) { $e2.WriteLine($pe.ToString()) }
      $code = 1
    } else {
      $rs = [runspacefactory]::CreateRunspace(); $rs.Open()
      $null = $rs.SessionStateProxy.Path.SetLocation([string]$req.cwd)
      $ps = [powershell]::Create(); $ps.Runspace = $rs
      $null = $ps.AddScript($inner).AddArgument([string]$req.script).AddArgument($o).AddArgument($e2)
      $res = $ps.Invoke()
      foreach ($r in $ps.Streams.Error) { $e2.WriteLine(($r | Out-String -Width 4096).TrimEnd()) }
      $code = $res | Select-Object -Last 1
    }
  } catch {
    $ex = $_.Exception; while ($ex.InnerException) { $ex = $ex.InnerException }
    try { $e2.WriteLine($ex.Message) } catch { }
    $code = 1; $why = $ex.GetType().Name
  } finally {
    [Console]::SetOut($oldOut); [Console]::SetError($oldErr)
    if ($ps) { $ps.Dispose() }
    if ($rs) { $rs.Dispose() }
    if ($o) { $o.Dispose() }
    if ($e2) { $e2.Dispose() }
    foreach ($k in @([Environment]::GetEnvironmentVariables().Keys)) {
      if (-not $pristine.ContainsKey([string]$k)) { [Environment]::SetEnvironmentVariable([string]$k, $null) }
    }
    foreach ($k in $pristine.Keys) {
      if ([Environment]::GetEnvironmentVariable($k) -ne $pristine[$k]) { [Environment]::SetEnvironmentVariable($k, $pristine[$k]) }
    }
    [Environment]::CurrentDirectory = $startDir
  }
  if ($code -eq $null) { $code = 0 }
  $writer.WriteLine((@{ id = [string]$req.id; exit_code = [int]$code; error = $why } | ConvertTo-Json -Compress))
}
'''


def _windows() -> bool:
    return os.name == "nt"


def eligible(script: str, language: str, *, standard: bool) -> str:
    """'' when this script may run warm, else why not (the reply says it)."""
    if not _windows():
        return "warm hosts are Windows PowerShell only"
    if language != "powershell":
        return f"warm hosts run Windows PowerShell, not {language}"
    if standard:
        return "a standard-user run needs its own token, so it runs cold"
    m = COLD_ONLY.search(script or "")
    if m:
        return f"the script uses the console host ({m.group(0)}), which a warm host does not have"
    if TOP_LEVEL_RETURN.search(script or ""):
        return "a line starting with `return` could end the script before its exit code is set, so it runs cold"
    return ""


def write_warm_script(script: str, folder: Path, stem: str) -> Path:
    """The cold path's file (BOM, exit-rule trailer) plus `exit 0`: a normal end is 0, as under -File."""
    text, enc = script_exec.script_text("powershell", script)
    path = Path(folder) / f"{stem}.ps1"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding=enc, newline="") as f:
        f.write(text + WARM_END)
    return path


class Host:
    """One warm powershell.exe, its Job Object and its two pipes."""

    def __init__(self, folder: Path, n: int) -> None:
        self.folder, self.n, self.uses, self.dead, self.error = Path(folder), n, 0, False, ""
        self.name = f"openfist-warm-{os.getpid()}-{n}-{secrets.token_hex(6)}"
        self.answers: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        self.tree: Any = None
        self.proc: Any = None
        self._in: Any = None
        self._out: Any = None

    def start(self) -> bool:
        script = self.folder / "warm-host.ps1"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            want = HOST_PS.encode("utf-8-sig")
            if not script.exists() or script.read_bytes() != want:
                script.write_bytes(want)
            log = open(self.folder / f"warm-host-{self.n}.log", "ab")
            self.tree = proc_tree.Tree(None, kill_on_close=True)
            try:
                self.proc = quiet_popen(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                         str(script), "-PipeName", self.name], cwd=str(self.folder), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=log, **proc_tree.spawn_flags())
            finally:
                log.close()
            self.tree.attach(self.proc.pid)
            proc_tree.resume(self.proc.pid)
            deadline = time.time() + START_SECONDS
            self._in = self._open(r"\\.\pipe\%s-in" % self.name, "wb", deadline)
            self._out = self._open(r"\\.\pipe\%s-out" % self.name, "rb", deadline)
            threading.Thread(target=self._read_answers, name=f"warm-host-{self.n}", daemon=True).start()
            hello = self.answers.get(timeout=max(0.1, deadline - time.time()))
            if not (hello and hello.get("ready")):
                raise RuntimeError(f"no hello from the warm host: {hello}")
            self.tree.arm(False)                             # idle: nothing it ran is ended if the agent goes away
            return True
        except Exception as exc:  # noqa: BLE001 - a host that cannot start means "run cold", never an error
            self.error = f"{type(exc).__name__}: {exc}"[:300]
            self.close(kill=True)
            return False

    def _open(self, path: str, mode: str, deadline: float) -> Any:
        last: Optional[Exception] = None
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                raise RuntimeError(f"the warm host exited with {self.proc.returncode} before its pipes opened")
            try:
                return open(path, mode, buffering=0)
            except OSError as exc:                         # not created yet, or busy for a moment
                last = exc
                time.sleep(0.02)
        raise TimeoutError(f"{path}: {last}")

    def _read_answers(self) -> None:
        buf = b""
        try:
            while True:
                chunk = self._out.read(65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        self.answers.put(json.loads(line.decode("utf-8-sig").strip()))
                    except ValueError:
                        continue
        except (OSError, ValueError):
            pass
        self.answers.put(None)                              # the host is gone

    def run(self, script_path: Path, cwd: str, timeout: float, out_path: Path, err_path: Path) -> "script_exec.Outcome":
        res = script_exec.Outcome()
        res.out_path, res.err_path, res.tree = Path(out_path), Path(err_path), True
        began = time.perf_counter()
        rid = secrets.token_hex(6)
        self.uses += 1
        self.tree.arm(True)                                 # while it runs, the agent dying ends it (as cold)
        try:
            self._in.write((json.dumps({"id": rid, "script": str(script_path), "cwd": cwd, "out": str(out_path),
                                        "err": str(err_path)}) + "\n").encode("utf-8"))
            ans = self.answers.get(timeout=max(0.1, float(timeout)))
            while ans is not None and ans.get("id") != rid:  # never another request's answer
                ans = self.answers.get(timeout=max(0.1, float(timeout) - (time.perf_counter() - began)))
        except queue.Empty:
            res.timed_out = True
            res.killed = self.tree.kill()
            self.dead = True
            ans = None
        except OSError as exc:                              # the pipe broke: the host is gone
            self.dead, self.error, ans = True, f"OSError: {exc}", None
        if not res.timed_out:
            if ans is None:                                 # it ended mid-script: [Environment]::Exit(N), or a crash
                self.dead = True
                try:
                    res.returncode = self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    res.killed = self.tree.kill()
                    res.returncode = 1
            else:
                res.returncode = int(ans.get("exit_code", 1))
                self.tree.arm(False)
        res.duration = round(time.perf_counter() - began, 3)
        res.stdout, res.stderr = script_exec._read(out_path), script_exec._read(err_path)
        return res

    def close(self, kill: bool = False) -> None:
        for f in (self._in, self._out):
            try:
                if f is not None:
                    f.close()
            except OSError:
                pass
        if self.tree is not None:
            if kill:
                self.tree.kill()
            elif self.proc is not None:
                try:
                    self.proc.wait(timeout=5)                # its pipe closed: it leaves its loop
                except subprocess.TimeoutExpired:
                    self.tree.kill()
            self.tree.release()                             # what its scripts left running keeps running
            self.tree = None
        self.dead = True


class Pool:
    """Up to `size` warm hosts; one script at a time each. `run` returns None when no host is free (run cold)."""

    def __init__(self, folder: Path, size: Optional[int] = None) -> None:
        self.folder = Path(folder)
        self.size = size if size is not None else int(os.getenv("OPENFIST_WARM_HOSTS", "2") or 0)
        self.lock = threading.Lock()
        self.idle: List[Host] = []
        self.busy = 0
        self.made = 0
        self.last_error = ""

    def _take(self) -> Optional[Host]:
        with self.lock:
            while self.idle:
                h = self.idle.pop()
                if not h.dead and h.proc is not None and h.proc.poll() is None:
                    self.busy += 1
                    return h
                h.close(kill=True)
            if self.busy >= self.size:
                return None
            self.busy += 1
            self.made += 1
            n = self.made
        h = Host(self.folder, n)
        if h.start():
            return h
        with self.lock:
            self.busy -= 1
            self.last_error = h.error
        return None

    def _give_back(self, h: Host) -> None:
        with self.lock:
            self.busy -= 1
            if h.dead or h.uses >= RECYCLE_AFTER:
                retire = True
            else:
                retire = False
                self.idle.append(h)
        if retire:
            h.close(kill=h.dead)

    def run(self, script_path: Path, cwd: str, timeout: float, out_path: Path, err_path: Path) -> Optional["script_exec.Outcome"]:
        if self.size <= 0 or not _windows():
            return None
        h = self._take()
        if h is None:
            return None
        try:
            return h.run(script_path, cwd, timeout, out_path, err_path)
        finally:
            self._give_back(h)

    def status(self) -> Dict[str, Any]:
        with self.lock:
            return {"size": self.size, "idle": len(self.idle), "busy": self.busy, "started": self.made, "last_error": self.last_error}

    def close(self) -> None:
        with self.lock:
            hosts, self.idle = self.idle, []
        for h in hosts:
            h.close()
