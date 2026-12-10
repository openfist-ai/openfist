"""The host agent, live: a real agent process on a free loopback port, driven over HTTP (W2.0, REQUIREMENTS 11ee).

Unit tests prove the pieces; this proves the process. A real `host_control_main.py` starts with a temporary install
root, a test key, its own jobs folder, the LAN beacon and the address note off, and loopback only -- so it touches
nothing of production's and nobody on the network can see it. Every wishlist step adds its "done means" here once the
piece is mature (Alex, 2026-11-28: "Once mature enough, integration tests must be written and used").

Runs wherever FastAPI and uvicorn import: on desk-pc in the pre-push suite, on Linux in a dev shell.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="the live harness needs the agent's own dependencies")
pytest.importorskip("uvicorn", reason="the live harness needs the agent's own dependencies")

REPO = Path(__file__).resolve().parents[2]
AGENT_DIR = REPO / "host-control-agent"
sys.path.insert(0, str(AGENT_DIR))
import host_jobs  # noqa: E402
import proc_tree  # noqa: E402

TEST_KEY = "integration-test-key-" + os.urandom(6).hex()
IS_WINDOWS = os.name == "nt"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _open_to_the_signed_in_user(folder: Path) -> None:
    """Python 3.12.4 and later make mkdir(mode=0o700) private on Windows (SYSTEM, Administrators and the owner only), and
    pytest makes its temp folders that way; a scoped key's job runs as the standard user, none of the three, so it could
    not enter its own root or read its own script. Found 2026-12-10 when the suite moved to OpenFist's own Python 3.13
    (PLAN 10bc PU1b); 3.9 ignored the mode. Folders made under this one inherit the grant."""
    if not IS_WINDOWS:
        return
    who = (os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", "")).lstrip("\\")
    done = subprocess.run(["icacls", str(folder), "/grant", who + ":(OI)(CI)F", "/Q"], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, creationflags=0x08000000)
    assert done.returncode == 0, done.stdout.decode("utf-8", "replace")


class Agent:
    def __init__(self, url: str, root: Path, log: Path, proc: subprocess.Popen) -> None:
        self.url, self.root, self.log, self.proc = url, root, log, proc

    def request(self, method: str, path: str, body=None, headers=None, key: str = TEST_KEY, timeout: float = 60):
        h = {"Content-Type": "application/json"}
        if key:
            h["X-Openfist-Api-Key"] = key
        h.update(headers or {})
        data = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.url + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}"), {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as e:
            raw = e.read() or b"{}"
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = {"raw": raw.decode("utf-8", "replace")}
            return e.code, parsed, {k.lower(): v for k, v in e.headers.items()}

    def call(self, tool: str, args=None, **kw):
        return self.request("POST", "/control", {"tool": tool, "args": args or {}}, **kw)


@pytest.fixture(scope="module")
def agent(tmp_path_factory):
    root = tmp_path_factory.mktemp("agent-root")
    _open_to_the_signed_in_user(root)
    (root / "host-files").mkdir()
    bin_dir = root / "bin"
    bin_dir.mkdir()
    if not shutil.which("python"):                     # scripts say "python"; give them this interpreter under that name
        (bin_dir / "python").symlink_to(sys.executable)
    port = _free_port()
    env = dict(os.environ)
    env.update({
        "OPENFIST_REPO_ROOT": str(root), "OPENFIST_HOST_FILE_ROOT": str(root / "host-files"),
        "OPENFIST_HOST_CONTROL_API_KEY": TEST_KEY, "OPENFIST_HOST_CONTROL_HOST": "127.0.0.1",
        "OPENFIST_HOST_CONTROL_PORT": str(port), "OPENFIST_HOST_CONTROL_TRUST_PROFILE": "admin_destructive",
        "OPENFIST_FLEET_ADVERTISE": "off", "OPENFIST_HOST_ADDRESS_NOTE": "off",
        "OPENFIST_HOST_ALLOWED_PATHS": str(root), "PYTHONIOENCODING": "utf-8",
        "OPENFIST_TRASH_ROOT": str(root),                                   # W3.1: never a real drive's root
        "OPENFIST_SERVICE_CHECK_SECONDS": "1",                              # W3.2: leases checked every second
        "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
    })
    for k in ("OPENFIST_HOST_JOBS_DIR", "OPENFIST_HOST_SYNC_DIR", "OPENFIST_HOST_CONTROL_ALLOWED_TOOLS"):
        env.pop(k, None)
    log = root / "agent.log"
    flags = {"creationflags": 0x08000000} if IS_WINDOWS else {}      # CREATE_NO_WINDOW: never a console on his desktop
    with open(log, "wb") as fh:
        proc = subprocess.Popen([sys.executable, str(AGENT_DIR / "host_control_main.py"), "--host", "127.0.0.1", "--port", str(port)],
                                cwd=str(AGENT_DIR), env=env, stdout=fh, stderr=subprocess.STDOUT, **flags)
    a = Agent(f"http://127.0.0.1:{port}", root, log, proc)
    deadline = time.time() + 90
    while time.time() < deadline:
        if proc.poll() is not None:
            pytest.fail("the agent died at start:\n" + log.read_text(errors="replace")[-3000:])
        try:
            if a.request("GET", "/health", key="", timeout=3)[0] == 200:
                break
        except OSError:
            pass
        time.sleep(0.5)
    else:
        proc.kill()
        pytest.fail("the agent never answered:\n" + log.read_text(errors="replace")[-3000:])
    yield a
    proc_tree.kill_by_walk(proc.pid)
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def _job_record(agent: Agent, job_id: str, seconds: float = 60):
    deadline = time.time() + seconds
    while time.time() < deadline:
        st, body, _ = agent.call("jobs_list", {"limit": 10})
        assert st == 200, body
        for j in body["result"]["jobs"]:
            if j["id"] == job_id and not j["running"]:
                return j
        time.sleep(0.5)
    raise AssertionError(f"job {job_id} never ended")


# --------------------------------------------------------------------------- W1, end to end
def test_public_health_says_nothing_to_plan_with_and_the_key_opens_the_report(agent):
    st, pub, headers = agent.request("GET", "/health", key="")
    assert st == 200 and set(pub) <= {"service", "status", "version", "agent_boot", "api_key_required", "detail", "locked"}
    assert headers["x-openfist-agent-boot"] == pub["agent_boot"]["id"]
    st, full, _ = agent.request("GET", "/health")
    assert st == 200 and "allowed_tools" in full and full["agent_boot"]["id"] == pub["agent_boot"]["id"]


def test_the_front_door_refuses_a_wrong_key_a_foreign_host_a_text_body_and_another_sites_page(agent):
    assert agent.call("jobs_list", key="wrong")[0] == 401
    assert agent.call("jobs_list", headers={"Host": "evil.example"})[0] == 403
    assert agent.request("POST", "/control", b'{"tool":"jobs_list","args":{}}', headers={"Content-Type": "text/plain"})[0] == 415
    assert agent.call("jobs_list", headers={"Origin": "https://evil.example"})[0] == 403
    port = agent.url.rsplit(":", 1)[1]
    assert agent.call("jobs_list", headers={"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"})[0] == 200   # the second door
    assert "AUTH 401" in agent.log.read_text(errors="replace")


def test_a_sync_script_runs_from_a_file_and_keeps_the_end_of_its_output(agent):
    script = 'import os\nprint("quotes \\"and\\" \'more\'")\nfor i in range(3000):\n    print("row", i)\nprint("THE END")\n'
    st, body, _ = agent.call("run_script", {"script": script, "language": "python", "timeout": 60})
    r = body["result"]
    assert st == 200 and r["exit_code"] == 0, body
    assert r["stdout"].startswith('quotes "and" \'more\'') and r["stdout"].rstrip().endswith("THE END")
    assert r["stdout_elided"] > 0 and Path(r["stdout_path"]).exists()
    assert body["agent_boot"]["id"]


def test_a_timeout_ends_the_tree_and_returns_what_was_printed(agent):
    script = ("import subprocess, sys, time\n"
              "k = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
              "print('KID', k.pid, flush=True)\n"
              "time.sleep(300)\n")
    t0 = time.time()
    st, body, _ = agent.call("run_script", {"script": script, "language": "python", "timeout": 5})
    assert st == 504 and time.time() - t0 < 30
    detail = body["detail"]
    assert "KID" in detail and "ended" in detail
    kid = int(detail.split("KID", 1)[1].split()[0])
    deadline = time.time() + 10
    while time.time() < deadline and host_jobs.pid_state(kid)[0]:
        time.sleep(0.2)
    assert not host_jobs.pid_state(kid)[0], f"grandchild {kid} outlived the timeout"


def test_a_detached_job_reports_its_own_exit_code(agent):
    st, body, _ = agent.call("run_script", {"script": "print('working')\nraise SystemExit(6)\n", "language": "python", "detached": True,
                                            "label": "live harness job"})
    r = body["result"]
    assert st == 200 and r["exit_file"], body
    rec = _job_record(agent, r["job"])
    assert rec["exit_code"] == 6 and rec["exit_source"] == "exit_file" and rec["log_tail"] == ["working"]
    assert Path(agent.root).resolve() in Path(r["log"]).resolve().parents   # its own jobs folder, never production's


# --------------------------------------------------------------------------- W2.1-W2.3, end to end
JOB_SCRIPT_GRANDCHILD = ("import subprocess, sys, time\n"
                         "k = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
                         "print('KID', k.pid, flush=True)\n"
                         "time.sleep(300)\n")


def test_tools_are_listed_with_schemas_and_typed_routes_are_in_openapi(agent):
    st, body, _ = agent.request("GET", "/tools")
    names = {t["name"]: t for t in body["tools"]}
    assert st == 200 and {"job_start", "job_wait", "job_kill", "holds_status"} <= set(names)
    assert names["job_wait"]["input_schema"]["properties"]["timeout"]["maximum"] == 110
    st, spec, _ = agent.request("GET", "/openapi.json")
    assert st == 200 and "/tools/job_wait" in spec["paths"]
    assert agent.request("GET", "/tools", key="")[0] == 401                             # the listing needs the key


def test_a_bad_or_unknown_argument_is_a_422_that_names_it(agent):
    st, body, _ = agent.call("job_wait", {"id": "20261128-010101-001", "timout": 5})
    assert st == 422 and body["detail"]["errors"][0]["field"] == "timout"


def test_job_wait_returns_at_the_exit_and_a_pattern_on_the_way(agent):
    script = "import time\nprint('warming', flush=True)\ntime.sleep(1)\nprint('READY 1', flush=True)\ntime.sleep(2)\nprint('bye')\nraise SystemExit(2)\n"
    st, body, _ = agent.call("job_start", {"script": script, "language": "python", "label": "live wait"})
    stamp = body["result"]["job"]
    st, w1, _ = agent.call("job_wait", {"id": stamp, "until": r"READY \d", "timeout": 60})
    assert st == 200 and w1["result"]["reason"] == "match" and w1["result"]["running"], w1
    t0 = time.time()
    st, w2, _ = agent.call("job_wait", {"id": stamp, "since": w1["result"]["next_offset"], "timeout": 60})
    r = w2["result"]
    assert r["reason"] == "exit" and r["exit_code"] == 2 and "bye" in r["text"] and time.time() - t0 < 5


def test_job_kill_ends_the_whole_tree(agent):
    st, body, _ = agent.call("job_start", {"script": JOB_SCRIPT_GRANDCHILD, "language": "python", "label": "live kill"})
    stamp = body["result"]["job"]
    st, w, _ = agent.call("job_wait", {"id": stamp, "until": r"KID \d+", "timeout": 60})
    kid = int(w["result"]["matched"].split()[1])
    st, k, _ = agent.call("job_kill", {"id": stamp})
    assert st == 200 and k["result"]["ok"] and k["result"]["processes_ended"] >= 1, k
    deadline = time.time() + 10
    while time.time() < deadline and host_jobs.pid_state(kid)[0]:
        time.sleep(0.2)
    assert not host_jobs.pid_state(kid)[0], f"grandchild {kid} outlived job_kill"
    st, res, _ = agent.call("job_result", {"id": stamp})
    assert res["result"]["job"]["killed"]["processes"] >= 1


def test_two_jobs_on_one_hold_run_one_after_the_other(agent):
    hold = f"name:live-{os.getpid()}"
    script = "import time\ntime.sleep(2)\nprint('done')\n"
    a = agent.call("job_start", {"script": script, "language": "python", "holds": [hold], "label": "hold A"})[1]["result"]
    b = agent.call("job_start", {"script": script, "language": "python", "holds": [hold], "label": "hold B"})[1]["result"]
    assert a["queued"] is False and b["queued"] is True and b["waiting_for"]["holds"][hold] == [a["job"]]
    st, hs, _ = agent.call("holds_status")
    assert hs["result"]["in_use"][hold] == [a["job"]] and hs["result"]["queue"][0]["id"] == b["job"]
    st, wb, _ = agent.call("job_wait", {"id": b["job"], "timeout": 60})
    assert st == 200, wb                                    # 2026-11-28: a 404 here was the pump's start gap (11ei.4)
    ra = agent.call("job_result", {"id": a["job"]})[1]["result"]["job"]
    rb = agent.call("job_result", {"id": b["job"]})[1]["result"]["job"]
    assert wb["result"]["reason"] == "exit" and rb["started"] >= ra["ended"] - 1.0      # B began only once A had ended


def test_the_stream_sends_the_log_and_then_the_exit(agent):
    stamp = agent.call("job_start", {"script": "print('one')\nprint('two')\n", "language": "python"})[1]["result"]["job"]
    req = urllib.request.Request(agent.url + f"/jobs/{stamp}/stream", headers={"X-Openfist-Api-Key": TEST_KEY})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read().decode()
    assert "event: log" in body and "one" in body and "event: exit" in body


def test_owner_presence_answers(agent):
    st, body, _ = agent.call("owner_presence")
    assert st == 200 and body["result"]["level"] in {"playing", "present", "away"} and body["result"]["reasons"]


# --------------------------------------------------------------------------- W2.4, end to end
def _sha(b: bytes) -> str:
    import hashlib
    return hashlib.sha256(b).hexdigest()


def _git_run(repo, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    flags = {"creationflags": 0x08000000} if IS_WINDOWS else {}
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True, env=env, **flags)


def test_five_files_patch_atomically_over_http(agent):
    src = agent.root / "patchme"
    src.mkdir()
    files = []
    for i in range(5):
        p = src / f"f{i}.txt"
        p.write_bytes(f"value {i}\n".encode())
        files.append(p)
    changes = [{"path": str(p), "base_sha": _sha(p.read_bytes()), "edits": [{"old": "value", "new": "VALUE"}]} for p in files]
    stale = [dict(c) for c in changes]
    stale[4] = {**stale[4], "base_sha": "0" * 64}
    st, body, _ = agent.call("patch_apply", {"changes": stale})
    assert st == 409 and body["detail"]["current_sha"] == _sha(files[4].read_bytes())
    assert all(p.read_bytes().startswith(b"value") for p in files)                          # nothing changed
    st, body, _ = agent.call("patch_apply", {"changes": changes})
    assert st == 200 and body["result"]["applied"] == 5 and all(p.read_bytes().startswith(b"VALUE") for p in files)


@pytest.mark.skipif(not shutil.which("git"), reason="git is not installed")
def test_commit_through_a_stale_lock_and_push_as_a_job(agent):
    bare, repo = agent.root / "remote.git", agent.root / "repo"
    _git_run(agent.root, "init", "-q", "--bare", str(bare))
    _git_run(agent.root, "init", "-q", str(repo))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        _git_run(repo, "config", k, v)
    _git_run(repo, "remote", "add", "origin", str(bare))
    st, body, _ = agent.call("file_put", {"path": str(repo / "game.cs"), "data": "class Game {}\n", "encoding": "text", "expect_sha": "absent"})
    assert st == 200, body
    lock = repo / ".git" / "index.lock"
    lock.write_text("")
    old = time.time() - 600
    os.utime(lock, (old, old))
    st, body, _ = agent.call("git", {"repo": str(repo), "op": "add", "paths": ["game.cs"]})
    assert st == 200 and "cleared a stale" in body["result"]["cleared_stale_lock"], body
    st, body, _ = agent.call("git", {"repo": str(repo), "op": "commit", "message": "first commit"})
    assert st == 200 and body["result"]["ok"] and body["result"]["status"]["clean"], body
    sha = body["result"]["sha"]
    branch = agent.call("git", {"repo": str(repo), "op": "status"})[1]["result"]["branch"]
    st, body, _ = agent.call("git", {"repo": str(repo), "op": "push", "remote": "origin", "name": branch})
    job = body["result"]["job"]
    st, w, _ = agent.call("job_wait", {"id": job, "timeout": 60})
    assert w["result"]["exit_code"] == 0, w
    assert _git_run(bare, "rev-parse", branch).stdout.strip() == sha                        # the remote has the commit
    assert "GIT cleared a stale" in agent.log.read_text(errors="replace")


def test_image_fetch_over_http(agent):
    PIL = pytest.importorskip("PIL.Image")
    import base64 as b64
    import io as _io
    pic = agent.root / "look.png"
    buf = _io.BytesIO()
    PIL.new("RGB", (1920, 1080), (10, 120, 200)).save(buf, "PNG")
    pic.write_bytes(buf.getvalue())
    st, body, _ = agent.call("image_fetch", {"path": str(pic), "max_side": 800})
    img = body["result"]["images"][0]
    assert st == 200 and img["out_width"] == 800 and b64.b64decode(img["jpeg_base64"])[:2] == b"\xff\xd8"


# --------------------------------------------------------------------------- W2.5, end to end
def _mint(agent, **kw):
    st, body, _ = agent.call("key_create", {"name": kw.pop("name", "live scoped"), **kw})
    assert st == 200, body
    return body["result"]["key"], body["result"]["record"]


def test_a_scoped_key_can_do_its_job_and_nothing_else(agent):
    work = agent.root / "scoped-work"
    work.mkdir()
    key, rec = _mint(agent, tools=["job_*", "file_*", "patch_apply"], roots=[str(work)])
    # its own tools, inside its root
    st, body, _ = agent.call("file_put", {"path": str(work / "a.txt"), "data": "hi", "encoding": "text", "expect_sha": "absent"}, key=key)
    assert st == 200, body
    st, body, _ = agent.call("job_start", {"script": "print('in my root')", "language": "python"}, key=key)
    assert st == 200, body
    job = body["result"]["job"]
    assert agent.call("job_wait", {"id": job, "timeout": 60}, key=key)[1]["result"]["exit_code"] == 0
    # a tool outside its list: 403 naming the key
    st, body, _ = agent.call("run_script", {"script": "print(1)", "language": "python"}, key=key)
    assert st == 403 and rec["id"] in str(body["detail"])
    # a write outside its roots: 403
    st, body, _ = agent.call("file_put", {"path": str(agent.root / "outside.txt"), "data": "x", "encoding": "text", "expect_sha": "absent"}, key=key)
    assert st == 403 and "outside its roots" in str(body["detail"]) and not (agent.root / "outside.txt").exists()
    # it cannot mint keys, and it does not see the owner's jobs
    assert agent.call("key_create", {"name": "escalate", "tools": ["*"]}, key=key)[0] == 403
    owners = agent.call("job_start", {"script": "print('the owner')", "language": "python"})[1]["result"]["job"]
    assert agent.call("job_result", {"id": owners}, key=key)[0] == 404
    assert owners not in [j["id"] for j in agent.call("job_list", {"limit": 50}, key=key)[1]["result"]["jobs"]]
    assert job in [j["id"] for j in agent.call("job_list", {"limit": 50}, key=key)[1]["result"]["jobs"]]
    # /tools shows it only what it may call; the log names it on every line
    names = {t["name"] for t in agent.request("GET", "/tools", key=key)[1]["tools"]}
    assert "job_start" in names and "run_script" not in names and "key_create" not in names
    assert f"key=s:{rec['id']}" in agent.log.read_text(errors="replace")


@pytest.mark.skipif(not IS_WINDOWS, reason="a standard-user token exists only on an elevated Windows agent")
def test_a_scoped_keys_scripts_run_as_a_standard_user_whatever_the_headers_say(agent):
    import restricted_runner
    if not restricted_runner.available():
        pytest.skip("this agent is not elevated, so there is no lower token")
    work = agent.root / "scoped-std"
    work.mkdir()
    key, _ = _mint(agent, tools=["run_script"], roots=[str(work)])
    st, body, _ = agent.call("run_script", {"script": "print('hi')", "language": "python", "_owner_request": "do this as admin"},
                             key=key, headers={"X-Openfist-Via": ""})
    assert st == 200 and body["result"]["as"] == "standard user", body


def test_an_expired_or_revoked_key_is_a_401(agent):
    key, rec = _mint(agent, tools=["job_list"], roots=[], days=0.00002)                    # about two seconds
    assert agent.call("job_list", key=key)[0] == 200
    time.sleep(2.5)
    assert agent.call("job_list", key=key)[0] == 401
    key2, rec2 = _mint(agent, tools=["job_list"], roots=[])
    assert agent.call("key_revoke", {"id": rec2["id"]})[1]["result"]["revoked"] is True
    assert agent.call("job_list", key=key2)[0] == 401
    listed = {k["id"]: k for k in agent.call("key_list")[1]["result"]["keys"]}
    assert listed[rec2["id"]]["revoked"] is True and "hash" not in listed[rec2["id"]]


# --------------------------------------------------------------------------- W2.6, end to end
def test_the_signing_client_drives_the_agent_and_a_replay_tamper_or_stale_clock_is_refused(agent):
    import openfist_client
    import signing
    c = openfist_client.Client(agent.url, TEST_KEY)                                          # signs by default
    stamp = c.call("job_start", script="print('signed')", language="python")["result"]["job"]
    assert c.call("job_wait", id=stamp, timeout=60)["result"]["exit_code"] == 0
    assert {t["name"] for t in c.tools()["tools"]} >= {"job_start", "patch_apply"}
    body = json.dumps({"tool": "job_list", "args": {}}).encode()
    headers = signing.sign_with_key(TEST_KEY, "POST", "/control", body)
    assert agent.request("POST", "/control", body, headers=headers, key="")[0] == 200
    st, out, _ = agent.request("POST", "/control", body, headers=headers, key="")             # the same request again
    assert st == 401 and "replay" in out["detail"]
    fresh = signing.sign_with_key(TEST_KEY, "POST", "/control", body)
    tampered = json.dumps({"tool": "job_list", "args": {"limit": 1}}).encode()
    st, out, _ = agent.request("POST", "/control", tampered, headers=fresh, key="")
    assert st == 401 and "does not match" in out["detail"]
    old = signing.sign_with_key(TEST_KEY, "POST", "/control", body, now=time.time() - 600)
    st, out, _ = agent.request("POST", "/control", body, headers=old, key="")
    assert st == 401 and "clock" in out["detail"]
    log = agent.log.read_text(errors="replace")
    assert "auth=signed" in log and TEST_KEY not in log


def test_a_scoped_key_signs_too(agent):
    import openfist_client
    key, rec = _mint(agent, tools=["job_list"], roots=[])
    assert openfist_client.Client(agent.url, key).call("job_list")["result"]["ok"]
    try:
        openfist_client.Client(agent.url, key).call("job_start", script="print(1)")
        raise AssertionError("a scoped key signed its way past its tool list")
    except openfist_client.AgentError as exc:
        assert exc.status == 403 and rec["id"] in str(exc.body)


# --------------------------------------------------------------------------- W2's done means (W2.7)
class _Mcp:
    """A minimal MCP client over the agent's /mcp, with a scoped key."""

    def __init__(self, agent, key):
        self.agent, self.key, self.n = agent, key, 0

    def rpc(self, method, params=None):
        self.n += 1
        st, body, _ = self.agent.request("POST", "/mcp", {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}, key=self.key)
        assert st == 200, body
        return body

    def tool(self, _tool, **args):
        r = self.rpc("tools/call", {"name": _tool, "arguments": args})
        assert "result" in r, r
        res = r["result"]
        if res["isError"]:
            raise AssertionError(f"{_tool}: {res['content'][0]['text']}")
        return res


