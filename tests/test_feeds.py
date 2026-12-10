"""11cy -- the generic feed kind. Alex, 2026-10-01: campaign kinds must stay generic; a feed is any RSS / Atom / JSON
Feed source the owner names -- a procurement feed, a job board, a housing alert, a price page are sources, never kinds.
The opt-in is the owner naming the URL; the fetch goes nowhere else; items live on the campaign tables; taste scores
them; the scheduler polls on the owner's clock and the new ones are the notification.
"""
import asyncio
import sqlite_conn
import io
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import feeds as F  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
SCHED = io.open(REPO / "openfist-service" / "scheduler.py", encoding="utf-8").read()
BRIEF = io.open(REPO / "openfist-service" / "brief.py", encoding="utf-8").read()
DOCKERFILE = io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Example news</title>
<item><title>Solar &amp; wind grant round opens</title><link>https://news.example.org/a1</link><guid>a1</guid><pubDate>Tue, 30 Sep 2026 10:00:00 GMT</pubDate><description><![CDATA[<p>Applications for <b>energy</b> projects open today.</p>]]></description></item>
<item><title>Crypto token launch</title><link>https://news.example.org/a2</link><guid>a2</guid><pubDate>Tue, 30 Sep 2026 09:00:00 GMT</pubDate><description>A new coin.</description></item>
<item><title>Library hours change</title><link>https://news.example.org/a3</link><pubDate>Mon, 29 Sep 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""
ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Releases</title>
<entry><title>v2.1.0</title><id>tag:rel,2026:1</id><link rel="alternate" href="https://releases.example.net/v2.1.0"/><link rel="enclosure" href="https://releases.example.net/v2.1.0.zip"/><updated>2026-09-30T08:00:00Z</updated><summary>Bug fixes and energy savings.</summary><author><name>maintainer</name></author></entry>
<entry><title>v2.0.9</title><id>tag:rel,2026:0</id><link href="https://releases.example.net/v2.0.9"/><updated>2026-09-01T08:00:00Z</updated></entry>
</feed>"""
JSONFEED = json.dumps({"version": "https://jsonfeed.org/version/1.1", "title": "Listings", "items": [
    {"id": "h1", "url": "https://homes.example.com/h1", "title": "3 bed house, Seattle", "date_published": "2026-09-30T00:00:00Z", "content_html": "<p>Near the <i>park</i>.</p>", "author": {"name": "agent"}},
    {"id": "h2", "url": "https://homes.example.com/h2", "title": "Studio downtown", "summary": "Small."},
    {"id": "h3", "title": ""}]})


# ----------------------------------------------------------------------------- phrases
@pytest.mark.parametrize("goal,expected", [
    ("watch the feed https://news.example.org/rss.xml", {"action": "watch", "url": "https://news.example.org/rss.xml", "name": ""}),
    ("Watch https://news.example.org/rss.xml as Example news", {"action": "watch", "url": "https://news.example.org/rss.xml", "name": "Example news"}),
    ("follow the rss feed https://a.b/c", {"action": "watch", "url": "https://a.b/c", "name": ""}),
    ("add the feed: https://a.b/c.", {"action": "watch", "url": "https://a.b/c", "name": ""}),
    ("stop watching the feed Example news", {"action": "unwatch", "what": "Example news"}),
    ("unfollow https://a.b/c", {"action": "unwatch", "what": "https://a.b/c"}),
    ("forget the feed releases", {"action": "unwatch", "what": "releases"}),
    ("what are my feeds?", {"action": "list"}),
    ("which feeds are you watching", {"action": "list"}),
    ("what's new in my feeds", {"action": "new", "name": ""}),
    ("anything new in the feeds?", {"action": "new", "name": ""}),
    ("what's new on the releases feed", {"action": "new", "name": "releases"}),
    ("check my feeds", {"action": "check"}),
    ("refresh the feeds now", {"action": "check"}),
    ("prefer energy, grants and solar in my feeds", {"action": "taste", "weight": 3, "words": "energy, grants and solar"}),
    ("avoid crypto in my feeds", {"action": "taste", "weight": -4, "words": "crypto"}),
    ("mark my feeds read", {"action": "read"}),
    ("open feed item 2", {"action": "open", "n": 2}),
    # not the feed kind's
    ("forget my activity", None),
    ("what's new on my arma servers", None),
    ("watch my downloads folder and tidy it", None),
    ("what changed on my arma servers", None),
    ("check my inbox for job mail", None),
    ("feed the cat", None),
])
def test_the_phrases(goal, expected):
    assert F.parse_request(goal) == expected


def test_fetching_needs_the_hosts_fetch_session_and_the_rest_is_memory_only():
    wf = F.compile_feeds("watch the feed https://a.b/c", {"browser_navigate", "browser_open"})
    assert wf["workflow"] == "feeds.manage" and wf["terminal"] is True and wf["steps"][0]["tool"] == "__feeds__" and wf["inputs"]["action"] == "watch"
    assert F.compile_feeds("watch the feed https://a.b/c", set())["inputs"] == {"action": "unavailable", "tools": ["browser_navigate"]}
    assert F.compile_feeds("open feed item 1", set())["inputs"] == {"action": "unavailable", "tools": ["browser_open"]}
    assert F.compile_feeds("what's new in my feeds", set())["inputs"]["action"] == "new"
    assert F.compile_feeds("tidy my downloads", set()) is None


# ----------------------------------------------------------------------------- parsing
def test_rss_atom_and_json_feed_parse_to_the_same_shape():
    fmt, items = F.parse_feed(RSS)
    assert fmt == "rss" and [i["title"] for i in items] == ["Solar & wind grant round opens", "Crypto token launch", "Library hours change"]
    assert items[0] == {"key": "a1", "title": "Solar & wind grant round opens", "link": "https://news.example.org/a1", "published": "Tue, 30 Sep 2026 10:00:00 GMT",
                        "summary": "Applications for energy projects open today.", "author": ""}
    assert items[2]["key"] == "https://news.example.org/a3"                                   # no guid: the link is the key
    fmt, items = F.parse_feed(ATOM)
    assert fmt == "atom" and items[0]["link"] == "https://releases.example.net/v2.1.0" and items[0]["key"] == "tag:rel,2026:1"
    assert items[0]["summary"] == "Bug fixes and energy savings." and items[0]["author"] == "maintainer" and items[1]["link"] == "https://releases.example.net/v2.0.9"
    fmt, items = F.parse_feed(JSONFEED)
    assert fmt == "json" and [i["title"] for i in items] == ["3 bed house, Seattle", "Studio downtown"]
    assert items[0]["summary"] == "Near the park." and items[0]["author"] == "agent" and items[0]["published"] == "2026-09-30T00:00:00Z"
    for junk in ("", "<html><body>not a feed</body></html>", "{\"hello\": 1}", "<<<", "<rss><channel></channel></rss>"):
        assert F.parse_feed(junk) in (("", []), ("rss", []))


# ----------------------------------------------------------------------------- items, taste, unread
def test_items_land_on_the_campaign_tables_and_taste_ranks_them(tmp_path):
    db = str(tmp_path / "m.db")
    src = F.add_source(db, "https://news.example.org/rss.xml")
    assert src["name"] == "news.example.org" and src["host"] == "news.example.org"
    assert F.set_taste(db, "energy, grants and solar", 3) == ["energy", "grants", "solar"] and F.set_taste(db, "crypto", -4) == ["crypto"]
    res = F.ingest(db, src, F.parse_feed(RSS)[1])
    assert (res["new"], res["updated"], res["seen"]) == (3, 0, 0)
    assert [i["title"] for i in res["new_items"]][0] == "Solar & wind grant round opens" and res["new_items"][0]["score"] == 3 + 1
    assert res["new_items"][0]["why"] == ["+1 energy (text)", "+3 solar"]
    items = F.unread(db)
    assert [(i["score"], i["title"]) for i in items] == [(4, "Solar & wind grant round opens"), (0, "Library hours change"), (-4, "Crypto token launch")]
    assert F.item_by_number(db, 1)["link"] == "https://news.example.org/a1" and F.item_by_number(db, 9) is None
    # a second poll: nothing new, one title changed -> an update event, not a new item
    changed = [dict(e, title="Solar and wind grant round NOW OPEN") if e["key"] == "a1" else e for e in F.parse_feed(RSS)[1]]
    res = F.ingest(db, src, changed)
    assert (res["new"], res["updated"], res["seen"]) == (0, 1, 2)
    import sqlite3
    with sqlite_conn.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM campaign_items WHERE kind='feed'").fetchone()[0] == 3
        assert [r[0] for r in conn.execute("SELECT what FROM campaign_events WHERE kind='feed' ORDER BY id").fetchall()] == ["new", "new", "new", "update"]
    assert F.mark_read(db) == 3 and F.unread(db) == []
    assert "Unread: 0" in F.status_line(db) and "Taste: crypto -4, energy +3" in F.status_line(db)
    assert F.brief_line(db) == "Feeds: 1 watched, 0 unread."
    assert F.remove_source(db, src) == 3 and F.list_sources(db) == [] and F.brief_line(db) == ""


# ----------------------------------------------------------------------------- the fetch: the owner's URL and nowhere else
class _Ports:
    def __init__(self, db, bodies=None):
        self.db_path, self.bodies, self.calls, self.egress, self.fail_nav = str(db), bodies or {}, [], [], ""
        self.tool_timeout_seconds = 30

    def unwrap(self, raw):
        return raw

    def record_egress(self, **fields):
        self.egress.append(fields)

    async def execute_tool(self, tool, args, timeout_seconds=30):
        self.calls.append((tool, dict(args)))
        if tool == "browser_session_open":
            return {"ok": True, "result": {"ok": True, "session_id": "s1", "browser": args.get("browser")}}
        if tool == "browser_navigate":
            if self.fail_nav:
                return {"ok": False, "error": self.fail_nav}
            self.last = self.bodies.get(args["url"], "<html>nope</html>")
            return {"ok": True, "result": {"ok": True, "status_code": 200}}
        if tool == "browser_extract":
            return {"ok": True, "result": {"ok": True, "value": self.last}}
        if tool in ("browser_close", "browser_open"):
            return {"ok": True, "result": {"ok": True}}
        return {"ok": False, "error": f"no such tool {tool}"}


def _run(ports, goal, run_id="1"):
    wf = F.compile_feeds(goal, {"browser_navigate", "browser_open"})
    assert wf is not None, goal
    return asyncio.run(F.run_step(wf["steps"][0], wf, run_id=run_id, ports=ports))


def test_a_fetch_goes_only_to_a_url_the_owner_added_through_the_plain_http_session_and_is_logged(tmp_path):
    ports = _Ports(tmp_path / "m.db", {"https://news.example.org/rss.xml": RSS})
    raw, err = asyncio.run(F.fetch_feed(ports, ports.db_path, "https://news.example.org/rss.xml"))
    assert raw == "" and err.startswith("refused:") and ports.calls == []                      # not added: never fetched
    F.add_source(ports.db_path, "https://news.example.org/rss.xml")
    raw, err = asyncio.run(F.fetch_feed(ports, ports.db_path, "https://news.example.org/rss.xml"))
    assert err == "" and raw == RSS
    assert [c[0] for c in ports.calls] == ["browser_session_open", "browser_navigate", "browser_extract", "browser_close"]
    assert ports.calls[0][1]["browser"] == "http-fetch" and ports.calls[1][1]["url"] == "https://news.example.org/rss.xml" and ports.calls[2][1]["mode"] == "html"
    e = ports.egress[-1]
    assert e["server"] == "news.example.org" and e["allowed"] and e["received"] == len(RSS) and e["opt_in"] == "feed:news.example.org" and e["tool"] == "feeds"
    ports.fail_nav = "HTTP 503"
    raw, err = asyncio.run(F.fetch_feed(ports, ports.db_path, "https://news.example.org/rss.xml"))
    assert "could not reach it (HTTP 503)" in err and not ports.egress[-1]["allowed"] and ports.calls[-1][0] == "browser_close"


def test_the_owners_steps_watch_check_read_rank_open_and_forget(tmp_path):
    ports = _Ports(tmp_path / "m.db", {"https://news.example.org/rss.xml": RSS, "https://releases.example.net/atom": ATOM, "https://homes.example.com/feed.json": JSONFEED,
                                        "https://bad.example.com/": "<html>a page</html>"})
    assert _run(ports, "what are my feeds")["summary"].startswith("Feeds: none.")
    assert "Nothing new in your feeds" in _run(ports, "what's new in my feeds")["summary"]
    out = _run(ports, "watch the feed https://news.example.org/rss.xml as Example news")
    assert out["ok"] and out["public"] == {"added": True, "name": "Example news", "host": "news.example.org", "format": "rss", "entries": 3}
    assert "Watching Example news (rss, 3 entries; 3 unread). Only news.example.org is fetched" in out["summary"]
    bad = _run(ports, "watch the feed https://bad.example.com/")
    assert not bad["ok"] and "not with RSS, Atom or JSON Feed" in bad["summary"] and [s["name"] for s in F.list_sources(ports.db_path)] == ["Example news"]
    assert F.parse_request("watch the feed ftp://x/y") is None                                        # only http(s)
    _run(ports, "watch https://releases.example.net/atom as releases")
    _run(ports, "watch https://homes.example.com/feed.json")
    assert _run(ports, "avoid crypto in my feeds")["public"] == {"words": ["crypto"], "weight": -4}
    assert _run(ports, "prefer energy and seattle in my feeds")["ok"]
    chk = _run(ports, "check my feeds")
    assert chk["ok"] and chk["public"]["new"] == 0 and chk["summary"].startswith("Checked 3 feed(s): Example news: 3 entries, 0 new; releases: 2 entries, 0 new; homes.example.com: 2 entries, 0 new.")
    new = _run(ports, "what's new in my feeds")
    assert new["public"]["unread"] == 7 and new["summary"].startswith("7 unread in your feeds, best first:")
    assert new["public"]["items"][0]["title"] == "3 bed house, Seattle" and new["public"]["items"][0]["score"] == 3        # scored at the poll after the taste
    assert new["public"]["items"][-1]["title"] == "Crypto token launch"
    one = _run(ports, "what's new on the releases feed")
    assert one["public"]["unread"] == 2 and "in the releases feed" in one["summary"]
    assert "I'm not watching a feed called nope" in _run(ports, "what's new on the nope feed")["summary"]
    opened = _run(ports, "open feed item 1")
    assert opened["ok"] and ports.calls[-1] == ("browser_open", {"url": "https://homes.example.com/h1"})
    assert not _run(ports, "open feed item 40")["ok"]
    assert _run(ports, "mark my feeds read")["public"] == {"read": 7}
    gone = _run(ports, "stop watching the feed releases")
    assert gone["ok"] and gone["public"] == {"removed": "releases", "items": 2}
    assert _run(ports, "unfollow https://homes.example.com/feed.json")["public"]["removed"] == "homes.example.com"
    assert "I'm not watching a feed called zzz" in _run(ports, "forget the feed zzz")["summary"]
    assert "Feeds: Example news (news.example.org, 3 items, checked" in _run(ports, "what are my feeds")["summary"]
    missing = F.compile_feeds("check my feeds", set())
    assert "browser_navigate is not available" in asyncio.run(F.run_step(missing["steps"][0], missing, run_id="2", ports=ports))["summary"]


def test_the_scheduled_poll_notifies_only_when_something_is_new(tmp_path):
    ports = _Ports(tmp_path / "m.db", {"https://news.example.org/rss.xml": RSS})
    assert asyncio.run(F.poll_scheduled(ports))["summary"].startswith("No feeds to check")
    F.add_source(ports.db_path, "https://news.example.org/rss.xml", "news")
    F.set_taste(ports.db_path, "crypto", -4)
    out = asyncio.run(F.poll_scheduled(ports))
    assert out["ok"] and out["notify"] == "Feeds: 3 new -- Solar & wind grant round opens (news); Library hours change (news); [-4] Crypto token launch (news)"
    out = asyncio.run(F.poll_scheduled(ports))
    assert out["ok"] and out["notify"] == "" and "0 new" in out["summary"]
    ports.fail_nav = "HTTP 500"
    out = asyncio.run(F.poll_scheduled(ports))
    assert not out["ok"] and out["notify"].startswith("Feeds: news: could not reach it (HTTP 500)")
    assert F.list_sources(ports.db_path)[0]["last_ok"] == 0 and "last problem: could not reach it" in F.status_line(ports.db_path)


# ----------------------------------------------------------------------------- wired like every other owner seam
def test_the_service_side_is_wired_like_every_other_owner_seam():
    assert "import feeds\n" in MAIN and "COPY feeds.py" in DOCKERFILE
    assert '"__feeds__": feeds.run_step' in MAIN and "feeds.compile_feeds(_og, host_tools_set)" in MAIN
    assert '"feed.poll": feeds.poll_scheduled' in MAIN
    assert '"feed.poll": ("check the feeds for new items"' in SCHED
    assert '"feed": "feeds"' in BRIEF
    import campaigns
    assert "feed" in campaigns.KINDS
    import workflow_registry
    assert "feeds.manage" in workflow_registry.HOST_WORKFLOW_REGISTRY


def test_the_scheduler_phrase_reaches_the_feed_poll():
    import scheduler
    label, pattern, needs = scheduler.ACTION_PHRASES["feed.poll"]
    assert pattern.search("check my feeds every hour") and pattern.search("poll the rss feeds every morning at 7") and not pattern.search("check for new jobs every morning")
    assert needs == "browser_navigate"
    # "check my inbox for job mail" stays the inbox's; the brief stays the brief's
    first = next(a for a, (_l, p, _n) in scheduler.ACTION_PHRASES.items() if p.search("check my inbox for job mail every morning"))
    assert first == "job.mail_sync"
