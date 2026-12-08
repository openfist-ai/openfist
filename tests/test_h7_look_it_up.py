"""H7 (REQUIREMENTS 11et, PLAN 10an): a question about today's world gets today's answer, and a follow-up keeps its
subject. The owner's four turns of 2026-11-28 are replayed through the gate and the chat's compiler: each becomes a
web lookup of the right thing, before the documents lane can claim it with one shared word."""
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import fresh_facts as FF  # noqa: E402

Q1 = "What's the cheapest MacBook Pro M4 max 64gb 1tb ssd available on the market?"
Q2 = "What about places like Amazon, eBay and Craigslist?"
Q3 = "Can you look them up and send me links on the cheapest one?"
Q4 = "Sure you can. Use my web browser."
TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}


def turns(*user_and_answers):
    out = []
    for i, text in enumerate(user_and_answers):
        out.append({"role": "user" if i % 2 == 0 else "assistant", "content": text})
    return out


def clean(q):
    return q.strip().rstrip("?.!")


@pytest.mark.parametrize("goal", [Q1, "how much is a used 2023 Toyota Tacoma?", "is the RTX 5090 in stock anywhere?",
                                  "who won the Seahawks game?", "what's the latest version of Python?", "PS5 deals on Amazon?"])
def test_today_questions_are_today_questions(goal):
    assert FF.needs_today(goal)


@pytest.mark.parametrize("goal", ["what did I claim at Contoso?", "what does my resume say about pricing?",
                                  "open amazon and search for usb-c cables", "add the cheapest one to my cart",
                                  "what is a hash table?", "summarize the notes in my documents about the market",
                                  "buy the cheapest MacBook on Amazon",
                                  # about his own machine: answered from the machine, never the web
                                  "what programs are running right now", "how much disk space is on my system",
                                  "what's using my GPU right now", "is my router online right now"])
def test_documents_definitions_and_actions_are_not(goal):
    assert not FF.needs_today(goal)


def test_the_four_turns_of_2026_11_28_resolve_to_one_subject():
    r1 = FF.resolve(Q1, [])
    assert r1 and "MacBook Pro M4 max 64gb 1tb" in r1["query"]
    r2 = FF.resolve(Q2, turns(Q1, "approximately $3,499"))
    assert "cheapest MacBook Pro M4 max 64gb 1tb" in r2["query"] and all(s in r2["query"] for s in ("Amazon", "eBay", "Craigslist"))
    r3 = FF.resolve(Q3, turns(Q1, "approximately $3,499", Q2, "three paragraphs"))
    assert "MacBook Pro M4 max" in r3["query"] and "Craigslist" in r3["query"] and r3["resolved_from"] == Q1
    r4 = FF.resolve(Q4, turns(Q1, "a", Q2, "b", Q3, "I cannot look up real-time pricing"))
    assert "MacBook Pro M4 max" in r4["query"] and "eBay" in r4["query"]


def test_a_followup_with_nothing_to_follow_is_not_a_lookup():
    assert FF.resolve("what about tomorrow?", turns("tell me a joke", "a joke")) is None
    assert FF.resolve("sure, go ahead", turns("what is a hash table?", "a table")) is None


def test_the_compiled_lookup_searches_reads_the_pages_and_answers_from_them():
    """H7.6: the research lane's own steps -- searches, the top pages read, one answer written from what was read."""
    wf = FF.compile_lookup(Q1, [], TOOLS, clean, is_document_question=lambda g: True)
    assert wf["workflow"] == "research.web" and wf["evidence"] == "captured" and wf["inputs"]["today"] and wf["inputs"]["prices"]
    nav = [s for s in wf["steps"] if s["tool"] == "browser_navigate"]
    assert "bing.com" in nav[0]["args"]["url"]                      # 11et.7: Bing first (DuckDuckGo challenges this PC)
    tools = [s["tool"] for s in wf["steps"]]
    assert tools.index("__research_read__") < tools.index("__llm_generate__") and tools[-1] == "__llm_generate__"
    gen = wf["steps"][-1]
    assert gen["capture"] == {"generated_text": "research_answer"} and "{{research_digest}}" in gen["args"]["prompt"]
    assert "| Price | Condition" in gen["args"]["prompt"] and "never estimate" in gen["args"]["prompt"]
    assert "MacBook" in wf["inputs"]["query"] and not wf["inputs"]["query"].lower().startswith("what")
    wf4 = FF.compile_lookup(Q4, turns(Q1, "a", Q2, "b", Q3, "c"), TOOLS, clean, is_document_question=lambda g: False)
    assert wf4 and "MacBook" in wf4["inputs"]["query"] and wf4["inputs"]["owner_words"] == Q4


