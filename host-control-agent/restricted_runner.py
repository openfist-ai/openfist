"""restricted_runner.py -- the AI's scripts run as a standard user; the owner's word elevates (11cp).

The host agent runs elevated (admin_destructive, 11bu.1) so that the OWNER's requests -- restart a machine,
change a protected file he named -- can be carried out. The AI's own scripts never needed that: the
hosts-file incident (11ce.1) was an elevated `Remove-Item` nobody asked for. 11ce.1's guard is a deny-list
of paths; this is the OS's own answer. A script that arrives from the runner (the AI) and names nothing
the owner named runs under a token Windows itself has restricted:

  * SAFER "normal user" level (`SaferComputeTokenFromLevel`): the Administrators group becomes deny-only
    and every privilege but the basic ones is removed;
  * medium integrity (`SetTokenInformation(TokenIntegrityLevel)`), so system locations refuse the write
    the way they refuse any standard user.

Measured on desk-pc 2026-09-28: under that token `copy NUL C:\\Windows\\System32\\drivers\\etc\\<file>` answers
"Access is denied" and creates nothing; `whoami /groups` shows BUILTIN\\Administrators "Group used for deny
only" and "Medium Mandatory Level". No password, no second account, no UAC prompt: the restricted token is
derived from the agent's own, which CreateProcessAsUser accepts without further privilege.

Windows only; elsewhere `available()` is False and the caller runs the script as it always did.
"""
import ctypes
import os
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional

try:
    import quiet_spawn       # 11fj.6: the one place a child's extra environment (its secrets) comes from
except ImportError:          # loaded from a folder without the agent's modules: no secrets to hand on
    quiet_spawn = None       # type: ignore[assignment]

IS_WINDOWS = sys.platform.startswith("win")
MEDIUM_INTEGRITY_SID = "S-1-16-8192"
LOW_INTEGRITY_SID = "S-1-16-4096"
# S10 (11fj.10): a scoped key with os_roots runs its jobs at LOW integrity: Windows itself refuses every write but to
# objects labelled Low -- the key's roots, labelled when the key was made. Set around a spawn; medium otherwise.
import contextvars as _cv
INTEGRITY: "_cv.ContextVar[str]" = _cv.ContextVar("openfist_integrity", default="medium")
SAFER_SCOPEID_USER = 2
SAFER_LEVELID_NORMALUSER = 0x20000
SAFER_LEVEL_OPEN = 1
TOKEN_INTEGRITY_LEVEL = 25
SE_GROUP_INTEGRITY = 0x20
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x400
CREATE_NEW_PROCESS_GROUP = 0x200
STARTF_USESTDHANDLES = 0x100
STARTF_USESHOWWINDOW = 0x1
HANDLE_FLAG_INHERIT = 0x1


class RestrictedResult:
    """What subprocess.CompletedProcess offers, for the caller that only reads these three."""

    def __init__(self, returncode: int, stdout: str, stderr: str = "") -> None:
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


