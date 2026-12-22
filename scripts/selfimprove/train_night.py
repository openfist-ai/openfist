"""10bh LU6 (b): the night's training pass -- scripts/train/grpo.py behind the night's guards.

`loop.py python` runs it last (after the interpreter, the packages and the native venvs), so nothing of the night waits
for it. It starts only when every one of these holds, and says which one did not:

  the switch      OPENFIST_GRPO_NIGHT (on by default; it needs the trainer, which only the owner's words install)
  the parts       the trainer (scripts/train/trainer.py) and the base model (scripts/engines.py fetch, pinned in
                  locks/engines.json) are on this PC: the night downloads neither
  the window      01:30-06:30 on his clock, with time for a useful run before it ends
  the supply      rewards.py's gate is open and the code has decided something new since the last run
  the card        no game of his, not lent, no other session's job

It takes the model runtime's models off the card, trains, and loads them back. His return or his game stops it at once
(the worker ends when its stdin closes; then it is killed), and a game keeps the card: nothing is loaded back into it.
The result is an adapter in training/grpo/runs/<stamp>/ with its held-out score beside the base model's. Each night holds
out another fifth of the tests, and LU6 (c)'s gate (scripts/train/grpo_gate.py) judges what the nights measured together
(evaluation/self-improve/grpo-gate.json). NOTHING USES an adapter, whatever the gate says: serving one is the next step. The
prompts are his own records and stay in the git-ignored training/ folder.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "scripts" / "train", ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

KEY = "OPENFIST_GRPO_NIGHT"
MODEL = "qwen3-1.7b"             # its name in locks/engines.json
HOME = ROOT / "training" / "grpo"
STATE = "grpo.json"              # beside night.json: the last run, and the supply it learned from
EVIDENCE = "grpo-gate.json"     # every night's held-out verdicts, and which fifth of the tests was held out when
WORKER_MARK = "=== openfist grpo: "
RUN_MINUTES = 60.0
MIN_MINUTES = 25.0               # less than this before the window ends is not a run
END_SPARE_MINUTES = 10.0         # done, and the main model loaded back, before the window ends
OVERRUN_MINUTES = 10.0           # past its own time limit by this much, the worker is stopped
GENERATIONS = (8, 4)             # answers per prompt; the second only when the first does not fit on the card
LOOK_S = 15.0
KEEP_RUNS = 3
CONTAINER = "openfist"


def enabled(value: Any) -> bool:
    return str(value or "true").strip().lower() not in ("0", "off", "false", "no")


def minutes_left(now: datetime.datetime, window: Tuple[datetime.time, datetime.time]) -> float:
    """Minutes a run may take now: 0 outside the night window, never past its end."""
    if not window[0] <= now.time() < window[1]:
        return 0.0
    end = now.replace(hour=window[1].hour, minute=window[1].minute, second=0, microsecond=0)
    return max(0.0, min(RUN_MINUTES, (end - now).total_seconds() / 60.0 - END_SPARE_MINUTES))


def export_supply(dest: Path, run: Callable[..., Any], fold: int = 0) -> Dict[str, Any]:
    """rewards.py's export into `dest`, that fifth of the tests held out: where the database is (this disk, or inside the
    service's container)."""
    import service_db
    shutil.rmtree(str(dest), ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    db = service_db.find_db("")
    if db is not None:
        res = run([sys.executable, "-B", str(ROOT / "scripts" / "train" / "rewards.py"), "export", "--db", str(db),
                   "--out", str(dest.parent / "export"), "--fold", str(fold)], capture_output=True, text=True, timeout=300)
        made = dest.parent / "export" / "grpo"
        if res.returncode == 0:
            for f in made.iterdir():
                shutil.copy2(str(f), str(dest / f.name))
            shutil.rmtree(str(dest.parent / "export"), ignore_errors=True)
    else:
        inside = "/tmp/openfist-grpo"
        res = run(["docker", "exec", CONTAINER, "python", "scripts/train/rewards.py", "export", "--out", inside, "--fold", str(fold)],
                  capture_output=True, text=True, timeout=300)
        if res.returncode == 0:
            res = run(["docker", "cp", f"{CONTAINER}:{inside}/grpo/.", str(dest)], capture_output=True, text=True, timeout=300)
            run(["docker", "exec", CONTAINER, "rm", "-rf", inside], capture_output=True, text=True, timeout=60)
    if res.returncode == 3:     # rewards.py's own answer: the gate is closed
        try:
            why = str((json.loads(res.stdout).get("gate") or {}).get("why") or "closed")
        except ValueError:
            why = "closed"
        return {"ok": False, "closed": True, "why": why}
    if res.returncode != 0 or not (dest / "manifest.json").is_file():
        return {"ok": False, "why": ((res.stderr or "") + (res.stdout or "")).strip()[-300:] or f"exit {res.returncode}"}
    return {"ok": True, **json.loads((dest / "manifest.json").read_text(encoding="utf-8"))}


def run_worker(cmd: List[str], log_file: Path, minutes: float, stop: Callable[[], str], popen: Callable[..., Any],
               log: Callable[[str], None], look_s: float = LOOK_S, clock: Callable[[], float] = time.monotonic) -> Dict[str, Any]:
    """The worker to its result line. `stop()` says why it must end now ('' = go on), asked every `look_s`."""
    import subprocess
    result: Dict[str, Any] = {}
    proc = popen(cmd, cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                 encoding="utf-8", errors="replace")

    def read() -> None:
        with open(log_file, "w", encoding="utf-8") as fh:
            for line in proc.stdout:
                fh.write(line)
                fh.flush()
                if line.startswith("[grpo] "):
                    log(line.strip())
                elif line.startswith(WORKER_MARK):
                    try:
                        result.update(json.loads(line[len(WORKER_MARK):]))
                    except ValueError:
                        pass

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    end, why = clock() + (minutes + OVERRUN_MINUTES) * 60, ""
    try:
        while proc.poll() is None:
            why = stop() or ("" if clock() < end else "it ran past its time limit")
            if why:
                break
            try:
                proc.wait(timeout=look_s)
            except subprocess.TimeoutExpired:
                pass
    finally:
        try:
            proc.stdin.close()      # the worker ends itself on this, whatever sits between it and this process
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=30)
    reader.join(timeout=10)
    if why:
        return {"state": "stopped", "why": why}
    return result or {"state": "failed", "why": f"the worker ended without a result (exit {proc.returncode})"}


