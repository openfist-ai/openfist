"""housekeeping.py -- PLAN 10bl HK1 and HK2 (REQUIREMENTS 11gj): OpenFist cleans up after itself.

The owner, 2026-12-24: "clean up anything we don't need"; "Any model that openfist does not use, delete it."; and on
Docker's disk: "Can we build a self-cleaning system in openfist?" Run by loop.py: `cycle` (the start of each night) runs
the whole pass, `housekeep --files` (the end of each queue run) only the first part.

    1. Files (HK1): a queue run's folder under evaluation/queue-scratch, the root's and evaluation's `_*` files and the
       `_cleanup-YYYYMMDD` holding folders, once nothing in them is newer than KEEP_DAYS.
    2. Models (HK1): in the `llm` container's own Ollama and in .openfist-engines/models, one that no setting and no
       plan in progress names, that is older than MODEL_DAYS and had no call in MODEL_DAYS.
    3. Docker (HK2): the build cache trimmed to OPENFIST_DOCKER_CACHE_GB, least recently used first; OpenFist's own
       images nothing uses removed.
    4. Said, never done (HK2): volumes no container uses (once per change of the list), and a host drive running low.

What holds by construction:
    * a file goes only when git itself says it is IGNORED: a tracked file, or new work not yet added, never qualifies;
    * a link or junction is never followed, and nothing outside the repo is a candidate;
    * an image is removed by name, without --force: Docker refuses one that any container, running or stopped, uses;
    * no command here names a volume to remove, and none is a `system prune`;
    * what cannot be read (the job list, the settings, the calls, the containers) means nothing of that kind is removed.
2 to 4 wait while another host job runs or a game of the owner's has the card.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

KEEP_DAYS = 7
MODEL_DAYS = 30
DAY_S = 86400.0
QUEUE_SCRATCH = "evaluation/queue-scratch"
KEEP_NAMES = frozenset({"_queue_run.lock"})
CACHE_KEY, CACHE_GB = "OPENFIST_DOCKER_CACHE_GB", 60.0
ON_KEY = "OPENFIST_HOUSEKEEPING"
LOW_DRIVE = 60 * 10**9          # the host drive behind Docker's disk: under this, he is told
PRUNE_TIMEOUT_S = 1800
STATE_FILE = "housekeeping.json"
OFF = {"0", "off", "false", "no"}
Run = Callable[..., Any]
_HOLDING = re.compile(r"^_cleanup-(\d{8})$")
_UNITS = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12, "KIB": 2**10, "MIB": 2**20, "GIB": 2**30, "TIB": 2**40}


# --------------------------------------------------------------------------- small readers
def size_bytes(text: Any) -> int:
    """Docker's and Ollama's sizes ("83.24GB", "18 GB", "40.96kB (0%)") in bytes; 0 when there is none."""
    m = re.match(r"\s*([\d.]+)\s*([KMGT]?i?B)\b", str(text or ""), re.I)
    return int(float(m[1]) * _UNITS[m[2].upper()]) if m else 0


def gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{n / 1e6:.0f} MB" if n >= 1e6 else f"{max(1, round(n / 1e3))} kB"


def output(run: Run, argv: Sequence[str], timeout: int = 60, **kw: Any) -> Optional[str]:
    """A command's stdout, or None when it could not run or failed (None = "cannot tell", never "nothing there")."""
    try:
        res = run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, **kw)
    except Exception:  # noqa: BLE001 -- a missing program or a timeout is "cannot tell"
        return None
    return str(res.stdout or "") if res.returncode == 0 else None


def json_lines(text: Optional[str]) -> Optional[List[Dict[str, Any]]]:
    if text is None:
        return None
    try:
        return [json.loads(ln) for ln in text.splitlines() if ln.strip()]
    except ValueError:
        return None


