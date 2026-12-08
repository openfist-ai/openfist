"""One resolver for every path a caller hands the host agent (PLAN 10aw LR3, LR4; REQUIREMENTS 11fu).

Two classes of failure found in the host log, squashed here rather than at each call site:

- LR4: a malformed path was an HTTP 500. `file_create` / `file_read` of `D:\\openfist:` (a stray colon from a pasted
  note, runs 566 and 567) reached `Path.resolve()`, which raised `OSError [WinError 123]`, and nothing caught it. The
  planner got "Internal Server Error" with no cause and tried again. Now a path that cannot name a file on this PC is a
  plain 400 that names the path and the reason, before anything is read or written.
- LR3: the planner asks the host for the service's own view of the install (`/app/.env`, `/app/skill-packs/...`,
  runs 570 and 571). `/app` is the container's mount of the install folder, so the host maps it back through
  compose's bind-mount table for the `openfist` service; the baked service code maps to `openfist-service`. A
  path inside a named volume (`/data`) is not a folder on this PC and says so.

`resolve()` is the door; `tests/test_lr345_host_paths.py` fails when agent code resolves a caller's path any other way.
"""
from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

# The compose service whose view of the install the planner sees, and the folder its image is built from.
SERVICE = "openfist"
SERVICE_CODE_DIR = "openfist-service"
_WINDOWS_BAD_CHARS = '<>"|?*'
_DRIVE = re.compile(r"^[A-Za-z]:")
# Does this host really have that folder? (A host that does keeps it: the caller meant the real one.) Tests swap it.
_host_has = os.path.isdir


class BadPath(ValueError):
    """A path that cannot name anything on this PC: an HTTP 400, never a 500."""

    def __init__(self, raw: str, reason: str) -> None:
        self.raw, self.reason = raw, reason
        super().__init__(f"the path '{raw}' is not a valid path on this PC: {reason}. Nothing was read or written.")


def invalid_reason(text: str, windows: bool) -> str:
    """'' when `text` could be a path; otherwise why it cannot (checked before the OS sees it)."""
    if any(ord(ch) < 32 for ch in text):
        return "it holds a control character" + (" (NUL)" if "\x00" in text else "")
    if not windows:
        return ""
    body = text[4:] if text.startswith(("\\\\?\\", "//?/")) else text      # the long-path prefix keeps its '?'
    rest = body[2:] if _DRIVE.match(body) else body
    if ":" in rest:
        return "a ':' may only follow the drive letter (as in D:\\folder)"
    bad = sorted({ch for ch in rest if ch in _WINDOWS_BAD_CHARS})
    if bad:
        return "Windows does not allow " + " ".join(repr(ch) for ch in bad) + " in a path"
    return ""


def describe(exc: BaseException) -> str:
    """The OS's refusal in plain words (each shape seen or possible from Path.resolve on Windows and POSIX)."""
    win = getattr(exc, "winerror", None)
    if win == 123:
        return "the name is not valid on Windows (WinError 123)"
    if win == 21:
        return "the drive is not ready (WinError 21)"
    if win in (53, 67, 1231):
        return f"the network location cannot be reached (WinError {win})"
    if win == 1920:
        return "the system cannot open that file (WinError 1920)"
    if isinstance(exc, PermissionError):
        return "access to it was refused"
    if isinstance(exc, RuntimeError):
        return "a link in it loops back on itself"
    if isinstance(exc, ValueError):
        return f"it cannot be used as a path ({exc})"
    return f"{type(exc).__name__}: {exc}"


def safe_resolve(path: Path, raw: Optional[str] = None) -> Path:
    """Path.resolve() that answers a bad path with BadPath instead of letting the OS error escape."""
    try:
        return path.resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        raise BadPath(str(raw if raw is not None else path), describe(exc)) from exc


# ------------------------------------------------------------------------------- LR3: the service's view
_MOUNT_CACHE: Dict[str, Tuple[float, List[Tuple[str, Optional[str]]]]] = {}