def test_named_stores_become_per_site_searches_of_the_item():
    wf = FF.compile_lookup(Q2, turns(Q1, "approximately $3,499"), TOOLS, clean, is_document_question=lambda g: True)
    qs = wf["inputs"]["queries"]
    assert qs[1:] == ["site:amazon.com MacBook Pro M4 max 64gb 1tb ssd", "site:ebay.com MacBook Pro M4 max 64gb 1tb ssd",
                      "site:craigslist.org MacBook Pro M4 max 64gb 1tb ssd"]
    first = [s for s in wf["steps"] if s["tool"] == "browser_extract" and "when" not in s]
    assert len(first) == len(qs)                                                     # one search each, a fallback behind each
    firsts = [s for s in wf["steps"] if s["tool"] == "browser_navigate" and "when" not in s]
    assert "bing.com" in firsts[0]["args"]["url"] and "duckduckgo.com" in firsts[1]["args"]["url"]   # engines alternate


def test_a_fact_question_gets_the_fact_rules_not_a_price_table():
    wf = FF.compile_lookup("who won the Seahawks game?", [], TOOLS, clean, is_document_question=lambda g: True)
    assert wf and not wf["inputs"]["prices"] and "| Price |" not in wf["steps"][-1]["args"]["prompt"]


DIGEST = ("SOURCE: eBay\nURL: https://www.ebay.com/itm/1\nApple MacBook Pro M4 Max 64GB 1TB used $2,899.00 free shipping\n---\n"
          "SOURCE: Amazon\nURL: https://www.amazon.com/dp/2\nMacBook Pro M4 Max 64GB 1TB new $3,499")
ANSWER = ("The lowest price I saw is $2,899.00 (used) on eBay: https://www.ebay.com/itm/1\n\n"
          "| Price | Condition | Site | Link |\n|---|---|---|---|\n| $2,899.00 | used | eBay | https://www.ebay.com/itm/1 |\n"
          "| $3,499 | new | Amazon | https://www.amazon.com/dp/2 |\n| $2,650 | refurbished | Swappa | https://swappa.com/x |\n\n"
          "Craigslist usually lists around $2,400 locally.")


def test_every_price_in_the_answer_was_on_a_page_read():
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max on eBay", clean)
    out = FF.checked_answer(wf, {"research_answer": ANSWER, "research_digest": DIGEST})
    assert "$2,899.00 | used" in out and "$3,499 | new" in out                         # seen on a page: kept
    assert "$2,650" not in out and "swappa" not in out.lower()                         # a row no page showed: gone
    assert "$2,400" not in out and "[a price no page showed]" in out                   # a sentence's price: marked
    assert "2 price(s) in the draft were not on any page I read" in out and "Prices as shown on the pages read at" in out
    fact = FF.lookup_workflow("who won the Seahawks game", clean)
    assert FF.checked_answer(fact, {"research_answer": "  The Seahawks won 24-20.  "}) == "The Seahawks won 24-20."


def test_the_chat_renders_the_checked_answer():
    import openfist_main as mod
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max on eBay", clean)
    text = mod.summarize_fast_path_result({"workflow": wf, "context": {"research_answer": ANSWER, "research_digest": DIGEST,
                                                                       "research_source_count": 2, "research_pages_read": 2}})
    assert "$2,650" not in text and "read 2 page(s) of 2 result(s)" in text


