"""11cx -- the opt-in cloud lane. Alex, 2026-10-01: "We need a cloud AI API key lane for sure."

Per request, never automatic; the key in the host's credential store, typed once into the secret dialog, never a
file; every call a ledger line and an egress entry with what left; not reachable from the phone; never a planner's.
"""
import asyncio
import sqlite_conn
import io
import json
import re
import sys
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import cloud_lane as CL  # noqa: E402
import cloud_keys as CK  # noqa: E402
import ledger  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
DOCKERFILE = io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
ENV_EXAMPLE = io.open(REPO / ".env.example", encoding="utf-8").read()
BRIEF = io.open(REPO / "openfist-service" / "brief.py", encoding="utf-8").read()


# ----------------------------------------------------------------------------- phrases
@pytest.mark.parametrize("goal,expected", [
    ("connect the cloud", {"action": "connect", "provider": ""}),
    ("add my anthropic key", {"action": "connect", "provider": "anthropic"}),
    ("Add my OpenAI API key.", {"action": "connect", "provider": "openai"}),
    ("connect claude", {"action": "connect", "provider": "anthropic"}),
    ("set up gpt", {"action": "connect", "provider": "openai"}),
    ("forget my anthropic key", {"action": "disconnect", "provider": "anthropic"}),
    ("disconnect the cloud", {"action": "disconnect", "provider": ""}),
    ("remove my openai key", {"action": "disconnect", "provider": "openai"}),
    ("is the cloud connected?", {"action": "status"}),
    ("cloud status", {"action": "status"}),
    ("set the cloud model to claude-opus-4-1", {"action": "model", "provider": "", "model": "claude-opus-4-1"}),
    ("use the openai model gpt-5-mini", {"action": "model", "provider": "openai", "model": "gpt-5-mini"}),
    # not the lane's own phrases
    ("use the cloud for this: brief me", None),
    ("connect my phone", None),
    ("what is a cloud", None),
    ("add my resume", None),
])
def test_the_phrases(goal, expected):
    assert CL.parse_request(goal) == expected
    wf = CL.compile_cloud(goal, set())
    assert (wf is None) == (expected is None)
    if wf:
        assert wf["workflow"] == "cloud.manage" and wf["terminal"] is True and wf["steps"][0]["tool"] == "__cloud__"


@pytest.mark.parametrize("goal,expected", [
    ("use the cloud for this: tidy my downloads", ("tidy my downloads", "cloud")),
    ("Use the cloud: what is in my resume?", ("what is in my resume?", "cloud")),
    ("summarize my notes, use the cloud", ("summarize my notes", "cloud")),
    ("Summarize my notes (use the cloud).", ("Summarize my notes", "cloud")),
    ("with the cloud, draft a cover letter", ("draft a cover letter", "cloud")),
    ("ask claude what the capital of France is", ("what the capital of France is", "anthropic")),
    ("ask gpt: write a limerick", ("write a limerick", "openai")),
    ("ask the cloud about this: the error below", ("about this: the error below", "cloud")),
    # untouched
    ("tidy my downloads", ("tidy my downloads", "")),
    ("add my anthropic key", ("add my anthropic key", "")),
    ("ask my sister about the cloud", ("ask my sister about the cloud", "")),
    ("the cloud is beautiful today", ("the cloud is beautiful today", "")),
])
def test_a_request_names_its_lane_or_stays_local(goal, expected):
    assert CL.split_request(goal) == expected


# ----------------------------------------------------------------------------- the key dialog and the state
class _Ports:
    """credential_gate.Ports, faked: the pending-input registry, the host, time."""
    def __init__(self, db, answer="continue", answers=None):
        self.db_path = str(db)
        self.pending, self.cleared, self.calls, self.egress = [], [], [], []
        self.answer, self.answers = answer, answers or {}
        self.t = 0.0
        self.host_reply = {"ok": True, "name": "cloud:anthropic", "provider": "anthropic", "label": "Anthropic", "models": 12}
        self.fail = ""
        self.stopped_runs = set()

    def open_pending(self, run_id, kind, prompt, **extra):
        self.pending.append({"run_id": str(run_id), "kind": kind, "prompt": prompt, **extra})

    def state(self, run_id):
        return self.answer

    def clear_pending(self, run_id):
        self.cleared.append(str(run_id))

    def stopped(self, run_id):
        return str(run_id) in self.stopped_runs

    def now(self):
        self.t += 1.0
        return self.t

    async def sleep(self, seconds):
        return None

    def record_egress(self, **fields):
        self.egress.append(fields)

    async def execute_owner_tool(self, tool, args, timeout_seconds=30):
        self.calls.append((tool, dict(args)))
        if self.fail:
            raise RuntimeError(self.fail)
        if tool in self.answers:
            return {"ok": True, "tool": tool, "result": self.answers[tool]}
        return {"ok": True, "tool": tool, "result": dict(self.host_reply)}


