"""reach_tools.py -- wishlist S8, C5 and H4 (REQUIREMENTS 11fj.7-11fj.9): where jobs connect, waking machines, SSH.

S8 -- every job's connections are LOGGED, never blocked (the owner's jobs are his word): while jobs run, the agent
samples the TCP connections of each job's process tree every few seconds and keeps one row per remote address
(first and last seen, the process). `job_connections {id}` answers; `job_result` keeps working as before.

C5 -- `wake_on_lan {mac, broadcast?, port?}` sends the magic packet from this PC (not from a container: a broadcast
does not leave Docker's network). `keep_awake` is automatic: while any job runs, the PC is asked not to sleep
(SetThreadExecutionState), and released when the last one ends, so a long job is never cut off by sleep.

H4 -- `ssh_run {host, command, timeout}` runs one command on another machine with the owner's OWN ssh: his
~/.ssh/config, his keys and agent, BatchMode (never a password prompt). A key kept in the vault is used as
`identity: "{{secret:NAME}}"` -- written for that call only to a file only he can read, removed after.
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from pydantic import Field

import proc_tree
import tool_specs
from job_tools import ToolError
from quiet_spawn import quiet_run

SAMPLE_EVERY_S = 5.0
_STATE: Dict[str, Any] = {"db": None, "last_sample": 0.0, "awake": False, "jobs": None}
_LOCK = threading.Lock()
_SCHEMA = """CREATE TABLE IF NOT EXISTS job_connections (job TEXT, raddr TEXT, rport INTEGER, process TEXT, first_seen REAL,
             last_seen REAL, samples INTEGER, PRIMARY KEY (job, raddr, rport, process))"""


def configure(db_path: Path, running_jobs: Any) -> None:
    """`running_jobs()` -> [{"id", "pid"}] of the jobs running now (the agent's own index)."""
    _STATE.update(db=Path(db_path), jobs=running_jobs)


@contextlib.contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    """The S8 table. Its `with` block commits and CLOSES: from Python 3.11 an unclosed connection lives until the
    garbage collector runs, and on Windows the agent would hold the file between samples (10bc PU1b)."""
    c = sqlite3.connect(str(_STATE["db"]), timeout=5)
    try:
        c.execute(_SCHEMA)
        with c:
            yield c
    finally:
        c.close()


# ------------------------------------------------------------------ S8: TCP connections with their owning process
def tcp_connections() -> List[Tuple[int, str, int]]:
    """(pid, remote address, remote port) of every established/attempted outbound TCP connection on this machine."""
    if sys.platform.startswith("win"):
        return _win_tcp()
    if sys.platform.startswith("linux"):
        return _linux_tcp()
    return _lsof_tcp()


def _win_tcp() -> List[Tuple[int, str, int]]:
    out: List[Tuple[int, str, int]] = []
    iphlp = ctypes.WinDLL("iphlpapi")
    for family, row_size, addr_len in ((2, 24, 4), (23, 56, 16)):           # AF_INET MIB_TCPROW_OWNER_PID, AF_INET6
        size = ctypes.c_ulong(0)
        iphlp.GetExtendedTcpTable(None, ctypes.byref(size), False, family, 5, 0)   # TCP_TABLE_OWNER_PID_ALL
        buf = ctypes.create_string_buffer(size.value + 4096)
        if iphlp.GetExtendedTcpTable(buf, ctypes.byref(size), False, family, 5, 0) != 0:
            continue
        n = int.from_bytes(buf.raw[:4], "little")
        for i in range(n):
            off = 4 + i * row_size
            row = buf.raw[off:off + row_size]
            if family == 2:
                state = int.from_bytes(row[0:4], "little")
                raddr = socket.inet_ntoa(row[12:16])
                rport = int.from_bytes(row[16:18], "big")
                pid = int.from_bytes(row[20:24], "little")
            else:
                raddr = socket.inet_ntop(socket.AF_INET6, row[24:40])
                rport = int.from_bytes(row[44:46], "big")
                state = int.from_bytes(row[48:52], "little")
                pid = int.from_bytes(row[52:56], "little")
            if state in (2,) or rport == 0 or raddr in ("0.0.0.0", "::"):       # 2 = LISTEN
                continue
            out.append((pid, raddr, rport))
    return out


def _linux_tcp() -> List[Tuple[int, str, int]]:
    inode_pid: Dict[str, int] = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            for fd in (d / "fd").iterdir():
                link = os.readlink(fd)
                if link.startswith("socket:["):
                    inode_pid[link[8:-1]] = int(d.name)
        except OSError:
            continue
    out: List[Tuple[int, str, int]] = []
    for name in ("tcp", "tcp6"):
        try:
            lines = Path(f"/proc/net/{name}").read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            cols = line.split()
            if len(cols) < 10 or cols[3] == "0A":                              # 0A = LISTEN
                continue
            rhex, rport_hex = cols[2].split(":")
            if len(rhex) == 8:
                raddr = socket.inet_ntoa(bytes.fromhex(rhex)[::-1])
            else:
                raw = bytes.fromhex(rhex)
                raddr = socket.inet_ntop(socket.AF_INET6, b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4)))
            rport = int(rport_hex, 16)
            pid = inode_pid.get(cols[9])
            if pid and rport:
                out.append((pid, raddr, rport))
    return out