def test_the_hook_steps_aside_without_a_browser_or_for_what_the_documents_lane_never_claimed():
    assert FF.compile_lookup(Q1, [], {"run_script"}, clean, is_document_question=lambda g: True) is None
    # 11fu a (runs 575, 576): a price question is this road's whether or not the documents lane would claim it; any
    # other today question the documents lane never claimed is left to the generic search
    assert FF.compile_lookup(Q1, [], TOOLS, clean, is_document_question=lambda g: False)["workflow"] == "research.web"
    assert FF.compile_lookup("who won the Seahawks game?", [], TOOLS, clean, is_document_question=lambda g: False) is None
    assert FF.compile_lookup("what did I claim at Contoso?", [], TOOLS, clean, is_document_question=lambda g: True) is None


# --------------------------------------------------------------------------- through the chat's own compiler
def _compile(goal, recent):
    import openfist_main as mod
    return mod.compile_host_fast_path_workflow(goal, host_tools_set=TOOLS | {"run_script"}, capability_preflight={"blocked": False},
                                               image_backend_ready=True, recent_turns=recent)


def test_the_chat_compiles_each_of_the_four_turns_to_a_lookup_of_the_same_subject():
    history = []
    for goal, said in ((Q1, "approximately $3,499"), (Q2, "three paragraphs"), (Q3, "I cannot look up real-time pricing"), (Q4, "")):
        wf = _compile(goal, list(history))
        assert wf and wf["workflow"] == "research.web" and wf["inputs"].get("today"), (goal, wf and wf.get("workflow"))
        assert "MacBook Pro M4 max" in wf["inputs"]["query"], (goal, wf["inputs"]["query"])
        history += [{"role": "user", "content": goal}, {"role": "assistant", "content": said}]


def test_the_chat_still_sends_a_site_action_to_the_browser_paths():
    wf = _compile("open amazon.com and search for usb-c cables", [])
    assert not (wf and wf.get("inputs", {}).get("today"))


# --------------------------------------------------------------------------- H7.5: no false "I can't"
@pytest.mark.parametrize("text,cant", [
    ("I cannot look up real-time pricing or provide direct links to specific listings.", True),
    ("I'm sorry, but I can't browse the internet.", True),
    ("I don't have the ability to search the web.", True),
    ("I am unable to access real-time data.", True),
    ("I can't find a file called taxes.pdf in your Documents.", False),
    ("I cannot open that PDF: it is password protected.", False),
    ("The cheapest listing I found is $2,899 on eBay.", False),
])
def test_the_cant_gate_knows_a_false_cant_from_a_true_one(text, cant):
    import response_gates as RG
    assert RG.says_it_cannot_browse(text) is cant


def test_the_cant_gate_replaces_the_claim_and_refuses_the_verdict():
    import response_gates as RG
    trace = []
    out, gaps = RG.apply_response_gates("I cannot look up real-time pricing or provide direct links.", goal=Q3, goal_type="knowledge",
                                        trace=trace, recent_turns=[], fast_path_used=False, step_for=lambda: 1,
                                        metric=lambda *a: None, fast_path_is_pure_recall=True)
    assert out == RG.CANT_REPLACEMENT and any("cannot look things up" in g for g in gaps)
    assert trace[-1]["action"] == "cant_gate"
    out2, gaps2 = RG.apply_response_gates("I cannot look up real-time pricing.", goal=Q3, goal_type="knowledge", trace=[],
                                          recent_turns=[], fast_path_used=False, step_for=lambda: 1, metric=lambda *a: None,
                                          fast_path_is_pure_recall=True, web_available=False)
    assert out2 == "I cannot look up real-time pricing." and not gaps2           # true when there is no web lane



# --------------------------------------------------------------------------- H7.7: the steps ran out, but it read the web
def _step(tool, args, inner, ok=True):
    return {"step": 1, "action": "run_tool", "tool": tool, "args": args,
            "tool_result": {"ok": ok, "tool": tool, "result": {"ok": ok, "tool": tool, "result": inner}}}


