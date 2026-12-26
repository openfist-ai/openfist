"""deliverable.py -- 11fo: what the owner asked to get BACK decides the road, never which nouns his sentence contains.

Run 561 (2026-12-05). The owner: "write up an interesting announcement for the OpenFist announcement channel on OpenFist's
public release on GitHub: https://github.com/openfist-ai/openfist". What came back was "Not done: editor_new_document was
refused by the host". The run record, step by step:

  * the road was chosen by keywords: "github" anywhere in the goal made it desktop_control (WEB_APP_IN_GOAL_RE), and
    the request's success test became "execute requested desktop action and report concrete confirmation evidence".
    The run before it, "write up an interesting reply.", went the other wrong way: "write" made it artifact_generation,
    "create requested artifact under /workspace". A text in the reply could pass neither test;
  * a URL anywhere in the goal opened it in the owner's own browser before planning (a DuckDuckGo window), because the
    bootstrap asked "does the goal NOT say read/what/find" instead of "did he ask to open it";
  * the page was read in "summary" mode, which for GitHub is its menu bar: "Sign in, Products, Copilot, Actions";
  * the plan's own reply, written before anything was read, was sent as the answer: "Announcement delivered.";
  * then, hunting for the side effects its success test demanded, the planner opened an editor over the owner's browser
    window and the host's guard stopped it. The guard was right; the road was wrong.

One bug, not five: OpenFist decided what to DO from nouns, so a request for text went looking for something to do.
This module owns the answer to "what does he want back?":

  * kind(goal) -> TEXT (the finished text is the reply), POST (write it and post it), FILE, ACT, or None (not a
    request to write something: every existing road decides, unchanged). It reads the main verb and its object --
    "write up an announcement" -- so an app or a site that is only the SUBJECT ("on our GitHub release") changes
    nothing, and a place to put it ("in notepad", "save it as", "post it") does;
  * compile_compose / run_step: the writing lane. Read the pages the request names (the host's main-text read, no
    window), write with the main model from the request and what was read, reply with the text. A text for the Discord
    community is kept as a draft and "post it" posts it (community_discord);
  * unrequested_act(): the structural net at the one chokepoint (runner_execute_tool). On a TEXT request nothing that
    changes the PC runs -- no window, no typing, no file, no script, no send -- whatever road a planner takes; every
    read still runs. His rule (11cg): guards stop OpenFist's unrequested improvisation, never the owner;
  * page_should_open(): the pre-planning browser_open only on his "open / visit / go to", or a page to act on;
  * plan_reply_is_stale(): a reply the plan wrote before anything was read is not the answer once tools have run.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Dict, List, Optional, Sequence

import community_discord   # the community bot's state: drafts, the announcements channel, connected or not

TEXT, POST, FILE, ACT = "text", "post", "file", "act"
WORKFLOW = "compose.text"
PAGE_CHARS = 6000             # what one page may give the writer
MIN_PAGE_CHARS = 200
MAX_PAGES = 3
DISCORD_LIMIT = 1800          # Discord's own cap is 2,000 characters; the bot trims at 1,900
WRITE_TIMEOUT = 600           # run 562: a cold 26B model (a game or another job had the GPU) needed more than 240 s

# ------------------------------------------------------------------------------------------------ what he wants back
_LEAD_RE = re.compile(
    r"^\s*(?:(?:hey|hi|ok(?:ay)?|so|now|alright|openfist)\b[,:!.]?\s+)*"
    r"(?:(?:please|pls|kindly|quickly|just|also|then|can you|could you|would you|will you|"
    r"i(?:'d| would) like(?: you)? to|i want(?: you)? to|i need(?: you)? to|help me(?: to)?|let'?s|go ahead and)\b[,]?\s+)*",
    re.I)
_VERB_RE = re.compile(
    r"(?:write(?:\s+(?:up|out))?|draft|compose|craft|come\s+up\s+with|put\s+together|whip\s+up|create|make|give\s+me|"
    r"prepare|rewrite|re-?word|rephrase|proofread|polish|punch\s+up|tighten(?:\s+up)?|improve|shorten|translate|"
    r"fix\s+(?:the\s+)?(?:grammar|wording|typos|spelling)(?:\s+(?:in|of))?)\b(?:\s+(?:me|us|him|her|them)\b)?",
    re.I)
_EDIT_VERB_RE = re.compile(r"(?:rewrite|re-?word|rephrase|proofread|polish|punch\s+up|tighten|shorten|improve|translate|fix\s+(?:the\s+)?(?:grammar|wording|typos|spelling))\b", re.I)
_TEXT_KINDS = (
    r"announcements?|posts?|blog\s+posts?|repl(?:y|ies)|responses?|captions?|tweets?|toots?|bios?|biograph(?:y|ies)|blurbs?|"
    r"descriptions?|summar(?:y|ies)|toasts?|speech(?:es)?|eulog(?:y|ies)|poems?|haikus?|limericks?|lyrics|verses?|sonnets?|"
    r"stor(?:y|ies)|tales?|jokes?|riddles?|letters?|cover\s+letters?|release\s+notes|patch\s+notes|changelogs?|taglines?|"
    r"slogans?|mottos?|headlines?|titles?|subject\s+lines?|intros?|introductions?|outros?|paragraphs?|pitch(?:es)?|"
    r"ads?|advertisements?|copy(?!\s+of\b)|newsletters?|essays?|articles?|outlines?|faqs?|ideas|names|comments?|reviews?|statements?|"
    r"apolog(?:y|ies)|invitations?|greetings?|wishes|thank[\s-]?you\s+notes?|proposals?|agendas?|prompts?|guides?|"
    r"tutorials?|recaps?|messages?|e-?mails?|text\s+messages?|dms?")
_NOT_TEXT = (
    r"folders?|director(?:y|ies)|files?|images?|pictures?|photos?|drawings?|illustrations?|logos?|icons?|wallpapers?|videos?|"
    r"gifs?|songs?|music|tracks?|beats?|diagrams?|charts?|graphs?|svgs?|pngs?|spreadsheets?|workbooks?|presentations?|"
    r"slides?|decks?|scripts?|programs?|apps?|applications?|bots?|tools?|functions?|class(?:es)?|code|websites?|sites?|"
    r"web\s*pages?|skills?|schedules?|tasks?|reminders?|alarms?|timers?|channels?|servers?|roles?|accounts?|repos?|"
    r"repositor(?:y|ies)|branch(?:es)?|commits?|backups?|shortcuts?|rules?|filters?|playlists?|events?|meetings?|"
    r"appointments?|calendars?|notes?|passwords?|keys?|tokens?|users?|databases?|tables?|quer(?:y|ies)|regex(?:es)?|"
    r"commands?|aliases?|macros?|models?|datasets?|invites?|links?|lists?|plans?|reports?|readmes?|documentation|documents?|docs?")
# a text kind used as a modifier is not the object: "an announcements channel", "a reply button"
_MODIFIED = r"(?:channels?|servers?|roles?|folders?|files?|buttons?|pages?|templates?|bots?|features?|systems?|sections?|webhooks?|boxes|box|fields?|forms?|settings?|apps?)"
_OBJECT_RE = re.compile(r"^[^.!?\n]{0,90}?\b(?:(?P<text>" + _TEXT_KINDS + r")|(?P<other>" + _NOT_TEXT + r"))\b(?P<after>[^\n]{0,40})", re.I)
# 10bg CAP4 N4 (run 2485): "Make a copy of <path>.jpg" was a text to write ("copy"), and the picture was not touched. A copy OF
# something is that thing again, and a word inside a path or a file's name names no text.
_A_FILE_RE = re.compile(r"[\"“'](?:[A-Za-z]:[\\/]|~[\\/]|/)[^\"”'\n]+[\"”']|(?<!\w)(?:[A-Za-z]:[\\/]|~[\\/])\S+|(?<![\w.])[\w-]+\.(?:jpe?g|png|webp|gif|bmp|tiff?|heic|pdf|docx?|xlsx?|pptx?|csv|txt|md|mp[34]|zip)\b", re.I)
_MAIL_KIND_RE = re.compile(r"^(?:messages?|e-?mails?|text\s+messages?|dms?)$", re.I)
_MAIL_APP_RE = re.compile(r"\b(?:g-?mail|outlook|hotmail|yahoo\s+mail|proton\s*mail|imessage|whatsapp|signal|telegram|sms|slack|teams)\b", re.I)

_PLATFORMS = r"(?:discord|reddit|twitter|x\.com|facebook|linkedin|slack|mastodon|bluesky|instagram|threads|youtube|tiktok|github|gitlab|my\s+blog|the\s+forum|#[\w\-]+|the\s+[\w\-]+\s+channel|our\s+server|the\s+server)"
_POST_RE = re.compile(
    r"\b(?:send|post|publish|tweet|upload|share|submit|announce|email|text|dm)\s+(?:it|that|this|them|these)\b|"
    r"\b(?:and|then|,)\s+(?:then\s+|also\s+)?(?:send|post|publish|tweet|upload|share|submit|announce)\b|"
    r"\b(?:send|email|text)\s+(?:it\s+)?to\s+[\w.+-]+@|"
    r"\b(?:" + _TEXT_KINDS + r")\s+(?:in|on|to|into)\s+" + _PLATFORMS + r"\b", re.I)
_FILE_RE = re.compile(
    r"\b(?:save|store|export|download)\s+(?:it|that|this|them)?\b|\b(?:save|store)\b|"
    r"\b(?:to|into|in|as)\s+(?:a\s+|the\s+|my\s+)?(?:new\s+)?(?:text\s+|word\s+|markdown\s+)?(?:file|document|doc)\b|"
    r"\b(?:to|into|as|called|named)\s+[\"']?[\w\-. ]{0,60}\.(?:txt|md|docx?|rtf|odt|pdf|html?|csv|json)\b|"
    r"\b(?:on|to)\s+my\s+desktop\b|\bin(?:to)?\s+my\s+(?:documents|downloads|desktop)\b|/workspace\b", re.I)
_ACT_RE = re.compile(
    r"\b(?:in|into|inside|onto)\s+(?:a\s+|an\s+|the\s+|my\s+)?(?:new\s+)?(?:notepad\+*|word|wordpad|google\s+docs?|"
    r"(?:the\s+)?editor|(?:a\s+)?new\s+tab|(?:chat|text|search|message|comment)\s*box|this\s+window|that\s+window|window|form|field|"
    r"vs\s*code|vscode|terminal|powershell|cmd|chrome|edge|firefox|the\s+browser|clipboard)\b|"
    r"\b(?:type|paste|insert|enter|put|place|copy|pin)\s+(?:it|that|this|them)\b|"
    r"\b(?:log|sign)\s+(?:in|into|on)\b|"
    r"\b(?:and|then|after\s+that|,)\s+(?:then\s+|also\s+)?(?:open|launch|start|run|execute|delete|remove|move|rename|install|"
    r"uninstall|update|upgrade|restart|reboot|shut\s*down|kill|stop|close|click|download|schedule|remind|book|buy|order|pay|"
    r"play|print|record|type|paste)\b|"
    r"\b(?:and|then|,)\s+(?:then\s+|also\s+)?(?:create|make|build|set|turn|enable|disable)\s+(?!it\b|them\b|this\b|that\b|sure\b|the\s+(?:tone|text|reply|post|announcement)\b)", re.I)


def kind(goal: Any) -> Optional[str]:
    """TEXT / POST / FILE / ACT when the owner asked OpenFist to write something, else None (not a writing request).
    Only the request's own opening verb and its object make it a writing request; where it goes decides the rest."""
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 4000:
        return None
    lead = _LEAD_RE.match(text)
    rest = text[lead.end():] if lead else text
    verb = _VERB_RE.match(rest)
    if not verb:
        return None
    if re.match(r"write\s+down\b", rest, re.I):      # "write down that ..." is a note to remember, not a text to write
        return None
    tail = rest[verb.end():]
    pasted = re.search(r":\s+\S.{18,}$", tail, re.S)
    instruction = tail[:pasted.start()] if pasted else tail      # what he pasted after a colon is material, not orders
    obj = _OBJECT_RE.match(_A_FILE_RE.sub("it", instruction))
    if obj and obj.group("text") and re.match(r"\s*(?:" + _MODIFIED + r")\b", obj.group("after") or "", re.I):
        return None                                   # "create an announcements channel"
    if not obj or not obj.group("text"):
        # "rewrite this to sound friendlier: <his text>" -- an edit of text he pasted is a text too
        if not (pasted and _EDIT_VERB_RE.match(rest) and not (obj and obj.group("other"))):
            return None                               # "create a folder", "make an image": not a text
    elif _MAIL_KIND_RE.match(obj.group("text")) and _MAIL_APP_RE.search(text):
        return ACT                                    # "write an email in gmail" is the browser's compose, not a draft
    tail = instruction
    if _ACT_RE.search(tail):
        return ACT
    if _FILE_RE.search(tail):
        return FILE
    if _POST_RE.search(tail):
        return POST
    return TEXT


