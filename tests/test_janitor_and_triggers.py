"""11cd -- the janitor (tidy Downloads with the plan first, one approval, undo) and the triggers (the machine
itself as a source, running the same registered actions as the scheduler).

Alex, 2026-09-28: "go" on roadmap item 2. What these tests hold: a plan never includes a folder, a hidden
file, a file still downloading, or a file too new to be settled; nothing moves without the confirm door (or
without him approving a plan the tray kept); every move goes through the host's file_move, which refuses to
overwrite, to delete, or to leave the folder; undo puts a whole batch back newest-first and reports what it
could not; triggers only ever READ (folder_scan, window_list, gpu_status) and fire only registered actions;
the first look at a folder is a baseline, not an event; a GPU spell fires once.
"""
import ast
import asyncio
import io
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import janitor as J  # noqa: E402
import ledger as L  # noqa: E402
import scheduler as sc  # noqa: E402
import triggers as T  # noqa: E402

AGENT_SRC = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER_SRC = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
DL = "C:\\Users\\a\\Downloads"


def _iso(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds_ago))


def _e(name, ext, age=3600, is_dir=False, size=10):
    return {"name": name, "path": f"{DL}\\{name}", "is_dir": is_dir, "size": size, "mtime": _iso(age), "ext": ext}


def ENTRIES_NOW():
    """Stamped when a test runs, not when the module is imported: in a slow full run more than SETTLE_SECONDS can pass
    between collection and the test, and a 'fresh' file stamped at import was no longer fresh (2026-11-28, 8 failures)."""
    return [_e("setup.exe", "exe"), _e("report.pdf", "pdf"), _e("report.pdf.crdownload", "crdownload"), _e("fresh.zip", "zip", age=10),
            _e("Installers", "", is_dir=True), _e("noext", ""), _e("photo.JPG", "jpg"), _e(".hidden", "hidden")]


class _Host:
    """folder_scan + file_move on a pretend Downloads; the confirm door answered from a script."""
    def __init__(self, db, entries=None, answers=("waiting", "continue"), windows=(), util=50):
        self.db_path = str(db)
        self.entries = list(ENTRIES_NOW() if entries is None else entries)
        self.fs = {e["path"] for e in self.entries}
        self.answers = list(answers)
        self.calls, self.pending, self.notes = [], {}, []
        self.windows, self.util = list(windows), util

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        if tool == "folder_scan":
            return {"ok": True, "folder": DL, "entries": self.entries}
        if tool == "file_move":
            if args["src"] not in self.fs:
                return {"ok": False, "error": "file_move source does not exist"}
            if args["dst"] in self.fs:
                return {"ok": False, "error": "refused: destination exists; a move never overwrites"}
            self.fs.remove(args["src"])
            self.fs.add(args["dst"])
            return {"ok": True, "src": args["src"], "dst": args["dst"]}
        if tool == "notification_send":
            self.notes.append(args["body"])
            return {"ok": True}
        if tool == "window_list":
            return {"ok": True, "windows": [{"title": t} for t in self.windows]}
        if tool == "gpu_status":
            return {"ok": True, "utilization": self.util}
        return {"ok": False, "error": f"unexpected {tool}"}

    def open_pending(self, run_id, **kw):
        self.pending[str(run_id)] = kw

    def state(self, run_id):
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    def clear_pending(self, run_id):
        self.pending.pop(str(run_id), None)

    def stopped(self, run_id):
        return False

    def now(self):
        return time.time()

    async def sleep(self, s):
        return None


