"""proc_tree.py -- a script and everything it starts, as one thing (wishlist W1: F1, F8).

F8 (wishlist, 2026-11-12): a run_script timeout killed the shell and nothing else. A `dotnet` or `godot` that
PowerShell had started kept running, kept the output pipes open, and the caller got a 504 with no output at all.
So every script now runs as a TREE:

  * Windows: a Job Object. Every process the script starts joins it (children inherit the job), so terminating the
    job ends the whole tree. The job also counts CPU time and peak memory for the job record. A detached job's job
    object is NAMED (`Local\\OpenFist-job-<id>`), so it can be found again from a later agent process while the job runs.
  * POSIX: a new session (process group); `killpg` ends the tree.

F1: a job record judged "still running" by its pid alone can be fooled by Windows reusing that pid for someone
else's process. `creation_time(pid)` is the process's start time, kept in the record and compared later: same pid,
different start time = a stranger, never the job.

The kill-on-close rule. A job object can kill its tree when its last handle closes. That is right while the script
runs (the holder dying should not leave orphans) and wrong after it ends: a script that started Notepad, or a server
it means to leave up, must not have it killed because the script finished. So the holder arms kill-on-close while the
main process runs and `release()` disarms it before letting go.

Pure ctypes and os; no process is spawned here (quiet_spawn is the only door for that).
"""
from __future__ import annotations

import os
import signal
import sys
import time
from typing import Any, Dict, List, Optional

IS_WINDOWS = sys.platform.startswith("win")
CREATE_SUSPENDED = 0x00000004
JOB_NAME_PREFIX = "Local\\OpenFist-job-"


def job_name(job_id: str) -> str:
    safe = "".join(ch for ch in str(job_id) if ch.isalnum() or ch in "-_")[:64]
    return JOB_NAME_PREFIX + safe