# --------------------------------------------------------------------------- 1. files
def _is_link(p: Path) -> bool:
    """A symlink, or on Windows any reparse point (a junction)."""
    try:
        st = os.lstat(str(p))
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def tree(p: Path) -> Tuple[int, float]:
    """(bytes, newest mtime) of a file or folder; links inside a folder are not followed."""
    if not p.is_dir():
        st = p.stat()
        return st.st_size, st.st_mtime
    size, newest = 0, 0.0
    for base, dirs, files in os.walk(str(p)):
        dirs[:] = [d for d in dirs if not _is_link(Path(base) / d)]
        for name in files:
            try:
                st = os.lstat(os.path.join(base, name))
            except OSError:
                continue
            size, newest = size + st.st_size, max(newest, st.st_mtime)
    return size, newest or p.stat().st_mtime


def ignored(root: Path, rels: Sequence[str], run: Run) -> Set[str]:
    """Those git ignores and tracks nothing of. Empty when git cannot be asked."""
    if not rels:
        return set()
    try:
        res = run(["git", "check-ignore", "-z", "--stdin"], cwd=str(root), input="\0".join(rels) + "\0", capture_output=True,
                  text=True, encoding="utf-8", errors="replace", timeout=60)
    except Exception:  # noqa: BLE001
        return set()
    if res.returncode != 0:        # 1 = none is ignored, 128 = git could not tell
        return set()
    yes = {x for x in str(res.stdout or "").split("\0") if x}
    tracked = output(run, ["git", "ls-files", "-z", "--", *rels], cwd=str(root))
    if tracked is None:
        return set()
    held = [t for t in tracked.split("\0") if t]
    return {r for r in yes if not any(t == r or t.startswith(r.rstrip("/") + "/") for t in held)}


def old_scratch(root: Path, now: float) -> List[Tuple[Path, int]]:
    """Candidates by name and age alone: [(path, bytes)]. `clean_files` asks git and the jobs before any goes."""
    out: List[Tuple[Path, int]] = []
    cut = now - KEEP_DAYS * DAY_S
    for folder in (root, root / "evaluation"):
        for p in sorted(folder.iterdir()) if folder.is_dir() else []:
            if not p.name.startswith("_") or p.name in KEEP_NAMES or _is_link(p):
                continue
            if p.is_file():
                size, newest = tree(p)
                if newest < cut:
                    out.append((p, size))
                continue
            m = _HOLDING.match(p.name)      # what was moved in keeps its old dates: the folder's own name says when
            if m:
                try:
                    since = datetime.strptime(m[1], "%Y%m%d").timestamp()
                except ValueError:
                    continue
                if since + DAY_S < cut:      # seven whole days after the day it was made
                    out.append((p, tree(p)[0]))
    runs = root / QUEUE_SCRATCH
    if not _is_link(runs) and runs.is_dir():
        for p in sorted(runs.iterdir()):
            if p.is_dir() and not _is_link(p):
                size, newest = tree(p)
                if newest < cut:
                    out.append((p, size))
    return out


def _delete(p: Path) -> bool:
    try:
        if p.is_dir():
            def writable(fn: Any, path: str, _exc: Any) -> None:      # Windows: a read-only file (git's packs)
                os.chmod(path, stat.S_IWRITE)
                fn(path)
            shutil.rmtree(str(p), onerror=writable)
        else:
            p.unlink()
    except OSError:                # a program holds it open: it waits for the next pass
        return False
    return not p.exists()


def clean_files(root: Path, now: float, jobs: Iterable[Dict[str, Any]], run: Run, dry_run: bool) -> Dict[str, Any]:
    found = old_scratch(root, now)
    rels = {p.relative_to(root).as_posix(): (p, size) for p, size in found}
    said = " ".join(str(j.get("label") or "") + " " + str(j.get("cwd") or "") for j in jobs if isinstance(j, dict)).replace("\\", "/")
    may = ignored(root, list(rels), run)
    gone, kept, freed = [], [], 0
    for rel, (p, size) in rels.items():
        if rel not in may or p.name in said:
            kept.append(rel)
        elif dry_run or _delete(p):
            gone.append(rel)
            freed += size
        else:
            kept.append(rel)
    return {"removed": gone, "kept": kept, "freed": freed}


