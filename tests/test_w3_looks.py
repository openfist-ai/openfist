"""Wishlist W3.3 (REQUIREMENTS 11ep): looks -- verification by running the real thing, one digest back.

"Done means" (PLAN 10am.4): a fixture server + client look returns its probe lines and a thumbnail, and nothing it
started is left running. The real processes run in tests/integration/test_host_agent_live.py; here the arguments and
the digest's rules are checked.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import looks as LK  # noqa: E402
import tool_specs as TS  # noqa: E402

SRC = (REPO / "host-control-agent" / "looks.py").read_text(encoding="utf-8")


def test_a_look_needs_something_to_run_and_names_its_services_once():
    with pytest.raises(TS.ToolArgsError):
        TS.validate("look_start", {})
    with pytest.raises(TS.ToolArgsError):
        TS.validate("look_start", {"services": [{"name": "s", "script": "x", "ready": {"log": "R"}},
                                                {"name": "s", "script": "y", "ready": {"log": "R"}}]})
    for bad in ({"run": {"script": "x", "wait_for": "("}}, {"run": {"script": "x"}, "collect": {"log": "["}},
                {"services": [{"name": "s", "script": "x", "ready": {}}]}):
        with pytest.raises(TS.ToolArgsError):
            TS.validate("look_start", bad)
    ok = TS.validate("look_start", {"label": "rider", "services": [{"name": "server", "script": "x", "ready": {"port": 7777}}],
                                    "run": {"script": "client", "wait_for": "LOOK_DONE", "timeout": 600},
                                    "collect": {"log": "^XYZ_LOOK", "pictures": ["E:/game/shots/look-*.png"]}})
    assert ok.run.timeout == 600 and ok.collect.max_pictures == 8


def test_a_look_runs_beside_the_call_and_in_the_callers_context():
    assert "contextvars.copy_context()" in SRC and "ctxcopy.run" in SRC                # the caller's key travels with it
    assert "look-{lid[-4:]}-{s.name}" in SRC                                           # two looks never collide on a name


def test_a_look_always_stops_what_it_started_unless_asked_to_keep_it():
    finally_part = SRC.split("    finally:\n        _phase(rec, \"stopping\")", 1)[1].split("@tool_specs.register", 1)[0]
    assert "JT.job_kill" in finally_part and "SV.service_stop" in finally_part and "if not a.keep_services" in finally_part


def test_pictures_come_only_from_inside_the_callers_roots_and_since_the_look_began():
    pictures = SRC.split("def _pictures", 1)[1].split("\ndef ", 1)[0]
    assert "resolve_read" in pictures and "st_mtime >= since" in pictures and "image_fetch" in pictures


# --------------------------------------------------------------------------- 11ew.1: a record never strands a waiter
class _Ctx:
    def caller(self):
        return "owner"


@pytest.fixture()
def records(tmp_path, monkeypatch):
    monkeypatch.setattr(LK, "_dir", lambda: tmp_path)
    monkeypatch.setattr(LK.FT, "ctx", lambda: _Ctx())
    return tmp_path


def test_a_save_survives_windows_refusing_the_rename_for_a_moment(records, monkeypatch):
    real = LK.os.replace
    fails = {"n": 3}

    def flaky(src, dst):
        if fails["n"]:
            fails["n"] -= 1
            raise PermissionError(5, "Access is denied")
        return real(src, dst)
    monkeypatch.setattr(LK.os, "replace", flaky)
    LK._save({"id": "lk-20261129-000000-0001", "phase": "stopping"})
    assert LK._load("lk-20261129-000000-0001")["phase"] == "stopping" and fails["n"] == 0


def test_a_look_whose_thread_died_unfinished_answers_the_waiter_instead_of_hanging(records):
    import threading
    import time as _t
    LK._save({"id": "lk-20261129-000000-abcd", "phase": "stopping", "phase_started": _t.time() - 60, "label": "x"})
    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    LK._RUNNING["lk-20261129-000000-abcd"] = dead                              # registered, but its thread is gone
    began = _t.time()
    d = LK.look_wait(TS.validate("look_wait", {"id": "lk-20261129-000000-abcd", "timeout": 30}))
    assert d["done"] is True and d["ok"] is False and "stopped before it finished" in d["error"]["detail"]
    assert _t.time() - began < 5 and "lk-20261129-000000-abcd" not in LK._RUNNING


def test_reads_and_writes_of_a_record_share_one_lock():
    save = SRC.split("def _save", 1)[1].split("\ndef ", 1)[0]
    load = SRC.split("def _load", 1)[1].split("\ndef ", 1)[0]
    assert "with _REC_LOCK" in save and "with _REC_LOCK" in load

