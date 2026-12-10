"""Build a fine-tuning corpus from runs that were verified by the *desktop*, not by the model.

PLAN Phase 9. The one rule that decides whether this is worth anything: an example enters the corpus
only when the bench's programmatic checks passed — real files, real window text, real process list.
Training on verifier-accepted runs would teach the model to reproduce its own confident mistakes,
which is the failure mode the whole project has been fighting.

    python scripts/train/harvest.py --results scripts/bench/results/x.json --db data/openfist.db \\
        --out training/sft.jsonl --pairs training/preferences.jsonl

Needs training capture on in the service (on by default since 2026-12-06, REQUIREMENTS 11fr.1;
OPENFIST_LLM_TRAINING_CAPTURE=false turns it off). Transcripts contain whatever was on screen.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

# Only decisions worth imitating. Verdict votes and summaries are not policy.
TRAINABLE_PROFILES = ("step", "planner", "slot_fill")


def load_transcripts(db_path: Path, run_ids: Iterable[str]) -> Dict[str, List[Dict[str, Any]]]:
    ids = [r for r in run_ids if r]
    if not ids:
        return {}
    out: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:   # read-only: closed, not left to the collector
        conn.row_factory = sqlite3.Row
        marks = ",".join("?" for _ in ids)
        try:
            rows = conn.execute(
                f"SELECT run_id, step, call_profile, model, messages, completion FROM llm_transcripts "
                f"WHERE run_id IN ({marks}) ORDER BY id",
                ids,
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
    for row in rows:
        out[str(row["run_id"])].append(dict(row))
    return out


def _verdict_map(results: Dict[str, Any]) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """task -> run_ids that passed the programmatic checks, and task -> run_ids that did not."""
    passed: Dict[str, List[str]] = defaultdict(list)
    failed: Dict[str, List[str]] = defaultdict(list)
    for row in results.get("results", []) or []:
        run_id = str(row.get("run_id") or "")
        if not run_id:
            continue
        (passed if row.get("passed") else failed)[str(row.get("task"))].append(run_id)
    return passed, failed


def build_sft(results: Dict[str, Any], transcripts: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    passed, _ = _verdict_map(results)
    examples: List[Dict[str, Any]] = []
    for task, run_ids in sorted(passed.items()):
        for run_id in run_ids:
            for call in transcripts.get(run_id, []):
                profile = str(call.get("call_profile") or "")
                if profile not in TRAINABLE_PROFILES:
                    continue
                try:
                    messages = json.loads(call["messages"])
                except (json.JSONDecodeError, TypeError):
                    continue
                if not isinstance(messages, list) or not messages:
                    continue
                examples.append({
                    "task": task, "run_id": run_id, "call_profile": profile,
                    "model": call.get("model"),
                    "messages": messages,
                    "completion": call.get("completion") or "",
                    "verified_by": "programmatic_checks",
                })
    return examples


def build_preference_pairs(results: Dict[str, Any], transcripts: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Same task, same call profile, one run that worked and one that did not — chosen vs rejected.

    Pairing on the task rather than on the exact state is coarse, and that is stated rather than
    hidden: it is a useful preference signal, not a claim that the two prompts were identical.
    """
    passed, failed = _verdict_map(results)
    pairs: List[Dict[str, Any]] = []
    for task in sorted(set(passed) & set(failed)):
        good = [c for rid in passed[task] for c in transcripts.get(rid, [])]
        bad = [c for rid in failed[task] for c in transcripts.get(rid, [])]
        for profile in TRAINABLE_PROFILES:
            g = [c for c in good if c.get("call_profile") == profile]
            b = [c for c in bad if c.get("call_profile") == profile]
            for chosen, rejected in zip(g, b):
                try:
                    messages = json.loads(chosen["messages"])
                except (json.JSONDecodeError, TypeError):
                    continue
                pairs.append({
                    "task": task, "call_profile": profile, "messages": messages,
                    "chosen": chosen.get("completion") or "",
                    "rejected": rejected.get("completion") or "",
                    "pairing": "same task, different outcome (states are similar, not identical)",
                })
    return pairs


def write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Harvest verified traces into a training corpus.")
    parser.add_argument("--results", required=True, nargs="+", help="one or more bench results JSON files")
    parser.add_argument("--db", required=True, help="the service SQLite database holding llm_transcripts")
    parser.add_argument("--out", default="training/sft.jsonl")
    parser.add_argument("--pairs", default="training/preferences.jsonl")
    args = parser.parse_args(list(argv) if argv is not None else None)

    db = Path(args.db)
    if not db.is_file():
        print(f"no such database: {db}", file=sys.stderr)
        return 2

    sft: List[Dict[str, Any]] = []
    pairs: List[Dict[str, Any]] = []
    for results_path in args.results:
        results = json.loads(Path(results_path).read_text(encoding="utf-8"))
        run_ids = [str(r.get("run_id") or "") for r in results.get("results", []) or []]
        transcripts = load_transcripts(db, run_ids)
        if not transcripts:
            print(f"{results_path}: no transcripts found — is OPENFIST_LLM_TRAINING_CAPTURE on?")
        sft.extend(build_sft(results, transcripts))
        pairs.extend(build_preference_pairs(results, transcripts))

    write_jsonl(Path(args.out), sft)
    write_jsonl(Path(args.pairs), pairs)
    print(f"{len(sft)} SFT example(s) -> {args.out}")
    print(f"{len(pairs)} preference pair(s) -> {args.pairs}")
    if len(sft) < 200:
        print("\nToo small to train on yet. A LoRA on a few dozen examples memorises them; keep the "
              "nightly loop running until this is in the thousands.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