# ------------------------------------------------------------------------------------------------ did he ask for a file?
# 10at row A (task 28, runs 566 and 569, 2026-12-06): "Create requested artifact under /workspace" was demanded of a
# pasted note and of a code-fix instruction, because a creation word ("write", "report", "file") appeared ANYWHERE in
# the goal, or the road classifier said artifact_generation. A file is owed only when HIS request asks for one: its
# opening verb makes a thing (a song, a picture, a spreadsheet, a file), or it names where to put the result.
_FILE_VERB = (r"generate|create|make|write(?:\s+(?:up|out))?|compose|draw|paint|sketch|render|produce|build|design|"
              r"export|save|record|synthesi[sz]e|put\s+together|whip\s+up|prepare|give")
_FILE_NOUN = (r"songs?|music|melod(?:y|ies)|tunes?|jingles?|soundtracks?|beats?|instrumentals?|tracks?|midi|audio|"
              r"images?|pictures?|photos?|artworks?|illustrations?|logos?|icons?|banners?|posters?|drawings?|paintings?|"
              r"sketch(?:es)?|graphics?|wallpapers?|videos?|animations?|clips?|gifs?|svgs?|pngs?|"
              r"files?|documents?|docs?|reports?|spreadsheets?|workbooks?|csvs?|charts?|graphs?|diagrams?|pdfs?|"
              r"slides?|slide\s*decks?|decks?|presentations?|archives?|zips?")
