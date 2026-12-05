"""tool_forge.py -- wishlist T1 and S11's plugin half (REQUIREMENTS 11fj.20): a tool it does not have, made, tested, pinned.

When no tool does the job ("convert this sample"), a task writes a PLUGIN: a folder under <install>/plugins/<name>/ with

  manifest.json   {name, description, version, entry: "tool.py", tests: "test_tool.py", tools: [{name, summary, args}],
                   hosts: [the host names it may connect to -- none by default], timeout_seconds}
  tool.py         one function per tool:   def convert(args: dict, out: str) -> dict   (out: the folder it writes in)
  test_tool.py    test_* functions:        def test_convert(tmp): ...   (tmp: an empty folder of its own)

Standard-library Python, run by the agent's own interpreter. Its limits are its manifest, enforced where the machine can:

  S10  -- it runs at Low integrity (Windows): it can read, but write only inside its own folder (labelled Low); the
          agent copies the results it made to where they were asked for, through the file plane (roots, the owner's words);
  S8   -- its connections are sampled while it runs: one outside its manifest's hosts fails its test, and at use
          disables it until it is tested again;
  S11  -- pinned by hash: a plugin is DISABLED until its tests are green, enabling pins the hash that was tested, and a
          plugin whose files changed since (by anyone) is refused until it is tested again.

Where Low integrity is not available (another OS, an agent that is not elevated) the plugin runs as the agent's user and
every answer says the write limit was not enforced -- the tests, the pin and the connection check still hold.
Nothing is deleted: rewriting a plugin moves the old folder to plugins/.old/.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from pydantic import Field

import tool_specs
from job_tools import ToolError

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
REL_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,120}$")
MAX_FILES, MAX_BYTES = 24, 200_000
SKIP = {"runs", ".openfist-tmp", "__pycache__", ".pytest_cache"}
_LOCK = threading.Lock()
_PORTS: Dict[str, Any] = {"root": None, "start": None, "get": None, "log": None, "connections": None, "label": None,
                          "low_ok": lambda: False, "python": sys.executable, "copy_out": None, "sleep": time.sleep}

TEST_HARNESS = r'''
import importlib.util, inspect, json, os, sys, tempfile, traceback
folder = sys.argv[1]
sys.path.insert(0, folder)
m = json.load(open(os.path.join(folder, "manifest.json"), encoding="utf-8"))
tmp_root = os.environ.get("TEMP") or tempfile.gettempdir()
results = []
spec = importlib.util.spec_from_file_location("forge_tests", os.path.join(folder, m.get("tests", "test_tool.py")))
mod = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(mod)
except Exception:
    print("FORGE_RESULT " + json.dumps({"passed": 0, "failed": 1, "results": [{"test": "(import)", "ok": False, "error": traceback.format_exc()[-1500:]}]}))
    sys.exit(1)
for name, fn in sorted(vars(mod).items()):
    if not (name.startswith("test_") and callable(fn)):
        continue
    tmp = tempfile.mkdtemp(prefix=name[:20] + "-", dir=tmp_root)
    try:
        fn(tmp) if len(inspect.signature(fn).parameters) else fn()
        results.append({"test": name, "ok": True})
    except Exception:
        results.append({"test": name, "ok": False, "error": traceback.format_exc()[-1500:]})
# 11fj.32 (bench HB7 run 3): models write unittest.TestCase classes too -- each runs in a folder of its own
import unittest
class _Collect(unittest.TestResult):
    def addSuccess(self, test):
        results.append({"test": test.id().split(".", 1)[-1], "ok": True})
    def addFailure(self, test, err):
        results.append({"test": test.id().split(".", 1)[-1], "ok": False, "error": self._exc_info_to_string(err, test)[-1500:]})
    addError = addFailure
suite = unittest.defaultTestLoader.loadTestsFromModule(mod)
if suite.countTestCases():
    here = os.getcwd()
    os.chdir(tempfile.mkdtemp(prefix="unittest-", dir=tmp_root))
    try:
        suite.run(_Collect())
    finally:
        os.chdir(here)
passed = sum(1 for r in results if r["ok"])
print("FORGE_RESULT " + json.dumps({"passed": passed, "failed": len(results) - passed, "results": results}))
sys.exit(0 if results and passed == len(results) else 1)
'''

RUN_HARNESS = r'''
import importlib.util, inspect, json, os, sys, traceback
folder, tool, args_path, out = sys.argv[1:5]
sys.path.insert(0, folder)
m = json.load(open(os.path.join(folder, "manifest.json"), encoding="utf-8"))
spec = importlib.util.spec_from_file_location("forge_entry", os.path.join(folder, m.get("entry", "tool.py")))
mod = importlib.util.module_from_spec(spec)
res_path = os.path.join(os.path.dirname(out), "result.json")
try:
    spec.loader.exec_module(mod)
    fn = getattr(mod, tool)
    args = json.load(open(args_path, encoding="utf-8"))
    value = fn(args, out) if len(inspect.signature(fn).parameters) >= 2 else fn(args)
    json.dump({"ok": True, "result": value}, open(res_path, "w", encoding="utf-8"), default=str)
except Exception:
    json.dump({"ok": False, "error": traceback.format_exc()[-2000:]}, open(res_path, "w", encoding="utf-8"))
    sys.exit(1)
'''


def configure(root: Path, *, start: Callable[[Dict[str, Any]], Dict[str, Any]], get: Callable[[str], Optional[Dict[str, Any]]],
              log: Callable[[str], str], connections: Callable[[str], List[Dict[str, Any]]], label: Callable[[str, str], str],
              low_ok: Callable[[], bool], resolve_write: Callable[[str], Path], python: str = "") -> None:
    _PORTS.update(root=Path(root), start=start, get=get, log=log, connections=connections, label=label, low_ok=low_ok,
                  copy_out=lambda out, dest, replace=(): copy_out(out, resolve_write(dest), replace), python=python or sys.executable)


def _same_file(path: Any) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def copy_out(out: Path, target: Path, replace: Any = ()) -> List[str]:
    """What the plugin made, copied into the folder asked for (resolved by the file plane). Never over a file that is
    there -- "name (2).ext" instead -- unless the caller's own earlier run put it there (`replace`, 11fk.1: HB7 run 4
    fixed its tool and ran it twelve times, and each better CSV landed as "contacts (N).csv" beside the first, wrong one)."""
    target.mkdir(parents=True, exist_ok=True)
    mine = {_same_file(r) for r in (replace or ())}
    copied = []
    for p in sorted(Path(out).rglob("*")):
        if not p.is_file():
            continue
        dest = target / p.relative_to(out)
        dest.parent.mkdir(parents=True, exist_ok=True)
        n = 2
        while dest.exists() and _same_file(dest) not in mine:
            dest = dest.with_name(f"{dest.stem.rsplit(' (', 1)[0]} ({n}){dest.suffix}")
            n += 1
        shutil.copy2(p, dest)
        copied.append(str(dest))
    return copied


# ------------------------------------------------------------------------------------------------ the pure parts
def check_manifest(name: str, m: Any) -> Dict[str, Any]:
    if not NAME_RE.match(str(name or "")):
        raise ToolError(400, "a plugin's name is lowercase letters, digits and _ (2-41 characters), starting with a letter")
    if not isinstance(m, dict):
        raise ToolError(400, "manifest must be an object")
    tools = m.get("tools") or []
    if not isinstance(tools, list) or not tools:
        raise ToolError(400, "manifest.tools must list at least one tool: {name, summary, args}")
    clean_tools = []
    for t in tools:
        if not isinstance(t, dict) or not re.match(r"^[a-z][a-z0-9_]{1,40}$", str(t.get("name") or "")):
            raise ToolError(400, f"each tool needs a name like 'convert' (got {t!r:.80})")
        args = t.get("args") if isinstance(t.get("args"), dict) else {}
        clean_tools.append({"name": t["name"], "summary": str(t.get("summary") or "")[:300], "args": {str(k)[:40]: str(v)[:200] for k, v in args.items()}})
    hosts = [str(h).strip().lower() for h in (m.get("hosts") or []) if str(h).strip()]
    for h in hosts:
        if not re.match(r"^[a-z0-9.-]{1,253}$", h):
            raise ToolError(400, f"{h!r} is not a host name")
    try:
        timeout = int(m.get("timeout_seconds") or 120)
    except (TypeError, ValueError):
        timeout = 120
    return {"name": name, "description": str(m.get("description") or "")[:500], "version": str(m.get("version") or "1")[:20],
            "entry": str(m.get("entry") or "tool.py"), "tests": str(m.get("tests") or "test_tool.py"), "tools": clean_tools,
            "hosts": hosts, "timeout_seconds": max(10, min(timeout, 1500))}   # inside the runner's 30-minute call


def check_files(files: Any, manifest: Dict[str, Any]) -> Dict[str, str]:
    if not isinstance(files, dict) or not files:
        raise ToolError(400, "files must map a relative path to its text, e.g. {\"tool.py\": \"...\", \"test_tool.py\": \"...\"}")
    if len(files) > MAX_FILES:
        raise ToolError(400, f"at most {MAX_FILES} files")
    out = {}
    for rel, text in files.items():
        rel = str(rel).replace("\\", "/")
        if not REL_RE.match(rel) or ".." in rel.split("/") or rel.split("/")[0] in SKIP or rel == "manifest.json":
            raise ToolError(400, f"{rel!r} is not a plain relative path inside the plugin")
        body = str(text if text is not None else "")
        if len(body.encode("utf-8")) > MAX_BYTES:
            raise ToolError(400, f"{rel} is over {MAX_BYTES // 1000} KB")
        out[rel] = body
    for need in (manifest["entry"], manifest["tests"]):
        if need not in out:
            raise ToolError(400, f"the plugin needs {need} (its code) and its tests" if need == manifest["entry"] else f"the plugin needs its tests ({need})")
    return out


def plugin_hash(folder: Path) -> str:
    """sha256 over every file's relative path and bytes, in order; what a run makes (runs/, temp) is not the plugin."""
    h = hashlib.sha256()
    for p in sorted(Path(folder).rglob("*")):
        rel = p.relative_to(folder).as_posix()
        if not p.is_file() or rel.split("/")[0] in SKIP:
            continue
        h.update(rel.encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def outside_hosts(conns: List[Dict[str, Any]], hosts: List[str], resolve: Callable[[str], List[str]]) -> List[str]:
    """The connections whose address is none of the manifest's hosts' addresses."""
    allowed = set()
    for h in hosts:
        try:
            allowed |= set(resolve(h))
        except OSError:
            continue
    return sorted({f"{c.get('address')}:{c.get('port')}" for c in conns if str(c.get("address")) not in allowed})


def _resolve(host: str) -> List[str]:
    return [ai[4][0] for ai in socket.getaddrinfo(host, None)]


def parse_test_output(text: str) -> Dict[str, Any]:
    for line in reversed(str(text or "").splitlines()):
        if line.startswith("FORGE_RESULT "):
            try:
                return json.loads(line[len("FORGE_RESULT "):])
            except ValueError:
                break
    return {"passed": 0, "failed": 0, "results": []}


# ------------------------------------------------------------------------------------------------ state
def _root() -> Path:
    root = _PORTS.get("root")
    if not root:
        raise ToolError(503, "the tool forge is not configured on this agent")
    root.mkdir(parents=True, exist_ok=True)
    return root


def _state() -> Dict[str, Any]:
    p = _root() / "forge.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except ValueError:
        return {}


def _save(state: Dict[str, Any]) -> None:
    p = _root() / "forge.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def _folder(name: str) -> Path:
    if not NAME_RE.match(str(name or "")):
        raise ToolError(400, f"no plugin named {name!r}")
    return _root() / name


def _harness(kind: str) -> Path:
    p = _root() / "_harness" / f"{kind}.py"
    p.parent.mkdir(parents=True, exist_ok=True)
    body = TEST_HARNESS if kind == "test" else RUN_HARNESS
    if not p.is_file() or p.read_text(encoding="utf-8") != body:
        p.write_text(body, encoding="utf-8")
    return p


def _job(folder: Path, argv: List[str], label: str, timeout: float) -> Dict[str, Any]:
    """One plugin process as an agent job: Low integrity when the machine can, sampled for connections, waited for."""
    low = bool(_PORTS["low_ok"]())
    tmp = folder / ".openfist-tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    if low:
        _PORTS["label"](str(folder), "low")
    quoted = " ".join("'" + a.replace("'", "''") + "'" for a in argv[1:])
    script = f"& '{argv[0]}' {quoted}; exit $LASTEXITCODE" if os.name == "nt" else " ".join("'" + a.replace("'", "'\\''") + "'" for a in argv)
    rec = _PORTS["start"]({"script": script, "language": "powershell" if os.name == "nt" else "bash", "cwd": str(folder), "label": label,
                           "os_roots": low, "os_roots_env": {"TEMP": str(tmp), "TMP": str(tmp)}})
    jid = str(rec.get("job") or rec.get("id") or "")
    if not jid:
        raise ToolError(500, "the plugin's job did not start: " + json.dumps(rec)[:300])
    deadline = time.time() + timeout
    got: Dict[str, Any] = {}
    while time.time() < deadline:
        got = _PORTS["get"](jid) or {}
        if got and not got.get("running"):
            break
        _PORTS["sleep"](1.0)
    else:
        got = dict(got, timed_out=True)
    text = ""
    try:
        text = Path(str(rec.get("log"))).read_text(encoding="utf-8", errors="replace") if rec.get("log") else _PORTS["log"](jid)
    except OSError:
        text = ""
    return {"job": jid, "record": got, "log": text, "connections": _PORTS["connections"](jid), "low": low}


# ------------------------------------------------------------------------------------------------ the tools
class ForgeWriteArgs(tool_specs.ToolArgs):
    name: str
    manifest: Dict[str, Any]
    files: Dict[str, str]


class ForgeNameArgs(tool_specs.ToolArgs):
    name: str


class ForgeRunArgs(tool_specs.ToolArgs):
    name: str
    tool: str
    args: Dict[str, Any] = Field(default_factory=dict)
    output: str = Field("", description="a folder to copy what the tool made into (through the file plane)")
    replace: List[str] = Field(default_factory=list, description="files the caller's own earlier runs copied there, which "
                               "this run may replace (11fk.1); any other file there is never overwritten")


@tool_specs.register("forge_write", ForgeWriteArgs, "Write a plugin (manifest + code + tests) under plugins/<name>; it stays disabled "
                     "until forge_test is green and forge_enable pins it.", group="forge")
def forge_write(a: ForgeWriteArgs) -> Dict[str, Any]:
    m = check_manifest(a.name, dict(a.manifest, name=a.name))
    files = check_files(a.files, m)
    with _LOCK:
        folder = _folder(a.name)
        if folder.exists():
            old = _root() / ".old" / f"{a.name}-{time.strftime('%Y%m%d-%H%M%S')}"
            old.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(old))            # never deleted: the previous version is kept
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps(m, indent=1), encoding="utf-8")
        for rel, body in files.items():
            p = folder / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        digest = plugin_hash(folder)
        st = _state()
        st[a.name] = {"hash": digest, "enabled": False, "pinned": "", "written": time.time(), "test": None, "runs": 0,
                      "manifest": m}
        _save(st)
    return {"ok": True, "name": a.name, "hash": digest[:12], "state": "untested", "folder": str(folder), "manifest": m}


