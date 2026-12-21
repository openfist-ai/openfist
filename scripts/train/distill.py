r"""T3 (REQUIREMENTS 11fj.22): the distillation pipeline -- status, bench import, export behind the gate, held-out evaluation.

Run on the host PC (the database is the service's, D:\openfist\data\openfist.db by default; inside the container
it is /data/openfist.db):

    python scripts/train/distill.py status
    python scripts/train/distill.py import-bench scripts/bench/results/<stamp>.json     # outcomes; passes count as verified
    python scripts/train/distill.py export --specialist task_step --out training/        # refused below the gate
    python scripts/train/distill.py evaluate --specialist task_step --out training/ --model <student in Ollama>
    python scripts/train/distill.py train --specialist task_step --out training/         # gate, then the trainer if installed
    python scripts/train/trainer.py install                                              # the trainer (his word; multi-GB)

Nothing here trains below the gate, and `evaluate` is what decides promotion: the student must pick the verified
answer's action on the held-out pairs at least OPENFIST_DISTILL_MIN_AGREEMENT (0.9) of the time. GPU work (evaluate,
train) belongs to the night or a free card: run it then.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO = Path(__file__).resolve().parents[2]
sys.path.append(str(Path(__file__).resolve().parent))   # trainer.py, service_db.py, beside this file
import service_db  # noqa: E402
service_db.add_service_path()   # first, so the service's distill wins over this file (inside the container too)
import distill  # noqa: E402


def _db(arg: str) -> Optional[Path]:
    return service_db.find_db(arg)


def _ollama_chat(model: str, messages: List[Dict[str, Any]], url: str) -> str:
    body = json.dumps({"model": model, "messages": messages, "stream": False, "options": {"temperature": 0}}).encode("utf-8")
    req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return str((json.loads(r.read().decode("utf-8")).get("message") or {}).get("content") or "")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="T3: specialists distilled from verified runs")
    ap.add_argument("command", choices=["status", "import-bench", "export", "evaluate", "train"])
    ap.add_argument("results", nargs="?", default="", help="import-bench: a bench results JSON")
    ap.add_argument("--db", default="")
    ap.add_argument("--specialist", default="task_step", choices=list(distill.SPECIALISTS))
    ap.add_argument("--out", default=str(REPO / "training"))
    ap.add_argument("--model", default="", help="evaluate: the student model's name in Ollama")
    ap.add_argument("--ollama", default=os.getenv("OPENFIST_OLLAMA_URL", "http://127.0.0.1:11434"))
    a = ap.parse_args(argv)
    db = _db(a.db)
    if db is None:
        print(service_db.no_db("distill.py " + a.command))
        return 2
    if a.command == "status":
        print(distill.render(distill.status(db)))
        return 0
    if a.command == "import-bench":
        data = json.loads(Path(a.results).read_text(encoding="utf-8"))
        if distill.heldout_report(data):
            print("a held-out bench report is the judge's, never training material: nothing recorded")
            return 3
        got = distill.record_outcomes(db, distill.bench_outcomes(data), "bench", note=Path(a.results).name)
        print(f"{got['passed']} passed bench run(s) marked verified; {got['failed']} failed run(s) recorded (verdict labels)")
        return 0
    if a.command == "export":
        res = distill.export(db, Path(a.out), a.specialist)
        print(json.dumps(res, indent=1))
        return 0 if res["ok"] else 3
    held = Path(a.out) / a.specialist / "holdout.jsonl"
    if a.command == "evaluate":
        if not a.model:
            print("evaluate needs --model (the student, as Ollama names it)")
            return 2
        if not held.is_file():
            print(f"no {held}: export first (it is refused below the gate)")
            return 3
        rows = [json.loads(line) for line in held.read_text(encoding="utf-8").splitlines() if line.strip()]
        res = distill.agreement(rows, lambda msgs: _ollama_chat(a.model, msgs, a.ollama), a.specialist)
        print(json.dumps(res, indent=1))
        return 0 if res["promote"] else 1
    # train
    res = distill.export(db, Path(a.out), a.specialist)
    if not res["ok"]:
        print("the gate is closed: " + res["gate"]["why"] + " -- nothing trains")
        return 3
    import trainer   # scripts/train: the trainer's own folder and record
    rec = trainer.ready()
    if not rec:
        print(f"the gate is open ({res['train']} train / {res['holdout']} held out in {res['dir']}), but the trainer is not installed "
              "here (say \"install the trainer\" in OpenFist, or run python scripts/train/trainer.py install). The data is ready.")
        return 4
    print(f"trainer found ({', '.join(f'{k} {v}' for k, v in (rec.get('packages') or {}).items())}, in .venv-trainer): training is "
          "the next build step (11fj.22.1); the data and the gate are ready in " + res["dir"])
    return 4


if __name__ == "__main__":
    sys.exit(main())
