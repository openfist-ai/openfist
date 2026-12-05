"""11fk.2 -- what is IN my files (the plan's open item from §10v), and "open it" after a listing.

The host's `file_contains` reads text, code, Word, Excel, PowerPoint and PDF and answers newest first with where each
matched, bounded and honest about what it skipped; `file_open` opens a document with the PC's own program and never
starts a program or script. The service's `content_find` hears the owner's ways of asking, and "open it" / "open the
second one" picks from the numbered list of the last answer that had one (a name search's or a content search's).
"""
import asyncio
import io
import os
import sys
import time
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))
import content_search as C  # noqa: E402
import file_tools as FT  # noqa: E402
import office_files as O  # noqa: E402
import tool_specs  # noqa: E402
from job_tools import ToolError  # noqa: E402
import content_find as CF  # noqa: E402

HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()


def _touch(p: Path, data, when: float):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    os.utime(p, (when, when))
    return p


@pytest.fixture
def docs(tmp_path):
    now = time.time()
    root = tmp_path / "Documents"
    _touch(root / "notes" / "boiler.txt", "Service visit\nThe boiler   needs a\nnew pressure valve before winter.\n", now - 50)
    _touch(root / "Legal" / "lease.docx", O.docx_bytes(["# Lease", "Any dispute goes to binding Arbitration in King County."]), now - 10)
    _touch(root / "Legal" / "old-lease.txt", "Disputes: arbitration, as agreed.\n", now - 500)
    _touch(root / "money" / "budget.xlsx", O.xlsx_bytes([{"name": "Q3", "rows": [["Item", "Cost"], ["Pressure valve", 180]]}]), now - 30)
    _touch(root / "talks" / "deck.pptx", O.pptx_bytes([{"title": "Winter plan", "bullets": ["replace the pressure valve"]}]), now - 40)
    _touch(root / "bin" / "blob.txt", b"\x00\x01pressure valve\x00", now)          # under a skipped folder name
    _touch(root / "raw.log", b"\x00\x00\x00pressure valve", now - 5)                  # binary-looking: skipped
    _touch(root / "node_modules" / "x.js", "pressure valve", now)
    return root


def test_it_reads_text_word_excel_and_powerpoint_newest_first(docs):
    out = C.search([docs], "pressure valve", C._kinds([]))
    names = [Path(m["path"]).name for m in out["matches"]]
    assert names == ["budget.xlsx", "deck.pptx", "boiler.txt"], names          # newest first; across a line break too
    boiler = out["matches"][-1]
    assert boiler["line"] == 3 and "pressure valve" in boiler["snippet"]
    assert out["skipped"].get("binary") == 1 and out["files_read"] >= 4
    assert not any("node_modules" in m["path"] or "blob" in m["path"] for m in out["matches"])


def test_case_and_spacing_do_not_matter_and_a_folder_hint_narrows(docs):
    out = C.search([docs], "binding arbitration", C._kinds([]))
    assert [Path(m["path"]).name for m in out["matches"]] == ["lease.docx"]
    legal = C.search([docs], "arbitration", C._kinds([]), folder_hint="legal")
    assert [Path(m["path"]).name for m in legal["matches"]] == ["lease.docx", "old-lease.txt"]
    assert C.search([docs], "arbitration", C._kinds(["txt"]))["matches"][0]["path"].endswith("old-lease.txt")


def test_bounded_and_says_so(docs, monkeypatch):
    assert "found 1" in C.search([docs], "pressure valve", C._kinds([]), max_results=1)["stopped_early"]
    assert "read 1 files" in C.search([docs], "nothing like this", C._kinds([]), max_files=1)["stopped_early"]
    ticks = iter(range(0, 1000, 30))
    assert "seconds were up" in C.search([docs], "x y z", C._kinds([]), seconds=40, clock=lambda: next(ticks))["stopped_early"]
    monkeypatch.setattr(C, "MAX_BYTES", 10)
    assert C.search([docs], "pressure valve", C._kinds([]))["skipped"].get("over 25 MB", 0) >= 3


