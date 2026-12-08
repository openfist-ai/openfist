"""11fq CC1 (PLAN 10at part 2): log_digest / file_digest -- OpenFist reads so Claude does not pay to.

Done means (REQUIREMENTS 11fq): `log_digest` on a 50 MB log returns verbatim lines with their numbers (never
paraphrased) plus the path to the whole file; the local model only re-orders by number; a fleet member's log is read
by name through the stack, and an older member's agent (no digest of its own) still answers through its tail.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))
import digest_tools as D  # noqa: E402
import file_tools as FT  # noqa: E402
import tool_specs as TS  # noqa: E402
from job_tools import ToolError  # noqa: E402

TRACE = ["Traceback (most recent call last):",
         '  File "C:\\\\app\\\\server.py", line 88, in handle',
         "    port = bind(addr)",
         "OSError: [WinError 10048] only one usage of each socket address is normally permitted"]


@pytest.fixture()
def files(tmp_path):
    FT.bind(FT.Context(resolve_read=lambda p: Path(p).resolve(), resolve_write=lambda p: Path(p).resolve(),
                       start_job=lambda s: {}, log=lambda line: None))
    D._CTX["llm"] = None
    yield tmp_path
    FT.CTX = None
    D._CTX.update(llm=None, fleet_read=None, this_machine=None)


def big_log(path: Path, mb: int = 50):
    """~mb MB of ordinary lines, one traceback near the middle, one error repeated 400 times, a heartbeat failure late."""
    filler = "2026-12-08T10:00:00Z INFO request served in 12 ms for client 192.0.2.10 path /api/status ok ok ok ok ok\n"
    n_lines = (mb * 1024 * 1024) // len(filler)
    marks = {}
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        n = 0
        for i in range(n_lines):
            n += 1
            if i == n_lines // 2:
                for line in TRACE:
                    f.write(line + "\n")
                    marks.setdefault("trace", n)
                    n += 1
            if i % 1000 == 7 and i < 400 * 1000:
                f.write(f"2026-12-08T10:00:{i % 60:02d}Z ERROR connection refused by 10.0.0.{i % 250}\n")
                marks.setdefault("refused_first", n)
                marks["refused_last"] = n
                n += 1
            if i == n_lines - 50:
                f.write("2026-12-08T22:26:00Z ERROR DS Heartbeat Failing for too long, shutting down\n")
                marks["heartbeat"] = n
                n += 1
            f.write(filler)
    return marks


def lines_of(path: Path):
    return path.read_text(encoding="utf-8").splitlines()


def test_a_50_mb_log_gives_verbatim_numbered_lines_and_the_whole_files_path(files):
    log = files / "server.log"
    marks = big_log(log, 50)
    assert log.stat().st_size > 49 * 1024 * 1024
    out = D.log_digest(D.DigestArgs(path=str(log), rank="search"))
    real = lines_of(log)
    assert out["ok"] and out["whole_file"] == str(log) and out["total_lines"] == len(real)
    text = out["text"]
    # the traceback comes back whole, each line exactly as the file has it, with its number
    t = marks["trace"]
    for k, line in enumerate(TRACE):
        assert f"{t + k}| {line}" in text
        assert real[t + k - 1] == line
    # a message repeated 400 times is ONE entry, with its count and where it was first seen
    assert text.count("ERROR connection refused") == 1
    assert "seen 400 times, first at line " + str(marks["refused_first"]) in text
    # every numbered line in the digest is the file's own line
    for row in text.splitlines():
        if "| " in row and row.split("| ", 1)[0].strip().isdigit():
            n, body = row.split("| ", 1)
            assert real[int(n) - 1] == body
    assert out["seconds"] < 60


def test_the_query_ranks_first_and_tail_mb_keeps_true_line_numbers(files):
    log = files / "s.log"
    marks = big_log(log, 3)
    out = D.log_digest(D.DigestArgs(path=str(log), query="heartbeat", max_lines=10, rank="search"))
    assert out["hits"][0]["start"] <= marks["heartbeat"] <= out["hits"][0]["end"]
    tail = D.log_digest(D.DigestArgs(path=str(log), query="heartbeat", max_lines=10, tail_mb=0.2, rank="search"))
    assert tail["from_line"] > 1 and f"{marks['heartbeat']}| " in tail["text"]
    assert lines_of(log)[marks["heartbeat"] - 1] in tail["text"]


def test_the_model_only_picks_numbers_and_the_text_stays_the_files(files):
    log = files / "m.log"
    log.write_text("ok\nERROR alpha broke\nok\nERROR beta broke\nok\nERROR gamma broke\n", encoding="utf-8")
    D._CTX["llm"] = lambda prompt: "I think 99, then 2 and 0"      # 99 is invented: ignored
    out = D.log_digest(D.DigestArgs(path=str(log), context=0))
    assert out["ranked_by"] == "model"
    order = [h["start"] for h in out["hits"]]
    cand_lines = {2: "alpha", 4: "beta", 6: "gamma"}
    assert len(order) == 3 and set(order) == set(cand_lines)
    for n, word in cand_lines.items():
        assert f"{n}| ERROR {word} broke" in out["text"]
    D._CTX["llm"] = lambda prompt: "no idea"
    again = D.log_digest(D.DigestArgs(path=str(log), context=0))
    assert again["ranked_by"] == "search" and "no usable order" in again["model_skipped"]


def test_search_only_never_asks_the_model(files, monkeypatch):
    monkeypatch.setattr(D, "card_free", lambda: pytest.fail("rank=search must not look at the card"))
    ask, why = D.local_ranker("search")
    assert ask is None and "search only" in why


def test_the_card_is_his_when_he_plays(files, monkeypatch):
    monkeypatch.setattr(D, "card_free", lambda: "the owner is playing; the card is his")
    ask, why = D.local_ranker("auto")
    assert ask is None and "playing" in why


def test_file_digest_finds_the_section_and_its_heading(files):
    md = files / "REQUIREMENTS.md"
    body = ["# Requirements", "", "## 11fp -- something else", "words words", "",
            "### 11fq -- OpenFist as Claude Code's context manager", "Logs are read here, verbatim.", "",
            "### 11fr -- improves itself", "the loop runs"]
    md.write_text("\n".join(body) + "\n", encoding="utf-8")
    out = D.file_digest(D.FileDigestArgs(path=str(md), query="11fq context manager", rank="search", context=1))
    assert "6| ### 11fq -- OpenFist as Claude Code's context manager" in out["text"]
    assert out["hits"][0]["why"] == "heading"
    verbatim = D.file_digest(D.FileDigestArgs(path=str(md), query="verbatim", rank="search", context=0))
    assert "7| Logs are read here, verbatim." in verbatim["text"] and "in section: ### 11fq" in verbatim["text"]


def test_a_missing_file_is_a_404_and_no_path_is_a_400(files):
    with pytest.raises(ToolError) as e:
        D.log_digest(D.DigestArgs(path=str(files / "nope.log")))
    assert e.value.status == 404
    with pytest.raises(ToolError) as e2:
        D.log_digest(D.DigestArgs())
    assert e2.value.status == 400


def test_both_tools_are_typed_read_only_and_in_the_read_profile():
    for name in ("log_digest", "file_digest"):
        assert TS.has(name) and TS.REGISTRY[name].read_only
    main = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert '"log_digest", "file_digest"}' in main and "digest_tools.bind(" in main


def test_a_fleet_members_log_is_read_by_name_and_an_older_agent_answers_through_its_tail(files):
    calls = []

    def reader(machine, tool, args):
        calls.append((machine, tool, dict(args)))
        if tool == "log_digest":
            raise ToolError(400, "Unsupported tool: log_digest")
        return {"ok": True, "path": "C:\\logs\\console.log", "text": "start\nERROR DS Room Heartbeat fail\nend\n"}
    D.bind(fleet_read=reader, this_machine=lambda: "stackpc")
    out = D.log_digest(D.DigestArgs(path="C:\\logs\\console.log", machine="gamebox", rank="search"))
    assert [c[1] for c in calls] == ["log_digest", "file_tail"] and calls[0][0] == "gamebox"
    assert "machine" not in calls[0][2]
    assert out["machine"] == "gamebox" and "2| ERROR DS Room Heartbeat fail" in out["text"]
    calls.clear()
    D.bind(fleet_read=lambda m, t, a: {"ok": True, "text": "digested there"}, this_machine=lambda: "stackpc")
    assert D.log_digest(D.DigestArgs(path="x", machine="gamebox"))["text"] == "digested there"
    # this machine's own name is a local read
    log = files / "here.log"
    log.write_text("ERROR here\n", encoding="utf-8")
    assert D.log_digest(D.DigestArgs(path=str(log), machine="StackPC", rank="search"))["path"] == str(log)


def test_the_stack_reads_a_member_only_with_a_read_tool_and_its_profile(tmp_path, monkeypatch):
    import fleet as F

    class Req:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body
    db = str(tmp_path / "m.db")
    F.upsert(db, "gamebox", "10.0.0.9", 8091, "member-key", "observe_only")
    F._CACHE["at"] = 0.0
    sent = []

    async def post(host, tool, args):
        sent.append((host["url"], host["api_key"], tool, args))
        return 200, {"ok": True, "result": {"text": "1| ERROR x"}}
    F._ROUTE.update(db=lambda: db, member_post=post)
    try:
        def run(body):
            return asyncio.run(F.api_read(Req(body)))
        r = run({"machine": "gamebox", "tool": "run_script", "args": {}})
        assert r.status_code == 400 and not sent
        r = run({"machine": "nobody", "tool": "log_digest", "args": {}})
        assert r.status_code == 404
        r = run({"machine": "gamebox", "tool": "log_digest", "args": {"path": "C:\\logs\\a.log"}})
        assert r.status_code == 200 and sent == [("http://10.0.0.9:8091", "member-key", "log_digest", {"path": "C:\\logs\\a.log"})]
        monkeypatch.setitem(F.PROFILE_TOOLS, "observe_only", set())   # a profile without file_tail
        r = run({"machine": "gamebox", "tool": "file_digest", "args": {}})
        assert r.status_code == 403
    finally:
        F._ROUTE.pop("member_post", None)
