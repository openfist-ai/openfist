"""file_tools.py -- a file plane fit for engineering (wishlist W2.4: A5, F9, F10).

What an outside agent's build loop did by hand, every time (wishlist A5): move each patch as files, check md5s after every
transfer, dry-run on a scratch copy, refuse to apply over a changed base -- the only safe way with two writers (the owner
and the agent) in one tree. Git writes needed a helper because the outside agent's mount left `index.lock` behind (F9).
Every screenshot was a 1.3-2.7 MB PNG the caller shrank itself (F10). Now the agent does it:

  file_get     read a file (or a chunk of it) with its sha256
  file_put     write a file, chunked if large, ONLY over the content it expects (`expect_sha`, or "absent" for a new
               file): a file someone else changed meanwhile is refused with its current hash, never overwritten
  patch_apply  a multi-file change, all or nothing: every base hash checked, every `old` found exactly once, written
               beside the originals, swapped in, and every file put back if any swap fails; `dry_run` and a diff
  tree         a folder, git-ignore aware
  grep         ripgrep when it is installed, a Python walk otherwise (nothing is ever downloaded)
  image_fetch  pictures as JPEG at <= 1,200 px with the original's sha256, in batches
  archive      a zip of files or folders
  git          status / diff / log / show / add / commit / branch / checkout / stash / fetch / rev_parse with
               structured results, `push` as a job (pre-push hooks run for minutes); a stale `index.lock` (older than
               2 minutes, no git running) is cleared and the reply says so

Where it may read and write is the agent's own rule (resolve_read / resolve_write, the same functions the existing
file tools use); this module adds no roots of its own.
"""
from __future__ import annotations

import base64
import difflib
import fnmatch
import glob as globmod
import hashlib
import io
import os
import re
import shutil
import subprocess
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, NamedTuple, Optional, Tuple

from pydantic import Field, model_validator

try:
    import job_tools
    import proc_tree
    import tool_specs
    from quiet_spawn import quiet_run
except ImportError:  # pragma: no cover
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    import job_tools  # noqa: E402
    import proc_tree  # noqa: E402
    import tool_specs  # noqa: E402
    from quiet_spawn import quiet_run  # noqa: E402

ToolError = job_tools.ToolError
MAX_CHUNK = 8 * 1024 * 1024
DIFF_LIMIT = 20000
STALE_LOCK_SECONDS = 120.0
SHA_RE = r"^(?:[0-9a-f]{64}|absent|any)$"


class Context:
    def __init__(self, resolve_read: Callable[[str], Path], resolve_write: Callable[[str], Path],
                 start_job: Callable[[Dict[str, Any]], Dict[str, Any]], log: Callable[[str], None] = print,
                 run: Optional[Callable[[List[str], Path, float, Dict[str, str]], Tuple[int, str, str]]] = None,
                 standard_user: Callable[[], bool] = lambda: False, state_dir: Optional[Path] = None,
                 caller: Callable[[], str] = lambda: "owner") -> None:
        # run: how git is started. The agent hands in one that uses the standard-user token for a scoped key that may
        # not elevate -- a hook in .git/hooks must never run at the agent's level for such a key (W2.7 review)
        # state_dir: where records the agent keeps live (W3.0 changesets); caller: "owner", or the scoped key's id
        self.resolve_read, self.resolve_write, self.start_job, self.log = resolve_read, resolve_write, start_job, log
        self.run, self.standard_user, self.state_dir, self.caller = run, standard_user, state_dir, caller


CTX: Optional[Context] = None


def ctx() -> Context:
    if CTX is None:
        raise RuntimeError("file tools are not bound to an agent")
    return CTX


def bind(context: Context) -> None:
    global CTX
    CTX = context


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def current_sha(path: Path) -> str:
    return sha256_file(path) if path.is_file() else "absent"


def _expect(path: Path, expect: str) -> None:
    if expect == "any":
        return
    now = current_sha(path)
    if now != expect:
        raise ToolError(409, f"{path} has changed since you read it (expected {expect[:12]}, it is {now[:12]}); "
                             "read it again and re-apply", path=str(path), current_sha=now)


# --------------------------------------------------------------------------- models
class FileGetArgs(tool_specs.ToolArgs):
    path: str
    offset: int = Field(0, ge=0)
    length: int = Field(4 * 1024 * 1024, ge=1, le=MAX_CHUNK)
    encoding: Literal["base64", "text"] = "base64"


class FilePutArgs(tool_specs.ToolArgs):
    path: str
    data: str = Field("", description="This chunk's bytes: base64, or text when encoding is text")
    encoding: Literal["base64", "text"] = "base64"
    expect_sha: str = Field(..., pattern=SHA_RE, description='sha256 of the file this replaces, "absent" for a new file, "any" to overwrite blindly')
    offset: int = Field(0, ge=0, description="Where this chunk goes in the upload (0 for the first)")
    final: bool = Field(True, description="This is the last chunk: check and swap the file in")
    upload_id: str = Field("", pattern=r"^[0-9a-f]{0,32}$", description="From the first chunk's reply, for the chunks after it")
    sha256: str = Field("", pattern=r"^(?:[0-9a-f]{64})?$", description="Optional: the whole new file's sha256, checked before the swap")