def test_a_run_that_ran_out_of_steps_says_what_it_found():
    """Run 462 (2026-11-28): the planner reached a results page at step 9 and ended with "I did not finish this"."""
    url = "https://www.google.com/search?q=cheapest+MacBook+Pro+M4+Max+64GB+1TB+SSD+Amazon+eBay+Craigslist"
    trace = [_step("app_launch", {"app_id": "chrome"}, {"ok": True}),
             _step("browser_navigate", {"session_id": "s", "url": url}, {"ok": True, "url": url})]
    out = FF.found_so_far(trace)
    assert out.startswith("I did not finish this, but here is what I found") and url in out
    trace.append(_step("browser_extract", {"mode": "search_results"},
                       {"ok": True, "value": [{"title": "MacBook Pro M4 Max 64GB 1TB - eBay", "url": "https://www.ebay.com/itm/1", "snippet": "$2,899"},
                                              {"title": "no link", "url": "javascript:void(0)"}]}))
    out = FF.found_so_far(trace)
    assert "[MacBook Pro M4 Max 64GB 1TB - eBay](https://www.ebay.com/itm/1) -- $2,899" in out and "javascript" not in out


def test_a_run_that_read_nothing_from_the_web_keeps_its_own_words():
    assert FF.found_so_far([_step("app_launch", {"app_id": "notepad"}, {"ok": True})]) == ""
    assert FF.found_so_far([_step("browser_navigate", {"url": "https://x.example/"}, {"ok": False}, ok=False)]) == ""
    assert FF.found_so_far(None) == ""
    main = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "final_response = fresh_facts.found_so_far(trace) or (" in main


def test_a_local_site_searches_near_the_owner_when_he_set_his_town(monkeypatch):
    """H7.6: Craigslist and Marketplace listings are near someone (11et.4)."""
    monkeypatch.setenv("OPENFIST_OWNER_LOCATION", "Springfield, IL")
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max on eBay and Craigslist", clean)
    assert "site:craigslist.org MacBook Pro M4 max Springfield, IL" in wf["inputs"]["queries"]
    assert "site:ebay.com MacBook Pro M4 max" in wf["inputs"]["queries"]                 # a national site is not narrowed
    assert "(the owner is in Springfield, IL)" in wf["steps"][-1]["args"]["prompt"]
    monkeypatch.delenv("OPENFIST_OWNER_LOCATION")
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max on Craigslist", clean)
    assert "site:craigslist.org MacBook Pro M4 max" in wf["inputs"]["queries"]
    assert "naming a town" not in wf["steps"][-1]["args"]["prompt"]                 # 11et.10: no nag; the site picks the area
    read = [s for s in wf["steps"] if s["tool"] == "__research_read__"][0]["args"]
    assert read["pages"][0]["url"].startswith("https://www.craigslist.org/")


def test_named_stores_are_read_on_their_own_search_pages_in_a_real_browser():
    """11et.5 (H7 live check, runs 475-478): a web search's snippet of a store page carries no price, and the store's
    page draws its listings with script."""
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max 64gb 1tb on Amazon, eBay and Craigslist", clean)
    read = [s for s in wf["steps"] if s["tool"] == "__research_read__"][0]["args"]
    assert read["page_browser"] == "chromium" and read["prices"] is True and read["page_headless"] is False   # 11et.10
    urls = [p["url"] for p in read["pages"]]
    assert urls == ["https://www.amazon.com/s?k=MacBook+Pro+M4+max+64gb+1tb",            # 11et.7: the store's own order,
                    "https://www.ebay.com/sch/i.html?_nkw=MacBook+Pro+M4+max+64gb+1tb",   # not by price (cases first)
                    "https://www.craigslist.org/search/sss?query=MacBook+Pro+M4+max+64gb+1tb"]
    assert read["match"] == ["m4", "64gb", "1tb"]
    fact = FF.lookup_workflow("who won the Seahawks game", clean)
    assert "pages" not in [s for s in fact["steps"] if s["tool"] == "__research_read__"][0]["args"]


def test_every_search_falls_back_to_the_other_engine_when_one_says_nothing():
    """Run 475: the only search went to an engine that answered with a bot challenge, so nothing was read."""
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max 64gb 1tb", clean)
    nav = [s for s in wf["steps"] if s["tool"] == "browser_navigate"]
    assert len(nav) == 2 and "bing.com" in nav[0]["args"]["url"] and "duckduckgo.com" in nav[1]["args"]["url"]
    assert nav[1]["when"] == {"context_empty": "research_1.value"} and "when" not in nav[0]