@pytest.mark.skipif(not shutil.which("git"), reason="git is not installed")
def test_w2_done_means_the_whole_loop_through_mcp_with_a_key_scoped_to_one_repo(agent):
    """Patch, build, test, look, pictures, commit, push -- typed MCP tools, a key that reaches one folder, no helper
    scripts, no polling sleeps (wishlist W2's "done means")."""
    repo, bare = agent.root / "game", agent.root / "game-remote.git"
    _git_run(agent.root, "init", "-q", "--bare", str(bare))
    _git_run(agent.root, "init", "-q", str(repo))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        _git_run(repo, "config", k, v)
    _git_run(repo, "remote", "add", "origin", str(bare))
    (repo / "game.py").write_text("SPEED = 1\n")
    (repo / "build.py").write_text("import game\nprint('BUILD OK speed', game.SPEED)\n")
    (repo / "test_game.py").write_text("import game, sys\nsys.exit(0 if game.SPEED == 2 else 1)\n")
    (repo / "look.py").write_text(
        "from PIL import Image\nimport game\nImage.new('RGB', (1600, 900), (255, 0, 0) if game.SPEED == 2 else (0, 0, 0)).save('look.png')\nprint('LOOK READY')\n")
    _git_run(repo, "add", ".")
    _git_run(repo, "commit", "-q", "-m", "start")
    key, rec = _mint(agent, name="outside agent -- game repo", tools=["job_*", "file_*", "patch_apply", "git", "image_fetch", "tree", "grep"],
                     roots=[str(repo), str(bare)])        # a push to a path on this machine writes there: it is in the roots
    mcp = _Mcp(agent, key)
    init = mcp.rpc("initialize", {"protocolVersion": "2025-06-18"})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    names = {t["name"] for t in mcp.rpc("tools/list")["result"]["tools"]}
    assert {"patch_apply", "job_start", "job_wait", "image_fetch", "git"} <= names and "run_script" not in names
    # patch
    base = mcp.tool("file_get", path=str(repo / "game.py"))["structuredContent"]["sha256"]
    mcp.tool("patch_apply", changes=[{"path": str(repo / "game.py"), "base_sha": base, "edits": [{"old": "SPEED = 1", "new": "SPEED = 2"}]}])
    # build, test, look -- each a job, followed with job_wait (no sleeps)
    for script, expect in (("build.py", "BUILD OK speed 2"), ("test_game.py", None), ("look.py", "LOOK READY")):
        job = mcp.tool("job_start", script=f"import runpy; runpy.run_path({script!r}, run_name='__main__')", language="python",
                       label=f"{script} via mcp", holds=[f"repo:{repo}"])["structuredContent"]["job"]
        done = mcp.tool("job_wait", id=job, timeout=100)["structuredContent"]
        assert done["reason"] == "exit" and done["exit_code"] == 0, done
        if expect:
            assert expect in done["text"]
    # pictures: the look's picture, as an image block a model can see
    pics = mcp.tool("image_fetch", path=str(repo / "look.png"), max_side=400)
    assert pics["content"][1]["type"] == "image" and pics["content"][1]["mimeType"] == "image/jpeg"
    # commit, push (a job), and the remote has it
    mcp.tool("git", repo=str(repo), op="add", paths=["game.py", "look.png"])
    sha = mcp.tool("git", repo=str(repo), op="commit", message="speed 2, with its look")["structuredContent"]["sha"]
    branch = mcp.tool("git", repo=str(repo), op="status")["structuredContent"]["branch"]
    push = mcp.tool("git", repo=str(repo), op="push", remote="origin", name=branch)["structuredContent"]["job"]
    assert mcp.tool("job_wait", id=push, timeout=100)["structuredContent"]["exit_code"] == 0
    assert _git_run(bare, "rev-parse", branch).stdout.strip() == sha
    # and the key reached nothing outside its repo
    outside = mcp.rpc("tools/call", {"name": "file_get", "arguments": {"path": str(agent.root / "agent.log")}})["result"]
    assert outside["isError"] and "outside its roots" in outside["content"][0]["text"]
    assert mcp.rpc("tools/call", {"name": "run_script", "arguments": {"script": "1"}})["error"]["code"] == -32602