# --------------------------------------------------------------------------- 2. models
def names_model(text: str, name: str) -> bool:
    """`text` names this model as a whole word; `x:latest` is also named by a bare `x`."""
    forms = [name] + ([name[:-len(":latest")]] if name.endswith(":latest") else [])
    return any(re.search(r"(?<![\w.\-])" + re.escape(f) + r"(?![\w:\-]|\.\w)", text, re.I) for f in forms)


def plan_in_progress(text: str) -> str:
    """PLAN's hand-over and every rung marked next or in progress."""
    lines = text.splitlines()
    at = next((i for i, ln in enumerate(lines) if "Next agent starts here" in ln), None)
    hand: List[str] = []
    for ln in lines[at:] if at is not None else []:
        if not ln.strip():
            break
        hand.append(ln)
    return "\n".join(hand + [ln for ln in lines if "\u23ed" in ln or "\U0001f527" in ln])


def older_than_month(modified: str) -> bool:
    """Ollama's own words ("2 months ago"): over MODEL_DAYS old? Anything unread is new."""
    m = re.match(r"\s*(\d+)\s+(day|week|month|year)s?\s+ago", modified)
    return bool(m) and int(m[1]) * {"day": 1, "week": 7, "month": 30, "year": 365}[m[2]] > MODEL_DAYS


def ollama_models(text: str) -> List[Dict[str, Any]]:
    out = []
    for ln in text.splitlines()[1:]:
        cols = [c.strip() for c in re.split(r"\s{2,}", ln.strip())]
        if len(cols) >= 4 and re.match(r"^[\w./:\-]+$", cols[0]):
            out.append({"name": cols[0], "bytes": size_bytes(cols[2]), "old": older_than_month(cols[3])})
    return out


CALLS_PY = ("import os,json,sqlite3\n"
            "d=os.getenv('OPENFIST_MEMORY_DB') or '/data/openfist.db'\n"
            "c=sqlite3.connect('file:'+d+'?mode=ro',uri=True)\n"
            f"print(json.dumps([r[0] for r in c.execute(\"select distinct model from llm_calls where created_at >= datetime('now','-{MODEL_DAYS} days')\")]))\n")


def called_models(run: Run) -> Optional[List[str]]:
    text = output(run, ["docker", "exec", "openfist", "python", "-c", CALLS_PY], 60)
    try:
        got = json.loads(text or "")
    except ValueError:
        return None
    return [str(x) for x in got if x] if isinstance(got, list) and got else None   # no call at all in a month: cannot tell


def clean_models(root: Path, now: float, run: Run, dry_run: bool) -> Dict[str, Any]:
    out: Dict[str, Any] = {"removed": [], "freed": 0}

    def read(rel: str) -> str:
        try:
            return (root / rel).read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return ""
    env = "\n".join(ln for ln in read(".env").splitlines() if not ln.lstrip().startswith("#"))
    compose = read("docker-compose.yml")
    # a default in the code is a setting too: the embedding model is named nowhere else, and its calls are not in llm_calls
    code = "\n".join(ln for folder in ("openfist-service", "host-control-agent") for f in sorted((root / folder).glob("*.py"))
                     for ln in read(f"{folder}/{f.name}").splitlines() if "MODEL" in ln)
    if not re.search(r"^OLLAMA_MODEL=\S", env, re.M) or not compose or not code:
        return {**out, "why": "the settings could not be read"}
    called = called_models(run)
    if called is None:
        return {**out, "why": "the calls of the last month could not be read"}
    used = "\n".join([env, compose, code, read("scripts/selfimprove/train_night.py"), read("scripts/bench/openclaw_agent.py"),
                      plan_in_progress(read("PLAN.md")), *called])
    shared = re.search(r"^OPENFIST_OLLAMA_MODELS_DIR=\S", env, re.M)   # a folder his own Ollama uses too: never ours to thin
    listed = None if shared else output(run, ["docker", "exec", "llm", "ollama", "list"], 60)
    for m in ollama_models(listed or ""):
        if m["old"] and not names_model(used, m["name"]):
            if dry_run or output(run, ["docker", "exec", "llm", "ollama", "rm", m["name"]], 300) is not None:
                out["removed"].append(m["name"])
                out["freed"] += m["bytes"]
    store = root / ".openfist-engines" / "models"
    for p in sorted(store.iterdir()) if store.is_dir() and not _is_link(store) else []:
        if not p.is_dir() or _is_link(p) or names_model(used, p.name) or names_model(used, f"lu3-{p.name}:latest"):
            continue
        size, newest = tree(p)
        if newest < now - MODEL_DAYS * DAY_S and (dry_run or _delete(p)):
            out["removed"].append(p.name)
            out["freed"] += size
    return out