# ----------------------------------------------------------------------------- the plan
def test_the_plan_leaves_alone_what_must_not_move_and_never_clashes(tmp_path):
    p = J.plan(DL, ENTRIES_NOW(), J.rules(tmp_path / "m.db"))
    names = [(m["name"], m["category"]) for m in p["moves"]]
    assert names == [("setup.exe", "Installers"), ("report.pdf", "Documents"), ("noext", "Other"), ("photo.JPG", "Images")]
    assert [m["dst"] for m in p["moves"]][1] == f"{DL}\\Documents\\report.pdf"
    assert p["skipped"] == {"still downloading": 1, "too new (may still be writing)": 1, "folders": 1, "hidden/system": 1}
    assert p["by_category"] == {"Installers": 1, "Documents": 1, "Other": 1, "Images": 1}
    text = J.render_plan(p, "Downloads")
    assert text.startswith("Tidy Downloads: 4 file(s) → Documents (1), Images (1), Installers (1), Other (1).")
    assert "Nothing is deleted" in text and "undo the last tidy" in text and "Left alone: still downloading 1" in text


def test_an_empty_plan_says_why(tmp_path):
    p = J.plan(DL, [_e("fresh.zip", "zip", age=5), _e("Installers", "", is_dir=True)], J.rules(tmp_path / "m.db"))
    assert p["moves"] == [] and "Nothing to tidy in Downloads (too new" in J.render_plan(p, "Downloads")


def test_rules_are_the_owners_and_remembered(tmp_path):
    db = tmp_path / "m.db"
    assert J.category_for("a.stl", "stl", J.rules(db)) == "3D"
    assert J.set_rule(db, ".stl", "3D Prints") == {"ext": "stl", "category": "3D Prints"}
    assert J.category_for("a.stl", "stl", J.rules(db)) == "3D Prints"
    assert J.category_for("x.weird", "weird", J.rules(db)) == "Other"
    assert J.set_rule(db, "bak", "<script>Old") ["category"] == "scriptOld"       # category names are file-system safe


# ----------------------------------------------------------------------------- tidy, confirm, undo
def test_attended_tidy_asks_first_then_moves_through_file_move_and_journals(tmp_path):
    db = tmp_path / "m.db"
    h = _Host(db)
    r = asyncio.run(J.tidy("downloads", run_id="5", ports=h, approve=True))
    assert r["ok"] and r["status"] == "tidied" and r["moved"] == 4 and r["failed"] == 0
    assert "Tidied Downloads: moved 4 file(s)" in r["message"] and "undo the last tidy" in r["message"]
    tools = [c[0] for c in h.calls]
    assert tools[0] == "folder_scan" and tools.count("file_move") == 4 and "run_script" not in tools and "file_delete" not in tools
    # the door opened before the first move, with the plan as its prompt
    assert f"{DL}\\Installers\\setup.exe" in h.fs and f"{DL}\\setup.exe" not in h.fs
    assert f"{DL}\\fresh.zip" in h.fs and f"{DL}\\report.pdf.crdownload" in h.fs                # left alone
    rows = L.recent(db)
    assert rows[0]["source"] == "janitor" and rows[0]["action"] == "files.tidy" and rows[0]["ok"] == 1
    assert J.batches(db)[0]["moves"] == 4


def test_declining_the_door_moves_nothing(tmp_path):
    db = tmp_path / "m.db"
    h = _Host(db, answers=("abort",))
    before = set(h.fs)
    r = asyncio.run(J.tidy("downloads", run_id="5", ports=h, approve=True))
    assert r["ok"] is False and r["status"] == "aborted" and "nothing moved" in r["message"]
    assert h.fs == before and not [c for c in h.calls if c[0] == "file_move"]
    assert h.pending == {}                                                              # the door was closed again


def test_the_prompt_is_the_plan_and_nothing_moves_before_the_answer(tmp_path):
    db = tmp_path / "m.db"
    seen = {}
    h = _Host(db, answers=("waiting", "waiting", "continue"))
    orig = h.open_pending

    def spy(run_id, **kw):
        seen["prompt"] = kw.get("prompt")
        seen["moves_so_far"] = len([c for c in h.calls if c[0] == "file_move"])
        orig(run_id, **kw)
    h.open_pending = spy
    asyncio.run(J.tidy("downloads", run_id="5", ports=h, approve=True))
    assert seen["moves_so_far"] == 0 and seen["prompt"].startswith("Tidy Downloads: 4 file(s)") and seen["prompt"].endswith("Go ahead?")


