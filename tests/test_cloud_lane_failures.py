"""10ba RF3 -- the cloud lane's failures are answers, and a retired model replaces itself once.

Found live 2026-12-09 (run 649): the API lane's default model (claude-sonnet-4-5) had been retired on 2026-11-30;
the host's `cloud_complete` came back 502 with Anthropic's "not found ... retired", the lane raised, and the run ended
as an HTTP 500 with no answer. Fixed by class: every provider failure (retired or unknown model, the key, the budget,
a rate limit, overload, size, the network, a refusal inside OpenFist) comes back as a plain reply that names the
cause and what to say; a model the provider no longer serves falls back once (the host to the newest active model of
its line, else the service to its current default), is stored, gets a ledger line, and the answer says so.
"""
import asyncio
import io
import json
import re
import sqlite3
import sqlite_conn
import sys
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import cloud_lane as CL  # noqa: E402
import cloud_keys as CK  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
LANE = io.open(REPO / "openfist-service" / "cloud_lane.py", encoding="utf-8").read()
ENV_EXAMPLE = io.open(REPO / ".env.example", encoding="utf-8").read()
MSGS = [{"role": "user", "content": "Capital of France?"}]


class _Ports:
    """The service's owner ports, faked: the host answers per model, the way the runner hands a host error back."""
    def __init__(self, db, by_model=None, fail=""):
        self.db_path = str(db)
        self.by_model = by_model or {}
        self.calls, self.egress = [], []
        self.fail = fail

    def record_egress(self, **fields):
        self.egress.append(fields)

    async def execute_owner_tool(self, tool, args, timeout_seconds=30):
        self.calls.append((tool, dict(args)))
        if self.fail:
            raise RuntimeError(self.fail)
        reply = self.by_model.get(args.get("model"), {"error": "HTTP 502", "detail": "Anthropic said: no such fake"})
        if "text" in reply:
            return {"ok": True, "tool": tool, "result": {"ok": True, "result": dict(reply)}}
        return {"ok": False, "tool": tool, "error": reply.get("error", "HTTP 502"), "result": {"detail": reply["detail"]}}


def _ok(model, **extra):
    return {"ok": True, "text": "Paris.", "model": model, "input_tokens": 9, "output_tokens": 2, "bytes_out": 100, "bytes_in": 50, **extra}


RETIRED = "Anthropic said: model: claude-sonnet-4-5 was not found. It was retired on 2026-11-30. See the deprecations page (HTTP 404 not_found_error)"
RETIRED_OLD_HOST = "Anthropic said: model: claude-sonnet-4-5 was not found. It was retired on 2026-11-30. See the deprecations page"


# ----------------------------------------------------------------------------- every failure shape has a kind and a reply
@pytest.mark.parametrize("text,kind,says", [
    (RETIRED, "model_retired", 'Say "set the cloud model to <name>"'),
    (RETIRED_OLD_HOST, "model_retired", "retired"),
    ("Anthropic said: model: claude-nonesuch (HTTP 404 not_found_error)", "model_unknown", 'Say "set the cloud model to claude-sonnet-5-5"'),
    ("Anthropic said: model: claude-nonesuch", "model_unknown", "does not know the model"),
    ("OpenAI said: The model `gpt-9` does not exist or you do not have access to it. (HTTP 404 model_not_found)", "model_unknown", "does not know"),
    ("Anthropic rejected the stored key (invalid x-api-key (HTTP 401 authentication_error)); say \"forget my anthropic key\" and add it again",
     "auth", 'Say "forget my anthropic key", then "add my anthropic key"'),
    ("no Anthropic key is stored on this host; say \"add my anthropic key\" in OpenFist first", "no_key", 'Say "add my anthropic key"'),
    ("Anthropic said: Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or purchase credits. "
     "(HTTP 400 invalid_request_error)", "budget", "out of credit or at its spending limit"),
    ("Anthropic said: You have reached your specified API usage limits. (HTTP 400 invalid_request_error)", "budget", "Add credit or raise the limit"),
    ("Anthropic said: This request would exceed the rate limit for your organization (HTTP 429 rate_limit_error)", "rate_limit", "Wait a minute"),
    ("Anthropic said: Overloaded (HTTP 529 overloaded_error)", "overloaded", "Ask again in a minute"),
    ("Anthropic said: Internal server error (HTTP 500 api_error)", "overloaded", "on their side"),
    ("Anthropic said: prompt is too long: 250000 tokens > 200000 maximum (HTTP 400 invalid_request_error)", "too_large", "smaller piece"),
    ("Anthropic unreachable: ConnectError", "unreachable", "could not reach api.anthropic.com"),
    ("Client error '403 Forbidden' for url 'http://openfist-runner:8090/tool'", "refused", "OpenFist's fault, not your request"),
    ("something nobody planned for", "other", "Ask again"),
])
def test_each_failure_shape_is_named_with_what_to_say(text, kind, says):
    assert CL.failure_kind(text) == kind
    reply = CL.failure_reply(kind, "anthropic", "claude-nonesuch" if "nonesuch" in text else "claude-sonnet-4-5", text)
    assert reply.startswith("I couldn't use Anthropic for this: ") and says in reply
    assert "Traceback" not in reply and "HTTP 5" not in reply and "sk-ant" not in reply
    assert set(CL.FAILURE_KINDS) >= {kind}