class Edit(tool_specs.ToolArgs):
    old: str = Field(..., min_length=1)
    new: str = ""


class Change(tool_specs.ToolArgs):
    path: str
    base_sha: str = Field(..., pattern=SHA_RE)
    edits: Optional[List[Edit]] = None
    content: Optional[str] = None
    delete: bool = False

    @model_validator(mode="after")
    def one_kind(self) -> "Change":
        kinds = sum([self.edits is not None, self.content is not None, bool(self.delete)])
        if kinds != 1:
            raise ValueError("each change is exactly one of: edits, content, delete")
        return self


class PatchArgs(tool_specs.ToolArgs):
    changes: List[Change] = Field(..., min_length=1, max_length=500)
    dry_run: bool = False


class TreeArgs(tool_specs.ToolArgs):
    path: str
    depth: int = Field(3, ge=1, le=12)
    gitignore: bool = True
    limit: int = Field(2000, ge=1, le=20000)


class GrepArgs(tool_specs.ToolArgs):
    pattern: str = Field(..., min_length=1)
    path: str
    glob: str = ""
    ignore_case: bool = False
    fixed: bool = False
    context: int = Field(0, ge=0, le=5)
    max_matches: int = Field(200, ge=1, le=5000)
    gitignore: bool = True


class ImageFetchArgs(tool_specs.ToolArgs):
    path: str = ""
    glob: str = Field("", description="e.g. E:/project/logs/look-*.png")
    max_side: int = Field(1200, ge=64, le=4096)
    quality: int = Field(80, ge=30, le=95)
    crop: Optional[List[int]] = Field(None, min_length=4, max_length=4, description="[left, top, width, height] in the original's pixels")
    limit: int = Field(8, ge=1, le=32)

    @model_validator(mode="after")
    def path_or_glob(self) -> "ImageFetchArgs":
        if bool(self.path) == bool(self.glob):
            raise ValueError("give exactly one of path or glob")
        return self


class ArchiveArgs(tool_specs.ToolArgs):
    paths: List[str] = Field(..., min_length=1)
    dest: str


GitOp = Literal["status", "diff", "log", "show", "add", "commit", "branch", "checkout", "stash", "fetch", "push", "rev_parse",
                "checkpoint", "restore", "checkpoints"]


class GitArgs(tool_specs.ToolArgs):
    repo: str
    op: GitOp
    paths: List[str] = Field(default_factory=list)
    message: str = ""
    name: str = Field("", pattern=r"^[\w./\-]{0,200}$", description="branch name (branch, checkout)")
    ref: str = Field("", pattern=r"^[\w./\-^~@{}]{0,200}$")
    create: bool = False
    staged: bool = False
    max_count: int = Field(20, ge=1, le=500)
    stash: Literal["push", "pop", "list", ""] = ""
    remote: str = Field("", pattern=r"^[\w.\-]{0,100}$")


# --------------------------------------------------------------------------- read / write
@tool_specs.register("file_get", FileGetArgs, "Read a file (or a chunk of it) with its sha256.", group="files", read_only=True)
def file_get(a: FileGetArgs) -> Dict[str, Any]:
    path = ctx().resolve_read(a.path)
    if not path.is_file():
        raise ToolError(404, f"no file {path}")
    size = path.stat().st_size
    with open(path, "rb") as f:
        f.seek(a.offset)
        data = f.read(a.length)
    out: Dict[str, Any] = {"ok": True, "path": str(path), "size": size, "sha256": sha256_file(path), "offset": a.offset,
                           "length": len(data), "next_offset": a.offset + len(data), "more": a.offset + len(data) < size}
    if a.encoding == "text":
        out["text"] = data.decode("utf-8", "replace")
    else:
        out["data"] = base64.b64encode(data).decode("ascii")
    return out


@tool_specs.register("file_put", FilePutArgs, "Write a file only over the content you expect (expect_sha), chunked if large, "
                     "swapped in atomically.", group="files")