def test_a_store_whose_page_could_not_be_read_still_gets_its_link():
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max on eBay and Best Buy", clean)
    pages = wf["inputs"]["store_pages"]
    read_one = f"SOURCE: x\nURL: {pages[1]['url']}\nMacBook Pro M4 Max $3,199.00"
    out = FF.checked_answer(wf, {"research_answer": "The lowest I saw is $3,199.00 at Best Buy.", "research_digest": read_one})
    assert "$3,199.00" in out and "could not be read automatically" in out
    assert f"- [ebay.com]({pages[0]['url']})" in out and pages[1]["url"] not in out.split("could not be read")[1]


def test_a_price_beside_a_different_item_is_not_this_item_s_price():
    """Run 482 (H7 live check 2): Amazon's price-sorted page was read, and the answer called $1,049.00 the lowest price
    of an M4 Max 64GB 1TB -- a price that sat beside older, smaller MacBooks on that page."""
    digest = ("SOURCE: amazon.com search\nURL: https://www.amazon.com/s?k=mbp\n"
              "Apple MacBook Air M1 8GB RAM 256GB SSD (Renewed)\n$1,049.00\n3 used offers\n"
              "Apple 2024 MacBook Pro M4 Max, 16-core CPU, 64 GB unified memory, 1TB SSD\n$3,499.00\n")
    answer = ("The lowest price I saw is $1,049.00 on Amazon.\n\n| Price | Condition | Site | Link |\n|---|---|---|---|\n"
              "| $1,049.00 | Not specified | amazon.com | https://www.amazon.com/s?k=mbp |\n"
              "| $3,499.00 | new | amazon.com | https://www.amazon.com/s?k=mbp |")
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max 64gb 1tb ssd", clean)
    out = FF.checked_answer(wf, {"research_answer": answer, "research_digest": digest})
    assert "| $3,499.00 | new" in out and "| $1,049.00" not in out
    assert "The lowest price I saw is [a price for something else] on Amazon." in out
    assert "did not name m4 64gb 1tb" in out
    assert FF.item_tokens("what's the weather in Seattle") == []          # nothing pins the item: no match check


def test_a_price_question_that_names_no_store_asks_the_biggest_general_stores():
    """Run 483 (Q1, live check 3): one web search, two pages about flights and electric cars, no price."""
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max 64gb 1tb ssd available on the market", clean)
    read = [s for s in wf["steps"] if s["tool"] == "__research_read__"][0]["args"]
    assert [p["url"].split("/")[2] for p in read["pages"]] == ["www.amazon.com", "www.bestbuy.com", "www.ebay.com"]
    assert all("MacBook+Pro+M4+max+64gb+1tb" in p["url"] and "ssd" not in p["url"] for p in read["pages"])   # 11et.10
    assert "available" not in read["pages"][0]["url"] and len(wf["inputs"]["queries"]) == 1   # the web search itself is unchanged


def test_craigslist_is_searched_on_the_owner_s_own_site_and_keyword_stores_drop_generic_words(monkeypatch):
    """11et.10 (the owner, 2026-11-29): sending the location is part of how Craigslist works."""
    monkeypatch.setenv("OPENFIST_OWNER_LOCATION", "Seattle, WA")
    pages = FF.store_pages("cheapest MacBook Pro M4 max 64gb 1tb ssd on eBay and Craigslist")
    assert [p["url"] for p in pages] == ["https://www.ebay.com/sch/i.html?_nkw=MacBook+Pro+M4+max+64gb+1tb",
                                         "https://seattle.craigslist.org/search/sss?query=MacBook+Pro+M4+max+64gb+1tb"]
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max on Craigslist", clean)
    assert "(the owner is in Seattle, WA)" in wf["steps"][-1]["args"]["prompt"]


# ------------------------------------------------------------------ 11et.11: the live check of 2026-11-29 (runs 504-507)
import asyncio  # noqa: E402
import logging  # noqa: E402

import research_read as RR  # noqa: E402

