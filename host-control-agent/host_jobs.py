"""host_jobs.py -- 11du: what this PC is doing right now (PLAN 10ak, pilot P8); W1 (F1, F5, F15): and how it ended.

The host agent is the busiest part of OpenFist: in October 2026 it ran 2,455 detached jobs (158 hours) -- builds, test
runs, game captures, deploys -- for the owner's Claude sessions and for OpenFist itself. Nothing recorded how a job
ended, and nothing told the next caller that a capture was still running: on 2026-10-21 a deploy had to read log files
to find out that a trailer capture held the GPU before deciding not to rebuild the stack.

So every detached job leaves a small record beside its log (job-<stamp>.json): a label (its first comment line),
what it says it holds ("gpu", "desktop", "stack", "network", "disk" -- the caller's `holds` argument), where it ran,
when it started, and -- checked when anyone asks -- whether it is still running and how it exited. Every run_script
reply carries the jobs still running, so any caller sees what the machine is busy with without asking.

W1 (wishlist 2026-11-12):
  * F1 -- the exit code no longer lives only in the agent that started the job. The job's wrapper writes
    `job-<stamp>.exit` (job_wrapper.py), and that file is believed first. The record keeps the process's creation
    time, so a pid Windows has since given to someone else is never mistaken for the job.
  * F5 -- `jobs.sqlite` indexes the records: "what is running" is one query, not a glob of a 10,000-file folder on
    every reply. The folder stays bounded on its own (`sweep`): logs older than two days are gzipped; jobs outside the
    newest 2,000 AND older than 14 days move into a monthly zip in archive/ -- moved, not deleted. A pinned job stays.
  * F15 -- each record names the agent boot that started it; a job still running under a later boot is marked
    `across_restart`.
Reads and writes only its own records in the jobs folder.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import proc_tree
except ImportError:  # pragma: no cover
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    import proc_tree  # noqa: E402

HOLDS = ("gpu", "desktop", "stack", "network", "disk")
STALE_HOURS = 48.0                     # a pid "alive" after this long is someone else's process now (no creation time known)
KEEP_DAYS = 14.0
KEEP_NEWEST = 2000
GZIP_AFTER_DAYS = 2.0
EXIT_MARK = "[openfist-job-exit]"      # job_wrapper.py's line when it could not write the exit file
INDEX_NAME = "jobs.sqlite"
ARCHIVE_DIR = "archive"
_LOCK = threading.Lock()
# Every change to a job's record is a read-modify-write under this lock (W3.2, 2026-11-28): a reader that settled a
# job wrote back the copy it had loaded and lost a `service` annotation made meanwhile. Settling now applies only the
# keys it owns (SETTLED_KEYS) onto the record as it is at that moment.
_REC_LOCK = threading.Lock()
SETTLED_KEYS = ("ended", "exit_code", "exit_source", "exit_note", "cpu_s", "peak_mb", "processes")
_PROCS: Dict[str, Any] = {}            # stamp -> Popen, for jobs this agent process started
_FILE_RE = re.compile(r"^job-(\d{8}-\d{6}-\d+)\.([A-Za-z0-9]+(?:\.gz)?)$")


def new_stamp(t: Optional[float] = None) -> str:
    t = time.time() if t is None else t
    return time.strftime("%Y%m%d-%H%M%S-", time.localtime(t)) + f"{int(t * 1000) % 1000:03d}"


def label_of(script: str, cwd: str = "", given: str = "") -> str:
    """What the job is, in a line: the caller's label, else the script's first comment, else its first line."""
    if str(given or "").strip():
        return re.sub(r"\s+", " ", str(given)).strip()[:120]
    for line in str(script or "").splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^(?:#|REM\b|::|//)\s*(.+)$", s, re.I)
        if m and m.group(1).strip():
            return m.group(1).strip()[:120]
        if not s.lower().startswith(("set-location", "cd ", "$erroractionpreference", "$progresspreference")):
            return s[:120]
    return (re.split(r"[\\/]", str(cwd).rstrip("\\/"))[-1] if cwd else "") or "job"


NAMED_HOLD_RE = re.compile(r"^(?:repo|name):\S{1,200}$")


def holds_of(value: Any) -> List[str]:
    """The holds a job declares: the five shared ones, plus named ones (W2.3) -- `repo:<path>` or `name:<anything>`."""
    items = value if isinstance(value, (list, tuple)) else re.split(r"[,\s]+", str(value or ""))
    out = []
    for x in items:
        raw = str(x).strip()
        low = raw.lower()
        if low in HOLDS:
            out.append(low)
        elif NAMED_HOLD_RE.match(raw):
            kind, _, rest = raw.partition(":")
            out.append(kind.lower() + ":" + (rest.replace("\\", "/").rstrip("/").lower() if kind.lower() == "repo" else rest))
    return list(dict.fromkeys(out))


def _sidecar(base: Path, stamp: str) -> Path:
    return Path(base) / f"job-{stamp}.json"


def exit_path(base: Path, stamp: str) -> Path:
    return Path(base) / f"job-{stamp}.exit"


# --------------------------------------------------------------------------- the index (F5)
def _db(base: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(Path(base) / INDEX_NAME), timeout=5.0)
    con.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, started REAL, ended REAL, exit_code INTEGER, "
                "pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0, rec TEXT)")
    con.execute("CREATE INDEX IF NOT EXISTS jobs_running ON jobs (ended)")
    return con


def _index_put(base: Path, rec: Dict[str, Any]) -> None:
    try:
        with _LOCK:
            con = _db(base)
            try:
                con.execute("INSERT INTO jobs (id, started, ended, exit_code, pinned, rec) VALUES (?,?,?,?,?,?) "
                            "ON CONFLICT(id) DO UPDATE SET started=excluded.started, ended=excluded.ended, "
                            "exit_code=excluded.exit_code, rec=excluded.rec",
                            (str(rec.get("id")), rec.get("started"), rec.get("ended"), rec.get("exit_code"),
                             1 if rec.get("pinned") else 0, json.dumps(rec)))
                con.commit()
            finally:
                con.close()
    except sqlite3.Error:
        pass


def has_index(base: Path) -> bool:
    return (Path(base) / INDEX_NAME).exists()


def ensure_index(base: Path) -> int:
    """Index every record not yet in it (the records from before W1, or written while the index was missing)."""
    base = Path(base)
    try:
        files = sorted(base.glob("job-*.json"))
    except OSError:
        return 0
    try:
        with _LOCK:
            con = _db(base)
            try:
                have = {row[0] for row in con.execute("SELECT id FROM jobs")}
                added = 0
                for f in files:
                    stamp = f.name[4:-5]
                    if stamp in have:
                        continue
                    try:
                        rec = json.loads(f.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    con.execute("INSERT OR IGNORE INTO jobs (id, started, ended, exit_code, pinned, rec) VALUES (?,?,?,?,?,?)",
                                (stamp, rec.get("started"), rec.get("ended"), rec.get("exit_code"), 1 if rec.get("pinned") else 0,
                                 json.dumps(rec)))
                    added += 1
                con.commit()
                return added
            finally:
                con.close()
    except sqlite3.Error:
        return 0


def _index_ids(base: Path, limit: int, running_only: bool) -> Optional[List[Tuple[str, Optional[str]]]]:
    if not has_index(base):
        return None
    try:
        with _LOCK:
            con = _db(base)
            try:
                sql = "SELECT id, rec FROM jobs " + ("WHERE ended IS NULL " if running_only else "") + "ORDER BY id DESC LIMIT ?"
                return [(r[0], r[1]) for r in con.execute(sql, (int(limit),))]
            finally:
                con.close()
    except sqlite3.Error:
        return None


def _update_record(base: Path, stamp: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Read the record as it is now, change these fields, write it -- all under the record lock."""
    path = _sidecar(base, stamp)
    with _REC_LOCK:
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        rec.update(fields)
        try:
            path.write_text(json.dumps(rec), encoding="utf-8")
        except OSError:
            return None
    _index_put(base, rec)
    return rec


