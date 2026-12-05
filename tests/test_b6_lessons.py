"""11fj.14 -- wishlist B6: a project's memory -- a repeated build error retrieves the lesson from the last time it was
fixed (the wishlist's done-means). Driven through the code worker's own red and green results with a fake host."""
import asyncio
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import code_worker as CW  # noqa: E402
import lessons as L  # noqa: E402

DIFF = "--- a/lamp.py\n+++ b/lamp.py\n@@ -3 +3 @@\n-    return n + 1\n+    return n\n"


def host(diags):
    async def call(tool, a, timeout=60):
        if tool == "build_parse":
            return {"ok": True, "errors": len([d for d in diags() if d["severity"] == "error"]), "warnings": 0, "diagnostics": diags()}
        if tool == "changeset_show":
            return {"ok": True, "diff": [DIFF]}
        return {"ok": True}
    return call


def test_a_repeated_build_error_brings_back_last_times_fix(tmp_path):
    db = str(tmp_path / "m.db")
    p = {"id": 3, "name": "lamp", "folder": str(tmp_path / "lamp"), "_db": db}
    err = [{"severity": "error", "file": str(tmp_path / "lamp" / "lamp.py"), "line": 3, "code": "E0425", "message": "cannot find value `count` in this scope (line 3)"}]
    now = {"diags": err}
    call = host(lambda: now["diags"])
    t1 = {"id": 7, "state": {}}
    ok, text = asyncio.run(CW._digest_build(call, p, 1, "error", t1))
    assert not ok and "A LESSON" not in text and t1["state"]["code"]["red"]["kind"] == "build"
    code = CW.state(t1["state"])                                   # what code_edit records
    code["edits"] = 1
    code["edited_files"] = ["lamp.py"]
    code["changesets"] = ["cs-1"]
    now["diags"] = []
    ok, text = asyncio.run(CW._digest_build(call, p, 0, "ok", t1))
    assert ok and "red" not in t1["state"]["code"]
    L.committed(p, t1, "abc123def4567")
    # a later task, the same error on another line with another name: the lesson comes back with the fix
    now["diags"] = [{"severity": "error", "file": str(tmp_path / "lamp" / "lamp.py"), "line": 9, "code": "E0425", "message": "cannot find value `total` in this scope (line 9)"}]
    t2 = {"id": 8, "state": {}}
    ok, text = asyncio.run(CW._digest_build(call, p, 1, "error", t2))
    assert not ok and "A LESSON FROM THIS PROJECT" in text and "task 7" in text and "commit abc123def4" in text
    assert "lamp.py" in text and "-    return n + 1" in text
    rows = L.listing(db=db)
    assert len(rows) == 1 and rows[0]["uses"] == 1 and rows[0]["commit"] == "abc123def4567"


def test_another_projects_lesson_is_not_this_ones(tmp_path):
    db = str(tmp_path / "m.db")
    L.learn({"id": 1, "_db": db}, {"id": 1}, {"red": {"signatures": [{"sig": L.signature("a.py", "E1", "boom"), "error": "boom", "file": "a.py"}]},
                                              "edited_files": ["a.py"]}, "diff")
    assert L.lookup({"id": 2, "_db": db}, [{"file": "a.py", "code": "E1", "message": "boom"}]) == []
    assert L.lookup({"id": 1, "_db": db}, [{"file": "/x/a.py", "code": "E1", "message": "boom"}])[0]["fix"] == "diff"


def test_the_signature_ignores_numbers_and_quoted_names():
    assert L.signature("C:\\src\\Lamp.cs", "CS0103", "The name 'count' does not exist (12,5)") == \
        L.signature("/home/a/lamp.cs", "cs0103", "The name 'total' does not exist (40,1)")


def test_the_words(tmp_path):
    assert L.compile_lessons("what lessons have you learned on lamp?", set())["inputs"] == {"op": "list", "project": "lamp"}
    assert L.compile_lessons("forget lesson 4", set())["inputs"] == {"op": "forget", "id": 4}
    assert L.compile_lessons("lessons in piano", set()) is None

    class Ports:
        db_path = str(tmp_path / "m.db")
    out = asyncio.run(L.run_step({"args": {"op": "list", "project": ""}}, {}, run_id="1", ports=Ports()))
    assert out["summary"].startswith("No lessons yet.")


def test_no_database_no_lesson_and_no_error():
    assert L.lookup({"id": 1}, [{"file": "a", "code": "", "message": "x"}]) == []
    src = io.open(REPO / "openfist-service" / "task_tools.py", encoding="utf-8").read()
    assert "dict(p, _db=ports.db_path)" in src, "a lesson lives in the task's own database, never a default path"