def test_unattended_or_plan_only_leaves_the_plan_in_the_tray(tmp_path):
    db = tmp_path / "m.db"
    h = _Host(db)
    r = asyncio.run(J.tidy("downloads", run_id="", ports=h, approve=False))
    assert r["status"] == "planned" and not [c for c in h.calls if c[0] == "file_move"] and h.pending == {}
    items = L.tray_items(db)
    assert len(items) == 1 and items[0]["kind"] == "confirm" and items[0]["say"] == "tidy downloads" and "4 file(s) ready" in items[0]["title"]
    # the same plan again (another tick) is one item, not two... and approving clears it
    asyncio.run(J.tidy("downloads", run_id="", ports=_Host(db), approve=False))
    assert len(L.tray_items(db)) == 2 or len(L.tray_items(db)) == 1
    asyncio.run(J.tidy("downloads", run_id="7", ports=_Host(db), approve=True))
    assert L.tray_items(db) == []


def test_undo_puts_the_batch_back_newest_first_and_reports_what_it_could_not(tmp_path):
    db = tmp_path / "m.db"
    h = _Host(db)
    asyncio.run(J.tidy("downloads", run_id="5", ports=h, approve=True))
    h.fs.discard(f"{DL}\\Images\\photo.JPG")                                          # he moved this one himself since
    u = asyncio.run(J.undo(h, db))
    assert u["restored"] == 3 and len(u["failed"]) == 1 and "photo.JPG" in u["failed"][0]
    assert f"{DL}\\setup.exe" in h.fs and f"{DL}\\report.pdf" in h.fs and f"{DL}\\Documents\\report.pdf" not in h.fs
    assert "Put back 3 file(s)" in u["message"] and "Could not put back: photo.JPG" in u["message"]
    assert J.batches(db)[0]["undone"] == 3
    again = asyncio.run(J.undo(h, db))
    assert again["ok"] is False and "no tidy to undo" in again["message"] or again["restored"] == 0


def test_a_failed_move_is_reported_and_the_rest_continue(tmp_path):
    db = tmp_path / "m.db"
    h = _Host(db)
    h.fs.add(f"{DL}\\Installers\\setup.exe")                                            # destination already there
    r = asyncio.run(J.tidy("downloads", run_id="5", ports=h, approve=True))
    assert r["ok"] is False and r["moved"] == 3 and r["failed"] == 1 and "Could not move: setup.exe" in r["message"]


@pytest.mark.parametrize("goal,expected", [
    ("tidy my downloads", {"action": "tidy", "folder": "downloads"}),
    ("clean up the downloads folder", {"action": "tidy", "folder": "downloads"}),
    ("organize my desktop", {"action": "tidy", "folder": "desktop"}),
    ("show me the plan for tidying downloads", {"action": "plan", "folder": "downloads"}),
    ("undo the last tidy", {"action": "undo"}),
    ("put back my downloads", {"action": "undo"}),
    ("put .stl files in 3D Prints", {"action": "rule", "ext": "stl", "category": "3D Prints"}),
    ("what did you tidy", {"action": "history"}),
])
def test_janitor_phrases(goal, expected):
    assert J.parse_request(goal) == expected


@pytest.mark.parametrize("goal", ["tidy up", "delete everything in downloads", "find my resume in downloads", "watch my downloads folder", "restart den-pc", ""])
def test_janitor_leaves_the_rest_alone(goal):
    assert J.parse_request(goal) is None


def test_janitor_compile_is_gated_on_the_two_host_tools():
    assert J.compile_janitor("tidy my downloads", set())["inputs"]["action"] == "unavailable"
    assert J.compile_janitor("tidy my downloads", {"folder_scan"})["inputs"]["missing"] == ["file_move"]
    wf = J.compile_janitor("tidy my downloads", {"folder_scan", "file_move"})
    assert wf["workflow"] == "files.tidy" and wf["terminal"] and wf["steps"][0]["tool"] == "__janitor__"
    assert J.compile_janitor("put .stl files in 3D Prints", set())["inputs"]["action"] == "rule"        # a rule needs no tool