_FILE_ASK_RE = re.compile(
    r"^(?:" + _FILE_VERB + r")\b(?:\s+(?:me|us|him|her|them)\b)?[^.?!:;\n]{0,50}?\b(?:" + _FILE_NOUN + r")\b", re.I)
_WANT_RE = re.compile(r"^(?:i\s+(?:need|want|would\s+like|'d\s+like)|get\s+me|i'?m\s+after)\s+(?:a|an|the|some|my|\d+)\s+"
                      r"(?:[\w\-]+\s+){0,3}?(?:" + _FILE_NOUN + r")\b", re.I)
_CORRECTION_LEAD_RE = re.compile(r"^(?:no|nope|actually|sorry|i\s+meant?)\b[,.!]?\s+(?:i\s+meant?\b[,:]?\s+)?", re.I)
_PLACE_RE = re.compile(
    r"\b(?:save|store|export)\s+(?:it|that|this|them)\b|"
    r"\b(?:to|into|as)\s+(?:a\s+|the\s+|my\s+)?(?:new\s+)?(?:text\s+|word\s+|markdown\s+)?(?:file|document)\b|"
    r"\b(?:as|called|named)\s+[\"']?[\w\-. ]{0,60}\.(?:txt|md|docx?|rtf|odt|pdf|html?|csv|json|png|jpe?g|svg|mp3|wav|mid)\b|"
    r"/workspace\b", re.I)


