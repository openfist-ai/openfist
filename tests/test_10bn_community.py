"""10bn PS3 and PS4: a report a tester can post with nothing of theirs in it, and the pages that ask for it."""
import json
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts" / "bench"))

import gpu_report as G  # noqa: E402
import run_bench as RB  # noqa: E402

COMMAND = "python scripts/pyruntime.py run scripts/bench/run_bench.py --gpu-report"
PREPUSH_SCANS = (".github/ISSUE_TEMPLATE/*.yml",)
TEMPLATES = {p.stem: p.read_text(encoding="utf-8") for p in (REPO / ".github" / "ISSUE_TEMPLATE").glob("*.yml")}
PRIVATE = r"Joan at JOANS-PC, C:\Users\joan\of, /home/joan/of, \\nas\share, 203.0.113.20, joan@example.com, aa:bb:cc:dd:ee:ff"


def _page(facts):
    rows = [{"task": "sheets.sort", "passed": True, "timed_out": False, "wall_s": 2.5, "llm_calls": 1, "completion_tokens": 9,
             "final_response": PRIVATE, "trace": [PRIVATE], "checks": [{"detail": PRIVATE}]}]
    return G.page(G.build(facts, rows, ["JOANS-PC", "joan"], "2027-01-01"))


def test_nothing_personal_gets_into_the_report_whatever_field_carries_it():
    text = _page({**{k: PRIVATE for k, _ in G.FIELDS}, "host": PRIVATE})
    for secret in ("joan", "nas", "203.0.113", "aa:bb", "example.com", "users", "/home"):
        assert secret not in text.lower(), secret
    assert "`sheets.sort` | yes | 2.5 | 1" in text


def test_what_a_report_is_for_stays_readable():
    facts = {"gpu": "NVIDIA GeForce RTX 4070", "driver": "32.0.15.7688", "os": "Windows 11 (10.0.26300, AMD64)", "model": "gemma4:26b",
             "vram_gb": 12.0, "write_tps": 41.5, "openfist": "7ebaaae of 2026-12-31", "ram_gb": 31.9}
    text = _page(facts)
    for value in facts.values():
        assert str(value) in text
    assert G.GONE not in text and "1 of 1 tasks completed" in text
    assert json.loads(text.split("```json")[1].split("```")[0])["gpu"] == facts["gpu"]