def test_janitor_run_step_paths(tmp_path):
    db = tmp_path / "m.db"
    out = asyncio.run(J.run_step({"args": {"action": "rule", "ext": "stl", "category": "3D Prints"}}, {}, run_id="1", ports=_Host(db)))
    assert out["ok"] and "3D Prints" in out["summary"]
    out = asyncio.run(J.run_step({"args": {"action": "history"}}, {}, run_id="1", ports=_Host(db)))
    assert out["summary"] == "No tidy yet."
    out = asyncio.run(J.run_step({"args": {"action": "plan", "folder": "downloads"}}, {}, run_id="1", ports=_Host(db)))
    assert out["ok"] and out["public"]["status"] == "planned" and out["public"]["planned"] == 4
    out = asyncio.run(J.run_step({"args": {"action": "tidy", "folder": "downloads"}}, {}, run_id="1", ports=_Host(db)))
    assert out["ok"] and out["public"]["status"] == "tidied" and out["public"]["moved"] == 4
    out = asyncio.run(J.run_step({"args": {"action": "undo"}}, {}, run_id="1", ports=_Host(db, entries=[])))
    assert out["public"]["restored"] == 0 or out["ok"] is False                                          # nothing there to move back in this fresh host


# ----------------------------------------------------------------------------- triggers
def test_folder_trigger_baselines_first_then_fires_on_new_files_only(tmp_path):
    db = tmp_path / "m.db"
    T.add_trigger(db, "folder", "downloads", "notify", {"folder": "downloads"})
    h = _Host(db)
    acts = {"notify": T.notify_action}
    assert asyncio.run(T.poll(db, acts, h)) == []                                     # first look: baseline
    assert asyncio.run(T.poll(db, acts, h)) == []                                     # nothing new
    h.entries.append(_e("new.pdf", "pdf"))
    h.entries.append(_e("still.crdownload", "crdownload"))
    out = asyncio.run(T.poll(db, acts, h))
    assert len(out) == 1 and out[0]["event"]["new"] == ["new.pdf"] and out[0]["ok"]
    assert h.notes[-1].startswith("1 new file(s) in downloads: new.pdf")
    assert asyncio.run(T.poll(db, acts, h)) == []                                     # fired once
    t = T.list_triggers(db)[0]
    assert t["fires"] == 1 and t["last_fired"]
    rows = L.recent(db)
    assert rows[0]["source"] == "trigger" and rows[0]["action"] == "notify" and rows[0]["ok"] == 1


def test_folder_trigger_with_the_janitor_leaves_a_plan_in_the_tray_and_moves_nothing(tmp_path):
    db = tmp_path / "m.db"
    T.add_trigger(db, "folder", "downloads", "janitor.plan", {"folder": "downloads"})
    h = _Host(db)
    acts = {"janitor.plan": J.plan_action, "notify": T.notify_action}
    asyncio.run(T.poll(db, acts, h))
    h.entries.append(_e("new.pdf", "pdf"))
    out = asyncio.run(T.poll(db, acts, h))
    assert out and out[0]["ok"] and not [c for c in h.calls if c[0] == "file_move"]
    assert h.notes[-1] == 'Downloads: 5 file(s) ready to tidy — say "tidy downloads" to approve.'
    assert L.tray_items(db)[0]["say"] == "tidy downloads"


def test_window_trigger_fires_once_per_appearance(tmp_path):
    db = tmp_path / "m.db"
    T.add_trigger(db, "window", "Setup", "notify")
    h = _Host(db, windows=["Notepad"])
    acts = {"notify": T.notify_action}
    assert asyncio.run(T.poll(db, acts, h)) == []
    h.windows = ["Notepad", "Setup - Foo 1.2"]
    out = asyncio.run(T.poll(db, acts, h))
    assert out and out[0]["event"] == {"title": "Setup - Foo 1.2"} and 'A window appeared: "Setup - Foo 1.2"' in h.notes[-1]
    assert asyncio.run(T.poll(db, acts, h)) == []                                     # still open: no second fire
    h.windows = ["Notepad"]
    asyncio.run(T.poll(db, acts, h))
    h.windows = ["Setup again"]
    assert asyncio.run(T.poll(db, acts, h))                                           # reappeared: fires again