@tool_specs.register("forge_test", ForgeNameArgs, "Run a plugin's tests under its own limits (Low integrity: it writes only in its "
                     "folder; a connection outside its manifest's hosts fails it).", group="forge")
def forge_test(a: ForgeNameArgs) -> Dict[str, Any]:
    folder = _folder(a.name)
    st = _state()
    if a.name not in st or not folder.is_dir():
        raise ToolError(404, f"no plugin {a.name}: forge_write it first")
    m = st[a.name]["manifest"]
    digest = plugin_hash(folder)
    ran = _job(folder, [_PORTS["python"], "-I", "-B", str(_harness("test")), str(folder)], f"tool forge: test {a.name}", float(m["timeout_seconds"]) + 60)
    rec, out = ran["record"], parse_test_output(ran["log"])
    outside = outside_hosts(ran["connections"], m.get("hosts") or [], _resolve)
    reasons = []
    if rec.get("timed_out"):
        reasons.append(f"the tests did not finish in {m['timeout_seconds'] + 60} s")
    elif int(rec.get("exit_code") if rec.get("exit_code") is not None else 1) != 0 or out.get("failed"):
        reasons.append(f"{out.get('failed', 0)} of {out.get('passed', 0) + out.get('failed', 0)} test(s) failed" if out.get("results") else
                       f"no tests ran: {m.get('tests', 'test_tool.py')} needs test_* functions (or unittest.TestCase classes)")
    if not out.get("results") and not reasons:
        reasons.append("there are no tests (test_* functions or unittest.TestCase classes)")
    if outside:
        reasons.append("it connected outside its manifest's hosts: " + ", ".join(outside[:5]))
    ok = not reasons
    test = {"ok": ok, "hash": digest, "at": time.time(), "job": ran["job"], "passed": out.get("passed", 0), "failed": out.get("failed", 0),
            "reasons": reasons, "low_integrity": ran["low"], "connections": ran["connections"][:20]}
    with _LOCK:
        st = _state()
        st[a.name]["test"] = test
        st[a.name]["hash"] = digest
        if not ok:
            st[a.name]["enabled"] = False
        _save(st)
    failures = [r for r in out.get("results", []) if not r.get("ok")][:3]
    return {"ok": True, "name": a.name, "green": ok, "passed": test["passed"], "failed": test["failed"], "reasons": reasons, "failures": failures,
            "hash": digest[:12], "job": ran["job"], "limits": "enforced (Low integrity)" if ran["low"] else
            "writes NOT enforced on this machine (no Low integrity); tests, pin and connection check hold",
            "log_tail": "\n".join(str(ran["log"]).splitlines()[-15:])[-2000:] if not ok else ""}


