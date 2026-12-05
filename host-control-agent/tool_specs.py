"""tool_specs.py -- one registry for the host agent's typed tools (wishlist W2.1: F14).

F14 (wishlist, 2026-11-12): an outside agent learned the contract by reading host_control_main.py -- `args` not
`arguments`, `detached`, the caps, the reply shapes. Each tool built from W2 on is declared here ONCE, with a pydantic
model for its arguments, and that one declaration feeds everything that describes or checks it:

  * `/control` validates the arguments before the handler runs: a wrong or missing field is a 422 that names it, and
    an argument the tool does not take is refused, never silently dropped (a typo'd `timeout` must not mean "default");
  * `GET /tools` lists every tool with its JSON Schema;
  * `POST /tools/<name>` routes put each tool, with its schema, in the agent's OpenAPI;
  * the MCP face (W2.7) builds `tools/list` from the same models.

One registry, so the four can never disagree. Arguments whose names start with `_` (the service's `_owner_request`)
are the agent's own business and are taken off before validation -- dispatch_tool already lifts them into context.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple, Type

from pydantic import BaseModel, ConfigDict, ValidationError


class ToolArgs(BaseModel):
    """Base for every tool's arguments: unknown fields are an error."""
    model_config = ConfigDict(extra="forbid")


@dataclass
class ToolSpec:
    name: str
    model: Type[BaseModel]
    summary: str
    group: str = ""
    read_only: bool = False
    owner_only: bool = False            # only the owner's master key may call it (key management)
    handler: Optional[Callable[[BaseModel], Dict[str, Any]]] = field(default=None, repr=False)


class ToolArgsError(Exception):
    """The arguments do not fit the tool: `errors` names each field and what is wrong with it."""

    def __init__(self, tool: str, errors: List[Dict[str, Any]]) -> None:
        self.tool, self.errors = tool, errors
        super().__init__(f"{tool}: " + "; ".join(f"{e['field']}: {e['problem']}" for e in errors))


REGISTRY: Dict[str, ToolSpec] = {}


def register(name: str, model: Type[BaseModel], summary: str, *, group: str = "", read_only: bool = False,
             owner_only: bool = False) -> Callable[[Callable[[BaseModel], Dict[str, Any]]], Callable[[BaseModel], Dict[str, Any]]]:
    """Decorator: declare a typed tool and its handler in one place."""
    def wrap(fn: Callable[[BaseModel], Dict[str, Any]]) -> Callable[[BaseModel], Dict[str, Any]]:
        if name in REGISTRY and REGISTRY[name].handler is not fn:
            raise ValueError(f"tool {name} is registered twice")
        REGISTRY[name] = ToolSpec(name=name, model=model, summary=summary, group=group, read_only=read_only,
                                  owner_only=owner_only, handler=fn)
        return fn
    return wrap


def has(name: str) -> bool:
    return name in REGISTRY


def validate(name: str, args: Optional[Dict[str, Any]]) -> BaseModel:
    spec = REGISTRY[name]
    clean = {k: v for k, v in dict(args or {}).items() if not str(k).startswith("_")}
    try:
        return spec.model.model_validate(clean)
    except ValidationError as exc:
        errors = []
        for e in exc.errors():
            where = ".".join(str(p) for p in e.get("loc", ())) or "(arguments)"
            kind = e.get("type", "")
            problem = "not an argument of this tool" if kind == "extra_forbidden" else str(e.get("msg", "invalid"))
            errors.append({"field": where, "problem": problem})
        raise ToolArgsError(name, errors) from None


def call(name: str, args: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    spec = REGISTRY[name]
    if spec.handler is None:
        raise RuntimeError(f"tool {name} has no handler")
    return spec.handler(validate(name, args))


def schema(name: str) -> Dict[str, Any]:
    return REGISTRY[name].model.model_json_schema()


def listing(allowed: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """Every registered tool the caller may use, with its JSON Schema -- for GET /tools and MCP tools/list."""
    keep = set(allowed) if allowed is not None else None
    out = []
    for name in sorted(REGISTRY):
        if keep is not None and name not in keep:
            continue
        spec = REGISTRY[name]
        out.append({"name": name, "description": spec.summary, "group": spec.group, "read_only": spec.read_only,
                    "owner_only": spec.owner_only, "input_schema": schema(name)})
    return out


# F14 (11ey): the older tools, listed with the arguments their own code reads (legacy_specs.py). Listed only: never
# validated, never dispatched through here -- `has()` and `call()` know the typed tools alone.
@dataclass
class LegacySpec:
    name: str
    params: Tuple[str, ...]
    summary: str
    read_only: bool = False


LEGACY: Dict[str, LegacySpec] = {}


def register_legacy(name: str, params: Iterable[str], summary: str, read_only: bool = False) -> None:
    if name in REGISTRY:
        return                                    # a typed spec is the contract; the derived one is only a fallback
    LEGACY[name] = LegacySpec(name=name, params=tuple(sorted(set(params))), summary=summary, read_only=read_only)


def legacy_schema(name: str) -> Dict[str, Any]:
    spec = LEGACY[name]
    return {"type": "object", "properties": {p: {"description": f"read by {name}"} for p in spec.params},
            "additionalProperties": True, "x-openfist-legacy": "arguments read from the tool's own code; others are accepted"}


def legacy_listing(allowed: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    keep = set(allowed) if allowed is not None else None
    return [{"name": n, "description": s.summary, "group": "legacy", "read_only": s.read_only, "owner_only": False,
             "legacy": True, "input_schema": legacy_schema(n)}
            for n, s in sorted(LEGACY.items()) if keep is None or n in keep]


def names(read_only: Optional[bool] = None) -> List[str]:
    return sorted(n for n, s in REGISTRY.items() if read_only is None or s.read_only == read_only)
