"""Wishlist W3.1 (REQUIREMENTS 11en): deleting becomes moving to a same-volume trash that only the owner empties.

"Done means" (PLAN 10am.4): "delete the build folder" done by a key is undone by trash_restore with every sha back.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import file_tools as FT  # noqa: E402
import job_tools as JT  # noqa: E402
import tool_specs as TS  # noqa: E402
import trash as TR  # noqa: E402


@pytest.fixture()
def plane(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    (tmp_path / "trash-root").mkdir()
    monkeypatch.setenv("OPENFIST_TRASH_ROOT", str(tmp_path / "trash-root"))            # never a real drive's root
    who = {"caller": "owner"}

    def inside(p):
        q = Path(p) if Path(p).is_absolute() else root / p
        q = q.resolve()
        if root.resolve() not in q.parents and q != root.resolve():
            raise JT.ToolError(403, f"{q} is outside the roots")
        return q
    logs = []
    FT.bind(FT.Context(resolve_read=inside, resolve_write=inside, start_job=lambda spec: {"job": "j1"}, log=logs.append,
                       state_dir=tmp_path / "state", caller=lambda: who["caller"]))
    yield root, tmp_path, logs, who
    FT.CTX = None


def call(_tool, **args):
    return TS.REGISTRY[_tool].handler(TS.validate(_tool, args))


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _build(root: Path) -> dict:
    files = {}
    for rel in ("build/app.dll", "build/obj/x.o", "build/obj/deep/y.o", "notes.txt"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(os.urandom(200) + rel.encode())
        files[p] = sha(p)
    return files


def test_delete_the_build_folder_then_undo_it_with_every_sha_back(plane):
    root, _, logs, _ = plane
    files = _build(root)
    out = call("file_trash", paths=["build", "notes.txt"], label="delete the build folder")
    assert out["ok"] and not (root / "build").exists() and not (root / "notes.txt").exists()
    kinds = {Path(i["path"]).name: i["kind"] for i in out["items"]}
    assert kinds == {"build": "folder", "notes.txt": "file"}
    folder_item = next(i for i in out["items"] if i["kind"] == "folder")
    assert folder_item["files"] == 3
    for it in out["items"]:
        assert Path(it["trashed_as"]).exists() and TR.TRASH_DIR_NAME in Path(it["trashed_as"]).parts
    back = call("trash_restore", id=out["id"])
    assert back["ok"] and all(r["restored"] and not r["beside"] for r in back["items"])
    for p, digest in files.items():
        assert sha(p) == digest, p
    assert not Path(out["items"][0]["trashed_as"]).parent.exists()                    # no empty folder left behind
    assert call("trash_list")["trash"][0]["restored"]["by"] == "owner"
    assert any(line.startswith("TRASH ") for line in logs)


def test_a_path_that_exists_again_is_never_overwritten_it_comes_back_beside_it(plane):
    root, _, _, _ = plane
    (root / "a.txt").write_bytes(b"old\n")
    tid = call("file_trash", paths=["a.txt"])["id"]
    (root / "a.txt").write_bytes(b"new work since\n")
    back = call("trash_restore", id=tid)
    row = back["items"][0]
    assert row["beside"] and (root / "a.txt").read_bytes() == b"new work since\n"
    assert Path(row["to"]).read_bytes() == b"old\n" and row["sha_ok"] is True
    with pytest.raises(JT.ToolError) as e:
        call("trash_restore", id=tid)
    assert e.value.status == 409                                                       # once


def test_a_move_that_fails_part_way_moves_nothing(plane, monkeypatch):
    root, _, _, _ = plane
    (root / "one.txt").write_bytes(b"1")
    (root / "two.txt").write_bytes(b"2")
    real = os.rename
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 2 and TR.TRASH_DIR_NAME in str(dst):
            raise PermissionError("in use")
        return real(src, dst)
    monkeypatch.setattr(TR.os, "rename", flaky)
    with pytest.raises(JT.ToolError) as e:
        call("file_trash", paths=["one.txt", "two.txt"])
    assert e.value.status == 409 and "nothing was moved" in e.value.detail
    assert (root / "one.txt").read_bytes() == b"1" and (root / "two.txt").read_bytes() == b"2"


def test_outside_the_roots_missing_paths_and_the_trash_itself_are_refused(plane):
    root, tmp, _, _ = plane
    (tmp / "outside.txt").write_bytes(b"x")
    with pytest.raises(JT.ToolError) as e:
        call("file_trash", paths=[str(tmp / "outside.txt")])
    assert e.value.status == 403 and (tmp / "outside.txt").exists()
    with pytest.raises(JT.ToolError) as e:
        call("file_trash", paths=["nope.txt"])
    assert e.value.status == 404
    (root / "t.txt").write_bytes(b"t")
    tr = Path(call("file_trash", paths=["t.txt"])["items"][0]["trashed_as"])
    assert TR.TRASH_DIR_NAME in tr.parts


def test_the_trash_is_on_the_items_volume_and_a_named_root_comes_first(tmp_path, monkeypatch):
    item = tmp_path / "a" / "b" / "c.txt"
    item.parent.mkdir(parents=True)
    item.write_bytes(b"x")
    chain = TR._same_volume_chain(item)
    assert chain[-1] == item.parent and chain == sorted(chain, key=lambda p: len(p.parts))   # the top first, never the item
    named = tmp_path / "named"
    named.mkdir()
    monkeypatch.setenv("OPENFIST_TRASH_ROOT", str(named))
    assert TR.volume_trash(item) == named / TR.TRASH_DIR_NAME
    monkeypatch.setattr(TR, "_same_volume", lambda a, b: False)                       # a root on another volume is passed over
    monkeypatch.setattr(TR, "_same_volume_chain", lambda p: [tmp_path / "a"])
    assert TR.volume_trash(item) == tmp_path / "a" / TR.TRASH_DIR_NAME


def test_a_scoped_key_sees_and_restores_only_its_own_trash(plane):
    root, _, _, who = plane
    (root / "o.txt").write_bytes(b"o")
    owners = call("file_trash", paths=["o.txt"])["id"]
    who["caller"] = "k9z8y7"
    assert call("trash_list")["trash"] == []
    with pytest.raises(JT.ToolError) as e:
        call("trash_restore", id=owners)
    assert e.value.status == 404


def test_nothing_in_the_trash_tools_deletes():
    src = (REPO / "host-control-agent" / "trash.py").read_text(encoding="utf-8")
    for word in ("unlink(", "rmtree", "os.remove(", "shutil.move"):
        assert word not in src, word
    assert src.count("rmdir()") == 2                                                  # the empty probe, the emptied <id> folder