def _lsof_tcp() -> List[Tuple[int, str, int]]:
    if not shutil.which("lsof"):
        return []
    cp = quiet_run(["lsof", "-nP", "-iTCP", "-sTCP:ESTABLISHED,SYN_SENT"], capture_output=True, text=True, timeout=10)
    out = []
    for line in cp.stdout.splitlines()[1:]:
        cols = line.split()
        m = re.search(r"->\[?([0-9a-fA-F:.]+)\]?:(\d+)", line)
        if len(cols) > 2 and m:
            out.append((int(cols[1]), m.group(1), int(m.group(2))))
    return out


def sample_once(now: Optional[float] = None) -> int:
    """One sample: each running job's process tree, its connections recorded. Returns rows touched."""
    now = time.time() if now is None else now
    if now - float(_STATE["last_sample"]) < SAMPLE_EVERY_S or not _STATE.get("db") or not callable(_STATE.get("jobs")):
        return 0
    _STATE["last_sample"] = now
    running = [j for j in (_STATE["jobs"]() or []) if j.get("pid")]
    keep_awake(bool(running))
    if not running:
        return 0
    procs = proc_tree.process_list()
    names = {int(p["pid"]): str(p.get("name") or "") for p in procs}
    owner: Dict[int, str] = {}
    for j in running:
        for pid in proc_tree.descendants(int(j["pid"]), procs):
            owner.setdefault(pid, str(j["id"]))
    touched = 0
    rows = [(owner[pid], raddr, rport, names.get(pid, "")) for pid, raddr, rport in tcp_connections() if pid in owner
            and not raddr.startswith(("127.", "::1"))]
    if not rows:
        return 0
    with _LOCK, _conn() as c:
        for job, raddr, rport, pname in set(rows):
            c.execute("INSERT INTO job_connections(job, raddr, rport, process, first_seen, last_seen, samples) VALUES(?,?,?,?,?,?,1) "
                      "ON CONFLICT(job, raddr, rport, process) DO UPDATE SET last_seen=excluded.last_seen, samples=samples+1",
                      (job, raddr, rport, pname, now, now))
            touched += 1
    return touched


def connections_of(job: str) -> List[Dict[str, Any]]:
    if not _STATE.get("db"):
        return []
    with _conn() as c:
        rows = c.execute("SELECT raddr, rport, process, first_seen, last_seen, samples FROM job_connections WHERE job=? "
                         "ORDER BY first_seen", (job,)).fetchall()
    return [{"address": r[0], "port": r[1], "process": r[2], "first_seen": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r[3])),
             "last_seen": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r[4])), "samples": r[5]} for r in rows]


# ------------------------------------------------------------------ C5: keep awake while jobs run; wake-on-LAN
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def keep_awake(on: bool) -> bool:
    """While any job runs the PC does not go to sleep; released when the last one ends. True when it changed."""
    if bool(on) == bool(_STATE["awake"]):
        return False
    _STATE["awake"] = bool(on)
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
        except (AttributeError, OSError):
            return False
    return True


def magic_packet(mac: str) -> bytes:
    hexes = re.sub(r"[^0-9a-fA-F]", "", str(mac or ""))
    if len(hexes) != 12:
        raise ToolError(400, f"not a MAC address: {mac!r} (six pairs of hex digits, like 3c:7c:3f:12:ab:cd)")
    return b"\xff" * 6 + bytes.fromhex(hexes) * 16


class WakeArgs(tool_specs.ToolArgs):
    mac: str
    broadcast: str = "255.255.255.255"
    port: int = Field(9, ge=1, le=65535)


@tool_specs.register("wake_on_lan", WakeArgs, "Wake a sleeping machine on this network: the magic packet for its MAC, sent from this PC.",
                     group="reach")