def test_the_walk_keeps_to_its_share_of_the_time(tmp_path):
    """11fk.2 live: 26,312 candidates in his Documents took the whole budget to list before one file was read. The walk
    stops at 40 % of the budget and the files it found are still read."""
    now = time.time()
    for i in range(1200):
        _touch(tmp_path / f"d{i // 100}" / f"n{i}.txt", "zebra valve" if i == 3 else "x", now - i)
    ticks = {"t": 0.0}

    def clock():
        ticks["t"] += 2.5
        return ticks["t"]
    out = C.search([tmp_path], "zebra valve", C._kinds([]), seconds=10, clock=clock)
    assert out["stopped_early"].startswith("the folder walk used its share of the time")
    assert 0 < out["candidates"] < 1200 and out["files_read"] >= 1, "what the walk found is read"


def test_cloud_only_files_are_counted_not_opened(tmp_path, monkeypatch):
    real = os.scandir
    _touch(tmp_path / "local.txt", "zebra valve", time.time())
    _touch(tmp_path / "cloud.txt", "zebra valve", time.time())

    class Entry:
        def __init__(self, e):
            self._e, self.name, self.path = e, e.name, e.path

        def is_dir(self, follow_symlinks=True):
            return self._e.is_dir(follow_symlinks=follow_symlinks)

        def stat(self, follow_symlinks=True):
            st = self._e.stat(follow_symlinks=follow_symlinks)
            attrs = C.CLOUD_ONLY if self.name == "cloud.txt" else 0
            return types.SimpleNamespace(st_mtime=st.st_mtime, st_size=st.st_size, st_file_attributes=attrs)
    monkeypatch.setattr(C.os, "scandir", lambda p: [Entry(e) for e in real(p)])
    out = C.search([tmp_path], "zebra valve", C._kinds([]))
    assert [Path(m["path"]).name for m in out["matches"]] == ["local.txt"] and out["skipped"] == {"only in the cloud": 1}


def test_pdf_read_when_the_agent_has_a_reader_and_said_when_not(tmp_path, monkeypatch):
    _touch(tmp_path / "scan.pdf", b"%PDF-1.4 fake", time.time())
    monkeypatch.setitem(sys.modules, "pypdf", None)
    FT_saved = FT.CTX
    C.configure(lambda names: [tmp_path])
    try:
        out = C.file_contains(C.FileContainsArgs(phrase="invoice 4471"))
        assert out["skipped"] == {"no PDF reader": 1} and "installs itself the next time the agent starts" in out["note"]
        page = types.SimpleNamespace(extract_text=lambda: "Invoice 4471 from Northwind")
        monkeypatch.setitem(sys.modules, "pypdf", types.SimpleNamespace(PdfReader=lambda p: types.SimpleNamespace(pages=[page])))
        out = C.file_contains(C.FileContainsArgs(phrase="invoice 4471"))
        assert [Path(m["path"]).name for m in out["matches"]] == ["scan.pdf"] and "note" not in out
    finally:
        FT.CTX = FT_saved


def test_a_named_folder_goes_through_the_file_plane(tmp_path):
    saved = FT.CTX
    asked = []
    FT.bind(FT.Context(resolve_read=lambda p: asked.append(p) or Path(p), resolve_write=lambda p: Path(p), start_job=lambda s: {}))
    try:
        _touch(tmp_path / "contracts" / "a.txt", "Acme agrees", time.time())
        out = C.file_contains(C.FileContainsArgs(phrase="acme", roots=[str(tmp_path / "contracts")]))
        assert asked == [str(tmp_path / "contracts")] and len(out["matches"]) == 1
        with pytest.raises(ToolError, match="no folder"):
            C.file_contains(C.FileContainsArgs(phrase="acme", roots=[str(tmp_path / "nope")]))
    finally:
        FT.CTX = saved