def pin(base: Path, stamp: str, on: bool = True) -> bool:
    """Keep a job's files through every sweep (F5); the tool that asks for it comes with the job tools (A1)."""
    if _update_record(base, stamp, {"pinned": bool(on)}) is None:
        return False
    try:
        with _LOCK:
            con = _db(base)
            try:
                con.execute("UPDATE jobs SET pinned=? WHERE id=?", (1 if on else 0, stamp))
                con.commit()
            finally:
                con.close()
    except sqlite3.Error:
        pass
    return True


# --------------------------------------------------------------------------- records
def record_start(base: Path, stamp: str, *, pid: int, label: str, holds: List[str], cwd: str, language: str,
                 as_user: str = "", proc: Any = None, created: Optional[float] = None, boot: str = "",
                 wrapped: bool = False) -> Dict[str, Any]:
    rec = {"id": stamp, "label": label, "holds": holds, "cwd": cwd, "language": language, "pid": int(pid or 0),
           "as": as_user, "started": time.time(), "ended": None, "exit_code": None}
    if created is not None:
        rec["created"] = created          # the process's own start time: a reused pid is a different process
    if boot:
        rec["boot"] = boot
    if wrapped:
        rec["wrapped"] = True             # job_wrapper.py writes job-<stamp>.exit
    try:
        _sidecar(base, stamp).write_text(json.dumps(rec), encoding="utf-8")
    except OSError:
        pass
    _index_put(base, rec)
    if proc is not None:
        with _LOCK:
            _PROCS[stamp] = proc
    return rec


