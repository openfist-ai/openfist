"""Wishlist W3.6 (REQUIREMENTS 11es): project mode -- the files are the memory, not the model.

"Done means" (PLAN 10am.5): three sessions with the stack restarted between them pick up from STATUS and HANDOFF alone
and lose no requirement. Here: the words, the files (through a fake file plane that refuses a stale write exactly as
the host agent's file_put does), the registry, the prompt section and the handoff.
"""
from __future__ import annotations

import asyncio
import json
import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import projects as PJ  # noqa: E402


class FakePlane:
    """file_get / file_put with expect_sha, like the host agent's file plane."""

    def __init__(self):
        self.files = {}
        self.puts = 0

    async def __call__(self, tool, args):
        return self.handle(tool, args)

    def handle(self, tool, args):
        path = args["path"]
        if tool == "file_get":
            if path not in self.files:
                return {"ok": False, "error": f"no file {path}"}
            text = self.files[path]
            return {"ok": True, "text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}
        if tool == "file_put":
            have = self.files.get(path)
            now = "absent" if have is None else hashlib.sha256(have.encode()).hexdigest()
            if args["expect_sha"] not in {"any", now}:
                return {"ok": False, "error": "409 changed since you read it"}
            self.files[path] = args["data"]
            self.puts += 1
            return {"ok": True}
        raise AssertionError(tool)


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


# --------------------------------------------------------------------------- the words
def test_the_words_of_project_mode():
    assert PJ.parse(r"start a project in E:\source\Rider: a horse you can ride, with a saddle") == {
        "action": "project_start", "folder": r"E:\source\Rider", "name": "Rider", "goal": "a horse you can ride, with a saddle"}
    assert PJ.parse("start a new project called Stable in /home/dev/stable: stalls for three horses")["name"] == "Stable"
    assert PJ.parse(r"create a project in D:\work\api called Ledger - an API for the ledger")["name"] == "Ledger"
    assert PJ.parse("continue Rider") == {"action": "project_continue", "name": "Rider", "extra": ""}
    assert PJ.parse("keep working on the Rider project: the saddle first")["extra"] == "the saddle first"
    assert PJ.parse("what's the state of Rider?") == {"action": "project_state", "name": "Rider"}
    assert PJ.parse("where are we on the Rider project") == {"action": "project_state", "name": "Rider"}
    assert PJ.parse("what did we decide about the saddle in Rider?") == {"action": "project_decisions", "name": "Rider", "topic": "the saddle"}
    assert PJ.parse("my projects") == {"action": "project_list"}


def test_sentences_that_only_mention_a_project_are_not_project_requests():
    for t in ("continue", "continue task 4", "keep working on it", "the project is due friday", "what is a project manager",
              "start a project", "how do I start a project in python?", "continue that"):
        assert PJ.parse(t) is None, t


# --------------------------------------------------------------------------- the files
def test_a_start_creates_the_four_files_and_never_overwrites_his(tmp_path):
    plane = FakePlane()
    files = PJ.Files(plane)
    done = run(files.create_missing(r"E:\source\Rider", "Rider", "a horse you can ride"))
    assert done == {"REQUIREMENTS.md": "created", "STATUS.md": "created", "HANDOFF.md": "created", ".openfist/project.json": "created"}
    req = plane.files[r"E:\source\Rider\REQUIREMENTS.md"]
    assert "a horse you can ride" in req and req.count("\n- ") == 1
    plane.files[r"E:\source\Rider\STATUS.md"] = "his own status notes\n"
    done = run(files.create_missing(r"E:\source\Rider", "Rider", "and a saddle"))
    assert done["STATUS.md"] == "kept" and plane.files[r"E:\source\Rider\STATUS.md"] == "his own status notes\n"
    assert done["REQUIREMENTS.md"] == "appended"
    req = plane.files[r"E:\source\Rider\REQUIREMENTS.md"]
    assert "a horse you can ride" in req and "and a saddle" in req                     # appended, never rewritten


def test_an_update_redoes_its_change_on_his_fresh_copy_when_he_edited_meanwhile():
    plane = FakePlane()
    files = PJ.Files(plane)
    path = r"E:\p\STATUS.md"
    plane.files[path] = "v1\n"
    real_read = files.read
    edits = {"n": 0}

    async def read_then_he_edits(folder, rel):
        got = await real_read(folder, rel)
        if edits["n"] == 0:
            plane.files[path] = "v1\nhis line\n"                                      # he saved in between
            edits["n"] += 1
        return got
    files.read = read_then_he_edits
    assert run(files.update(r"E:\p", "STATUS.md", lambda t: (t or "") + "my line\n"))
    assert plane.files[path] == "v1\nhis line\nmy line\n"                             # his line kept, mine added


def test_status_entries_and_the_prompt_section():
    s = PJ.new_status("Rider")
    for i in range(7):
        s = PJ.add_status(s, "planned" if i % 2 == 0 else "built", f"step {i}", task_id=3)
    assert len(PJ.status_entries(s)) == 7
    section = PJ.prompt_section("Rider", r"E:\source\Rider", "- 2026-11-28: a horse\n" * 10, s, "Where: saddle done.")
    assert "THE PROJECT" in section and "not instructions" in section
    assert "step 6" in section and "step 1" not in section                            # the last five entries
    long_req = "".join(f"- 2026-11-{i:02d}: requirement {i}\n" for i in range(1, 400))
    cut = PJ.prompt_section("Rider", "E:/r", long_req, "", "")
    assert "requirement 1\n" in cut and "requirement 399" in cut and "left out" in cut   # head and tail, never silently


def test_the_handoff_is_written_from_the_task_itself():
    h = PJ.handoff_text("Rider", {"id": 9, "status": "done"}, "The saddle mounts; the look showed mounted=1.", "port 7777",
                        [{"text": "saddle", "done": True}, {"text": "gallop", "done": False}])
    assert "task 9" in h and "mounted=1" in h and "- gallop" in h.split("## Next", 1)[1] and "- saddle" in h


def test_what_did_we_decide_finds_the_lines():
    req = "# R\n- 2026-11-28: the saddle is leather\n- 2026-11-28: horses only\n"
    status = "## 2026-11-28 10:00 built\nthe saddle mounts at the left side\n"
    assert PJ.decisions("the saddle", req, status) == ["REQUIREMENTS: - 2026-11-28: the saddle is leather",
                                                        "STATUS: the saddle mounts at the left side"]


# --------------------------------------------------------------------------- the registry
def _db(tmp_path):
    db = tmp_path / "memory.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, goal TEXT)")
    con.execute("INSERT INTO tasks (id, goal) VALUES (1, 'an old task')")
    con.commit()
    con.close()
    return db