def test_open_opens_documents_never_programs(tmp_path, monkeypatch):
    saved = FT.CTX
    FT.bind(FT.Context(resolve_read=lambda p: Path(p), resolve_write=lambda p: Path(p), start_job=lambda s: {}))
    opened = []
    monkeypatch.setattr(C, "open_with_default", opened.append)
    try:
        doc = _touch(tmp_path / "lease.docx", b"x", time.time())
        assert C.file_open(C.FileOpenArgs(path=str(doc)))["opened"] == str(doc) and opened == [doc]
        for name in ("setup.exe", "run.ps1", "go.bat", "app.lnk", "x.js"):
            prog = _touch(tmp_path / name, b"x", time.time())
            with pytest.raises(ToolError, match="program or script"):
                C.file_open(C.FileOpenArgs(path=str(prog)))
        with pytest.raises(ToolError, match="no file"):
            C.file_open(C.FileOpenArgs(path=str(tmp_path / "gone.docx")))
        assert opened == [doc]
    finally:
        FT.CTX = saved


def test_registered_profiled_and_gated():
    assert tool_specs.REGISTRY["file_contains"].read_only and not tool_specs.REGISTRY["file_open"].read_only
    w6r = HOST.split("W6_READ_TOOLS = ", 1)[1].split("}", 1)[0]
    w6a = HOST.split("W6_ACT_TOOLS = ", 1)[1].split("}", 1)[0]
    blocked = HOST.split("UNAUTHENTICATED_BLOCKED_TOOLS = ", 1)[1].split("}", 1)[0]
    assert '"file_contains"' in w6r and '"file_open"' in w6a and '"file_open"' in blocked
    assert "content_search.configure(" in HOST and "key_store.path_allowed(CURRENT_KEY.get(), r)" in HOST


# ============================================================================================== the service
@pytest.mark.parametrize("goal,phrase,extra", [
    ("which of my documents mention arbitration?", "arbitration", {}),
    ("Find the files that mention binding arbitration in my Legal folder", "binding arbitration", {"folder_hint": "legal"}),
    ("search my downloads for invoice 4471", "invoice 4471", {"roots": ["downloads"]}),
    ("which pdfs in D:\\contracts mention Acme", "Acme", {"roots": ["D:\\contracts"], "extensions": ["pdf"]}),
    ("show me spreadsheets that contain pressure valve", "pressure valve", {"extensions": ["xlsx", "csv"]}),
    ("find \"quarterly budget\" inside my files", "quarterly budget", {}),
    ("what files talk about the boiler in my documents?", "the boiler", {"roots": ["documents"]}),
    ("find notes about the boiler", "the boiler", {"extensions": ["txt", "md", "docx"]}),
])
def test_the_owner_s_ways_of_asking(goal, phrase, extra):
    p = CF.parse(goal)
    assert p is not None, goal
    assert p["phrase"] == phrase, p
    for k, v in extra.items():
        assert p[k] == v, (k, p)


@pytest.mark.parametrize("goal", ["find my resume pdf in my documents", "find the budget spreadsheet",
                                  "what is the capital of France?", "open notepad", "search the web for boiler valves"])
def test_a_name_search_or_anything_else_is_not_a_content_search(goal):
    assert CF.parse(goal) is None, goal


LISTING = ("**3 files mention \"valve\"** (newest first):\n\n1. `C:\\Users\\alex\\Documents\\budget.xlsx` — modified 2026-11-30\n"
           "   > Pressure valve 180\n2. `C:\\Users\\alex\\Documents\\deck.pptx` — modified 2026-11-29\n"
           "3. `C:\\Users\\alex\\Documents\\boiler.txt` — modified 2026-11-28, line 3\n")
TURNS = [{"role": "user", "content": "which files mention valve"}, {"role": "assistant", "content": LISTING}]


@pytest.mark.parametrize("goal,name", [("open it", "budget.xlsx"), ("open the second one", "deck.pptx"),
                                       ("Open number 3.", "boiler.txt"), ("open the last one", "boiler.txt"),
                                       ("open the 2nd file", "deck.pptx"), ("open that", "budget.xlsx")])
def test_open_it_picks_from_the_last_numbered_list(goal, name):
    wf = CF.compile_content_find(goal, {"file_open", "file_contains"}, TURNS)
    assert wf and wf["workflow"] == "host.file_open" and wf["inputs"]["path"].endswith(name), wf


