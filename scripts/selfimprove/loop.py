"""Drive one self-improvement cycle: triage -> propose -> (bench runs) -> gate -> keep or revert.

Split into two commands on purpose, so the expensive part (running the bench) stays in the shell
script and this stays a pure, testable decision:

    python scripts/selfimprove/loop.py propose --triage t.json --env-out .env.selfimprove
    python scripts/selfimprove/loop.py gate --before a.json --after b.json --proposals p.json

`gate` exits 0 when the change was kept and 10 when it was reverted, so the caller can branch.
Nothing here writes source code. See openfist-service/self_improve.py for why that boundary exists.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))

import self_improve as si  # noqa: E402

DEFAULT_LEDGER = ROOT / "evaluation" / "self-improve-ledger.json"
DEFAULT_ENV = ROOT / ".env.selfimprove"


def _read_json(path: str) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def cmd_propose(args: argparse.Namespace) -> int:
    triage = _read_json(args.triage)
    findings = triage.get("findings") or []
    ledger = si.Ledger.load(Path(args.ledger))
    settings = ledger.effective_settings()
    proposals = si.propose(findings, settings, max_changes=args.max_changes)

    if not proposals:
        # Not a failure: it means nothing failed *every* repeat in a way the surface can address.
        print("no proposals: nothing is failing deterministically in a way a declared knob can address")
        Path(args.proposals_out).write_text(json.dumps([], indent=2), encoding="utf-8")
        return 0

    candidate, refused = si.apply_proposals(settings, proposals)
    for note in refused:
        print(f"refused: {note}")
    Path(args.env_out).write_text(si.render_env(candidate), encoding="utf-8")
    Path(args.proposals_out).write_text(json.dumps(
        {"proposals": proposals, "refused": refused, "settings_before": settings, "settings_after": candidate},
        indent=2), encoding="utf-8")

    print(f"{len(proposals)} proposal(s):")
    for p in proposals:
        print(f"  {p['knob']}: {p['from']} -> {p['to']}")
        print(f"     because {p['because']}")
    print(f"\nwrote {args.env_out} (restart the stack with it to try the change)")
    return 0


def cmd_gate(args: argparse.Namespace) -> int:
    before, after = _read_json(args.before), _read_json(args.after)
    verdict = si.gate(before, after)
    bundle = _read_json(args.proposals) if args.proposals and Path(args.proposals).is_file() else {}
    proposals = bundle.get("proposals") or []

    ledger = si.Ledger.load(Path(args.ledger))
    entry = ledger.record(
        proposals=proposals,
        verdict=verdict,
        settings_before=bundle.get("settings_before") or {},
        settings_after=bundle.get("settings_after") or {},
        refused=bundle.get("refused") or [],
        label=str(after.get("label") or ""),
    )
    ledger.save()

    env_path = Path(args.env_out)
    if verdict["keep"]:
        env_path.write_text(si.render_env(entry["settings_after"]), encoding="utf-8")
    elif env_path.is_file():
        env_path.unlink()          # reverting means the stack goes back to its committed settings

    print(f"cycle {entry['cycle']}: {verdict['reason']}")
    print(f"  pass count {verdict['before_pass']} -> {verdict['after_pass']}")
    if verdict["fixed"]:
        print(f"  fixed: {', '.join(verdict['fixed'])}")
    if verdict["regressions"]:
        print(f"  regressed: {', '.join(verdict['regressions'])}")
    print(f"  ledger: {args.ledger}")
    return 0 if verdict["keep"] else 10


def cmd_status(args: argparse.Namespace) -> int:
    ledger = si.Ledger.load(Path(args.ledger))
    kept = [e for e in ledger.entries if e.get("verdict", {}).get("keep")]
    print(f"{len(ledger.entries)} cycle(s), {len(kept)} kept")
    for entry in ledger.entries[-args.limit:]:
        mark = "kept    " if entry["verdict"].get("keep") else "reverted"
        knobs = ", ".join(f"{p['knob']} {p['from']}->{p['to']}" for p in entry.get("proposals") or []) or "(no change)"
        print(f"  #{entry['cycle']:>3} {mark} {knobs}")
        print(f"       {entry['verdict'].get('reason')}")
    print("\neffective surface:")
    for name, value in sorted(ledger.effective_settings().items()):
        print(f"  {name}={value}")
    return 0


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="One bounded self-improvement cycle.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("propose", help="turn a triage report into bounded knob changes")
    p.add_argument("--triage", required=True, help="triage.py --json output")
    p.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    p.add_argument("--env-out", default=str(DEFAULT_ENV))
    p.add_argument("--proposals-out", default=str(ROOT / "evaluation" / "self-improve-proposals.json"))
    p.add_argument("--max-changes", type=int, default=si.MAX_CHANGES_PER_CYCLE)
    p.set_defaults(func=cmd_propose)

    g = sub.add_parser("gate", help="keep the change only if nothing that passed now fails")
    g.add_argument("--before", required=True)
    g.add_argument("--after", required=True)
    g.add_argument("--proposals", default=str(ROOT / "evaluation" / "self-improve-proposals.json"))
    g.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    g.add_argument("--env-out", default=str(DEFAULT_ENV))
    g.set_defaults(func=cmd_gate)

    s = sub.add_parser("status", help="what the loop has changed so far, and why")
    s.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    s.add_argument("--limit", type=int, default=10)
    s.set_defaults(func=cmd_status)

    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