def test_job_start_reports_a_failing_last_command_as_a_failure(agent):
    """W2.7 review: a detached PowerShell script whose last native command failed exited 0 (-File's rule). job_start
    applies the -Command exit rule; run_script detached keeps the script byte-for-byte as it always did."""
    script = "cmd /c exit 5" if IS_WINDOWS else "false"
    st, body, _ = agent.call("job_start", {"script": script, "language": "auto", "label": "failing last command"})
    w = agent.call("job_wait", {"id": body["result"]["job"], "timeout": 60})[1]["result"]
    assert w["reason"] == "exit" and w["exit_code"] not in (0, None), w


@pytest.mark.skipif(not (IS_WINDOWS and shutil.which("git")), reason="the standard-user token exists only on an elevated Windows agent")
def test_a_hook_planted_with_a_scoped_key_runs_with_that_keys_privilege_not_the_agents(agent):
    import restricted_runner
    if not restricted_runner.available():
        pytest.skip("this agent is not elevated")
    repo = agent.root / "hooked"
    _git_run(agent.root, "init", "-q", str(repo))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        _git_run(repo, "config", k, v)
    key, _ = _mint(agent, tools=["file_*", "git"], roots=[str(repo)])
    proof = repo / "hook-ran-as.txt"
    # Windows' own whoami (Git's sh puts a Unix whoami first on PATH, and would rewrite /groups into a path)
    hook = '#!/bin/sh\nW="$(cygpath -u "$SYSTEMROOT")/System32/whoami.exe"\nMSYS_NO_PATHCONV=1 "$W" /groups > hook-ran-as.txt 2>&1\n'
    assert agent.call("file_put", {"path": str(repo / ".git" / "hooks" / "post-commit"), "data": hook, "encoding": "text", "expect_sha": "absent"}, key=key)[0] == 200
    assert agent.call("file_put", {"path": str(repo / "a.txt"), "data": "1", "encoding": "text", "expect_sha": "absent"}, key=key)[0] == 200
    assert agent.call("git", {"repo": str(repo), "op": "add", "paths": ["a.txt"]}, key=key)[1]["result"]["ok"]
    st, body, _ = agent.call("git", {"repo": str(repo), "op": "commit", "message": "with a hook"}, key=key)
    assert st == 200 and body["result"]["ok"], body
    groups = proof.read_text(errors="replace")
    assert "Medium Mandatory Level" in groups and "High Mandatory Level" not in groups, groups[-600:]