def asks_for_file(goal: Any) -> bool:
    """True when the owner's request asks for a file back. Read from his request's opening, never from a word that
    happens to appear further on: what he pasted after a colon, a second sentence, or a long note is material."""
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text:
        return False
    found = kind(text)
    if found == FILE:
        return True
    if found in (TEXT, POST, ACT):
        return False                                  # a text is the reply; a post or an act is not a file
    text = _CORRECTION_LEAD_RE.sub("", text, count=1)    # "no, I mean generate a picture of ..."
    lead = _LEAD_RE.match(text)
    rest = text[lead.end():] if lead else text
    first = re.split(r"(?<=[.!?])\s+|:\s+|\n", rest, maxsplit=1)[0][:200]     # his first sentence, before any paste
    if _FILE_ASK_RE.match(first) or _WANT_RE.match(first):
        return True
    return bool(_PLACE_RE.search(first)) and bool(_VERB_RE.match(first) or _FILE_ASK_RE.match(first))


# ------------------------------------------------------------------------------------------------ the net
# What a TEXT request may still do: read. Everything else changes something on the PC or outside it.
TEXT_RUN_TOOLS = frozenset({
    "browser_session_open", "browser_navigate", "browser_wait", "browser_extract", "browser_click", "browser_find_element",
    "browser_screenshot", "browser_close", "browser_accessibility", "browser_attach", "browser_tabs",
    "screenshot", "screen_capture", "screenshot_marks", "screen_text", "contact_sheet", "observe_state", "target_discover",
    "window_list", "window_bounds", "process_list", "active_window_read", "focused_document", "clipboard_read", "ocr_read",
    "ui_tree", "ui_find", "ui_wait_change",
    "file_read", "file_fetch", "file_search", "file_contains", "file_tail", "file_get", "read_range", "grep", "folder_list",
    "folder_scan", "office_read", "office_open", "vault_list", "installed_apps", "drivers", "disk_health", "pc_devices", "gpu_status", "fleet_browse",
    "record_status", "job_connections", "forge_list",
    "notification_send",     # OpenFist telling its owner something ("needs you", "done") changes nothing of his
})


