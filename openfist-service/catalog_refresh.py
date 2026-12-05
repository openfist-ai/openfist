"""catalog_refresh.py -- 11de: the downloadable-model list stays true to the registry.

The owner, 2026-10-02: "I went through openfist settings, looking for gemma4:12b / 26b / qwen3.6:27b ... but it did not
return anything... why is this model not in openfist's llm list?" Because the list (model-catalog.json, §11an) was a
hand-written snapshot dated 2026-09-10 that did not know the gemma4 family at all -- not even the model that was
running as main. The snapshot is still the list (typing filters it locally; no keystroke reaches the network), but:

  * it is dated, and the Settings box SAYS the date when nothing matches, with "any tag still downloads";
  * "refresh the model list" (or the button under the box) re-reads every entry's size and existence from the
    registry the pulls already go to (registry.ollama.ai, one manifest per entry, through the host's plain-HTTP
    fetch session, each request in the egress log under opt_in=models:catalog), and writes an OVERLAY beside the
    memory database -- the mounted file is read-only in the container and stays the owner's to edit. A tag the
    registry no longer has is dropped from the suggestions; a size is the sum of the manifest's layers, exact.

The registry has no "list all tags" API, so NEW models still arrive by editing the file (or a release); what the
refresh guarantees is that nothing offered is stale or gone.
"""
import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import Request
from fastapi.responses import JSONResponse

import model_management

WORKFLOW = "models.catalog_refresh"
REGISTRY_HOST = "registry.ollama.ai"
MANIFEST_URL = "https://" + REGISTRY_HOST + "/v2/library/{repo}/manifests/{tag}"
OVERLAY_NAME = "model-catalog.refreshed.json"
_PHRASE_RE = re.compile(r"^(?:please\s+)?(?:refresh|update|re-?check|recheck)\s+(?:the\s+|my\s+)?(?:models?|llms?|download(?:able)?(?:\s+models?)?)\s*(?:list|catalog|catalogue|suggestions)(?:\s+from\s+the\s+registry)?[.!]?$", re.IGNORECASE)
_ROUTE: Dict[str, Any] = {}


# ----------------------------------------------------------------------------- the list, with the last refresh overlaid
def overlay_path(db_path: Any) -> Path:
    return Path(str(db_path)).resolve().parent / OVERLAY_NAME


def _mtime(path: Any) -> Optional[float]:
    try:
        return Path(str(path)).stat().st_mtime
    except OSError:
        return None


