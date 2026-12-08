"""11fs / PLAN 10at row D, first sub-batch (D1): using Claude is a permission, and his words naming Claude reach it.

Runs 564, 565 and 568 (2026-12-06): "Using your connection to Claude via API recursively improve yourself",
"Leveraging Claude, resume the full implementation plan", "Work on this by leveraging Claude: ..." -- none reached the
cloud lane; only "use the cloud for this:" at the start of a message did.
"""
from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import cloud_lane  # noqa: E402
import permissions as P  # noqa: E402


@pytest.mark.parametrize("goal,rest", [
    ("Using your connection to Claude via API recursively improve yourself", "recursively improve yourself"),
    ("Leveraging Claude, resume the full implementation plan in progress.", "resume the full implementation plan in progress."),
    ("Work on this by leveraging Claude: Resume implementation of the features.", "Work on this: Resume implementation of the features."),
    ("summarize the release notes, using Claude", "summarize the release notes"),
    ("with Claude: write the changelog", "write the changelog"),
])
def test_his_words_naming_claude_reach_the_cloud_lane(goal, rest):
    assert cloud_lane.split_request(goal) == (rest, "anthropic")


@pytest.mark.parametrize("goal", [
    "what is Claude?", "tell me about Anthropic's new model", "open claude.ai in the browser",
    "add my anthropic key", "the claude code docs say hooks are cheap",
])
def test_talking_about_claude_is_not_asking_to_use_it(goal):
    assert cloud_lane.split_request(goal)[1] == "", goal


def test_the_old_cloud_words_still_work():
    assert cloud_lane.split_request("use the cloud for this: plan my week") == ("plan my week", "cloud")
    assert cloud_lane.split_request("ask claude what a monad is") == ("what a monad is", "anthropic")


def test_cloud_is_the_seventh_category_with_the_same_four_answers(tmp_path):
    d = tmp_path / "p.db"
    assert "cloud" in P.CATEGORIES and len(P.CATEGORIES) == 7
    parsed = P.parse_request("always allow using Claude")
    assert (parsed["op"], parsed["category"], parsed["decision"]) == ("set", "cloud", "always")
    assert P.parse_request("never let OpenFist use Claude")["decision"] == "never"
    assert P.set_decision(d, "cloud", "never", "never use Claude")
    assert P.get(d, "cloud")["decision"] == "never"


def test_the_door_decides(tmp_path, monkeypatch):
    d = tmp_path / "p.db"
    monkeypatch.setenv("OPENFIST_CLOUD_DAILY_BUDGET_USD", "10")
    # nothing stored: his own words go; an attended offer asks; unattended work waits in the tray
    assert P.cloud_decision(d, attended=True, own_words=True) == "go"
    assert P.cloud_decision(d, attended=True) == "ask"
    assert P.cloud_decision(d, attended=False) == "wait"
    # always: goes on its own within the budget, asks again past it
    P.set_decision(d, "cloud", "always", "always allow using Claude")
    assert P.cloud_decision(d, attended=False, spent_today_usd=2.0, cost_usd=0.5) == "go"
    assert P.cloud_decision(d, attended=False, spent_today_usd=9.9, cost_usd=0.5) == "wait"
    assert P.cloud_decision(d, attended=True, spent_today_usd=9.9, cost_usd=0.5) == "ask"
    # never: holds even against his own words, and the reply says how to change it
    P.set_decision(d, "cloud", "never", "never use Claude")
    assert P.cloud_decision(d, attended=True, own_words=True) == "never"
    assert "always allow using Claude" in P.cloud_never_reply()


def test_spend_is_counted_per_day_for_the_budget(tmp_path):
    d = tmp_path / "c.db"
    assert cloud_lane.spent_today_usd(d) == 0.0
    cloud_lane._count(d, "anthropic", 400_000, 40_000)
    cloud_lane._count(d, "anthropic", 400_000, 40_000)
    assert cloud_lane.spent_today_usd(d) == pytest.approx(2 * cloud_lane.estimate_usd(400_000, 40_000))
    assert cloud_lane.estimate_usd(4_000_000, 0) == pytest.approx(3.0)


def test_never_is_honoured_before_the_run_reaches_the_lane():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    at = src.index("goal, _cloud_want = cloud_lane.split_request(goal)")
    gate = src.index('permissions.cloud_decision(str(get_memory_db_path()), attended=True, own_words=True) == "never"')
    assert at < gate < src.index("_cloud, _cloud_why = cloud_lane.resolve_provider(")