# --------------------------------------------------------------------------- 3. Docker
def cache_cap(value: str) -> Optional[int]:
    """The cap in bytes; None = off (0, off). Unreadable = the default."""
    text = str(value or "").strip().lower()
    if text in OFF:
        return None
    try:
        n = float(text) if text else CACHE_GB
    except ValueError:
        n = CACHE_GB
    return int(n * 1e9) if n > 0 else None


def cache_size(run: Run) -> Optional[int]:
    rows = json_lines(output(run, ["docker", "system", "df", "--format", "json"], 120))
    return next((size_bytes(r.get("Size")) for r in rows or [] if r.get("Type") == "Build Cache"), None)


def trim_cache(run: Run, cap: Optional[int], dry_run: bool) -> Dict[str, Any]:
    before = cache_size(run) if cap is not None else None
    if cap is None or before is None:
        return {"freed": 0, "why": "off" if cap is None else "Docker could not be asked"}
    if before <= cap:
        return {"before": before, "after": before, "freed": 0}
    if dry_run:
        return {"before": before, "after": cap, "freed": before - cap}
    done = output(run, ["docker", "buildx", "prune", "--force", "--max-used-space", str(cap)], PRUNE_TIMEOUT_S)
    after = cache_size(run)
    out = {"before": before, "after": before if after is None else after}
    out["freed"] = max(0, out["before"] - out["after"])
    return out if done is not None else {**out, "why": "the trim did not finish"}


def compose_images(root: Path, project: str) -> Set[str]:
    """Every image a compose file may start: each service's built name (any overlay, any profile) and each `image:`."""
    keep: Set[str] = set()
    for f in sorted(root.glob("docker-compose*.yml")):
        inside = False
        for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if re.match(r"^\S", ln) and not ln.startswith("#"):
                inside = ln.startswith("services:")
            m = re.match(r"^  ([A-Za-z0-9_.\-]+):\s*(?:#.*)?$", ln)
            if inside and m:
                keep.add(f"{project}-{m[1]}")
            m = re.match(r"^\s+image:\s*[\"']?([^\s\"'#]+)", ln)
            if m:
                keep.add(m[1])
    return keep


def _age_days(created: Any, now: float) -> float:
    m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ([+-]\d{4})", str(created or ""))
    return (now - datetime.strptime(f"{m[1]} {m[2]}", "%Y-%m-%d %H:%M:%S %z").timestamp()) / DAY_S if m else 0.0


