"""Wishlist W2.5 (REQUIREMENTS 11eg): scoped keys -- privilege is a property of the key, not a header (S6, F11).

"Done means": a scoped key's out-of-list tool is a 403 naming it; a write outside its roots is a 403; its scripts run
as a standard user; an expired key is a 401. End to end in tests/integration/test_host_agent_live.py.
"""
import io
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import key_store as K  # noqa: E402

HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()


def test_a_key_is_shown_once_stored_as_a_salted_hash_and_identified_in_constant_time(tmp_path):
    store = K.Store(tmp_path / "keys.json")
    key, rec = store.create(name="Claude -- GameProject", tools=["job_*", "file_get"], roots=["E:/source/GameProject"])
    raw = (tmp_path / "keys.json").read_text()
    assert key.startswith(f"ofk_{rec['id']}_") and key.split("_", 2)[2] not in raw and "hash" not in rec
    ident, why = store.identify(key)
    assert ident is not None and not ident.master and ident.elevate is False and ident.owner_words is False and why == ""
    assert store.identify(key[:-1] + ("A" if key[-1] != "A" else "B"))[0] is None
    assert store.identify("not-a-scoped-key") == (None, "not a scoped key")
    assert "hmac.compare_digest" in (REPO / "host-control-agent" / "key_store.py").read_text()


def test_expiry_revocation_and_rate(tmp_path):
    store = K.Store(tmp_path / "keys.json")
    key, rec = store.create(name="short", tools=["*"], roots=[], days=1, rate=3, now=1000.0)
    assert store.identify(key, now=1000.0 + 3600)[0] is not None
    assert store.identify(key, now=1000.0 + 2 * 86400) == (None, f"key {rec['id']} expired")
    ident = store.identify(key, now=1001.0)[0]
    assert [store.over_rate(ident, now=2000.0 + i) for i in range(4)] == [False, False, False, True]
    assert store.over_rate(ident, now=2100.0) is False                                    # a new minute
    assert store.revoke(rec["id"]) and store.identify(key, now=1001.0) == (None, f"key {rec['id']} was revoked")
    assert store.list()[0]["revoked"] is True and "salt" not in store.list()[0]


def test_tools_by_glob_and_roots_by_resolved_path():
    ident = K.Identity(id="abc123", name="x", master=False, tools=["job_*", "file_get"], roots=["E:\\source\\Game"])
    assert K.tool_allowed(ident, "job_wait") and K.tool_allowed(ident, "file_get") and not K.tool_allowed(ident, "run_script")
    assert K.path_allowed(ident, "E:/source/Game/src/a.cs") and K.path_allowed(ident, "e:\\SOURCE\\game")
    assert not K.path_allowed(ident, "E:/source/GameOther/x") and not K.path_allowed(ident, "C:/Windows/hosts")
    assert K.tool_allowed(K.MASTER, "anything") and K.path_allowed(K.MASTER, "C:/Windows")
    assert sorted(K.path_args({"path": "a", "paths": ["b", 3], "cwd": "c", "text": "not a path",
                               "changes": [{"path": "d"}]})) == ["a", "b", "c", "d"]


def test_the_agent_enforces_the_scope_where_the_decision_is_made():
    # elevate:false is decided where the token is chosen -- not by trusting a header
    std = HOST[HOST.index("def run_as_standard_user("):HOST.index("def run_as_standard_user(") + 600]
    assert "if not CURRENT_KEY.get().elevate:\n        return restricted_runner.available()" in std
    scope = HOST[HOST.index("def enforce_key_scope("):HOST.index("class KeyCreateArgs")]
    for must in ("spec.owner_only", "key_store.tool_allowed(ident, tool)", "args.pop(OWNER_REQUEST_ARG, None)", "require_key_root("):
        assert must in scope, must
    ctl = HOST[HOST.index("def control("):HOST.index("def control(") + 1500]
    assert ctl.index("CURRENT_KEY.set(ident)") < ctl.index("enforce_key_scope(ident, tool, payload.args)") < ctl.index("dispatch_tool(tool, payload.args)")
    for fn in ("_ft_read", "_ft_write"):                                                  # the file plane checks resolved paths
        body = HOST[HOST.index(f"def {fn}("):HOST.index(f"def {fn}(") + 500]
        assert "require_key_root(resolved)" in body
    assert '"key": ident.id' in HOST[HOST.index("def _job_prepare("):HOST.index("def _job_start_from_spec(")]
    assert "security/host-keys.json" in (REPO / ".gitignore").read_text()
