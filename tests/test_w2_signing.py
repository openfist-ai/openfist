"""Wishlist W2.6 (REQUIREMENTS 11eh): signed requests -- a replayed nonce, a stale timestamp and a tampered body are each
a 401, and the key never crosses the network. End to end in tests/integration/test_host_agent_live.py."""
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import key_store as K  # noqa: E402
import signing as S  # noqa: E402

HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
CLIENT = io.open(REPO / "host-control-agent" / "openfist_client.py", encoding="utf-8").read()


def _h(headers):
    return {k.lower(): v for k, v in headers.items()}


def test_a_good_signature_passes_once_and_a_replay_is_refused():
    key = "the-master-key"
    v = S.Verifier()
    h = _h(S.sign_with_key(key, "POST", "/control", b'{"tool":"job_list"}', now=1000.0))
    secret_for = lambda kid: S.signing_secret(key) if kid == "master" else None
    assert v.check(h, "POST", "/control", b'{"tool":"job_list"}', secret_for, now=1010.0) == ("master", "")
    assert v.check(h, "POST", "/control", b'{"tool":"job_list"}', secret_for, now=1011.0)[1] == "this nonce was already used (a replay)"


def test_a_stale_clock_a_tampered_body_or_path_and_a_wrong_key_are_refused():
    key = "the-master-key"
    secret_for = lambda kid: S.signing_secret(key) if kid == "master" else None
    body = b'{"tool":"job_list"}'
    assert "s from this machine's clock" in S.Verifier().check(_h(S.sign_with_key(key, "POST", "/control", body, now=1000.0)),
                                                              "POST", "/control", body, secret_for, now=1100.0)[1]
    h = _h(S.sign_with_key(key, "POST", "/control", body, now=1000.0))
    assert S.Verifier().check(h, "POST", "/control", b'{"tool":"run_script"}', secret_for, now=1000.0)[1] == "the signature does not match this request"
    assert S.Verifier().check(h, "POST", "/control?x=1", body, secret_for, now=1000.0)[1] == "the signature does not match this request"
    bad = _h(S.sign_with_key("a-different-key", "POST", "/control", body, now=1000.0))
    assert S.Verifier().check(bad, "POST", "/control", body, secret_for, now=1000.0)[0] is None
    assert S.Verifier().check({}, "POST", "/control", body, secret_for)[0] is None


def test_a_scoped_key_signs_with_its_own_id_and_the_store_holds_its_signing_secret(tmp_path):
    store = K.Store(tmp_path / "keys.json")
    key, rec = store.create(name="signer", tools=["job_list"], roots=[])
    h = _h(S.sign_with_key(key, "GET", "/tools", b""))
    assert h["x-openfist-key-id"] == rec["id"] and key not in str(h)
    assert S.Verifier().check(h, "GET", "/tools", b"", store.signing_secret) == (rec["id"], "")
    assert "sign" not in store.list()[0]                                                   # never listed
    store.revoke(rec["id"])
    assert store.signing_secret(rec["id"]) is None                                          # a revoked key cannot sign


def test_the_agent_verifies_before_anything_and_names_the_auth_on_every_line():
    mw = HOST[HOST.index("async def front_door_middleware("):HOST.index("def capture_screenshot_image(")]
    assert mw.index("SIGNATURES.check(") < mw.index("front_door.decide(")
    assert "auth={getattr(request.state, 'auth', 'none')}" in mw and "OPENFIST_HOST_REQUIRE_SIGNED" in HOST
    assert "import signing" in CLIENT and "urllib.request" in CLIENT and "import requests" not in CLIENT   # stdlib only



# --------------------------------------------------------------------------- the client's `check` (a running agent, end to end)
import openfist_client as C  # noqa: E402


class _Fake(C.Client):
    """Answers by path; an exception is raised, a callable is called with the body."""

    def __init__(self, answers):
        super().__init__("http://fake", "k", sign=False)
        self.answers, self.seen = answers, []

    def request(self, method, path, body=None):
        self.seen.append((method, path, (body or {}).get("tool") or (body or {}).get("method")))
        a = self.answers[path]
        if isinstance(a, Exception):
            raise a
        return a(body) if callable(a) else a


def _mcp(body):
    return {"result": {"protocolVersion": "2026-07-28"}} if body["method"] == "initialize" else {"result": {"tools": []}}


def test_check_skips_what_the_key_may_not_call_and_passes_the_rest():
    fake = _Fake({"/health": {"status": "ok", "agent_boot": {"id": "b"}}, "/health/detail": C.AgentError(403, {"detail": "master"}),
                  "/tools": {"tools": []}, "/mcp": _mcp})
    ck = C.run_check(fake, say=lambda _line: None)
    got = {name: state for name, state, _ in ck.results}
    assert got == {"health": "ok", "game check": "ok", "tools": "ok", "job runs": "skip", "job exit code": "skip", "job kill": "skip",
                   "holds + presence": "skip", "file plane": "skip", "changeset": "skip", "service": "skip", "look": "skip", "shell": "skip", "mcp": "ok"}
    assert not ck.failed() and not any(tool for _, _, tool in fake.seen if tool and tool.startswith(("job_", "file_")))


def test_check_reports_a_failed_step_keeps_going_and_main_exits_1(monkeypatch, capsys):
    fake = _Fake({"/health": C.AgentError(503, {"detail": "down"}), "/tools": {"tools": []}, "/mcp": _mcp})
    monkeypatch.setattr(C, "Client", lambda url, key, sign=True: fake)
    assert C.main(["--key", "k", "check"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  health" in out and "HTTP 503" in out and "ok    mcp" in out
    assert "failed: health" in out.splitlines()[-1]


def test_check_never_deletes_what_it_did_not_make():
    """It deletes one file it wrote (named for this run) and kills only jobs it started: no path or id comes from outside."""
    body = CLIENT.split("def run_check", 1)[1].split("def main", 1)[0]
    assert body.count('"delete": True') == 2 and 'f"check-{ck.nonce}.txt"' in body and 'f"cs-{ck.nonce}.txt"' in body
    assert body.count('ck.r("job_kill"') == 1 and "job = ck.job(" in body.split('ck.r("job_kill"')[0].rsplit("def kill", 1)[1]