@pytest.mark.skipif(not shutil.which("git"), reason="git is not installed")
def test_a_scoped_key_cannot_push_to_a_path_outside_its_roots(agent):
    repo, bare = agent.root / "pusher", agent.root / "elsewhere.git"
    _git_run(agent.root, "init", "-q", "--bare", str(bare))
    _git_run(agent.root, "init", "-q", str(repo))
    _git_run(repo, "remote", "add", "origin", str(bare))
    key, rec = _mint(agent, tools=["git"], roots=[str(repo)])
    st, body, _ = agent.call("git", {"repo": str(repo), "op": "push", "remote": "origin"}, key=key)
    assert st == 403 and "outside its roots" in str(body["detail"]), body



# --------------------------------------------------------------------------- the client's check, against a real agent
def test_the_client_check_passes_every_step_against_a_fresh_agent(agent):
    """`openfist_client.py check --keys` is how staging and production are verified after a deploy; it must pass, with
    nothing skipped, on an agent built from this tree."""
    import openfist_client
    lines = []
    ck = openfist_client.run_check(openfist_client.Client(agent.url, TEST_KEY), keys=True, say=lines.append)
    assert not ck.failed(), "\n".join(lines)
    assert [state for _, state, _ in ck.results] == ["ok"] * len(ck.results), "\n".join(lines)
    assert {name for name, _, _ in ck.results} >= {"job kill", "file plane", "changeset", "service", "look", "shell", "mcp", "signing", "scoped key"}
    assert not list((agent.root / "evaluation" / "agent-check").glob("check-*.txt"))                # it cleaned up



