"""10bg CAP3 B1: "open this page, click that link, tell me its title" done in code, with no model call.

The class (the browser rows of CAP1's bench, 2026-12-16 to 12-22): a goal that names the page, the link and the fact it
wants went to the planner, which made the same three or four browser calls each time around 3-16 model calls: 11-25 s a
run, 106 s at worst, and 63 s when the model had first to be loaded (run 1675: the page itself took 3 s of it).

`compile_goal` reads the goal clause by clause -- one address to open, links to click by their own words, then what to
report (title, address, main heading) -- and compiles it only when every clause is one of these; anything else is the
planner's whole. `run_step` does it, each act read back from the page: a link must be the only one with that name, the
page must have moved, and the answer is what the browser says it is on. Whatever cannot be shown fails the step, its
tab is closed, and the planner takes the goal as before. A sign-in page is never answered from: it is the planner's.

Only links: a button can send, buy or delete, and stays behind the planner and the permission door.
A fact of a JSON page ("the title of the slideshow in the JSON", CAP3 B2) is read by its key from the page's own text: the
one value with that key (under that parent), or the planner's.

Nothing here imports openfist_main; the host calls go through the ports the executor hands every delegated step."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urldefrag, urljoin

import desktop_clauses
import json_facts
import permissions

WORKFLOW = "browser.clauses"
STEP = "__browser_clauses__"
MOVE_POLLS, POLL_SECONDS = 32, 0.25        # a click's new page: 8 s at most
TITLE_POLLS = 8                            # a title written by the page's own script: 2 s at most

_URL = re.compile(r"(?:https?://|www\.)[^\s\"'<>“”]+", re.I)
_SEPARATOR = re.compile(
    r"\s*(?:[,;.]\s*)?(?:\band\s+then\b|\bthen\b|\band\b)?\s*[,]?\s+(?=(?:please\s+)?"
    r"(?:click|press|follow|tell|give|report|say|show\s+me|what(?:'s|\s+is))\b)", re.I)
_OPEN = re.compile(
    r"^(?:please\s+)?(?:open|visit|go\s+to|navigate\s+to|browse\s+to|load)\s+(?:up\s+)?(?:the\s+(?:page|site|website)\s+)?(?P<url>\S+)"
    r"(?:\s+in\s+(?:a|the|my)\s+(?:new\s+)?(?:web\s+)?browser(?:\s+(?:session|tab|window))?)?$", re.I)
_CLICK = re.compile(r"^(?:please\s+)?(?:click|press|follow)\s+(?:on\s+)?(?:the\s+)?(?P<rest>.+)$", re.I)
_LABELLED = re.compile(
    r"^(?:hyper)?link\s+(?:(?:that\s+is\s+)?(?:label+ed|called|named|titled|marked)|(?:that|which)\s+(?:says|reads)|saying|"
    r"with\s+(?:the\s+)?(?:text|label|name|words?))\s+(?P<label>.+)$", re.I)
_LABEL_LINK = re.compile(r"^(?P<label>.+?)\s+(?:hyper)?link$", re.I)
_QUOTED = re.compile(r"^[\"'“](?P<label>[^\"“”]+)[\"'”]$")
# "the first link", "the pricing link at the bottom": which one is a judgment, not a name
_NOT_A_NAME = re.compile(r"^(?:first|second|third|fourth|fifth|last|next|previous|top|bottom|only|any|other|same|right|\d+(?:st|nd|rd|th))$", re.I)
_ASK = re.compile(r"^(?:please\s+)?(?:(?:tell|give|show)\s+me|report|say|what(?:'s|\s+is|\s+are))\s+(?P<items>.+)$", re.I)
_PAGE = (r"(?:\s+(?:of|on|for)\s+(?:the|that|this)\s+(?:new\s+|resulting\s+)?(?:web\s*)?(?:page|site|website|tab)"
         r"(?:\s+(?:(?:that|which)\s+)?(?:opens|loads|appears|comes\s+up)|\s+it\s+(?:opens|goes\s+to|leads\s+to)|\s+you\s+(?:land|end\s+up)\s+on)?)?")
_LEAD = r"^(?:the\s+|its\s+)?(?:(?:exact|full|complete|final|current|new|page|page's|web|main|first|top)\s+)*"
_ITEMS = (("title", re.compile(_LEAD + r"title" + _PAGE + "$", re.I)),
          ("address", re.compile(_LEAD + r"(?:address|url)" + _PAGE + "$", re.I)),
          ("address", re.compile(r"^where\s+(?:it|that|the\s+link)\s+(?:goes|leads|takes\s+(?:me|you))(?:\s+to)?$", re.I)),
          ("heading", re.compile(_LEAD + r"heading" + _PAGE + "$", re.I)))
# What the plan needs of the tools a model may plan with. `browser_session_tabs` (where the page is now) is the service's
# own and never on that list, so asking for it here kept every goal from compiling (runs 1685, 1686); a runner that does
# not allow it refuses the call, and the planner takes the goal.
_NEEDS = {"browser_session_open", "browser_navigate", "browser_close"}


def _clauses(goal: str) -> List[str]:
    """The goal's clauses; a separator inside quotes or inside an address never splits."""
    masked = list(desktop_clauses._mask_quoted(goal))
    for m in _URL.finditer(goal):
        end = m.start() + len(m.group(0).rstrip(".,;:!?)"))
        masked[m.start():end] = "_" * (end - m.start())
    text, out, start = "".join(masked), [], 0
    for m in _SEPARATOR.finditer(text):
        if m.start() > start:
            out.append(goal[start:m.start()])
            start = m.end()
    out.append(goal[start:])
    return [c.strip(" ,;.!?") for c in out if c.strip(" ,;.!?")]


