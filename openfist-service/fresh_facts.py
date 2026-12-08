"""fresh_facts.py -- H7 (REQUIREMENTS 11et, PLAN 10an): a question about today's world gets today's answer.

2026-11-28, 11:44 PM, the owner: "What's the cheapest MacBook Pro M4 max 64gb 1tb ssd available on the market?" got
the model's memory of a price; "What about places like Amazon, eBay and Craigslist?" got an essay on three
companies; "Can you look them up and send me links on the cheapest one?" got "I cannot look up real-time pricing";
"Sure you can. Use my web browser." spent 33 steps and said "I did not finish this". The logs (runs 459-462): the
documents lane claimed the first three (one rare shared word -- "market", "Amazon", "links" -- in his notes), and
the follow-ups lost their subject.

One gate, asked before the documents lane: a question about prices, availability, stores and today's facts -- or a
follow-up to one -- is a web lookup, compiled as the search the chat already runs (results with links, the captured
output as the evidence), with the follow-up's subject carried from the question it follows. A request to ACT on a site
("open amazon and search for ...", "add it to my cart") is not a question and is left to the browser paths; a
question that names the owner's own documents stays theirs. Generic: no site list of his, no place in code.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from own_machine import asks_about_this_pc   # 11fj.1: the PC answers questions about itself
from research_read import topic_words        # 11et.11: a search result sharing no word with the question is not read
from urllib.parse import quote_plus

_TODAY = re.compile(
    r"\b(?:cheapest|cheaper|lowest\s+price|best\s+(?:price|deal)s?|deals?\s+on|on\s+sale|for\s+sale|in\s+stock|out\s+of\s+stock|"
    r"available\s+(?:on\s+the\s+market|now|to\s+buy|online|for\s+(?:sale|purchase))|on\s+the\s+market|listings?|"
    r"where\s+(?:can\s+i|to|do\s+i)\s+(?:buy|get|find)|near\s+me|prices?\b|pricing|how\s+much\s+(?:is|are|does|do|would|will)|"
    r"(?:what|how\s+much)\s+(?:does|do|is|are)\s+.{2,60}\s+cost|"
    r"scores?\b|who\s+won|standings|showtimes?|news\b|headlines?|weather\b|forecast\b|"
    r"(?:latest|current|newest)\s+(?:version|release|model|price|rate)|who\s+is\s+the\s+current|right\s+now|as\s+of\s+today|today'?s)",
    re.I)
_STORES = re.compile(
    r"\b(?:amazon|ebay|craigslist|(?:facebook\s+)?marketplace|best\s*buy|walmart|target|costco|newegg|b\s*&\s*h|swappa|"
    r"back\s*market|offerup|etsy|aliexpress|home\s+depot|lowe'?s|micro\s*center|apple\s+store)\b", re.I)
_LOOKUP = re.compile(
    r"\b(?:look\s+(?:it|them|that|this|those|these)\s+up|look\s+up\b|search\s+(?:for|the\s+web|online)|google\s+(?:it|that)|"
    r"find\s+me\s+(?:a\s+)?links?|send\s+me\s+(?:the\s+)?links?|links?\s+(?:to|for|on)\b)", re.I)
_FOLLOWUP = re.compile(
    r"^(?:(?:and\s+)?(?:what|how)\s+about\b|and\s+(?:on|at|in|from|what)\b|(?:can|could|would|will)\s+you\s+(?:look|search|check|find|send|get)\b|"
    r"(?:look|search)\s+(?:them|it|those|that|these)\s+up|(?:please\s+)?(?:send|give|show)\s+me\s+(?:the\s+)?links?|"
    r"(?:sure|yes|yeah|yep|ok|okay|of\s+course)\b|use\s+my\s+(?:web\s+)?browser|go\s+ahead|do\s+it\b|the\s+cheapest\s+one)", re.I)
_OWN_DOCS = re.compile(
    r"\b(?:my|our)\s+(?:documents?|docs|files?|notes?|resume|resumes|cv|emails?|folders?|pdfs?|spreadsheets?|records?)\b|"
    r"\bin\s+(?:the\s+)?(?:documents?|files?)\s+(?:i|you)\b", re.I)
_ACT = re.compile(
    r"^(?:please\s+)?(?:open|go\s+to|navigate|click|type|log\s*in|sign\s*in|add\s+.{0,40}\s+to\s+(?:my\s+|the\s+)?cart|buy|order|purchase|checkout|"
    r"download|install|fill\s+in|book|reserve|subscribe)\b", re.I)
# a question about the owner's own machine is answered from the machine, never from the web ("what programs are running
# right now", "how much disk space is on my system")
_OWN_MACHINE = re.compile(
    r"\b(?:my|this|our)\s+(?:pc|computer|laptop|desktop|machine|system|drives?|disks?|gpu|cpu|ram|memory|screen|network|"
    r"router|wi-?fi|printer|phone)\b|\b(?:programs?|processes|apps?|applications?|services?|windows)\s+(?:are\s+|is\s+)?"
    r"(?:running|open|installed|using)\b|\bon\s+(?:my|this)\s+(?:pc|computer|machine|system)\b", re.I)
_QUESTION = re.compile(r"\?\s*$|^(?:what|what's|whats|where|which|who|how|is|are|do|does|can|could|would|will|any|find|show|list|compare)\b", re.I)
_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and|also)\s*,?\s*)?(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+)?"
                   r"(?:tell\s+me\s+|find\s+(?:me\s+)?|look\s+up\s+|search\s+for\s+|check\s+)?", re.I)
_QLEAD = re.compile(r"^(?:what(?:'s|s|\s+is|\s+are)|where(?:'s|\s+is|\s+are|\s+can\s+i\s+(?:buy|get|find))|which|who(?:'s|\s+is)|is|are|do|does)\s+"
                    r"(?:the\s+|a\s+|an\s+)?", re.I)
MAX_BACK = 4


def _text(turn: Any) -> str:
    return str(turn.get("content") if isinstance(turn, dict) else turn or "").strip()


def is_followup(goal: str) -> bool:
    return bool(_FOLLOWUP.search(str(goal or "").strip()))


def needs_today(goal: str, action_patterns: Sequence[Any] = ()) -> bool:
    """A question whose answer is today's world: prices, availability, stores, scores, news, current versions. Not a
    request to act on a site, and not a question about the owner's own documents."""
    g = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not g or len(g) > 600 or _OWN_DOCS.search(g) or _ACT.search(g) or _OWN_MACHINE.search(g) or asks_about_this_pc(g):
        return False
    if any(p.search(g) for p in action_patterns if p is not None) and not _LOOKUP.search(g):
        return False
    return bool(_TODAY.search(g) or _LOOKUP.search(g) or (_STORES.search(g) and _QUESTION.search(g)))


