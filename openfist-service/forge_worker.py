"""forge_worker.py -- wishlist T1, the service's half (REQUIREMENTS 11fj.20): a task forges the tool it does not have.

Two task actions, for every task (not only project tasks):

  forge_tool {name, description, tools: [{name, summary, args}], hosts: [], files: {"tool.py": ..., "test_tool.py": ...}}
      -> the host writes the plugin, runs its tests under its own limits (Low integrity, connections checked against
         "hosts"), and when green enables it pinned to the tested hash. The manifest goes in the ledger. Red comes back
         with the failures, to fix and forge again.
  use_tool {name, tool, args, output}
      -> runs an enabled plugin's tool; what it made is copied to `output` (a folder) through the file plane.

The owner's words: "what tools have you forged" lists them with their state; "disable forged tool X" / "enable forged
tool X" (enable only works when its tests are green for the files as they are now).
"""
import json
import re
from typing import Any, Dict, Optional, Tuple

import ledger

FORGE_ACTIONS = ("forge_tool", "use_tool")
FORGE_ARGS = {"forge_tool": ("name", "files"), "use_tool": ("name", "tool")}
FORGE_TOOL_LINES = (
    'forge_tool {"name": "vcf_to_csv", "description": "...", "tools": [{"name": "convert", "summary": "...", "args": {"input": "a path"}}], '
    '"hosts": [], "files": {"tool.py": "...", "test_tool.py": "..."}} -- when NO tool you have does the job, make one: a small Python '
    'plugin (standard library only). tool.py has one function per tool, def convert(args, out): it reads what args name and writes its '
    'files into the folder `out` -- ONLY there: it runs at Low integrity, so creating or writing any other folder (the project, a path '
    'in args) fails with Access is denied; use_tool copies what it wrote in `out` into "output" -- returning a dict. test_tool.py has def test_*(tmp): tests (or unittest.TestCase classes) with their own sample data. It is tested at '
    'once under its own limits (it writes only in its own folder; any connection not to its "hosts" fails it) and usable only when green. '
    'Keep both files short (well under 80 lines each): the whole step is one JSON answer.',
    'use_tool {"name": "vcf_to_csv", "tool": "convert", "args": {"input": "C:\\\\...\\\\contacts.vcf"}, "output": "C:\\\\...\\\\folder"} -- '
    'run a forged tool that is green; the files it made are copied into "output".',
)