def _link_label(rest: str) -> Optional[str]:
    """The link's own words, or None when the clause does not name a link by them."""
    rest = rest.strip()
    m = _LABELLED.match(rest) or _LABEL_LINK.match(rest)
    label = m.group("label").strip() if m else rest
    quoted = _QUOTED.match(label)
    if not m and not quoted:
        return None
    label = " ".join((quoted.group("label") if quoted else label).split())
    if not label or len(label) > 120 or (not quoted and _NOT_A_NAME.match(label)):
        return None
    return label


def _asked(items: str) -> Optional[List[str]]:
    found: List[str] = []
    for part in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", items.strip()):
        kind = next((k for k, rx in _ITEMS if rx.match(part.strip())), None)
        if kind is None:
            return None
        if kind not in found:
            found.append(kind)
    return found or None


def compile_goal(goal: str, tools: Any) -> Optional[Dict[str, Any]]:
    """The goal as one `browser.clauses` workflow when every clause is one this module does; else None."""
    goal = " ".join(str(goal or "").split())
    if not _URL.search(goal) or desktop_clauses._CORRECTION.search(desktop_clauses._mask_quoted(goal)):
        return None
    clauses = _clauses(goal)
    opened = _OPEN.match(clauses[0]) if len(clauses) >= 2 else None
    if not opened or not _URL.fullmatch(opened.group("url")):
        return None
    url = opened.group("url")
    plan: List[Dict[str, Any]] = [{"op": "open", "url": url if "://" in url else "https://" + url}]
    need = set(_NEEDS)
    for i, clause in enumerate(clauses[1:], start=1):
        click, ask = _CLICK.match(clause), _ASK.match(clause)
        if click:
            label = _link_label(click.group("rest"))
            if not label or permissions.classify("browser_click", {"text": label}, goal):
                return None                      # not a link named by its words, or an act that asks him first
            plan.append({"op": "click", "label": label})
            need |= {"browser_find_element", "browser_click"}
        elif ask and i == len(clauses) - 1 and json_facts.asked(ask.group("items")) is not None:
            plan.append({"op": "json", "facts": json_facts.asked(ask.group("items"))})
            need |= {"browser_extract"}
        elif ask and i == len(clauses) - 1:
            items = _asked(ask.group("items"))
            if not items:
                return None
            plan.append({"op": "report", "items": items})
            need |= {"browser_extract"} if "heading" in items else set()
        else:
            return None
    if plan[-1]["op"] not in ("report", "json") or not need <= set(tools or ()):
        return None                              # nothing asked back: the open-a-page skill's, or the planner's
    return {"workflow": WORKFLOW, "evidence": "captured",      # every fact is read from the browser: no model verdict
            "inputs": {"clauses": clauses, "plan": plan}, "steps": [{"tool": STEP, "args": {"plan": plan}}]}


async def _tabs(run: Any, sid: str, **extra: Any) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    ok, payload, _ = await run.call("browser_session_tabs", {"session_id": sid, **extra})
    rows = [r for r in (payload.get("tabs") or []) if isinstance(r, dict)] if ok else []
    return next((r for r in rows if r.get("current")), {}), rows


def _same(a: str, b: str) -> bool:
    return urldefrag(str(a or ""))[0].rstrip("/") == urldefrag(str(b or ""))[0].rstrip("/")


