"""changesets.py -- wishlist W3.0 (B4): a change you can take back (REQUIREMENTS 11em).

`patch_apply` already makes a multi-file change all or nothing. A changeset is that change plus a record, so it can be
undone later -- "undo what you did to X":

- `changeset_apply {changes, label}` plans the change exactly as patch_apply does (every base hash checked, every
  edit's old text found once), writes the record FIRST -- a manifest and the bytes of every file it will replace --
  and only then swaps the files in. A crash between the two leaves a record that can still restore the originals.
- `changeset_rollback {id}` puts every file back as it was before the changeset (a file it created is removed, a file
  it deleted comes back). It refuses, with a 409 naming them, when any file no longer has the bytes the changeset left
  -- someone (the owner, another session) changed it since, and their work must not be overwritten. `force: true`
  rolls back anyway, after keeping those files' current bytes in the record. The rollback is itself all or nothing.
- `changeset_list`, `changeset_show {id}`: what was changed, when, by whom, with the diff.

Records live in `<agent evaluation folder>/changesets/<id>/` (manifest.json, pre-N.bin, displaced-N.bin). A scoped key
sees and rolls back only its own changesets, and every path is resolved through its roots again at rollback.
"""
from __future__ import annotations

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

CS_ID = r"^cs-\d{8}-\d{6}-\d{3}-[0-9a-f]{4}$"


class ChangesetArgs(tool_specs.ToolArgs):
    changes: List[FT.Change] = Field(..., min_length=1, max_length=500)
    label: str = Field("", max_length=200, description="What the change is, in a line (shown in changeset_list)")


class ChangesetIdArgs(tool_specs.ToolArgs):
    id: str = Field(..., pattern=CS_ID, description="The id changeset_apply returned")


class RollbackArgs(ChangesetIdArgs):
    force: bool = Field(False, description="roll back even files changed since; their current bytes are kept in the record")


class ChangesetListArgs(tool_specs.ToolArgs):
    limit: int = Field(20, ge=1, le=200)


def _root() -> Path:
    c = FT.ctx()
    if c.state_dir is None:
        raise ToolError(501, "this agent keeps no changeset records (no state folder)")
    return Path(c.state_dir) / "changesets"


def _new_id() -> str:
    t = time.time()
    return "cs-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(t)) + f"-{int(t * 1000) % 1000:03d}-{uuid.uuid4().hex[:4]}"


def _manifest_path(cid: str) -> Path:
    return _root() / cid / "manifest.json"