def wake_on_lan(a: WakeArgs) -> Dict[str, Any]:
    pkt = magic_packet(a.mac)
    if not re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", a.broadcast):
        raise ToolError(400, "broadcast is an IPv4 address (255.255.255.255, or the network's own, like 192.168.1.255)")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sent = s.sendto(pkt, (a.broadcast, a.port))
    return {"ok": sent == len(pkt), "mac": a.mac, "sent_to": f"{a.broadcast}:{a.port}", "bytes": sent}


class JobConnectionsArgs(tool_specs.ToolArgs):
    id: str = Field(..., pattern=r"^[0-9A-Za-z_.\-]{6,80}$")


@tool_specs.register("job_connections", JobConnectionsArgs, "S8: the remote addresses a job's processes connected to (logged, never blocked).",
                     group="jobs", read_only=True)
def job_connections(a: JobConnectionsArgs) -> Dict[str, Any]:
    rows = connections_of(a.id)
    return {"ok": True, "id": a.id, "count": len(rows), "connections": rows[:200]}


# ------------------------------------------------------------------ H4: SSH with the owner's own ssh
_HOST_RE = re.compile(r"^(?:[A-Za-z0-9_.\-]+@)?[A-Za-z0-9_.\-]+$|^(?:[A-Za-z0-9_.\-]+@)?\[[0-9a-fA-F:]+\]$")


class SshArgs(tool_specs.ToolArgs):
    host: str = Field(..., min_length=1, max_length=200, description="a name from his ~/.ssh/config, or user@host")
    command: str = Field(..., min_length=1, max_length=20000)
    timeout: int = Field(60, ge=5, le=1800)
    port: Optional[int] = Field(None, ge=1, le=65535)
    identity: str = Field("", description='"{{secret:NAME}}" for a key kept in the vault; empty = his own keys and agent')


def ssh_argv(a: SshArgs, identity_file: str = "") -> List[str]:
    if not _HOST_RE.match(a.host) or a.host.startswith("-"):
        raise ToolError(400, f"not a host: {a.host!r}")
    exe = shutil.which("ssh") or "ssh"
    argv = [exe, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "StrictHostKeyChecking=accept-new"]
    if a.port:
        argv += ["-p", str(a.port)]
    if identity_file:
        argv += ["-i", identity_file, "-o", "IdentitiesOnly=yes"]
    return argv + ["--", a.host, a.command]


def _private_file(text: str) -> str:
    fd, path = tempfile.mkstemp(prefix="of-ssh-", suffix=".key")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text.strip() + "\n")
    if sys.platform.startswith("win"):
        user = os.environ.get("USERNAME") or ""
        quiet_run(["icacls", path, "/inheritance:r", "/grant:r", f"{user}:F"], capture_output=True, timeout=30)
    else:
        os.chmod(path, 0o600)
    return path


_VAULT: Dict[str, Any] = {"read": None}


def configure_vault(read_secret: Any) -> None:
    _VAULT["read"] = read_secret


@tool_specs.register("ssh_run", SshArgs, "Run one command on another machine over SSH with the owner's own ssh config and keys "
                     "(BatchMode: never a password prompt).", group="reach")
def ssh_run(a: SshArgs) -> Dict[str, Any]:
    identity_file = ""
    m = re.fullmatch(r"\s*\{\{\s*secret:([a-z0-9][a-z0-9._-]{0,63})\s*\}\}\s*", a.identity or "")
    if a.identity and not m:
        raise ToolError(400, 'identity is "{{secret:NAME}}" (a key kept in the vault) or empty')
    try:
        if m:
            key = _VAULT["read"](m.group(1)) if callable(_VAULT["read"]) else None
            if not key:
                raise ToolError(404, f"no secret named {m.group(1)!r} in the vault")
            identity_file = _private_file(key)
        began = time.monotonic()
        try:
            cp = quiet_run(ssh_argv(a, identity_file), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=a.timeout, stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            raise ToolError(404, "ssh is not installed on this PC (Windows: Settings > Optional features > OpenSSH Client)")
        except subprocess.TimeoutExpired:
            raise ToolError(504, f"ssh {a.host} did not finish within {a.timeout} s")
        out = {"ok": cp.returncode == 0, "host": a.host, "exit_code": cp.returncode, "stdout": cp.stdout[-60000:],
               "stderr": cp.stderr[-20000:], "seconds": round(time.monotonic() - began, 2)}
        if cp.returncode == 255:
            out["hint"] = ("ssh could not connect or sign in (exit 255). BatchMode never asks for a password: the host needs a "
                           "key (his ~/.ssh, or one kept in the vault and named as identity).")
        return out
    finally:
        if identity_file:
            try:
                os.unlink(identity_file)
            except OSError:
                pass
