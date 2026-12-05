"""trash.py -- wishlist W3.1 (A6 outside git): deleting becomes moving to a trash that can be emptied only by the owner
(REQUIREMENTS 11en).

"delete the build folder" done by an agent should be undone by "undo that". Nothing here deletes anything:

- `file_trash {paths, label}` moves files and folders into a trash on THE SAME VOLUME -- `.openfist-trash/<id>/` in
  the highest folder of that volume where one can be made (the drive's root for an elevated agent; hidden on
  Windows) -- so a move is a rename: instant for a 10 GB build folder, and never a
  copy that could half-finish. It is all or nothing: if any item cannot move (a file in use), the ones already moved
  go back and the call is a 409 naming it. The record (`<agent state>/trash/<id>.json`) keeps each item's original
  path, its kind, its size, and for files up to 64 MB its sha256.
- `trash_restore {id}` moves every item back. An item whose original path exists again is never overwritten: it comes
  back beside it as `<name> (restored <id>)`, and the reply says so. A file's sha is checked on the way back.
- `trash_list` shows what is in the trash, how big, since when, and whether it was restored.

The trash on a volume grows until the owner empties it (the `.openfist-trash` folders); there is no tool for
that on purpose. A scoped key trashes only inside its roots and sees and restores only its own trash.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import Field

import file_tools as FT
import tool_specs
from job_tools import ToolError

TRASH_ID = r"^tr-\d{8}-\d{6}-\d{3}-[0-9a-f]{4}$"
TRASH_DIR_NAME = ".openfist-trash"
SHA_LIMIT = 64 * 1024 * 1024


class TrashArgs(tool_specs.ToolArgs):
    paths: List[str] = Field(..., min_length=1, max_length=200)
    label: str = Field("", max_length=200)


class TrashIdArgs(tool_specs.ToolArgs):
    id: str = Field(..., pattern=TRASH_ID)


class TrashListArgs(tool_specs.ToolArgs):
    limit: int = Field(20, ge=1, le=200)


def _records() -> Path:
    c = FT.ctx()
    if c.state_dir is None:
        raise ToolError(501, "this agent keeps no trash records (no state folder)")
    return Path(c.state_dir) / "trash"


def _new_id() -> str:
    t = time.time()
    return "tr-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(t)) + f"-{int(t * 1000) % 1000:03d}-{uuid.uuid4().hex[:4]}"


def _same_volume_chain(path: Path) -> List[Path]:
    """From the volume's top down to the item's own folder: every folder on the same volume as `path`."""
    path = Path(path)
    chain = list(reversed(path.parents))                                # the root first
    if os.name == "nt":
        return chain
    dev = os.lstat(path).st_dev
    return [p for p in chain if _dev(p) == dev]


def _dev(p: Path) -> Optional[int]:
    try:
        return os.stat(p).st_dev
    except OSError:
        return None


def _same_volume(a: Path, b: Path) -> bool:
    if os.name == "nt":
        return Path(a).anchor.lower() == Path(b).anchor.lower()
    return _dev(a) is not None and _dev(a) == _dev(b)


def trash_roots() -> List[Path]:
    """OPENFIST_TRASH_ROOT: folders (path-separated) to keep the trash in when they are on the item's volume -- for
    the owner who wants it somewhere particular, and for tests, which must not touch a drive's root."""
    raw = os.getenv("OPENFIST_TRASH_ROOT", "")
    return [Path(p) for p in raw.split(os.pathsep) if p.strip()]


def volume_trash(path: Path) -> Path:
    """The trash for `path`: `.openfist-trash` in the HIGHEST folder on its volume where one can be made -- the drive's
    root for an elevated agent, the user's own folder otherwise -- so moving there is a rename, never a copy. A folder
    named in OPENFIST_TRASH_ROOT on the same volume comes first."""
    chosen = [r for r in trash_roots() if r.is_dir() and _same_volume(r, path)]
    for folder in chosen + _same_volume_chain(path):
        trash = folder / TRASH_DIR_NAME
        try:
            new = not trash.exists()
            trash.mkdir(exist_ok=True)
            probe = trash / f".probe-{uuid.uuid4().hex[:6]}"
            probe.mkdir()
            probe.rmdir()
            if new:
                _hide(trash)
            return trash
        except OSError:
            continue
    raise ToolError(409, f"no folder on the volume of {path} can hold a trash; nothing was moved")


def _hide(folder: Path) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(folder), 0x2)       # FILE_ATTRIBUTE_HIDDEN
        except Exception:  # noqa: BLE001 - a visible trash is still a trash
            pass


def _sha(path: Path) -> Optional[str]:
    try:
        if path.stat().st_size > SHA_LIMIT:
            return None
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _measure(path: Path) -> Dict[str, Any]:
    if path.is_dir() and not path.is_symlink():
        files = size = 0
        for root, _dirs, names in os.walk(path):
            for n in names:
                files += 1
                try:
                    size += os.lstat(os.path.join(root, n)).st_size
                except OSError:
                    pass
        return {"kind": "folder", "files": files, "bytes": size}
    st = path.lstat()
    return {"kind": "file", "bytes": st.st_size, "sha256": _sha(path)}