if IS_WINDOWS:  # pragma: no cover - exercised by the Windows-only tests on the PC
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    PROCESS_TERMINATE = 0x0001
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_SUSPEND_RESUME = 0x0800
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    SYNCHRONIZE = 0x00100000
    JOB_OBJECT_ALL_ACCESS = 0x1F001F
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    JobObjectBasicAccountingInformation = 1
    JobObjectBasicProcessIdList = 3
    JobObjectExtendedLimitInformation = 9
    TH32CS_SNAPPROCESS = 0x00000002

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                      "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                    ("ThisPeriodTotalUserTime", ctypes.c_longlong), ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                    ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.OpenJobObjectW.restype = wintypes.HANDLE
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(FILETIME)] * 4
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    _INVALID = wintypes.HANDLE(-1).value

    def _filetime_to_epoch(ft: "FILETIME") -> float:
        ticks = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
        return ticks / 1e7 - 11644473600.0

    def creation_time(pid: int) -> Optional[float]:
        """When this pid's CURRENT process started (epoch seconds), or None if it cannot be asked."""
        if not pid:
            return None
        h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return None
        try:
            c, e, k, u = FILETIME(), FILETIME(), FILETIME(), FILETIME()
            if not _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return None
            return round(_filetime_to_epoch(c), 3)
        finally:
            _k32.CloseHandle(h)

    def exit_code_if_ended(pid: int) -> Optional[int]:
        h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return None
        try:
            code = wintypes.DWORD()
            if _k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:
                return int(code.value)
            return None
        finally:
            _k32.CloseHandle(h)

    class THREADENTRY32(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
                    ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD)]

    _k32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
    _k32.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
    _k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenThread.restype = wintypes.HANDLE
    _k32.ResumeThread.argtypes = [wintypes.HANDLE]
    _k32.ResumeThread.restype = wintypes.DWORD

    def _resume_threads(pid: int) -> bool:
        """Fallback: resume each thread of the process (TH32CS_SNAPTHREAD)."""
        snap = _k32.CreateToolhelp32Snapshot(0x00000004, 0)
        if not snap or snap == _INVALID:
            return False
        resumed = False
        try:
            entry = THREADENTRY32()
            entry.dwSize = ctypes.sizeof(THREADENTRY32)
            ok = _k32.Thread32First(snap, ctypes.byref(entry))
            while ok:
                if int(entry.th32OwnerProcessID) == int(pid):
                    th = _k32.OpenThread(0x0002, False, entry.th32ThreadID)          # THREAD_SUSPEND_RESUME
                    if th:
                        resumed = _k32.ResumeThread(th) != 0xFFFFFFFF or resumed
                        _k32.CloseHandle(th)
                ok = _k32.Thread32Next(snap, ctypes.byref(entry))
        finally:
            _k32.CloseHandle(snap)
        return resumed

    def resume(pid: int) -> bool:
        """Let a process created with CREATE_SUSPENDED run. Popen keeps no thread handle, so NtResumeProcess, and the
        per-thread way if that is refused: a process left suspended would hang its caller until the timeout."""
        h = _k32.OpenProcess(PROCESS_SUSPEND_RESUME, False, int(pid))
        if h:
            try:
                if _ntdll.NtResumeProcess(h) == 0:
                    return True
            finally:
                _k32.CloseHandle(h)
        return _resume_threads(pid)

    def _process_children() -> Dict[int, List[int]]:
        snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        kids: Dict[int, List[int]] = {}
        if not snap or snap == _INVALID:
            return kids
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                kids.setdefault(int(entry.th32ParentProcessID), []).append(int(entry.th32ProcessID))
                ok = _k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            _k32.CloseHandle(snap)
        return kids

    def process_list() -> List[Dict[str, Any]]:
        """Every process: pid, parent pid, executable name (W2.3: who is running what, for owner presence)."""
        snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        out: List[Dict[str, Any]] = []
        if not snap or snap == _INVALID:
            return out
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out.append({"pid": int(entry.th32ProcessID), "ppid": int(entry.th32ParentProcessID), "name": str(entry.szExeFile)})
                ok = _k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            _k32.CloseHandle(snap)
        return out

    def named_pids(name: str) -> List[int]:
        """The processes inside a named job object right now ([] when there is no such job)."""
        h = _k32.OpenJobObjectW(0x0004, False, name)            # JOB_OBJECT_QUERY
        if not h:
            return []
        try:
            tree = Tree.__new__(Tree)
            tree.name, tree.handle, tree.attached, tree.error = name, h, True, ""
            return tree.pids()
        finally:
            _k32.CloseHandle(h)

    def _terminate_pid(pid: int, code: int = 1) -> bool:
        h = _k32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
        if not h:
            return False
        try:
            return bool(_k32.TerminateProcess(h, code))
        finally:
            _k32.CloseHandle(h)

    class Tree:
        """One Job Object: attach the script's process, kill it all at once, read what it cost."""

        def __init__(self, name: Optional[str] = None, kill_on_close: bool = True) -> None:
            self.name = name
            self.handle = _k32.CreateJobObjectW(None, name)
            self.error = "" if self.handle else f"CreateJobObject failed ({ctypes.get_last_error()})"
            self.attached = False
            if self.handle and kill_on_close:
                self._set_kill_on_close(True)

        def _set_kill_on_close(self, on: bool) -> bool:
            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if on else 0
            return bool(_k32.SetInformationJobObject(self.handle, JobObjectExtendedLimitInformation,
                                                     ctypes.byref(info), ctypes.sizeof(info)))

        def arm(self, on: bool = True) -> bool:
            """Kill-on-close on or off (A9: a warm host's tree is armed only while it runs a script)."""
            return bool(self.handle) and self._set_kill_on_close(on)

        def attach(self, pid: int) -> bool:
            if not self.handle:
                return False
            h = _k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(pid))
            if not h:
                self.error = f"OpenProcess failed ({ctypes.get_last_error()})"
                return False
            try:
                self.attached = bool(_k32.AssignProcessToJobObject(self.handle, h))
                if not self.attached:
                    self.error = f"AssignProcessToJobObject failed ({ctypes.get_last_error()})"
                return self.attached
            finally:
                _k32.CloseHandle(h)

        def pids(self) -> List[int]:
            if not self.handle:
                return []
            n = 512

            class _IdList(ctypes.Structure):
                _fields_ = [("Assigned", wintypes.DWORD), ("InList", wintypes.DWORD), ("Ids", ctypes.c_size_t * n)]
            lst = _IdList()
            if not _k32.QueryInformationJobObject(self.handle, JobObjectBasicProcessIdList, ctypes.byref(lst), ctypes.sizeof(lst), None):
                return []
            return [int(lst.Ids[i]) for i in range(min(int(lst.InList), n))]

        def kill(self, code: int = 124) -> int:
            """End every process in the tree; returns how many were in it."""
            if not (self.handle and self.attached):
                return 0
            count = len(self.pids())
            _k32.TerminateJobObject(self.handle, code)
            return count

        def accounting(self) -> Dict[str, Any]:
            out: Dict[str, Any] = {}
            if not self.handle:
                return out
            acct = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
            if _k32.QueryInformationJobObject(self.handle, JobObjectBasicAccountingInformation, ctypes.byref(acct), ctypes.sizeof(acct), None):
                out["cpu_s"] = round((acct.TotalUserTime + acct.TotalKernelTime) / 1e7, 2)
                out["processes"] = int(acct.TotalProcesses)
            ext = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            if _k32.QueryInformationJobObject(self.handle, JobObjectExtendedLimitInformation, ctypes.byref(ext), ctypes.sizeof(ext), None):
                out["peak_mb"] = round(ext.PeakJobMemoryUsed / (1024 * 1024), 1)
            return out

        def release(self) -> None:
            """The main process ended normally: let go WITHOUT killing what it left running on purpose."""
            if self.handle:
                self._set_kill_on_close(False)
                _k32.CloseHandle(self.handle)
                self.handle = None

    def kill_named(name: str, code: int = 137) -> int:
        """End the tree of a job object found by name (a detached job still running, from any agent process)."""
        h = _k32.OpenJobObjectW(JOB_OBJECT_ALL_ACCESS, False, name)
        if not h:
            return -1
        try:
            tree = Tree.__new__(Tree)
            tree.name, tree.handle, tree.attached, tree.error = name, h, True, ""
            n = len(tree.pids())
            _k32.TerminateJobObject(h, code)
            return n
        finally:
            _k32.CloseHandle(h)

    def kill_by_walk(pid: int, created: Optional[float] = None, code: int = 137) -> int:
        """Fallback with no job object: the process and its descendants, children started after their parents only
        (a parent pid can be reused, so a 'child' older than its 'parent' is a stranger)."""
        root_created = creation_time(pid)
        if created is not None and root_created is not None and abs(root_created - float(created)) > 1.0:
            return 0
        kids = _process_children()
        order, frontier = [], [int(pid)]
        while frontier:
            p = frontier.pop()
            order.append(p)
            born = creation_time(p)
            for c in kids.get(p, []):
                cb = creation_time(c)
                if c not in order and (born is None or cb is None or cb >= born):
                    frontier.append(c)
        n = 0
        for p in reversed(order):
            n += 1 if _terminate_pid(p, code) else 0
        return n