def _short(text: Any, n: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


WRITE_HINT = ("\nWHY: a forged tool runs at Low integrity and may write ONLY inside `out`, the folder its function gets as its "
              "second argument. It must not create or write any other folder -- not the project folder, not a path taken from args. "
              "Write the files into `out` (e.g. os.path.join(out, 'contacts.csv')) and give use_tool the folder you want them in as "
              "\"output\": use_tool copies them there. Fix tool.py and forge_tool again.")


def _base(path: Any) -> str:
    return re.split(r"[\\/]", str(path or ""))[-1]


def _failure(trace: Any, keep: int = 700) -> str:
    """11fj.29 (bench HB7 run 2): the END of a traceback says what failed (the assertion and its values); its start is
    the harness's own frame. Drop the harness frame, keep the end."""
    lines = [ln for ln in str(trace or "").splitlines() if "_harness" not in ln and "fn(tmp) if len(inspect" not in ln
             and ln.strip() != "Traceback (most recent call last):"]
    text = re.sub(r"[ \t]+", " ", "\n".join(lines)).strip()
    return ("…" + text[-keep:]) if len(text) > keep else text


async def forge_tool(call: Any, t: Dict[str, Any], args: Dict[str, Any], db_path: Any) -> Tuple[bool, str]:
    name = str(args.get("name") or "").strip().lower()
    files = args.get("files") if isinstance(args.get("files"), dict) else {}
    manifest = {"description": str(args.get("description") or ""), "tools": args.get("tools") or [], "hosts": args.get("hosts") or [],
                "entry": str(args.get("entry") or "tool.py"), "tests": str(args.get("tests") or "test_tool.py"),
                "timeout_seconds": args.get("timeout_seconds") or 120}
    if not manifest["tools"] and isinstance(args.get("tool"), str):
        manifest["tools"] = [{"name": args["tool"], "summary": manifest["description"], "args": {}}]
    w = await call("forge_write", {"name": name, "manifest": manifest, "files": files}, 60)
    if not w.get("ok"):
        return False, "The plugin was not written: " + _short(w.get("error") or w.get("detail"), 600)
    test = await call("forge_test", {"name": name}, int(manifest["timeout_seconds"] or 120) + 120)
    green = bool(test.get("green"))
    ledger.record(db_path, source="task", action="forge_tool", target=name, ok=green,
                  summary=f"plugin {name} {w.get('hash')}: " + ("green" if green else "red") + f", {test.get('passed', 0)} passed, {test.get('failed', 0)} failed",
                  run_id=f"task:{t.get('id')}", detail={"manifest": w.get("manifest") or manifest, "hash": w.get("hash"), "limits": test.get("limits")})
    if not test.get("ok", True) and not test.get("passed") and not test.get("failed") and not test.get("reasons"):
        return False, "The plugin's tests could not run: " + _short(test.get("error") or test.get("detail"), 600)
    if not green:
        fails = "; ".join(f"{f.get('test')}: {_failure(f.get('error'))}" for f in (test.get("failures") or []))
        return False, (f"Plugin {name} is RED ({test.get('passed', 0)} passed, {test.get('failed', 0)} failed): "
                       + "; ".join(test.get("reasons") or []) + (f". Failures: {fails}" if fails else "")
                       + (f"\nLog tail:\n{_short(test.get('log_tail'), 1200)}" if test.get("log_tail") and not fails else "")
                       + "\nFix the code or the tests and forge_tool again (same name).")
    en = await call("forge_enable", {"name": name}, 30)
    if not en.get("ok"):
        return False, f"Plugin {name} is green but could not be enabled: " + _short(en.get("error"), 300)
    return True, (f"Plugin {name} is GREEN ({test.get('passed')} test(s) passed) and enabled, pinned to {en.get('pinned')}. "
                  f"Limits: {test.get('limits')}. Use it with use_tool {{\"name\": \"{name}\", \"tool\": \"...\", \"args\": {{...}}, \"output\": \"<folder>\"}}.")


async def use_tool(call: Any, t: Dict[str, Any], args: Dict[str, Any], db_path: Any) -> Tuple[bool, str]:
    a = {"name": str(args.get("name") or "").strip().lower(), "tool": str(args.get("tool") or "").strip(),
         "args": args.get("args") if isinstance(args.get("args"), dict) else {}, "output": str(args.get("output") or "")}
    run_id = f"task:{t.get('id')}"
    mine = sorted({c for d in ledger.details(db_path, run_id, "use_tool") for c in (d.get("copied") or []) if isinstance(c, str)})
    if mine:
        a["replace"] = mine                      # 11fk.1: this task's own earlier output may be replaced, nothing else
    r = await call("forge_run", a, 1800)        # the runner's longest call (11fj.23)
    ledger.record(db_path, source="task", action="use_tool", target=f"{a['name']}.{a['tool']}", ok=bool(r.get("ok")),
                  summary=_short(r.get("error") or json.dumps(r.get("result"), default=str), 300), run_id=f"task:{t.get('id')}",
                  detail={"made": r.get("made"), "copied": r.get("copied")})
    if not r.get("ok"):
        err = str(r.get("error") or r.get("detail") or "")
        hint = (WRITE_HINT if re.search(r"PermissionError|Access is denied|WinError 5|Errno 13", err) else "")
        return False, f"{a['name']}.{a['tool']} failed: " + (_failure(err, 1200) if "Traceback" in err else _short(err, 1500)) + hint
    made = r.get("copied") or [f"{r.get('out')}\\{m}" for m in (r.get("made") or [])]
    renamed = [c for c, m in zip(r.get("copied") or [], r.get("made") or []) if _base(c) != _base(m)]
    return True, (f"{a['name']}.{a['tool']} -> " + _short(json.dumps(r.get("result"), default=str), 1500)
                  + (f"\nFiles: {', '.join(made[:10])}" if made else "\n(It made no files.)")
                  + ("".join(f"\nNOTE: {_base(c)} was saved under that name because a file this task did not make already has "
                             f"the name the tool gave it; that file was left as it is." for c in renamed[:3])))


# ------------------------------------------------------------------------------------------------ the owner's words
_LIST_RE = re.compile(r"^\s*(?:what|which)\s+tools\s+(?:have\s+you\s+(?:forged|made|built)|did\s+you\s+(?:forge|make))\s*[?.!]*\s*$|"
                      r"^\s*(?:show|list)\s+(?:me\s+)?(?:the\s+|your\s+|my\s+)?(?:forged\s+tools|plugins)\s*[?.!]*\s*$|^\s*check\s+my\s+plugins\s*[?.!]*\s*$", re.I)
_SET_RE = re.compile(r"^\s*(?P<op>enable|disable)\s+(?:the\s+)?(?:forged\s+tool|plugin)\s+(?P<n>[a-z][a-z0-9_]{1,40})\s*[.!]*\s*$", re.I)


def compile_forge(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    g = str(goal or "")
    m = _SET_RE.match(g)
    if m:
        args = {"op": m.group("op").lower(), "name": m.group("n").lower()}
    elif _LIST_RE.match(g):
        args = {"op": "list"}
    else:
        return None
    if host_tools_set and "forge_list" not in host_tools_set:
        return None
    return {"workflow": "owner.forge", "evidence": "captured", "terminal": True, "inputs": args, "steps": [{"tool": "__forge__", "args": args}]}


def _inner(reply: Any) -> Dict[str, Any]:
    d = reply if isinstance(reply, dict) else {}
    for _ in range(4):
        if any(k in d for k in ("plugins", "enabled", "pinned")) or not isinstance(d.get("result"), dict):
            break
        d = d["result"]
    return d


def render_list(plugins: Any) -> str:
    rows = [p for p in (plugins or []) if isinstance(p, dict)]
    if not rows:
        return ("No tools forged yet. When a task needs a tool I don't have, it writes one as a plugin with its tests; it is usable "
                "only once the tests are green, and pinned so a changed file disables it until tested again.")
    lines = [f"{len(rows)} forged tool(s):"]
    for p in rows:
        tests = p.get("tests") or {}
        lines.append(f"- {p['name']} — {p['state']}" + (f", tests {tests.get('passed', 0)} passed / {tests.get('failed', 0)} failed" if tests else "")
                     + f", tools: {', '.join(p.get('tools') or [])}" + (f", may connect to {', '.join(p['hosts'])}" if p.get("hosts") else ", no network")
                     + (f", pinned {p['pinned']}" if p.get("pinned") else "") + f", used {p.get('runs', 0)}×" + (f" — {p['description']}" if p.get("description") else ""))
    return "\n".join(lines)


async def _host(ports: Any, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return _inner(await ports.execute_tool(tool=tool, args=args, timeout_seconds=30))
    except Exception as exc:  # noqa: BLE001 -- 11fj.23: an answer, never a 500
        return {"ok": False, "error": str(exc)[:300]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = raw_step.get("args") or {}
    op = args.get("op")
    if op in ("enable", "disable"):
        r = await _host(ports, f"forge_{op}", {"name": args.get("name")})
        ok = bool(r.get("ok", False)) and "error" not in r and "detail" not in r
        msg = (f"{'Enabled' if op == 'enable' else 'Disabled'} {args.get('name')}" + (f" (pinned {r.get('pinned')})." if r.get("pinned") else ".")) if ok \
            else f"Couldn't {op} {args.get('name')}: " + _short(r.get("error") or r.get("detail") or "no answer", 300)
        return {"key": "forge", "ok": ok, "result": {"op": op}, "public": {"op": op, "ok": ok}, "summary": msg}
    r = await _host(ports, "forge_list", {})
    plugins = r.get("plugins") if isinstance(r.get("plugins"), list) else []
    return {"key": "forge", "ok": "plugins" in r, "result": {"count": len(plugins)}, "public": {"count": len(plugins)},
            "summary": render_list(plugins) if "plugins" in r else "Couldn't read the forged tools: " + _short(r.get("error") or r.get("detail") or "no answer", 300)}
