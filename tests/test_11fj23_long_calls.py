"""11fj.23 -- found live (runs 532, 534, 535): the PC's own slow tools failed with a 500.

everyday asks for up to 1500 s for a package upgrade or a video encode; the runner capped a call at 300 s and answered
422, which reached the owner as "HTTP Error 500". The runner now takes calls up to 30 minutes, and any owner step whose
host call fails answers with what failed instead of an error page.
"""
import asyncio
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import everyday as E  # noqa: E402
import forge_worker as FW  # noqa: E402
import screen_reading as SR  # noqa: E402
import watching as W  # noqa: E402

RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


def test_the_runner_takes_the_longest_call_its_tools_ask_for():
    model = RUNNER[RUNNER.index("class ToolRequest("):RUNNER.index("def resolve_working_directory")]
    assert "le=1800" in model
    assert "1500 if slow else 180" in io.open(REPO / "openfist-service" / "everyday.py", encoding="utf-8").read()
    assert 'call("forge_run", a, 1800)' in io.open(REPO / "openfist-service" / "forge_worker.py", encoding="utf-8").read()


class Refusing:
    async def execute_tool(self, **_kw):
        raise RuntimeError("Client error '422 Unprocessable Entity' for url 'http://openfist-runner:8090/tool'")


def test_a_failed_host_call_is_an_answer_in_every_new_step():
    out = asyncio.run(E.run_step({"args": {"tool": "package", "args": {"action": "outdated"}}}, {}, run_id="1", ports=Refusing()))
    assert not out["ok"] and "422" in out["summary"]
    out = asyncio.run(SR.run_step({"args": {"find": ""}}, {}, run_id="1", ports=Refusing()))
    assert not out["ok"] and out["summary"].startswith("I couldn't read the screen")
    out = asyncio.run(W.run_step({"args": {"source": "screen", "seconds": 10}}, {}, run_id="1", ports=Refusing()))
    assert not out["ok"] and out["summary"].startswith("I couldn't watch it")
    out = asyncio.run(FW.run_step({"args": {"op": "list"}}, {}, run_id="1", ports=Refusing()))
    assert not out["ok"] and out["summary"].startswith("Couldn't read the forged tools")


def test_the_executor_catches_any_delegated_step():
    i = MAIN.index("_dg = await DELEGATED_STEPS[tool_name](")
    block = MAIN[i - 200:i + 600]
    assert "try:" in block and "except Exception as _dg_exc" in block and "That didn't work" in block