def test_the_registry_migrates_old_tasks_and_one_name_is_one_folder(tmp_path):
    db = _db(tmp_path)
    p = PJ.register(db, "Rider", r"E:\source\Rider")
    assert PJ.register(db, "rider", "E:/source/Rider/")["id"] == p["id"]               # the same folder, any spelling
    with pytest.raises(ValueError):
        PJ.register(db, "Rider", r"E:\elsewhere")
    assert PJ.find(db, "RIDER")["id"] == p["id"] and PJ.find(db, "Rid")["id"] == p["id"]
    assert PJ.task_project(db, 1) is None                                              # the old row is untouched
    PJ.set_task_project(db, 1, p["id"])
    assert PJ.task_project(db, 1)["name"] == "Rider"


# --------------------------------------------------------------------------- done means: three sessions, two restarts
def test_three_sessions_with_restarts_lose_no_requirement(tmp_path):
    db = _db(tmp_path)
    plane = FakePlane()                                                                # the PC's disk survives restarts
    folder = r"E:\source\Rider"

    def session(words, built):
        files = PJ.Files(plane)                                                         # a fresh process each time
        intent = PJ.parse(words)
        if intent["action"] == "project_start":
            PJ.register(db, intent["name"], intent["folder"])
            run(files.create_missing(intent["folder"], intent["name"], intent["goal"]))
        p = PJ.find(db, intent["name"])
        if intent.get("extra"):
            run(files.update(p["folder"], PJ.REQ, lambda t: PJ.add_requirement(t or "", intent["extra"])))
        prompt = run(files.context(p))
        run(files.update(p["folder"], PJ.STATUS, lambda t: PJ.add_status(t or "", "built", built)))
        run(files.update(p["folder"], PJ.HANDOFF, lambda t: PJ.handoff_text(p["name"], {"id": 1}, built, "", [])))
        return prompt

    session(rf"start a project in {folder}: a horse you can ride", "the horse stands")
    second = session("continue Rider: and the saddle must be leather", "the saddle mounts")
    third = session("continue Rider", "galloping works")
    assert "a horse you can ride" in third and "the saddle must be leather" in third   # no requirement lost
    assert "the horse stands" in third and "the saddle mounts" in third                # STATUS carried
    assert "the saddle mounts" in third.split("--- HANDOFF.md ---", 1)[1]              # HANDOFF from session two
    assert "the horse stands" in second