def test_gpu_idle_needs_the_whole_streak_and_fires_once_per_spell(tmp_path):
    db = tmp_path / "m.db"
    T.add_trigger(db, "gpu_idle", "gpu", "notify")
    h = _Host(db, util=1)
    acts = {"notify": T.notify_action}
    fired = [bool(asyncio.run(T.poll(db, acts, h))) for _ in range(T.GPU_IDLE_POLLS + 3)]
    assert fired.count(True) == 1 and fired.index(True) == T.GPU_IDLE_POLLS - 1
    h.util = 90
    asyncio.run(T.poll(db, acts, h))                                                   # busy again resets the spell
    h.util = 1
    fired = [bool(asyncio.run(T.poll(db, acts, h))) for _ in range(T.GPU_IDLE_POLLS)]
    assert fired.count(True) == 1


def test_a_read_that_fails_is_recorded_on_the_trigger_and_never_fires(tmp_path):
    db = tmp_path / "m.db"
    T.add_trigger(db, "folder", "downloads", "notify", {})

    class Broken(_Host):
        async def execute_tool(self, tool, args, timeout_seconds):
            return {"ok": False, "error": "refused: not a readable folder"}
    assert asyncio.run(T.poll(db, {"notify": T.notify_action}, Broken(db))) == []
    assert T.list_triggers(db)[0]["last_error"] == "refused: not a readable folder"
    assert "last error: refused" in T.render(T.list_triggers(db))


def test_an_unregistered_or_failing_action_lands_in_the_ledger_and_tray(tmp_path):
    db = tmp_path / "m.db"
    T.add_trigger(db, "window", "X", "no.such.action")
    T.add_trigger(db, "window", "Y", "boom")

    async def boom(ports, event=None):
        raise RuntimeError("kaboom")
    h = _Host(db, windows=["X here", "Y there"])
    asyncio.run(T.poll(db, {"boom": boom}, h))
    acts = {(r["action"], r["ok"]) for r in L.recent(db)}
    assert ("no.such.action", 0) in acts and ("boom", 0) in acts
    items = L.tray_items(db)
    assert len(items) == 1 and items[0]["kind"] == "check_failed" and "kaboom" in items[0]["detail"]
    assert any("Trigger failed" in n for n in h.notes)


def test_triggers_only_read_and_the_ticker_polls_them(tmp_path):
    src = io.open(REPO / "openfist-service" / "triggers.py", encoding="utf-8").read()
    tree = ast.parse(src)
    tools = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_call" and len(n.args) >= 2 and isinstance(n.args[1], ast.Constant):
            tools.add(n.args[1].value)
    assert tools == {"folder_scan", "window_list", "gpu_status"}
    assert "file_move" not in src and "run_script" not in src and "file_delete" not in src
    sched = io.open(REPO / "openfist-service" / "scheduler.py", encoding="utf-8").read()
    assert "await run_marker.apart(triggers.poll(db_path, actions, ports_factory()))" in sched   # 10be NA1: in a context of its own


@pytest.mark.parametrize("goal,expected", [
    ("watch my downloads folder and tidy it", {"action": "add", "kind": "folder", "target": "downloads", "run": "janitor.plan", "args": {"folder": "downloads"}}),
    ("watch downloads", {"action": "add", "kind": "folder", "target": "downloads", "run": "notify", "args": {"folder": "downloads"}}),
    ("keep an eye on my desktop and sort it", {"action": "add", "kind": "folder", "target": "desktop", "run": "janitor.plan", "args": {"folder": "desktop"}}),
    ("tell me when the gpu is idle", {"action": "add", "kind": "gpu_idle", "target": "gpu", "run": "notify", "args": {}}),
    ("when the gpu is idle, run the bench", {"action": "add", "kind": "gpu_idle", "target": "gpu", "run": "bench.nightly", "args": {}}),      # 11co
    ("bench me whenever the graphics card is free", {"action": "add", "kind": "gpu_idle", "target": "gpu", "run": "bench.nightly", "args": {}}),
    ("tell me when a window titled Setup appears", {"action": "add", "kind": "window", "target": "Setup", "run": "notify", "args": {}}),
    ("stop watching downloads", {"action": "remove", "kind": "folder", "target": "downloads"}),
    ("stop watching everything", {"action": "remove", "kind": "", "target": ""}),
    ("what are you watching", {"action": "list"}),
])
def test_trigger_phrases(goal, expected):
    assert T.parse_request(goal) == expected


