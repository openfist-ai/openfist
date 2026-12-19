"""openfist_client.py -- a client for the host agent that signs every request (wishlist W2.6: S1). Stdlib only.

    from openfist_client import Client
    c = Client("http://192.168.1.10:8091", key)          # the master key, or a scoped key from key_create
    job = c.call("job_start", script="dotnet build", language="powershell", holds=["repo:E:/source/Game"])["result"]["job"]
    c.call("job_wait", id=job, timeout=110)

or from a shell:  python openfist_client.py --url http://<pc>:8091 call job_list '{"running_only": true}'
                  python openfist_client.py --url http://<pc>:8092 check [--keys] [--scratch <folder on the PC>]
(the key comes from --key or OPENFIST_KEY). `check` drives a running agent end to end -- jobs, exit codes, kill, holds,
the file plane, MCP, signing, and with --keys a scoped key's whole life -- touching only what it makes (a few
"openfist check" jobs and one file in <install root>/evaluation/agent-check/, deleted again). Exit 0 = all passed. The key itself never crosses the network: each request carries an HMAC
over its method, path, body, a timestamp and a nonce (signing.py).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import signing  # noqa: E402


class AgentError(Exception):
    def __init__(self, status: int, body: Any) -> None:
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body


class Client:
    def __init__(self, url: str, key: str, timeout: float = 130.0, sign: bool = True) -> None:
        self.url, self.key, self.timeout, self.sign = url.rstrip("/"), key, timeout, sign

    def request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else b""
        headers = {"Content-Type": "application/json"}
        if self.sign:
            headers.update(signing.sign_with_key(self.key, method, path, data))
        else:
            headers["X-Openfist-Api-Key"] = self.key
        if os.getenv("OPENFIST_QUEUE_RUN"):           # QK1: inside a queue run, the agent lets job_kill end only its jobs
            headers["X-Openfist-Via"] = "queue"
        req = urllib.request.Request(self.url + path, data=data if body is not None else None, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raw = e.read() or b"{}"
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = raw.decode("utf-8", "replace")
            raise AgentError(e.code, parsed) from None

    def call(self, tool: str, **args: Any) -> Any:
        return self.request("POST", "/control", {"tool": tool, "args": args})

    def call_args(self, tool: str, args: Dict[str, Any]) -> Any:
        return self.request("POST", "/control", {"tool": tool, "args": args})

    def tools(self) -> Any:
        return self.request("GET", "/tools")


# --------------------------------------------------------------------------- check: a running agent, end to end
CHECK_LABEL = "openfist check"


def check_label(nonce: str, what: str) -> str:
    """The check's job label. QK1: inside a queue run the agent lets job_kill end only "OpenFist queue" jobs, so the
    check's own jobs carry that prefix there (its "kill me" step ends its own job, not another session's)."""
    label = f"{CHECK_LABEL} {nonce}: {what}"
    return f"OpenFist queue: {label}" if os.getenv("OPENFIST_QUEUE_RUN") else label
NEEDS = {
    "jobs": {"job_start", "job_wait", "job_kill"},
    "holds": {"holds_status", "owner_presence"},
    "files": {"file_put", "file_get", "patch_apply", "grep", "tree"},
    "keys": {"key_create", "key_list", "key_revoke"},
    "changesets": {"file_put", "file_get", "patch_apply", "changeset_apply", "changeset_rollback"},
    "services": {"service_start", "service_status", "service_stop"},
    "looks": {"look_start", "look_wait", "service_list"},
    "shells": {"shell_open", "shell_send", "shell_close"},
}


class Check:
    """Each step returns a one-line detail or raises; the result is (name, "ok" | "FAIL" | "skip", detail)."""

    def __init__(self, client: Client, say: Callable[[str], None] = print) -> None:
        self.c, self.say = client, say
        self.results: List[Tuple[str, str, str]] = []
        self.tools: set = set()
        self.cwd = ""
        self.nonce = os.urandom(4).hex()

    def step(self, name: str, fn: Callable[[], str], needs: Optional[set] = None) -> bool:
        missing = sorted((needs or set()) - self.tools) if needs else []
        if missing:
            row = (name, "skip", "this key may not call " + ", ".join(missing))
        else:
            try:
                row = (name, "ok", str(fn() or ""))
            except AgentError as exc:
                row = (name, "FAIL", f"HTTP {exc.status}: {json.dumps(exc.body)[:300]}")
            except Exception as exc:  # noqa: BLE001 - a check reports, it does not crash
                row = (name, "FAIL", f"{type(exc).__name__}: {exc}"[:400])
        self.results.append(row)
        self.say(f"{row[1]:<4}  {row[0]:<22} {row[2]}")
        return row[1] == "ok"

    def r(self, tool: str, **args: Any) -> Dict[str, Any]:
        return self.c.call(tool, **args)["result"]

    def job(self, script: str, what: str, **kw: Any) -> str:
        out = self.r("job_start", script=script, language="python", label=check_label(self.nonce, what), **kw)
        if out.get("queued"):
            raise AssertionError(f"queued behind {out.get('waiting_for')}")
        return out["job"]

    def done(self, job: str, timeout: float = 60) -> Dict[str, Any]:
        w = self.r("job_wait", id=job, timeout=timeout)
        if w.get("reason") != "exit":
            raise AssertionError(f"job {job} still running after {timeout:.0f} s")
        return w

    def failed(self) -> List[Tuple[str, str, str]]:
        return [x for x in self.results if x[1] == "FAIL"]


def _expect(cond: bool, why: str) -> None:
    if not cond:
        raise AssertionError(why)


def _refused(fn: Callable[[], Any], statuses: Tuple[int, ...]) -> int:
    try:
        fn()
    except AgentError as exc:
        _expect(exc.status in statuses, f"refused with {exc.status}, expected one of {statuses}")
        return exc.status
    raise AssertionError(f"accepted; expected a refusal ({statuses})")


def game_check_line(health: Dict[str, Any]) -> str:
    """PLAN 10bd GW2: the game check as the agent hears it (the service's GPU courtesy beats); stale fails the check."""
    g = health.get("game_check") if isinstance(health.get("game_check"), dict) else None
    if g is None:
        return "this agent does not report it (older than PLAN 10bd GW2)"
    state = str(g.get("state") or "none")
    _expect(state != "stale", f"stale: the service's game check has not been heard for {g.get('beat_s')} s (window {g.get('window_s')} s); "
                              f"the backstop is {g.get('backstop')}")
    if state == "none":
        return "no stack has sent a game check here"
    return f"{state}: heard {g.get('beat_s')} s ago, courtesy {g.get('courtesy')}, backstop {g.get('backstop')}"


def run_check(client: Client, *, keys: bool = False, scratch: str = "", say: Callable[[str], None] = print) -> Check:
    ck = Check(client, say)

    def health() -> str:
        h = client.request("GET", "/health")
        _expect(h.get("status") == "ok", f"status {h.get('status')!r}")
        boot = h.get("agent_boot") or {}
        return f"version {h.get('version')}, boot {boot.get('id')} since {boot.get('started')}"
    ck.step("health", health)

    def game_check() -> str:                                   # PLAN 10bd GW2: the full report (the master key's)
        try:
            return game_check_line(client.request("GET", "/health/detail"))
        except AgentError as exc:
            if exc.status in (401, 403):
                return "not read: the agent's full report needs the master key"
            raise
    ck.step("game check", game_check)

    def tools() -> str:
        listed = client.tools()["tools"]
        names = {t["name"] for t in listed}
        ck.tools = names
        legacy = sum(1 for t in listed if t.get("legacy"))
        return f"{len(names) - legacy} typed tools" + (f", {legacy} older tools listed from their handlers (F14)" if legacy else "")
    ck.step("tools", tools)

    def job_runs() -> str:
        w = ck.done(ck.job("import os\nprint('openfist-check ran in ' + os.getcwd())", "runs"))
        _expect(w.get("exit_code") == 0, f"exit code {w.get('exit_code')}")
        line = next((x for x in w.get("text", "").splitlines() if "openfist-check ran in " in x), "")
        _expect(bool(line), "the job's output never reached its log")
        ck.cwd = line.split("openfist-check ran in ", 1)[1].strip()
        return f"exit 0 in {ck.cwd}"
    ck.step("job runs", job_runs, NEEDS["jobs"])

    def exit_code() -> str:
        w = ck.done(ck.job("import sys\nsys.exit(3)", "exit code"))
        _expect(w.get("exit_code") == 3, f"exit code {w.get('exit_code')}, expected 3")
        return "exit 3 kept"
    ck.step("job exit code", exit_code, NEEDS["jobs"])

    def kill() -> str:
        job = ck.job("import time\nprint('openfist-check sleeping', flush=True)\ntime.sleep(300)", "kill me")
        w = ck.r("job_wait", id=job, until="openfist-check sleeping", timeout=30)
        _expect(w.get("reason") in ("match", "exit"), f"never started ({w.get('reason')})")
        k = ck.r("job_kill", id=job)
        _expect(bool(k.get("ok")) and not k.get("running"), f"still running after job_kill: {k}")
        return f"ended {k.get('processes_ended')} process(es) by {k.get('how')}"
    ck.step("job kill", kill, NEEDS["jobs"])

    def holds() -> str:
        hs = ck.r("holds_status")
        op = ck.r("owner_presence")
        return f"queue {len(hs.get('queue') or [])}, owner {op.get('level')}"
    ck.step("holds + presence", holds, NEEDS["holds"])

    def files() -> str:
        base = scratch or ck.cwd
        _expect(bool(base), "no folder to work in (the job step failed; pass --scratch)")
        sep = "\\" if "\\" in base or (len(base) > 1 and base[1] == ":") else "/"
        folder = sep.join([base.rstrip("\\/")] + ([] if scratch else ["evaluation", "agent-check"]))
        path = folder + sep + f"check-{ck.nonce}.txt"
        text = f"openfist check {ck.nonce}\n"
        put = ck.r("file_put", path=path, data=text, encoding="text", expect_sha="absent")
        got = ck.r("file_get", path=path, encoding="text")
        _expect(got.get("text") == text and got.get("sha256") == put.get("sha256"), "file_get did not return what file_put wrote")
        _refused(lambda: ck.c.call("file_put", path=path, data="x", encoding="text", expect_sha="0" * 64), (409,))
        dry = ck.r("patch_apply", changes=[{"path": path, "base_sha": put["sha256"], "edits": [{"old": "check", "new": "checked"}]}], dry_run=True)
        _expect(ck.r("file_get", path=path, encoding="text").get("text") == text, "a dry run changed the file")
        _expect(bool(dry.get("ok")), f"dry run: {dry}")
        ck.r("patch_apply", changes=[{"path": path, "base_sha": put["sha256"], "edits": [{"old": "check", "new": "checked"}]}])
        now = ck.r("file_get", path=path, encoding="text")
        _expect(now.get("text") == f"openfist checked {ck.nonce}\n", f"after the patch: {now.get('text')!r}")
        g = ck.r("grep", pattern=ck.nonce, path=folder, fixed=True, gitignore=False)   # evaluation/ is gitignored
        _expect(len(g.get("matches") or []) == 1, f"grep found {len(g.get('matches') or [])}")
        t = ck.r("tree", path=folder, depth=1, gitignore=False)
        _expect(f"check-{ck.nonce}.txt" in json.dumps(t), "tree does not show the file")
        ck.r("patch_apply", changes=[{"path": path, "base_sha": now["sha256"], "delete": True}])
        _refused(lambda: ck.c.call("file_get", path=path), (404,))
        return f"put, get, stale put 409, dry run, patch, grep, tree, delete in {folder}"
    ck.step("file plane", files, NEEDS["files"])

    def changeset() -> str:
        base = scratch or ck.cwd
        _expect(bool(base), "no folder to work in (the job step failed; pass --scratch)")
        sep = "\\" if "\\" in base or (len(base) > 1 and base[1] == ":") else "/"
        path = sep.join([base.rstrip("\\/")] + ([] if scratch else ["evaluation", "agent-check"]) + [f"cs-{ck.nonce}.txt"])
        put = ck.r("file_put", path=path, data="before\n", encoding="text", expect_sha="absent")
        cs = ck.r("changeset_apply", changes=[{"path": path, "base_sha": put["sha256"], "edits": [{"old": "before", "new": "after"}]}],
                  label=f"{CHECK_LABEL} {ck.nonce}")
        _expect(ck.r("file_get", path=path, encoding="text").get("text") == "after\n", "the changeset did not apply")
        back = ck.r("changeset_rollback", id=cs["id"])
        now = ck.r("file_get", path=path, encoding="text")
        _expect(now.get("text") == "before\n" and now.get("sha256") == put["sha256"], "the rollback did not restore the bytes")
        ck.r("patch_apply", changes=[{"path": path, "base_sha": now["sha256"], "delete": True}])
        return f"applied {cs['id']}, rolled back {back.get('restored')} file(s) to the original sha"
    ck.step("changeset", changeset, NEEDS["changesets"])

    def service() -> str:
        name = f"openfist-check-{ck.nonce}"
        up = ck.r("service_start", name=name, language="python", lease_minutes=2, ready_timeout=60,
                  script="import time\nprint('openfist-check ready', flush=True)\ntime.sleep(120)",
                  ready={"log": "openfist-check ready"})
        _expect(up.get("ready") is True, f"not ready: {up}")
        st = ck.r("service_status", name=name)
        _expect(st.get("running") and st.get("ready"), f"status: {st}")
        down = ck.r("service_stop", name=name)
        _expect(bool(down.get("ok")) and not ck.r("service_status", name=name).get("running"), "still running after service_stop")
        return f"ready by its log in {up.get('ready_after_seconds')} s, stopped ({down.get('processes_ended')} process(es))"
    ck.step("service", service, NEEDS["services"])

    def look() -> str:
        started = ck.r("look_start", label=f"{CHECK_LABEL} {ck.nonce}",
                       services=[{"name": "srv", "language": "python", "ready": {"log": "CHECK_SERVER_READY"},
                                  "script": "import time\nprint('CHECK_SERVER_READY', flush=True)\ntime.sleep(120)"}],
                       run={"language": "python", "wait_for": "CHECK_DONE", "timeout": 60,
                            "script": "print('CHECK_PROBE ok=1', flush=True)\nprint('CHECK_DONE', flush=True)"},
                       collect={"log": "^CHECK_PROBE"})
        d: Dict[str, Any] = {}
        for _ in range(4):
            d = ck.r("look_wait", id=started["id"], timeout=30)
            if d.get("done"):
                break
        _expect(bool(d.get("done")) and d.get("ok") is True, f"look: {json.dumps(d)[:300]}")
        _expect([x.get("line") for x in d.get("lines", [])] == ["CHECK_PROBE ok=1"], f"lines: {d.get('lines')}")
        left = [x for x in ck.r("service_list").get("services", []) if str(x.get("name", "")).startswith("look-")]
        _expect(not left, f"the look left services running: {left}")
        return f"{started['id']}: server ready, probe line collected, everything stopped in {d.get('seconds')} s"
    ck.step("look", look, NEEDS["looks"])

    def shell() -> str:
        sh = ck.r("shell_open", shell="python")
        try:
            ck.r("shell_send", id=sh["id"], text="n = 6 * 7")
            out = ck.r("shell_send", id=sh["id"], text="print('CHECK_SHELL', n)", wait_for=r"CHECK_SHELL \d+")
            _expect("CHECK_SHELL 42" in out.get("text", ""), f"the REPL lost its state: {out.get('text', '')[-200:]}")
        finally:
            ck.r("shell_close", id=sh["id"])
        return f"{sh['id']}: a python REPL kept a variable between calls, then closed"
    ck.step("shell", shell, NEEDS["shells"])

    def mcp() -> str:
        def rpc(method: str, params: Optional[Dict[str, Any]] = None, n: List[int] = [0]) -> Dict[str, Any]:  # noqa: B006
            n[0] += 1
            out = client.request("POST", "/mcp", {"jsonrpc": "2.0", "id": n[0], "method": method, "params": params or {}})
            _expect("result" in out, f"{method}: {out.get('error')}")
            return out["result"]
        init = rpc("initialize", {"protocolVersion": "2026-07-28", "capabilities": {}, "clientInfo": {"name": "openfist-check", "version": "1"}})
        listed = {t["name"] for t in rpc("tools/list")["tools"]}
        _expect(listed == ck.tools, f"MCP lists {len(listed)} tools, /tools {len(ck.tools)}: {sorted(listed ^ ck.tools)[:6]}")
        if "holds_status" in listed:
            call = rpc("tools/call", {"name": "holds_status", "arguments": {}})
            _expect(not call.get("isError"), f"tools/call: {call}")
        return f"protocol {init.get('protocolVersion')}, {len(listed)} tools, the same as /tools"
    ck.step("mcp", mcp)

    if client.sign:
        def bad_signature() -> str:
            wrong = Client(client.url, client.key + "-wrong", timeout=30)
            return f"a wrong key's signature is refused ({_refused(lambda: wrong.call('holds_status'), (401, 403))})"
        ck.step("signing", bad_signature)

    if keys:
        def key_life() -> str:
            made = ck.r("key_create", name=f"{CHECK_LABEL} {ck.nonce}", tools=["holds_status"], days=0.01, rate_per_minute=60)
            kid, scoped = made["record"]["id"], Client(client.url, made["key"], timeout=30)
            try:
                _expect(bool(scoped.call("holds_status")["result"].get("ok", True)), "the scoped key could not call its own tool")
                _refused(lambda: scoped.call("job_list"), (403,))
                _expect(kid in [k.get("id") for k in ck.r("key_list").get("keys", [])], "key_list does not show it")
            finally:
                ck.r("key_revoke", id=kid)
            _refused(lambda: scoped.call("holds_status"), (401, 403))
            return f"made {kid}, used it, refused outside its tools, revoked, refused after"
        ck.step("scoped key", key_life, NEEDS["keys"])
    return ck


# --------------------------------------------------------------------------- 11fq CC4: Claude Code's two calls into OpenFist
CLAUDE_CRED_PREFIX = "openfist-claude-code:"     # equal to claude_context.CRED_PREFIX (tests/test_claude_context.py)
HOOK_FIELDS = ("session_id", "cwd", "transcript_path", "prompt", "source", "trigger", "custom_instructions", "compact_summary",
               "last_assistant_message", "reason", "hook_event_name", "model", "permission_mode")


def claude_target(root: str) -> str:
    import hashlib
    import host_paths  # noqa: WPS433 - one resolver for every caller's path (10aw LR4)
    return CLAUDE_CRED_PREFIX + hashlib.sha1(str(host_paths.safe_resolve(Path(root), root)).lower().encode("utf-8")).hexdigest()[:16]


def claude_key(start: str, read: Optional[Callable[[str], Optional[str]]] = None) -> Tuple[str, str]:
    """(key, repo) for the connected repo that holds `start` (walking up), from the OS credential store -- the key is
    never in a config file; `connect claude code` put it there."""
    if read is None:
        try:
            import cloud_keys  # noqa: WPS433 - the agent's own credential-store reader
            read = cloud_keys.read_at
        except Exception:  # noqa: BLE001
            return "", ""
    import host_paths  # noqa: WPS433
    try:
        p = host_paths.safe_resolve(Path(start or "."), start)
    except host_paths.BadPath:
        return "", ""
    for d in [p] + list(p.parents):
        try:
            k = read(claude_target(str(d)))
        except Exception:  # noqa: BLE001
            k = None
        if k:
            return k, str(d)
    return "", ""


def claude_headers(repo: str, say: Callable[[str], None] = print, read: Optional[Callable[[str], Optional[str]]] = None) -> int:
    """Claude Code's `headersHelper` for the openfist MCP server: the repo's key as a header, or {} (exit 0 either way)."""
    key, _ = claude_key(repo, read)
    say(json.dumps({"X-Openfist-Api-Key": key} if key else {}))
    return 0


def claude_hook(url: str, stdin_text: str, say: Callable[[str], None] = print, read: Optional[Callable[[str], Optional[str]]] = None,
                client: Optional[Callable[[str, str], "Client"]] = None) -> int:
    """Claude Code's SessionStart command hook (at launch its MCP servers do not exist yet). Prints the hook's output, or
    nothing; always exit 0 -- OpenFist down, slow or unconnected must never get in his way."""
    try:
        payload = json.loads(stdin_text or "{}")
        key, _ = claude_key(str(payload.get("cwd") or os.getcwd()), read)
        if not key:
            return 0
        args: Dict[str, Any] = {k: (v if isinstance(v, str) else "") for k, v in payload.items() if k in HOOK_FIELDS}
        args["event"] = str(payload.get("hook_event_name") or "SessionStart")
        c = (client or (lambda u, k: Client(u, k, timeout=float(os.getenv("OPENFIST_CLAUDE_HOOK_SECONDS", "") or 8))))(url, key)
        text = str(((c.call("claude_context_hook", **args) or {}).get("result") or {}).get("text") or "")
        if text:
            say(text)
    except Exception:  # noqa: BLE001
        pass
    return 0


def main(argv: Optional[list] = None) -> int:
    p = argparse.ArgumentParser(description="Call the OpenFist host agent with signed requests")
    p.add_argument("--url", default=os.getenv("OPENFIST_AGENT_URL", "http://127.0.0.1:8091"))
    p.add_argument("--key", default=os.getenv("OPENFIST_KEY", ""))
    p.add_argument("--plain", action="store_true", help="send the key itself instead of signing (older agents)")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("call")
    c.add_argument("tool")
    c.add_argument("args", nargs="?", default="{}")
    sub.add_parser("tools")
    k = sub.add_parser("check", help="drive a running agent end to end; exit 0 when every step passes")
    k.add_argument("--keys", action="store_true", help="also make, use and revoke a scoped key (master key only)")
    k.add_argument("--scratch", default="", help="a folder on the agent's machine for the file steps (default <install root>/evaluation/agent-check)")
    h = sub.add_parser("claude-headers", help="11fq: Claude Code's headersHelper -- the repo's key from the credential store")
    h.add_argument("--repo", default=".")
    sub.add_parser("claude-hook", help="11fq: Claude Code's SessionStart hook -- reads the hook's JSON on stdin")
    a = p.parse_args(argv)
    if a.cmd == "claude-headers":
        return claude_headers(a.repo)
    if a.cmd == "claude-hook":
        return claude_hook(a.url, sys.stdin.buffer.read().decode("utf-8", "replace"))
    if not a.key:
        p.error("no key: pass --key or set OPENFIST_KEY")
    client = Client(a.url, a.key, sign=not a.plain)
    if a.cmd == "check":
        ck = run_check(client, keys=a.keys, scratch=a.scratch)
        bad = ck.failed()
        print(f"{len(ck.results) - len(bad)} of {len(ck.results)} steps passed" + (f"; failed: {', '.join(x[0] for x in bad)}" if bad else ""))
        return 1 if bad else 0
    try:
        out = client.call(a.tool, **json.loads(a.args)) if a.cmd == "call" else client.tools()
    except AgentError as exc:
        print(json.dumps({"status": exc.status, "body": exc.body}, indent=1))
        return 1
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