else:
    def _boot_time() -> Optional[float]:
        try:
            with open("/proc/stat", encoding="ascii") as f:
                for line in f:
                    if line.startswith("btime "):
                        return float(line.split()[1])
        except OSError:
            return None
        return None

    def creation_time(pid: int) -> Optional[float]:
        """When this pid's current process started (epoch seconds); None where the OS will not say (macOS)."""
        if not pid:
            return None
        try:
            with open(f"/proc/{int(pid)}/stat", encoding="ascii", errors="replace") as f:
                fields = f.read().rsplit(")", 1)[1].split()
            boot = _boot_time()
            if boot is None:
                return None
            return round(boot + int(fields[19]) / os.sysconf("SC_CLK_TCK"), 2)
        except (OSError, IndexError, ValueError):
            return None

    def exit_code_if_ended(pid: int) -> Optional[int]:
        return None

    def resume(pid: int) -> bool:
        return True

    class Tree:
        """A process group: the script is started with start_new_session=True, so its pid is the group id."""

        def __init__(self, name: Optional[str] = None, kill_on_close: bool = True) -> None:
            self.name, self.pgid, self.attached, self.error = name, 0, False, ""
            self.handle = True

        def attach(self, pid: int) -> bool:
            try:
                self.pgid = os.getpgid(int(pid))
                self.attached = self.pgid == int(pid)
            except OSError as exc:
                self.error = str(exc)
            return self.attached

        def pids(self) -> List[int]:
            if not self.pgid:
                return []
            out = []
            try:
                for entry in os.listdir("/proc"):
                    if entry.isdigit():
                        try:
                            if os.getpgid(int(entry)) == self.pgid:
                                out.append(int(entry))
                        except OSError:
                            pass
            except OSError:
                return [self.pgid]
            return out

        def kill(self, code: int = 124) -> int:
            if not (self.attached and self.pgid):
                return 0
            count = len(self.pids())
            try:
                os.killpg(self.pgid, signal.SIGTERM)
                deadline = time.time() + 2.0
                while time.time() < deadline and self.pids():
                    time.sleep(0.05)
                if self.pids():
                    os.killpg(self.pgid, signal.SIGKILL)
            except OSError:
                pass
            return count

        def accounting(self) -> Dict[str, Any]:
            try:
                import resource
                ru = resource.getrusage(resource.RUSAGE_CHILDREN)
                peak_kb = ru.ru_maxrss / (1024.0 if sys.platform == "darwin" else 1.0)
                return {"cpu_s": round(ru.ru_utime + ru.ru_stime, 2), "peak_mb": round(peak_kb / 1024.0, 1)}
            except Exception:  # noqa: BLE001
                return {}

        def release(self) -> None:
            self.handle = None

    def kill_named(name: str, code: int = 137) -> int:
        return -1

    def process_list() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        try:
            entries = [e for e in os.listdir("/proc") if e.isdigit()]
        except OSError:
            return out
        for e in entries:
            try:
                with open(f"/proc/{e}/stat", encoding="ascii", errors="replace") as f:
                    raw = f.read()
                name = raw[raw.index("(") + 1:raw.rindex(")")]
                ppid = int(raw.rsplit(")", 1)[1].split()[1])
                out.append({"pid": int(e), "ppid": ppid, "name": name})
            except (OSError, ValueError, IndexError):
                continue
        return out

    def named_pids(name: str) -> List[int]:
        return []

    def kill_by_walk(pid: int, created: Optional[float] = None, code: int = 137) -> int:
        root_created = creation_time(pid)
        if created is not None and root_created is not None and abs(root_created - float(created)) > 1.0:
            return 0
        try:
            os.killpg(int(pid), signal.SIGKILL)
            return 1
        except OSError:
            try:
                os.kill(int(pid), signal.SIGKILL)
                return 1
            except OSError:
                return 0