def _run(ports, goal, run_id="7"):
    wf = CL.compile_cloud(goal, set())
    assert wf is not None, goal
    return asyncio.run(CL.run_step(wf["steps"][0], wf, run_id=run_id, ports=ports))


def test_connect_opens_the_secret_dialog_hands_the_key_to_the_host_and_keeps_it_nowhere_else(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    assert CL.accept_answer("7", {}, {"secret": "short"}).startswith("that does not look like an API key")
    assert CL.accept_answer("7", {}, {"secret": "sk-ant-api03-" + "x" * 40}) == ""
    assert CL.key_count() == 1
    out = _run(ports, "add my anthropic key")
    assert out["ok"] and out["public"]["connected"] and out["public"]["provider"] == "anthropic"
    assert "Connected to Anthropic" in out["summary"] and "use the cloud for this" in out["summary"] and "ask claude" in out["summary"]
    door = ports.pending[0]
    assert door["kind"] == "secret" and door["label"] == "Anthropic API key" and door["placeholder"] == "sk-ant-..." and door["button"] == "Connect"
    assert "never a file" in door["prompt"] and "use the cloud for this" in door["prompt"]
    assert ports.calls == [("secret_store", {"name": "cloud:anthropic", "secret": "sk-ant-api03-" + "x" * 40})]
    assert CL.key_count() == 0 and ports.cleared == ["7"]
    assert CL.connected(ports.db_path) == ["anthropic"]
    assert ports.egress[-1]["opt_in"] == "cloud:anthropic" and ports.egress[-1]["server"] == "api.anthropic.com" and ports.egress[-1]["tool"] == "secret_store"
    # the key is in no state row, no summary, no egress record
    blob = json.dumps(CL.state(ports.db_path)) + out["summary"] + json.dumps(ports.egress)
    assert "sk-ant" not in blob
    st = _run(ports, "is the cloud connected")
    assert st["ok"] and st["summary"].startswith("Cloud: Anthropic connected (claude-sonnet-5-5)") and "only when a request says so" in st["summary"]
    assert CL.resolve_provider(ports.db_path, "cloud") == ("anthropic", "")
    assert CL.resolve_provider(ports.db_path, "openai")[0] == "" and "add my openai key" in CL.resolve_provider(ports.db_path, "openai")[1]


def test_a_refused_or_cancelled_key_connects_nothing(tmp_path):
    ports = _Ports(tmp_path / "m.db", answer="abort")
    out = _run(ports, "add my openai key")
    assert not out["ok"] and out["public"]["declined"] and ports.calls == [] and CL.connected(ports.db_path) == []
    ports = _Ports(tmp_path / "m2.db")
    ports.host_reply = {"ok": False, "detail": "OpenAI rejected the key (Incorrect API key provided)"}
    CL.accept_answer("8", {}, {"secret": "sk-" + "y" * 48})
    out = _run(ports, "add my openai key", run_id="8")
    assert not out["ok"] and "rejected the key" in out["summary"] and CL.connected(ports.db_path) == []
    ports = _Ports(tmp_path / "m3.db")
    out = _run(ports, "connect the cloud", run_id="9")                # no key arrived with the answer
    assert not out["ok"] and "no key arrived" in out["summary"]
    ports = _Ports(tmp_path / "m4.db", answer="waiting")
    ports.stopped_runs.add("10")
    assert "the run was stopped" in _run(ports, "add my anthropic key", run_id="10")["summary"]
    ports = _Ports(tmp_path / "m5.db", answer="waiting")
    ports.t = 10_000.0
    assert _run(ports, "add my anthropic key", run_id="11")["public"]["timed_out"]
    assert CL.resolve_provider(ports.db_path, "cloud")[1].startswith("No cloud provider is connected")


def test_forget_removes_the_key_on_the_host_and_the_model_is_the_owners_choice(tmp_path, monkeypatch):
    ports = _Ports(tmp_path / "m.db", answers={"secret_forget": {"ok": True, "name": "cloud:anthropic", "forgotten": True}})
    CL.accept_answer("7", {}, {"secret": "sk-ant-" + "z" * 40})
    _run(ports, "add my anthropic key")
    assert CL.model_for(ports.db_path, "anthropic") == "claude-sonnet-5-5"          # 10ba RF3: the retired claude-sonnet-4-5 is no default
    monkeypatch.setenv("OPENFIST_CLOUD_MODEL_ANTHROPIC", "claude-opus-4-1")
    assert CL.model_for(ports.db_path, "anthropic") == "claude-opus-4-1"
    out = _run(ports, "set the cloud model to claude-sonnet-4-5-20250929")
    assert out["ok"] and out["public"] == {"provider": "anthropic", "model": "claude-sonnet-4-5-20250929"}
    assert CL.model_for(ports.db_path, "anthropic") == "claude-sonnet-4-5-20250929"           # the spoken choice outranks the env
    gone = _run(ports, "forget my anthropic key")
    assert gone["ok"] and gone["public"] == {"connected": [], "forgotten": ["Anthropic"]} and "Nothing goes to the cloud any more" in gone["summary"]
    assert ports.calls[-1] == ("secret_forget", {"name": "cloud:anthropic"}) and CL.connected(ports.db_path) == []
    assert CL.status_line(ports.db_path).startswith("Cloud: not connected")


# ----------------------------------------------------------------------------- the call: one chokepoint, one ledger line
def test_a_cloud_call_goes_through_the_owner_lane_and_is_counted(tmp_path):
    ports = _Ports(tmp_path / "m.db", answers={"cloud_complete": {"ok": True, "text": "Paris.", "model": "claude-sonnet-5-5", "input_tokens": 12, "output_tokens": 3,
                                                                  "bytes_out": 1234, "bytes_in": 321, "provider": "anthropic", "stop": "end_turn"}})
    CL.set_connected(ports.db_path, "anthropic")
    msgs = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Capital of France?"}]
    res = asyncio.run(CL.chat(ports, "anthropic", msgs))
    assert res["message"] == {"role": "assistant", "content": "Paris."} and res["done"] and res["prompt_eval_count"] == 12 and res["eval_count"] == 3
    assert res["_openfist_provider"] == "cloud:anthropic" and res["_openfist_cloud"] == {"provider": "anthropic", "bytes_out": 1234, "bytes_in": 321}
    tool, args = ports.calls[-1]
    assert tool == "cloud_complete" and args["provider"] == "anthropic" and args["model"] == "claude-sonnet-5-5" and args["messages"] == msgs and args["max_tokens"] == 0
    e = ports.egress[-1]
    assert e["server"] == "api.anthropic.com" and e["allowed"] and e["bytes"] == 1234 and e["received"] == 321 and e["opt_in"] == "cloud:anthropic" and "owner asked" in e["reason"]
    st = CL.state(ports.db_path)["anthropic"]
    assert st["calls"] == 1 and st["bytes_out"] == 1234 and st["bytes_in"] == 321 and st["last_used_at"]
    assert "1 call(s), 1,234 B out, 321 B in" in CL.status_line(ports.db_path)
    assert CL.brief_line(ports.db_path) == "Cloud: Anthropic connected; 1 call(s) so far, 1,234 B sent -- only when you asked."
    # a failure is said, never answered locally in silence -- in words that name the cause and what to say (10ba RF3)
    ports.answers["cloud_complete"] = {"ok": False, "detail": "Anthropic said: overloaded"}
    with pytest.raises(CL.CloudLaneError, match="I couldn't use Anthropic for this: Anthropic is overloaded") as exc:
        asyncio.run(CL.chat(ports, "anthropic", msgs))
    assert exc.value.kind == "overloaded" and isinstance(exc.value, RuntimeError)
    assert not ports.egress[-1]["allowed"] and "last problem: Anthropic said: overloaded" in CL.status_line(ports.db_path)
    ports.fail = "host down: ConnectError"
    with pytest.raises(CL.CloudLaneError, match="could not reach api.anthropic.com"):
        asyncio.run(CL.chat(ports, "anthropic", msgs))
    assert CL.brief_line(tmp_path / "none.db") == ""


def test_the_ledger_line_says_what_left_and_never_the_prompt(tmp_path):
    db = str(tmp_path / "l.db")
    args = {"provider": "anthropic", "model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "my secret plans " * 10}], "max_tokens": 0}
    ledger.record_tool(db, "cloud_complete", args, {"ok": True, "tool": "cloud_complete", "result": {"ok": True, "text": "fine", "bytes_out": 2048, "bytes_in": 96}}, run_id="3")
    ledger.record_tool(db, "secret_store", {"name": "cloud:anthropic", "secret": "sk-ant-" + "q" * 40}, {"ok": True, "result": {"ok": True}}, run_id="3")
    rows = ledger.recent(db, hours=1)
    assert [r["action"] for r in rows] == ["secret_store", "cloud_complete"]
    cloud = [r for r in rows if r["action"] == "cloud_complete"][0]
    assert cloud["target"] == "anthropic/claude-sonnet-4-5" and cloud["summary"] == "ok, 2,048 B out, 96 B in"
    import sqlite3
    with sqlite_conn.connect(db) as conn:
        details = [r[0] for r in conn.execute("SELECT detail_json FROM ledger").fetchall()]
    blob = "\n".join(details)
    assert "my secret plans" not in blob and "<160 chars in 1 messages>" in blob and "sk-ant" not in blob and "***" in blob


# ----------------------------------------------------------------------------- the host module: the key, the providers
class _Provider:
    """api.anthropic.com / api.openai.com, faked at the transport: a models listing and one completion each."""
    def __init__(self):
        self.calls = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.host, request.url.path, dict(request.headers), request.content))
        key = request.headers.get("x-api-key") or request.headers.get("authorization", "").replace("Bearer ", "")
        if key not in ("sk-ant-GOOD" + "a" * 20, "sk-GOOD" + "b" * 20):
            return httpx.Response(401, json={"error": {"type": "authentication_error", "message": "invalid x-api-key"}})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})
        body = json.loads(request.content)
        if request.url.host == "api.anthropic.com":
            return httpx.Response(200, json={"model": body["model"], "content": [{"type": "text", "text": "Paris."}], "stop_reason": "end_turn", "usage": {"input_tokens": 9, "output_tokens": 2}})
        return httpx.Response(200, json={"model": body["model"], "choices": [{"message": {"role": "assistant", "content": "Paris!"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 9, "completion_tokens": 2}})


@pytest.fixture
def provider(monkeypatch):
    fake = _Provider()
    store = {}
    monkeypatch.setattr(CK.httpx, "request", lambda method, url, headers=None, json=None, timeout=None: httpx.Client(transport=httpx.MockTransport(fake.handle)).request(method, url, headers=headers, json=json))
    monkeypatch.setattr(CK, "store_secret", lambda prov, secret: store.__setitem__(prov, secret))
    monkeypatch.setattr(CK, "read_secret", lambda prov: store.get(prov))
    monkeypatch.setattr(CK, "forget_secret", lambda prov: store.pop(prov, None) is not None)
    fake.store = store
    return fake


def test_the_host_checks_the_key_with_the_provider_then_stores_it(provider):
    with pytest.raises(CK.CloudError) as exc:
        CK.handle("secret_store", {"name": "cloud:anthropic", "secret": "not-a-key"})
    assert exc.value.status == 400 and "does not look like" in str(exc.value)
    with pytest.raises(CK.CloudError) as exc:
        CK.handle("secret_store", {"name": "cloud:anthropic", "secret": "sk-ant-BAD" + "a" * 20})
    assert exc.value.status == 401 and "rejected the key" in str(exc.value) and provider.store == {}
    out = CK.handle("secret_store", {"name": "cloud:anthropic", "secret": "sk-ant-GOOD" + "a" * 20})
    assert out == {"ok": True, "name": "cloud:anthropic", "provider": "anthropic", "label": "Anthropic", "models": 2}
    assert provider.calls[-1][2] == "/v1/models" and provider.calls[-1][1] == "api.anthropic.com" and provider.calls[-1][3]["anthropic-version"] == "2023-06-01"
    assert CK.handle("secret_status", {"name": "cloud:anthropic"}) == {"ok": True, "name": "cloud:anthropic", "stored": True}
    assert CK.handle("secret_status", {"name": "cloud:openai"})["stored"] is False
    with pytest.raises(CK.CloudError) as exc:
        CK.handle("secret_status", {"name": "cloud:gemini"})
    assert exc.value.status == 400 and "unknown secret name" in str(exc.value)
    assert CK.handle("secret_forget", {"name": "cloud:anthropic"}) == {"ok": True, "name": "cloud:anthropic", "forgotten": True}
    assert CK.handle("secret_forget", {"name": "cloud:anthropic"})["forgotten"] is False


def test_the_host_completes_through_each_provider_and_counts_the_bytes(provider):
    CK.handle("secret_store", {"name": "cloud:anthropic", "secret": "sk-ant-GOOD" + "a" * 20})
    CK.handle("secret_store", {"name": "openai", "secret": "sk-GOOD" + "b" * 20})
    msgs = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Capital of France?"}]
    out = CK.handle("cloud_complete", {"provider": "anthropic", "model": "claude-sonnet-4-5", "messages": msgs})
    assert out["ok"] and out["text"] == "Paris." and out["model"] == "claude-sonnet-4-5" and out["input_tokens"] == 9 and out["output_tokens"] == 2 and out["stop"] == "end_turn"
    assert out["bytes_out"] > 50 and out["bytes_in"] > 50 and out["provider"] == "anthropic"
    body = json.loads(provider.calls[-1][4])
    assert body["system"] == "Be brief." and body["messages"] == [{"role": "user", "content": "Capital of France?"}] and body["max_tokens"] == CK.MAX_TOKENS
    assert provider.calls[-1][2] == "/v1/messages"
    out = CK.handle("cloud_complete", {"provider": "cloud:openai", "model": "gpt-5", "messages": msgs, "max_tokens": 50})
    assert out["text"] == "Paris!" and out["stop"] == "stop" and provider.calls[-1][1] == "api.openai.com" and provider.calls[-1][2] == "/v1/chat/completions"
    assert json.loads(provider.calls[-1][4])["max_tokens"] == 50 and json.loads(provider.calls[-1][4])["messages"][0]["role"] == "system"
    provider.store["anthropic"] = "sk-ant-REVOKED" + "c" * 20
    with pytest.raises(CK.CloudError) as exc:
        CK.handle("cloud_complete", {"provider": "anthropic", "model": "m", "messages": msgs})
    assert exc.value.status == 401 and "rejected the stored key" in str(exc.value) and "sk-ant" not in str(exc.value)
    provider.store.clear()
    with pytest.raises(CK.CloudError) as exc:
        CK.handle("cloud_complete", {"provider": "anthropic", "model": "m", "messages": msgs})
    assert exc.value.status == 409 and 'say "add my anthropic key"' in str(exc.value)
    for bad in ({"provider": "anthropic", "messages": msgs}, {"provider": "anthropic", "model": "m"}):
        with pytest.raises(CK.CloudError):
            CK.handle("cloud_complete", bad)


def test_a_key_never_rides_in_an_error():
    assert CK.sanitize("rejected sk-ant-api03-" + "x" * 40 + " at once") == "rejected <key> at once"
    assert str(CK.CloudError("Bearer sk-" + "y" * 48 + " expired")) == "Bearer <key> expired"
    assert CK.looks_like_key("anthropic", "sk-ant-" + "a" * 30) and not CK.looks_like_key("anthropic", "sk-" + "a" * 30)
    assert CK.looks_like_key("openai", "sk-proj-" + "a" * 30) and not CK.looks_like_key("openai", "abc")


# ----------------------------------------------------------------------------- wired: the lane is the owner's, at every hop
def test_the_lane_is_wired_at_the_chokepoint_and_never_a_planners():
    assert "import cloud_lane\n" in MAIN and "COPY cloud_lane.py" in DOCKERFILE
    assert '"__cloud__": cloud_lane.run_step' in MAIN and '"secret": cloud_lane.accept_answer' in MAIN
    assert "cloud_lane.compile_cloud(_og, host_tools_set)" in MAIN
    # the owner-lane tools are refused at the one chokepoint unless the call came through cloud_lane's door
    assert '_OWNER_LANE_TOOLS = {"secret_store", "secret_forget", "secret_status", "cloud_complete",' in MAIN
    chk = MAIN[MAIN.index("async def runner_execute_tool("):MAIN.index("async def runner_execute_tool(") + 3000]
    assert 'if safe_tool in _OWNER_LANE_TOOLS and not get_observability_context().get("owner_lane"):' in chk and '"refused": "owner_lane"' in chk
    assert "credential_gate.scrub(dict(args or {}))" in chk                                         # a refusal never echoes a key
    door = MAIN[MAIN.index("async def owner_lane_execute_tool("):MAIN.index("async def owner_lane_execute_tool(") + 600]
    assert "with observability_scope(owner_lane=True):" in door and "return await runner_execute_tool(tool, args, timeout_seconds)" in door
    assert "execute_owner_tool=owner_lane_execute_tool" in MAIN   # 11da appended execute_on_machine after it
    # the planner's tool list never carries them
    assert "secret_store" not in MAIN[MAIN.index("ALWAYS_AVAILABLE_HOST_TOOLS = ("):MAIN.index("ALWAYS_AVAILABLE_HOST_TOOLS = (") + 300]
    # per request: the lane is read off the run's context by the two model chokepoints
    for fn in ("async def provider_chat(", "async def provider_generate("):
        body = MAIN[MAIN.index(fn):MAIN.index(fn) + 900]
        # 11fs D2: the lane is read through claude_offer.lane (his words, or an offer he allowed within the budget)
        assert '_cloud = claude_offer.lane(get_observability_context(), str(get_memory_db_path()))' in body and "cloud_lane.chat(owner_ports(), str(_cloud)" in body
    run = MAIN[MAIN.index("goal, _cloud_want = cloud_lane.split_request(goal)"):MAIN.index("goal, _cloud_want = cloud_lane.split_request(goal)") + 1700]   # 10au D3R: the unattended line sits between
    assert 'if str(getattr(payload, "conversation_id", "") or "") == "channel":' in run and "cloud_lane.NOT_FROM_PHONE" in run      # not from the phone
    assert "cloud_lane.resolve_provider(str(get_memory_db_path()), _cloud_want)" in run
    assert "set_observability_context_fields(cloud=_cloud or None, machine=_machine or None" in MAIN   # 11da rides along
    # the brief carries it; the ledger counts it
    assert "cloud_lane.brief_line(db_path)" in BRIEF and 'str(b.get("cloud") or "")' in BRIEF
    assert '"secret_store", "secret_forget", "cloud_complete"' in io.open(REPO / "openfist-service" / "ledger.py", encoding="utf-8").read()


def test_the_host_and_runner_carry_the_four_tools_and_the_key_is_never_in_env():
    for t in CK.TOOLS:
        assert f'"{t}"' in HOST and f'"{t}"' in RUNNER
    assert "import cloud_keys" in HOST and "if tool in cloud_keys.TOOLS:" in HOST
    block = HOST[HOST.index('"desktop_assist": {'):HOST.index('"file_crud": {')]
    for t in CK.TOOLS:
        assert f'"{t}",' in block, t
    assert 'OWNER_LANE_HOST_TOOLS = {"secret_store", "secret_forget", "secret_status", "cloud_complete"}' in RUNNER
    assert "ALLOWED_HOST_TOOLS = parse_allowed_host_tools() | ALWAYS_ALLOWED_HOST_TOOLS | OWNER_LANE_HOST_TOOLS" in RUNNER
    assert "secret_store" not in RUNNER[RUNNER.index("ALWAYS_ALLOWED_HOST_TOOLS = {"):RUNNER.index("ALWAYS_ALLOWED_HOST_TOOLS = {") + 200]   # never planner-visible
    assert "api.anthropic.com" not in MAIN[MAIN.index("import cloud_lane"):MAIN.index("import cloud_lane") + 200]
    assert not re.search(r"^OPENFIST_CLOUD[A-Z_]*KEY", ENV_EXAMPLE, re.M) and "OPENFIST_CLOUD_MODEL_ANTHROPIC" in ENV_EXAMPLE
    assert 'args.get("secret")' in io.open(REPO / "host-control-agent" / "cloud_keys.py", encoding="utf-8").read()


def test_workflow_registry_knows_the_lane():
    import workflow_registry
    assert "cloud.manage" in workflow_registry.HOST_WORKFLOW_REGISTRY


def test_an_owner_phrase_is_never_small_talk():
    import openfist_main as mod
    assert mod.compile_owner_workflow("is the cloud connected", set())["workflow"] == "cloud.manage"
    assert mod.compile_owner_workflow("add my anthropic key", set())["workflow"] == "cloud.manage"
