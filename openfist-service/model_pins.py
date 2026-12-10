"""model_pins.py -- wishlist S11 (REQUIREMENTS 11fj.11): every model by its digest, and a changed model is said so.

A model name is a moving label: `gemma4:26b` pulled again can be different weights. Each model the runtime holds is
pinned by the digest it had when OpenFist first saw it (or when a pull through OpenFist finished); "check my models"
compares the runtime's digests with the pins and names any model whose weights changed under the same name, any new
model nobody pinned, and any pinned model that is gone. "pin my models" accepts what is there now. Nothing is
removed or re-pulled by this module -- it reports; the owner decides.
"""
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional

_SCHEMA = "CREATE TABLE IF NOT EXISTS model_pins (name TEXT PRIMARY KEY, digest TEXT, size INTEGER, pinned_at TEXT, how TEXT)"


def _conn(db: Any) -> sqlite3.Connection:
    c = sqlite_conn.connect(str(db), timeout=10)
    c.execute(_SCHEMA)
    return c


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def pins(db: Any) -> Dict[str, Dict[str, Any]]:
    try:
        with _conn(db) as c:
            return {r[0]: {"digest": r[1], "size": r[2], "pinned_at": r[3], "how": r[4]}
                    for r in c.execute("SELECT name, digest, size, pinned_at, how FROM model_pins")}
    except (sqlite3.Error, OSError):
        return {}


def pin(db: Any, models: List[Dict[str, Any]], how: str, replace: bool = False) -> int:
    """Pin these models; with replace, the pins become exactly these (a model no longer installed is let go)."""
    with _conn(db) as c:
        if replace:
            c.execute("DELETE FROM model_pins")
        for m in models:
            c.execute("INSERT INTO model_pins(name, digest, size, pinned_at, how) VALUES(?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                      "digest=excluded.digest, size=excluded.size, pinned_at=excluded.pinned_at, how=excluded.how",
                      (str(m.get("name")), str(m.get("digest") or ""), int(m.get("size") or 0), _now(), how))
    return len(models)


def compare(db: Any, models: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """{changed, new, gone, same}: the runtime's models against the pins (a first look pins everything silently)."""
    have = pins(db)
    if not have and models:
        pin(db, models, "first seen")
        return {"changed": [], "new": [], "gone": [], "same": [{"name": m.get("name")} for m in models], "first": [True]}
    now = {str(m.get("name")): m for m in models}
    out: Dict[str, List[Dict[str, Any]]] = {"changed": [], "new": [], "gone": [], "same": []}
    for name, m in now.items():
        p = have.get(name)
        if p is None:
            out["new"].append({"name": name, "digest": str(m.get("digest") or "")[:12]})
        elif str(m.get("digest") or "") != p["digest"]:
            out["changed"].append({"name": name, "was": p["digest"][:12], "now": str(m.get("digest") or "")[:12], "pinned_at": p["pinned_at"]})
        else:
            out["same"].append({"name": name})
    out["gone"] = [{"name": n, "pinned_at": p["pinned_at"]} for n, p in have.items() if n not in now]
    return out


def render(r: Dict[str, List[Dict[str, Any]]]) -> str:
    if r.get("first"):
        return (f"I pinned your {len(r['same'])} model(s) by their digests just now. From here on, “check my models” "
                "tells you if any of them changes under the same name.")
    lines = []
    if r["changed"]:
        lines.append("Changed under the same name (different weights than when pinned): " +
                     "; ".join(f"{c['name']} (was {c['was']}, now {c['now']})" for c in r["changed"]) + ".")
    if r["new"]:
        lines.append("New, not pinned yet: " + ", ".join(n["name"] for n in r["new"]) + ".")
    if r["gone"]:
        lines.append("Pinned but no longer installed: " + ", ".join(g["name"] for g in r["gone"]) + ".")
    if not lines:
        return f"All {len(r['same'])} model(s) are exactly the ones pinned."
    return "\n".join(lines) + "\nSay “pin my models” to accept what is installed now."


_CHECK_RE = re.compile(r"^\s*(?:check|verify)\s+(?:my|the)\s+models?(?:\s+digests?)?\s*[?.!]*\s*$|^\s*(?:have|has)\s+(?:any\s+of\s+)?my\s+models?\s+changed\s*[?.!]*\s*$", re.I)
_PIN_RE = re.compile(r"^\s*pin\s+(?:my|the|all\s+(?:my\s+)?)\s*models?\s*[?.!]*\s*$", re.I)


def compile_pins(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    g = str(goal or "")
    op = "check" if _CHECK_RE.match(g) else ("pin" if _PIN_RE.match(g) else "")
    if not op:
        return None
    return {"workflow": "owner.model_pins", "evidence": "captured", "terminal": True, "inputs": {"op": op},
            "steps": [{"tool": "__model_pins__", "args": {"op": op}}]}


_PORTS: Dict[str, Any] = {"tags": None}


def configure(tags: Any) -> None:
    """`await tags()` -> the runtime's /api/tags models: [{name, digest, size}]."""
    _PORTS["tags"] = tags


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    db = getattr(ports, "db_path", "")
    op = str((raw_step.get("args") or {}).get("op") or "check")
    try:
        models = await _PORTS["tags"]() if _PORTS.get("tags") else []
    except Exception as exc:  # noqa: BLE001 -- the runtime down is said so
        return {"key": "model_pins", "ok": False, "result": {}, "public": {}, "summary": f"I couldn't read the model runtime's list: {type(exc).__name__}."}
    if op == "pin":
        n = pin(db, models, "owner", replace=True)
        return {"key": "model_pins", "ok": True, "result": {"pinned": n}, "public": {"pinned": n},
                "summary": f"Pinned {n} model(s) by their digests as they are now."}
    r = compare(db, models)
    public = {k: len(v) for k, v in r.items()}
    return {"key": "model_pins", "ok": True, "result": public, "public": public, "summary": render(r)}


def after_pull(db: Any, name: str, models: List[Dict[str, Any]]) -> None:
    """A pull through OpenFist that finished: that model is pinned as pulled."""
    pin(db, [m for m in models if str(m.get("name")) == name or str(m.get("model")) == name], "pulled")