def kill_group(pgid: int) -> int:
    """POSIX: end a whole process group (a job's script and what it started); 0 where there is none."""
    if IS_WINDOWS or not pgid:
        return 0
    try:
        os.killpg(int(pgid), signal.SIGTERM)
        deadline = time.time() + 2.0
        while time.time() < deadline:
            try:
                os.killpg(int(pgid), 0)
            except OSError:
                return 1
            time.sleep(0.05)
        os.killpg(int(pgid), signal.SIGKILL)
        return 1
    except OSError:
        return 0


def descendants(pid: int, processes: Optional[List[Dict[str, Any]]] = None) -> List[int]:
    """pid and everything below it, by parent links (a child older than its parent is a reused pid: skipped)."""
    procs = process_list() if processes is None else processes
    kids: Dict[int, List[int]] = {}
    for p in procs:
        kids.setdefault(int(p["ppid"]), []).append(int(p["pid"]))
    seen, frontier = [], [int(pid)]
    while frontier:
        cur = frontier.pop()
        if cur in seen:
            continue
        seen.append(cur)
        frontier.extend(k for k in kids.get(cur, []) if k != cur)
    return seen


def is_same_process(pid: int, created: Optional[float]) -> Optional[bool]:
    """True: that pid is still the process that started at `created`. False: the pid now belongs to someone else (or
    nobody). None: cannot tell (no recorded time, or the OS will not say)."""
    if created is None:
        return None
    now = creation_time(pid)
    if now is None:
        return None
    return abs(now - float(created)) <= 1.0


def spawn_flags() -> Dict[str, Any]:
    """Popen keyword arguments so the new process can be put in its tree before it runs anything."""
    if IS_WINDOWS:
        return {"creationflags": CREATE_SUSPENDED}
    return {"start_new_session": True}