def compose_mounts(compose_text: str, service: str = SERVICE) -> List[Tuple[str, Optional[str]]]:
    """(container path, host path relative to the compose file or None for a named volume) for one service's volumes."""
    out: List[Tuple[str, Optional[str]]] = []
    in_services = in_service = in_volumes = False
    for raw in compose_text.splitlines():
        line = re.sub(r"\s+#.*$", "", raw.rstrip())
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            in_services, in_service, in_volumes = line.strip() == "services:", False, False
            continue
        if not in_services:
            continue
        if indent == 2:
            in_service, in_volumes = line.strip() == f"{service}:", False
            continue
        if not in_service:
            continue
        if indent == 4:
            in_volumes = line.strip() == "volumes:"
            continue
        if in_volumes and line.lstrip().startswith("- "):
            spec = line.lstrip()[2:].strip().strip("'\"")
            parts = spec.split(":")
            if len(parts) >= 2 and parts[1].startswith("/"):
                source, target = parts[0], parts[1]
                host = source if source.startswith(("./", "../")) or source in (".", "..") else None
                out.append((str(PurePosixPath(target)), host))
    return out


def mount_table(repo_root: Path) -> List[Tuple[str, Optional[Path]]]:
    """compose's bind mounts for the service, longest container path first, then /app -> the baked service code."""
    compose = Path(repo_root) / "docker-compose.yml"
    try:
        stamp = compose.stat().st_mtime
        cached = _MOUNT_CACHE.get(str(compose))
        if cached is None or cached[0] != stamp:
            _MOUNT_CACHE[str(compose)] = (stamp, compose_mounts(compose.read_text(encoding="utf-8", errors="replace")))
        rows = _MOUNT_CACHE[str(compose)][1]
    except OSError:
        rows = []
    table: List[Tuple[str, Optional[Path]]] = [
        (target, (Path(repo_root) / host) if host is not None else None) for target, host in rows]
    if not any(t == "/app" for t, _ in table):
        table.append(("/app", Path(repo_root) / SERVICE_CODE_DIR))
    table.sort(key=lambda row: len(row[0]), reverse=True)
    return table


def _container_form(text: str, repo_root: Path) -> Optional[str]:
    """The container path a caller meant, or None. `/app/x`, or the install root with `app` glued on (run 571's
    `d:/openfist/app/.env`) when the install has no folder of that name."""
    slashed = text.replace("\\", "/")
    root = str(repo_root).replace("\\", "/").rstrip("/")
    low, low_root = slashed.lower(), root.lower()
    if root and low.startswith(low_root + "/app") and low[len(low_root) + 4:len(low_root) + 5] in ("", "/"):
        return None if (Path(repo_root) / "app").exists() else "/app" + slashed[len(root) + 4:]
    if slashed.startswith("/") and not slashed.startswith("//") and slashed.strip("/"):
        return str(PurePosixPath(slashed))
    return None


def from_container(text: str, repo_root: Path) -> Optional[Path]:
    """The host path for a container path of the service, None when `text` is not one. Raises BadPath for a path
    inside a named volume, which no folder on this PC holds."""
    form = _container_form(text, repo_root)
    if form is None:
        return None
    for target, host in mount_table(repo_root):
        if form == target or form.startswith(target.rstrip("/") + "/"):
            if os.name != "nt" and _host_has(target):
                return None                                     # this host really has that folder: it is the caller's
            if host is None:
                raise BadPath(text, f"'{target}' is the service's own Docker volume, not a folder on this PC; "
                                    "ask OpenFist itself for what it keeps there")
            rest = form[len(target):].lstrip("/")
            return host / rest if rest else host
    return None


def resolve(raw: str, repo_root: Path, windows: Optional[bool] = None) -> Path:
    """The door: a caller's path as an absolute host Path (container paths mapped), or BadPath (a 400)."""
    text = str(raw or "").strip()
    if not text:
        raise BadPath("", "no path was given")
    win = (os.name == "nt") if windows is None else windows
    mapped = from_container(text, repo_root)
    if mapped is not None:
        return safe_resolve(mapped, text)
    why = invalid_reason(text, win)
    if why:
        raise BadPath(text, why)
    return safe_resolve(Path(text), text)


def is_absolute(raw: str) -> bool:
    """A caller's path is absolute here (a drive path on Windows; a rooted one elsewhere)."""
    try:
        return Path(str(raw or "").strip()).is_absolute()
    except (TypeError, ValueError):
        return False