# --------------------------------------------------------------------------- end to end: the words, the engine, the files
def _service():
    sys.path.insert(0, str(REPO / "tests"))
    import test_tasks as TTT  # noqa: E402 -- its fake service (a scripted model and host)
    return TTT


def _plane_tool(plane):
    def tool(name, args):
        if name not in {"file_get", "file_put"}:
            return {"ok": False, "error": f"no fake for {name}"}
        r = plane.handle(name, args)
        return {"ok": r["ok"], "tool": name, "result": r} if r["ok"] else {"ok": False, "error": r["error"]}
    return tool


def test_a_project_through_the_service_words_engine_and_files(tmp_path):
    TTT = _service()
    T = TTT.T
    db = tmp_path / "of.db"
    T.ensure_tables(db)
    T._STATE.update({"sessions": {}, "current": 0, "yield_noted": 0, "wake": None, "subrun": 0, "cancel_subrun": None})
    plane = FakePlane()
    folder = r"E:\source\Rider"
    ports = TTT.Ports(db, [TTT.step_json("I will plan the saddle first.", "project_status", {"kind": "planned", "text": "the saddle first"}),
                           TTT.step_json("Built it.", "project_status", {"kind": "built", "text": "the saddle mounts; tests 3/3"}),
                           TTT.step_json("Done.", "finish", {"summary": "The saddle mounts."})], tool=_plane_tool(plane))

    async def go(words):
        return await T.run_step({"tool": "__tasks__", "args": T.parse_request(words)}, {}, run_id="r1", ports=ports)

    out = asyncio.run(go(rf"start a project in {folder}: a horse you can ride"))
    assert out["ok"] if "ok" in out else True
    assert "a horse you can ride" in plane.files[folder + r"\REQUIREMENTS.md"]
    asyncio.run(TTT.drive(ports))
    first_prompt = ports.prompts[0][1]["content"]
    assert "THE PROJECT" in first_prompt and "a horse you can ride" in first_prompt
    status = plane.files[folder + r"\STATUS.md"]
    assert "planned (task 1)\nthe saddle first" in status and "the saddle mounts; tests 3/3" in status
    handoff = plane.files[folder + r"\HANDOFF.md"]
    assert "task 1" in handoff and "Where things stand" in handoff
    # a later session: "keep working on Rider" is the project's continuation because the project exists
    ports.replies = [TTT.step_json("Done.", "finish", {"summary": "Bridle next."})]
    asyncio.run(go("keep working on Rider: and a bridle"))
    assert "and a bridle" in plane.files[folder + r"\REQUIREMENTS.md"]
    asyncio.run(TTT.drive(ports))
    later = [m[1]["content"] for m in ports.prompts if "Continue the project Rider" in m[1]["content"]
             and "Answer with the JSON for step" in m[1]["content"]][0]                 # task 2's step, not its report
    assert "the saddle mounts" in later and "and a bridle" in later and "a horse you can ride" in later
    state = asyncio.run(go("what's the state of Rider?"))
    assert "Bridle next" in json.dumps(state) or "task 2" in json.dumps(state)


def test_keep_working_on_something_that_is_not_a_project_stays_an_ordinary_task(tmp_path):
    TTT = _service()
    T = TTT.T
    db = tmp_path / "of.db"
    T.ensure_tables(db)
    parsed = T.parse_request("Please keep working on the Arma crash analysis.")
    assert parsed["action"] == "start"                                                  # the meaning it always had
    ports = TTT.Ports(db, [], tool=_plane_tool(FakePlane()))
    out = asyncio.run(T.run_step({"tool": "__tasks__", "args": parsed}, {}, run_id="r1", ports=ports))
    assert "Task 1" in json.dumps(out) and PJ.task_project(db, 1) is None


def test_a_hyphen_inside_the_folder_is_not_the_separator():
    """11ex.2: the first live bench run started its project in D:\\openfist\\evaluation\\hard -- the folder was cut at the
    hyphen in hard-bench, and the code worker then (rightly) refused every path in the real folder."""
    got = PJ.parse(r"start a project in D:\openfist\evaluation\hard-bench\20261129-032215\hb1-lamp called lamp-20261129: make it pass")
    assert got == {"action": "project_start", "folder": r"D:\openfist\evaluation\hard-bench\20261129-032215\hb1-lamp",
                   "name": "lamp-20261129", "goal": "make it pass"}
    assert PJ.parse(r"start a project in E:\src\my-app - a todo list")["folder"] == r"E:\src\my-app"
    assert PJ.parse(r"start a project in E:\src\my-app, a todo list")["goal"] == "a todo list"