def _user_turns(recent_turns: Optional[Iterable[Any]], goal: str) -> List[str]:
    turns = [_text(t) for t in (recent_turns or []) if not isinstance(t, dict) or t.get("role", "user") == "user"]
    turns = [t for t in turns if t]
    if turns and turns[-1] == str(goal or "").strip():
        turns = turns[:-1]                                   # the current goal is not its own context
    return turns


def resolve(goal: str, recent_turns: Optional[Iterable[Any]] = None, action_patterns: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
    """{"query", "resolved_from"} for a today question or a follow-up to one; None otherwise. A follow-up carries the
    subject of the question it follows ("the cheapest MacBook Pro ...") plus any places it adds ("Amazon, eBay ...")."""
    g = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not g:
        return None
    if not is_followup(g):
        return {"query": g, "resolved_from": ""} if needs_today(g, action_patterns) else None
    places = _STORES.findall(g)
    subject = ""
    for earlier in reversed(_user_turns(recent_turns, g)[-MAX_BACK:]):
        if is_followup(earlier):
            places = _STORES.findall(earlier) + places
            continue
        if needs_today(earlier, action_patterns):
            subject = earlier
        break
    if not subject:
        return {"query": g, "resolved_from": ""} if needs_today(g, action_patterns) else None
    seen, uniq = set(), []
    for p in places:
        k = re.sub(r"\s+", " ", p.lower())
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    query = subject.rstrip("?.! ") + ((" " + " ".join(uniq)) if uniq else "")
    return {"query": query, "resolved_from": subject}


# H7.6: a store named as a place to look becomes a per-site search. Public stores only, by their public domains.
_DOMAINS = (("facebook marketplace", "facebook.com/marketplace"), ("marketplace", "facebook.com/marketplace"),
            ("amazon", "amazon.com"), ("ebay", "ebay.com"), ("craigslist", "craigslist.org"), ("best buy", "bestbuy.com"),
            ("bestbuy", "bestbuy.com"), ("walmart", "walmart.com"), ("target", "target.com"), ("costco", "costco.com"),
            ("newegg", "newegg.com"), ("b&h", "bhphotovideo.com"), ("swappa", "swappa.com"), ("back market", "backmarket.com"),
            ("backmarket", "backmarket.com"), ("offerup", "offerup.com"), ("etsy", "etsy.com"), ("aliexpress", "aliexpress.com"),
            ("home depot", "homedepot.com"), ("lowe's", "lowes.com"), ("lowes", "lowes.com"), ("micro center", "microcenter.com"),
            ("microcenter", "microcenter.com"), ("apple store", "apple.com"))
_PRICE_Q = re.compile(r"\b(?:cheap|cheapest|cheaper|lowest|price|prices|pricing|cost|costs|deals?|for\s+sale|on\s+sale|how\s+much|"
                      r"listings?|buy)\b", re.I)
_FILLER = re.compile(r"\b(?:the\s+)?(?:cheapest|cheaper|lowest\s+price(?:\s+for)?|best\s+(?:price|deal)s?(?:\s+on)?|available\s+on\s+the\s+market|"
                     r"on\s+the\s+market|available(?:\s+now)?|for\s+sale|on\s+sale|places\s+like|with\s+links?)\b", re.I)
_LOCAL_SITES = ("craigslist.org", "facebook.com/marketplace", "offerup.com")    # listings are near someone
# 11et.5: a named store's own search page. Its listings are drawn by script, so it is read in a real (headless) browser;
# a web search's snippet of a store page carries no price. 11et.7: in the store's own order (relevance), not by price --
# sorted by price, page one of "MacBook Pro M4 Max 64GB 1TB" was cases and older models, and the item was not on it.
_STORE_SEARCH = {
    "amazon.com": "https://www.amazon.com/s?k={q}", "ebay.com": "https://www.ebay.com/sch/i.html?_nkw={q}",
    "craigslist.org": "https://www.craigslist.org/search/sss?query={q}", "bestbuy.com": "https://www.bestbuy.com/site/searchpage.jsp?st={q}",
    "walmart.com": "https://www.walmart.com/search?q={q}", "target.com": "https://www.target.com/s?searchTerm={q}",
    "costco.com": "https://www.costco.com/CatalogSearch?keyword={q}", "newegg.com": "https://www.newegg.com/p/pl?d={q}",
    "bhphotovideo.com": "https://www.bhphotovideo.com/c/search?q={q}", "swappa.com": "https://swappa.com/search?q={q}",
    "backmarket.com": "https://www.backmarket.com/en-us/search?q={q}", "offerup.com": "https://offerup.com/search?q={q}",
    "etsy.com": "https://www.etsy.com/search?q={q}", "homedepot.com": "https://www.homedepot.com/s/{q}",
    "lowes.com": "https://www.lowes.com/search?searchTerm={q}", "microcenter.com": "https://www.microcenter.com/search/search_results.aspx?Ntt={q}",
    "apple.com": "https://www.apple.com/us/search/{q}",
}
MAX_QUERIES = 5
MAX_PAGES = 6
# Bing first: since 2026-11-29 DuckDuckGo answers this kind of fetch with a bot challenge, or holds it until it times out
_ENGINES = (lambda q: f"https://www.bing.com/search?q={quote_plus(q)}",
            lambda q: f"https://html.duckduckgo.com/html/?q={quote_plus(q)}")
_PRICE_RULES = (
    "Write the answer from these pages only.\n"
    "1. First, one sentence: the lowest price you saw for exactly what was asked (the same model and configuration), "
    "where, and its link.\n"
    "2. Then a short table, lowest first, at most 8 rows: | Price | Condition (new, used, refurbished) | Site | Link |. "
    "Only listings that match what was asked. Copy every price exactly as it appears on a page above; never estimate, "
    "convert or remember a price. A price far below what the item sells for is a filter, a part or an accessory, not a "
    "listing.\n"
    "3. A site that was asked about but whose pages did not come back: one line saying so.\n"
    "4. One line on what to check before buying (seller, condition, returns) only if it matters.\n"
    "If the pages hold no price for it, say so in one sentence and give the best links found. Never say you cannot "
    "browse or look things up: these pages were read for this answer just now.")
_FACT_RULES = (
    "Write the answer from these pages only: the answer first, then one short paragraph, then the source URLs you "
    "used, and say how current the pages are when they say. If the pages do not hold the answer, say so in one "
    "sentence and say what you would search next. Never say you cannot browse or look things up: these pages were "
    "read for this answer just now.")


def _sites(query: str) -> List[str]:
    out: List[str] = []
    low = str(query or "").lower()
    for word, domain in _DOMAINS:
        if re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", low) and domain not in out:
            out.append(domain)
            low = low.replace(word, " ")
    return out


def queries_for(query: str, location: str = "") -> List[str]:
    """The base search, then one per named store (site:ebay.com ...), the store names taken out of the words. A local
    site's search carries the owner's town when he has set one (OPENFIST_OWNER_LOCATION)."""
    base = re.sub(r"\s+", " ", str(query or "")).strip()
    sites = _sites(base)
    subject = _STORES.sub(" ", base)
    subject = re.sub(r"\b(?:on|at|from|in|and|or|places\s+like|like|sites?\s+like)\s*(?=(?:,|\band\b|$))", " ", subject, flags=re.I)
    subject = re.sub(r"\s*,\s*(?:,\s*)*", " ", re.sub(r"\s+", " ", subject)).strip(" ,.")
    subject = re.sub(r"\s+", " ", _FILLER.sub(" ", subject)).strip(" ,.") or subject     # a site search wants the item
    town = re.sub(r"\s+", " ", str(location or "")).strip()
    out = [base] + [f"site:{d} {subject}" + (f" {town}" if town and d in _LOCAL_SITES else "") for d in sites]
    return out[:MAX_QUERIES]


_GENERIC_SPEC = re.compile(r"\b(?:ssd|hdd|storage|ram|memory|unified)\b", re.I)
# a price question that names no store ("on the market") is asked of the biggest general stores, by their own search
DEFAULT_STORES = ("amazon.com", "bestbuy.com", "ebay.com")


def store_pages(query: str) -> List[Dict[str, str]]:
    """The named stores' own search pages for the item (the store names and "cheapest" taken out of the words), or the
    default stores' when none is named. A local site's page is the one for where the PC is (the store's own choice),
    never the town typed into the item."""
    out: List[Dict[str, str]] = []
    named = queries_for(query)[1:]
    if not named:
        item = re.sub(r"\s+", " ", _FILLER.sub(" ", str(query or ""))).strip(" ,.?")
        named = [f"site:{d} {item}" for d in DEFAULT_STORES] if item else []
    town = re.sub(r"[^a-z]", "", os.getenv("OPENFIST_OWNER_LOCATION", "").split(",")[0].lower())
    for one in named:
        domain, _, item = one[len("site:"):].partition(" ")
        url = _STORE_SEARCH.get(domain)
        # a keyword store ANDs every word: "ssd" or "ram" in the words hides the listings that do not say them
        words = re.sub(r"\s+", " ", _GENERIC_SPEC.sub(" ", item)).strip() or item.strip()
        if url and words:
            if domain == "craigslist.org" and town:
                url = url.replace("https://www.craigslist.org/", f"https://{town}.craigslist.org/")   # the owner's own area
            out.append({"url": url.format(q=quote_plus(words)), "title": f"{domain} search: {words}"})
    return out


def lookup_workflow(query: str, clean: Callable[[str], str], resolved_from: str = "", owner_words: str = "",
                    now: Optional[datetime] = None) -> Dict[str, Any]:
    """H7.6: search (per site when stores are named), read the top pages, write the answer from what was read. For a
    price question: a table of price, condition, site and link -- every price checked against the pages read
    (checked_answer). The research lane's own steps, so the read, the digest and the footer are one code path."""
    plain = _QLEAD.sub("", _LEAD.sub("", str(query or "")).strip()).strip()
    q = clean(plain) or str(query or "").strip()
    town = os.getenv("OPENFIST_OWNER_LOCATION", "").strip()
    qs = queries_for(q, town)
    local = [d for d in _sites(q) if d in _LOCAL_SITES]
    prices = bool(_PRICE_Q.search(q) or _PRICE_Q.search(str(owner_words or "")))
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC")
    steps: List[Dict[str, Any]] = [{"tool": "browser_session_open", "args": {"browser": "http-fetch", "headless": True},
                                    "capture": {"session_id": "browser_session_id"}}]
    for i, one in enumerate(qs, start=1):
        for k, engine in enumerate((_ENGINES[(i - 1) % 2], _ENGINES[i % 2])):
            when = {"when": {"context_empty": f"research_{i}.value"}} if k else {}   # run 475: one engine said nothing
            steps.append({"tool": "browser_navigate", "args": {"session_id": "{{browser_session_id}}", "url": engine(one)},
                          "optional": True, **when})
            steps.append({"tool": "browser_extract", "args": {"session_id": "{{browser_session_id}}", "mode": "search_results"},
                          "optional": True, "capture": {"read_back_key": f"research_{i}"}, **when})
    read = {"count": len(qs), "max_pages": MAX_PAGES, "prices": prices, "match": item_tokens(q) if prices else [],
            "words": topic_words(q)}
    named = store_pages(q) if prices else []
    if named:
        read.update(pages=named, page_browser="chromium", page_headless=False)   # 11et.10: a visible browser, as a person reads
    steps.append({"tool": "__research_read__", "args": read})
    steps.append({"tool": "browser_close", "args": {"session_id": "{{browser_session_id}}"}, "optional": True})
    asked = str(owner_words or query or "").strip()
    prompt = (f"The owner asked: {asked}\n" + (f"(It follows his earlier question: {resolved_from})\n" if resolved_from else "")
              + f"Searched just now ({stamp}) for: " + "; ".join(qs) + "\n\nHere is the text of the pages read, each with its URL:\n\n"
              + "{{research_digest}}\n\n" + (_PRICE_RULES if prices else _FACT_RULES)
              + (("\nListings on local sites (" + ", ".join(local) + ") are local: say where each one is"
                  + (f" (the owner is in {town})." if town else ".")) if local else ""))
    steps.append({"tool": "__llm_generate__", "args": {"prompt": prompt}, "capture": {"generated_text": "research_answer"}})
    return {
        "workflow": "research.web",
        "evidence": "captured",
        "terminal": True,       # 11et.7 (run 486): a look-up that fails says so; it never hands the planner a desktop to drive
        "on_failure": "I couldn't look that up just now ({error}). I didn't try anything else on your PC; ask again in a minute.",
        "inputs": {"question": asked, "queries": qs, "query": q, "today": True, "prices": prices, "checked_at": stamp, "town": town,
                   "store_pages": named,
                   "resolved_from": resolved_from, "owner_words": owner_words},
        "steps": steps,
    }


# H7.6: every price in a price answer must be on a page that was read.
_MONEY = re.compile(r"(?:US\$|\$|USD\s?)\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?(?!\d)")


def amounts(text: Any) -> List[str]:
    return [f"{int(m.group(1).replace(',', ''))}.{m.group(2) or '00'}" for m in _MONEY.finditer(str(text or ""))]


_UNIT_GAP = re.compile(r"(\d)\s+(gb|tb|mb|inch|in|hz|mp|mah|w)\b", re.I)
NEAR_BEFORE, NEAR_AFTER = 400, 40      # a listing's name sits just above its price, after the price before it


def item_tokens(query: str) -> List[str]:
    """The words that pin down WHICH item: those with a digit in them ("M4", "64gb", "1tb", "PS5", "2023")."""
    q = _UNIT_GAP.sub(r"\1\2", str(query or "").lower())
    words = re.findall(r"[a-z0-9][a-z0-9.\-]*", q)
    return list(dict.fromkeys(w for w in words if re.search(r"\d", w) and not w.startswith("site:")))


def _near(digest: str) -> Dict[str, List[str]]:
    """amount -> the page text around each place it was seen (units joined: "64 GB" reads as "64gb")."""
    out: Dict[str, List[str]] = {}
    prev_end = 0
    for m in _MONEY.finditer(digest):
        window = digest[max(prev_end, m.start() - NEAR_BEFORE):m.end() + NEAR_AFTER]   # never the listing before it
        out.setdefault(amounts(m.group(0))[0], []).append(_UNIT_GAP.sub(r"\1\2", window.lower()))
        prev_end = m.end()
    return out


def checked_answer(workflow: Dict[str, Any], context: Dict[str, Any]) -> str:
    """The research answer as rendered. For a price lookup, a price must be on a page that was read AND, when the item
    is pinned down by words with digits in them ("M4 Max 64GB 1TB"), the page text around that price must name them:
    a table row that fails either is dropped, any other such price is marked, and the answer says so. Every other
    answer is exactly what was written."""
    answer = str(context.get("research_answer") or "").strip()
    inputs = (workflow or {}).get("inputs") or {}
    if not inputs.get("prices") or not answer:
        return answer
    digest = str(context.get("research_digest") or "")
    near = _near(digest)
    tokens = item_tokens(inputs.get("query") or "")

    def fits(a: str) -> str:            # '' fits; else why not
        if a not in near:
            return "unseen"
        if tokens and not any(all(t in w for t in tokens) for w in near[a]):
            return "other"
        return ""

    lines, unseen, other = [], 0, 0
    for line in answer.splitlines():
        why = [fits(a) for a in amounts(line)]
        bad = [w for w in why if w]
        if not bad:
            lines.append(line)
            continue
        unseen += bad.count("unseen")
        other += bad.count("other")
        if line.lstrip().startswith("|"):
            continue                                                   # a row with a price no page showed for this item
        lines.append(_MONEY.sub(lambda m: m.group(0) if not fits(amounts(m.group(0))[0]) else
                                ("[a price no page showed]" if fits(amounts(m.group(0))[0]) == "unseen" else "[a price for something else]"), line))
    out = "\n".join(lines).strip()
    if unseen:
        out += f"\n\n*{unseen} price(s) in the draft were not on any page I read, so I took them out.*"
    if other:
        out += (f"\n\n*{other} price(s) were on a page, but the listing beside them did not name "
                + " ".join(tokens) + ", so they were for something else and I took them out.*")
    outcomes = context.get("research_store_outcomes") or {}
    stores = inputs.get("store_pages") or []

    def name(p: Dict[str, str]) -> str:
        return str(p.get("title") or "").split(" search:")[0] or str(p.get("url"))

    refused = [p for p in stores if (outcomes.get(p.get("url")) or {}).get("state") == "refused"]
    unread = [p for p in stores if f"URL: {p.get('url')}\n" not in digest and p not in refused]
    body = re.sub(r"[^a-z0-9]", "", out.lower())          # "Best Buy" names bestbuy.com
    quiet = [p for p in stores if f"URL: {p.get('url')}\n" in digest and re.sub(r"[^a-z0-9]", "", name(p).split(".")[0].lower()) not in body]
    for p in refused:   # 11et.11 (run 506): eBay's error page is a refusal, not "no matching results"
        o = outcomes[p["url"]]
        out += (f"\n\n{name(p)} refused this PC's browser (it showed an error page, HTTP {o.get('status')}), so I couldn't read "
                f"its listings. Its own search: [{name(p)}]({p['url']})")
    if unread:          # 11et.5: a store that walls off automated reading still gets its link, lowest price first
        out += ("\n\nThese stores' own pages could not be read automatically. Their own searches for it:\n"
                + "\n".join(f"- [{name(p)}]({p['url']})" for p in unread))
    for p in quiet:     # 11et.11 (run 506): Craigslist was read and never mentioned
        seen = (outcomes.get(p["url"]) or {}).get("prices")
        what = " ".join(tokens) if tokens else "this item"
        out += (f"\n\n{name(p)}: I read its page" + (f" ({seen} prices on it)" if seen else "")
                + f", and none of its listings named {what}. Its search: [{name(p)}]({p['url']})")
    return out + f"\n\n*Prices as shown on the pages read at {inputs.get('checked_at') or 'the time of the search'}.*"


def is_lookup(workflow: Any) -> bool:
    """A workflow this module compiled (11et.9: its answer reports what was found; the run's criteria, made from the
    owner's last words -- "use my web browser" -- are not the question it answered)."""
    return isinstance(workflow, dict) and workflow.get("workflow") == "research.web" and bool((workflow.get("inputs") or {}).get("today"))


def is_price_request(goal: str, action_patterns: Sequence[Any] = ()) -> bool:
    """11fu a (runs 575, 576): a price request said as a command -- "find the cheapest version of this available on the
    internet: MacBook Pro ..." -- is the same question as "what's the cheapest MacBook Pro ...?". It went to the generic
    search, which lists links and reads no price; this road reads the stores' pages and checks every price."""
    g = str(goal or "").strip()
    return bool(_PRICE_Q.search(g)) and needs_today(g, action_patterns)


def compile_lookup(goal: str, recent_turns: Any, host_tools: Iterable[str], clean: Callable[[str], str],
                   is_document_question: Callable[[str], bool], action_patterns: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
    """The chat's hook, asked before the documents lane: a today question the documents lane would have claimed, or
    a follow-up to one, becomes a web lookup. None leaves every other path exactly as it was."""
    if not {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}.issubset(set(host_tools or ())):
        return None
    g = str(goal or "").strip()
    if not (is_followup(g) or is_document_question(g) or is_price_request(g, action_patterns)):
        return None
    r = resolve(g, recent_turns, action_patterns)
    if not r:
        return None
    return lookup_workflow(r["query"], clean, r["resolved_from"], owner_words=g)


# H7.7: when the planner's steps run out on a web question, the answer is what it read, not "I did not finish this"
_ENGINE_HOSTS = re.compile(r"^https?://(?:www\.|html\.)?(?:google|bing|duckduckgo|search\.yahoo|yahoo)\.[a-z.]+/", re.I)
MAX_FOUND = 8


def _inner(step: Dict[str, Any]) -> Dict[str, Any]:
    node = step.get("tool_result") if isinstance(step.get("tool_result"), dict) else {}
    for _ in range(3):
        nested = node.get("result")
        if isinstance(nested, dict) and ("value" in nested or "url" in nested or "result" in nested):
            node = nested
        else:
            break
    return node


def found_so_far(trace: Any) -> str:
    """A run that ended before its criteria were met, but read the web on the way: the results and pages it saw, with
    their links, said as what they are. '' when it read nothing from the web (the caller keeps its own words)."""
    found: List[Dict[str, str]] = []
    searches: List[str] = []
    seen = set()
    for step in trace if isinstance(trace, list) else []:
        if not isinstance(step, dict) or not isinstance(step.get("tool_result"), dict) or not step["tool_result"].get("ok"):
            continue
        tool, inner = str(step.get("tool") or ""), _inner(step)
        if tool == "browser_extract" and isinstance(inner.get("value"), list):
            for r in inner["value"]:
                url, title = str((r or {}).get("url") or "").strip(), str((r or {}).get("title") or "").strip()
                if url.lower().startswith("http") and title and url not in seen:
                    seen.add(url)
                    found.append({"title": title, "url": url, "snippet": str(r.get("snippet") or "").strip()})
        elif tool == "browser_navigate":
            url = str(inner.get("url") or (step.get("args") or {}).get("url") or "").strip()
            if url.lower().startswith("http") and url not in seen:
                seen.add(url)
                if _ENGINE_HOSTS.match(url):
                    searches.append(url)
                else:
                    found.append({"title": str(inner.get("title") or url).strip(), "url": url, "snippet": ""})
    if not found and not searches:
        return ""
    lines = ["I did not finish this, but here is what I found before the run ended (not yet checked against "
             "everything you asked):"]
    for f in found[:MAX_FOUND]:
        lines.append(f"- [{f['title'][:120]}]({f['url']})" + (f" -- {f['snippet'][:160]}" if f["snippet"] else ""))
    if searches:
        lines.append("The search I ran" + ("s" if len(searches) > 1 else "") + ": " + ", ".join(searches[:3]))
    return "\n".join(lines)