def prune_runs(runs: Path, keep: int = KEEP_RUNS) -> List[str]:
    """Only folders this step made (their stamp is their name), the oldest first."""
    mine = sorted(p for p in runs.iterdir() if p.is_dir() and len(p.name) == 15 and p.name.replace("-", "").isdigit()) if runs.is_dir() else []
    gone = mine[:-keep] if keep else mine
    for p in gone:
        shutil.rmtree(str(p), ignore_errors=True)
    return [p.name for p in gone]


def describe(res: Dict[str, Any]) -> str:
    base, new = res.get("base") or {}, res.get("adapter") or {}
    text = (f"practised on {res.get('train_prompts')} prompts for {round(float(res.get('train_seconds') or 0) / 60)} min; "
            f"on {new.get('n')} from tests it never saw: {base.get('mean')} -> {new.get('mean')}")
    each = [f"{a} {(base.get('answers') or {}).get(a)} -> {v}" for a, v in (new.get("answers") or {}).items()]
    return text + (f" ({', '.join(each)})" if each else "")


def night_step(loop: Any, log: Callable[[str], None], dry_run: bool = False, yield_to_owner: bool = True,
               now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """One result, never an exception a caller must know: {"state": trained | skipped | dry_run | yielded | failed, "summary"}."""
    def out(state: str, summary: str, **more: Any) -> Dict[str, Any]:
        return {"command": "training", "state": state, "summary": summary[:400], **more}

    import engines
    import grpo_gate
    import trainer
    if not enabled(loop._dotenv_value(KEY) or os.getenv(KEY)):
        return out("skipped", f"training is off ({KEY}=false)")
    if not trainer.ready():
        return out("skipped", "the trainer is not installed (\"install the trainer\")")
    if not engines.status(engines.load_manifest())["models"].get(MODEL):
        return out("skipped", f"the base model is not on this PC (python scripts/engines.py fetch {MODEL})")
    minutes = minutes_left(now or datetime.datetime.now(), engines.NIGHT)
    if minutes < MIN_MINUTES and not dry_run:
        return out("skipped", f"{minutes:.0f} minute(s) left of the night window; a run needs {MIN_MINUTES:.0f}")
    evidence = loop._read_json(str(loop.STATE_DIR / EVIDENCE)) if (loop.STATE_DIR / EVIDENCE).is_file() else {}
    for fold in grpo_gate.fold_order(evidence):     # a fifth too small to hold out never blocks the others
        supply = export_supply(HOME / "data", loop.quiet_run, fold)
        if not supply.get("closed"):
            break
    if not supply.get("ok"):
        return out("skipped" if supply.get("closed") else "failed", ("the supply " if supply.get("closed") else "could not read the supply: ")
                   + str(supply.get("why")))
    if ((evidence.get("folds") or {}).get(str(fold)) or {}).get("supply") == supply["sha256"]:   # the oldest fifth: so all five
        return out("skipped", "nothing new decided by the code since these tests were last held out")
    if dry_run:
        return out("dry_run", f"would train on {supply['train']} prompts and measure on {supply['holdout']}")

    watch = loop.PresenceWatch() if yield_to_owner else None
    looked = [0.0]

    def stop() -> str:
        game = loop.host_game_check()
        if game and not loop.busy_guard.unknown(game):
            return "game: " + game
        if watch is not None and time.monotonic() - looked[0] >= 60:    # its two looks in a row are a minute apart
            looked[0] = time.monotonic()
            if watch.back():
                return watch.why
        return ""

    first = loop.host_game_check()      # before anything moves, "could not tell" is a no
    if first:
        return out("yielded", first)
    try:
        loop.wait_for_quiet(log, give_up_s=loop.QUIET_GIVE_UP_S)
    except loop.Yielded as why:
        return out("yielded", str(why))
    minutes = minutes_left(datetime.datetime.now(), engines.NIGHT) if now is None else minutes   # the wait took some
    if minutes < MIN_MINUTES:
        return out("skipped", "the night window ended while other work ran")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    folder = HOME / "runs" / stamp
    folder.mkdir(parents=True, exist_ok=True)
    res: Dict[str, Any] = {}
    loaded: List[Dict[str, Any]] = []
    try:
        loaded = engines.free_card(log)
        began = time.monotonic()
        for n in GENERATIONS:
            left = minutes - (time.monotonic() - began) / 60
            cmd = [str(trainer.env_python()), "-B", str(ROOT / "scripts" / "train" / "grpo.py"), "--data", str(HOME / "data"),
                   "--model", str(engines.HOME / "models" / MODEL), "--out", str(folder), "--minutes", f"{left:.1f}",
                   "--generations", str(n)]
            res = run_worker(cmd, folder / "worker.log", left, stop, loop.quiet_popen, log)
            if not res.get("oom") or left < MIN_MINUTES:
                break
            log(f"{n} answers a prompt do not fit on the card")
    finally:
        if loaded and not str(res.get("why") or "").startswith("game: "):
            engines.give_back(loaded, log)
    prune_runs(HOME / "runs")
    if res.get("state") == "stopped":
        return out("failed" if "time limit" in res["why"] else "yielded", f"stopped: {res['why']}; nothing kept", run=stamp)
    if res.get("state") != "trained":
        return out("failed", str(res.get("why") or "no result"), run=stamp)
    evidence = grpo_gate.record(evidence, str(res.get("recipe") or ""), fold, supply["sha256"], stamp, res.pop("rows", None) or [])
    loop._write_state(evidence, EVIDENCE)
    res["gate"] = grpo_gate.judge(evidence)
    loop._write_state({"supply": supply["sha256"], "run": stamp, "at": loop._now(), "result": res}, STATE)
    return out("trained", describe(res) + "; " + grpo_gate.render(res["gate"]) + "; nothing uses it yet", run=stamp, result=res)