def test_the_subset_is_harmless_and_scoreable():
    from task_gen import validate_task
    bench = json.loads((REPO / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    chosen = G.tasks(bench)
    assert len(chosen) == len(G.SUBSET) == 10
    for t in chosen:
        assert t["id"].split(".")[0] in ("info", "files", "sheets", "fresh", "artifact") and t["class"] != "desktop_control"
        assert not validate_task(t, None) and not t.get("teardown") and not t.get("setup")


def test_a_tasks_paths_work_on_this_system_and_the_others(monkeypatch):
    goal = r"Sort {bench_dir}\a b and {bench_dir}\in\x-1.csv by 5\day"
    monkeypatch.setattr(RB.os, "sep", "/")
    assert RB.sub(goal, "/t") == r"Sort /t/a b and /t/in/x-1.csv by 5\day"
    monkeypatch.setattr(RB.os, "sep", "\\")
    assert RB.sub(goal, r"C:\t") == r"Sort C:\t\a b and C:\t\in\x-1.csv by 5\day"


def test_speed_is_read_from_the_model_server_and_a_missing_one_is_said():
    calls = []

    def post(url, body, _timeout):
        calls.append(body)
        return {"load_duration": 3e9, "prompt_eval_count": 1000, "prompt_eval_duration": 5e8, "eval_count": 200, "eval_duration": 4e9}

    got = G.speed("m:1", {"num_ctx": 4096}, post, "http://x", lambda _u: {"models": [{"name": "m:1", "size": 10, "size_vram": 7}]})
    assert (got["load_s"], got["read_tps"], got["write_tps"], got["on_card_percent"]) == (3.0, 2000.0, 50.0, 70)
    assert all(c["options"]["num_ctx"] == 4096 for c in calls)      # the settings OpenFist runs with

    def refused(*_a):
        raise OSError(r"cannot reach C:\Users\joan")

    gone = G.speed("m:1", {}, refused, "http://x", lambda _u: {})
    assert "write_tps" not in gone and "joan" not in gone["speed_error"] and "did not answer" in gone["speed_error"]


def test_the_card_comes_from_the_host_agents_own_reader(monkeypatch):
    monkeypatch.setitem(sys.modules, "gpu_any", type("X", (), {"read": staticmethod(lambda run: {"gpus": [
        {"name": "Small", "total_mb": 2048, "used_mb": 0, "vendor": "intel", "source": "other"},
        {"name": "Big", "total_mb": 16384, "used_mb": 1024, "vendor": "nvidia", "source": "nvidia-smi"}]})}))
    got = G.card(lambda argv, _t: "591.44\n")
    assert (got["gpu"], got["vram_gb"], got["driver"], got["vendor"]) == ("Big (one of 2)", 16.0, "591.44", "nvidia")


@pytest.mark.parametrize("name", ["bug", "gpu-compat", "benchmark", "model", "feature"])
def test_each_issue_form_is_one_github_accepts(name):
    text = TEMPLATES[name]       # read as text: the test environment has no YAML reader
    head, body = text.split("\nbody:\n", 1)
    assert re.search(r"(?m)^name: \S", head) and re.search(r"(?m)^description: \S", head) and "\t" not in text
    fields = re.split(r"(?m)^  - type: ", body)[1:]
    ids = []
    for f in fields:
        if f.startswith("markdown"):
            assert re.search(r"(?m)^      value: \S", f) and "    id:" not in f
        else:
            assert re.match(r"(input|textarea|dropdown|checkboxes)\n", f) and re.search(r"(?m)^      label: \S", f), f
            ids += re.findall(r"(?m)^    id: ([a-z-]+)$", f)
    assert ids and len(ids) == len(set(ids)) == sum(not f.startswith("markdown") for f in fields)
    for plain in re.findall(r"(?m)^\s*(?:- )?[a-z_]+: ([^\"|\[\n].*)$", text):
        assert ": " not in plain and " #" not in plain, plain        # unquoted, these end or break a YAML value
    about = (REPO / "docs" / "github-about.md").read_text(encoding="utf-8")
    labels = re.findall(r'"([^"]+)"', (re.search(r"(?m)^labels: \[(.*)\]$", head) or [None, ""])[1])
    assert set(labels) <= set(re.findall(r"(?m)^\| `([^`]+)` \|", about))      # a label GitHub lacks is dropped in silence


def test_the_report_is_asked_for_with_the_command_that_writes_it():
    source = (REPO / "scripts" / "bench" / "run_bench.py").read_text(encoding="utf-8")
    assert '"--gpu-report"' in source and G.FILE_IT.endswith("template=gpu-compat.yml")
    for where in ("CONTRIBUTING.md", "docs/testers-wanted.md", ".github/ISSUE_TEMPLATE/gpu-compat.yml"):
        assert COMMAND in (REPO / where).read_text(encoding="utf-8"), where


def test_the_pages_are_tracked_and_their_links_land():
    ignore = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {"!ROADMAP.md", "!docs/testers-wanted.md"} <= set(ignore)       # *.md is ignored
    for page in ("ROADMAP.md", "CONTRIBUTING.md"):
        for link in re.findall(r"\]\((?!http)([^)#]+)(?:#[^)]*)?\)", (REPO / page).read_text(encoding="utf-8")):
            assert (REPO / link).exists(), (page, link)
    assert "## Test it on your graphics card" in (REPO / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "blank_issues_enabled: false" in TEMPLATES["config"]