def _save(rec: Dict[str, Any]) -> None:
    folder = _records()
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{rec['id']}.tmp"
    tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    os.replace(tmp, folder / f"{rec['id']}.json")


def _load(tid: str) -> Dict[str, Any]:
    try:
        rec = json.loads((_records() / f"{tid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ToolError(404, f"no trash {tid}") from None
    who = FT.ctx().caller()
    if who != "owner" and str(rec.get("key") or "") != who:
        raise ToolError(404, f"no trash {tid}")
    return rec


@tool_specs.register("file_trash", TrashArgs, "Delete by moving to a same-volume trash (instant, all or nothing); "
                     "trash_restore brings everything back. Nothing is ever deleted by this.", group="files")
def file_trash(a: TrashArgs) -> Dict[str, Any]:
    c = FT.ctx()
    tid = _new_id()
    items = []
    for i, raw in enumerate(a.paths):
        path = c.resolve_write(raw)
        if not path.exists() and not path.is_symlink():
            raise ToolError(404, f"{path} does not exist; nothing was moved")
        if any(part == TRASH_DIR_NAME for part in path.parts):
            raise ToolError(400, f"{path} is already in a trash")
        dest = volume_trash(path) / tid / f"{i}-{path.name}"
        items.append({"path": str(path), "trashed_as": str(dest), **_measure(path)})
    rec = {"id": tid, "label": a.label, "created": time.time(), "key": c.caller(), "items": items, "moved": False,
           "restored": None}
    _save(rec)                                                         # the record first: a crash mid-move is recoverable
    moved: List[Dict[str, Any]] = []
    try:
        for it in items:
            dest = Path(it["trashed_as"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.rename(it["path"], dest)                                # same volume: a rename, never a copy
            moved.append(it)
    except OSError as exc:
        for it in reversed(moved):                                     # all or nothing
            try:
                os.rename(it["trashed_as"], it["path"])
            except OSError:
                pass
        rec["failed"] = f"{type(exc).__name__}: {exc}"[:300]
        _save(rec)
        raise ToolError(409, f"could not move {it['path']} to the trash ({exc}); nothing was moved", path=it["path"]) from None
    rec["moved"] = True
    _save(rec)
    total = sum(int(it.get("bytes") or 0) for it in items)
    c.log(f"TRASH {tid}: {len(items)} item(s), {total} bytes ({a.label or 'no label'})")
    return {"ok": True, "id": tid, "items": items, "bytes": total,
            "note": "nothing was deleted: trash_restore brings it back; emptying the trash is the owner's"}


@tool_specs.register("trash_restore", TrashIdArgs, "Move everything a file_trash moved back where it was (never over a path "
                     "that exists again: beside it instead).", group="files")
def trash_restore(a: TrashIdArgs) -> Dict[str, Any]:
    c = FT.ctx()
    rec = _load(a.id)
    if rec.get("restored"):
        raise ToolError(409, f"{a.id} was already restored at {rec['restored'].get('at')}")
    if not rec.get("moved"):
        raise ToolError(409, f"{a.id} never moved anything ({rec.get('failed', 'unfinished')})")
    out = []
    for it in rec["items"]:
        original = c.resolve_write(it["path"])                         # the key's roots, checked again now
        src = Path(it["trashed_as"])
        if not src.exists() and not src.is_symlink():
            out.append({"path": str(original), "restored": False, "why": "no longer in the trash"})
            continue
        dest = original
        if dest.exists() or dest.is_symlink():                         # never overwrite what is there now
            dest = original.with_name(f"{original.name} (restored {a.id})")
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dest)
        row = {"path": str(original), "restored": True, "to": str(dest), "beside": dest != original}
        if it.get("sha256"):
            row["sha_ok"] = _sha(dest) == it["sha256"]
        out.append(row)
    if all(r["restored"] for r in out):
        for folder in {Path(it["trashed_as"]).parent for it in rec["items"]}:
            try:
                folder.rmdir()                                     # only ever succeeds on the now-EMPTY <id> folder
            except OSError:
                pass
    rec["restored"] = {"at": time.time(), "by": c.caller()}
    _save(rec)
    c.log(f"TRASH {a.id} restored: {sum(1 for r in out if r['restored'])} of {len(out)}")
    return {"ok": all(r["restored"] for r in out), "id": a.id, "items": out}


@tool_specs.register("trash_list", TrashListArgs, "What file_trash moved (newest first): items, size, restored or not.",
                     group="files", read_only=True)
def trash_list(a: TrashListArgs) -> Dict[str, Any]:
    folder = _records()
    out = []
    if folder.is_dir():
        for f in sorted(folder.glob("tr-*.json"), key=lambda p: p.name, reverse=True):
            if len(out) >= a.limit:
                break
            try:
                rec = _load(f.stem)
            except ToolError:
                continue
            out.append({"id": rec["id"], "label": rec.get("label", ""), "created": rec.get("created"),
                        "items": [i["path"] for i in rec["items"]][:20], "bytes": sum(int(i.get("bytes") or 0) for i in rec["items"]),
                        "moved": rec.get("moved"), "restored": rec.get("restored"), "failed": rec.get("failed")})
    return {"ok": True, "trash": out}
