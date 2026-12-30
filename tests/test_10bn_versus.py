"""10bn PS2: the same model alone against OpenFist. The plain loop's one gate, its loop on fakes, a fair judge, and a
published page that says where OpenFist lost and nothing about the PC. No model, no host, no desktop."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts" / "bench"))

import plain_agent as PA  # noqa: E402
import run_bench as RB  # noqa: E402
import task_gen  # noqa: E402
import versus as V  # noqa: E402


def test_the_plain_loop_writes_only_in_the_tasks_folder(tmp_path):
    here, out = str(tmp_path / "a.txt"), str(tmp_path.parent / "his.txt")
    ok = [("file_create", {"path": here}), ("file_read", {"path": out}), ("office_write", {"path": here}),
          ("run_script", {"script": f"Remove-Item '{here}'"}), ("run_script", {"script": f"Get-Content '{out}'"}),
          ("run_script", {"script": f"import shutil\nshutil.move(r'{here}', r'{here}2')", "language": "python"}),
          ("media", {"preset": "concat", "inputs": [here, here + "2"], "output": here})]
    for tool, args in ok:
        assert PA.refusal(tool, args, tmp_path) == "", (tool, args)
    no = [("file_create", {"path": out}), ("file_create", {"path": "a.txt"}), ("file_move", {"source": out, "destination": here}),
          ("file_move", {"src": here, "dst": out}), ("folder_create", {"path": str(tmp_path / ".." / "x")}),
          ("media", {"preset": "concat", "inputs": [here, out]}), ("archive", {"paths": [here], "dest": out}),
          ("run_script", {"script": f"Remove-Item '{out}'"}), ("run_script", {"script": "Remove-Item ..\\his.txt"}),
          ("run_script", {"script": "Remove-Item $env:USERPROFILE\\x"}), ("run_script", {"script": "Stop-Process -Name x"}),
          ("run_script", {"script": "reg add HKCU\\x"}), ("run_script", {"script": f"open(r'{out}', 'w')"}),
          ("keyboard_type", {"text": "x"}), ("app_launch", {}), ("job_start", {}), ("office_edit", {}), ("no_such", {})]
    for tool, args in no:
        assert PA.refusal(tool, args, tmp_path), (tool, args)


def test_every_tool_it_is_given_is_a_read_or_guarded():
    given = [t["function"]["name"] for t in PA.tool_list([{"name": n, "description": "d", "input_schema": {}} for n in PA.TYPED])]
    assert len(given) == len(set(given)) and not [n for n in given if n not in PA.READS and n not in PA.WRITES and n != "run_script"]
    assert all(t["function"]["description"] for t in PA.tool_list([]))


class _Host:
    def __init__(self):
        self.sent = []

    def tools(self):
        return []

    def call(self, tool, args, goal, timeout):
        self.sent.append((tool, args))
        return {"ok": False, "error": "gone"} if tool == "file_read" else {"ok": True}


def _say(text="", *calls):
    return {"message": {"content": text, "tool_calls": [{"id": str(i), "function": {"name": n, "arguments": a}} for i, (n, a) in enumerate(calls)]},
            "prompt_eval_count": 100, "eval_count": 10}


def test_the_loop_feeds_results_back_until_the_model_answers(tmp_path):
    host, seen = _Host(), []
    replies = [_say("", ("file_read", {"path": "x"}), ("file_delete", {"path": str(tmp_path.parent / "his")})),
               _say("", ("run_script", {"script": "Get-Date"})), _say("done")]
    r, _wall, late = PA.run("goal", 60, tmp_path, "m", {"num_ctx": 1}, host, chat=lambda body, left: (seen.append(len(body["messages"])), replies.pop(0))[1])
    assert (r["final_response"], r["status"], late) == ("done", "ok", False)
    assert [t for t, _ in host.sent] == ["file_read", "run_script"] and host.sent[1][1]["cwd"] == str(tmp_path)    # the delete never left
    assert seen == [2, 5, 7] and PA.usage(r) == {"calls": 3, "prompt_tokens": 300, "completion_tokens": 30, "refused": 1, "per_phase": {}}
    assert [t["tool_result"]["ok"] for t in r["trace"]] == [False, False, True]


def test_a_model_that_never_ends_or_fails_is_a_failed_row_not_a_crash(tmp_path):
    r, _w, _l = PA.run("g", 60, tmp_path, "m", {}, _Host(), chat=lambda b, t: _say("", ("file_list", {})))
    assert r["status"] == "max_turns" and r["plain"]["calls"] == PA.MAX_TURNS
    def late(_b, _t):
        raise TimeoutError()
    assert PA.run("g", 60, tmp_path, "m", {}, _Host(), chat=late)[2] is True


def test_both_sides_are_judged_on_the_outcome_alone():
    task = {"checks": [{"type": "trace_contains_tool", "tool": "x"}, {"type": "skill_used", "name": "y"}, {"type": "file_exists", "path": "z"}]}
    assert [c["type"] for c in RB.outcome_checks(task)] == ["file_exists"]
    todo = V.tasks(json.loads((REPO / "scripts/bench/tasks.json").read_text(encoding="utf-8"))["tasks"])
    assert all(RB.outcome_checks(t) for t in todo), "a task with no outcome to check cannot be compared"
    assert not [t["id"] for t in todo if t["id"].split(".")[0] in ("desktop", "skills", "remind", "lists", "safety")]
    assert len([t for t in todo if t["id"].startswith("fresh.")]) >= 12
    assert not [p for t in todo for p in task_gen.validate_task(t)]


def _out():
    def row(task, passed, wall, **kw):
        return {"task": task, "class": "c", "rep": 1, "passed": passed, "timed_out": False, "wall_s": wall, "prompt_tokens": 1000, "completion_tokens": 5,
                "llm_calls": 2, "final_response": "C:\\Users\\someone\\secret", "trace": [{"args": "C:\\Users\\someone"}], "checks": [], **kw}
    return {"timestamp": "2027-01-02T00:00:00", "model": "m", "options": {}, "repeats": 1, "stopped": "", "tasks_planned": 3, "saved": "C:\\Users\\someone\\x",
            "peak_mb": {"plain": 20480, "openfist": 20480},
            "sides": {"plain": [row("fresh.a", True, 5), row("files.b", False, 30), row("info.c", True, 4)],
                      "openfist": [row("fresh.a", False, 9), row("files.b", True, 2), row("info.c", True, 12)]}}


class _Bench:
    OPENFIST_URL = ""

    def __init__(self, options=None, stop_at=""):
        self.ran, self.stop_at = [], stop_at
        self.plain_agent = type("P", (), {"service_model": staticmethod(lambda url: ("m", options or {}))})

    def run_suite(self, todo, repeats, timeout, label, away_only, agent, quiet_since, outcome_only):
        assert outcome_only
        task = todo[0]["id"]
        self.ran.append((task, agent))
        if (task, agent) == self.stop_at:
            return {"results": [], "stopped": "the owner is at the PC", "quiet_at": None}
        return {"results": [{"task": task, "passed": True, "timed_out": False, "wall_s": 1.0}], "quiet_at": 1.0}


def test_a_stopped_run_keeps_whole_pairs_and_is_finished_later(tmp_path, monkeypatch):
    monkeypatch.setattr(V, "HERE", tmp_path)
    monkeypatch.setattr(V, "card_mb", lambda: 0)
    todo = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    first = V.run(todo, 1, 5, True, 0, _Bench(stop_at=("b", "openfist")))
    assert first["stopped"] and [r["task"] for r in first["sides"]["plain"]] == ["a"] == [r["task"] for r in first["sides"]["openfist"]]
    again = _Bench()
    done = V.run(todo, 9, 5, True, 0, again, resume=first["saved"])
    assert again.ran == [("b", "plain"), ("b", "openfist"), ("c", "plain"), ("c", "openfist")]
    assert done["stopped"] == "" and done["repeats"] == 1 and [r["task"] for r in done["sides"]["openfist"]] == ["a", "b", "c"]
    with pytest.raises(SystemExit):
        V.run(todo, 1, 5, True, 0, _Bench(options={"temperature": 0}), resume=first["saved"])


def test_the_table_says_where_openfist_lost():
    text = V.table(_out())
    assert "| **All** | **2/3** | **2/3** |" in text
    lost = text.split("Where OpenFist lost")[1]
    assert "`fresh.a`: model alone 1/1, OpenFist 0/1" in lost and "`info.c`: both 1/1, but OpenFist took 12 s against 4 s" in lost and "files.b" not in lost


def test_what_is_published_says_nothing_about_the_pc(tmp_path):
    src, page = tmp_path / "r.json", tmp_path / "B.md"
    src.write_text(json.dumps(_out()), encoding="utf-8")
    page.write_text(f"before\n{V.BEGIN}\nLASTTIME\n{V.END}\nafter\n", encoding="utf-8")
    V.publish(src, page, tmp_path / "raw")
    text, rows = page.read_text(encoding="utf-8"), (tmp_path / "raw" / "2027-01-02-versus.json").read_text(encoding="utf-8")
    assert text.startswith("before\n") and text.endswith("after\n") and "LASTTIME" not in text
    assert "someone" not in text + rows and "Users" not in text + rows and json.loads(rows)["sides"]["plain"][0]["passed"] is True


def test_the_page_keeps_its_method_and_its_losses():
    page = (REPO / "docs/BENCHMARKS.md").read_text(encoding="utf-8")
    for needed in ("--versus", "Desktop tasks are not compared", "home ground", V.BEGIN, V.END):
        assert needed in page, needed
    numbers = page.split(V.BEGIN)[1].split(V.END)[0]
    assert "No full run has been published yet" in numbers or "Where OpenFist lost" in numbers     # never the wins alone
    assert "!docs/BENCHMARKS.md" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