if IS_WINDOWS:  # pragma: no cover - needs Windows
    from ctypes import wintypes

    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _shell = ctypes.WinDLL("shell32", use_last_error=True)

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]

    class STARTUPINFO(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                    ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD), ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                    ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                    ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    _adv.SaferCreateLevel.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p]
    _adv.SaferComputeTokenFromLevel.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, ctypes.c_void_p]
    _adv.SaferCloseLevel.argtypes = [wintypes.HANDLE]
    _adv.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    _adv.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _adv.CreateProcessAsUserW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                                          wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFO), ctypes.POINTER(PROCESS_INFORMATION)]
    _k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD]
    _k32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    _k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.LocalFree.argtypes = [ctypes.c_void_p]
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE

    def available() -> bool:
        """Only an elevated agent has anything to drop."""
        try:
            return bool(_shell.IsUserAnAdmin())
        except Exception:  # noqa: BLE001
            return False

    def standard_user_token() -> Any:
        """A fresh restricted token: SAFER normal user, medium integrity. Raises OSError with the Win32 error."""
        level = wintypes.HANDLE()
        if not _adv.SaferCreateLevel(SAFER_SCOPEID_USER, SAFER_LEVELID_NORMALUSER, SAFER_LEVEL_OPEN, ctypes.byref(level), None):
            raise OSError(ctypes.get_last_error(), "SaferCreateLevel failed")
        token = wintypes.HANDLE()
        try:
            if not _adv.SaferComputeTokenFromLevel(level, None, ctypes.byref(token), 0, None):
                raise OSError(ctypes.get_last_error(), "SaferComputeTokenFromLevel failed")
        finally:
            _adv.SaferCloseLevel(level)
        sid = ctypes.c_void_p()
        if _adv.ConvertStringSidToSidW(LOW_INTEGRITY_SID if INTEGRITY.get() == "low" else MEDIUM_INTEGRITY_SID, ctypes.byref(sid)):
            til = SID_AND_ATTRIBUTES(sid, SE_GROUP_INTEGRITY)
            set_ok = _adv.SetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, ctypes.byref(til), ctypes.sizeof(til) + 8)
            _k32.LocalFree(sid)
            if not set_ok and INTEGRITY.get() == "low":      # fail closed: never a medium process where low was asked
                err = ctypes.get_last_error()
                _k32.CloseHandle(token)
                raise OSError(err, "SetTokenInformation(low integrity) failed")
        elif INTEGRITY.get() == "low":
            _k32.CloseHandle(token)
            raise OSError(ctypes.get_last_error(), "ConvertStringSidToSid(low integrity) failed")
        return token

    def _spawn(argv: List[str], cwd: Optional[str], stdout_handle: Any, creation_flags: int,
               stderr_handle: Any = None) -> PROCESS_INFORMATION:
        token = standard_user_token()
        try:
            si = STARTUPINFO()
            si.cb = ctypes.sizeof(si)
            si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            si.hStdInput = None
            si.hStdOutput = stdout_handle
            si.hStdError = stderr_handle if stderr_handle is not None else stdout_handle
            pi = PROCESS_INFORMATION()
            cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
            env = quiet_spawn.child_env() if quiet_spawn else None   # 11fj.6 (S7): this process's secrets, nobody else's
            block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items())) + "\0") if env else None
            if not _adv.CreateProcessAsUserW(token, None, cmdline, None, None, True, creation_flags | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
                                             ctypes.cast(block, ctypes.c_void_p) if block is not None else None, cwd or None,
                                             ctypes.byref(si), ctypes.byref(pi)):
                raise OSError(ctypes.get_last_error(), "CreateProcessAsUser failed")
            return pi
        finally:
            _k32.CloseHandle(token)

    def run(argv: List[str], cwd: Optional[str] = None, timeout_seconds: float = 30.0) -> RestrictedResult:
        """Run argv as a standard user, capture stdout+stderr (merged), wait up to the timeout (then terminate)."""
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
        read_end, write_end = wintypes.HANDLE(), wintypes.HANDLE()
        if not _k32.CreatePipe(ctypes.byref(read_end), ctypes.byref(write_end), ctypes.byref(sa), 0):
            raise OSError(ctypes.get_last_error(), "CreatePipe failed")
        _k32.SetHandleInformation(read_end, HANDLE_FLAG_INHERIT, 0)
        try:
            pi = _spawn(argv, cwd, write_end, 0)
        finally:
            _k32.CloseHandle(write_end)
        chunks: List[bytes] = []

        def _reader() -> None:
            buf = ctypes.create_string_buffer(8192)
            n = wintypes.DWORD()
            while _k32.ReadFile(read_end, buf, 8192, ctypes.byref(n), None) and n.value:
                chunks.append(buf.raw[: n.value])

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        waited = _k32.WaitForSingleObject(pi.hProcess, int(max(1.0, timeout_seconds) * 1000))
        timed_out = waited != 0
        if timed_out:
            _k32.TerminateProcess(pi.hProcess, 124)
            _k32.WaitForSingleObject(pi.hProcess, 5000)
        code = wintypes.DWORD(0)
        _k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
        _k32.CloseHandle(pi.hThread)
        _k32.CloseHandle(pi.hProcess)
        t.join(5.0)
        _k32.CloseHandle(read_end)
        text = b"".join(chunks).decode("utf-8", "replace")
        if timed_out:
            raise TimeoutError(f"restricted subprocess timed out after {timeout_seconds}s: {argv[0]}")
        return RestrictedResult(int(code.value), text, "")

    def _open_inheritable(path: str) -> Any:
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
        handle = _k32.CreateFileW(str(path), 0x40000000, 0x1 | 0x2, ctypes.byref(sa), 2, 0x80, None)   # GENERIC_WRITE, share r/w, CREATE_ALWAYS
        if handle in (None, wintypes.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), f"CreateFile({path}) failed")
        return handle

    _k32.ResumeThread.argtypes = [wintypes.HANDLE]
    _k32.ResumeThread.restype = wintypes.DWORD

    def run_to_files(argv: List[str], cwd: Optional[str], timeout_seconds: float, out_path: str, err_path: str) -> Dict[str, Any]:
        """W1 (F8): as a standard user, in its own Job Object, output to files. Created suspended and put in the job
        before it runs a line, so a timeout ends everything it started and what it printed is still there."""
        import proc_tree   # local: this module also loads where proc_tree is not on the path
        out_h, err_h = _open_inheritable(out_path), _open_inheritable(err_path)
        try:
            pi = _spawn(argv, cwd, out_h, proc_tree.CREATE_SUSPENDED, stderr_handle=err_h)
        finally:
            _k32.CloseHandle(out_h)
            _k32.CloseHandle(err_h)
        tree = proc_tree.Tree(None, kill_on_close=True)
        attached = tree.attach(int(pi.dwProcessId))
        _k32.ResumeThread(pi.hThread)
        _k32.CloseHandle(pi.hThread)
        waited = _k32.WaitForSingleObject(pi.hProcess, int(max(0.1, timeout_seconds) * 1000))
        timed_out, killed = waited != 0, 0
        if timed_out:
            killed = tree.kill() if attached else 0
            if not attached:
                _k32.TerminateProcess(pi.hProcess, 124)
                killed = 1
            _k32.WaitForSingleObject(pi.hProcess, 5000)
        code = wintypes.DWORD(0)
        _k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
        _k32.CloseHandle(pi.hProcess)
        acct = tree.accounting()
        tree.release()
        return {"returncode": None if timed_out else int(code.value), "timed_out": timed_out, "killed": killed,
                "tree": attached, "accounting": acct, "pid": int(pi.dwProcessId)}

    def start_detached(argv: List[str], cwd: Optional[str], log_path: str, extra_flags: int = 0) -> int:
        """Run argv as a standard user with stdout+stderr appended to log_path; returns the pid at once.
        extra_flags: e.g. BELOW_NORMAL_PRIORITY_CLASS for a job that yields to the owner (W2.3)."""
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
        handle = _k32.CreateFileW(str(log_path), 0x40000000, 0x1 | 0x2, ctypes.byref(sa), 4, 0x80, None)   # GENERIC_WRITE, share r/w, OPEN_ALWAYS
        if handle in (None, wintypes.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), "CreateFile(log) failed")
        try:
            pi = _spawn(argv, cwd, handle, CREATE_NEW_PROCESS_GROUP | int(extra_flags))
        finally:
            _k32.CloseHandle(handle)
        _k32.CloseHandle(pi.hThread)
        _k32.CloseHandle(pi.hProcess)
        return int(pi.dwProcessId)

