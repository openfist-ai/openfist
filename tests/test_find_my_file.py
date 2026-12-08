"""11bs -- the owner's own files: never a web search, never a guessed path, and a copy on request.

2026-09-18 11:13 PT (runs 212-216). "Find the Alex Doe Resume PDF on my documents in the
resumes* sub directory and send a copy to me" -> browser.search_and_extract -> five strangers'
CVs. "No. This file is on the computer" -> a made-up C:\\Users\\<your_username>\\...\\Curriculum_Vitae.pdf,
scored 1/1 "lookup findings with source evidence" with no tool called. Told the path was not real
-> file_read on the made-up path, then a browser. Told the folder and the name again -- with
source_scope=local_files in its own intake contract -- two more web searches.

Root causes, each pinned:
  * the generic web search claimed any goal starting with a find-verb, disk or not;
  * the host agent's file tools could not read Documents at all (root = host-files);
  * a finding with no source, or a placeholder path, passed the verifier.
"""
import ast
import asyncio
import base64
import io
import os
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402
sys.path.insert(0, str(REPO / "host-control-agent"))
import host_paths  # noqa: E402
import local_files as lf  # noqa: E402

AGENT_SRC = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER_SRC = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
SEARCH_TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}
FILE_TOOLS = SEARCH_TOOLS | {"file_search", "file_fetch"}

GOAL_1 = "Find the Alex Doe Resume PDF on my documents  in the resumes* sub directory and send a copy to me."
GOAL_2 = "No. This file is on the computer, and it’s not an internet search."
GOAL_4 = "You need to find the file. It’s in the Documents directory and in a sub directory with resumes and a PDF file with Alex Doe SDM in the name."
GOAL_5 = "I want you to find it. These links are not the file."


def route(goal, tools=FILE_TOOLS, turns=None):
    wf = mod.compile_host_fast_path_workflow(goal, host_tools_set=set(tools), capability_preflight={"blocked": False},
                                             recent_turns=turns)
    return wf or {}


# --------------------------------------------------------------------------- never the web

@pytest.mark.parametrize("goal", [GOAL_1, GOAL_2, GOAL_4, GOAL_5])
def test_the_incident_goals_never_reach_a_web_search(goal):
    assert mod.extract_generic_web_search_query(goal) is None, goal
    assert route(goal, tools=SEARCH_TOOLS).get("workflow", "") != "browser.search_and_extract", goal


def test_web_lookups_and_web_pictures_still_search():
    assert route("Find the most recent post on the Iran war", tools=SEARCH_TOOLS).get("workflow") == "browser.search_and_extract"
    assert route("show a picture of Jaxon Smith-Njigba", tools=SEARCH_TOOLS).get("workflow") == "browser.search_and_extract"


# --------------------------------------------------------------------------- the sentence is parsed

def test_the_first_sentence_parses_to_the_right_search():
    p = lf.parse_file_search_request(GOAL_1)
    assert p == {"query": "Alex Doe", "extensions": ["pdf"], "folder_hint": "resumes", "roots": ["documents"], "deliver": True}


def test_the_corrected_sentence_parses_too():
    p = lf.parse_file_search_request(GOAL_4)
    assert p["query"] == "Alex Doe SDM" and p["folder_hint"] == "resumes" and p["roots"] == ["documents"]


def test_a_follow_up_reuses_the_last_named_file():
    turns = [{"role": "user", "content": GOAL_1}, {"role": "assistant", "content": "five links"}]
    for follow_up in (GOAL_2, GOAL_5):
        wf = route(follow_up, turns=turns)
        assert wf.get("workflow") == "host.file_search", follow_up
        assert wf["inputs"]["query"] == "Alex Doe" and wf["inputs"]["deliver"] is True
        assert wf["inputs"]["carried_from"].startswith("Find the Alex Doe")


def test_a_follow_up_with_nothing_to_reuse_goes_to_the_planner_not_the_web():
    assert route(GOAL_5, turns=[]) == {}
    assert mod.extract_generic_web_search_query(GOAL_5) is None