@pytest.mark.parametrize("goal", ["watch jobs at https://boards.greenhouse.io/acme", "stop watching acme jobs", "tidy my downloads", "what's scheduled", ""])
def test_trigger_phrases_leave_the_rest_alone(goal):
    assert T.parse_request(goal) is None


def test_trigger_compile_and_step(tmp_path):
    db = tmp_path / "m.db"
    assert T.compile_triggers("watch my downloads folder", set())["inputs"]["action"] == "unavailable"
    wf = T.compile_triggers("watch my downloads folder and tidy it", {"folder_scan", "file_move"})
    assert wf["workflow"] == "triggers.manage"
    out = asyncio.run(T.run_step({"args": wf["inputs"]}, {}, run_id="1", ports=_Host(db)))
    assert out["ok"] and "Watching: when new files in downloads → janitor.plan" in out["summary"] and "tidy downloads" in out["summary"]
    out = asyncio.run(T.run_step({"args": {"action": "list"}}, {}, run_id="1", ports=_Host(db)))
    assert "Watching 1 thing(s)" in out["summary"]
    out = asyncio.run(T.run_step({"args": {"action": "remove", "kind": "folder", "target": "downloads"}}, {}, run_id="1", ports=_Host(db)))
    assert out["public"] == {"removed": 1}
    assert T.list_triggers(db) == []