def unrequested_act(tool: str, args: Any, owner_request: Any) -> str:
    """'' when the call may run; otherwise the sentence the planner reads instead of a result. Only a TEXT request is
    held: he asked for words, so nothing gets opened, typed, written, run or sent on his behalf."""
    name = str(tool or "").strip().lower()
    if not name or name in TEXT_RUN_TOOLS or kind(owner_request) != TEXT:
        return ""
    return (f"Not done: {name} would act on the PC, and this request asks for text back. Read what you need "
            "(pages, files, the screen), then respond with the finished text itself.")


def plan_reply_is_stale(trace: Sequence[Dict[str, Any]]) -> bool:
    """A reply the semantic plan wrote at step 0 was written before anything was read. Once a tool has run, the reply is
    written from what came back, not taken from the plan ("Announcement delivered.", run 561)."""
    return any(isinstance(t, dict) and t.get("action") in ("run_tool", "run_tools_parallel") for t in trace or [])


_LOOKUP_WORDS_RE = re.compile(r"\b(?:tell me|what|extract|read|title|find|get|fetch|summari[sz]e|look ?up|session|scrape|check|search)\b", re.I)
# his word for a page: to see it, or to do something on it (a screenshot of it, mail, a purchase, a sign-in, a form)
_OPEN_RE = re.compile(r"\b(?:open|go\s+to|visit|navigate\s+to|browse\s+to|head\s+(?:over\s+)?to|pull\s+up|bring\s+up|load|launch|"
                      r"show\s+me|take\s+me\s+to|play|screenshot|e-?mail|send|buy|order|book|sign\s+(?:in|up)|log\s+(?:in|on)|"
                      r"subscribe|download|upload|apply|comment|click|fill|submit|add)\b", re.I)
_BARE_URL_RE = re.compile(r"^\s*<?(?:https?://|www\.)\S+>?\s*$", re.I)