@tool_specs.register("forge_enable", ForgeNameArgs, "Enable a plugin whose tests are green, pinned to the hash that was tested.", group="forge")
def forge_enable(a: ForgeNameArgs) -> Dict[str, Any]:
    folder = _folder(a.name)
    with _LOCK:
        st = _state()
        rec = st.get(a.name)
        if not rec:
            raise ToolError(404, f"no plugin {a.name}")
        test = rec.get("test") or {}
        now = plugin_hash(folder)
        if not test.get("ok"):
            raise ToolError(409, f"{a.name} is not green: forge_test it (and fix it) first")
        if test.get("hash") != now:
            raise ToolError(409, f"{a.name} changed since its tests ran: forge_test it again")
        rec.update(enabled=True, pinned=now, enabled_at=time.time())
        _save(st)
    return {"ok": True, "name": a.name, "enabled": True, "pinned": now[:12]}


@tool_specs.register("forge_disable", ForgeNameArgs, "Disable a plugin (its files stay).", group="forge")
def forge_disable(a: ForgeNameArgs) -> Dict[str, Any]:
    with _LOCK:
        st = _state()
        if a.name not in st:
            raise ToolError(404, f"no plugin {a.name}")
        st[a.name]["enabled"] = False
        _save(st)
    return {"ok": True, "name": a.name, "enabled": False}


