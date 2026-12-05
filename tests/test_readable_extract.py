"""11et.5: browser_extract mode "readable" is the page's own words -- script and style left out, capped -- not the
twelve-line preview "text" has always been (the research lane read store pages as nav bars and counted none of them)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host-control-agent"))
sys.path.insert(0, str(ROOT / "openfist-service"))

import host_control_main as h  # noqa: E402

NAV = "".join(f"<a href='/n{i}'>Nav {i}</a>" for i in range(20))
ITEMS = "".join(f"<div><h3>MacBook Pro M4 Max listing {i}</h3><span>${2800 + i},00{i % 10}.00</span></div>" for i in range(30))
PAGE = (f"<html><head><title>Store search</title><style>.p{{color:red}}</style><script>var hidden='$9,999.00'</script></head>"
        f"<body><nav>{NAV}</nav>{ITEMS}</body></html>")


def test_readable_is_the_whole_page_without_script_and_text_stays_a_preview():
    doc = h.extract_browser_document(PAGE, "https://store.example/s")
    assert "MacBook Pro M4 Max listing 29" in doc["readable"] and "$2829,009.00" in doc["readable"]
    assert "$9,999.00" not in doc["readable"] and "color:red" not in doc["readable"]
    assert "listing 29" not in doc["text"]                                   # "text" is unchanged: the first twelve chunks
    big = h.extract_browser_document("<p>" + "word " * 20000 + "</p>", "https://x.example/")
    assert len(big["readable"]) <= h.READABLE_MAX_CHARS


def test_browser_extract_answers_mode_readable():
    sid = "browsersess-readable-test"
    with h.BROWSER_SESSION_LOCK:
        h.BROWSER_SESSIONS[sid] = {"session_id": sid, "browser": "http-fetch", "last_html": PAGE, "last_url": "https://store.example/s",
                                   "last_document": h.extract_browser_document(PAGE, "https://store.example/s")}
    try:
        got = h.handle_browser_extract({"session_id": sid, "mode": "readable"})
        assert got["mode"] == "readable" and "listing 29" in got["value"]
        assert "listing 29" not in h.handle_browser_extract({"session_id": sid, "mode": "text"})["value"]
    finally:
        with h.BROWSER_SESSION_LOCK:
            h.BROWSER_SESSIONS.pop(sid, None)