# --------------------------------------------------------------------------- A9: a warm PowerShell, against the cold one
WARM_PARITY = [                      # the cold path's own answers were probed on desk-pc first (REQUIREMENTS 11ek)
    "Write-Output ok",
    "cmd /c exit 3; Write-Output ok",                # a normal end is 0 whatever a native command left behind
    "cmd /c exit 3",                                 # a failing last command is 1 (the exit rule)
    "exit 4",
    "Write-Output before; exit 6; Write-Output after",
    "throw 'thrown'",
    "Write-Error soft; Write-Output after",
    "Write-Error soft",
    "Write-Warning careful; Write-Output w",
    "Write-Host host-line; Write-Output out-line",
    "[Environment]::Exit(9)",                        # ends a warm host; the next call must get a new one
    "Write-Output (",                                # a parse error: exit 1, nothing run
    "Write-Output first\nWrite-Output (",            # ...even when the first line is fine
    "cmd /c \"echo to-err 1>&2\"; Write-Output o",
]
needs_windows_ps = pytest.mark.skipif(not IS_WINDOWS, reason="warm hosts are Windows PowerShell")


def _ps(agent, script, warm, **kw):
    st, body, _ = agent.call("run_script", {"script": script, "language": "powershell", "warm": warm, "timeout": 30, **kw})
    return st, body.get("result", body)