def pid_state(pid: int) -> Tuple[bool, Optional[int]]:
    """(running, exit code if known) for a process id."""
    if not pid:
        return False, None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(0x1000, False, int(pid))     # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False, None
            try:
                code = wintypes.DWORD()
                if k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return (True, None) if code.value == 259 else (False, int(code.value))   # 259 = STILL_ACTIVE
                return False, None
            finally:
                k32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False, None
    try:
        os.kill(int(pid), 0)
        return True, None
    except ProcessLookupError:
        return False, None
    except PermissionError:
        return True, None
    except OSError:
        return False, None


def read_exit(base: Path, stamp: str) -> Optional[Dict[str, Any]]:
    """How the job said it ended: its exit file, else the marked line at the end of its log."""
    try:
        data = json.loads(exit_path(base, stamp).read_text(encoding="utf-8"))
        if isinstance(data, dict) and "exit_code" in data:
            data["exit_source"] = "exit_file"
            return data
    except (OSError, ValueError):
        pass
    for line in reversed(_tail(Path(base) / f"job-{stamp}.log", 6, width=4000)):
        if line.startswith(EXIT_MARK):
            try:
                data = json.loads(line[len(EXIT_MARK):].strip())
                data["exit_source"] = "log"
                return data
            except ValueError:
                return None
    return None