def test_the_workflow_shape():
    wf = route(GOAL_1)
    assert wf["workflow"] == "host.file_search" and wf["evidence"] == "captured"
    assert [s["tool"] for s in wf["steps"]] == ["file_search", "__deliver_host_file__"]
    assert wf["steps"][0]["capture"] == {"read_back_key": "file_search"}
    assert wf["steps"][1]["when"] == {"context_present": "file_search.matches"}
    assert [s["tool"] for s in route("find my tax return 2025 pdf in downloads")["steps"]] == ["file_search"]


def test_without_the_host_tool_the_planner_gets_it_not_the_web():
    assert route(GOAL_1, tools=SEARCH_TOOLS) == {}


def test_it_is_registered_and_shipped():
    assert "host.file_search" in mod.HOST_WORKFLOW_REGISTRY
    assert "COPY local_files.py /app/local_files.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()


# --------------------------------------------------------------------------- guessed paths

def test_a_placeholder_path_is_not_a_finding():
    assert lf.answer_has_placeholder_path("I found it at: `C:\\Users\\<your_username>\\Documents\\resumes\\x.pdf` (or similar path)")
    assert not lf.answer_has_placeholder_path("C:\\Users\\alex\\Documents\\resumes\\Alex Doe SDM.pdf")
    name, gap, replacement = lf.lookup_evidence_gate("C:\\Users\\<your_username>\\x.pdf", "information_lookup", [], False)
    assert name == "placeholder_gate" and "placeholder" in gap and replacement


def test_a_lookup_that_consulted_nothing_is_not_a_finding():
    name, gap, _ = lf.lookup_evidence_gate("The file is in your Documents folder.", "information_lookup", [], False)
    assert name == "evidence_gate"
    ok_trace = [{"action": "run_tool", "tool": "file_search", "tool_result": {"ok": True}}]
    assert lf.lookup_evidence_gate("Found it.", "information_lookup", ok_trace, False)[0] == ""
    assert lf.lookup_evidence_gate("Found it.", "information_lookup", [], True)[0] == "", "a captured fast path is its own evidence"
    assert lf.lookup_evidence_gate("hello", "general", [], False)[0] == ""


def test_the_gate_runs_in_run_agent_beside_the_other_ground_truth_gates():
    gates = io.open(REPO / "openfist-service" / "response_gates.py", encoding="utf-8").read()
    assert "lookup_evidence_gate(final_response, goal_type, trace, fast_path_used)" in gates
    src = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    idx = src.index("final_response, _gate_gaps = apply_response_gates(")
    assert "_artifact_gaps = list(_artifact_gaps) + _gate_gaps" in src[idx:idx + 700]


# --------------------------------------------------------------------------- the host tool

def _agent_file_tools(tmp_home: Path, file_root: Path):
    """Compile the agent's file_search / file_fetch out of the real source against a temp home."""
    tree = ast.parse(AGENT_SRC)
    wanted = {"readable_roots", "resolve_readable_path", "_pick_search_roots", "handle_file_search", "handle_file_fetch",
              "caller_path", "_caller_abs_path"}                                   # 10aw LR3/LR4: the one path door
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    consts = [n for n in tree.body if isinstance(n, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id in {"_STANDARD_USER_FOLDERS", "_SEARCH_SKIP_DIR_NAMES", "FILE_FETCH_MAX_BYTES",
                                              "FILE_SEARCH_TIME_BUDGET_SECONDS"} for t in n.targets)]
    module = ast.Module(body=consts + nodes, type_ignores=[])
    ast.fix_missing_locations(module)

    class HTTPException(Exception):
        def __init__(self, status_code=0, detail=""):
            super().__init__(detail)
            self.status_code, self.detail = status_code, detail

    def resolve_host_file_path(value):
        p = (file_root / str(value)).resolve()
        if file_root not in p.parents and p != file_root:
            raise HTTPException(400, "outside root")
        return p

    ns = {"os": os, "re": __import__("re"), "time": time, "base64": base64, "Path": Path, "List": list, "Dict": dict,
          "Any": object, "HTTPException": HTTPException, "HOST_FILE_ROOT": file_root, "HOST_ALLOWED_ABSOLUTE_PATHS": [],
          "resolve_host_file_path": resolve_host_file_path, "Optional": __import__("typing").Optional, "host_paths": host_paths,
          "_INSTALL_ROOT": file_root, "running_on_windows": lambda: os.name == "nt"}
    real_home = Path.home
    Path.home = staticmethod(lambda: tmp_home)  # type: ignore[assignment]
    try:
        exec(compile(module, "<agent>", "exec"), ns)
    finally:
        Path.home = real_home  # type: ignore[assignment]
    # readable_roots calls Path.home() at call time; patch for the duration of the tests that use it.
    return ns, HTTPException