@needs_windows_ps
@pytest.mark.parametrize("script", WARM_PARITY)
def test_a_warm_script_ends_and_prints_as_the_cold_one(agent, script):
    st_c, cold = _ps(agent, script, False)
    st_w, warm = _ps(agent, script, True)
    assert st_c == st_w == 200, (cold, warm)
    assert warm["warm"] is True, warm
    assert warm["exit_code"] == cold["exit_code"], (script, cold, warm)
    assert warm["stdout"].strip().splitlines() == cold["stdout"].strip().splitlines(), (script, cold["stdout"], warm["stdout"])
    assert bool(warm["stderr"].strip()) == bool(cold["stderr"].strip()), (script, cold["stderr"], warm["stderr"])


@needs_windows_ps
def test_nothing_one_warm_script_sets_reaches_the_next(agent):
    st, r = _ps(agent, "$env:OPENFIST_WARM_LEAK = 'leaked'; $global:leak = 1; function Leak { 'x' }; Set-Location C:\\", True)
    assert st == 200 and r["warm"], r
    for _ in range(3):                                                                    # whichever host answers
        st, r = _ps(agent, "Write-Output \"[$env:OPENFIST_WARM_LEAK][$leak][$(Get-Command Leak -ErrorAction SilentlyContinue)]\"; (Get-Location).Path; cmd /c cd", True, cwd=str(agent.root))
        assert r["warm"] and r["stdout"].split() == ["[][][]", str(agent.root), str(agent.root)], r


@needs_windows_ps
def test_a_warm_timeout_ends_what_the_script_started_and_the_next_call_gets_a_new_host(agent):
    script = "python -c \"import os,time; print('CHILD', os.getpid(), flush=True); time.sleep(120)\""
    st, body, _ = agent.call("run_script", {"script": script, "language": "powershell", "warm": True, "timeout": 4})
    assert st == 504, body
    child = int(re.search(r"CHILD (\d+)", str(body["detail"])).group(1))
    deadline = time.time() + 10
    while time.time() < deadline and host_jobs.pid_state(child)[0]:
        time.sleep(0.2)
    assert not host_jobs.pid_state(child)[0], f"the script's child {child} outlived the timeout"
    st, r = _ps(agent, "Write-Output alive", True)
    assert st == 200 and r["warm"] and r["stdout"].strip() == "alive", r


@needs_windows_ps
def test_warm_is_opt_in_and_says_why_when_it_runs_cold(agent):
    st, r = _ps(agent, "Write-Output 1", False)
    assert "warm" not in r
    st, r = _ps(agent, "$host.UI.RawUI.WindowTitle | Out-Null; Write-Output 1", True)
    assert st == 200 and r["warm"] is False and "console host" in r["warm_note"], r
    st, r = _ps(agent, "cmd /c exit 3\nreturn", True)                                     # cold says 0; warm could not
    assert st == 200 and r["warm"] is False and r["exit_code"] == 0, r


