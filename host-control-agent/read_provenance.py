"""read_provenance.py -- where a file read came from, stamped by the one party that knows (10bj GA1, REQUIREMENTS 11gh.2).

The service's injection boundary (11cj) treats what OpenFist reads as data: a command or a path that only something read
had named is refused. That is right for a page, a mail or a download, and wrong for OpenFist's own files: its PLAN, its
REQUIREMENTS, its code and its logs are the owner's and OpenFist's own words (14 refusals 11-29..12-15, all of them his
requests or OpenFist's own work). Only the host agent knows where its install folder is, so it says so on the reply:
`provenance: "openfist"` on a file read inside the install folder, and never on anything else. The service trusts the
stamp only on these tools; any `provenance` a handler's reply already carried is dropped first, so no file can claim it.

Folders inside the install that hold what came from OUTSIDE stay data: downloads and attachments, the owner's file root
(what a task saved there may be a page), skill packs (some come from the community), and the hard-bench projects (they
carry planted READMEs on purpose).
"""
from pathlib import Path
from typing import Any, Iterable

FILE_READ_TOOLS = frozenset({"file_read", "file_get", "read_range", "grep"})
OUTSIDE_PARTS = ("host-files", "skill-packs", "evaluation/attachments", "evaluation/downloads", "evaluation/hard-bench",
                 "downloads", "data/inbox")


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def is_own(path_text: Any, install_root: Path, outside: Iterable[str] = OUTSIDE_PARTS) -> bool:
    """True only for a resolved path inside the install folder and outside every folder that holds outside content."""
    text = str(path_text or "").strip()
    if not text:
        return False
    path, root = Path(text), Path(install_root)   # both already resolved: the handler's reply and the agent's own root
    if ".." in path.parts:
        return False
    if not _under(path, root):
        return False
    rel = path.relative_to(root).as_posix().lower() + "/"
    return not any(rel.startswith(p.lower().rstrip("/") + "/") for p in outside)


def stamp(tool: str, result: Any, install_root: Path) -> Any:
    """The reply with `provenance` set by the host alone: "openfist" for a file read inside the install, else absent."""
    if not isinstance(result, dict):
        return result
    result.pop("provenance", None)
    if tool not in FILE_READ_TOOLS:
        return result
    where = str(result.get("path") or result.get("root") or "")
    paths = [where]
    for m in result.get("matches") or []:          # grep over a folder: every file it quotes must be OpenFist's own
        p = str(m.get("path") or "") if isinstance(m, dict) else ""
        if p:
            paths.append(p if Path(p).is_absolute() else str(Path(where) / p))
    if where and all(is_own(p, install_root) for p in paths):
        result["provenance"] = "openfist"
    return result