def test_every_kind_has_its_own_reply():
    replies = {k: CL.failure_reply(k, "anthropic", "m", "detail") for k in CL.FAILURE_KINDS}
    assert len(set(replies.values())) == len(CL.FAILURE_KINDS)


# ----------------------------------------------------------------------------- a retired model falls back once, stored, said
def test_a_retired_model_falls_back_to_the_current_default_once_and_says_so(tmp_path):
    ports = _Ports(tmp_path / "m.db", by_model={"claude-sonnet-4-5": {"detail": RETIRED}, "claude-sonnet-5-5": _ok("claude-sonnet-5-5")})
    CL.set_connected(ports.db_path, "anthropic")
    CL.set_model(ports.db_path, "anthropic", "claude-sonnet-4-5")        # his old choice, since retired
    res = asyncio.run(CL.chat(ports, "anthropic", MSGS, run_id="77"))
    assert res["message"]["content"] == "Paris."
    assert [a["model"] for _, a in ports.calls] == ["claude-sonnet-4-5", "claude-sonnet-5-5"]   # once, no loop
    assert CL.model_for(ports.db_path, "anthropic") == "claude-sonnet-5-5"                      # stored: the next call goes straight there
    with sqlite_conn.connect(ports.db_path) as conn:
        row = conn.execute("SELECT run_id, source, action, target, ok, summary FROM ledger WHERE action='cloud.model'").fetchone()
    assert row[:5] == ("77", "cloud", "cloud.model", "anthropic/claude-sonnet-5-5", 1) and "no longer serves claude-sonnet-4-5" in row[5]
    assert [e["allowed"] for e in ports.egress] == [False, True]                                 # both calls are egress lines
    text = CL.with_notice("Paris is the capital.", "77")
    assert text.startswith("Paris is the capital.\n\nNote: Anthropic no longer serves claude-sonnet-4-5, so I switched the cloud model to claude-sonnet-5-5.")
    assert CL.with_notice("again", "77") == "again"                                            # said once
    ports.calls.clear()
    asyncio.run(CL.chat(ports, "anthropic", MSGS, run_id="78"))
    assert [a["model"] for _, a in ports.calls] == ["claude-sonnet-5-5"] and CL.take_notice("78") == ""


def test_when_the_default_fails_too_the_reply_says_both(tmp_path):
    ports = _Ports(tmp_path / "m.db", by_model={"claude-opus-4-1": {"detail": RETIRED.replace("claude-sonnet-4-5", "claude-opus-4-1")},
                                                "claude-sonnet-5-5": {"detail": "Anthropic said: Overloaded (HTTP 529 overloaded_error)"}})
    CL.set_model(ports.db_path, "anthropic", "claude-opus-4-1")
    with pytest.raises(CL.CloudLaneError) as exc:
        asyncio.run(CL.chat(ports, "anthropic", MSGS, run_id="5"))
    assert exc.value.kind == "overloaded" and "I also tried the current default, claude-sonnet-5-5" in exc.value.owner_reply
    assert CL.model_for(ports.db_path, "anthropic") == "claude-opus-4-1" and CL.take_notice("5") == ""   # nothing adopted
    assert len(ports.calls) == 2


def test_a_retired_default_with_no_replacement_tells_him_what_to_say(tmp_path):
    ports = _Ports(tmp_path / "m.db", by_model={"claude-sonnet-5-5": {"detail": RETIRED.replace("claude-sonnet-4-5", "claude-sonnet-5-5")}})
    with pytest.raises(CL.CloudLaneError) as exc:
        asyncio.run(CL.chat(ports, "anthropic", MSGS))
    assert exc.value.kind == "model_retired" and 'Say "set the cloud model to <name>"' in exc.value.owner_reply
    assert len(ports.calls) == 1                                                                  # the default is not retried against itself