def _status(name: str, rec: Dict[str, Any]) -> Dict[str, Any]:
    folder = _folder(name)
    now = plugin_hash(folder) if folder.is_dir() else ""
    test = rec.get("test") or {}
    if rec.get("enabled") and rec.get("pinned") == now:
        state = "enabled"
    elif rec.get("enabled"):
        state = "changed since tested"
    elif test.get("ok") and test.get("hash") == now:
        state = "green, not enabled"
    elif test:
        state = "red" if not test.get("ok") else "changed since tested"
    else:
        state = "untested"
    m = rec.get("manifest") or {}
    return {"name": name, "state": state, "description": m.get("description", ""), "tools": [t["name"] for t in m.get("tools", [])],
            "hosts": m.get("hosts", []), "hash": now[:12], "pinned": str(rec.get("pinned") or "")[:12], "runs": int(rec.get("runs") or 0),
            "tests": {"passed": test.get("passed", 0), "failed": test.get("failed", 0)} if test else None}


@tool_specs.register("forge_list", tool_specs.ToolArgs, "The forged plugins: state (untested, red, green, enabled, changed since "
                     "tested), tools, hosts, pinned hash, runs.", group="forge", read_only=True)
def forge_list(_a: Any) -> Dict[str, Any]:
    st = _state()
    return {"ok": True, "plugins": [_status(n, r) for n, r in sorted(st.items())]}


