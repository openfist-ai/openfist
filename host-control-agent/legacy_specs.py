"""legacy_specs.py -- F14 (wishlist; REQUIREMENTS 11ey): the older host tools, listed with the arguments they read.

The W2 tools are typed (tool_specs.register): /tools, /openapi.json and MCP show their JSON Schema and /control
refuses an unknown argument. The ~75 tools from before W2 are dispatched by name from `_dispatch_tool_unlocked` and
read their arguments ad hoc (`args.get("script")`). An outside agent saw none of them. Re-typing all of them by hand is
an audit that goes stale at tool N+1; instead their contract is READ FROM THE CODE THAT IMPLEMENTS THEM: the dispatch
chain names each tool's handler, and the handler's own `args.get(...)` / `args[...]` calls name its arguments. They are
listed (input schema with those properties, other keys accepted) but never validated or dispatched differently: an
existing caller cannot break.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, List, Set, Tuple


def _names_of(test: ast.AST) -> List[str]:
    if isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "tool" and len(test.ops) == 1:
        comp = test.comparators[0]
        if isinstance(test.ops[0], ast.Eq) and isinstance(comp, ast.Constant) and isinstance(comp.value, str):
            return [comp.value]
        if isinstance(test.ops[0], ast.In) and isinstance(comp, (ast.Set, ast.Tuple, ast.List)):
            return [e.value for e in comp.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def _dispatch_map(tree: ast.Module) -> Dict[str, ast.If]:
    """tool name -> the `if tool == "x":` branch that handles it, in `_dispatch_tool_unlocked`."""
    disp = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_dispatch_tool_unlocked"), None)
    out: Dict[str, ast.If] = {}
    for node in ast.walk(disp) if disp is not None else []:
        if isinstance(node, ast.If):
            for name in _names_of(node.test):
                out.setdefault(name, node)
    return out


class _Funcs:
    """Functions by name in the agent's module, and in sibling modules it calls through (`ui_automation.handle_x`)."""

    def __init__(self, folder: Path, tree: ast.Module) -> None:
        self.folder, self.local = folder, {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.modules: Dict[str, Dict[str, ast.FunctionDef]] = {}

    def get(self, func: ast.AST) -> "ast.FunctionDef | None":
        if isinstance(func, ast.Name):
            return self.local.get(func.id)
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            mod = func.value.id
            if mod not in self.modules:
                path = self.folder / f"{mod}.py"
                try:
                    tree = ast.parse(path.read_text(encoding="utf-8")) if path.is_file() else ast.Module(body=[], type_ignores=[])
                except (OSError, SyntaxError):
                    tree = ast.Module(body=[], type_ignores=[])
                self.modules[mod] = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
            return self.modules[mod].get(func.attr)
        return None


def _keys(nodes: List[ast.AST], names: Set[str], funcs: _Funcs, depth: int) -> Set[str]:
    """The keys read from the args dict -- known by any alias (x = dict(args), x = args or {}) -- in these statements,
    and in the functions they hand that dict to (two levels)."""
    keys: Set[str] = set()
    names = set(names)
    for top in nodes:
        for n in ast.walk(top):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                v = n.value
                if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id == "dict" and v.args:
                    v = v.args[0]
                if isinstance(v, ast.BoolOp):
                    v = v.values[0]
                if isinstance(v, ast.Name) and v.id in names:
                    names.add(n.targets[0].id)
    for top in nodes:
        for n in ast.walk(top):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("get", "pop", "setdefault")
                    and isinstance(n.func.value, ast.Name) and n.func.value.id in names and n.args
                    and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
                keys.add(n.args[0].value)
            elif isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id in names:
                sl = n.slice
                sl = getattr(sl, "value", sl) if type(sl).__name__ == "Index" else sl    # py3.8's ast.Index
                if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                    keys.add(sl.value)
            elif isinstance(n, ast.Compare) and isinstance(n.left, ast.Constant) and isinstance(n.left.value, str) \
                    and any(isinstance(c, ast.Name) and c.id in names for c in n.comparators):
                keys.add(n.left.value)                                       # "key" in args
            elif depth < 2 and isinstance(n, ast.Call) and any(isinstance(a, ast.Name) and a.id in names for a in n.args):
                fn = funcs.get(n.func)
                if fn is not None and fn.args.args:
                    pos = next(i for i, a in enumerate(n.args) if isinstance(a, ast.Name) and a.id in names)
                    if pos < len(fn.args.args):
                        keys |= _keys(fn.body, {fn.args.args[pos].arg}, funcs, depth + 1)
    return {k for k in keys if k and not k.startswith("_")}


def derive(source: Path) -> Dict[str, Tuple[str, List[str], str]]:
    """{tool: (handler, sorted argument names, summary)} for every tool the dispatch chain names."""
    source = Path(source)
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return {}                     # no source to read (a frozen build): the older tools just go unlisted, as before
    funcs = _Funcs(source.parent, tree)
    out: Dict[str, Tuple[str, List[str], str]] = {}
    for tool, branch in _dispatch_map(tree).items():
        handler_fn, handler = None, ""
        for stmt in branch.body:
            if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call):
                handler_fn = funcs.get(stmt.value.func)
                handler = ast.unparse(stmt.value.func) if hasattr(ast, "unparse") else getattr(stmt.value.func, "id", "")
                break
        params = sorted(_keys(branch.body, {"args"}, funcs, 0))
        doc = (ast.get_docstring(handler_fn) or "").strip() if handler_fn is not None else ""
        out[tool] = (handler, params, doc.splitlines()[0].strip() if doc else "")
    return out
