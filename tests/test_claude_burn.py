"""10bb TB1-TB3 (REQUIREMENTS 11fy): where a Claude Code session's tokens go, and what the context manager saves.

His direction (2026-12-08): the context manager is the frontline, measured as fewer tokens burned by his Claude Code
sessions for the same work. TB1 is the baseline from his real transcripts (numbers only), TB2 fixes the largest burner
with a before/after by the same method, TB3 is "is openfist saving claude code" against the baseline. The baseline of
2026-12-09 (3 sessions in the install's own repo, 47 calls): the fixed start is ~74k tokens and 85% of the input (58% of the
cost); the Artifact tool alone is ~9.3k tokens of it and was never used, so TB2 switches it off per repo.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_burn as B  # noqa: E402
import claude_context as C  # noqa: E402
from test_claude_context import env  # noqa: E402,F401  (the bound context store, a repo, a home)

SECRET_TEXT = "the owner's private words that must never be kept"


def _call(mid, inp, cw, cr, out, *blocks):
    """One API reply, split over one row per block the way Claude Code writes it (same id, same usage)."""
    usage = {"input_tokens": inp, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": out}
    return [{"type": "assistant", "timestamp": "2026-12-09T01:00:00Z", "message": {"id": mid, "model": "claude-opus-5-5", "usage": usage, "content": [b]}}
            for b in (blocks or ({"type": "text", "text": "ok"},))]


def _use(uid, name, **inp):
    return {"type": "tool_use", "id": uid, "name": name, "input": inp}


def _result(uid, text):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": uid, "content": text}]}}


def _session():
    shape = {"type": "api-request-shape", "shape": {"system": [{"text": "s" * 4000}],
             "tools": [{"name": "Artifact", "description": "a" * 37000}, {"name": "Bash", "description": "b" * 3600}, {"name": "Read", "description": "r" * 1200}]}}
    rows = [shape, {"type": "user", "message": {"content": SECRET_TEXT}}]
    rows += _call("m1", 10, 20000, 0, 50, _use("t1", "Read", file_path="D:/p/REQUIREMENTS.md"), _use("t2", "Bash", command="python -m pytest -q tests"))
    rows += [_result("t1", "R" * 40000), _result("t2", "P" * 4000)]
    rows += _call("m2", 5, 11000, 20000, 40, _use("t3", "Bash", command="python wait.py 2026 done 0"), _use("t4", "Bash", command="cat out.txt"))
    rows += [_result("t3", "W" * 800), _result("t4", "P" * 4000)]                           # t4's output is t2's again
    rows += _call("m3", 5, 2400, 31000, 30)
    rows += [{"type": "system", "subtype": "compact_boundary"}, {"type": "user", "isCompactSummary": True, "message": {"content": "S" * 2000}}]
    rows += _call("m4", 5, 21000, 0, 20, _use("t5", "Read", file_path="D:/p/REQUIREMENTS.md"))
    rows += [_result("t5", "Q" * 8000)]
    rows += [{"type": "user", "message": {"content": [{"type": "image", "source": {"data": "x" * 200000}}, {"type": "text", "text": "look"}]}}]
    rows += _call("m5", 5, 4000, 23000, 10)
    rows += [{"type": "assistant", "isSidechain": True, "message": {"id": "sub1", "usage": {"input_tokens": 9, "output_tokens": 9}, "content": []}}]
    rows += [{"type": "cost-state", "totalCostUSD": 0.42}]
    return rows


def test_tb1_the_breakdown_follows_the_real_usage():
    s = B.burn_session(_session())
    assert s["calls"] == 5 and s["subagent_calls"] == 1                              # split rows are one call; a subagent is apart
    assert s["output_tokens"] == 150 and s["input_tokens"] == 10 + 20000 + 5 + 11000 + 20000 + 5 + 2400 + 31000 + 5 + 21000 + 5 + 4000 + 23000
    assert s["tokens_at_start"] == 20010 and s["compactions"] == 1 and s["prompts"] == 2 and s["cost_usd"] == 0.42
    assert sum(s["burn"].values()) == s["input_tokens"] or abs(sum(s["burn"].values()) - s["input_tokens"]) <= len(B.CATEGORIES)
    assert s["burn"]["records"] > 0 and s["burn"]["logs_tests"] > 0 and s["burn"]["polling"] > 0
    assert s["repeats"] == 1 and s["burn"]["repeated"] > 0                             # the same 4,000 characters twice
    assert s["rereads"] == 1 and s["burn"]["reread"] > 0                               # REQUIREMENTS read again after the compaction
    assert s["added"]["prompts"] < 2000                                                # a screenshot is ~1,600 tokens, not its base64
    assert s["start_parts"]["tools"] == sum(s["tool_tokens"].values()) and s["tool_tokens"]["Artifact"] > 9000
    assert s["tools_used"] == ["Bash", "Read"]
    cost_in = sum(i + 1.25 * w + 0.1 * r for i, w, r in ((10, 20000, 0), (5, 11000, 20000), (5, 2400, 31000), (5, 21000, 0), (5, 4000, 23000)))
    assert abs(s["weighted_tokens"] - (cost_in + 5 * 150)) <= len(B.CATEGORIES)
    assert SECRET_TEXT not in json.dumps(s)                                           # numbers only


def test_tb1_categories_by_target():
    assert B.classify("Bash", "Bash python -m pytest tests/test_x.py") == "logs_tests"
    assert B.classify("Read", "Read D:/openfist/PLAN.md") == "records"
    assert B.classify("PowerShell", "PowerShell Start-Sleep 30; Get-Content evaluation/detached/x.log") == "polling"
    assert B.classify("mcp__openfist__job_wait", "mcp__openfist__job_wait") == "polling"
    assert B.classify("Read", "Read D:/openfist/openfist-service/cloud_lane.py") == "tools"


def test_tb3_summary_and_compare():
    before = B.summarize([B.burn_session(_session())])
    assert before["sessions"] == 1 and before["calls"] == 5 and abs(sum(before["share"].values()) - 100) < 1
    after_rows = [r for r in _session() if not (r.get("type") == "user" and "R" * 100 in json.dumps(r))]
    after = B.summarize([B.burn_session(after_rows)])
    lines = B.compare(before, after)
    assert any(line.startswith("reading REQUIREMENTS/PLAN: ") for line in lines) and B.compare(before, {"calls": 0}) == []


def test_tb2_the_trim_takes_only_never_used_switchable_tools_he_has_not_set():
    s = B.burn_session(_session())
    assert B.unused_tools([s]) == [("Artifact", s["tool_tokens"]["Artifact"])]
    plan = B.trim_plan([s], {})
    assert plan == [{"tool": "Artifact", "key": "enableArtifact", "value": False, "tokens_per_call": s["tool_tokens"]["Artifact"]}]
    assert B.trim_plan([s], {"enableArtifact": True}) == []                           # his own choice stands
    assert B.trim_plan([], {}) == []                                                  # no evidence, no trim
    used = dict(s, tools_used=s["tools_used"] + ["Artifact"])
    assert B.trim_plan([s, used], {}) == []                                           # used once anywhere = kept
    pr = B.projected_saving([s], 9000)
    assert pr == {"calls": 5, "raw_tokens": 45000, "weighted_tokens": round(9000 * (1.25 + 4 * 0.1))}


def test_tb2_connect_trims_disconnect_restores_and_the_baseline_outlives_the_transcript(env):
    repo, home = env["repo"], env["home"]
    folder = home / ".claude" / "projects" / __import__("re").sub(r"[^A-Za-z0-9]", "-", str(repo.resolve()))
    folder.mkdir(parents=True)
    t = folder / "s-old.jsonl"
    t.write_text("\n".join(json.dumps(r) for r in _session()), encoding="utf-8")
    out = C.connect(str(repo))
    sfile = repo / ".claude" / "settings.local.json"
    data = json.loads(sfile.read_text(encoding="utf-8"))
    assert data["enableArtifact"] is False and "hooks" in data and out["trimmed"][0]["tool"] == "Artifact"
    m = C.measure(str(repo))
    assert m["burn"]["before"]["calls"] == 5 and m["burn"]["trimmed"][0]["projected"]["calls"] == 5
    assert "Artifact" not in [u["tool"] for u in m["burn"]["unused_tools"]] or m["burn"]["trimmed"]
    # Claude Code cleans its transcripts after a month: the numbers stay, the text never was kept
    t.unlink()
    m2 = C.measure(str(repo))
    assert m2["burn"]["before"]["calls"] == 5
    with sqlite3.connect(str(env["state"] / "claude-context.sqlite")) as conn:
        blob = "\n".join(r[0] for r in conn.execute("SELECT numbers FROM burn_sessions"))
    assert SECRET_TEXT not in blob and "R" * 50 not in blob
    # a reconnect keeps the switch; disconnect takes back only what connect wrote
    C.connect(str(repo))
    assert json.loads(sfile.read_text(encoding="utf-8"))["enableArtifact"] is False
    C.disconnect(str(repo))
    assert not sfile.exists() or "enableArtifact" not in json.loads(sfile.read_text(encoding="utf-8"))


def test_tb2_his_own_setting_is_never_touched(env):
    repo, home = env["repo"], env["home"]
    folder = home / ".claude" / "projects" / __import__("re").sub(r"[^A-Za-z0-9]", "-", str(repo.resolve()))
    folder.mkdir(parents=True)
    (folder / "s.jsonl").write_text("\n".join(json.dumps(r) for r in _session()), encoding="utf-8")
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.local.json").write_text(json.dumps({"enableArtifact": True}), encoding="utf-8")
    assert C.connect(str(repo))["trimmed"] == []
    C.disconnect(str(repo))
    assert json.loads((repo / ".claude" / "settings.local.json").read_text(encoding="utf-8")) == {"enableArtifact": True}


def test_tb3_the_reply_names_the_baseline_the_change_and_the_trim():
    import claude_code_lane as L
    s = B.burn_session(_session())
    burn = {"before": B.summarize([s]), "after": B.summarize([s]), "compare": ["reading REQUIREMENTS/PLAN: 100 -> 10 tokens per call (-90%)"],
            "unused_tools": [{"tool": "Artifact", "tokens_per_call": 9250}, {"tool": "Workflow", "tokens_per_call": 1400}],
            "trimmed": [{"tool": "Artifact", "key": "enableArtifact", "value": False, "tokens_per_call": 9250, "projected": B.projected_saving([s], 9250)}]}
    text = "\n".join(L.burn_lines(burn))
    assert "Baseline: 1 session(s), 5 calls" in text and "After connecting:" in text and "Per call, after against the baseline" in text
    assert "Trimmed: the Artifact tool is off in this repo" in text and "9,250 tokens fewer on every call" in text
    assert "Never used here and still in every call: Workflow (1,400 tokens)" in text and SECRET_TEXT not in text