else:
    def available() -> bool:
        return False

    def standard_user_token() -> Any:
        raise OSError(0, "not Windows")

    def run(argv: List[str], cwd: Optional[str] = None, timeout_seconds: float = 30.0) -> RestrictedResult:
        raise OSError(0, "not Windows")

    def start_detached(argv: List[str], cwd: Optional[str], log_path: str, extra_flags: int = 0) -> int:
        raise OSError(0, "not Windows")

    def run_to_files(argv: List[str], cwd: Optional[str], timeout_seconds: float, out_path: str, err_path: str) -> Dict[str, Any]:
        raise OSError(0, "not Windows")


ACCESS_DENIED_HINT = ("ran as a standard user -- the AI's own scripts do (11cp); if this is something you want done with "
                      "administrator rights, say so in the request (\"as admin\") or name the protected location yourself")


_DENIED_MARKS = ("access is denied", "access denied", "unauthorizedaccess", "requires elevation", "administrator privileges", "run as administrator",
                 "permission denied", "not permitted", "cannot open", "insufficient privilege", "privilege not held", "elevated")


def looks_like_access_denied(text: str) -> bool:
    """A standard user's failure, in the words Windows and PowerShell use for it ("Cannot open spooler service" included)."""
    low = str(text or "").lower()
    return any(mark in low for mark in _DENIED_MARKS)
