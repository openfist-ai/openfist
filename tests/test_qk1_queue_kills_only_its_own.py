"""QK1 (PLAN 10bg, REQUIREMENTS 11gd.7): a queue run's job_kill ends only "OpenFist queue" jobs.

The 12-17 run took the first "id" in job_start's answer (another session's build, listed under running_jobs) and
killed it. The guard is in the agent, at the tool's door: a request that says it comes from a queue run (the client
sends it when OPENFIST_QUEUE_RUN is set, and the queue's script sets it) cannot end another session's job.
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "host-control-agent"
sys.path.insert(0, str(AGENT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import holds as H  # noqa: E402
import job_tools as JT  # noqa: E402
import openfist_client as OC  # noqa: E402
import queue_runs as QR  # noqa: E402
import tool_specs as TS  # noqa: E402
from test_w2_jobs import Fake  # noqa: E402

PREPUSH_SCANS = ("host-control-agent/*.py",)   # the bypass catch reads every agent module


@pytest.fixture()
def queue_ctx(tmp_path):
    f, state = Fake(tmp_path), {"queue": True}
    JT.bind(JT.Context(tmp_path, "boot1", start_job=f.start, presence=lambda: f.presence_value,
                       queue_run=lambda: state["queue"]))
    yield f, state
    JT.CTX = None


def _start(label, holds=None):
    return JT.job_start(TS.validate("job_start", {"script": "x", "label": label, "holds": holds or []}))


def test_a_queue_run_cannot_kill_another_sessions_running_job_and_it_keeps_running(queue_ctx):
    f, _ = queue_ctx
    other = _start("forts build")["job"]
    with pytest.raises(JT.ToolError) as e:
        JT.job_kill(TS.validate("job_kill", {"id": other}))
    assert e.value.status == 403 and "another session" in e.value.detail
    assert JT.job_list(TS.validate("job_list", {})) and f.procs[other].poll() is None      # not ended


def test_a_queue_run_cannot_cancel_another_sessions_queued_job(queue_ctx):
    _start("OpenFist queue: holder", ["stack"])
    queued = _start("someone's ship", ["stack"])
    assert queued["queued"]
    with pytest.raises(JT.ToolError):
        JT.job_kill(TS.validate("job_kill", {"id": queued["job"]}))
    assert H.entry(queue_ctx[0].base, queued["job"])["status"] == "queued"


def test_a_queue_run_ends_its_own_jobs_and_others_are_not_asked(queue_ctx):
    f, state = queue_ctx
    _start("OpenFist queue: holder", ["stack"])
    own = _start("OpenFist queue: staging agent", ["stack"])["job"]
    assert JT.job_kill(TS.validate("job_kill", {"id": own}))["cancelled"]
    other = _start("forts build", ["stack"])["job"]
    state["queue"] = False                                       # the owner, or a session outside the queue
    assert JT.job_kill(TS.validate("job_kill", {"id": other}))["cancelled"]


def test_the_queue_run_says_so_end_to_end(monkeypatch):
    """The chain: the queue's script sets the variable, the client turns it into the header, the agent reads it."""
    for ps in (True, False):
        assert "OPENFIST_QUEUE_RUN" in QR.script_for(root="r", prompt="p", out="o", argv=["claude"], powershell=ps)
    seen = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def fake_open(req, timeout=0):
        seen.update({k.lower(): v for k, v in req.header_items()})
        return _Resp()

    monkeypatch.setattr(OC.urllib.request, "urlopen", fake_open)
    monkeypatch.setenv("OPENFIST_QUEUE_RUN", "1")
    OC.Client("http://127.0.0.1:1", "k", sign=False).call("job_list")
    assert seen.get("x-openfist-via") == "queue"
    monkeypatch.delenv("OPENFIST_QUEUE_RUN")
    seen.clear()
    OC.Client("http://127.0.0.1:1", "k", sign=False).call("job_list")
    assert "x-openfist-via" not in seen
    host = io.open(AGENT_DIR / "host_control_main.py", encoding="utf-8").read()
    assert 'queue_run=lambda: REQUEST_VIA.get() == "queue"' in host


def test_nothing_in_the_agent_bypasses_the_door():
    """The agent's own callers use end_job; only the tool registry reaches job_kill."""
    for p in AGENT_DIR.glob("*.py"):
        text = io.open(p, encoding="utf-8").read()
        assert not re.search(r"\bJT\.job_kill\(|job_tools\.job_kill\(", text), p.name


def test_the_check_run_from_a_queue_run_labels_its_jobs_so_it_may_end_them(monkeypatch, queue_ctx):
    """12-19: `check --keys` inside a queue run got a 403 ending its own "kill me" job (labelled "openfist check")."""
    monkeypatch.delenv("OPENFIST_QUEUE_RUN", raising=False)
    assert OC.check_label("n1", "kill me") == "openfist check n1: kill me"
    monkeypatch.setenv("OPENFIST_QUEUE_RUN", "1")
    label = OC.check_label("n1", "kill me")
    assert label.startswith(JT.QUEUE_LABEL_PREFIX) and "openfist check n1: kill me" in label
    own = _start(label)["job"]
    JT.job_kill(TS.validate("job_kill", {"id": own}))          # no 403