@pytest.fixture
def agent(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Documents" / "Resumes 2026").mkdir(parents=True)
    (home / "Documents" / "Resumes 2026" / "Alex Doe SDM.pdf").write_bytes(b"%PDF-1.4 resume")
    (home / "Documents" / "Resumes 2026" / "Alex Doe SDM.docx").write_bytes(b"docx")
    (home / "Documents" / "Alex Doe notes.txt").write_text("notes")
    (home / "Downloads").mkdir()
    (home / "Downloads" / "alex doe old resume.pdf").write_bytes(b"%PDF old")
    (home / "AppData" / "Local").mkdir(parents=True)
    (home / "AppData" / "Local" / "Alex Doe cache.pdf").write_bytes(b"skip me")
    (home / "Secret").mkdir()
    (home / "Secret" / "Alex Doe private.pdf").write_bytes(b"not a standard folder")
    root = tmp_path / "host-files"
    root.mkdir()
    ns, exc = _agent_file_tools(home, root)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.delenv("OPENFIST_HOST_READABLE_ROOTS", raising=False)
    return ns, exc, home, root


def test_file_search_finds_the_resume_by_name_words_extension_and_folder(agent):
    ns, _, home, _ = agent
    out = ns["handle_file_search"]({"query": "Alex Doe", "extensions": ["pdf"], "folder_hint": "resumes", "roots": ["documents"]})
    assert out["ok"] and out["count"] == 1
    assert out["matches"][0]["path"] == str(home / "Documents" / "Resumes 2026" / "Alex Doe SDM.pdf")
    assert out["roots_searched"] == [str((home / "Documents").resolve())]


def test_file_search_is_case_insensitive_and_newest_first(agent):
    ns, _, home, _ = agent
    old = home / "Downloads" / "alex doe old resume.pdf"
    os.utime(old, (time.time() - 86400 * 30, time.time() - 86400 * 30))
    out = ns["handle_file_search"]({"query": "alex DOE", "extensions": ["pdf"]})
    names = [m["name"] for m in out["matches"]]
    assert names[0] == "Alex Doe SDM.pdf" and "alex doe old resume.pdf" in names


def test_file_search_skips_appdata_and_non_standard_folders(agent):
    ns, _, _, _ = agent
    out = ns["handle_file_search"]({"query": "Alex Doe"})
    names = {m["name"] for m in out["matches"]}
    assert "Alex Doe cache.pdf" not in names, "AppData is not the owner's documents"
    assert "Alex Doe private.pdf" not in names, "only the standard folders are readable by default"


def test_extra_roots_come_from_the_environment(agent, monkeypatch):
    ns, _, home, _ = agent
    monkeypatch.setenv("OPENFIST_HOST_READABLE_ROOTS", str(home / "Secret"))
    out = ns["handle_file_search"]({"query": "Alex Doe private"})
    assert [m["name"] for m in out["matches"]] == ["Alex Doe private.pdf"]


def test_file_search_requires_a_query(agent):
    ns, exc, _, _ = agent
    with pytest.raises(exc):
        ns["handle_file_search"]({"query": "  *  "})


def test_file_fetch_returns_the_bytes_of_a_readable_file_only(agent):
    ns, exc, home, _ = agent
    out = ns["handle_file_fetch"]({"path": str(home / "Documents" / "Resumes 2026" / "Alex Doe SDM.pdf")})
    assert out["ok"] and base64.b64decode(out["content_base64"]) == b"%PDF-1.4 resume"
    assert out["mime_type"] == "application/pdf" and out["name"] == "Alex Doe SDM.pdf"
    with pytest.raises(exc):
        ns["handle_file_fetch"]({"path": str(home / "Secret" / "Alex Doe private.pdf")})


def test_the_tools_are_read_only_and_reach_the_runner():
    for name in ("file_search", "file_fetch"):
        assert f'    "{name}",' in AGENT_SRC
        assert f'if tool == "{name}":' in AGENT_SRC
        assert name in RUNNER_SRC
    assert 'ALWAYS_ALLOWED_HOST_TOOLS = {"file_search", "file_fetch", "folder_scan", "record_start", "record_status", "record_stop", "fleet_browse"}' in RUNNER_SRC
    assert "parse_allowed_host_tools() | ALWAYS_ALLOWED_HOST_TOOLS" in RUNNER_SRC
    search_src = AGENT_SRC[AGENT_SRC.index("def handle_file_search"):AGENT_SRC.index("def handle_file_fetch")]
    for forbidden in ("write_", "unlink", "rmtree", "rename", "shutil"):
        assert forbidden not in search_src
    fetch_src = AGENT_SRC[AGENT_SRC.index("def handle_file_fetch"):AGENT_SRC.index("def handle_folder_create")]
    assert "read_bytes()" in fetch_src and "write" not in fetch_src


# --------------------------------------------------------------------------- the delivery

def test_delivery_fetches_the_best_match_and_writes_it_to_the_workspace():
    calls = []

    async def execute_tool(tool, args, timeout_seconds):
        calls.append((tool, args))
        return {"ok": True, "result": {"result": {"ok": True, "name": "Alex Doe SDM.pdf", "bytes": 15, "mime_type": "application/pdf",
                                                  "content_base64": base64.b64encode(b"%PDF-1.4 resume").decode()}}}

    async def write(rel, b64):
        calls.append(("write", rel, len(b64)))
        return {"ok": True}

    ctx = {"file_search": {"matches": [{"path": "C:\\Users\\alex\\Documents\\Resumes 2026\\Alex Doe SDM.pdf", "name": "Alex Doe SDM.pdf"}]}}
    out = asyncio.run(lf.deliver_host_file(ctx, execute_tool=execute_tool, unwrap=mod.unwrap_runner_tool_payload,
                                           workspace_write_base64=write, download_path_for=lambda p: f"/api/artifacts/download?path={p}"))
    assert out["ok"] and out["workspace_path"] == "deliveries/Alex Doe SDM.pdf"
    assert out["url"].endswith("deliveries/Alex Doe SDM.pdf")
    assert calls[0] == ("file_fetch", {"path": "C:\\Users\\alex\\Documents\\Resumes 2026\\Alex Doe SDM.pdf"})
    assert calls[1][0] == "write"


def test_the_answer_names_the_file_the_copy_and_where_it_looked():
    wf = route(GOAL_1)
    ctx = {"file_search": {"matches": [{"path": "C:\\Users\\alex\\Documents\\Resumes 2026\\Alex Doe SDM.pdf", "bytes": 15, "modified": "2026-09-01T10:00:00"}],
                           "count": 1, "roots_searched": ["C:\\Users\\alex\\Documents"]},
           "delivery": {"ok": True, "name": "Alex Doe SDM.pdf", "url": "/api/artifacts/download?path=deliveries/Alex%20Reed%20SDM.pdf",
                        "bytes": 15, "source_path": "C:\\Users\\alex\\Documents\\Resumes 2026\\Alex Doe SDM.pdf"}}
    text = lf.render_file_search_answer(wf, ctx)
    assert "Here is your copy" in text and "Alex Doe SDM.pdf" in text and "C:\\Users\\alex\\Documents" in text
    empty = lf.render_file_search_answer(wf, {"file_search": {"matches": [], "roots_searched": ["C:\\Users\\alex\\Documents"]}})
    assert "No file with" in empty and "OPENFIST_HOST_READABLE_ROOTS" in empty


# --------------------------------------------------------------------------- 11bs.1: the list in .env

def test_an_old_env_tool_list_cannot_hide_the_file_tools(monkeypatch):
    # 2026-09-18 15:13: deployed, host tool verified live, and the UI run still went to
    # app_launch("file_manager") and an invented Get-ChildFile. desk-pc's .env spells out
    # OPENFIST_AGENT_HOST_TOOLS from before file_search existed, so the fast path never saw it.
    monkeypatch.setenv("OPENFIST_AGENT_HOST_TOOLS", "browser_open,app_launch,run_script")
    tools = mod.agent_host_tools()
    assert "file_search" in tools and "file_fetch" in tools
    assert tools[:3] == ["browser_open", "app_launch", "run_script"], "the configured order is kept"
    monkeypatch.setenv("OPENFIST_AGENT_HOST_TOOLS", "file_search,browser_open")
    assert mod.agent_host_tools().count("file_search") == 1


def test_the_service_and_the_runner_agree_on_what_is_always_available():
    import re as _re
    runner = _re.search(r"ALWAYS_ALLOWED_HOST_TOOLS = \{([^}]*)\}", RUNNER_SRC).group(1)
    runner_set = {t.strip().strip('"') for t in runner.split(",") if t.strip()}
    assert runner_set == set(mod.ALWAYS_AVAILABLE_HOST_TOOLS)


def test_run_agent_uses_the_union_not_the_raw_env():
    src = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    assert 'for tool in os.getenv("OPENFIST_AGENT_HOST_TOOLS", DEFAULT_AGENT_HOST_TOOLS).split(",")' not in src.split("def agent_host_tools()")[1].split("DEFAULT_AGENT_HOST_TOOLS = os.getenv(")[1]
    assert src.count("host_tools = agent_host_tools()") == 2


def test_a_goal_that_names_the_exact_file_or_writes_one_is_not_a_search():
    # Found by the integration harness once file_search became visible: the append fast path lost
    # "Append the line 'line3' to C:\\bench\\log.txt" to a file search for "line3".
    for goal in ("Append the line 'line3' to C:\\bench\\log.txt without removing the existing lines",
                 "Create a file named C:\\bench\\hello.txt containing hello",
                 "read the file C:\\bench\\hello.txt", "delete the old resume pdf in my documents"):
        assert not lf.goal_asks_to_find_a_file(goal), goal
        assert route(goal).get("workflow", "") != "host.file_search", goal


# ----------------------------------------------------------------------------- 11cn: a folder with N named files is one compile
def test_a_folder_with_named_files_compiles_to_one_folder_create_and_one_file_create_each():
    import local_files as L
    MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    goal = "Create a folder D:\\bench\\project with two files inside it: a.txt containing 'alpha' and b.txt containing 'beta'"
    assert L.parse_folder_with_files(goal) == {"folder": "D:\\bench\\project", "files": [("a.txt", "alpha"), ("b.txt", "beta")]}
    wf = L.compile_folder_with_files(goal, {"folder_create", "file_create"})
    assert wf["workflow"] == "filesystem.create_update_read_delete" and wf["inputs"] == {"path": "D:\\bench\\project", "files": ["a.txt", "b.txt"]}
    assert wf["evidence"] == "captured"                                   # the bytes on disk are the verdict; no model verdict on top (~70 s live)
    assert [s["tool"] for s in wf["steps"]] == ["folder_create", "file_create", "file_create"]
    assert wf["steps"][1]["args"] == {"path": "D:\\bench\\project\\a.txt", "content": "alpha\n", "overwrite": True}
    # quoted text keeps its commas; a POSIX folder uses its own separator; three files; "that says"
    assert L.parse_folder_with_files('make a folder C:\\Users\\alex\\Desktop\\notes with files todo.txt containing "milk, eggs" and done.txt containing "nothing"')["files"] == [("todo.txt", "milk, eggs"), ("done.txt", "nothing")]
    posix = L.compile_folder_with_files('create a directory /home/alex/x containing readme.md that says "hi there"', {"folder_create", "file_create"})
    assert posix["steps"][1]["args"]["path"] == "/home/alex/x/readme.md"
    assert [n for n, _ in L.parse_folder_with_files("create a folder D:\\x with a.txt containing alpha, b.txt containing beta and c.txt containing gamma")["files"]] == ["a.txt", "b.txt", "c.txt"]
    # not this shape: no files named, no folder path, a single file, or the tools missing
    assert L.parse_folder_with_files("Create a folder D:\\bench\\project with two files inside it") == {}
    assert L.parse_folder_with_files("create a file called notes.txt with hello") == {}
    assert L.compile_folder_with_files(goal, {"file_create"}) is None
    # wired before the generic CRUD patterns, and the summary names the folder and the files
    assert "_folder_wf = compile_folder_with_files(goal, host_tools_set)" in MAIN
    assert MAIN.index("_folder_wf = compile_folder_with_files(") < MAIN.index("_file_wf = compile_local_file_search(")
    assert 'if "folder_create" in _fs_tools and "file_create" in _fs_tools:' in MAIN