def read_overlay(path: Any) -> Dict[str, Any]:
    try:
        data = json.loads(Path(str(path)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def apply_overlay(entries: List[Dict[str, Any]], overlay: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Exact sizes from the last refresh win over the file's approximations; a tag the registry no longer has is not offered."""
    sizes = overlay.get("sizes") if isinstance(overlay.get("sizes"), dict) else {}
    gone = {str(n) for n in (overlay.get("unavailable") or [])}
    out: List[Dict[str, Any]] = []
    for e in entries:
        name = str(e.get("name") or "")
        if name in gone:
            continue
        row = dict(e)
        if name in sizes and int(sizes[name] or 0) > 0:
            row["size"] = int(sizes[name])
            row["size_source_detail"] = "registry manifest"
        out.append(row)
    return out


def load(catalog_path: Any, overlay: Any, cache: Dict[str, Any], logger: Any = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """The entries (overlay applied) and the file's load errors, re-read when either file changes. `cache` keeps
    mtime/entries/errors/updated across calls."""
    stamp = (_mtime(catalog_path), _mtime(overlay))
    if stamp != cache.get("mtime"):
        entries, errors = model_management.load_catalog(catalog_path)
        ov = read_overlay(overlay)
        cache.update({"mtime": stamp, "entries": apply_overlay(entries, ov), "errors": errors,
                      "updated": str(ov.get("updated") or _file_updated(catalog_path) or ""), "refreshed_at": str(ov.get("updated") or "")})
        if logger is not None:
            for err in errors:
                logger.warning("model catalog %s: %s", err.get("entry"), err.get("error"))
    return list(cache.get("entries") or []), list(cache.get("errors") or [])


def _file_updated(catalog_path: Any) -> str:
    try:
        return str(json.loads(Path(str(catalog_path)).read_text(encoding="utf-8")).get("updated") or "")
    except (OSError, ValueError, AttributeError):
        return ""


# ----------------------------------------------------------------------------- the registry's word
def manifest_url(name: str) -> str:
    repo, _, tag = str(name or "").partition(":")
    return MANIFEST_URL.format(repo=repo.strip(), tag=(tag or "latest").strip())


def size_from_manifest(text: str) -> int:
    """The download size of a tag: the sum of its layers plus the config blob; 0 when the text is not a manifest."""
    try:
        data = json.loads(str(text or "").strip())
    except ValueError:
        # the fetch session wraps a JSON body in <pre> when it renders it as a page
        m = re.search(r"\{.*\}", str(text or ""), re.S)
        if not m:
            return 0
        try:
            data = json.loads(m.group(0))
        except ValueError:
            return 0
    if not isinstance(data, dict) or not isinstance(data.get("layers"), list):
        return 0
    total = sum(int((layer or {}).get("size") or 0) for layer in data["layers"] if isinstance(layer, dict))
    total += int(((data.get("config") or {}) if isinstance(data.get("config"), dict) else {}).get("size") or 0)
    return int(total)


async def _call(ports: Any, tool: str, args: Dict[str, Any], timeout: int = 60) -> Dict[str, Any]:
    raw = await ports.execute_tool(tool=tool, args=args, timeout_seconds=int(timeout))
    inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
    inner = inner if isinstance(inner, dict) else {}
    nested = inner.get("result") if isinstance(inner.get("result"), dict) else None
    if nested and any(k in nested for k in ("ok", "session_id", "value", "error", "detail", "status_code")):
        inner = nested
    ok = bool(inner.get("ok", (raw or {}).get("ok", False))) if inner else bool((raw or {}).get("ok", False))
    return {**inner, "ok": ok, "error": str(inner.get("error") or inner.get("detail") or (raw or {}).get("error") or "")}


def _record(ports: Any, url: str, allowed: bool, received: int, reason: str) -> None:
    rec = getattr(ports, "record_egress", None)
    if rec is None:
        return
    try:
        rec(server=REGISTRY_HOST, tool="catalog_refresh", url=url, allowed=allowed, classification="internet", bytes=len(url),
            received=int(received), reason=reason, opt_in="models:catalog")
    except Exception:  # pylint: disable=broad-except
        pass


async def refresh(ports: Any, entries: List[Dict[str, Any]], overlay: Any) -> Dict[str, Any]:
    """One manifest per entry through the host's fetch session; the overlay written at the end. Never raises."""
    report: Dict[str, Any] = {"ok": True, "checked": 0, "updated": [], "unavailable": [], "errors": [], "unchanged": 0}
    opened = await _call(ports, "browser_session_open", {"browser": "http-fetch", "headless": True}, 30)
    sid = str(opened.get("session_id") or "")
    if not sid:
        report.update({"ok": False, "errors": [f"could not open a fetch session ({opened.get('error') or 'no session'})"]})
        return report
    sizes: Dict[str, int] = {}
    gone: List[str] = []
    try:
        for e in entries:
            name = str(e.get("name") or "")
            url = manifest_url(name)
            nav = await _call(ports, "browser_navigate", {"session_id": sid, "url": url}, 60)
            if not nav["ok"]:
                # the host's fetch session raises on 4xx: a 404 is the registry saying the tag is gone, nothing else is
                if "404" in nav["error"]:
                    _record(ports, url, True, 0, "404")
                    gone.append(name)
                    report["unavailable"].append(name)
                    report["checked"] += 1
                else:
                    _record(ports, url, False, 0, nav["error"] or "navigation failed")
                    report["errors"].append(f"{name}: {nav['error'] or 'could not reach the registry'}")
                continue
            page = await _call(ports, "browser_extract", {"session_id": sid, "mode": "html"}, 30)
            raw = str(page.get("value") or "")
            _record(ports, url, True, len(raw), "")
            size = size_from_manifest(raw)
            report["checked"] += 1
            if size <= 0:
                if "404" in raw[:200] or "not found" in raw[:200].lower():
                    gone.append(name)
                    report["unavailable"].append(name)
                else:
                    report["errors"].append(f"{name}: the registry's answer was not a manifest")
                continue
            sizes[name] = size
            if int(e.get("size") or 0) != size:
                report["updated"].append({"name": name, "was": int(e.get("size") or 0), "now": size})
            else:
                report["unchanged"] += 1
    finally:
        try:
            await _call(ports, "browser_close", {"session_id": sid}, 15)
        except Exception:  # pylint: disable=broad-except
            pass
    if sizes or gone:
        stamp = time.strftime("%Y-%m-%d", time.gmtime())
        try:
            Path(str(overlay)).write_text(json.dumps({"updated": stamp, "sizes": sizes, "unavailable": gone}, indent=1), encoding="utf-8")
            report["written"] = str(overlay)
            report["stamp"] = stamp
        except OSError as exc:
            report["errors"].append(f"could not write {overlay}: {exc}")
    report["ok"] = report["ok"] and not (report["errors"] and not sizes)
    return report


def summary(report: Dict[str, Any], total: int) -> str:
    if not report.get("ok") and not report.get("checked"):
        return "I couldn't refresh the model list: " + "; ".join(report.get("errors") or ["no answer from the registry"]) + "."
    bits = [f"Checked {report.get('checked', 0)} of {total} listed models against the registry."]
    upd = report.get("updated") or []
    if upd:
        bits.append("Sizes corrected: " + ", ".join(f"{u['name']} ({u['was'] / 1e9:.1f} -> {u['now'] / 1e9:.1f} GB)" for u in upd[:8]) + ("" if len(upd) <= 8 else f" and {len(upd) - 8} more") + ".")
    if report.get("unavailable"):
        bits.append("No longer on the registry (dropped from the suggestions): " + ", ".join(report["unavailable"]) + ".")
    if report.get("errors"):
        bits.append("Could not check: " + "; ".join(report["errors"][:5]) + ".")
    if not upd and not report.get("unavailable") and not report.get("errors"):
        bits.append("Every size was already right.")
    return " ".join(bits)


# ----------------------------------------------------------------------------- the owner's phrase and the route
def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    return {"action": "refresh"} if text and len(text) <= 80 and _PHRASE_RE.match(text) else None


def compile_catalog_refresh(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    missing = [t for t in ("browser_session_open", "browser_navigate", "browser_extract") if t not in host_tools_set]
    if missing:
        parsed = {"action": "unavailable", "tools": missing}
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__catalog_refresh__", "args": parsed}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    if args.get("action") == "unavailable":
        return {"key": "catalog_refresh", "ok": False, "result": {"unavailable": args.get("tools")}, "public": {},
                "summary": "I can't reach the registry from this host: the fetch session tools are not available."}
    run = _ROUTE.get("refresh")
    if run is None:
        return {"key": "catalog_refresh", "ok": False, "result": {}, "public": {}, "summary": "The model list refresh is not wired."}
    report, total = await run()
    return {"key": "catalog_refresh", "ok": bool(report.get("ok")), "result": report, "public": {k: report.get(k) for k in ("checked", "updated", "unavailable", "errors", "stamp")},
            "summary": summary(report, total)}


async def api_refresh(request: Request) -> JSONResponse:
    run = _ROUTE.get("refresh")
    if run is None:
        return JSONResponse({"detail": "the model list refresh is not wired"}, status_code=503)
    report, total = await run()
    return JSONResponse({**report, "total": total, "summary": summary(report, total)}, status_code=200 if report.get("ok") else 502)


def register_routes(app: Any, run_refresh: Callable[[], Any]) -> None:
    """POST /api/models/catalog/refresh (behind the login) -> the refresh report; `run_refresh()` -> (report, total)."""
    _ROUTE["refresh"] = run_refresh
    app.add_api_route("/api/models/catalog/refresh", api_refresh, methods=["POST"])