def test_open_it_with_nothing_listed_is_not_ours_and_out_of_range_asks():
    assert CF.compile_content_find("open it", {"file_open"}, [{"role": "assistant", "content": "Hello!"}]) is None
    wf = CF.compile_content_find("open number 7", {"file_open"}, TURNS)

    class Ports:
        async def execute_tool(self, **kw):
            raise AssertionError("nothing to open")
    out = asyncio.run(CF.run_step(wf["steps"][0], wf, run_id="1", ports=Ports()))
    assert not out["ok"] and "which one" in out["summary"] and "open number 3" in out["summary"]


class Host:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, args))
        return {"ok": True, "result": self.reply}


def test_a_find_answers_with_a_numbered_list_that_open_it_can_use():
    reply = {"ok": True, "phrase": "arbitration", "files_read": 412, "roots_searched": ["C:\\Users\\alex\\Documents"],
             "matches": [{"path": "C:\\Users\\alex\\Documents\\Legal\\lease.docx", "modified": "2026-11-30 09:12", "kind": "docx",
                          "snippet": "…goes to binding Arbitration in King County.", "count": 1},
                         {"path": "C:\\Users\\alex\\Documents\\Legal\\old-lease.txt", "modified": "2025-02-01 10:00", "kind": "txt",
                          "snippet": "Disputes: arbitration, as agreed.", "line": 1, "count": 1}],
             "skipped": {"no PDF reader": 2}, "note": "2 PDF(s) were not read: the agent's PDF reader (pypdf) is not installed yet; it installs itself the next time the agent starts",
             "stopped_early": ""}
    host = Host(reply)
    wf = CF.compile_content_find("which of my documents mention arbitration", {"file_contains", "file_open"})
    out = asyncio.run(CF.run_step(wf["steps"][0], wf, run_id="1", ports=host))
    assert host.calls[0] == ("file_contains", {"phrase": "arbitration", "roots": [], "extensions": [], "max_results": 20, "seconds": 60})
    s = out["summary"]
    assert out["ok"] and s.startswith("**2 files mention \"arbitration\"**") and "read 412" in s
    assert "1. `C:\\Users\\alex\\Documents\\Legal\\lease.docx`" in s and "line 1" in s and "binding Arbitration" in s
    assert "2 no PDF reader" in s and "open it" in s
    assert CF.last_listing([{"role": "assistant", "content": s}])[1].endswith("old-lease.txt")


def test_open_says_which_one_it_opened():
    host = Host({"ok": True, "opened": "C:\\Users\\alex\\Documents\\deck.pptx"})
    wf = CF.compile_content_find("open the second one", {"file_open"}, TURNS)
    out = asyncio.run(CF.run_step(wf["steps"][0], wf, run_id="1", ports=host))
    assert out["ok"] and out["summary"] == "Opened deck.pptx (number 2 of 3)." and host.calls == [("file_open", {"path": "C:\\Users\\alex\\Documents\\deck.pptx"})]


def test_nothing_found_says_what_it_read():
    out = CF.render({"matches": [], "files_read": 37, "roots_searched": ["D:\\contracts"], "skipped": {"over 25 MB": 1},
                     "stopped_early": ""}, {"phrase": "Acme"})
    assert out.startswith("**No file mentions \"Acme\"**: I read 37 file(s) under D:\\contracts.") and "1 over 25 MB" in out


def test_the_service_routes_it_before_a_name_search():
    import openfist_main as mod
    tools = {"file_search", "file_fetch", "file_contains", "file_open"}
    wf = mod.compile_host_fast_path_workflow("which of my documents mention arbitration?", host_tools_set=tools,
                                             capability_preflight={"blocked": False})
    assert wf and wf["workflow"] == "host.content_find"
    wf = mod.compile_host_fast_path_workflow("open the second one", host_tools_set=tools, capability_preflight={"blocked": False},
                                             recent_turns=TURNS)
    assert wf and wf["workflow"] == "host.file_open" and wf["inputs"]["path"].endswith("deck.pptx")
    name = mod.compile_host_fast_path_workflow("find my resume pdf in my documents", host_tools_set=tools, capability_preflight={"blocked": False})
    assert name and name["workflow"] == "host.file_search"