def _write_manifest(cid: str, man: Dict[str, Any]) -> None:
    path = _manifest_path(cid)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(man, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _load(cid: str) -> Dict[str, Any]:
    try:
        man = json.loads(_manifest_path(cid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ToolError(404, f"no changeset {cid}") from None
    who = FT.ctx().caller()
    if who != "owner" and str(man.get("key") or "") != who:
        raise ToolError(404, f"no changeset {cid}")                # another key's changeset is not even acknowledged
    return man


def _brief(man: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": man["id"], "label": man.get("label", ""), "created": man.get("created"), "files": len(man.get("files", [])),
            "paths": [f["path"] for f in man.get("files", [])][:20], "applied": man.get("applied", False),
            "rolled_back": man.get("rolled_back")}


@tool_specs.register("changeset_apply", ChangesetArgs, "patch_apply with a record kept, so the change can be rolled back later "
                     "(changeset_rollback); the record is written before any file moves.", group="files")
def changeset_apply(a: ChangesetArgs) -> Dict[str, Any]:
    c = FT.ctx()
    plan = FT.plan_changes(a.changes)
    cid = _new_id()
    folder = _root() / cid
    folder.mkdir(parents=True, exist_ok=False)
    files = []
    for i, p in enumerate(plan):
        pre = None
        if p.old is not None:
            pre = f"pre-{i}.bin"
            (folder / pre).write_bytes(p.old)
        files.append({"path": str(p.path), "base_sha": FT.sha256_bytes(p.old) if p.old is not None else "absent",
                      "new_sha": FT.sha256_bytes(p.new) if p.new is not None else "absent", "pre": pre})
    man = {"id": cid, "label": a.label, "created": time.time(), "key": c.caller(), "files": files, "applied": False,
           "rolled_back": None, "diff": [r["diff"] for r in FT.plan_report(plan)]}
    _write_manifest(cid, man)
    try:
        FT.commit_plan(plan)                                         # all or nothing; on failure nothing moved
    except Exception as exc:
        man["failed"] = f"{type(exc).__name__}: {getattr(exc, 'detail', exc)}"[:300]
        _write_manifest(cid, man)
        raise
    man["applied"] = True
    _write_manifest(cid, man)
    c.log(f"CHANGESET {cid} applied: {len(plan)} file(s) ({a.label or 'no label'})")
    return {"ok": True, "id": cid, "applied": len(plan), "files": FT.plan_report(plan)}


@tool_specs.register("changeset_rollback", RollbackArgs, "Put every file of a changeset back as it was before it; refused (409) "
                     "if any file changed since, unless force.", group="files")
def changeset_rollback(a: RollbackArgs) -> Dict[str, Any]:
    c = FT.ctx()
    man = _load(a.id)
    if man.get("rolled_back"):
        raise ToolError(409, f"{a.id} was already rolled back at {man['rolled_back'].get('at')}", rolled_back=man["rolled_back"])
    if man.get("failed"):
        raise ToolError(409, f"{a.id} never applied ({man['failed']}); there is nothing to roll back")
    folder = _root() / a.id
    changed = []
    targets = []
    for i, f in enumerate(man["files"]):
        path = c.resolve_write(f["path"])                            # the key's roots, checked again now
        now = path.read_bytes() if path.is_file() else None
        now_sha = FT.sha256_bytes(now) if now is not None else "absent"
        if not man.get("applied"):
            if now_sha not in {f["new_sha"], f["base_sha"]}:         # the apply never finished: anything else is not ours
                changed.append({"path": str(path), "expected": f["new_sha"], "now": now_sha})
        elif now_sha != f["new_sha"]:
            changed.append({"path": str(path), "expected": f["new_sha"], "now": now_sha})
        want = (folder / f["pre"]).read_bytes() if f.get("pre") else None
        targets.append((i, path, now, want))
    if changed and not a.force:
        raise ToolError(409, f"{len(changed)} file(s) changed since {a.id}; rolling back would overwrite that work "
                             "(force: true keeps their current bytes in the record first)", changed=changed)
    displaced = []
    for i, path, now, _ in targets:
        if now is not None and any(ch["path"] == str(path) for ch in changed):
            name = f"displaced-{i}.bin"
            (folder / name).write_bytes(now)
            displaced.append({"path": str(path), "kept_as": str(folder / name)})
    plan = [FT.Planned(path, now, want, FT.sha256_bytes(now) if now is not None else "absent")
            for _, path, now, want in targets if now != want]
    FT.commit_plan(plan)
    man["rolled_back"] = {"at": time.time(), "by": c.caller(), "forced": bool(changed), "displaced": displaced}
    _write_manifest(a.id, man)
    c.log(f"CHANGESET {a.id} rolled back: {len(plan)} file(s)" + (f", {len(displaced)} displaced (force)" if displaced else ""))
    return {"ok": True, "id": a.id, "restored": len(plan), "unchanged": len(targets) - len(plan), "displaced": displaced,
            "files": FT.plan_report(plan)}


@tool_specs.register("changeset_list", ChangesetListArgs, "Recent changesets (newest first): label, files, rolled back or not.",
                     group="files", read_only=True)
def changeset_list(a: ChangesetListArgs) -> Dict[str, Any]:
    root = _root()
    out = []
    if root.is_dir():
        for d in sorted(root.iterdir(), key=lambda p: p.name, reverse=True):
            if len(out) >= a.limit:
                break
            try:
                out.append(_brief(_load(d.name)))
            except ToolError:
                continue
    return {"ok": True, "changesets": out}


@tool_specs.register("changeset_show", ChangesetIdArgs, "One changeset: every file's before and after hash, and the diff.",
                     group="files", read_only=True)
def changeset_show(a: ChangesetIdArgs) -> Dict[str, Any]:
    man = _load(a.id)
    return {"ok": True, **_brief(man), "file_list": man["files"], "diff": man.get("diff", [])}
