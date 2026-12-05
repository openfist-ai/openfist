"""research_read.py -- the research lane's page reader (`__research_read__`), out of openfist_main (11et.5).

The research lane searches in bursts, then reads the top results' pages and hands one digest to the synthesis step.
Moved here whole from the executor, with two changes found by the H7 live check (2026-11-29, runs 475-478):

  * pages are read in the host's "readable" mode -- the page's own words, script and style left out -- not "text",
    which is a twelve-line preview: a store's search page was all navigation in those twelve lines, so not one of ten
    results counted as read;
  * a step may name pages to read FIRST (`pages`: [{url, title}]) -- a store's own search page, sorted by price -- and
    read them in a real browser (`page_browser: "chromium"`, headless, one page at a time): those pages draw their
    listings with script, which a plain fetch never sees. With `prices`, a long page is cut to the lines around its
    prices, so the listings are what reach the model.

11et.11 (the live check of 2026-11-29, runs 504-507): eBay answered OpenFist's visible browser with its error page
(HTTP 403) and the answer said "eBay pages did not come back with any matching results"; Craigslist's page was read but
the answer never mentioned it; and a junk Bing result (a flights site, "please verify that you are a real user") was
read as a source. Now each named page's outcome is kept (`research_store_outcomes`: read / refused with its status /
empty), the digest says a refused store refused, and a search result that shares no word with the question is not read.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

MIN_PAGE_CHARS = 400          # less is a cookie wall or a script shell, not a source
PAGE_CHARS = 4000             # what one page may put in the digest
SETTLE_MS = 2500              # a scripted page's listings arrive after load
VISIBLE_SETTLE_MS = 5000      # a visible browser draws a store's listings more slowly (eBay needed ~5 s, 2026-11-29)
_MONEY = re.compile(r"(?:US\$|\$|USD\s?)\s?\d{1,3}(?:,\d{3})*(?:\.\d{2})?(?!\d)")

Call = Callable[..., Awaitable[Dict[str, Any]]]


_UNIT_GAP = re.compile(r"(\d)\s+(gb|tb|mb|inch|in|hz|mp|mah|w)\b", re.I)


BLOCK_LINES = 8               # a listing's name can sit several lines above its price (rating, "bought", badges)


def price_excerpt(text: str, limit: int = PAGE_CHARS, match: Any = ()) -> str:
    """Each price with its listing -- the lines since the price before it, at most BLOCK_LINES above, and one below --
    in page order, up to the limit. With `match` (the item's words with digits in them), the listings that name all
    of them come first: on a store's search page the item's own listings, not the cases and older models (11et.7).
    Run 489: Amazon's titles sat four to six lines above their prices, so a two-line window cut every title off."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    priced = [i for i, ln in enumerate(lines) if _MONEY.search(ln)]
    if not priced:
        return str(text or "")[:limit]
    blocks: List[List[int]] = []
    prev = -1
    for i in priced:
        start = max(prev + 1, i - BLOCK_LINES)
        blocks.append(list(range(start, min(len(lines), i + 2))))
        prev = i
    tokens = [str(t).lower() for t in (match or []) if str(t).strip()]
    if tokens:
        def names_it(block: List[int]) -> bool:
            text_of = _UNIT_GAP.sub(r"\1\2", " ".join(lines[j] for j in block).lower())
            return all(t in text_of for t in tokens)
        blocks = [b for b in blocks if names_it(b)] + [b for b in blocks if not names_it(b)]
    out, size, used = [], 0, set()
    for block in blocks:
        part = [lines[j] for j in block if j not in used]
        cost = sum(len(x) + 1 for x in part)
        if size + cost > limit:
            if out:
                break
            part, cost = part[-3:], sum(len(x) + 1 for x in part[-3:])
        out.extend(part)
        used.update(block)
        size += cost
    return "\n".join(out)


_FILLER_WORDS = frozenset("""a an and the of for on in at to is are was what whats who how much many where when which
    cheapest cheap best lowest price prices cost costs buy deal deals available market sale near me my any one right now
    today latest new used""".split())


def topic_words(query: str) -> List[str]:
    """The question's own words that a relevant page would share (11et.11): not filler, two letters or more."""
    words = re.findall(r"[a-z0-9][a-z0-9.\-]*", _UNIT_GAP.sub(r"\1\2", str(query or "").lower()))
    return list(dict.fromkeys(w for w in words if len(w) >= 2 and w not in _FILLER_WORDS and not w.startswith("site:")))


def relevant(result: Dict[str, str], words: List[str]) -> bool:
    """A search result is worth reading when its title, snippet or address shares a word with the question (two when the
    question has three or more). Run 506: Bing answered a MacBook search with a flights site."""
    if not words:
        return True
    hay = _UNIT_GAP.sub(r"\1\2", " ".join(str(result.get(k) or "") for k in ("title", "snippet", "url")).lower())
    hits = sum(1 for w in words if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", hay))
    return hits >= (2 if len(words) >= 3 else 1)


def ranked_results(context: Dict[str, Any], bursts: int, words: Optional[List[str]] = None) -> Tuple[List[Dict[str, str]], set]:
    seen: set = set()
    ranked: List[Dict[str, str]] = []
    for i in range(1, bursts + 1):
        payload = context.get(f"research_{i}")
        results = payload.get("value") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            continue
        for r in results:
            if not isinstance(r, dict):
                continue
            url, title = str(r.get("url") or "").strip(), str(r.get("title") or "").strip()
            if not title or not url.lower().startswith("http") or url in seen:
                continue
            seen.add(url)
            ranked.append({"url": url, "title": title, "snippet": str(r.get("snippet") or "").strip()})
    if words:
        kept = [r for r in ranked if relevant(r, words)]
        ranked = kept or ranked          # never worse than before: nothing relevant -> read what there is
    return ranked, seen


async def _read(call: Call, unwrap: Callable[[Any], Dict[str, Any]], session: str, url: str, timeout: int,
                settle: int = 0, meta: Optional[Dict[str, Any]] = None) -> str:
    nav = await call(tool="browser_navigate", args={"session_id": session, "url": url}, timeout_seconds=timeout)
    if meta is not None:
        landed = unwrap(nav) if isinstance(nav, dict) else {}
        meta.update(status=landed.get("status_code"), title=str(landed.get("title") or "")[:120])
    if not bool(nav.get("ok", False)):
        return ""
    if settle:
        try:
            await call(tool="browser_wait", args={"session_id": session, "timeout_ms": int(settle)}, timeout_seconds=timeout)
        except Exception:  # pylint: disable=broad-except
            pass          # a wait that times out still leaves the page as it is
    ext = await call(tool="browser_extract", args={"session_id": session, "mode": "readable"}, timeout_seconds=timeout)
    body = unwrap(ext)
    value = body.get("value") if isinstance(body, dict) else None
    return "\n".join(re.sub(r"[ \t]+", " ", ln).strip() for ln in str(value or "").splitlines() if ln.strip())


async def _session(call: Call, unwrap: Callable[[Any], Dict[str, Any]], browser: str, timeout: int, headless: bool = True) -> str:
    opened = await call(tool="browser_session_open", args={"browser": browser, "headless": headless}, timeout_seconds=timeout)
    return str(unwrap(opened).get("session_id") or "")


async def _close(call: Call, session: str) -> None:
    if session:
        try:
            await call(tool="browser_close", args={"session_id": session}, timeout_seconds=10)
        except Exception:  # pylint: disable=broad-except
            pass          # a leaked session must not cost the answer


async def run(raw_step: Dict[str, Any], context: Dict[str, Any], call: Call, unwrap: Callable[[Any], Dict[str, Any]],
              step_timeout: int, log: Any) -> Tuple[str, bool]:
    """Fill research_digest / research_source_count / research_pages_read; ('', ok) or (why it failed, False)."""
    args = raw_step.get("args") or {}
    max_pages = max(1, min(6, int(args.get("max_pages") or 4)))
    bursts = int(args.get("count") or 0)
    prices = bool(args.get("prices"))
    match = [str(t) for t in (args.get("match") or [])]
    shared = str(context.get("browser_session_id") or "")
    timeout = min(25, int(step_timeout or 25))
    ranked, seen = ranked_results(context, bursts, [str(w) for w in (args.get("words") or [])])
    pages: List[Dict[str, str]] = []
    outcomes: Dict[str, Dict[str, Any]] = {}
    context["research_store_outcomes"] = outcomes

    # named pages first, in a real browser when asked, one at a time (a browser has one page lock on the host)
    named = [p for p in (args.get("pages") or []) if isinstance(p, dict) and str(p.get("url") or "").lower().startswith("http")]
    if named:
        browser = str(args.get("page_browser") or "http-fetch")
        own = ""
        try:
            visible = browser != "http-fetch" and args.get("page_headless") is False   # 11et.10: stores wall off a hidden one
            own = await _session(call, unwrap, browser, timeout, headless=not visible)
            for p in named[:max_pages]:
                url = str(p["url"])
                seen.add(url)
                meta: Dict[str, Any] = {}
                try:
                    text = await _read(call, unwrap, own or shared, url, timeout,
                                       settle=(VISIBLE_SETTLE_MS if visible else SETTLE_MS) if browser != "http-fetch" else 0,
                                       meta=meta)
                except Exception as exc:  # pylint: disable=broad-except
                    log.info("research read failed for %s: %s", url, exc)
                    outcomes[url] = {"state": "failed", "why": f"{type(exc).__name__}"}
                    continue
                status = meta.get("status")
                if isinstance(status, int) and status >= 400:
                    outcomes[url] = {"state": "refused", "status": status, "title": meta.get("title") or ""}
                elif len(text) >= MIN_PAGE_CHARS:
                    pages.append({"url": url, "title": str(p.get("title") or url), "text": text})
                    outcomes[url] = {"state": "read", "prices": len(_MONEY.findall(text))}
                else:
                    outcomes[url] = {"state": "empty", "chars": len(text), "title": meta.get("title") or ""}
        except Exception as exc:  # pylint: disable=broad-except
            log.info("research: the named pages could not be opened: %s", exc)
        finally:
            await _close(call, own)

    # 11be: the search results' pages CONCURRENTLY, each in its own fetch session (one http-fetch session holds one
    # "current page", so four navigates through one would read each other's pages)
    async def one(item: Dict[str, str]) -> Optional[Dict[str, str]]:
        own = ""
        try:
            own = await _session(call, unwrap, "http-fetch", timeout)
            text = await _read(call, unwrap, own or shared, item["url"], timeout)
        except Exception as exc:  # pylint: disable=broad-except
            log.info("research fetch failed for %s: %s", item["url"], exc)
            return None
        finally:
            await _close(call, own)
        return {**item, "text": text} if len(text) >= MIN_PAGE_CHARS else None

    room = max(0, max_pages - len(pages))
    settled = await asyncio.gather(*(one(it) for it in ranked[:room]), return_exceptions=True) if room else []
    for outcome in settled:
        if isinstance(outcome, dict):
            pages.append(outcome)
        elif isinstance(outcome, BaseException):
            log.info("research fetch raised: %s", outcome)

    chunks = [f"SOURCE: {pg['title']}\nURL: {pg['url']}\n" + (price_excerpt(pg["text"], match=match) if prices else pg["text"][:PAGE_CHARS])
              for pg in pages]
    for p in named:                       # 11et.11: a store that refused is said to have refused, never "no results"
        o = outcomes.get(str(p.get("url")))
        if o and o["state"] in ("refused", "empty", "failed"):
            how = (f"answered this PC's browser with an error page (HTTP {o['status']})" if o["state"] == "refused"
                   else "showed no listings to this PC's browser" if o["state"] == "empty" else "could not be opened")
            chunks.append(f"STORE NOT READ: {str(p.get('title') or p['url']).split(' search:')[0]} {how}. "
                          "Do not say it had no results; say it could not be read.")
    if not chunks:
        # the snippets rather than nothing -- and said to be snippets, so a guess never reads like a page that was read
        chunks = [f"SEARCH RESULT ONLY (page could not be read): {r['title']}\n{r['url']}\n{r['snippet']}" for r in ranked[:8]]
    context["research_digest"] = "\n\n---\n\n".join(chunks) if chunks else "(no search results came back)"
    context["research_source_count"] = len(seen)
    context["research_pages_read"] = len(pages)
    # §11ax.2: zero results is a FAILED research run: an empty digest and a question get answered from memory
    if not seen:
        return "every search came back empty (no results retrieved), so there was nothing to research from", False
    return "", bool(chunks)
