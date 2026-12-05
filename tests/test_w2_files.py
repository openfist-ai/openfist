"""Wishlist W2.4 (REQUIREMENTS 11ef): the file plane -- hashes, atomic multi-file changes, tree, grep, pictures, git.

"Done means" (wishlist A5): a five-file change applies atomically or not at all; a stale base is refused with the
current hash; a commit with a stale lock succeeds and the reply says the lock was cleared.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import file_tools as FT  # noqa: E402
import job_tools as JT  # noqa: E402
import tool_specs as TS  # noqa: E402


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture()
def plane(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    started = []

    def inside(p):
        q = Path(p) if Path(p).is_absolute() else root / p
        q = q.resolve()
        if root.resolve() not in q.parents and q != root.resolve():
            raise JT.ToolError(403, f"{q} is outside the roots")
        return q

    logs = []
    FT.bind(FT.Context(resolve_read=inside, resolve_write=inside, start_job=lambda spec: started.append(spec) or {"job": "j1", "queued": False},
                       log=logs.append))
    yield root, started, logs
    FT.CTX = None


def call(_tool, **args):
    return TS.REGISTRY[_tool].handler(TS.validate(_tool, args))


# --------------------------------------------------------------------------- get / put
def test_put_creates_only_where_nothing_was_and_get_reads_it_back(plane):
    root, _, _ = plane
    data = b"hello\r\nworld\n"
    out = call("file_put", path="a/b.txt", data=base64.b64encode(data).decode(), expect_sha="absent")
    assert out["sha256"] == sha(data) and (root / "a" / "b.txt").read_bytes() == data
    got = call("file_get", path="a/b.txt")
    assert base64.b64decode(got["data"]) == data and got["sha256"] == sha(data)
    with pytest.raises(JT.ToolError) as e:
        call("file_put", path="a/b.txt", data="", encoding="text", expect_sha="absent")
    assert e.value.status == 409 and e.value.extra["current_sha"] == sha(data)


def test_put_over_a_file_someone_changed_is_refused_with_its_current_hash(plane):
    root, _, _ = plane
    f = root / "x.cs"
    f.write_bytes(b"v1")
    read = call("file_get", path="x.cs")["sha256"]
    f.write_bytes(b"v2 -- the owner edited it meanwhile")
    with pytest.raises(JT.ToolError) as e:
        call("file_put", path="x.cs", data="mine", encoding="text", expect_sha=read)
    assert e.value.status == 409 and e.value.extra["current_sha"] == sha(b"v2 -- the owner edited it meanwhile")
    assert f.read_bytes() == b"v2 -- the owner edited it meanwhile"                         # never overwritten


def test_a_chunked_upload_lands_whole_and_a_wrong_checksum_changes_nothing(plane):
    root, _, _ = plane
    big = os.urandom(300000)
    first = call("file_put", path="big.bin", data=base64.b64encode(big[:100000]).decode(), expect_sha="absent", final=False)
    up = first["upload_id"]
    call("file_put", path="big.bin", data=base64.b64encode(big[100000:200000]).decode(), expect_sha="absent", offset=100000,
         final=False, upload_id=up)
    with pytest.raises(JT.ToolError) as e:                                                  # a chunk out of order
        call("file_put", path="big.bin", data="", expect_sha="absent", offset=50, upload_id=up, final=False)
    assert e.value.status == 409 and e.value.extra["have"] == 200000
    done = call("file_put", path="big.bin", data=base64.b64encode(big[200000:]).decode(), expect_sha="absent", offset=200000,
                upload_id=up, sha256=sha(big))
    assert done["sha256"] == sha(big) and (root / "big.bin").read_bytes() == big
    assert not list(root.glob(".big.bin.openfist-upload-*"))
    with pytest.raises(JT.ToolError) as e:
        call("file_put", path="big.bin", data="x", encoding="text", expect_sha=sha(big), sha256="0" * 64)
    assert e.value.status == 422 and (root / "big.bin").read_bytes() == big


# --------------------------------------------------------------------------- patch_apply
def _five(root):
    files = {}
    for i in range(5):
        p = root / f"src/f{i}.cs"
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(f"class F{i} {{ int x = {i}; }}\r\n".encode())
        files[p] = p.read_bytes()
    return files


def _changes(files, bad_last_base=False):
    out = []
    for n, (p, data) in enumerate(files.items()):
        out.append({"path": str(p), "base_sha": ("0" * 64) if (bad_last_base and n == 4) else sha(data),
                    "edits": [{"old": "int x", "new": "long x"}]})
    return out


def test_five_files_change_together_or_not_at_all(plane):
    root, _, _ = plane
    files = _five(root)
    with pytest.raises(JT.ToolError) as e:
        call("patch_apply", changes=_changes(files, bad_last_base=True))
    assert e.value.status == 409 and e.value.extra["path"].endswith("f4.cs")
    assert all(p.read_bytes() == data for p, data in files.items())                        # none changed
    out = call("patch_apply", changes=_changes(files))
    assert out["applied"] == 5 and all(b"long x" in p.read_bytes() for p in files)
    assert all(p.read_bytes().endswith(b"\r\n") for p in files)                             # line endings untouched
    assert not [p for p in root.rglob(".*openfist-*")]


def test_a_failure_half_way_through_the_swap_puts_every_file_back(plane, monkeypatch):
    root, _, _ = plane
    files = _five(root)
    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 6:                                                                  # mid-way: file 3's swap
            raise OSError("disk went away")
        return real(src, dst)
    monkeypatch.setattr(FT.os, "replace", flaky)
    with pytest.raises(JT.ToolError) as e:
        call("patch_apply", changes=_changes(files))
    monkeypatch.setattr(FT.os, "replace", real)
    assert e.value.status == 500 and "every file is as it was" in e.value.detail
    assert all(p.read_bytes() == data for p, data in files.items())
    assert not [p for p in root.rglob(".*openfist-*")]


def test_an_edit_must_match_exactly_once_and_dry_run_changes_nothing(plane):
    root, _, _ = plane
    p = root / "dup.txt"
    p.write_text("same\nsame\n")
    with pytest.raises(JT.ToolError) as e:
        call("patch_apply", changes=[{"path": str(p), "base_sha": sha(p.read_bytes()), "edits": [{"old": "same", "new": "x"}]}])
    assert e.value.extra["occurrences"] == 2
    dry = call("patch_apply", dry_run=True, changes=[{"path": str(p), "base_sha": sha(p.read_bytes()), "content": "new\n"},
                                                     {"path": str(root / "made.txt"), "base_sha": "absent", "content": "made\n"}])
    assert dry["dry_run"] and "+new" in dry["files"][0]["diff"] and p.read_text() == "same\nsame\n" and not (root / "made.txt").exists()


def test_create_and_delete_in_one_change_set(plane):
    root, _, _ = plane
    old = root / "old.txt"
    old.write_text("bye")
    out = call("patch_apply", changes=[{"path": str(old), "base_sha": sha(b"bye"), "delete": True},
                                       {"path": str(root / "new.txt"), "base_sha": "absent", "content": "hi"}])
    assert out["applied"] == 2 and not old.exists() and (root / "new.txt").read_text() == "hi"
    with pytest.raises(TS.ToolArgsError):
        TS.validate("patch_apply", {"changes": [{"path": "x", "base_sha": "absent", "content": "a", "delete": True}]})


def test_the_roots_are_the_agents(plane):
    with pytest.raises(JT.ToolError) as e:
        call("file_put", path="../../outside.txt", data="x", encoding="text", expect_sha="absent")
    assert e.value.status == 403


# --------------------------------------------------------------------------- tree, grep, archive, pictures
def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                               "GIT_COMMITTER_EMAIL": "t@t"})


needs_git = pytest.mark.skipif(not shutil.which("git"), reason="git is not installed")


@needs_git
def test_tree_and_grep_skip_what_git_ignores(plane, monkeypatch):
    root, _, _ = plane
    _git(root, "init", "-q")
    (root / ".gitignore").write_text("build/\n")
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("def mount():\n    return 'horse'\n")
    (root / "build").mkdir()
    (root / "build" / "out.py").write_text("horse = 1\n")
    t = call("tree", path=str(root))
    paths = [e["path"] for e in t["entries"]]
    assert "src/a.py" in paths and "src" in paths and not any(p.startswith("build") for p in paths)
    monkeypatch.setattr(FT.shutil, "which", lambda name: None)                               # the Python engine
    g = call("grep", path=str(root), pattern="horse", context=1)
    assert g["engine"] == "python" and [m["path"].replace("\\", "/").split("/")[-1] for m in g["matches"]] == ["a.py"]
    assert g["matches"][0]["before"] == ["def mount():"]


def test_archive_zips_what_it_is_given(plane):
    root, _, _ = plane
    (root / "d").mkdir()
    (root / "d" / "one.txt").write_text("1")
    (root / "two.txt").write_text("2")
    out = call("archive", paths=[str(root / "d"), str(root / "two.txt")], dest=str(root / "out.zip"))
    import zipfile
    assert out["files"] == 2 and sorted(zipfile.ZipFile(root / "out.zip").namelist()) == ["d/one.txt", "two.txt"]


def test_image_fetch_sends_a_small_jpeg_and_the_originals_hash(plane):
    PIL = pytest.importorskip("PIL.Image")
    root, _, _ = plane
    img = PIL.new("RGB", (2560, 1440), (200, 30, 30))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    png = buf.getvalue()
    (root / "shots").mkdir()
    for n in range(3):
        (root / "shots" / f"look-{n}.png").write_bytes(png)
    out = call("image_fetch", glob=str(root / "shots" / "look-*.png"), limit=2)
    assert out["matched"] == 3 and out["truncated"] and len(out["images"]) == 2
    first = out["images"][0]
    assert first["sha256"] == sha(png) and max(first["out_width"], first["out_height"]) == 1200
    assert base64.b64decode(first["jpeg_base64"])[:2] == b"\xff\xd8" and first["bytes"] < first["original_bytes"]
    with pytest.raises(TS.ToolArgsError):
        TS.validate("image_fetch", {})                                                       # a path or a glob


# --------------------------------------------------------------------------- git
@needs_git
def test_git_status_add_commit_log_structured(plane):
    root, _, _ = plane
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("1")
    st = call("git", repo=str(root), op="status")
    assert st["changes"] == [{"path": "a.txt", "index": "?", "worktree": "?"}] and not st["clean"]
    assert call("git", repo=str(root), op="add", paths=["a.txt"])["ok"]
    c = call("git", repo=str(root), op="commit", message="first: it's \"quoted\"\n\nbody")
    assert c["ok"] and len(c["sha"]) == 40 and c["status"]["clean"]
    log = call("git", repo=str(root), op="log")
    assert log["commits"][0]["subject"] == 'first: it\'s "quoted"' and log["commits"][0]["sha"] == c["sha"]


@needs_git
def test_a_stale_index_lock_is_cleared_and_said_a_fresh_one_is_left_alone(plane):
    root, _, logs = plane
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("1")
    lock = root / ".git" / "index.lock"
    lock.write_text("")
    with pytest.raises(JT.ToolError) as e:                                                   # fresh: another git may be working
        call("git", repo=str(root), op="add", paths=["a.txt"])
    assert e.value.status == 409 and lock.exists()
    old = time.time() - 600
    os.utime(lock, (old, old))
    out = call("git", repo=str(root), op="add", paths=["a.txt"])
    assert out["ok"] and "cleared a stale" in out["cleared_stale_lock"] and not lock.exists()   # (a fresh lock above was refused)
    assert any("cleared a stale" in line for line in logs)                                  # and the agent's log says so
    assert call("git", repo=str(root), op="commit", message="after the lock")["ok"]


@needs_git
def test_push_is_a_job_that_holds_the_repo(plane):
    root, started, _ = plane
    _git(root, "init", "-q")
    out = call("git", repo=str(root), op="push", remote="origin", name="main")
    assert out["job"] == "j1" and "push origin main" in started[0]["script"]
    if os.name == "nt":                                                                      # the job exits with git's own code
        assert started[0]["script"].rstrip().endswith("exit $LASTEXITCODE") and started[0]["language"] == "powershell"
    assert started[0]["holds"] == [f"repo:{root.resolve()}"] and started[0]["cwd"] == str(root.resolve())
    with pytest.raises(TS.ToolArgsError):
        TS.validate("git", {"repo": "x", "op": "push", "remote": "origin; rm -rf /"})       # no shell in a remote name


@needs_git
def test_a_scoped_keys_git_goes_through_the_agents_runner_and_trusts_only_its_repo(tmp_path):
    """W2.7 review: the git tool ran inside the elevated agent, so a hook a scoped key planted would have run elevated.
    The agent hands in a runner (the standard-user token for such a key); safe.directory names only this repo."""
    root = tmp_path / "r"
    root.mkdir()
    _git(root, "init", "-q")
    seen = []

    def run(argv, cwd, timeout, env):
        seen.append(argv)
        r = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr
    FT.bind(FT.Context(resolve_read=lambda p: Path(p), resolve_write=lambda p: Path(p), start_job=lambda s: {}, run=run,
                       standard_user=lambda: True))
    try:
        assert call("git", repo=str(root), op="status")["ok"]
        assert seen and seen[0][:3] == ["git", "-c", "core.quotepath=off"]
        assert ["-c", "safe.directory=" + str(root).replace("\\", "/")] == seen[0][3:5]
    finally:
        FT.CTX = None



@needs_git
def test_an_old_lock_is_cleared_even_while_some_other_git_runs_but_never_one_a_process_holds(plane, monkeypatch):
    """2026-11-28: "no git running anywhere" blocked the cleanup during a pre-push (the push is a running git). The
    question is whether a process holds THIS lock open."""
    root, _, _ = plane
    _git(root, "init", "-q")
    lock = root / ".git" / "index.lock"
    lock.write_text("")
    old = time.time() - 600
    os.utime(lock, (old, old))
    monkeypatch.setattr(FT, "_git_running", lambda: True)                                   # some unrelated git
    held = open(lock, "r+b") if os.name != "nt" else None
    if os.name == "nt":                                                                       # hold it the way a working git does
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        held = k32.CreateFileW(str(lock), 0x40000000, 0, None, 3, 0x80, None)
    try:
        if os.path.isdir("/proc") or os.name == "nt":
            assert FT.lock_in_use(lock) is True
            with pytest.raises(JT.ToolError):
                FT.clear_stale_lock(root)
    finally:
        if os.name == "nt":
            k32.CloseHandle(held)
        else:
            held.close()
    if os.path.isdir("/proc") or os.name == "nt":
        assert FT.lock_in_use(lock) is False
        assert "held by no process" in FT.clear_stale_lock(root) and not lock.exists()