def page_should_open(goal: Any, interactive_re: Any = None) -> bool:
    """The pre-planning browser_open pops the owner's own default browser. It runs on his word: a bare link, "open /
    visit / go to / pull up <url>", or a page to act on (click, add to cart, sign in) -- and never for a request that
    wants something FROM the page (a session reads it) or wants a text written."""
    text = str(goal or "")
    if not text.strip() or kind(text) is not None or _LOOKUP_WORDS_RE.search(text.lower()):
        return False
    return bool(_BARE_URL_RE.match(text) or _OPEN_RE.search(text) or (interactive_re is not None and interactive_re.search(text)))


# ------------------------------------------------------------------------------------------------ the writing lane
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_LOCAL_RE = re.compile(
    r"\b(?:my|the|this|that)\s+(?:documents?|docs|files?|folders?|drive|desktop|downloads|screen|clipboard|inbox|mail|"
    r"e-?mails?|calendar|notes|resume|cv|spreadsheet|workbook|computer|pc|logs?)\b|\bon\s+(?:my|this)\s+(?:pc|computer)\b|"
    r"[a-z]:\\|(?:^|\s)~?/(?:home|users|mnt|tmp)/|\bthe\s+last\s+e-?mail\b|\be-?mails?\s+from\b", re.I)
_REPLY_KIND_RE = re.compile(r"\b(?:repl(?:y|ies)|responses?)\b", re.I)
_DISCORD_RE = re.compile(r"\bdiscord\b|#[\w\-]{2,}|\bannouncements?\s+channel\b|\b(?:our|the)\s+server\b", re.I)
_CHANNEL_RE = re.compile(r"#(?P<ch>[\w\-]{1,80})|\b(?:the\s+)?(?P<word>[\w\-]{2,40})\s+channel\b", re.I)
_PLACEHOLDER_RE = re.compile(r"\[(?:insert|your|add|link|name|date|feature|placeholder|todo)[^\]]{0,80}\]|<(?:insert|your)[^>]{0,60}>|\bTBD\b|\bTODO\b", re.I)
_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_PREAMBLE_RE = re.compile(r"^(?:sure|okay|ok|certainly|absolutely|of course|here(?:'s| is| are)[^\n]{0,80}?)[!.:,]?\s*\n+", re.I)

SYSTEM = (
    "You write text for the owner of this computer, ready for him to paste or post as it is. Write exactly what he "
    "asked for, in his voice, for the audience he names. Facts come ONLY from his request and the SOURCES given: never "
    "invent features, numbers, dates, names, quotes or links; when a fact you would like is not there, leave it out. "
    "Links: only ones that appear in the request or the sources. No placeholders ([Insert ...], <your name>, TBD). "
    "No preamble (\"Here is...\") and no closing offer: the reply is the text and nothing else. Keep it under 300 words unless he asked for something longer."
)


def wants_discord(goal: str) -> bool:
    return bool(_DISCORD_RE.search(str(goal or "")))


def channel_named(goal: str) -> str:
    """The Discord channel the request names: "#general", "the announcements channel" -> "announcements"."""
    for m in _CHANNEL_RE.finditer(str(goal or "")):
        name = (m.group("ch") or m.group("word") or "").strip().lower()
        if not name or name in ("a", "an", "the", "this", "that", "our", "my", "discord", "openfist", "new"):
            continue
        return "announcements" if name in ("announcement", "announcements") else name
    return ""


def material_in(goal: str) -> str:
    """Text the owner pasted into the request (after a colon), links taken out: "write a reply to: <their message>"."""
    m = re.search(r":\s+(.{40,})$", str(goal or ""), re.S)
    if not m:
        return ""
    pasted = _URL_RE.sub("", m.group(1)).strip()
    return pasted if len(pasted) >= 40 else ""


