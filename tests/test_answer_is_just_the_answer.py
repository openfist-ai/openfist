"""11df -- Alex, 2026-10-04: "Clean up the answer outputs to just contain the answer. I don't want any debug or test
info in there anymore." The criteria block ("Results: 2/2 criteria met", the ✅ lines) and the collapsed execution
trace are gone from the reply by default; they stay in the run record and come back with OPENFIST_SHOW_RUN_DETAILS=true.
Never hidden: why a run was blocked, and that a run could not be confirmed.
"""
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import run_render as R  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
OK = {"mappings": [{"criterion": "Provide a direct, verifiable response", "satisfied": True}, {"criterion": "Goal satisfied: x", "satisfied": True}], "unmet": []}
TRACE = [{"ok": True, "summary": "tool=fleet ok"}, {"ok": True, "summary": "step two"}]


def test_a_clean_run_is_only_the_answer(monkeypatch):
    monkeypatch.delenv("OPENFIST_SHOW_RUN_DETAILS", raising=False)
    text = R.compose_evidence_backed_response("Devin keeps roughly $500,000 after tax.", OK, TRACE)
    assert text == "Devin keeps roughly $500,000 after tax."
    for noise in ("Results:", "criteria met", "Execution trace", "<details>", "Goal satisfied", "---", "✅"):
        assert noise not in text, noise


def test_a_blocked_or_unconfirmed_run_still_says_so_in_one_plain_line(monkeypatch):
    monkeypatch.delenv("OPENFIST_SHOW_RUN_DETAILS", raising=False)
    text = R.compose_evidence_backed_response("I couldn't make that song.", {"mappings": [{"criterion": "c", "satisfied": False}], "unmet": ["no music backend is configured"]}, TRACE)
    assert text == "I couldn't make that song.\n\n> **Blocked:** no music backend is configured"
    text = R.compose_evidence_backed_response("Here it is.", {"mappings": [{"criterion": "c", "satisfied": False}], "unmet": []}, TRACE)
    assert text == "Here it is.\n\n> **Not confirmed:** I could not verify that this worked. Say **work on it** and I'll keep at it in the background."
    assert R.compose_evidence_backed_response("", OK, []) == "Done."


def test_the_details_come_back_only_when_asked_for(monkeypatch):
    monkeypatch.setenv("OPENFIST_SHOW_RUN_DETAILS", "true")
    text = R.compose_evidence_backed_response("Answer.", OK, TRACE)
    assert "**Results: 2/2 criteria met**" in text and "Execution trace (2/2 steps succeeded)" in text and "`fleet` ok" in text


def test_the_wordy_summaries_are_plain():
    assert "Executed desktop.open_and_type" not in MAIN and 'f"Typed into {_app}. It now reads: {typed_preview}"' in MAIN
    assert "Your documents don't cover this" not in io.open(REPO / "openfist-service" / "document_knowledge.py", encoding="utf-8").read()
    assert "New model families still arrive" not in io.open(REPO / "openfist-service" / "catalog_refresh.py", encoding="utf-8").read()
