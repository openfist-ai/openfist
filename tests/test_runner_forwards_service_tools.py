"""11ex.1: every host tool a service module calls is forwarded by the runner, whatever an older .env's opt-in list says.

Found live (2026-11-29, the first hard-project bench run): "start a project in ..." was a 500 -- the runner refused
file_get with 403, because OPENFIST_ALLOWED_HOST_TOOLS in .env was written before the W2/W3 tools existed, and the
refusal escaped as an exception. Project mode had never run through the service. A structural guarantee instead of an
audit: the tools named in the modules' own calls must be in the sets the runner forwards regardless of that list.
"""
import ast
import io
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
SERVICE = REPO / "openfist-service"
CALLERS = ("projects.py", "code_worker.py", "task_wait.py")
_CALL = re.compile(r"""\b(?:call|_call|host_call|execute_tool)\(\s*(?:ports\s*,\s*)?["']([a-z_]+)["']""")


def _set(name):
    tree = ast.parse(RUNNER)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return set(ast.literal_eval(node.value))
    raise AssertionError(f"{name} is not in runner_main.py")


def _forwarded_regardless():
    return (_set("PROJECT_HOST_TOOLS") | _set("ALWAYS_ALLOWED_HOST_TOOLS") | _set("OWNER_LANE_HOST_TOOLS")
            | _set("OWNER_DIAGNOSIS_HOST_TOOLS"))


def test_every_tool_the_project_and_code_modules_call_is_forwarded_whatever_the_env_says():
    called = set()
    for name in CALLERS:
        called |= set(_CALL.findall(io.open(SERVICE / name, encoding="utf-8").read()))
    assert {"file_get", "file_put", "changeset_apply", "job_start", "job_wait", "test_parse", "git"} <= called   # the scan works
    missing = sorted(called - _forwarded_regardless())
    assert not missing, f"the runner would refuse these with an older .env: {missing}"


def test_the_forwarded_set_joins_the_allowed_set():
    assert "| PROJECT_HOST_TOOLS" in RUNNER.split("ALLOWED_HOST_TOOLS = parse_allowed_host_tools()", 1)[1].split("\n", 1)[0]


def test_a_refused_call_is_a_failed_call_not_a_crash():
    import asyncio
    import sys
    sys.path.insert(0, str(SERVICE))
    import projects as PJ
    import task_engine as E

    class Refusing:
        async def tool(self, *a, **k):
            raise RuntimeError("Client error '403 Forbidden' for url 'http://openfist-runner:8090/tool'")

        def unwrap(self, raw):
            return raw

    got = asyncio.run(PJ.host_call(Refusing())("file_get", {"path": "x"}))
    assert got["ok"] is False and "403" in got["error"]
    got = asyncio.run(E.host_call(Refusing(), "job_start", {"script": "x"}))
    assert got["ok"] is False and "403" in got["error"]