def compile_compose(goal: str, host_tools_set: Any = (), recent_context: str = "", owner_block: str = "") -> Optional[Dict[str, Any]]:
    """The writing lane, or None. TEXT requests, and POST requests for the Discord community; a request whose sources are
    on this PC (my documents, the screen, my inbox) is left to the roads that read them -- the net still holds there."""
    what = kind(goal)
    discord = wants_discord(goal)
    if what not in (TEXT, POST) or (what == POST and not discord) or _LOCAL_RE.search(str(goal or "")):
        return None
    tools = {str(t).lower() for t in (host_tools_set or ())}
    urls = list(dict.fromkeys(u.rstrip(".,;:!?") for u in _URL_RE.findall(str(goal or ""))))[:MAX_PAGES]
    readable = {"browser_session_open", "browser_navigate", "browser_extract"}.issubset(tools) if tools else False
    args = {"goal": str(goal).strip(), "kind": what, "urls": urls if readable else [], "unread": [] if readable else urls,
            "discord": discord, "channel": channel_named(goal) if discord else "", "context": str(recent_context or "")[-3000:],
            "owner": str(owner_block or "")[:2000], "material": material_in(goal)}
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True,
            "inputs": {"question": str(goal).strip(), "kind": what, "urls": urls},
            "steps": [{"tool": "__compose__", "args": args}]}


def _inner(result: Any) -> Dict[str, Any]:
    node = result if isinstance(result, dict) else {}
    for _ in range(3):
        nested = node.get("result")
        if isinstance(nested, dict) and ("value" in nested or "session_id" in nested or "status_code" in nested or "ok" in nested):
            node = nested
        else:
            break
    return node


async def read_page(ports: Any, url: str, timeout: int = 30) -> Dict[str, Any]:
    """One page through a headless fetch session, in the host's readable mode (the page's main text, 11fo): no window."""
    call = ports.execute_tool
    sid = ""
    try:
        opened = _inner(await call(tool="browser_session_open", args={"browser": "http-fetch", "headless": True}, timeout_seconds=timeout))
        sid = str(opened.get("session_id") or "")
        if not sid:
            return {"url": url, "ok": False, "why": "no fetch session"}
        nav = _inner(await call(tool="browser_navigate", args={"session_id": sid, "url": url}, timeout_seconds=timeout))
        status = nav.get("status_code")
        if isinstance(status, int) and status >= 400:
            return {"url": url, "ok": False, "why": f"HTTP {status}"}
        ext = _inner(await call(tool="browser_extract", args={"session_id": sid, "mode": "readable"}, timeout_seconds=timeout))
        raw = ext.get("value") or ext.get("text") or ext.get("content") or ""
        body = "\n".join(re.sub(r"[ \t]+", " ", ln).strip() for ln in str(raw).splitlines() if ln.strip())
        if len(body) < MIN_PAGE_CHARS:
            return {"url": url, "ok": False, "why": "the page had almost no text"}
        return {"url": url, "ok": True, "title": str(nav.get("title") or "")[:160], "text": body[:PAGE_CHARS]}
    except Exception as exc:  # pylint: disable=broad-except -- a page that will not come back costs that page, not the text
        return {"url": url, "ok": False, "why": type(exc).__name__}
    finally:
        if sid:
            try:
                await call(tool="browser_close", args={"session_id": sid}, timeout_seconds=10)
            except Exception:  # pylint: disable=broad-except
                pass


def _content(reply: Any) -> str:
    if isinstance(reply, dict):
        text = str(((reply.get("message") or {}).get("content")) or reply.get("content") or reply.get("text") or "")
    else:
        text = str(reply or "")
    text = _THINK_RE.sub("", text).strip()
    text = _PREAMBLE_RE.sub("", text, count=1).strip()
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```[\w-]*\n?|\n?```$", "", text).strip()
    return text


def writing_prompt(args: Dict[str, Any], pages: List[Dict[str, Any]]) -> str:
    parts: List[str] = []
    if args.get("context"):
        parts.append("RECENT CONVERSATION (context only):\n" + str(args["context"]))
    if args.get("owner"):
        parts.append(str(args["owner"]))
    for p in pages:
        if p.get("ok"):
            parts.append(f"SOURCE: {p.get('title') or p['url']}\nURL: {p['url']}\n{p['text']}")
        else:
            parts.append(f"SOURCE NOT READ: {p['url']} ({p.get('why')}). Do not guess what it says.")
    if args.get("material"):
        parts.append("TEXT HE PASTED:\n" + str(args["material"]))
    if args.get("discord"):
        parts.append(f"This is for Discord: under {DISCORD_LIMIT} characters, Discord markdown (bold, short lists) is fine, "
                     "no @everyone or @here.")
    parts.append("HIS REQUEST: " + str(args.get("goal") or ""))
    return "\n\n".join(parts)