@tool_specs.register("forge_run", ForgeRunArgs, "Use an enabled plugin's tool (refused when its files changed since the pinned test).",
                     group="forge")
def forge_run(a: ForgeRunArgs) -> Dict[str, Any]:
    folder = _folder(a.name)
    st = _state()
    rec = st.get(a.name)
    if not rec or not folder.is_dir():
        raise ToolError(404, f"no plugin {a.name}")
    if not rec.get("enabled"):
        raise ToolError(409, f"{a.name} is not enabled (its tests must be green, then forge_enable)")
    now = plugin_hash(folder)
    if now != rec.get("pinned"):
        with _LOCK:
            st = _state()
            st[a.name]["enabled"] = False
            _save(st)
        raise ToolError(409, f"{a.name}'s files changed since it was tested and pinned ({str(rec.get('pinned'))[:12]} -> {now[:12]}): "
                             "disabled until forge_test is green again")
    m = rec["manifest"]
    if a.tool not in [t["name"] for t in m.get("tools", [])]:
        raise ToolError(400, f"{a.name} has no tool {a.tool!r}; it has: " + ", ".join(t["name"] for t in m.get("tools", [])))
    run_dir = folder / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    out = run_dir / "out"
    out.mkdir(parents=True, exist_ok=True)
    (run_dir / "args.json").write_text(json.dumps(a.args), encoding="utf-8")
    ran = _job(folder, [_PORTS["python"], "-I", "-B", str(_harness("run")), str(folder), a.tool, str(run_dir / "args.json"), str(out)],
               f"tool forge: {a.name}.{a.tool}", float(m["timeout_seconds"]))
    try:
        result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = {"ok": False, "error": "the plugin wrote no result" + (" (it timed out)" if ran["record"].get("timed_out") else "") +
                  ("\n" + "\n".join(str(ran["log"]).splitlines()[-10:]) if ran["log"] else "")}
    outside = outside_hosts(ran["connections"], m.get("hosts") or [], _resolve)
    made = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    copied: List[str] = []
    if result.get("ok") and a.output and made and not outside:
        copied = _PORTS["copy_out"](out, a.output, a.replace)
    with _LOCK:
        st = _state()
        st[a.name]["runs"] = int(st[a.name].get("runs") or 0) + 1
        st[a.name]["last_run"] = {"at": time.time(), "tool": a.tool, "ok": bool(result.get("ok")), "job": ran["job"]}
        if outside:
            st[a.name]["enabled"] = False
        _save(st)
    answer = {"ok": bool(result.get("ok")) and not outside, "name": a.name, "tool": a.tool, "result": result.get("result"),
              "error": result.get("error", ""), "made": made, "out": str(out), "copied": copied, "job": ran["job"],
              "limits": "enforced (Low integrity)" if ran["low"] else "writes NOT enforced on this machine (no Low integrity)"}
    if outside:
        answer["error"] = ("it connected outside its manifest's hosts (" + ", ".join(outside[:5]) + "): disabled until tested again; "
                           "nothing it made was copied")
    return answer