def test_the_hosts_newest_of_the_line_is_adopted_and_said(tmp_path):
    ports = _Ports(tmp_path / "m.db", by_model={"claude-sonnet-5-5": _ok("claude-sonnet-6", fallback_from="claude-sonnet-5-5")})
    res = asyncio.run(CL.chat(ports, "anthropic", MSGS, run_id="9"))
    assert res["message"]["content"] == "Paris." and CL.model_for(ports.db_path, "anthropic") == "claude-sonnet-6"
    assert "switched the cloud model to claude-sonnet-6" in CL.take_notice("9") and ports.egress[-1]["allowed"]


def test_the_host_unreachable_is_a_reply_not_a_crash(tmp_path):
    ports = _Ports(tmp_path / "m.db", fail="Server error '502 Bad Gateway' for url 'http://openfist-runner:8090/tool'")
    with pytest.raises(CL.CloudLaneError) as exc:
        asyncio.run(CL.chat(ports, "anthropic", MSGS))
    assert exc.value.owner_reply.startswith("I couldn't use Anthropic for this:") and exc.value.kind in CL.FAILURE_KINDS


# ----------------------------------------------------------------------------- the host: the provider's own list picks the replacement
class _Anthropic:
    def __init__(self, retired=("claude-sonnet-4-5",), listing=None, models_status=200):
        self.retired, self.calls, self.models_status = set(retired), [], models_status
        self.listing = listing if listing is not None else [
            {"id": "claude-opus-5-5", "line": "opus", "lifecycle": "active", "created_at": "2026-09-21T00:00:00Z"},
            {"id": "claude-sonnet-5-5", "line": "sonnet", "lifecycle": "active", "created_at": "2026-09-20T00:00:00Z"},
            {"id": "claude-haiku-5-5", "line": "haiku", "lifecycle": "active", "created_at": "2026-09-19T00:00:00Z"},
            {"id": "claude-sonnet-5", "line": "sonnet", "lifecycle": "active", "created_at": "2026-03-01T00:00:00Z"},
            {"id": "claude-opus-4-5-20251101", "line": "opus", "lifecycle": "deprecated", "created_at": "2026-11-01T00:00:00Z"},
        ]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path, request.content))
        if request.url.path == "/v1/models":
            return httpx.Response(self.models_status, json={"data": self.listing})
        body = json.loads(request.content)
        if body["model"] in self.retired or body["model"] == "claude-nonesuch":
            msg = f"model: {body['model']}" + (" was not found. It was retired on 2026-11-30." if body["model"] in self.retired else "")
            return httpx.Response(404, json={"type": "error", "error": {"type": "not_found_error", "message": msg}})
        if body["model"] == "claude-rate":
            return httpx.Response(429, json={"type": "error", "error": {"type": "rate_limit_error", "message": "Number of requests exceeded your rate limit"}})
        return httpx.Response(200, json={"model": body["model"], "content": [{"type": "text", "text": "Paris."}], "stop_reason": "end_turn",
                                         "usage": {"input_tokens": 9, "output_tokens": 2}})


@pytest.fixture
def anthropic(monkeypatch):
    fake = _Anthropic()
    monkeypatch.setattr(CK.httpx, "request", lambda method, url, headers=None, json=None, timeout=None:
                        httpx.Client(transport=httpx.MockTransport(fake.handle)).request(method, url, headers=headers, json=json))
    monkeypatch.setattr(CK, "read_secret", lambda prov: "sk-ant-GOOD" + "a" * 20)
    return fake


def test_the_host_retries_a_retired_model_once_with_the_newest_of_its_line(anthropic):
    out = CK.handle("cloud_complete", {"provider": "anthropic", "model": "claude-sonnet-4-5", "messages": MSGS})
    assert out["ok"] and out["text"] == "Paris." and out["model"] == "claude-sonnet-5-5" and out["fallback_from"] == "claude-sonnet-4-5"
    assert [c[1] for c in anthropic.calls] == ["/v1/messages", "/v1/models", "/v1/messages"]
    assert json.loads(anthropic.calls[-1][2])["model"] == "claude-sonnet-5-5"
    # the dated old ids name their line too; a deprecated model is never picked
    assert CK._family("claude-3-7-sonnet-20250219", ["sonnet", "opus", "haiku"]) == "sonnet"
    anthropic.retired.add("claude-opus-4-1")
    assert CK.handle("cloud_complete", {"provider": "anthropic", "model": "claude-opus-4-1", "messages": MSGS})["model"] == "claude-opus-5-5"