def clean_images(root: Path, now: float, run: Run, project: str, dry_run: bool) -> Dict[str, Any]:
    """OpenFist's own: named `<project>-*`, or left untagged by a rebuild and labelled with this compose project."""
    out: Dict[str, Any] = {"removed": [], "freed": 0}
    ids = output(run, ["docker", "ps", "-aq", "--no-trunc"])
    named = json_lines(output(run, ["docker", "image", "ls", "--no-trunc", "--format", "json"]))
    loose = json_lines(output(run, ["docker", "image", "ls", "--no-trunc", "--filter", "dangling=true", "--filter",
                                    f"label=com.docker.compose.project={project}", "--format", "json"]))
    keep = compose_images(root, project)
    if ids is None or named is None or loose is None or not keep:
        return {**out, "why": "Docker or the compose files could not be read"}
    used: Set[str] = set()
    if ids.split():
        seen = output(run, ["docker", "inspect", "--format", "{{.Image}} {{.Config.Image}}", *ids.split()])
        if seen is None:
            return {**out, "why": "the containers could not be read"}
        used = set(seen.split())
    for im in named + loose:
        repo, tag, iid = str(im.get("Repository") or ""), str(im.get("Tag") or ""), str(im.get("ID") or "")
        tagged = repo not in ("", "<none>")
        ref = f"{repo}:{tag}" if tagged else iid
        if tagged and not repo.startswith(project + "-") or not tagged and im not in loose:
            continue
        if iid in used or ref in used or repo in used or repo in keep or ref in keep or _age_days(im.get("CreatedAt"), now) <= KEEP_DAYS:
            continue
        if ref not in out["removed"] and (dry_run or output(run, ["docker", "image", "rm", ref], 300) is not None):
            out["removed"].append(ref)
            out["freed"] += size_bytes(im.get("Size"))
    return out


# --------------------------------------------------------------------------- 4. said, never done
def unused_volumes(root: Path, run: Run) -> Optional[Dict[str, int]]:
    """{name: bytes} of the volumes no container uses, no compose file of OpenFist's names, and that hold something. Read only: nothing here removes one."""
    text = output(run, ["docker", "system", "df", "-v", "--format", "{{json .Volumes}}"], 180)
    try:
        rows = json.loads(text or "")
    except ValueError:
        return None
    if not isinstance(rows, list):
        return None
    ours = set(re.findall(r"^\s+name:\s*([\w.\-]+)", "\n".join(f.read_text(encoding="utf-8", errors="replace")
                                                              for f in sorted(root.glob("docker-compose*.yml"))), re.M))
    return {str(v.get("Name")): size_bytes(v.get("Size")) for v in rows
            if isinstance(v, dict) and str(v.get("Links")) == "0" and size_bytes(v.get("Size")) > 0 and str(v.get("Name")) not in ours}


def volumes_line(vols: Dict[str, int]) -> str:
    each = ", ".join(f"{n} ({gb(b)})" for n, b in sorted(vols.items(), key=lambda kv: -kv[1])[:8])
    more = f" and {len(vols) - 8} more" if len(vols) > 8 else ""
    return f"Docker volumes no container uses, kept until you say: {each}{more}"


def drive_line(free: Optional[int], disk: Optional[int], used: Optional[int]) -> str:
    if free is None or free >= LOW_DRIVE:
        return ""
    back = f"; compacting Docker's disk would give back about {gb(disk - used)}" if disk and used and disk - used > 1e9 else ""
    return f"The drive that holds Docker's disk has {gb(free)} free{back}"


def drive_room(run: Run, distro: str) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    """(free on the host drive, the disk file's size, used inside it). The last two are asked only when room is low."""
    import engines  # scripts/engines.py: LU3's reading of the runtime's disk
    free = engines.runtime_disk_free()
    if free is None or free >= LOW_DRIVE:
        return free, None, None
    disk = sum(p.stat().st_size for d in engines.runtime_disk_folders() for p in Path(d).glob("*.vhdx"))
    text = output(run, ["wsl", "-d", distro, "--", "df", "-k", "/var/lib/docker"])
    cols = (text or "").strip().splitlines()[-1].split() if (text or "").strip() else []
    return free, disk or None, int(cols[2]) * 1024 if len(cols) >= 6 and cols[2].isdigit() else None


