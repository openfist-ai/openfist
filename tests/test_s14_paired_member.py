"""11fj.12 -- wishlist S14: a fleet member obeys, from the network, only the signed key it gave its paired stack.

Threat (wishlist Part 3): a rogue "stack" commanding a member. Before: the member gave the stack its MASTER key at
pairing, and any holder of it could command the member from anywhere on the LAN. Now the member mints a scoped key
for that stack (install.py --join), the runner SIGNS every call made with it (the key never travels), and the paired
member refuses from the network its master key, any other key, and any unsigned key. The owner at the member's own
keyboard (loopback) keeps everything.
"""
import io
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-runner"))
import key_store  # noqa: E402
import signing  # noqa: E402

HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
INSTALL = io.open(REPO / "scripts" / "install.py", encoding="utf-8").read()


def test_the_runners_signature_is_the_one_the_member_checks(tmp_path):
    import runner_main  # noqa: PLC0415
    store = key_store.Store(tmp_path / "keys.json")
    key, rec = store.create(name="stack https://desk-pc:8443/", tools=["*"], roots=["/"], owner_words=True, days=3650)
    body = json.dumps({"tool": "screenshot", "args": {}}).encode()
    headers = runner_main.sign_member_call(key, "POST", "/control", body, now=1_000_000.0, nonce="ab" * 16)
    assert set(headers) == {"X-Openfist-Key-Id", "X-Openfist-Timestamp", "X-Openfist-Nonce", "X-Openfist-Signature"} and key not in json.dumps(headers)
    assert headers == signing.sign_with_key(key, "POST", "/control", body, now=1_000_000.0, nonce="ab" * 16)
    verifier = signing.Verifier()
    who, why = verifier.check({k.lower(): v for k, v in headers.items()}, "POST", "/control", body, store.signing_secret, now=1_000_000.0)
    assert who == rec["id"] and why == ""
    again, why2 = verifier.check({k.lower(): v for k, v in headers.items()}, "POST", "/control", body, store.signing_secret, now=1_000_001.0)
    assert again is None and "replay" in why2.lower() or "seen" in why2.lower()


def test_a_paired_member_refuses_everything_but_its_stacks_key_from_the_network(monkeypatch):
    import importlib  # noqa: PLC0415
    src = HOST[HOST.index("def paired_stack_key_id("):HOST.index("def identify_key(")]
    ns = {"os": __import__("os"), "Any": object, "front_door": importlib.import_module("front_door")}
    exec(src, ns)                      # the agent's own two functions, run as written
    monkeypatch.setenv("OPENFIST_FLEET_STACK", "https://desk-pc:8443/")
    monkeypatch.setenv("OPENFIST_FLEET_STACK_KEY_ID", "a1b2c3")
    master, theirs = key_store.MASTER, key_store.Identity(id="a1b2c3", name="stack", master=False)
    other = key_store.Identity(id="ffffff", name="Claude - GameProject", master=False)
    assert "obeys only the signed key it gave that stack" in ns["paired_member_refusal"](master, "192.168.1.20")
    assert ns["paired_member_refusal"](other, "192.168.1.20") and ns["paired_member_refusal"](theirs, "192.168.1.20") == ""
    assert ns["paired_member_refusal"](master, "127.0.0.1") == "", "the owner at this machine keeps his master key"
    monkeypatch.delenv("OPENFIST_FLEET_STACK_KEY_ID")
    assert ns["paired_member_refusal"](master, "192.168.1.20") == "", "an unpaired agent is unchanged"


def test_wired_in_the_agent_the_runner_and_the_installer():
    assert "_paired = paired_member_refusal(ident, src)" in HOST
    assert "or bool(paired_stack_key_id())" in HOST, "a paired member takes only signed requests from the network"
    runner = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
    assert 'headers.update(sign_member_call(api_key, "POST", "/control", raw_body))' in runner
    assert "content=raw_body" in runner, "the bytes signed are the bytes sent"
    assert "stack_key, stack_key_id = mint_stack_key(front, profile, report)" in INSTALL
    assert 'updates["OPENFIST_FLEET_STACK_KEY_ID"] = stack_key_id' in INSTALL
    assert 'elevate=profile == "admin_destructive"' in INSTALL and "owner_words=True" in INSTALL
