"""11bu -- restart a Windows machine on the LAN, the one gated exception to "never a credential".

Alex, 2026-09-19: "I need the ability to use openfist to restart computers on my network. I need to
be able to send username, password and the server name, then my system passes it over to the server
on the network."

The whole project's stance is that the AI never types a credential and outbound credentials are
refused, not redacted. This path does the opposite ON PURPOSE -- so the test's job is to prove the
box around it holds: the target must be LOCAL (fail-closed), the owner must confirm and type the
server name back, and the password must appear NOWHERE that is recorded -- not the trace, not the
answer, not a log. If any of those slips, this feature has become the leak 11v exists to prevent.
"""
import ast
import asyncio
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import credential_gate as cg  # noqa: E402  (stdlib-only module)

AGENT_SRC = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER_SRC = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()

PASSWORD = "S3cr3t-Passphrase!"


# ----------------------------------------------------------------- recognise the request (compile)
@pytest.mark.parametrize("goal,server", [
    ("restart the computer named FILESERVER", "FILESERVER"),
    ("reboot server DESK-PC", "DESK-PC"),
    ("restart the machine BOB-PC on my network", "BOB-PC"),
    ("please restart my server called nas01 now", "nas01"),
    ("can you reboot the workstation DESK-7", "DESK-7"),
    ("power cycle host 192.168.1.50", "192.168.1.50"),
    # 2026-09-20: the way Alex actually phrased it -- the stilted "named X" is not required.
    ("restart den-pc", "den-pc"),
    ("reboot den-pc", "den-pc"),
    ("please restart den-pc now", "den-pc"),
    ("I need to restart a windows computer on my network: den-pc", "den-pc"),
    ("restart a windows computer on my network: den-pc", "den-pc"),
    ("restart nas-01", "nas-01"),
])
def test_a_named_machine_is_recognised(goal, server):
    assert cg.parse_remote_restart_request(goal) == {"server": server}


@pytest.mark.parametrize("goal", [
    "restart the server now",          # a trailing adverb is not a name
    "restart my computer",             # a pronoun is not a name
    "reboot this pc",
    "restart the openfist stack",      # the app/stack, not a machine
    "restart openfist",
    "restart the service",
    "restart the docker containers",
    "what is the capital of France",
    # a bare verb must not turn an OS word or a generic noun into a hostname
    "restart windows",
    "restart everything",
    "restart the network",
    "reboot the router",
])
def test_a_non_machine_goal_does_not_compile(goal):
    assert cg.parse_remote_restart_request(goal) is None


def test_compile_is_dormant_until_the_tool_is_enabled():
    goal = "reboot server DESK-PC"
    assert cg.compile_remote_restart(goal, set()) is None            # tool not available -> no path
    assert cg.compile_remote_restart(goal, {"file_search"}) is None  # some other tool -> still no
    wf = cg.compile_remote_restart(goal, {"remote_restart"})
    assert wf and wf["workflow"] == "host.remote_restart"
    assert wf["inputs"]["server"] == "DESK-PC"
    assert wf["steps"][0]["tool"] == "__remote_restart__"


# --------------------------------------------------------------------- the target must be on my LAN
def _classify(url):
    host = url.replace("//", "")
    if host.startswith(("192.168.", "10.", "172.16.")) or host in ("desk-pc", "fileserver"):
        return "private"
    if host in ("localhost", "127.0.0.1"):
        return "loopback"
    return "internet"


@pytest.mark.parametrize("server,ok", [
    ("192.168.1.50", True), ("10.0.0.5", True), ("desk-pc", True), ("nas.local", True),
    ("FILESERVER", True),                       # bare name: the host agent is the authority
    ("8.8.8.8", False),                         # public IP literal
    ("google.com", False),                      # public FQDN
    ("evil.example.com", False),
    ("", False),
])
def test_precheck_fails_closed_on_anything_not_local(server, ok):
    got, _reason = cg.target_precheck(server, _classify)
    assert got is ok


# --------------------------------------------------------------------------- the password is boxed
def test_secret_store_is_pop_once_and_leaves_nothing():
    cg.put_secret("run-1", "admin", PASSWORD)
    assert cg.secret_count() == 1
    assert cg.take_secret("run-1") == {"username": "admin", "password": PASSWORD}
    assert cg.take_secret("run-1") is None
    assert cg.secret_count() == 0


def test_scrub_masks_every_password_shaped_field():
    scrubbed = cg.scrub({"server": "x", "username": "admin", "password": PASSWORD,
                         "nested": {"pwd": PASSWORD, "keep": 1}, "list": [{"secret": PASSWORD}]})
    blob = repr(scrubbed)
    assert PASSWORD not in blob
    assert scrubbed["username"] == "admin" and scrubbed["nested"]["keep"] == 1
    assert scrubbed["password"] == cg.SECRET_PLACEHOLDER


