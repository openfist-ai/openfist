"""10bn PS2: the same model alone and through OpenFist, on the same tasks, one after the other.

`run_bench.py --versus` runs each task by plain_agent (the model in a plain tool loop) and then by OpenFist, judged by
the same code checks on the outcome alone, and saves both. `run_bench.py --publish <that file>` writes the tables into
docs/BENCHMARKS.md and the rows, without any reply or path, into docs/benchmarks/. The prose of that page is by hand.
"""
from __future__ import annotations

import json
import statistics
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FRESH = (HERE / "tasks.fresh.json", HERE / "tasks.fresh2.json")     # a set stops being fresh once a fix was made because of it
PAGE = REPO / "docs" / "BENCHMARKS.md"
RAW = REPO / "docs" / "benchmarks"
BEGIN, END = "<!-- numbers: written by run_bench.py --publish -->", "<!-- /numbers -->"
SIDES = (("plain", "Model alone"), ("openfist", "OpenFist"))
GROUPS = (("fresh", "Fresh: written for this comparison"), ("fresh2", "Fresh, second set: written after the first led to a fix"), ("files", "Files, documents, pictures and PDFs"), ("sheets", "Spreadsheets and Word files"),
          ("sound", "Sound"), ("video", "Video"), ("info", "Questions"), ("browser", "Web pages"), ("artifact", "A script to write"))
# Why a task of the bench is not compared. Everything else in GROUPS is.
LEFT_OUT = {
    "files.name_send": "delivers a file into OpenFist's own chat",
    "info.pc_devices": "its check looks for OpenFist's own headings",
}
KEEP = ("task", "class", "rep", "passed", "timed_out", "wall_s", "tool_calls", "failed_calls", "refused", "asked", "llm_calls",
        "prompt_tokens", "completion_tokens", "status")