@needs_windows_ps
def test_a_warm_call_is_several_times_faster_than_a_cold_one(agent):
    def p50(warm):
        t = sorted(_ps(agent, "Write-Output 1", warm)[1]["duration_seconds"] for _ in range(9))
        return t[len(t) // 2]
    _ps(agent, "Write-Output warm-up", True)
    cold, warm = p50(False), p50(True)
    print(f"A9 p50: cold {cold * 1000:.0f} ms, warm {warm * 1000:.0f} ms")
    assert warm * 3 < cold, (cold, warm)



# --------------------------------------------------------------------------- W3.0: changesets and checkpoints, live
def test_a_changeset_over_http_rolls_back_to_the_original_bytes_and_refuses_over_new_work(agent):
    src = agent.root / "cs-live"
    src.mkdir()
    a, b = src / "a.cs", src / "b.cs"
    a.write_bytes(b"int a = 1;\r\n")
    b.write_bytes(b"int b = 2;\r\n")
    changes = [{"path": str(a), "base_sha": _sha(a.read_bytes()), "edits": [{"old": "1", "new": "10"}]},
               {"path": str(b), "base_sha": _sha(b.read_bytes()), "edits": [{"old": "2", "new": "20"}]},
               {"path": str(src / "c.cs"), "base_sha": "absent", "content": "int c;\n"}]
    st, body, _ = agent.call("changeset_apply", {"changes": changes, "label": "live"})
    assert st == 200, body
    cid = body["result"]["id"]
    b.write_bytes(b"int b = 3; // his edit\r\n")
    st, body, _ = agent.call("changeset_rollback", {"id": cid})
    assert st == 409 and [c["path"] for c in body["detail"]["changed"]] == [str(b.resolve())], body
    b.write_bytes(b"int b = 20;\r\n")                                                    # he puts it back
    st, body, _ = agent.call("changeset_rollback", {"id": cid})
    assert st == 200 and body["result"]["restored"] == 3, body
    assert a.read_bytes() == b"int a = 1;\r\n" and b.read_bytes() == b"int b = 2;\r\n" and not (src / "c.cs").exists()
    assert "CHANGESET " + cid in agent.log.read_text(errors="replace")


def test_a_scoped_key_checkpoints_and_restores_its_own_repo(agent):
    repo = agent.root / "cp-live"
    _git_run(agent.root, "init", "-q", str(repo))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        _git_run(repo, "config", k, v)
    (repo / "main.cs").write_bytes(b"class Main {}\r\n")
    _git_run(repo, "add", "-A")
    _git_run(repo, "commit", "-q", "-m", "first")
    head = _git_run(repo, "rev-parse", "HEAD").stdout.strip()
    key, _ = _mint(agent, tools=["git", "file_*"], roots=[str(repo)])                   # a standard user on Windows
    (repo / "main.cs").write_bytes(b"class Main { int work; }\r\n")
    st, body, _ = agent.call("git", {"repo": str(repo), "op": "checkpoint", "message": "live"}, key=key)
    assert st == 200 and body["result"]["ref"].startswith("refs/openfist/checkpoints/"), body
    ref = body["result"]["ref"]
    (repo / "main.cs").write_bytes(b"ruined\n")
    st, body, _ = agent.call("git", {"repo": str(repo), "op": "restore", "ref": ref}, key=key)
    assert st == 200, body
    assert (repo / "main.cs").read_bytes() == b"class Main { int work; }\r\n"
    assert _git_run(repo, "rev-parse", "HEAD").stdout.strip() == head
    assert not list((repo / ".git").glob("openfist-checkpoint-index-*"))                  # no temp index left behind
    outside = agent.root / "cp-outside"
    _git_run(agent.root, "init", "-q", str(outside))
    assert agent.call("git", {"repo": str(outside), "op": "checkpoint"}, key=key)[0] == 403



# --------------------------------------------------------------------------- W3.1: the trash, live
def test_delete_a_build_folder_with_a_scoped_key_then_undo_it(agent):
    proj = agent.root / "trash-proj"
    (proj / "build" / "obj").mkdir(parents=True)
    (proj / "build" / "app.dll").write_bytes(b"MZ" + os.urandom(64))
    (proj / "build" / "obj" / "a.o").write_bytes(os.urandom(64))
    before = {p: _sha(p.read_bytes()) for p in (proj / "build").rglob("*") if p.is_file()}
    key, _ = _mint(agent, tools=["file_trash", "trash_*"], roots=[str(proj)])
    st, body, _ = agent.call("file_trash", {"paths": [str(proj / "build")], "label": "delete the build folder"}, key=key)
    assert st == 200 and not (proj / "build").exists(), body
    trashed = Path(body["result"]["items"][0]["trashed_as"])
    assert trashed.exists() and agent.root in trashed.parents                            # inside the test's own root
    st, back, _ = agent.call("trash_restore", {"id": body["result"]["id"]}, key=key)
    assert st == 200 and back["result"]["ok"], back
    assert {p: _sha(p.read_bytes()) for p in (proj / "build").rglob("*") if p.is_file()} == before
    assert agent.call("file_trash", {"paths": [str(agent.root / "agent.log")]}, key=key)[0] == 403



# --------------------------------------------------------------------------- W3.2: services, live
def _port_open(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def test_a_web_server_for_a_task_is_ready_by_its_port_answers_and_is_stopped(agent):
    port = _free_port()
    script = f"python -m http.server {port} --bind 127.0.0.1"
    st, body, _ = agent.call("service_start", {"name": "web", "script": script, "ready": {"port": port}, "ready_timeout": 60})
    assert st == 200 and body["result"]["ready"] is True, body
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as r:
        assert r.status == 200
    st, again, _ = agent.call("service_start", {"name": "web", "script": script, "ready": {"port": port}})
    assert st == 409 and again["detail"]["job"] == body["result"]["job"], again
    st, stop, _ = agent.call("service_stop", {"name": "web"})
    assert st == 200 and stop["result"]["ok"], stop
    deadline = time.time() + 10
    while time.time() < deadline and _port_open(port):
        time.sleep(0.2)
    assert not _port_open(port), "the server outlived service_stop"
    assert "SERVICE web ready" in agent.log.read_text(errors="replace")


def test_a_forgotten_service_is_ended_by_its_lease(agent):
    port = _free_port()
    script = f"python -m http.server {port} --bind 127.0.0.1"
    st, body, _ = agent.call("service_start", {"name": "forgotten", "script": script, "ready": {"port": port}, "lease_minutes": 0.03})
    assert st == 200 and body["result"]["ready"], body
    deadline = time.time() + 20
    while time.time() < deadline and _port_open(port):
        time.sleep(0.5)
    assert not _port_open(port), "the lease did not end the service"
    st, status, _ = agent.call("service_status", {"name": "forgotten"})
    assert status["result"]["running"] is False and status["result"]["ended_by"] == "lease ended", status


def test_a_service_that_dies_before_ready_says_so(agent):
    st, body, _ = agent.call("service_start", {"name": "dies", "script": "echo cannot-bind\nexit 3", "ready": {"log": "READY"}})
    assert st == 409 and body["detail"]["exit_code"] == 3 and "cannot-bind" in body["detail"]["log_tail"], body



# --------------------------------------------------------------------------- W3.3: a look, live
LOOK_SERVER = """import time
print('SERVER_READY', flush=True)
n = 0
while True:
    n += 1
    print(f'XYZ_LOOK server tick {n}', flush=True)
    time.sleep(0.2)
"""

LOOK_CLIENT = """import struct, time, zlib
def chunk(t, d):
    return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
w, h = 64, 48
raw = b''.join(b'\\x00' + bytes([200, 40, 40]) * w for _ in range(h))
png = b'\\x89PNG\\r\\n\\x1a\\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')
open(SHOT, 'wb').write(png)
print('XYZ_LOOK mounted=1 saddle=Horse', flush=True)
print('LOOK_DONE', flush=True)
time.sleep(60)
"""


def test_a_look_runs_the_server_and_client_collects_lines_and_a_picture_and_stops_both(agent):
    shots = agent.root / "shots"
    shots.mkdir(exist_ok=True)
    shot = shots / "look-rider.png"
    args = {"label": "the rider look",
            "services": [{"name": "server", "script": LOOK_SERVER, "language": "python", "ready": {"log": "SERVER_READY"}}],
            "run": {"script": f"SHOT = {str(shot)!r}\n" + LOOK_CLIENT, "language": "python", "wait_for": "LOOK_DONE", "timeout": 60},
            "collect": {"log": "^XYZ_LOOK", "pictures": [str(shots / "look-*.png")], "max_side": 200}}
    st, body, _ = agent.call("look_start", args)
    assert st == 200, body
    lid = body["result"]["id"]
    deadline = time.time() + 120
    d = {}
    while time.time() < deadline:
        d = agent.call("look_wait", {"id": lid, "timeout": 30})[1]["result"]
        if d.get("done"):
            break
    assert d.get("done") and d.get("ok") is True, d
    assert d["run"]["marker_seen"] is True
    sources = {(x["source"], "mounted=1 saddle=Horse" in x["line"]) for x in d["lines"]}
    assert ("run", True) in sources and any(x["source"] == "server" and "server tick" in x["line"] for x in d["lines"]), d["lines"]
    assert [ph["phase"] for ph in d["phases"]][:3] == ["queued", "starting services", "running"]
    try:
        import PIL  # noqa: F401
        assert len(d["pictures"]) == 1 and d["pictures"][0].get("jpeg_base64"), d["pictures"]
    except ImportError:
        assert len(d["pictures"]) == 1                                                  # found; no Pillow to shrink it
    assert agent.call("service_list", {})[1]["result"]["services"] == []                # the server was stopped
    run = agent.call("job_result", {"id": d["run"]["job"]})[1]["result"]["job"]
    assert run["running"] is False                                                     # the lingering client too
    assert f"LOOK {lid} done" in agent.log.read_text(errors="replace")


def test_a_look_whose_server_never_comes_up_reports_it_and_leaves_nothing(agent):
    args = {"services": [{"name": "dead", "script": "import sys\nprint('bind failed', flush=True)\nsys.exit(4)", "language": "python",
                          "ready": {"log": "SERVER_READY"}}],
            "run": {"script": "print('never runs')", "language": "python"}}
    lid = agent.call("look_start", args)[1]["result"]["id"]
    deadline = time.time() + 60
    d = {}
    while time.time() < deadline:
        d = agent.call("look_wait", {"id": lid, "timeout": 20})[1]["result"]
        if d.get("done"):
            break
    assert d.get("ok") is False and d["error"]["status"] == 409 and "bind failed" in d["error"].get("log_tail", ""), d
    assert "run" not in d                                                              # the probe never started



def test_a_probe_that_prints_its_marker_and_exits_at_once_still_counts(agent):
    """2026-11-28: job_wait answers "exit" when the job ended, even though its text matched; the look read that as no
    marker. The marker counts wherever it is in the run's log."""
    lid = agent.call("look_start", {"run": {"script": "print('MARK_ME', flush=True)", "language": "python", "wait_for": "MARK_ME"}})[1]["result"]["id"]
    d = {}
    for _ in range(6):
        d = agent.call("look_wait", {"id": lid, "timeout": 20})[1]["result"]
        if d.get("done"):
            break
    assert d.get("ok") is True and d["run"]["marker_seen"] is True and d["run"]["ended_by"] == "exit", d



# --------------------------------------------------------------------------- W3.5: shells, live
def test_a_python_repl_over_http_keeps_its_state_between_calls(agent):
    st, body, _ = agent.call("shell_open", {"shell": "python", "cwd": str(agent.root)})
    assert st == 200 and body["result"]["alive"], body
    sid = body["result"]["id"]
    agent.call("shell_send", {"id": sid, "text": "def f(x):\n    return x * 7\n"})
    agent.call("shell_send", {"id": sid, "text": "", "wait_for": ">>> $"})
    st, out, _ = agent.call("shell_send", {"id": sid, "text": "print('ANSWER', f(6))", "wait_for": r"ANSWER \d+"})
    assert st == 200 and "ANSWER 42" in out["result"]["text"], out
    assert any(sh["id"] == sid for sh in agent.call("shell_list", {})[1]["result"]["shells"])
    st, closed, _ = agent.call("shell_close", {"id": sid})
    assert st == 200 and closed["result"]["ok"]
    assert "SHELL " + sid + " opened" in agent.log.read_text(errors="replace")


def test_no_shell_for_a_key_that_may_not_elevate_or_for_the_ais_own_path(agent):
    key, _ = _mint(agent, tools=["shell_*"], roots=[str(agent.root)])
    st, body, _ = agent.call("shell_open", {"shell": "python"}, key=key)
    assert st == 403 and "may not elevate" in str(body["detail"]), body
    st, body, _ = agent.call("shell_open", {"shell": "python"}, headers={"X-Openfist-Via": "runner"})
    assert st == 403, body                                                              # 11cp: the AI's scripts run as a standard user