# ------------------------------------------------------------------- the confirm+run flow, with fakes
class _Fake:
    """A stand-in for the pending-input door + the host tool call."""
    def __init__(self, answers, tool_result=None, secret=None):
        self.pending = {}
        self._answers = list(answers)
        self.tool_result = tool_result
        self.tool_calls = []
        self.stopped_flag = False
        if secret:
            cg.put_secret("R", secret[0], secret[1])

    def open(self, run_id, **kw):
        self.pending[str(run_id)] = kw

    def state(self, run_id):
        return self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]

    def clear(self, run_id):
        self.pending.pop(str(run_id), None)

    async def exec_tool(self, tool, args, timeout_seconds):
        self.tool_calls.append((tool, dict(args), timeout_seconds))
        return self.tool_result

    def ports(self):
        return cg.Ports(
            open_pending=self.open, state=self.state, clear_pending=self.clear,
            stopped=lambda r: self.stopped_flag, execute_tool=self.exec_tool,
            classify=_classify, sleep=lambda s: asyncio.sleep(0), timeout_seconds=5)


@pytest.fixture(autouse=True)
def _no_secrets_left_behind():
    # The secret store is module-level; a leaked entry from one test must not reach the next.
    cg._REMOTE_RESTART_SECRETS.clear()
    yield
    cg._REMOTE_RESTART_SECRETS.clear()


def _run(fake, server="desk-pc", run_id="R"):
    # asyncio.run gives each call a fresh loop -- get_event_loop() can hand back a loop another
    # async test already closed, which is what failed this suite in a batch run.
    return asyncio.run(cg.authorize_and_restart(server, run_id=run_id, ports=fake.ports()))


def test_happy_path_sends_the_password_but_records_none_of_it():
    fake = _Fake(["waiting", "continue"],
                 tool_result={"ok": True, "args": {"password": PASSWORD}},  # runner echoes args
                 secret=("admin", PASSWORD))
    result = _run(fake)
    assert result["ok"] is True
    # the host tool DID receive the real password...
    assert fake.tool_calls[0][0] == "remote_restart"
    assert fake.tool_calls[0][1]["password"] == PASSWORD
    # ...but nothing the function RETURNS carries it, and the secret store is empty again.
    assert PASSWORD not in repr(result)
    assert cg.secret_count() == 0


def test_a_public_target_never_prompts_and_never_calls_the_tool():
    fake = _Fake(["continue"], secret=("admin", PASSWORD))
    result = _run(fake, server="8.8.8.8")
    assert result["ok"] is False and result.get("refused") == "not_local"
    assert not fake.pending and not fake.tool_calls
    cg.clear_secret("R")


def test_declining_changes_nothing():
    fake = _Fake(["abort"])
    result = _run(fake)
    assert result["ok"] is False and result.get("declined") is True
    assert not fake.tool_calls


def test_silence_times_out_and_changes_nothing():
    fake = _Fake(["waiting"])
    result = _run(fake)
    assert result["ok"] is False and "in time" in result["message"]
    assert not fake.tool_calls


def test_a_failed_restart_never_leaks_the_password_in_the_error():
    fake = _Fake(["continue"],
                 tool_result={"ok": False, "error": f"logon failure for {PASSWORD}"},
                 secret=("admin", PASSWORD))
    result = _run(fake)
    assert result["ok"] is False
    assert PASSWORD not in repr(result)
    assert cg.SECRET_PLACEHOLDER in result["message"]


def test_stopping_the_run_aborts_before_the_restart():
    fake = _Fake(["waiting"])
    fake.stopped_flag = True
    result = _run(fake)
    assert result["ok"] is False and "Stopped" in result["message"]
    assert not fake.tool_calls


# ---------------------------------------------------------- the host agent keeps the same promise
def _agent_func(name):
    tree = ast.parse(AGENT_SRC)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "<agent>", "exec"),
         {"re": __import__("re"), "socket": __import__("socket"), "ipaddress": __import__("ipaddress")}, ns)
    return ns[name]


def test_host_agent_locality_check_is_fail_closed():
    is_local = _agent_func("_restart_target_is_local")
    assert is_local("127.0.0.1") is True
    assert is_local("10.1.2.3") is True
    assert is_local("8.8.8.8") is False
    assert is_local("") is False
    assert is_local("nope.invalid") is False   # reserved name never a real machine


def test_host_agent_requires_auth_and_admin_profile_for_remote_restart():
    assert '"remote_restart"' in AGENT_SRC
    # it is in the always-authenticated set, and in admin_destructive, and dispatched
    assert 'UNAUTHENTICATED_BLOCKED_TOOLS = {' in AGENT_SRC and "remote_restart" in AGENT_SRC
    assert 'if tool == "remote_restart":' in AGENT_SRC
    assert '"process_kill", "stack_control", "remote_restart"' in AGENT_SRC