async def write(ports: Any, args: Dict[str, Any], pages: List[Dict[str, Any]]) -> str:
    chat = getattr(ports, "chat", None)
    if chat is None:
        return ""
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": writing_prompt(args, pages)}]
    text = _content(await asyncio.wait_for(chat(messages), timeout=WRITE_TIMEOUT))
    if text and _PLACEHOLDER_RE.search(text):     # once more, told what was wrong
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": "That has placeholders in it. Write it again with none: leave out anything the "
                                                 "sources do not say."}]
        again = _content(await asyncio.wait_for(chat(messages), timeout=WRITE_TIMEOUT))
        text = again or text
    if args.get("discord") and len(text) > DISCORD_LIMIT:
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": f"Too long for Discord. Same text, under {DISCORD_LIMIT} characters."}]
        text = _content(await asyncio.wait_for(chat(messages), timeout=WRITE_TIMEOUT)) or text
    return text


def _out(ok: bool, public: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "compose", "ok": ok, "result": public, "public": public, "summary": summary}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    """`__compose__`: read the named pages, write, reply with the text. Discord: keep it as the draft "post it" posts, or
    post it now when he said to post it."""
    args = dict(raw_step.get("args") or {})
    if (_REPLY_KIND_RE.search(str(args.get("goal") or "")) and not args.get("urls") and not args.get("unread")
            and not args.get("material")):
        return _out(True, {"asked": "reply_to_what"},
                    "A reply to what? Paste the message after your request, like: write a reply to: <their message>, "
                    "or give me its link.")
    pages = list(await asyncio.gather(*(read_page(ports, u) for u in args.get("urls") or [])))
    pages += [{"url": u, "ok": False, "why": "this PC has no page reader"} for u in args.get("unread") or []]
    try:
        text = await write(ports, args, pages)
    except asyncio.TimeoutError:     # run 562 said only "That didn't work:" -- say why
        return _out(False, {"pages_read": sum(1 for p in pages if p.get("ok"))},
                    "The model didn't finish writing in 10 minutes. It was probably still loading or busy "
                    "(a game or another job on the GPU). Ask again in a minute.")
    public = {"pages_read": sum(1 for p in pages if p.get("ok")), "pages": [{k: p.get(k) for k in ("url", "ok", "why")} for p in pages],
              "chars": len(text)}
    if not text:
        return _out(False, public, "I couldn't write that just now: the model gave nothing back. Ask me again in a moment.")
    unread = [p["url"] for p in pages if not p.get("ok")]
    note = ("\n\n(I couldn't read " + ", ".join(unread) + ", so nothing from it is in there.)") if unread else ""
    db = getattr(ports, "db_path", "") or ""
    if not args.get("discord"):
        if db and community_discord.get(db, "draft_text"):
            community_discord.put(db, "draft_text", None)     # "post it" after this text must not post an older Discord draft
        return _out(True, public, text + note)
    connected = bool(db) and community_discord.connected(db)
    channel = str(args.get("channel") or (community_discord.get(db, "announce_channel") if db else "") or "").lstrip("#")
    if not connected:
        return _out(True, public, text + note + "\n\nThe Discord bot isn't connected, so I can't post it. Say \"connect discord\" first.")
    if args.get("kind") == POST:
        posted = await community_discord.run_step({"args": {"action": "post", "channel": channel, "text": text}}, {}, run_id=run_id, ports=ports)
        public["posted"] = bool(posted.get("ok"))
        return _out(bool(posted.get("ok")), public, f"{posted.get('summary')}\n\n{text}")
    community_discord.put(db, "draft_text", text)
    community_discord.put(db, "draft_channel", channel or None)
    community_discord.put(db, "draft_at", int(time.time()))
    where = f"#{channel}" if channel else "the announcements channel"
    public["draft_kept"] = True
    return _out(True, public, text + note + f"\n\nSay **post it** and I'll post this in {where}.")