def tasks(bench: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    named = {g for g, _ in GROUPS}
    fresh = [t for f in FRESH for t in json.loads(f.read_text(encoding="utf-8"))["tasks"]]
    return fresh + [t for t in bench if t["id"].split(".")[0] in named and t["id"] not in LEFT_OUT]


class Card(threading.Thread):
    """The card's memory in use, every two seconds: the peak while one side works (everything on the card counts)."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.side, self.peak, self.stop = "", {}, threading.Event()  # type: ignore[var-annotated]

    def run(self) -> None:
        while not self.stop.is_set():
            used, side = card_mb(), self.side
            if used and side:
                self.peak[side] = max(used, self.peak.get(side, 0))
            self.stop.wait(2.0)


def card_mb() -> int:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return max(int(x) for x in out.split())
    except Exception:  # noqa: BLE001 - another maker's card: no peak is said
        return 0


def run(todo: List[Dict[str, Any]], repeats: int, agent_timeout: float, away_only: bool, max_minutes: float, bench: Any,
        resume: str = "") -> Dict[str, Any]:
    """Side by side, task by task, so both meet the same minute of the same PC; saved after every pair. `resume`: a
    file a run left unfinished (the owner came back): its pairs stay and only the tasks it lacks run, on the same model."""
    t0, card = time.time(), Card()
    model, options = bench.plain_agent.service_model(bench.OPENFIST_URL)
    path = HERE / "results" / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-versus.json"
    path.parent.mkdir(exist_ok=True)
    out: Dict[str, Any] = {"timestamp": datetime.now(timezone.utc).isoformat(), "model": model, "options": options, "repeats": repeats,
                           "saved": str(path), "sides": {s: [] for s, _ in SIDES}, "stopped": "", "tasks_planned": len(todo)}
    if resume:
        out = json.loads(Path(resume).read_text(encoding="utf-8"))
        if (out["model"], out["options"]) != (model, options):
            raise SystemExit("--resume: that file was measured with another model or other settings; start a new one")
        out.update(stopped="", saved=resume, tasks_planned=len(todo), resumed=int(out.get("resumed") or 0) + 1)
        path, repeats, card.peak = Path(resume), out["repeats"], dict(out.get("peak_mb") or {})
        have = {r["task"] for r in out["sides"]["openfist"]}
        todo = [t for t in todo if t["id"] not in have]
    minutes_before = float(out.get("minutes") or 0)
    card.start()
    quiet: Optional[float] = None
    try:
        for i, task in enumerate(todo, 1):
            if max_minutes and time.time() - t0 > max_minutes * 60:
                out["stopped"] = f"out of time after {i - 1} of {len(todo)} tasks"
                break
            pair: Dict[str, List[Dict[str, Any]]] = {}
            for side, _label in SIDES:
                card.side = side
                rep = bench.run_suite([task], repeats, agent_timeout, "versus", away_only=away_only, agent=side, quiet_since=quiet,
                                      outcome_only=True)
                quiet, pair[side] = rep.get("quiet_at"), rep["results"]
                if rep.get("stopped"):
                    out["stopped"] = rep["stopped"]
                    break
            if out["stopped"]:      # half a pair is not a comparison
                break
            for side, rows in pair.items():
                out["sides"][side] += rows
            out["peak_mb"] = dict(card.peak)
            path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    finally:
        card.stop.set()
    out["minutes"] = round(minutes_before + (time.time() - t0) / 60, 1)
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def numbers(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    walls = [r["wall_s"] for r in rows] or [0]
    total = lambda k: sum(r.get(k) or 0 for r in rows)
    return {"passed": sum(bool(r["passed"]) for r in rows), "runs": len(rows), "median_s": statistics.median(walls), "total_s": sum(walls),
            "tokens": total("prompt_tokens") + total("completion_tokens"), "llm_calls": total("llm_calls"), "failed_calls": total("failed_calls"),
            "asked": total("asked"), "refused": total("refused"), "timeouts": sum(bool(r["timed_out"]) for r in rows)}


def table(out: Dict[str, Any]) -> str:
    """What the page shows: completed, time and tokens for each kind, then the whole, then where OpenFist lost."""
    a, b = out["sides"]["plain"], out["sides"]["openfist"]
    lines = ["| Kind of task | Model alone: completed | OpenFist: completed | Model alone: median s | OpenFist: median s | Model alone: tokens | OpenFist: tokens |",
             "|---|---|---|---|---|---|---|"]

    def line(label: str, x: List[Dict[str, Any]], y: List[Dict[str, Any]], mark: str = "") -> str:
        p, q = numbers(x), numbers(y)
        cells = [label, f"{p['passed']}/{p['runs']}", f"{q['passed']}/{q['runs']}", f"{p['median_s']:.1f}", f"{q['median_s']:.1f}",
                 f"{p['tokens']:,}", f"{q['tokens']:,}"]
        return "| " + " | ".join(f"{mark}{c}{mark}" for c in cells) + " |"

    for key, label in GROUPS:
        x, y = ([r for r in rows if r["task"].split(".")[0] == key] for rows in (a, b))
        if x or y:
            lines.append(line(label, x, y))
    lines.append(line("All", a, b, "**"))
    p, q = numbers(a), numbers(b)
    peak = out.get("peak_mb") or {}
    lines += ["", "| Over all runs | Model alone | OpenFist |", "|---|---|---|"]
    for label, key in (("Model calls", "llm_calls"), ("Tool calls that failed", "failed_calls"), ("Timed out", "timeouts"),
                       ("Times it stopped to ask the owner", "asked"), ("Calls the bench refused (outside the task's folder)", "refused")):
        lines.append(f"| {label} | {p[key]:,} | {q[key]:,} |")
    lines.append(f"| Total time | {p['total_s'] / 60:.1f} min | {q['total_s'] / 60:.1f} min |")
    if peak:
        lines.append(f"| Most graphics memory in use (everything on the card) | {peak.get('plain', 0) / 1024:.1f} GB | {peak.get('openfist', 0) / 1024:.1f} GB |")
    lost = []
    for task in dict.fromkeys(r["task"] for r in a):
        x, y = (numbers([r for r in rows if r["task"] == task]) for rows in (a, b))
        if y["passed"] < x["passed"]:
            lost.append(f"- `{task}`: model alone {x['passed']}/{x['runs']}, OpenFist {y['passed']}/{y['runs']}")
        elif y["passed"] == x["passed"] and y["median_s"] > 1.5 * x["median_s"] and y["median_s"] - x["median_s"] > 2:
            lost.append(f"- `{task}`: both {x['passed']}/{x['runs']}, but OpenFist took {y['median_s']:.0f} s against {x['median_s']:.0f} s")
    return "\n".join(lines + ["", "**Where OpenFist lost** (completed less often, or as often but over 1.5 times slower):", ""] + (lost or ["- nowhere in this run"]))


def raw(out: Dict[str, Any]) -> Dict[str, Any]:
    """The rows as published: no reply, no path, no tool argument, which could say something about the PC."""
    return {"date": out["timestamp"][:10], "model": out["model"], "options": out["options"], "repeats": out["repeats"], "stopped": out["stopped"],
            "tasks_planned": out["tasks_planned"], "minutes": out.get("minutes"), "resumed": out.get("resumed", 0), "peak_mb": out.get("peak_mb"),
            "sides": {s: [{k: r.get(k) for k in KEEP} for r in rows] for s, rows in out["sides"].items()}}


def publish(path: Path, page: Path = PAGE, raw_dir: Path = RAW) -> str:
    out = json.loads(path.read_text(encoding="utf-8"))
    clean = raw(out)
    raw_dir.mkdir(parents=True, exist_ok=True)
    name = f"{clean['date']}-versus.json"
    (raw_dir / name).write_text(json.dumps(clean, indent=1) + "\n", encoding="utf-8", newline="\n")
    text = page.read_text(encoding="utf-8")
    head, rest = text.split(BEGIN, 1)
    _old, tail = rest.split(END, 1)
    n = len({r["task"] for r in clean["sides"]["plain"]})
    said = f"{clean['date']}, `{clean['model']}`, {n} tasks, {clean['repeats']} runs of each on each side. Every run: [`benchmarks/{name}`](benchmarks/{name})."
    page.write_text(f"{head}{BEGIN}\n{said}\n\n{table(out)}\n{END}{tail}", encoding="utf-8", newline="\n")
    return f"{page.name} and {name} written"
