"""11fe -- /health answers while the model runtime is busy, and "not answering yet" is said as that.

Alex, 2026-11-29, on the Mac (CPU only) after the 11fb fix: the stack came up, then start-stack's build check died
with a TimeoutError traceback reading /health -- the service had been up 15 s and Ollama was busy loading a model on
the CPU. /health waited on Ollama's /api/ps (8 s, retried) before its own checks (6 s each), so it could take over 20 s
while the container health check allows 5. Now: the runtime's answer is bounded (3 s, one try) and kept 10 s, the
health checks are capped at 3 s whatever an old .env says, which-build says UNREACHABLE (exit 2) for a timeout instead
of a traceback, and both start-stack scripts wait patiently and tell "still starting" apart from "not this checkout".
"""
import asyncio
import io
import socket
import sys
import time
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "scripts"))
import llm_endpoints as LE  # noqa: E402

START_SH = io.open(REPO / "scripts" / "start-stack.sh", encoding="utf-8").read()
START_PS1 = io.open(REPO / "scripts" / "start-stack.ps1", encoding="utf-8").read()


class SlowClient:
    def __init__(self, delay, models=()):
        self.delay, self.models, self.calls = delay, list(models), 0

    async def get(self, url, timeout=None):
        self.calls += 1
        if self.delay > (timeout or 99):
            await asyncio.sleep(timeout)
            raise httpx.ReadTimeout("timed out")
        await asyncio.sleep(self.delay)
        return httpx.Response(200, json={"models": self.models}, request=httpx.Request("GET", url))


@pytest.fixture(autouse=True)
def _fresh():
    LE._RUNTIME_SNAPSHOT.update(at=0.0, api="", value=None)
    yield
    LE._RUNTIME_SNAPSHOT.update(at=0.0, api="", value=None)


def test_a_busy_runtime_is_reported_busy_within_the_bound():
    t = time.monotonic()
    snap = asyncio.run(LE.ollama_runtime_snapshot(SlowClient(30), "http://llm:11434", timeout=0.3))
    assert time.monotonic() - t < 1.5
    assert snap["reachable"] is False and snap["busy"] is True and "did not answer" in snap["error"]


def test_the_answer_is_kept_for_a_few_seconds():
    client = SlowClient(0, models=[{"name": "gemma4:26b", "size": 100, "size_vram": 100}])
    a = asyncio.run(LE.ollama_runtime_snapshot(client, "http://llm:11434"))
    b = asyncio.run(LE.ollama_runtime_snapshot(client, "http://llm:11434"))
    assert a == b and client.calls == 1 and a["gpu_active"] and not a["cpu_active"] and a["model_count"] == 1
    asyncio.run(LE.ollama_runtime_snapshot(client, "http://llm:11434", max_age=0))
    assert client.calls == 2


def test_the_numbers_fit_inside_the_container_check():
    import openfist_main as m  # noqa: PLC0415
    assert LE.RUNTIME_SNAPSHOT_TIMEOUT <= 3 and m.DEFAULT_HEALTH_TIMEOUT_SECONDS <= 3 and m.RESIDENCY_PROBE_TIMEOUT <= 2
    assert LE.RUNTIME_SNAPSHOT_TIMEOUT + m.RESIDENCY_PROBE_TIMEOUT < 5 + m.DEFAULT_HEALTH_TIMEOUT_SECONDS
    src = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    assert "min(3.0, max(1.0, float(os.getenv(\"OPENFIST_HEALTH_TIMEOUT_SECONDS\"" in src, "an old .env's 6 s cannot bring the hang back"
    assert "return await ollama_runtime_snapshot(await get_shared_http_client(), get_llm_api())" in src


class WaitClock(asyncio.SelectorEventLoop):
    """A loop whose clock moves only by what is waited for: a sleep of 3 s costs 3 s on it and no time at all here.

    2026-12-22: the waits below are 7.5 s against a bound of 8.5 s, so on the wall clock a PC busy with another build
    failed this test with nothing wrong (the release check of 1512aa5)."""

    def __init__(self):
        super().__init__()
        self.waited, poll = 0.0, self._selector.select

        def select(timeout=None):
            events = poll(0 if timeout else timeout)
            if timeout and not events:
                self.waited += timeout
            return events
        self._selector.select = select

    def time(self):
        return self.waited


def test_health_answers_while_ollama_hangs(monkeypatch):
    import openfist_main as m  # noqa: PLC0415

    class Hang:
        async def get(self, url, timeout=None):
            await asyncio.sleep(min(float(timeout or 30), 30))
            raise httpx.ReadTimeout("timed out")

        async def post(self, url, json=None, timeout=None, **_kw):
            return await self.get(url, timeout=timeout)

    async def client():
        return Hang()

    async def no_reconcile(**_kw):
        await asyncio.sleep(10)
    monkeypatch.setattr(m, "get_shared_http_client", client)
    monkeypatch.setattr(m, "reconcile_broker_residency", no_reconcile)
    assert ("/health", m.health) in {(getattr(r, "path", ""), getattr(r, "endpoint", None)) for r in m.app.routes}
    loop = WaitClock()
    try:
        answer = loop.run_until_complete(m.health())
    finally:
        loop.close()
    assert answer["status"] == "degraded" and answer["acceleration"]["runtime"]["busy"] is True
    assert 7 < loop.waited < 8.5, loop.waited    # 3 s runtime + 2 s residency + 2.5 s checks, all hanging


def test_which_build_says_unreachable_for_a_timeout_not_a_traceback(monkeypatch, capsys):
    import importlib.util  # noqa: PLC0415
    spec = importlib.util.spec_from_file_location("which_build_11fe", REPO / "scripts" / "which-build.py")
    wb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wb)

    def slow(_url):
        raise socket.timeout("timed out")
    monkeypatch.setattr(wb, "running_health", slow)
    monkeypatch.setattr(sys, "argv", ["which-build.py", "--url", "http://127.0.0.1:8080"])
    assert wb.main() == 2
    out = capsys.readouterr().out
    assert out.startswith("UNREACHABLE  http://127.0.0.1:8080  (no answer: ") and "it may still be starting" in out and "Traceback" not in out


def test_both_start_scripts_wait_and_tell_starting_from_stale():
    assert 'http_ok "http://127.0.0.1:${NATIVE_SERVICE_PORT}/health" 10' in START_SH and "+ 180 ))" in START_SH
    assert "if [[ ${rc} -eq 2 ]]; then" in START_SH and "not answering /health yet" in START_SH
    assert "-TimeoutSec 10" in START_PS1 and "AddSeconds(180)" in START_PS1
    assert "if ($LASTEXITCODE -eq 2)" in START_PS1 and "not answering /health yet" in START_PS1