def test_the_host_says_the_status_and_type_when_there_is_no_replacement(anthropic):
    with pytest.raises(CK.CloudError) as exc:
        CK.handle("cloud_complete", {"provider": "anthropic", "model": "claude-nonesuch", "messages": MSGS})
    assert "(HTTP 404 not_found_error)" in str(exc.value) and CL.failure_kind(str(exc.value)) == "model_unknown"
    with pytest.raises(CK.CloudError) as exc:
        CK.handle("cloud_complete", {"provider": "anthropic", "model": "claude-rate", "messages": MSGS})
    assert "(HTTP 429 rate_limit_error)" in str(exc.value) and CL.failure_kind(str(exc.value)) == "rate_limit"
    anthropic.listing = [{"id": "claude-haiku-5-5", "line": "haiku", "lifecycle": "active"}]   # no sonnet left
    with pytest.raises(CK.CloudError) as exc:
        CK.handle("cloud_complete", {"provider": "anthropic", "model": "claude-sonnet-4-5", "messages": MSGS})
    assert CL.failure_kind(str(exc.value)) == "model_retired"
    anthropic.models_status = 500                                                               # the listing itself failing changes nothing else
    with pytest.raises(CK.CloudError):
        CK.handle("cloud_complete", {"provider": "anthropic", "model": "claude-sonnet-4-5", "messages": MSGS})
    assert CK.newest_like("openai", "k", "gpt-4") == ""                                          # no lines there: the service's default decides


# ----------------------------------------------------------------------------- wired: one door for the run's answer
def test_a_lane_failure_is_the_runs_answer_never_a_500():
    start = MAIN.index("async def run_agent(payload: AgentRequest)")
    end = MAIN.index("\ndef parse_args()", start)
    body = MAIN[start:end]
    tail = body[body.rindex("    except Exception as exc:  # pylint: disable=broad-except"):]
    assert 'if getattr(exc, "owner_reply", ""):' in tail and "final_response = str(getattr(exc, \"owner_reply\"))" in tail
    assert tail.index("return build_response()") < tail.index("        raise\n")
    assert "final_response = cloud_lane.with_notice(strip_internal_lines_from_user_text(final_response, run_id=run_id), run_id)" in body
    # both model chokepoints tell the lane which run it is in (the notice and the ledger line carry it)
    assert MAIN.count('run_id=get_observability_context().get("run_id") or "")') >= 2


def test_the_lane_raises_only_its_own_error():
    chat = LANE[LANE.index("async def chat("):LANE.index("def brief_line(")]
    assert "raise RuntimeError" not in chat and "raise CloudLaneError(" in chat


def test_the_default_is_current_and_the_example_says_the_same():
    assert CL.DEFAULT_MODELS["anthropic"] == "claude-sonnet-5-5"
    assert f"#OPENFIST_CLOUD_MODEL_ANTHROPIC={CL.DEFAULT_MODELS['anthropic']}\n" in ENV_EXAMPLE
    assert f"#OPENFIST_CLOUD_MODEL_OPENAI={CL.DEFAULT_MODELS['openai']}\n" in ENV_EXAMPLE


def test_the_ledger_line_finds_the_byte_counts_in_the_runners_real_reply(tmp_path):
    """Run 652 (live, 2026-12-09): three good calls filed as "ok, 0 B out, 0 B in" -- the runner's reply wraps the host's
    reply, which wraps the tool's, and the ledger read one level too shallow."""
    import ledger
    db = str(tmp_path / "l.db")
    args = {"provider": "anthropic", "model": "claude-sonnet-5-5", "messages": MSGS, "max_tokens": 0}
    runner_reply = {"ok": True, "tool": "cloud_complete", "result": {"ok": True, "tool": "cloud_complete", "agent_boot": {"id": "x"},
                                                                    "result": {"ok": True, "text": "Green.", "bytes_out": 1400, "bytes_in": 610}}}
    ledger.record_tool(db, "cloud_complete", args, runner_reply, run_id="652")
    ledger.record_tool(db, "cloud_complete", args, {"ok": True, "result": {"ok": True, "text": "x", "bytes_out": 7, "bytes_in": 3}}, run_id="653")
    rows = {r["run_id"]: r["summary"] for r in ledger.recent(db, hours=1)}
    assert rows == {"652": "ok, 1,400 B out, 610 B in", "653": "ok, 7 B out, 3 B in"}
