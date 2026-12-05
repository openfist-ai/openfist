"""F14 (wishlist; REQUIREMENTS 11ey): the older host tools are listed with the arguments their own code reads.

/tools, /openapi.json and MCP list them; dispatch does not change (they are never validated, `tool_specs.has` stays
False for them), so no existing caller can break. The contract is read from the handlers, so a tool added to the
dispatch chain tomorrow is listed with no one remembering to.
"""
import ast
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host-control-agent"))
sys.path.insert(0, str(ROOT / "openfist-service"))

import legacy_specs as L  # noqa: E402

AGENT = ROOT / "host-control-agent" / "host_control_main.py"


def _write(tmp_path, main, **siblings):
    for name, src in siblings.items():
        (tmp_path / f"{name}.py").write_text(textwrap.dedent(src), encoding="utf-8")
    p = tmp_path / "agent.py"
    p.write_text(textwrap.dedent(main), encoding="utf-8")
    return p


def test_arguments_come_from_the_handler_its_aliases_its_helpers_and_sibling_modules(tmp_path):
    p = _write(tmp_path, '''
        import ui
        def helper(a):
            return a.get("depth"), a["mode"]
        def handle_alpha(args):
            """Alpha the thing.

            More words."""
            fwd = dict(args)
            if "quiet" in fwd:
                pass
            return helper(fwd), fwd.get("path"), args.get("_private")
        def _dispatch_tool_unlocked(tool, args):
            if tool == "alpha":
                return handle_alpha(args)
            if tool in {"beta", "gamma"}:
                return ui.handle_beta(args)
            if tool == "inline":
                return {"n": int(args.get("limit") or 3)}
        ''', ui='''
        def handle_beta(args):
            """Beta."""
            return args.get("button")
        ''')
    d = L.derive(p)
    assert d["alpha"] == ("handle_alpha", ["depth", "mode", "path", "quiet"], "Alpha the thing.")
    assert d["beta"][1] == ["button"] and d["gamma"][1] == ["button"] and d["beta"][2] == "Beta."
    assert d["inline"][1] == ["limit"]                 # read inside the branch itself, no handler function


def test_no_source_to_read_means_nothing_listed_never_a_failed_boot(tmp_path):
    assert L.derive(tmp_path / "missing.py") == {}
    bad = tmp_path / "bad.py"
    bad.write_text("def (:\n", encoding="utf-8")
    assert L.derive(bad) == {}


def test_every_untyped_tool_in_the_real_dispatch_chain_is_derived():
    tree = ast.parse(AGENT.read_text(encoding="utf-8"))
    chain = set(L._dispatch_map(tree))
    d = L.derive(AGENT)
    assert chain and chain == set(d)
    assert {"script", "cwd", "timeout"} <= set(d["run_script"][1])
    assert {"limit", "running_only"} <= set(d["jobs_list"][1])           # read inline in the branch
    assert "button" in d["ui_click"][1]                                   # read in ui_automation.py


def test_the_agent_lists_them_in_tools_and_openapi_and_dispatch_is_unchanged():
    import host_control_main as h
    import tool_specs
    assert tool_specs.LEGACY, "the agent registers the older tools at import"
    assert not set(tool_specs.LEGACY) & set(tool_specs.REGISTRY)         # a typed spec is never shadowed
    assert not tool_specs.has("run_script")                               # so /control does not validate it
    spec = tool_specs.LEGACY["run_script"]
    assert "script" in spec.params and spec.read_only is False
    schema = tool_specs.legacy_schema("run_script")
    assert schema["additionalProperties"] is True and "script" in schema["properties"]

    listed = h.tools_listing(SimpleNamespace(state=SimpleNamespace(identity=None)))["tools"]
    names = {t["name"] for t in listed}
    allowed = set(h.ALLOWED_TOOLS) & set(h.TRUST_PROFILE_TOOLSETS.get(h.CURRENT_TRUST_PROFILE, set()))
    assert set(tool_specs.LEGACY) & allowed <= names                     # every older tool this agent runs is listed
    legacy = [t for t in listed if t.get("legacy")]
    assert legacy and all(t["input_schema"]["additionalProperties"] is True for t in legacy)

    op = h.app.openapi()["paths"]["/tools/run_script"]["post"]
    body = op["requestBody"]["content"]["application/json"]["schema"]
    assert "script" in body["properties"] and "legacy" in op["tags"]


def test_read_only_follows_the_observe_only_toolset():
    import host_control_main as h
    import tool_specs
    observe = h.TRUST_PROFILE_TOOLSETS["observe_only"]
    for name, spec in tool_specs.LEGACY.items():
        assert spec.read_only == (name in observe), name