def test_host_agent_passes_the_password_by_env_not_command_line_or_disk():
    src = AGENT_SRC
    # the credential goes into the child's environment, and the PS script reads it from there --
    # never interpolated into the command string, never written to a temp file.
    assert 'child_env["OFR_PASS"] = password' in src
    assert "$env:OFR_PASS" in src
    assert "-Password" not in src            # no plaintext password argument
    # the handler must not log the args
    handler = src[src.index("def handle_remote_restart"):src.index("def handle_notification_send")]
    assert "LOGGER" not in handler and "print(" not in handler


def test_admin_destructive_profile_makes_remote_restart_allowed_only_with_a_key():
    # compute_allowed_tools is the structural fix: the active trust profile's tools are allowed even
    # if a stale released list omits them (11bs), but the destructive ones still need an API key.
    tree = ast.parse(AGENT_SRC)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "compute_allowed_tools")
    ns = {
        "TRUST_PROFILE_TOOLSETS": {"desktop_assist": {"screenshot"}, "admin_destructive": {"screenshot", "process_kill", "remote_restart"}},
        "UNAUTHENTICATED_BLOCKED_TOOLS": {"run_script", "process_kill", "remote_restart", "stack_control"},
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "<agent>", "exec"), ns)
    compute = ns["compute_allowed_tools"]
    # admin_destructive + API key: remote_restart is allowed
    assert "remote_restart" in compute({"screenshot"}, "admin_destructive", True)
    # admin_destructive + NO key: the destructive ones are dropped
    assert "remote_restart" not in compute({"screenshot"}, "admin_destructive", False)
    # a non-destructive profile never allows it, key or not
    assert "remote_restart" not in compute({"screenshot"}, "desktop_assist", True)


def test_the_runner_implements_but_does_not_release_remote_restart_by_default():
    assert '"remote_restart"' in RUNNER_SRC
    tree = ast.parse(RUNNER_SRC)
    released = set()
    implemented = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if "RELEASED_HOST_TOOLS" in names:
                released = {c.value for c in ast.walk(node.value) if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    # implemented set is a union expression; just assert the literal appears after IMPLEMENTED
    impl_idx = RUNNER_SRC.index("IMPLEMENTED_HOST_TOOLS")
    assert "remote_restart" in RUNNER_SRC[impl_idx:impl_idx + 400]
    assert "remote_restart" not in released    # not released by default -> opt-in


# ------------------------------------------------------------- the service wiring is consistent
def test_the_host_agent_launcher_loads_the_trust_profile_key_the_agent_reads():
    # The native agent is a Task Scheduler service; start-host-control.ps1 copies host-side keys from
    # .env into the process env before launching it. It once imported OPENFIST_HOST_TRUST_PROFILE
    # while the agent reads OPENFIST_HOST_CONTROL_TRUST_PROFILE, so admin_destructive set in .env
    # never reached the agent. The two names must match.
    launcher = io.open(REPO / "scripts" / "start-host-control.ps1", encoding="utf-8-sig").read()
    assert "OPENFIST_HOST_CONTROL_TRUST_PROFILE" in AGENT_SRC
    assert "OPENFIST_HOST_CONTROL_TRUST_PROFILE" in launcher, (
        "start-host-control.ps1 does not import OPENFIST_HOST_CONTROL_TRUST_PROFILE -- the profile "
        "set in .env can never reach the native agent")


def test_service_registers_and_wires_the_workflow():
    mod = pytest.importorskip("openfist_main")
    assert "host.remote_restart" in mod.HOST_WORKFLOW_REGISTRY
    # re-exported credential names still reach openfist_main after the move to credential_gate
    assert mod.credential_entry_refusal is cg.credential_entry_refusal
    assert mod.site_label is cg.site_label
    # the executor has the pseudo-step and never routes a raw password through the generic tool path
    # the executor delegates the step to credential_gate (11bv refactor: one table for owner-facing steps)
    assert mod.DELEGATED_STEPS["__remote_restart__"] is cg.run_step
    assert mod.DELEGATED_ANSWERS["remote_restart"] is cg.accept_answer


def test_the_pending_input_record_the_ui_polls_never_holds_the_password():
    # The confirm entry that /api/agent/pending-input GET returns carries only the server name; the
    # password arrives on the POST and is stashed only in credential_gate. Prove the entry is clean.
    fake = _Fake(["waiting", "continue"],
                 tool_result={"ok": True}, secret=("admin", PASSWORD))

    captured = {}
    orig_open = fake.open

    def spy_open(run_id, **kw):
        captured.update(kw)
        orig_open(run_id, **kw)
    fake.open = spy_open
    _run(fake)
    assert PASSWORD not in repr(captured)
    assert captured.get("kind") == "remote_restart" and captured.get("server") == "desk-pc"
    cg.clear_secret("R")
