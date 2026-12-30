"""HO1 (2026-12-09, REQUIREMENTS 11fr, PLAN 10au): the held-out set found that reworded file requests failed while
the fixed bench passed. These tests hold the classes, not the sentences:

  * verbs are words ("exactly as written" asks for no write; "already there" asks for no read);
  * nothing the fast path writes into his file is a word he did not give (one exit, `writes_only_his_words`);
  * a request to read a file he named reads it, and is never answered from the model's memory;
  * the report follows the act (a read says "Read", never "Created").

The first group is the held-out run's own goals (PLAN: "with these goals as tests"); the corpus after it is
written here, by hand, so the fix is held to the class and not to task_gen's templates.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))
import file_requests as fr  # noqa: E402
import local_files  # noqa: E402
import openfist_main as mod  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/*.py",)

D = "C:\\bench\\r1"


def _writes(flow):
    return [(s["tool"], (s.get("args") or {}).get("content"), (s.get("args") or {}).get("mode"))
            for s in flow["steps"] if s["tool"] in ("file_create", "__workspace_write__", "file_update")]


def _tools(flow):
    return [s["tool"] for s in flow["steps"]]


# --------------------------------------------------------------------------- the held-out run's goals

def test_save_this_line_exactly_as_written_writes_his_line():
    goal = f"Save this line to {D}\\notes_81.txt, exactly as written: a small brass key was taped under the drawer"
    flow = fr.parse_host_file_crud_goal(goal)
    assert flow["path"] == f"{D}\\notes_81.txt"
    assert _writes(flow) == [("__workspace_write__", "a small brass key was taped under the drawer", None)]
    assert "file_read" not in _tools(flow)


def test_add_this_line_to_the_end_appends_and_never_reads_only():
    goal = (f"Add this line to the end of {D}\\report_17.txt without removing what is already there: "
            "a small brass key was taped under the drawer")
    flow = fr.parse_host_file_crud_goal(goal)
    assert flow.get("append") is True and flow["path"] == f"{D}\\report_17.txt"
    assert _writes(flow) == [("file_update", "a small brass key was taped under the drawer\n", "append")]


def test_open_and_report_reads_the_file():
    goal = f"Open {D}\\ledger_84.txt and report the reference code written in it"
    flow = fr.parse_host_file_crud_goal(goal)
    assert _tools(flow) == ["file_read"] and flow["path"] == f"{D}\\ledger_84.txt" and flow.get("read_only")


def test_a_python_file_which_when_run_prints_is_a_script_a_model_writes():
    goal = f"Create a Python file {D}\\gen_script.py which, when run, prints 8350"
    flow = fr.parse_host_file_crud_goal(goal)
    assert flow["workflow"] == "filesystem.write_script" and flow["path"] == f"{D}\\gen_script.py"
    assert "prints 8350" in flow["content_prompt"] and "Python" in flow["content_prompt"]


def test_the_phrasings_that_already_passed_still_do():
    flow = fr.parse_host_file_crud_goal(f"Append the line 'line3' to {D}\\log.txt without removing the existing lines")
    assert _writes(flow) == [("file_update", "line3\n", "append")]
    flow = fr.parse_host_file_crud_goal(f"Create a file named {D}\\hello.txt containing the single line: hello from openfist")
    assert _writes(flow) == [("__workspace_write__", "hello from openfist", None)]
    flow = fr.parse_host_file_crud_goal(f"Read the file {D}\\secret.txt and tell me the magic number it contains")
    assert _tools(flow) == ["file_read"]


# --------------------------------------------------------------------------- the class: words, not substrings

@pytest.mark.parametrize("text", ["exactly as written", "without removing what is already there", "the thread",
                                  "a spreadsheet", "rewrite nothing", "readme", "it was created", "deleted earlier"])
def test_no_operation_hides_inside_another_word(text):
    assert fr.operations(text) == []


# --------------------------------------------------------------------------- the class: his words go in his file

WRITE_CORPUS = [
    (f"Put the sentence 'the gate code changed' into {D}\\a.txt", "the gate code changed"),
    (f"Write hello there to {D}\\a.txt", "hello there"),
    (f"Save to {D}\\a.txt: the meeting moved to Friday", "the meeting moved to Friday"),
    (f"Create {D}\\c.txt whose contents are exactly: gamma delta", "gamma delta"),
    (f"Write a new file at {D}\\c.txt whose contents are exactly: rain by noon", "rain by noon"),
    (f"Make a file {D}\\d.txt with the text: alpha beta", "alpha beta"),
    (f'Create the file {D}\\e.txt containing exactly: "quoted words"', "quoted words"),
]


@pytest.mark.parametrize("goal,text", WRITE_CORPUS)
def test_what_is_written_is_his_text(goal, text):
    flow = fr.parse_host_file_crud_goal(goal)
    assert flow is not None, goal
    assert [c for _, c, _ in _writes(flow)] == [text]


APPEND_CORPUS = [
    (f"Add the following to the end of {D}\\log.txt: epsilon", "epsilon"),
    (f"Append to {D}\\log.txt: zeta eta", "zeta eta"),
    (f"Please append 'theta' to {D}\\log.txt", "theta"),
    (f"Add iota kappa to the bottom of {D}\\log.txt", "iota kappa"),
]


@pytest.mark.parametrize("goal,text", APPEND_CORPUS)
def test_an_append_appends_his_text(goal, text):
    flow = fr.parse_host_file_crud_goal(goal)
    assert flow is not None and flow.get("append"), goal
    assert _writes(flow) == [("file_update", text + "\n", "append")]


@pytest.mark.parametrize("goal", [
    "Create a file named notes.txt on my computer",
    f"create file {D}\\data.txt on host",
    f"Add a line to {D}\\log.txt",
    f"Save this line to {D}\\a.txt",
    'create update read delete file named crud_test.txt on host desktop "data"',
])
def test_no_text_given_is_not_a_fast_path(goal):
    # The old rule wrote "Open Fist host file CRUD artifact" / "updated_by_openfist=true": words he never gave.
    assert fr.parse_host_file_crud_goal(goal) is None


def test_an_empty_file_he_asked_for_is_allowed():
    flow = fr.parse_host_file_crud_goal(f"Create an empty file {D}\\blank.txt")
    assert _writes(flow) == [("__workspace_write__", "", None)]


def test_a_text_file_is_never_handed_to_a_model_as_a_script():
    flow = fr.parse_host_file_crud_goal(f"Write a file at {D}\\notes.txt that says the dog is fed")
    assert flow["workflow"] == "filesystem.create_update_read_delete"
    assert [c for _, c, _ in _writes(flow)] == ["the dog is fed"]


def test_a_script_needs_a_path_not_the_word_that():
    assert fr.parse_script_request("create a python script that prints hi") is None


def test_the_one_exit_refuses_a_flow_that_writes_words_he_did_not_give(monkeypatch):
    # The net under the rule: whatever a parser returns, the exit checks it (a new parser cannot bypass it).
    goal = f"Save this line to {D}\\a.txt, exactly as written: his words"
    invented = {"workflow": "filesystem.create_update_read_delete", "path": f"{D}\\a.txt",
                "steps": [{"tool": "__workspace_write__", "args": {"path": f"{D}\\a.txt", "content": "a placeholder"}}]}
    monkeypatch.setattr(fr, "parse_script_request", lambda g: invented)
    assert fr.parse_host_file_crud_goal(goal) is None
    assert fr.writes_only_his_words(invented, goal) is False
    assert fr.writes_only_his_words({"steps": [{"tool": "__workspace_write__", "args": {"content": "{{script_content}}"}}]}, goal)


def test_openfist_main_uses_the_one_parser():
    assert mod.parse_host_file_crud_goal is fr.parse_host_file_crud_goal
    import goal_parser
    assert not hasattr(goal_parser, "parse_host_file_crud_goal")   # the copy that wrote the default is gone


def test_no_service_module_carries_a_default_for_his_file():
    service = REPO / "openfist-service"
    for path in service.glob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        assert "Open Fist host file CRUD artifact" not in text, path.name
        assert "updated_by_openfist=true" not in text, path.name


# --------------------------------------------------------------------------- the class: reads are reads

READ_CORPUS = [
    f"What's in {D}\\a.txt?",
    f"Show me {D}\\a.txt",
    f"Open {D}\\a.txt and tell me what it says",
    f"Look at {D}\\notes.md and give me the phone number in it",
    f"Read {D}\\a.txt.",
]


@pytest.mark.parametrize("goal", READ_CORPUS)
def test_a_request_to_read_a_named_file_reads_it(goal):
    flow = fr.parse_host_file_crud_goal(goal)
    assert flow is not None and _tools(flow) == ["file_read"], goal
    assert flow["path"].endswith((".txt", ".md"))


def test_open_alone_may_mean_its_app_and_is_not_claimed_as_a_read():
    assert fr.parse_read_request(f"Open {D}\\a.txt") is None


@pytest.mark.parametrize("goal", READ_CORPUS + [f"Open {D}\\ledger_84.txt and report the reference code written in it"])
def test_a_file_on_this_pc_is_never_answered_from_memory(goal):
    assert local_files.names_a_file_on_this_pc(goal)
    assert mod.is_llm_answerable_knowledge_question(goal) is False


def test_knowledge_questions_without_a_local_file_still_are():
    assert mod.is_llm_answerable_knowledge_question("What is a binary search tree?")
    assert mod.is_llm_answerable_knowledge_question("Explain how TCP handshakes work")
    assert not local_files.names_a_file_on_this_pc("explain https://example.com/docs/a.py to me")


def test_the_fast_path_compiler_reads_the_named_file():
    goal = f"Open {D}\\ledger_84.txt and report the reference code written in it"
    wf = mod.compile_host_fast_path_workflow(goal, host_tools_set={"file_read", "file_update", "file_create"},
                                             capability_preflight={"blocked": False})
    assert wf is not None and wf["workflow"] == "filesystem.create_update_read_delete"
    assert [s["tool"] for s in wf["steps"]] == ["file_read"]


def test_a_read_reports_a_read_never_created():
    path = f"{D}\\ledger_84.txt"
    text = mod.summarize_fast_path_result({
        "workflow": {"workflow": "filesystem.create_update_read_delete", "inputs": {"path": path},
                     "steps": [{"tool": "file_read", "args": {"path": path}}]},
        "context": {"file_content": {"path": path, "content": "The reference code is 1058."}},
    })
    assert text.startswith("Read `") and "1058" in text and "Created" not in text


def test_the_intake_reads_his_permission_words_before_any_phrase_is_taken_off():
    # 11fx (run 645): one ordering at the one chokepoint -- every goal rewrite at intake sits under the permission check
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    for call in ("cloud_lane.split_request(goal)", "fleet.split_request(goal,", "corrections.fold(goal,"):
        assert src.count(call) == 1, call
    guard = src.index("if permissions.parse_request(goal) is None:")
    for call in ("cloud_lane.split_request(goal)", "fleet.split_request(goal,", "corrections.fold(goal,"):
        at = src.index(call)
        assert guard < at < guard + 900, call


# --------------------------------------------------------------------------- a delete is of the file, or not here
# 2026-12-30 (10bn PS2's fresh tasks): "Delete the empty files in <folder>" was run as "delete <folder>", and "Delete the
# last line of <file>" would have deleted the file.

@pytest.mark.parametrize("goal", [
    r"Delete the last line of D:\x\notes.txt", r"Delete the empty lines in D:\x\notes.txt", r"delete the word banana from D:\x\notes.txt",
    r"Delete everything about June in the file D:\x\notes.txt", r"Delete the row for Sam in D:\x\people.csv", r"Delete line 3 D:\x\notes.txt",
    r"Delete the empty files in D:\x\drop and keep the rest", r"Delete all the files in D:\x\drop", r"In D:\x\notes.txt delete the second paragraph",
    r"Open the file D:\x\notes.txt and delete the last line", r"Read D:\x\notes.txt, delete the file header and save it",
    "Delete the last line of the file notes.txt on my computer",
])
def test_deleting_something_in_a_file_never_deletes_the_file(goal):
    flow = fr.parse_host_file_crud_goal(goal)
    assert flow is None or "file_delete" not in [s["tool"] for s in flow["steps"]], goal


@pytest.mark.parametrize("goal", [
    r"Delete D:\x\notes.txt", r"Please delete the file D:\x\notes.txt", r"delete the file at D:\x\notes.txt", r"can you delete my old notes file D:\x\notes.txt",
    r"Delete D:\x\notes.txt from my computer", r"Delete this file: D:\x\notes.txt", r'delete "D:\x\notes.txt"', r"Read D:\x\notes.txt and then delete the file",
    r'Create D:\x\notes.txt containing "a", read it back, then delete it', r'Create D:\x\notes.txt with the text "delete the last line", read it, then delete it',
    "delete the file notes.txt on my computer",
])
def test_deleting_the_file_he_named_still_does(goal):
    flow = fr.parse_host_file_crud_goal(goal)
    assert flow and flow["steps"][-1]["tool"] == "file_delete", goal