def _settle(base: Path, rec: Dict[str, Any], now: float) -> Dict[str, Any]:
    """Fill in ended/exit_code for a record that has finished since it was written; save it."""
    stamp = str(rec.get("id") or "")
    if rec.get("ended"):
        if rec.get("wrapped") and rec.get("exit_code") is None and not rec.get("exit_source"):
            late = read_exit(base, stamp)                   # settled in the race below before its exit file was read
            if late is not None:
                fixed = {**rec, "exit_code": late.get("exit_code"), "exit_source": late.get("exit_source"),
                         "exit_note": "exit file read after the job was first settled"}
                return _save_settled(base, stamp, fixed)
        return rec
    reported = read_exit(base, stamp)
    if reported is not None:
        rec = {**rec, "ended": float(reported.get("ended") or now), "exit_code": reported.get("exit_code"),
               "exit_source": reported.get("exit_source")}
        for k in ("cpu_s", "peak_mb", "processes"):
            if reported.get(k) is not None:
                rec[k] = reported[k]
        return _save_settled(base, stamp, rec)
    with _LOCK:
        proc = _PROCS.get(stamp)
    code: Optional[int] = None
    if proc is not None:
        code = proc.poll()
        running = code is None
        if not running and rec.get("wrapped"):
            again = read_exit(base, stamp)          # the wrapper writes the file just before it exits
            if again is not None:
                return _settle(base, rec, now)
    else:
        pid = int(rec.get("pid") or 0)
        running, code = pid_state(pid)
        if running:
            same = proc_tree.is_same_process(pid, rec.get("created"))
            if same is False:
                running, code = False, None         # the pid now belongs to another process (F1)
                rec = {**rec, "exit_note": "its process id now belongs to another program"}
            elif same is None and now - float(rec.get("started") or now) > STALE_HOURS * 3600:
                running = False
        elif rec.get("wrapped"):
            # The wrapper writes its exit file and only then exits, so a dead wrapper has written it: a read that
            # found nothing a moment ago lost the race (2026-11-28: a standard-user push recorded with no exit code
            # while its exit file said 0 -- jobs with no handle here had no second look)
            again = read_exit(base, stamp)
            if again is not None:
                return _settle(base, rec, now)
    if running:
        return rec
    if rec.get("wrapped") and code is not None and proc is None:
        code = None                                 # a dead wrapper's own code is not the script's
    if rec.get("wrapped") and code is None and "exit_note" not in rec:
        rec = {**rec, "exit_note": "ended without reporting an exit code (stopped from outside?)"}
    log = Path(base) / f"job-{stamp}.log"
    try:
        ended = max(float(rec.get("started") or 0), log.stat().st_mtime)
    except OSError:
        ended = now
    rec = {**rec, "ended": ended, "exit_code": code}
    return _save_settled(base, stamp, rec)


def _save_settled(base: Path, stamp: str, rec: Dict[str, Any]) -> Dict[str, Any]:
    with _LOCK:
        _PROCS.pop(stamp, None)
    path = _sidecar(base, stamp)
    with _REC_LOCK:
        try:
            fresh = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            fresh = None
        merged = {**fresh, **{k: rec[k] for k in SETTLED_KEYS if k in rec}} if isinstance(fresh, dict) else rec
        try:
            path.write_text(json.dumps(merged), encoding="utf-8")
        except OSError:
            pass
    _index_put(base, merged)
    return merged


def get(base: Path, stamp: str, boot: str = "") -> Optional[Dict[str, Any]]:
    """One job, settled -- the record, or None when there is no such job."""
    base = Path(base)
    indexed = None
    if has_index(base):
        try:
            with _LOCK:
                con = _db(base)
                try:
                    row = con.execute("SELECT rec FROM jobs WHERE id=?", (stamp,)).fetchone()
                finally:
                    con.close()
            indexed = row[0] if row else None
        except sqlite3.Error:
            indexed = None
    rec = _load(base, stamp, indexed)
    if rec is None:
        return None
    now = time.time()
    rec = _settle(base, rec, now)
    rec["running"] = not rec.get("ended")
    rec["minutes"] = round(((rec.get("ended") or now) - float(rec.get("started") or now)) / 60.0, 1)
    if rec["running"] and boot and rec.get("boot") != boot:
        rec["across_restart"] = True
    return rec


def annotate(base: Path, stamp: str, **fields: Any) -> bool:
    """Add facts to a job's record (who stopped it, and when) -- onto the record as it is now, under the record lock."""
    return _update_record(base, stamp, fields) is not None


def start_info(base: Path, stamp: str) -> Optional[Dict[str, Any]]:
    """What the wrapper wrote once the script was in its tree (job_wrapper.py, W2.2)."""
    try:
        return json.loads((Path(base) / f"job-{stamp}.start").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def log_path(base: Path, stamp: str) -> Path:
    p = Path(base) / f"job-{stamp}.log"
    gz = Path(str(p) + ".gz")
    return gz if (not p.exists() and gz.exists()) else p


def _tail(path: Path, lines: int = 3, width: int = 200) -> List[str]:
    try:
        if not path.exists() and Path(str(path) + ".gz").exists():
            with gzip.open(str(path) + ".gz", "rb") as g:
                text = g.read()[-4096:].decode("utf-8", "replace")
        else:
            with open(path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 4096))
                text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [ln.rstrip()[:width] for ln in text.splitlines() if ln.strip()][-lines:]