async def _click(run: Any, sid: str, label: str) -> str:
    """Click the one link with this name and see the page move; '' when it did, else why not."""
    before, rows = await _tabs(run, sid)
    if not before:
        return "the page could not be read before the click"
    selector = f"role=link[name={json.dumps(label, ensure_ascii=False)}i]"
    ok, found, err = await run.call("browser_find_element", {"session_id": sid, "selector": selector, "limit": 50})
    if not ok:
        return f"the links could not be read: {err}"
    links = [e for e in (found.get("elements") or []) if isinstance(e, dict)]
    targets = {urljoin(str(before.get("url") or ""), str(e.get("href") or "")) for e in links if str(e.get("href") or "").strip()}
    if not links:
        return f"no link named “{label}” on the page"
    if int(found.get("total_found") or 0) != len(links) or len(targets) != 1 or not all(str(e.get("href") or "").strip() for e in links):
        return f"more than one link is named “{label}”, or it has no address of its own"
    target = targets.pop()
    if not target.lower().startswith(("http://", "https://")):
        return f"the link “{label}” does not open a page"
    ok, _, err = await run.call("browser_click", {"session_id": sid, "selector": selector, "timeout_ms": 6000})
    if not ok:
        return f"could not click “{label}”: {err}"
    if _same(target, str(before.get("url"))):
        return ""                                # a link to the page it is on
    already = sum(1 for r in rows if _same(str(r.get("url")), target))
    for _ in range(MOVE_POLLS):
        now, rows = await _tabs(run, sid)
        if now and not _same(str(now.get("url")), str(before.get("url"))):
            return ""
        fresh = [r for r in rows if not r.get("current") and _same(str(r.get("url")), target)]
        if len(fresh) > already:                 # it opened a tab of its own: that tab is the page now
            await _tabs(run, sid, activate=fresh[-1].get("index"))
            return ""
        await run.ports.sleep(POLL_SECONDS)
    return f"clicked “{label}”, but the page did not change"


async def _report(run: Any, sid: str, items: List[str]) -> Tuple[str, Dict[str, str]]:
    now, _ = await _tabs(run, sid)
    for _ in range(TITLE_POLLS if "title" in items else 0):
        if str(now.get("title") or "").strip():
            break
        await run.ports.sleep(POLL_SECONDS)
        now, _ = await _tabs(run, sid)
    facts = {"address": str(now.get("url") or "").strip(), "title": " ".join(str(now.get("title") or "").split())[:300]}
    if "heading" in items:
        ok, page, _ = await run.call("browser_extract", {"session_id": sid, "mode": "summary"})
        headings = ((page.get("document") or {}).get("headings") or []) if ok else []
        facts["heading"] = " ".join(str(headings[0]).split())[:300] if headings else ""
    missing = [k for k in items if not facts.get(k)]
    return (f"the page shows no {missing[0]}" if missing else ""), facts


async def _do(run: Any, plan: List[Dict[str, Any]], state: Dict[str, Any]) -> str:
    """Every clause in order; '' when all were done and read back, else why it stopped."""
    for op in plan:
        if op["op"] == "open":
            ok, opened, err = await run.call("browser_session_open", {"browser": "chromium"}, 60)
            state["sid"] = str(opened.get("session_id") or "")
            if not ok or not state["sid"]:
                return f"the browser did not open: {err or 'no session'}"
            ok, landed, err = await run.call("browser_navigate", {"session_id": state["sid"], "url": op["url"]}, 45)
            if not ok:
                return f"{op['url']} did not open: {err}"
            page = {"url": landed.get("url"), "title": landed.get("title"), "status": landed.get("status_code")}
        elif op["op"] == "click":
            why = await _click(run, state["sid"], op["label"])
            if why:
                return why
            page, _ = await _tabs(run, state["sid"])
        elif op["op"] == "json":
            ok, read, err = await run.call("browser_extract", {"session_id": state["sid"], "mode": "html"})
            why, said = json_facts.answer(read.get("value"), op["facts"]) if ok else (f"the page could not be read: {err}", [])
            if why:
                return why
            page, _ = await _tabs(run, state["sid"])
            state["facts"] = {"address": str(page.get("url") or "").strip(), "json": said}
            state["items"] = ["json"]
        else:
            why, state["facts"] = await _report(run, state["sid"], op["items"])
            if why:
                return why
            state["items"], page = op["items"], {"url": state["facts"]["address"], "title": state["facts"]["title"]}
        if run.ports.is_sign_in(title=page.get("title") or "", url=page.get("url") or "", status=page.get("status")):
            return "the page asks for a sign-in"
    return ""


def _sentence(items: List[str], facts: Dict[str, Any]) -> str:
    if items == ["json"]:
        return " ".join(facts["json"]) + (f" (Read from {facts['address']})" if facts["address"] else "")
    lines = {"title": "The page title is “{}”.", "address": "The page's address is {}", "heading": "Its main heading is “{}”."}
    said = [lines[k].format(facts[k]) for k in items]
    if "address" not in items:
        said.append(f"(Read from {facts['address']})")
    return " ".join(said)


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    plan = (raw_step.get("args") or {}).get("plan") or []
    run, state = desktop_clauses._Run(ports), {}
    why = await _do(run, plan, state)
    if why and state.get("sid"):
        await run.call("browser_close", {"session_id": state["sid"]})      # the planner opens its own
    ok = not why
    summary = _sentence(state["items"], state["facts"]) if ok else why[:1].upper() + why[1:] + "."
    public = {"ok": ok, "clauses": len(plan), "steps": run.steps, **({"facts": state["facts"]} if ok else {"error": why})}
    return {"key": "browser_clauses", "ok": ok, "result": public, "public": public, "summary": summary}