def file_put(a: FilePutArgs) -> Dict[str, Any]:
    path = ctx().resolve_write(a.path)
    data = a.data.encode("utf-8") if a.encoding == "text" else base64.b64decode(a.data or "")
    if a.offset == 0:
        _expect(path, a.expect_sha)                         # refuse before any bytes move
        upload = a.upload_id or uuid.uuid4().hex[:16]
    else:
        if not a.upload_id:
            raise ToolError(400, "a chunk after the first needs the upload_id the first chunk returned")
        upload = a.upload_id
    tmp = path.with_name(f".{path.name}.openfist-upload-{upload}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if a.offset == 0:
        tmp.write_bytes(data)
    else:
        have = tmp.stat().st_size if tmp.exists() else -1
        if have != a.offset:
            raise ToolError(409, f"upload {upload} has {max(have, 0)} bytes; this chunk starts at {a.offset}", have=max(have, 0))
        with open(tmp, "ab") as f:
            f.write(data)
    if not a.final:
        return {"ok": True, "path": str(path), "upload_id": upload, "received": tmp.stat().st_size}
    new_sha = sha256_file(tmp)
    if a.sha256 and new_sha != a.sha256:
        tmp.unlink()
        raise ToolError(422, f"the upload's sha256 is {new_sha[:12]}, not {a.sha256[:12]}; nothing was changed")
    try:
        _expect(path, a.expect_sha)                         # again, right before the swap: a writer may have come meanwhile
    except ToolError:
        tmp.unlink()
        raise
    os.replace(str(tmp), str(path))
    return {"ok": True, "path": str(path), "sha256": new_sha, "size": path.stat().st_size, "replaced": a.expect_sha not in {"absent"}}


def _apply_edits(text: str, edits: List[Edit], path: str) -> str:
    for i, e in enumerate(edits):
        n = text.count(e.old)
        if n != 1:
            raise ToolError(409, f"{path}: edit {i + 1}'s old text occurs {n} times (it must occur exactly once)",
                            path=path, edit=i + 1, occurrences=n)
        text = text.replace(e.old, e.new, 1)
    return text


class Planned(NamedTuple):
    """One file of a change: its bytes now (None = absent), its bytes after (None = delete), the base it must have."""
    path: Path
    old: Optional[bytes]
    new: Optional[bytes]
    base: str


def plan_changes(changes: List[Change]) -> List[Planned]:
    """Resolve, check every base, and build every file's new bytes -- nothing on disk changes (W3.0: changesets plan
    exactly as patch_apply does)."""
    c = ctx()
    plan: List[Planned] = []
    seen = set()
    for ch in changes:
        path = c.resolve_write(ch.path)
        key = str(path).lower() if os.name == "nt" else str(path)
        if key in seen:
            raise ToolError(400, f"{path} appears twice in one change set")
        seen.add(key)
        _expect(path, ch.base_sha)
        old = path.read_bytes() if path.is_file() else None
        if ch.delete:
            if old is None:
                raise ToolError(404, f"{path} does not exist; nothing to delete")
            new = None
        elif ch.content is not None:
            new = ch.content.encode("utf-8")
        else:
            if old is None:
                raise ToolError(404, f"{path} does not exist; edits need a file (use content to create one)")
            try:
                text = old.decode("utf-8")
            except UnicodeDecodeError:
                raise ToolError(415, f"{path} is not UTF-8 text; replace it with content instead of edits") from None
            new = _apply_edits(text, ch.edits or [], str(path)).encode("utf-8")
        plan.append(Planned(path, old, new, ch.base_sha))
    return plan


def plan_report(plan: List[Planned]) -> List[Dict[str, Any]]:
    report = []
    for path, old, new, _ in plan:
        diff = "".join(difflib.unified_diff((old or b"").decode("utf-8", "replace").splitlines(True),
                                            (new or b"").decode("utf-8", "replace").splitlines(True),
                                            fromfile=str(path) if old is not None else "/dev/null",
                                            tofile=str(path) if new is not None else "/dev/null"))
        report.append({"path": str(path), "old_sha": sha256_bytes(old) if old is not None else "absent",
                       "new_sha": sha256_bytes(new) if new is not None else "absent", "diff": diff[:DIFF_LIMIT],
                       "diff_truncated": len(diff) > DIFF_LIMIT})
    return report


@tool_specs.register("patch_apply", PatchArgs, "A multi-file change, all or nothing: base hashes checked, each edit's old text "
                     "found exactly once, every file put back if any part fails. dry_run shows the diff.", group="files")
def patch_apply(a: PatchArgs) -> Dict[str, Any]:
    plan = plan_changes(a.changes)
    report = plan_report(plan)
    if a.dry_run:
        return {"ok": True, "dry_run": True, "files": report}
    commit_plan(plan)
    return {"ok": True, "applied": len(plan), "files": report}


def commit_plan(plan: List[Planned]) -> None:
    """Swap every planned file in at once: each base checked one last time, and on any failure every file put back."""
    tag = uuid.uuid4().hex[:8]
    staged: List[Tuple[Path, Optional[Path], Optional[Path]]] = []          # path, temp (new), backup (old)
    try:
        for path, old, new, _ in plan:
            tmp = None
            if new is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(f".{path.name}.openfist-patch-{tag}")
                tmp.write_bytes(new)
            staged.append((path, tmp, None))
        for path, _, _, base in plan:                                       # last look before anything moves
            _expect(path, base)
        done: List[Tuple[Path, Optional[Path], Optional[Path]]] = []
        try:
            for path, tmp, _ in staged:
                bak = None
                if path.exists():
                    bak = path.with_name(f".{path.name}.openfist-bak-{tag}")
                    os.replace(str(path), str(bak))
                done.append((path, tmp, bak))
                if tmp is not None:
                    os.replace(str(tmp), str(path))
        except OSError as exc:
            for path, tmp, bak in reversed(done):                            # put every file back as it was
                try:
                    if bak is not None:
                        os.replace(str(bak), str(path))
                    elif path.exists():
                        path.unlink()
                except OSError:
                    pass
            raise ToolError(500, f"the change could not be applied ({exc}); every file is as it was") from None
        for _, _, bak in done:
            if bak is not None:
                try:
                    bak.unlink()
                except OSError:
                    pass
    finally:
        for _, tmp, _ in staged:
            if tmp is not None and tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass


# --------------------------------------------------------------------------- tree, grep, archive
def _git_prefix(cwd: Path) -> List[str]:
    prefix = ["git", "-c", "core.quotepath=off"]
    if CTX is not None and CTX.standard_user():
        # a repo the elevated agent created is owned by Administrators; git, as the standard user, calls that
        # "dubious ownership". The key was scoped to this repo by the owner, so trust THIS repo for THIS command only
        prefix += ["-c", "safe.directory=" + str(cwd).replace("\\", "/")]
    return prefix


def _git(argv: List[str], cwd: Path, timeout: float = 60, env_extra: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"})
    env.update(env_extra or {})
    full = _git_prefix(cwd) + argv
    if CTX is not None and CTX.run is not None:
        code, out, err = CTX.run(full, cwd, timeout, {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C", **(env_extra or {})})
        return subprocess.CompletedProcess(full, code, out, err)
    try:
        return quiet_run(full, cwd=str(cwd), capture_output=True, timeout=timeout,
                         env=env, text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise ToolError(501, "git is not installed on this machine") from None
    except subprocess.TimeoutExpired:
        raise ToolError(504, f"git {' '.join(argv[:2])} took longer than {timeout:g}s") from None


# --------------------------------------------------------------------------- W3.0 (A6): checkpoints a git repo can return to
CHECKPOINT_REFS = "refs/openfist/checkpoints/"
_RAW = ["-c", "core.autocrlf=false", "-c", "core.safecrlf=false"]     # the bytes on disk, not a line-ending conversion
_IDENT = {"GIT_AUTHOR_NAME": "OpenFist", "GIT_AUTHOR_EMAIL": "openfist@localhost",
          "GIT_COMMITTER_NAME": "OpenFist", "GIT_COMMITTER_EMAIL": "openfist@localhost"}


def _git_dir(repo: Path) -> Path:
    r = _git(["rev-parse", "--absolute-git-dir"], repo)
    if r.returncode != 0:
        raise ToolError(500, f"git rev-parse: {r.stderr.strip()[:300]}")
    return Path(r.stdout.strip())


def checkpoint(repo: Path, label: str = "") -> Dict[str, Any]:
    """The working tree as it is -- tracked files as on disk plus untracked files that are not ignored -- as a commit
    under refs/openfist/checkpoints/. Built in a temporary index: the branch, the index and the files are untouched,
    and no hook runs (commit-tree and update-ref have none).

    The temporary index starts EMPTY, so every file is hashed as the bytes on disk. A copy of the real index would be
    faster, but a file unchanged since it was staged keeps the index's blob -- and under core.autocrlf that blob is
    already converted, so a restore gave LF back for a CRLF file (desk-pc, 2026-11-28). Identical files make identical
    blobs, so only the first checkpoint of a tree pays for every file."""
    gd = _git_dir(repo)
    tmp_index = gd / f"openfist-checkpoint-index-{uuid.uuid4().hex[:8]}"
    try:
        env = {"GIT_INDEX_FILE": str(tmp_index)}
        r = _git(_RAW + ["add", "-A"], repo, timeout=300, env_extra=env)
        if r.returncode != 0:
            raise ToolError(500, f"checkpoint: git add: {r.stderr.strip()[:300]}")
        tree = _git(["write-tree"], repo, env_extra=env).stdout.strip()
    finally:
        for f in (tmp_index, tmp_index.with_name(tmp_index.name + ".lock")):
            try:
                f.unlink()
            except OSError:
                pass
    if not re.fullmatch(r"[0-9a-f]{40,64}", tree):
        raise ToolError(500, f"checkpoint: git write-tree gave {tree!r}")
    head = _git(["rev-parse", "--verify", "-q", "HEAD"], repo).stdout.strip()
    msg = "openfist checkpoint: " + (label.strip() or "no label")
    r = _git(["commit-tree", tree] + (["-p", head] if head else []) + ["-m", msg], repo, env_extra=_IDENT)
    commit = r.stdout.strip()
    if r.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise ToolError(500, f"checkpoint: git commit-tree: {r.stderr.strip()[:300]}")
    ref = CHECKPOINT_REFS + time.strftime("%Y%m%d-%H%M%S") + f"-{uuid.uuid4().hex[:4]}"
    r = _git(["update-ref", ref, commit], repo)
    if r.returncode != 0:
        raise ToolError(500, f"checkpoint: git update-ref: {r.stderr.strip()[:300]}")
    return {"ref": ref, "sha": commit, "tree": tree, "head": head, "label": label}


def checkpoints(repo: Path, limit: int = 20) -> List[Dict[str, Any]]:
    r = _git(["for-each-ref", "--sort=-refname", f"--count={int(limit)}",
              "--format=%(refname)%1f%(objectname)%1f%(creatordate:iso-strict)%1f%(subject)", CHECKPOINT_REFS], repo)
    rows = []
    for line in r.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 4:
            rows.append(dict(zip(("ref", "sha", "date", "subject"), parts)))
    return rows


def restore(repo: Path, ref: str) -> Dict[str, Any]:
    """Put a checkpoint's files back. The present is checkpointed first, so a restore can itself be undone. Files that
    exist now but not in the checkpoint are listed, never removed."""
    name = ref if ref.startswith(CHECKPOINT_REFS) else CHECKPOINT_REFS + ref
    sha = _git(["rev-parse", "--verify", "-q", name + "^{commit}"], repo).stdout.strip()
    if not sha:
        raise ToolError(404, f"no checkpoint {ref} in {repo}")
    before = checkpoint(repo, f"before restoring {name.rsplit('/', 1)[-1]}")
    r = _git(_RAW + ["restore", f"--source={sha}", "--worktree", "--", ":/"], repo, timeout=300)
    if r.returncode != 0:
        raise ToolError(500, f"restore: {r.stderr.strip()[:400]}", before_restore=before["ref"])
    wanted = set(_git(["ls-tree", "-r", "--name-only", "-z", sha], repo).stdout.split("\0")) - {""}
    now = set(_git(["ls-files", "-co", "--exclude-standard", "-z"], repo).stdout.split("\0")) - {""}
    extra = sorted(now - wanted)
    return {"restored": name, "sha": sha, "before_restore": before["ref"], "not_removed": extra[:200],
            "not_removed_count": len(extra)}


def _repo_files(root: Path) -> Optional[List[Path]]:
    """Every file git would not ignore under root, or None when root is not in a repository."""
    r = _git(["ls-files", "-co", "--exclude-standard", "-z"], root, timeout=60)
    if r.returncode != 0:
        return None
    return [root / p for p in r.stdout.split("\0") if p]


def _walk(root: Path, gitignore: bool, limit: int) -> Tuple[List[Path], bool]:
    if gitignore:
        files = _repo_files(root)
        if files is not None:
            return files[:limit], len(files) > limit
    out: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in {".git", "__pycache__", "node_modules", ".venv"}]
        for f in filenames:
            out.append(Path(dirpath) / f)
            if len(out) >= limit:
                return out, True
    return out, False


@tool_specs.register("tree", TreeArgs, "A folder's files and folders, git-ignore aware.", group="files", read_only=True)
def tree(a: TreeArgs) -> Dict[str, Any]:
    root = ctx().resolve_read(a.path)
    if not root.is_dir():
        raise ToolError(404, f"no folder {root}")
    files, truncated = _walk(root, a.gitignore, a.limit * 4)
    entries: Dict[str, Dict[str, Any]] = {}
    for f in files:
        try:
            rel = f.relative_to(root)
        except ValueError:
            continue
        parts = rel.parts
        for i in range(1, min(len(parts) - 1, a.depth) + 1):
            entries.setdefault("/".join(parts[:i]), {"path": "/".join(parts[:i]), "type": "dir"})
        if len(parts) <= a.depth:
            try:
                st = f.stat()
            except OSError:
                continue
            entries["/".join(parts)] = {"path": "/".join(parts), "type": "file", "size": st.st_size, "mtime": round(st.st_mtime, 1)}
    listed = sorted(entries.values(), key=lambda e: e["path"])
    return {"ok": True, "root": str(root), "entries": listed[:a.limit], "truncated": truncated or len(listed) > a.limit}


def _rg(a: GrepArgs, root: Path) -> Optional[Dict[str, Any]]:
    exe = shutil.which("rg")
    if not exe:
        return None
    argv = [exe, "--json", "--max-count", str(a.max_matches), "-C", str(a.context)]
    if a.ignore_case:
        argv.append("-i")
    if a.fixed:
        argv.append("-F")
    if not a.gitignore:
        argv.append("--no-ignore")
    if a.glob:
        argv += ["-g", a.glob]
    argv += ["--", a.pattern, str(root)]
    try:
        r = quiet_run(argv, capture_output=True, timeout=60, text=True, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    import json as _json
    matches = []
    for line in r.stdout.splitlines():
        try:
            ev = _json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "match":
            d = ev["data"]
            matches.append({"path": d["path"].get("text", ""), "line": d["line_number"], "text": d["lines"].get("text", "").rstrip("\n")[:500]})
            if len(matches) >= a.max_matches:
                break
    return {"engine": "ripgrep", "matches": matches}


@tool_specs.register("grep", GrepArgs, "Search file contents (ripgrep when installed, else a Python walk), git-ignore aware.",
                     group="files", read_only=True)
def grep(a: GrepArgs) -> Dict[str, Any]:
    root = ctx().resolve_read(a.path)
    if not root.exists():
        raise ToolError(404, f"no such path {root}")
    if root.is_dir():
        found = _rg(a, root)
        if found is not None:
            return {"ok": True, "root": str(root), **found, "truncated": len(found["matches"]) >= a.max_matches}
    flags = re.I if a.ignore_case else 0
    try:
        rx = re.compile(re.escape(a.pattern) if a.fixed else a.pattern, flags)
    except re.error as exc:
        raise ToolError(400, f"pattern is not a valid regular expression: {exc}") from None
    files = [root] if root.is_file() else _walk(root, a.gitignore, 200000)[0]
    matches: List[Dict[str, Any]] = []
    for f in files:
        if a.glob and not (fnmatch.fnmatch(f.name, a.glob) or fnmatch.fnmatch(str(f).replace("\\", "/"), a.glob)):
            continue
        try:
            if f.stat().st_size > 5 * 1024 * 1024:
                continue
            raw = f.read_bytes()
        except OSError:
            continue
        if b"\0" in raw[:8192]:
            continue
        lines = raw.decode("utf-8", "replace").splitlines()
        for i, line in enumerate(lines):
            if rx.search(line):
                m: Dict[str, Any] = {"path": str(f), "line": i + 1, "text": line[:500]}
                if a.context:
                    m["before"] = lines[max(0, i - a.context):i]
                    m["after"] = lines[i + 1:i + 1 + a.context]
                matches.append(m)
                if len(matches) >= a.max_matches:
                    return {"ok": True, "root": str(root), "engine": "python", "matches": matches, "truncated": True}
    return {"ok": True, "root": str(root), "engine": "python", "matches": matches, "truncated": False}


@tool_specs.register("archive", ArchiveArgs, "Zip files and folders into one archive.", group="files")
def archive(a: ArchiveArgs) -> Dict[str, Any]:
    c = ctx()
    dest = c.resolve_write(a.dest)
    if dest.suffix.lower() != ".zip":
        raise ToolError(400, "dest must end in .zip")
    sources = [c.resolve_read(p) for p in a.paths]
    tmp = dest.with_name(f".{dest.name}.openfist-tmp")
    n = 0
    with zipfile.ZipFile(str(tmp), "w", zipfile.ZIP_DEFLATED) as z:
        for src in sources:
            if src.is_file():
                z.write(str(src), arcname=src.name)
                n += 1
            elif src.is_dir():
                for f in sorted(src.rglob("*")):
                    if f.is_file():
                        z.write(str(f), arcname=str(Path(src.name) / f.relative_to(src)))
                        n += 1
            else:
                tmp.unlink()
                raise ToolError(404, f"no such path {src}")
    os.replace(str(tmp), str(dest))
    return {"ok": True, "path": str(dest), "files": n, "size": dest.stat().st_size, "sha256": sha256_file(dest)}


# --------------------------------------------------------------------------- pictures (F10)
@tool_specs.register("image_fetch", ImageFetchArgs, "Pictures as JPEG at <= 1,200 px (base64) with the original's sha256, in batches.",
                     group="files", read_only=True)
def image_fetch(a: ImageFetchArgs) -> Dict[str, Any]:
    try:
        from PIL import Image
    except ImportError:
        raise ToolError(501, "image_fetch needs Pillow on this machine (pip install pillow)") from None
    c = ctx()
    if a.path:
        paths = [c.resolve_read(a.path)]
    else:
        pattern = a.glob
        base = c.resolve_read(str(Path(pattern).parent))
        paths = [Path(p) for p in sorted(globmod.glob(str(base / Path(pattern).name)))]
    images, skipped = [], []
    for p in paths[: a.limit]:
        try:
            raw = p.read_bytes()
            img = Image.open(io.BytesIO(raw))
            w, h = img.size
            if a.crop:
                left, top, cw, ch = a.crop
                img = img.crop((left, top, left + cw, top + ch))
            img = img.convert("RGB")
            img.thumbnail((a.max_side, a.max_side))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=a.quality, optimize=True)
            jpeg = buf.getvalue()
            images.append({"path": str(p), "sha256": sha256_bytes(raw), "width": w, "height": h, "out_width": img.size[0],
                           "out_height": img.size[1], "bytes": len(jpeg), "original_bytes": len(raw),
                           "jpeg_base64": base64.b64encode(jpeg).decode("ascii")})
        except Exception as exc:  # noqa: BLE001 - one bad picture is reported, the rest still come back
            skipped.append({"path": str(p), "error": f"{type(exc).__name__}: {exc}"[:200]})
    return {"ok": True, "images": images, "skipped": skipped, "matched": len(paths), "truncated": len(paths) > a.limit}


# --------------------------------------------------------------------------- git (F9)
def _git_running() -> bool:
    return any(str(p.get("name", "")).lower() in {"git.exe", "git"} for p in proc_tree.process_list())


def lock_in_use(lock: Path) -> bool:
    """Is any process holding this lock file open? A git at work keeps index.lock open while it writes it; a git that
    died holds nothing. (The first rule, "no git running anywhere", was wrong: during a pre-push the push itself is a
    running git, and the owner's GUI client polls all day -- found 2026-11-28 when it blocked a push.)"""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateFileW.restype = wintypes.HANDLE
            k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            h = k32.CreateFileW(str(lock), 0x80000000 | 0x40000000, 0, None, 3, 0x80, None)   # read+write, NO sharing, OPEN_EXISTING
            if h in (None, wintypes.HANDLE(-1).value):
                return ctypes.get_last_error() == 32                                             # ERROR_SHARING_VIOLATION: someone has it
            k32.CloseHandle(h)
            return False
        except Exception:  # noqa: BLE001 - cannot tell: assume it is in use
            return True
    if os.path.isdir("/proc"):
        target = str(lock.resolve())
        try:
            pids = [e for e in os.listdir("/proc") if e.isdigit()]
        except OSError:
            return _git_running()
        for pid in pids:
            try:
                for fd in os.listdir(f"/proc/{pid}/fd"):
                    try:
                        if os.readlink(f"/proc/{pid}/fd/{fd}") == target:
                            return True
                    except OSError:
                        continue
            except OSError:
                continue
        return False
    return _git_running()                                                                        # macOS: no cheap way to ask


def clear_stale_lock(repo: Path) -> Optional[str]:
    """A git that died leaves .git/index.lock and every later write fails. Clear it only when it is older than two
    minutes AND no process holds it open; a lock that is fresh or held means a git IS working -- a 409, not a cleanup."""
    lock = repo / ".git" / "index.lock"
    if not lock.exists():
        return None
    age = time.time() - lock.stat().st_mtime
    if age < STALE_LOCK_SECONDS or lock_in_use(lock):
        raise ToolError(409, f"{lock} is {int(age)} s old or held open by a running git; not touching it", lock=str(lock), age_seconds=int(age))
    lock.unlink()
    note = f"cleared a stale {lock} ({int(age)} s old, held by no process)"
    ctx().log(f"GIT {note}")
    return note


def _status(repo: Path) -> Dict[str, Any]:
    r = _git(["status", "--porcelain=v2", "--branch", "-z"], repo)
    if r.returncode != 0:
        raise ToolError(400, r.stderr.strip()[:500] or "git status failed")
    out: Dict[str, Any] = {"branch": "", "upstream": "", "ahead": 0, "behind": 0, "changes": []}
    for rec in r.stdout.split("\0"):
        if rec.startswith("# branch.head "):
            out["branch"] = rec.split(" ", 2)[2]
        elif rec.startswith("# branch.upstream "):
            out["upstream"] = rec.split(" ", 2)[2]
        elif rec.startswith("# branch.ab "):
            ab = rec.split()
            out["ahead"], out["behind"] = int(ab[2]), abs(int(ab[3]))
        elif rec[:2] in {"1 ", "2 "}:
            parts = rec.split(" ", 8)
            out["changes"].append({"path": parts[-1], "index": parts[1][0], "worktree": parts[1][1]})
        elif rec.startswith("? "):
            out["changes"].append({"path": rec[2:], "index": "?", "worktree": "?"})
        elif rec.startswith("u "):
            out["changes"].append({"path": rec.split(" ", 10)[-1], "index": "U", "worktree": "U"})
    out["clean"] = not out["changes"]
    return out


@tool_specs.register("git", GitArgs, "Git with structured results: status, diff, log, show, add, commit, branch, checkout, stash, "
                     "fetch, rev_parse; push runs as a job. A stale index.lock is cleared and reported.", group="git")
def git(a: GitArgs) -> Dict[str, Any]:
    c = ctx()
    repo = (c.resolve_read if a.op in {"status", "diff", "log", "show", "rev_parse", "checkpoints"} else c.resolve_write)(a.repo)
    if not (repo / ".git").exists():
        raise ToolError(404, f"{repo} is not a git repository (no .git)")
    paths = [str(p) for p in a.paths]
    for p in paths:
        if p.startswith("-"):
            raise ToolError(400, f"a path may not start with '-': {p}")
    out: Dict[str, Any] = {"ok": True, "repo": str(repo), "op": a.op}
    if a.op == "status":
        out.update(_status(repo))
        return out
    if a.op == "diff":
        argv = ["diff"] + (["--cached"] if a.staged else []) + ([a.ref] if a.ref else [])
        stat = _git(argv + ["--stat"] + (["--"] + paths if paths else []), repo)
        r = _git(argv + (["--"] + paths if paths else []), repo)
        out.update({"stat": stat.stdout[-4000:], "diff": r.stdout[:DIFF_LIMIT * 5], "truncated": len(r.stdout) > DIFF_LIMIT * 5})
        return out
    if a.op == "log":
        r = _git(["log", f"--max-count={a.max_count}", "--format=%H%x1f%an%x1f%aI%x1f%s%x1e"] + ([a.ref] if a.ref else [])
                 + (["--"] + paths if paths else []), repo)
        out["commits"] = [dict(zip(("sha", "author", "date", "subject"), rec.strip().split("\x1f")))
                          for rec in r.stdout.split("\x1e") if rec.strip()]
        return out
    if a.op == "show":
        r = _git(["show", "--stat", "--format=%H%n%an%n%aI%n%B", a.ref or "HEAD"], repo)
        out["text"] = r.stdout[:DIFF_LIMIT]
        return out
    if a.op == "rev_parse":
        r = _git(["rev-parse", a.ref or "HEAD"], repo)
        out["sha"] = r.stdout.strip()
        return out
    if a.op == "fetch":
        r = _git(["fetch", "--prune"] + ([a.remote] if a.remote else []), repo, timeout=120)
        out.update({"exit_code": r.returncode, "output": (r.stdout + r.stderr)[-4000:]})
        out["ok"] = r.returncode == 0
        return out
    if a.op == "push":
        remote = a.remote or "origin"
        git_cmd = " ".join(_git_prefix(repo)[1:])           # the same -c options the in-process git gets
        url = _git(["remote", "get-url", remote], repo).stdout.strip()
        local = Path(url) if url and "://" not in url and not re.match(r"^[\w.-]+@[\w.-]+:", url) else None
        if local is not None and local.exists():
            # pushing to a path on this machine IS writing there: for a scoped key it must be inside its roots (403 if
            # not), and then, as the standard user, git must trust that path too (-c reaches the receiving git)
            target = c.resolve_write(str(local))
            if c.standard_user():
                # git clears -c settings for the receiving side of a local push, so the exception goes on the
                # receiving git itself (its own command line)
                # The receiving git opens the remote by the path exactly as configured (on Windows, with backslashes)
                # and compares safe.directory to that spelling; a forward-slash value alone did not match (traced
                # 2026-11-28, evaluation/xfer/w2/diag_push.py). So it gets this one remote in both spellings -- never "*".
                spellings = list(dict.fromkeys([str(target).replace("\\", "/"), url, str(target)]))
                opts = " ".join(f"-c 'safe.directory={p}'" for p in spellings if "'" not in p)
                receive = f"--receive-pack=\"git {opts} receive-pack\""
                git_cmd += " push " + receive
        push = f"git {git_cmd}" + ("" if " push " in f" {git_cmd} " else " push") + f" {remote}" + (f" {a.name}" if a.name else "")
        if os.name == "nt":                                  # the job exits with GIT's code: a failed push is a failed job
            script, lang = f"{push}\nexit $LASTEXITCODE\n", "powershell"
        else:
            script, lang = f"{push}\n", "bash"
        job = c.start_job({"script": script, "language": lang, "cwd": str(repo), "label": f"git push ({repo.name})",
                           "holds": [f"repo:{repo}"]})
        out.update({"job": job.get("job"), "queued": job.get("queued"), "note": "the push runs as a job (pre-push hooks run for minutes): job_wait it"})
        return out
    if a.op == "checkpoints":
        out["checkpoints"] = checkpoints(repo, a.max_count)
        return out
    if a.op == "checkpoint":
        out.update(checkpoint(repo, a.message))
        c.log(f"GIT checkpoint {out['ref']} in {repo}")
        return out
    if a.op == "restore":
        if not a.ref:
            raise ToolError(400, "restore needs ref: a checkpoint's name or refs/openfist/checkpoints/<name>")
        out.update(restore(repo, a.ref))
        c.log(f"GIT restored {out['restored']} in {repo} (the present is {out['before_restore']})")
        return out
    lock_note = clear_stale_lock(repo)
    if lock_note:
        out["cleared_stale_lock"] = lock_note
    if a.op == "add":
        if not paths:
            raise ToolError(400, "add needs paths (use [\".\"] for everything)")
        r = _git(["add", "--"] + paths, repo)
    elif a.op == "commit":
        if not a.message.strip():
            raise ToolError(400, "commit needs a message")
        msg_file = repo / ".git" / f"OPENFIST_COMMIT_MSG_{uuid.uuid4().hex[:8]}"
        msg_file.write_text(a.message, encoding="utf-8")
        try:
            r = _git(["commit", "-q", "-F", str(msg_file)] + (["--"] + paths if paths else []), repo, timeout=120)
        finally:
            try:
                msg_file.unlink()
            except OSError:
                pass
        if r.returncode == 0:
            out["sha"] = _git(["rev-parse", "HEAD"], repo).stdout.strip()
    elif a.op == "branch":
        r = _git(["branch", a.name] + ([a.ref] if a.ref else []), repo) if a.name else _git(["branch", "--list", "--format=%(refname:short)"], repo)
        if not a.name:
            out["branches"] = [b for b in r.stdout.splitlines() if b.strip()]
    elif a.op == "checkout":
        if not (a.name or paths):
            raise ToolError(400, "checkout needs a branch name or paths")
        r = _git(["checkout"] + (["-b"] if a.create else []) + ([a.name] if a.name else []) + (["--"] + paths if paths else []), repo)
    elif a.op == "stash":
        sub = a.stash or "push"
        r = _git(["stash", sub] + (["-m", a.message] if sub == "push" and a.message else []), repo)
    else:  # pragma: no cover - the model's Literal keeps us here
        raise ToolError(400, f"unknown op {a.op}")
    out.update({"exit_code": r.returncode, "output": (r.stdout + r.stderr)[-4000:]})
    out["ok"] = r.returncode == 0
    if a.op in {"add", "commit", "checkout", "stash"}:
        out["status"] = _status(repo)
    return out