def _load(base: Path, stamp: str, indexed: Optional[str]) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(_sidecar(base, stamp).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if indexed:
        try:
            rec = json.loads(indexed)
            rec["archived"] = True
            return rec
        except ValueError:
            return None
    return None


def jobs(base: Path, limit: int = 20, running_only: bool = False, with_tail: bool = True,
         boot: str = "") -> List[Dict[str, Any]]:
    """The newest jobs (records only: jobs from before 11du have none), settled, newest first."""
    base = Path(base)
    now = time.time()
    picked = _index_ids(base, max(limit * 3, 60), running_only)
    if picked is None:
        try:
            files = sorted(base.glob("job-*.json"), reverse=True)[: max(limit * 3, 60)]
        except OSError:
            return []
        picked = [(f.name[4:-5], None) for f in files]
    out = []
    for stamp, indexed in picked:
        rec = _load(base, stamp, indexed)
        if rec is None:
            continue
        rec = _settle(base, rec, now)
        running = not rec.get("ended")
        if running_only and not running:
            continue
        rec["running"] = running
        rec["minutes"] = round(((rec.get("ended") or now) - float(rec.get("started") or now)) / 60.0, 1)
        if running and boot and rec.get("boot") and rec.get("boot") != boot:
            rec["across_restart"] = True            # F15: started by an earlier agent process
        if running and boot and not rec.get("boot"):
            rec["across_restart"] = True            # a record from before W1 is from an earlier boot by definition
        if with_tail:
            rec["log_tail"] = _tail(base / f"job-{rec.get('id')}.log")
        out.append(rec)
        if len(out) >= limit:
            break
    return out


def running_summary(base: Path, boot: str = "") -> List[Dict[str, Any]]:
    """What every run_script reply carries: the jobs still running, in one short line each."""
    out = []
    for j in jobs(base, limit=8, running_only=True, with_tail=False, boot=boot):
        line = {"id": j["id"], "label": j.get("label", "")[:80], "holds": j.get("holds") or [], "minutes": j["minutes"]}
        if j.get("across_restart"):
            line["across_restart"] = True
        out.append(line)
    return out


# --------------------------------------------------------------------------- retention (F5)
def _group_files(base: Path) -> Dict[str, List[Path]]:
    groups: Dict[str, List[Path]] = {}
    try:
        for p in Path(base).iterdir():
            m = _FILE_RE.match(p.name)
            if m and p.is_file():
                groups.setdefault(m.group(1), []).append(p)
    except OSError:
        pass
    return groups


def _newest_mtime(files: List[Path]) -> float:
    best = 0.0
    for p in files:
        try:
            best = max(best, p.stat().st_mtime)
        except OSError:
            pass
    return best


def sweep(base: Path, now: Optional[float] = None, keep_days: float = KEEP_DAYS, keep_newest: int = KEEP_NEWEST,
          gzip_after_days: float = GZIP_AFTER_DAYS, archive_delete_days: float = 0.0) -> Dict[str, int]:
    """Bound the jobs folder without losing anything: gzip old logs, move old jobs into a monthly zip in archive/.
    A running or pinned job is never touched. Archives are only deleted if the owner sets an age
    (OPENFIST_JOB_ARCHIVE_DAYS); by default nothing is ever deleted."""
    base = Path(base)
    now = time.time() if now is None else now
    stats = {"gzipped": 0, "archived_jobs": 0, "archived_files": 0, "archives_deleted": 0, "kept": 0}
    groups = _group_files(base)
    order = sorted(groups, reverse=True)
    newest = set(order[: max(0, int(keep_newest))])
    archive_dir = base / ARCHIVE_DIR
    to_archive: Dict[str, List[Tuple[str, List[Path], bool]]] = {}
    for stamp in order:
        files = groups[stamp]
        rec = None
        side = _sidecar(base, stamp)
        if side.exists():
            try:
                rec = json.loads(side.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rec = None
        if rec is not None and not rec.get("ended"):
            rec = _settle(base, rec, now)
            if not rec.get("ended"):
                stats["kept"] += 1
                continue                            # still running
        if rec is not None and rec.get("pinned"):
            stats["kept"] += 1
            continue
        age_days = (now - _newest_mtime(files)) / 86400.0
        if stamp in newest or age_days <= keep_days:
            stats["kept"] += 1
            if age_days > gzip_after_days:
                for p in files:
                    if p.suffix == ".log":
                        gz = Path(str(p) + ".gz")
                        try:
                            with open(p, "rb") as src, gzip.open(str(gz), "wb") as dst:
                                dst.write(src.read())
                            os.utime(str(gz), (p.stat().st_atime, p.stat().st_mtime))
                            p.unlink()
                            stats["gzipped"] += 1
                        except OSError:
                            try:
                                gz.unlink()
                            except OSError:
                                pass
            continue
        to_archive.setdefault(f"{stamp[:4]}-{stamp[4:6]}", []).append((stamp, files, rec is not None))
    for month, batch in sorted(to_archive.items()):
        moved = _archive_month(archive_dir, month, batch)
        if moved is None:
            stats["archive_errors"] = stats.get("archive_errors", 0) + 1
            continue
        for stamp, files, had_record in batch:
            for p in files:
                try:
                    p.unlink()
                    stats["archived_files"] += 1
                except OSError:
                    pass
            stats["archived_jobs"] += 1
            if had_record:
                _mark_archived(base, stamp)
    if archive_delete_days and archive_delete_days > 0 and archive_dir.exists():
        for z in archive_dir.glob("jobs-*.zip"):
            try:
                if (now - z.stat().st_mtime) / 86400.0 > archive_delete_days:
                    z.unlink()
                    stats["archives_deleted"] += 1
            except OSError:
                pass
    return stats


def _archive_month(archive_dir: Path, month: str, batch: List[Tuple[str, List[Path], bool]]) -> Optional[int]:
    """Add a month's jobs to archive/jobs-<month>.zip ATOMICALLY: the new zip is built beside the old one and swapped
    in with one rename, so an interrupted sweep (an agent restart mid-way, 2026-11-28) can never leave a half-written
    archive -- appending in place would have put every job already in it at risk. Returns the files added, or None
    (and the originals stay where they are) if anything went wrong."""
    final = archive_dir / f"jobs-{month}.zip"
    tmp = archive_dir / f"jobs-{month}.zip.partial"
    try:
        archive_dir.mkdir(exist_ok=True)
        if tmp.exists():
            tmp.unlink()                                # a previous sweep's leftover: its own scratch, never an archive
        if final.exists():
            with zipfile.ZipFile(str(final)) as old:
                if old.testzip() is not None:
                    return None
            shutil.copyfile(str(final), str(tmp))
        added = 0
        with zipfile.ZipFile(str(tmp), "a", zipfile.ZIP_DEFLATED) as z:
            have = set(z.namelist())
            for _stamp, files, _rec in batch:
                for p in files:
                    if p.name not in have:
                        z.write(str(p), arcname=p.name)
                        added += 1
        with zipfile.ZipFile(str(tmp)) as check:
            if check.testzip() is not None:
                tmp.unlink()
                return None
        os.replace(str(tmp), str(final))
        return added
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
        try:
            tmp.unlink()
        except OSError:
            pass
        return None


def _mark_archived(base: Path, stamp: str) -> None:
    try:
        with _LOCK:
            con = _db(base)
            try:
                con.execute("UPDATE jobs SET archived=1 WHERE id=?", (stamp,))
                con.commit()
            finally:
                con.close()
    except sqlite3.Error:
        pass