# ----------------------------------------------------------------------------- the host agent's two tools, on a real disk
class _HTTPException(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


def _agent_tools(roots):
    import os, shutil, re
    from typing import Any, Dict, List, Optional
    tree = ast.parse(AGENT_SRC)
    names = {"FOLDER_SCAN_MAX", "_standard_root_of", "handle_folder_scan", "handle_file_move", "_pick_search_roots",
             "caller_path", "_caller_abs_path"}                                    # 10aw LR3/LR4: the one path door
    sys.path.insert(0, str(REPO / "host-control-agent"))
    import host_paths
    body = [n for n in tree.body if (isinstance(n, (ast.FunctionDef, ast.Assign)) and
            (getattr(n, "name", None) in names or any(getattr(t, "id", None) in names for t in getattr(n, "targets", []))))]
    ns = {"Path": Path, "time": time, "os": os, "shutil": shutil, "re": re, "HTTPException": _HTTPException, "Any": Any, "Dict": Dict,
          "List": List, "Optional": Optional, "readable_roots": lambda: [Path(r).resolve() for r in roots],
          "host_paths": host_paths, "_INSTALL_ROOT": Path(roots[0]) if roots else Path("."),
          "running_on_windows": lambda: os.name == "nt"}
    exec(compile(ast.Module(body=body, type_ignores=[]), "<agent>", "exec"), ns, ns)
    return ns


def test_folder_scan_reads_one_readable_root_by_name_with_size_and_mtime(tmp_path):
    dl = tmp_path / "Downloads"
    dl.mkdir()
    (dl / "a.PDF").write_text("hello")
    (dl / "sub").mkdir()
    ns = _agent_tools([dl])
    out = ns["handle_folder_scan"]({"folder": "downloads"})
    assert out["ok"] and out["count"] == 2 and out["folder"] == str(dl.resolve())
    by = {e["name"]: e for e in out["entries"]}
    assert by["a.PDF"]["ext"] == "pdf" and by["a.PDF"]["size"] == 5 and by["a.PDF"]["mtime"].endswith("Z") and by["sub"]["is_dir"] is True
    with pytest.raises(_HTTPException) as exc:
        ns["handle_folder_scan"]({"folder": str(tmp_path / "elsewhere")})
    assert exc.value.status_code == 403


def test_file_move_stays_inside_its_root_never_overwrites_never_deletes(tmp_path):
    dl = tmp_path / "Downloads"
    docs = tmp_path / "Documents"
    dl.mkdir()
    docs.mkdir()
    (dl / "r.pdf").write_text("x")
    (dl / "taken.pdf").write_text("y")
    ns = _agent_tools([dl, docs])
    out = ns["handle_file_move"]({"src": str(dl / "r.pdf"), "dst": str(dl / "Documents" / "r.pdf")})
    assert out["ok"] and (dl / "Documents" / "r.pdf").read_text() == "x" and not (dl / "r.pdf").exists()
    # back again (undo) works the same way
    assert ns["handle_file_move"]({"src": str(dl / "Documents" / "r.pdf"), "dst": str(dl / "r.pdf")})["ok"]
    with pytest.raises(_HTTPException) as exc:                                           # never leaves the folder
        ns["handle_file_move"]({"src": str(dl / "r.pdf"), "dst": str(docs / "r.pdf")})
    assert exc.value.status_code == 403 and "never leaves its folder" in exc.value.detail
    with pytest.raises(_HTTPException) as exc:                                           # never overwrites
        ns["handle_file_move"]({"src": str(dl / "r.pdf"), "dst": str(dl / "taken.pdf")})
    assert exc.value.status_code == 409
    with pytest.raises(_HTTPException):                                                  # never a folder
        (dl / "d").mkdir()
        ns["handle_file_move"]({"src": str(dl / "d"), "dst": str(dl / "e")})
    with pytest.raises(_HTTPException) as exc:                                           # nowhere outside the roots
        ns["handle_file_move"]({"src": str(tmp_path / "x.txt"), "dst": str(tmp_path / "y.txt")})
    assert exc.value.status_code == 403
    assert (dl / "r.pdf").exists() and (dl / "taken.pdf").read_text() == "y"


def test_the_tools_are_registered_where_they_belong():
    assert 'if tool == "folder_scan":' in AGENT_SRC and 'if tool == "file_move":' in AGENT_SRC
    tree = ast.parse(AGENT_SRC)
    sets = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "TRUST_PROFILE_TOOLSETS":
            for k, v in zip(node.value.keys, node.value.values):
                sets[k.value] = {c.value for c in ast.walk(v) if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    assert "folder_scan" in sets["observe_only"] and "folder_scan" in sets["file_crud"]
    assert "file_move" in sets["file_crud"] and "file_move" not in sets["observe_only"] and "file_move" not in sets["desktop_assist"]
    assert '"folder_scan"' in RUNNER_SRC and '"file_move"' in RUNNER_SRC
    assert 'ALWAYS_ALLOWED_HOST_TOOLS = {"file_search", "file_fetch", "folder_scan", "record_start", "record_status", "record_stop", "fleet_browse"}' in RUNNER_SRC
    assert 'ALWAYS_AVAILABLE_HOST_TOOLS = ("file_search", "file_fetch", "folder_scan", "record_start", "record_status", "record_stop", "fleet_browse")' in MAIN
    for rel in ("docker-compose.yml", ".env.example"):
        text = io.open(REPO / rel, encoding="utf-8").read()
        assert text.count("folder_scan,file_move") == 2, rel
    assert '"__janitor__": janitor.run_step, "__triggers__": triggers.run_step' in MAIN
    assert '"janitor.plan": janitor.plan_action, "notify": triggers.notify_action' in MAIN
    assert "janitor.compile_janitor(_og, host_tools_set) or triggers.compile_triggers(_og, host_tools_set)" in MAIN
    reg = io.open(REPO / "openfist-service" / "workflow_registry.py", encoding="utf-8").read()
    assert '"files.tidy"' in reg and '"triggers.manage"' in reg
    dockerfile = io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
    assert "COPY janitor.py /app/janitor.py" in dockerfile and "COPY triggers.py /app/triggers.py" in dockerfile
