"""job_wrapper.py -- a detached job writes down how it ended (wishlist W1: F1, F8).

Before W1 a detached job's exit code lived only in the Popen object of the agent process that started it. After an
agent restart nobody could ask any more: of 1,928 recorded jobs, three that had ended said `exit_code: null`, and one
said 4294967295 where its log ended in `BUILD EXIT 0`. On the standard-user path no Popen was kept at all.

So the job reports itself. The agent starts this wrapper, not the script; the wrapper

  1. puts the script in a Job Object named after the job (proc_tree), BEFORE the script runs a single line, so
     everything it starts belongs to the job and `Stop-Process -Id <pid>` on the wrapper ends the whole tree
     (kill-on-close is armed while the script runs);
  2. waits for it;
  3. writes `job-<id>.exit` -- exit code, end time, CPU seconds, peak memory -- and only then lets the job go,
     disarming kill-on-close so a process the script meant to leave running (a server, an app) survives.

If the exit file cannot be written (a standard user's job in a folder only the agent may write), the same facts go
to the end of the job's log on one marked line, which the agent also reads. The wrapper prints nothing else: the log
is the script's own output, as before.

W2.2: right after the script is in its tree the wrapper also writes `job-<id>.start` (the script's pid, its creation
time and, on POSIX, its process group), so `job_kill` can end the tree where there is no Job Object to find by name.

Usage: python job_wrapper.py --exit <path> --name <job object name> -- <argv...>
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import proc_tree  # noqa: E402
from quiet_spawn import quiet_popen  # noqa: E402

EXIT_MARK = "[openfist-job-exit]"


def parse(argv: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"exit": "", "name": "", "command": []}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            out["command"] = list(argv[i + 1:])
            break
        if a in ("--exit", "--name") and i + 1 < len(argv):
            out[a[2:]] = argv[i + 1]
            i += 2
            continue
        i += 1
    if not out["command"]:
        raise SystemExit("job_wrapper: nothing to run (expected -- <argv...>)")
    return out


def write_exit(path: Optional[str], data: Dict[str, Any]) -> bool:
    if not path:
        return False
    target = Path(path)
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(str(tmp), str(target))
        return True
    except OSError:
        return False


def main(argv: Optional[List[str]] = None) -> int:
    args = parse(list(sys.argv[1:] if argv is None else argv))
    started = time.time()
    tree = proc_tree.Tree(args["name"] or None, kill_on_close=True)
    try:
        # stdout/stderr named explicitly: the wrapper's own are the job's log, and on Windows a child only gets a
        # non-console handle when Popen is told to pass it
        child = quiet_popen(args["command"], stdin=subprocess.DEVNULL, stdout=1, stderr=2, **proc_tree.spawn_flags())
    except OSError as exc:
        print(f"job could not start: {exc}", flush=True)
        data = {"exit_code": 127, "ended": time.time(), "started": started, "error": str(exc)[:300]}
        if not write_exit(args["exit"], data):
            print(EXIT_MARK + " " + json.dumps(data), flush=True)
        tree.release()
        return 127
    attached = tree.attach(child.pid)
    proc_tree.resume(child.pid)
    if args["exit"]:
        start = {"child_pid": child.pid, "child_created": proc_tree.creation_time(child.pid), "wrapper_pid": os.getpid(),
                 "job_name": args["name"], "tree": bool(attached)}
        if os.name != "nt":
            try:
                start["pgid"] = os.getpgid(child.pid)
            except OSError:
                pass
        write_exit(str(Path(args["exit"]).with_suffix(".start")), start)
    code = child.wait()
    data = {"exit_code": int(code), "ended": round(time.time(), 3), "started": round(started, 3), "child_pid": child.pid,
            "wrapper_pid": os.getpid(), "tree": bool(attached)}
    data.update(tree.accounting())
    if not attached and tree.error:
        data["tree_error"] = tree.error[:200]
    written = write_exit(args["exit"], data)
    tree.release()
    if not written:
        print(EXIT_MARK + " " + json.dumps(data), flush=True)
    if os.name == "nt":                              # ExitProcess takes 32 bits; sys.exit wants a C long
        c = int(code) & 0xFFFFFFFF
        return c - (1 << 32) if c > 0x7FFFFFFF else c
    return int(code) & 0xFF


if __name__ == "__main__":
    sys.exit(main())
