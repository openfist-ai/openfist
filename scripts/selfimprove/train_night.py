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
A night is up to five short rounds, one per fifth of the tests held out: a round is a couple of minutes, and one that ended
is kept, so a game costs the round it interrupts and not the night (12-28: 6 steps of one long run, nothing kept).
Each round leaves an adapter in training/grpo/runs/<stamp>/ with its held-out score beside the base model's, and LU6 (c)'s gate (scripts/train/grpo_gate.py) judges what the nights measured together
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
RUN_MINUTES = 60.0               # all the rounds of one night
ROUND_MINUTES = 12.0             # one round's own limit
MIN_MINUTES = ROUND_MINUTES      # less than this before the window ends is not a round
END_SPARE_MINUTES = 10.0         # done, and the main model loaded back, before the window ends
OVERRUN_MINUTES = 10.0           # past its own time limit by this much, the worker is stopped
LOOK_S = 15.0
KEEP_RUNS = 5                    # one night's rounds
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


def describe(rounds: List[Dict[str, Any]]) -> str:
    """The night in one sentence: every round's held-out scores together, each prompt judged by a model that never saw its test."""
    spent = round(sum(float(r.get("train_seconds") or 0) for r in rounds) / 60)
    n = sum(int((r.get("adapter") or {}).get("n") or 0) for r in rounds)

    def pooled(who: str, answer: str = "") -> Any:
        """The mean over the rounds, each weighted by its prompts; per answer from the rows, which carry the answer."""
        if answer:
            got = [float(x[who]) for r in rounds for x in r.get("rows") or [] if x.get("reference") == answer]
            return round(sum(got) / len(got), 2) if got else None
        parts = [((r.get(who) or {}).get("mean"), int((r.get(who) or {}).get("n") or 0)) for r in rounds]
        return round(sum(m * k for m, k in parts if m is not None) / n, 2) if n else None
    each = [f"{a} {pooled('base', a)} -> {pooled('adapter', a)}" for a in ("PASS", "FAIL") if pooled("base", a) is not None]
    return (f"practised {len(rounds)} round(s), {spent} min; on {n} prompts from tests each round never saw: "
            f"{pooled('base')} -> {pooled('adapter')}" + (f" ({', '.join(each)})" if each else ""))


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
    order = grpo_gate.fold_order(evidence)

    def next_fifth() -> Tuple[int, Dict[str, Any]]:
        """The next fifth with something new to learn from; one too small to hold out never blocks the others."""
        fold, supply = -1, {"ok": False, "closed": True, "why": "has no fifth left"}
        while order:
            fold = order.pop(0)
            supply = export_supply(HOME / "data", loop.quiet_run, fold)
            if supply.get("ok") and ((evidence.get("folds") or {}).get(str(fold)) or {}).get("supply") == supply["sha256"]:
                supply = {"ok": False, "closed": True, "same": True, "why": "nothing new decided by the code since these tests were last held out"}
            elif not supply.get("closed"):
                break
        return fold, supply

    fold, supply = next_fifth()
    if not supply.get("ok"):
        return out("skipped" if supply.get("closed") else "failed", ("" if supply.get("same") else "the supply " if supply.get("closed")
                   else "could not read the supply: ") + str(supply.get("why")))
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
    res: Dict[str, Any] = {}
    stamp = ""
    rounds: List[Dict[str, Any]] = []
    loaded: List[Dict[str, Any]] = []
    began = time.monotonic()
    try:
        loaded = engines.free_card(log)
        while supply.get("ok"):
            stamp = _stamp(HOME / "runs")
            res = _round(engines, trainer, loop, log, stop, stamp, lambda: minutes - (time.monotonic() - began) / 60)
            if res.get("state") != "trained":
                break
            # kept at once: a game in the next round takes nothing back
            evidence = grpo_gate.record(evidence, str(res.get("recipe") or ""), fold, supply["sha256"], stamp, res.get("rows") or [])
            loop._write_state(evidence, EVIDENCE)
            rounds.append(res)
            loop._write_state({"supply": supply["sha256"], "run": stamp, "at": loop._now(), "gate": grpo_gate.judge(evidence), "rounds": [
                {k: v for k, v in r.items() if k != "rows"} for r in rounds]}, STATE)
            if minutes - (time.monotonic() - began) / 60 < MIN_MINUTES:
                break
            fold, supply = next_fifth()
    finally:
        if loaded and not str(res.get("why") or "").startswith("game: "):
            engines.give_back(loaded, log)
    prune_runs(HOME / "runs")
    ended = ""
    if res.get("state") == "stopped":
        ended = f"stopped: {res['why']}"
    elif res.get("state") != "trained":
        ended = str(res.get("why") or "no result")
    if not rounds:
        late = "time limit" in str(res.get("why"))
        return out("yielded" if res.get("state") == "stopped" and not late else "failed", ended + "; nothing kept", run=stamp)
    text = describe(rounds) + "; " + grpo_gate.render(grpo_gate.judge(evidence)) + "; nothing uses it yet"
    return out("trained", text + (f"; round {len(rounds) + 1} {ended}" if ended else ""), run=stamp,
               rounds=[{k: v for k, v in r.items() if k != "rows"} for r in rounds], gate=grpo_gate.judge(evidence))


def _stamp(runs: Path) -> str:
    """This round's folder name; a second later when two rounds start in one second."""
    at = datetime.datetime.now(datetime.timezone.utc)
    while (runs / at.strftime("%Y%m%d-%H%M%S")).exists():
        at += datetime.timedelta(seconds=1)
    return at.strftime("%Y%m%d-%H%M%S")


def _round(engines: Any, trainer: Any, loop: Any, log: Callable[[str], None], stop: Callable[[], str], stamp: str,
           left: Callable[[], float]) -> Dict[str, Any]:
    """One worker run on the exported fifth (the worker's own method: the code's answers taught directly)."""
    folder = HOME / "runs" / stamp
    folder.mkdir(parents=True, exist_ok=True)
    limit = min(ROUND_MINUTES, left())
    cmd = [str(trainer.env_python()), "-B", str(ROOT / "scripts" / "train" / "grpo.py"), "--data", str(HOME / "data"),
           "--model", str(engines.HOME / "models" / MODEL), "--out", str(folder), "--minutes", f"{limit:.1f}"]
    return run_worker(cmd, folder / "worker.log", limit, stop, loop.quiet_popen, log)
