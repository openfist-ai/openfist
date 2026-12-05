"""Wishlist W3.0 (REQUIREMENTS 11em): changesets (B4) and git checkpoints (A6) -- a change you can take back.

"Done means" (PLAN 10am.4): a five-file changeset rolled back gives every original sha; an edit made after the apply
blocks the rollback with a 409 naming that file; checkpoint then restore in a repo leaves HEAD, the branch and the
index as they were and the files as checkpointed. End to end over HTTP in tests/integration/test_host_agent_live.py.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import changesets as CS  # noqa: E402
import file_tools as FT  # noqa: E402
import job_tools as JT  # noqa: E402
import tool_specs as TS  # noqa: E402
from quiet_spawn import quiet_run  # noqa: E402

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture()
def plane(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    who = {"caller": "owner"}

    def inside(p):
        q = Path(p) if Path(p).is_absolute() else root / p
        q = q.resolve()
        if root.resolve() not in q.parents and q != root.resolve():
            raise JT.ToolError(403, f"{q} is outside the roots")
        return q
    logs = []
    FT.bind(FT.Context(resolve_read=inside, resolve_write=inside, start_job=lambda spec: {"job": "j1", "queued": False},
                       log=logs.append, state_dir=tmp_path / "state", caller=lambda: who["caller"]))
    yield root, tmp_path / "state", logs, who
    FT.CTX = None


def call(_tool, **args):
    return TS.REGISTRY[_tool].handler(TS.validate(_tool, args))


def _five(root):
    files = {}
    for i in range(4):
        p = root / f"src/f{i}.cs"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(f"class F{i} {{ int x = {i}; }}\r\n".encode())
        files[p] = p.read_bytes()
    (root / "gone.txt").write_bytes(b"delete me\n")
    files[root / "gone.txt"] = b"delete me\n"
    changes = [{"path": f"src/f{i}.cs", "base_sha": sha(files[root / f"src/f{i}.cs"]),
                "edits": [{"old": f"x = {i}", "new": f"x = {i + 100}"}]} for i in range(4)]
    changes.append({"path": "gone.txt", "base_sha": sha(b"delete me\n"), "delete": True})
    changes.append({"path": "src/new.cs", "base_sha": "absent", "content": "class New {}\n"})
    return files, changes


def test_a_changeset_applies_keeps_its_record_and_rolls_back_to_every_original_byte(plane):
    root, state, logs, _ = plane
    files, changes = _five(root)
    out = call("changeset_apply", changes=changes, label="rename x")
    cid = out["id"]
    assert out["applied"] == 6 and (root / "src/f1.cs").read_bytes() == b"class F1 { int x = 101; }\r\n"
    assert not (root / "gone.txt").exists() and (root / "src/new.cs").exists()
    man = json.loads((state / "changesets" / cid / "manifest.json").read_text())
    assert man["applied"] is True and man["label"] == "rename x" and len(man["files"]) == 6
    listed = call("changeset_list")["changesets"]
    assert listed[0]["id"] == cid and listed[0]["rolled_back"] is None
    back = call("changeset_rollback", id=cid)
    assert back["restored"] == 6
    for p, data in files.items():
        assert p.read_bytes() == data, p                                               # every original byte, CRLF too
    assert not (root / "src/new.cs").exists()                                          # what it created is gone again
    assert call("changeset_show", id=cid)["rolled_back"]["by"] == "owner"
    with pytest.raises(JT.ToolError) as e:
        call("changeset_rollback", id=cid)
    assert e.value.status == 409                                                       # only once
    assert any("CHANGESET" in line and "rolled back" in line for line in logs)


def test_an_edit_made_after_the_apply_blocks_the_rollback_and_force_keeps_it(plane):
    root, state, _, _ = plane
    files, changes = _five(root)
    cid = call("changeset_apply", changes=changes)["id"]
    (root / "src/f2.cs").write_bytes(b"the owner's own work since\n")
    with pytest.raises(JT.ToolError) as e:
        call("changeset_rollback", id=cid)
    assert e.value.status == 409 and [c["path"] for c in e.value.extra["changed"]] == [str((root / "src/f2.cs").resolve())]
    assert (root / "src/f0.cs").read_bytes() == b"class F0 { int x = 100; }\r\n"     # nothing was rolled back
    assert (root / "src/f1.cs").read_bytes() == b"class F1 { int x = 101; }\r\n"
    out = call("changeset_rollback", id=cid, force=True)
    kept = Path(out["displaced"][0]["kept_as"])
    assert kept.read_bytes() == b"the owner's own work since\n"                       # his work is in the record
    for p, data in files.items():
        assert p.read_bytes() == data, p


def test_a_failed_apply_moves_nothing_and_cannot_be_rolled_back(plane, monkeypatch):
    root, _, _, _ = plane
    files, changes = _five(root)
    monkeypatch.setattr(FT, "commit_plan", lambda plan: (_ for _ in ()).throw(JT.ToolError(500, "disk full")))
    with pytest.raises(JT.ToolError):
        call("changeset_apply", changes=changes)
    for p, data in files.items():
        assert p.read_bytes() == data
    cid = call("changeset_list")["changesets"][0]["id"]
    with pytest.raises(JT.ToolError) as e:
        call("changeset_rollback", id=cid)
    assert e.value.status == 409 and "never applied" in e.value.detail


def test_a_scoped_key_sees_and_rolls_back_only_its_own_changesets(plane):
    root, _, _, who = plane
    (root / "a.txt").write_bytes(b"a\n")
    owners = call("changeset_apply", changes=[{"path": "a.txt", "base_sha": sha(b"a\n"), "content": "b\n"}])["id"]
    who["caller"] = "k1x2y3"
    assert call("changeset_list")["changesets"] == []
    with pytest.raises(JT.ToolError) as e:
        call("changeset_rollback", id=owners)
    assert e.value.status == 404                                                       # not even acknowledged
    mine = call("changeset_apply", changes=[{"path": "b.txt", "base_sha": "absent", "content": "x\n"}])["id"]
    assert [c["id"] for c in call("changeset_list")["changesets"]] == [mine]
    who["caller"] = "owner"
    assert {c["id"] for c in call("changeset_list")["changesets"]} == {owners, mine}   # the owner sees all


def test_a_changeset_is_planned_exactly_as_patch_apply_plans():
    body = io_read(REPO / "host-control-agent" / "changesets.py")
    assert "FT.plan_changes(a.changes)" in body and body.index("_write_manifest(cid, man)") < body.index("FT.commit_plan(plan)")


def io_read(p):
    return Path(p).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- git checkpoints
def _git(repo, *args):
    r = quiet_run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=60,
                  env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@needs_git
def test_checkpoint_and_restore_leave_the_branch_and_index_alone_and_bring_back_the_bytes(plane):
    root, _, _, _ = plane
    _git(root, "init", "-q")
    (root / ".gitignore").write_bytes(b"build/\n")
    (root / "game.cs").write_bytes(b"class Game {}\r\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "first")
    (root / "game.cs").write_bytes(b"class Game { int hp; }\r\n")                       # an uncommitted edit
    (root / "notes.txt").write_bytes(b"untracked, not ignored\n")
    (root / "build").mkdir()
    (root / "build" / "out.dll").write_bytes(b"ignored")
    _git(root, "add", "game.cs")                                                        # something staged
    head, branch = _git(root, "rev-parse", "HEAD"), _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    index_before = (root / ".git" / "index").read_bytes()
    cp = call("git", repo=str(root), op="checkpoint", message="before the risky part")
    assert cp["ref"].startswith("refs/openfist/checkpoints/") and cp["head"] == head
    assert _git(root, "rev-parse", "HEAD") == head and _git(root, "rev-parse", "--abbrev-ref", "HEAD") == branch
    assert (root / ".git" / "index").read_bytes() == index_before                      # his staging untouched
    assert "notes.txt" in _git(root, "ls-tree", "-r", "--name-only", cp["sha"])
    assert "build/out.dll" not in _git(root, "ls-tree", "-r", "--name-only", cp["sha"])
    # the risky part
    (root / "game.cs").write_bytes(b"broken\n")
    (root / "notes.txt").unlink()
    (root / "extra.txt").write_bytes(b"made after the checkpoint\n")
    listed = call("git", repo=str(root), op="checkpoints")["checkpoints"]
    assert listed[0]["ref"] == cp["ref"] and "before the risky part" in listed[0]["subject"]
    out = call("git", repo=str(root), op="restore", ref=cp["ref"].rsplit("/", 1)[-1])
    assert (root / "game.cs").read_bytes() == b"class Game { int hp; }\r\n"            # exact bytes, CRLF kept
    assert (root / "notes.txt").read_bytes() == b"untracked, not ignored\n"
    assert out["not_removed"] == ["extra.txt"] and (root / "extra.txt").exists()       # listed, never removed
    assert _git(root, "rev-parse", "HEAD") == head and (root / ".git" / "index").read_bytes() == index_before
    undo = call("git", repo=str(root), op="restore", ref=out["before_restore"])        # the restore is undoable
    assert (root / "game.cs").read_bytes() == b"broken\n"
    assert undo["not_removed"] == ["notes.txt"] and (root / "notes.txt").exists()      # back again: listed, not removed


@needs_git
def test_a_checkpoint_keeps_the_bytes_on_disk_even_where_the_index_holds_a_converted_blob(plane):
    """2026-11-28 on desk-pc: core.autocrlf=true staged LF blobs for CRLF files; a checkpoint built from a copy of the
    index kept them, and the restore wrote LF. The checkpoint must hash the files themselves."""
    root, _, _, _ = plane
    _git(root, "init", "-q")
    _git(root, "config", "core.autocrlf", "true")                                        # as on his Windows machines
    (root / "crlf.cs").write_bytes(b"a\r\nb\r\n")
    (root / "lf.cs").write_bytes(b"a\nb\n")
    _git(root, "add", "-A")                                                              # the index now holds converted blobs
    cp = call("git", repo=str(root), op="checkpoint")
    (root / "crlf.cs").write_bytes(b"x\n")
    (root / "lf.cs").write_bytes(b"x\n")
    call("git", repo=str(root), op="restore", ref=cp["ref"])
    assert (root / "crlf.cs").read_bytes() == b"a\r\nb\r\n" and (root / "lf.cs").read_bytes() == b"a\nb\n"


@needs_git
def test_restoring_a_checkpoint_that_does_not_exist_is_a_404(plane):
    root, _, _, _ = plane
    _git(root, "init", "-q")
    with pytest.raises(JT.ToolError) as e:
        call("git", repo=str(root), op="restore", ref="20990101-000000-abcd")
    assert e.value.status == 404