EBAY_ERROR = "Error Page | eBay\nSORRY\nSomething went wrong on our end\nPlease go back and try again."
CRAIGS = "\n".join(["seattle for sale - craigslist"] + [f"MacBook Pro 14 M3 16GB 512GB\n${1100 + i * 10:,}.00\nbellevue" for i in range(30)])


class StoreHost:
    """eBay answers the visible browser with its 403 error page (as it did on the owner's PC, 2026-11-29); Craigslist's page
    is read; the search results carry Bing's flights junk beside a real result."""

    def __init__(self):
        self.at, self.read = {}, []

    async def __call__(self, tool, args, timeout_seconds=0):
        if tool == "browser_session_open":
            return {"ok": True, "session_id": f"s{len(self.at)}-{args.get('browser')}"}
        if tool == "browser_navigate":
            self.at[args["session_id"]] = args["url"]
            self.read.append(args["url"])
            if "ebay.com" in args["url"]:
                return {"ok": True, "status_code": 403, "title": "Error Page | eBay"}
            return {"ok": True, "status_code": 200, "title": "page"}
        if tool == "browser_extract":
            url = self.at.get(args["session_id"], "")
            if "ebay.com" in url:
                return {"ok": True, "value": EBAY_ERROR}
            if "craigslist" in url:
                return {"ok": True, "value": CRAIGS}
            return {"ok": True, "value": f"{url}\n" + "Apple MacBook Pro M4 Max 64GB 1TB review and price history. " * 12}
        return {"ok": True}


def _store_run():
    wf = FF.lookup_workflow(Q1 + " on eBay and Craigslist", clean)
    read = [s for s in wf["steps"] if s["tool"] == "__research_read__"][0]
    ctx = {"browser_session_id": "shared", "research_1": {"value": [
        {"title": "Please verify that you are a real user", "url": "https://www.cheapflights.com/", "snippet": "Please confirm that you are a real user."},
        {"title": "Compare Cheap Flights & Book Airline Tickets", "url": "https://www.skyscanner.com/", "snippet": "the cheapest flights"},
        {"title": "Apple MacBook Pro M4 Max 64GB review", "url": "https://reviews.example/mbp", "snippet": "M4 Max, 64GB, 1TB"}]}}
    host = StoreHost()
    asyncio.run(RR.run(read, ctx, host, lambda r: r, 25, logging.getLogger("t")))
    return wf, ctx, host


def test_a_search_result_that_shares_no_word_with_the_question_is_not_read():
    wf, ctx, host = _store_run()
    assert "https://www.cheapflights.com/" not in host.read and "https://www.skyscanner.com/" not in host.read
    assert "https://reviews.example/mbp" in host.read
    assert [s for s in wf["steps"] if s["tool"] == "__research_read__"][0]["args"]["words"][:3] == ["macbook", "pro", "m4"]
    junk_only = {"research_1": {"value": [{"title": "Cheap flights", "url": "https://f.example/", "snippet": ""}]}}
    assert [r["url"] for r in RR.ranked_results(junk_only, 1, ["macbook", "pro", "m4"])[0]] == ["https://f.example/"], \
        "nothing relevant -> read what there is, never less than before"


def test_a_store_that_refuses_is_said_to_have_refused_and_a_read_store_is_never_left_out():
    wf, ctx, _host = _store_run()
    outcomes = ctx["research_store_outcomes"]
    ebay = [u for u in outcomes if "ebay.com" in u][0]
    craigs = [u for u in outcomes if "craigslist" in u][0]
    assert outcomes[ebay] == {"state": "refused", "status": 403, "title": "Error Page | eBay"}
    assert outcomes[craigs]["state"] == "read" and outcomes[craigs]["prices"] == 30
    assert "STORE NOT READ: ebay.com answered this PC's browser with an error page (HTTP 403)." in ctx["research_digest"]
    ctx["research_answer"] = "I couldn't find a matching listing."
    out = FF.checked_answer(wf, ctx)
    assert "ebay.com refused this PC's browser (it showed an error page, HTTP 403)" in out and f"[ebay.com]({ebay})" in out
    assert "craigslist.org: I read its page (30 prices on it), and none of its listings named m4 64gb 1tb." in out
    assert "could not be read automatically" not in out.split("refused this PC's browser")[0]