# --------------------------------------------------------------------------- the pass
def _load(path: Path) -> Dict[str, Any]:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _count(n: int, one: str) -> str:
    return f"{n} {one}{'' if n == 1 else 's'}"


def housekeep(root: Path, state_dir: Path, run: Run, jobs: Optional[List[Dict[str, Any]]], wait: str = "",
              setting: Callable[[str], str] = lambda k: "", files_only: bool = False, dry_run: bool = False,
              now: Optional[float] = None, room: Optional[Callable[[], Tuple[Optional[int], Optional[int], Optional[int]]]] = None
              ) -> Dict[str, Any]:
    """One pass. `jobs`: the host's running jobs, None = could not be listed (then nothing is removed). `wait`: why the
    models and Docker wait ('' = they may go). `summary` is the Updates line; '' = nothing went and nothing to say.
    A files-only pass (a queue run's end) has no way into Updates, so its line waits for the next night's."""
    now = time.time() if now is None else now
    out: Dict[str, Any] = {"command": "housekeeping", "state": "done", "dry_run": dry_run, "summary": "", "freed": 0}
    if setting(ON_KEY).strip().lower() in OFF:
        return {**out, "state": "skipped", "why": f"{ON_KEY} is off"}
    if jobs is None:
        return {**out, "state": "skipped", "why": "the host could not list its jobs"}
    path = state_dir / STATE_FILE
    memo = _load(path)
    went: List[str] = []
    said: List[str] = []

    def part(name: str, fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        try:
            got = fn()
        except Exception as exc:  # noqa: BLE001 -- one part never costs the others, nor the night
            got = {"freed": 0, "error": f"{type(exc).__name__}: {exc}"[:200]}
        out[name] = got
        out["freed"] += int(got.get("freed") or 0)
        return got

    n = len(part("files", lambda: clean_files(root, now, jobs, run, dry_run)).get("removed") or [])
    if n:
        went.append(_count(n, "old scratch item"))
    if files_only:
        pass
    elif wait:
        out["waits"] = wait
    else:
        gone = part("models", lambda: clean_models(root, now, run, dry_run)).get("removed") or []
        if gone:
            went.append(f"{_count(len(gone), 'model')} OpenFist does not use ({', '.join(gone)})")
        cache = part("cache", lambda: trim_cache(run, cache_cap(setting(CACHE_KEY)), dry_run))
        if cache.get("freed"):
            went.append(f"Docker's build cache ({gb(cache['before'])} -> {gb(cache['after'])})")
        project = setting("COMPOSE_PROJECT_NAME").strip() or re.sub(r"[^a-z0-9_-]", "", root.name.lower())
        gone = part("images", lambda: clean_images(root, now, run, project, dry_run)).get("removed") or []
        if gone:
            went.append(_count(len(gone), "old OpenFist image"))
        try:
            vols = unused_volumes(root, run)
        except Exception:  # noqa: BLE001
            vols = None
        if vols is not None:
            out["volumes"] = vols
            if vols and sorted(vols) != memo.get("volumes"):
                said.append(volumes_line(vols))
            memo["volumes"] = sorted(vols)
        try:
            low = drive_line(*(room or (lambda: drive_room(run, setting("OPENFIST_VM_DISTRO") or "rancher-desktop")))())
        except Exception:  # noqa: BLE001
            low = ""
        if low:
            said.append(low)
    line = ""
    if went:
        line = f"{'Would remove' if dry_run else 'Removed'} {', '.join(went)}: {gb(out['freed'])}"
    lines = [x for x in [line, *said] if x]
    if dry_run:
        out["summary"] = ". ".join(lines)
        return out
    waiting = [str(x) for x in memo.get("waiting") or []]
    if files_only:
        memo["waiting"] = (waiting + lines)[-10:]
    else:
        lines, memo["waiting"] = waiting + lines, []
    out["summary"] = ". ".join(lines)[:900]
    state_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(memo, indent=1), encoding="utf-8")
    return out
