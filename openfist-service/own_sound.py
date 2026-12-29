"""own_sound.py -- 10bg CAP4 N6: everyday work on his sound and video files, done by code and read back.

A recording as another format, a part of it, its start or end or middle taken out, several put together, louder or
quieter, faster or slower; a video's sound on its own, a video without its sound, smaller, turned, under a size for a
mail, a picture or a gif out of it; how long one is. A whole folder at once where that makes sense.

The request is read whole or not at all, like `own_files` and `own_media`: words left over mean the planner's. The work is
one script the host runs beside the files (`WORKER`), with the ffmpeg of this PC. It makes new files only, never writes
over one, and measures what it made (length, streams, frame size, loudness) before it says so. The original stays as it was.

Nothing here imports openfist_main; host calls go through the ports every delegated step is given."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

import own_docs as D
import own_files as F

WORKFLOW, STEP = "files.sound", "__own_sound__"
SOUNDS = ("mp3", "wav", "m4a", "flac", "ogg", "aac", "opus", "wma")
VIDEOS = ("mp4", "mov", "mkv", "avi", "webm", "m4v", "wmv", "mpg", "mpeg")
MADE = ("mp3", "wav", "m4a", "flac", "ogg", "opus", "mp4", "mov", "mkv", "avi", "webm", "m4v")     # what can be written
SECONDS = 300          # the longest a script may run on the host

# ============================================================================================ the times he says
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15,
            "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "fifty": 50, "sixty": 60, "ninety": 90}
_UNIT = r"(?:hours?|hrs?|minutes?|mins?|seconds?|secs?|s)\b"
_PIECE = r"(\d+(?:\.\d+)?)\s*-?\s*(hours?|hrs?|minutes?|mins?|seconds?|secs?|s)\b"
_SPOKEN_RE = re.compile(_PIECE + r"(?:\s*,?\s*(?:and\s+)?" + _PIECE + r")?(?:\s*,?\s*(?:and\s+)?" + _PIECE + ")?", re.I)
_CLOCK_RE = re.compile(r"(?<![\d:.@])(?:(\d{1,2}):)?(\d{1,3}):([0-5]\d(?:\.\d+)?)(?![\d:])(?:\s*(?:minutes?|mins?)\b)?")


def _times(t: str) -> str:
    """Every time in his words as "#<seconds>": 0:10, 1 minute 30, half a minute, ten seconds."""
    t = re.sub(r"\bhalf\s+an?\s+(minute|hour)\b", lambda m: "30 seconds" if m.group(1).lower() == "minute" else "30 minutes", t, flags=re.I)
    t = re.sub(r"\b(?:an?|one)\s+minute\s+and\s+a\s+half\b", "90 seconds", t, flags=re.I)
    t = re.sub(r"\b(" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + r")\s+(?=(?:and\s+)?" + _UNIT + ")", lambda m: f"{_NUMBERS[m.group(1).lower()]} ", t, flags=re.I)
    t = re.sub(r"\b(first|last|opening|final)\s+(?=(?:minute|hour|second)\b)", r"\1 1 ", t, flags=re.I)
    t = re.sub(r"\ban?\s+(?=(?:minute|hour|second)\b)", "1 ", t, flags=re.I)
    t = re.sub(r"\b(\d+\s*(?:minutes?|mins?))\s+(?:and\s+)?([1-5]?\d)(?![\d:.]|\s*" + _UNIT + ")", r"\1 \2 seconds", t, flags=re.I)      # "1 minute 30"
    t = re.sub(r"(?<![\w@#.:])(\d+(?:\.\d+)?)(\s*(?:to|until|till|and|-|\u2013)\s*)(?=\d+(?:\.\d+)?\s*(hours?|minutes?|mins?|seconds?|secs?|s)\b)", r"\1 \3\2", t, flags=re.I)
    t = _CLOCK_RE.sub(lambda m: "#%g" % (int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + float(m.group(3))), t)

    def said(m: "re.Match[str]") -> str:
        total = 0.0
        for n, unit in zip(m.groups()[::2], m.groups()[1::2]):
            if n:
                total += float(n) * {"h": 3600, "m": 60, "s": 1}[unit[0].lower()]
        return "#%g" % total
    t = _SPOKEN_RE.sub(said, t)
    return re.sub(r"\bsecond\s+(\d+(?:\.\d+)?)\b", r"#\1", t, flags=re.I)


# ============================================================================================ the requests
_W = r"(?:audio|sound|music|video|voice|song|recording|track|clip|film|movie|memo|podcast|interview|file|" + "|".join(SOUNDS + VIDEOS) + ")"
_P = r"(?:(?:the|my|this|that)\s+)?(?:" + _W + r"\s+){0,3}(?:(?:called|named|at)\s+)?@(?P<x>\d)"
_MANY = (r"(?:(?:all|every|each)\s+)?(?:of\s+)?(?:the\s+|my\s+)?(?P<kind>(?:" + _W + r"|\.\w{3,4})s?(?:\s+(?:files?|recordings?|clips?|memos?))?)" + F._IN + F._D.format("a"))
_SRC = "(?:" + _P + "|" + _MANY + ")"
_LIST = (r"(?:the\s+)?(?:(?:two|three|four)\s+)?(?:" + _W + r"s?\s+){0,3}(?P<list>@\d(?:(?:\s*,\s*and\s+|\s*&\s*|\s*,\s*|\s+and\s+|\s+with\s+|\s+then\s+)(?:the\s+)?(?:" + _W + r"\s+){0,2}@\d)+)")
_TAIL_RE = re.compile(
    r"\s*,?\s*(?:(?:and|then)\s+)*(?:(?:save|call|name|put|store|write|make)\s+(?:it|that|them|this|the\s+(?:results?|copy|copies|rest|part|clip|sound|audio|picture|gif|new\s+(?:one|file|video|recording)))\s+"
    r"(?:(?:as|in|to|into|at|under)\s+)?|save\s+(?:as|in|to|into)\s+|(?:as|in|to|into|at|under|called|named)\s+)(?:(?:the|a|an|one|single|new)\s+)*(?:(?:folder|directory|picture|image|gif|copy|" + _W
    + r")\s+)*(?:,?\s*(?:called|named|at|as)\s+)?@(?P<to>\d)(?:\s+(?:folder|directory))?$", re.I)
_T = r"#(?P<{0}>\d+(?:\.\d+)?)"
_TO = r"\s*(?:to|until|till|through|and|-|\u2013)\s*"
_FROM_TO = r"(?:from\s+|between\s+)?(?:" + _T.format("s") + r"|the\s+(?:start|beginning))(?:" + _TO + "(?:" + _T.format("e") + r"|the\s+end)|\s+(?:on|onwards?))"
_PART = r"(?:(?:just|only)\s+)?(?:(?:the|a)\s+)?(?:(?:part|bit|section|piece|clip|stretch|segment)\s+)?"
_OF = r"\s+(?:of|from|in|out\s+of|off(?:\s+of)?)\s+"
_KEEP = r"(?:keep|save|take|extract|get|copy|export|give\s+me|make)"
_DROP = r"(?:cut|trim|remove|delete|drop|chop|clip|take|strip|skip|lose)"
_ENDS = r"(?P<which>first|last|opening|final)\s+" + _T.format("n")
_FMT = r"(?:an?\s+)?\.?(?P<fmt>" + "|".join(MADE) + r")s?(?:\s+(?:files?|format|videos?|audio))?"
_SOUND = r"(?:(?:just|only|all)\s+)*(?:(?:the|its|their)\s+)?(?:sound|audio|music|soundtrack)(?:\s*track)?"
_CUT_RES = (re.compile(r"^(?:cut|trim|clip|crop|shorten|" + _KEEP + r")\s+" + _PART + r"(?:(?:of|from)\s+)?" + _SRC + r"\s*,?\s*(?:down\s+)?(?:to\s+)?(?:(?:just|only)\s+)?(?:the\s+part\s+)?" + _FROM_TO + "$", re.I),
            re.compile(r"^" + _KEEP + r"\s+" + _PART + _FROM_TO + _OF + _P + "$", re.I))
_DROP_MID_RE = re.compile(r"^(?:remove|delete|drop)\s+" + _PART + r"(?:from\s+|between\s+)?" + _T.format("s") + _TO + _T.format("e") + _OF + _P + "$", re.I)
_KEEP_END_RES = (re.compile(r"^" + _KEEP + r"\s+(?:(?:just|only)\s+)?(?:the\s+)?" + _ENDS + r"\s+(?:of|from|in)\s+" + _SRC + "$", re.I),
                 re.compile(r"^(?:cut|trim|shorten|clip)\s+" + _SRC + r"\s+(?:down\s+)?to\s+(?:(?:just|only)\s+)?(?:(?:the|its)\s+)?(?:(?P<which>first|last|opening|final)\s+)?" + _T.format("n") + "$", re.I))
_DROP_END_RES = (re.compile(r"^" + _DROP + r"\s+(?:off\s+)?(?:the\s+)?" + _ENDS + _OF + _SRC + "$", re.I),
                 re.compile(r"^" + _DROP + r"\s+" + _T.format("n") + r"\s+(?:from|off(?:\s+of)?)\s+the\s+(?P<which>start|beginning|front|end)\s+of\s+" + _SRC + "$", re.I))
_JOIN_RE = re.compile(r"^(?:merge|combine|join|put|stitch|append|glue)\s+(?:together\s+)?" + _LIST + r"(?:\s+together)?(?:\s*,?\s*(?:in)?to\s+(?:one|a\s+single)(?:\s+" + _W + r"){0,2})?$", re.I)
_CONVERT_RE = re.compile(r"^(?:convert|turn|change|save|export|make)\s+" + _SRC + r"(?:\s+(?:in)?(?:to|as)\s+" + _FMT + ")?$", re.I)
_SOUND_RES = (re.compile(r"^(?:save|extract|get|pull|rip|take|export|copy|give\s+me)\s+(?:out\s+)?" + _SOUND + r"\s+(?:(?:out\s+)?of|from|in)\s+" + _SRC + r"(?:\s+(?:in)?(?:to|as)\s+" + _FMT + ")?$", re.I),
              re.compile(r"^(?:make|create|get|save|give\s+me)\s+(?:me\s+)?" + _FMT + r"\s+(?:(?:out\s+)?of|from)\s+(?:the\s+(?:sound|audio)\s+(?:of|in)\s+)?" + _SRC + "$", re.I))
_MUTE_RES = (re.compile(r"^(?:remove|strip|delete|take|drop|cut)\s+(?:out\s+)?" + _SOUND + r"\s+(?:(?:out\s+)?of|from|off|in)\s+" + _SRC + "$", re.I), re.compile(r"^(?:mute|silence)\s+" + _SRC + "$", re.I),
             re.compile(r"^make\s+(?:" + _SRC + r"\s+silent|a\s+(?:silent|muted)\s+(?:copy|version)\s+of\s+" + _P.replace("<x>", "<y>") + ")$", re.I))
_MUCH = r"(?:(?:a\s+(?:bit|little|lot)|much|slightly)\s+)?"
_LOUD_RES = (re.compile(r"^(?:make|turn)\s+" + _SRC + r"\s+(?:" + _MUCH + r"(?P<more>louder|quieter|softer)|(?P<part>twice|half)\s+as\s+loud)$", re.I),
             re.compile(r"^(?P<way>turn\s+up|raise|increase|boost|turn\s+down|lower|reduce|decrease)\s+the\s+(?:volume|sound|loudness)\s+(?:of|in|on)\s+" + _SRC + r"(?:\s+by\s+(?P<db>\d{1,2})\s*(?:db|decibels?))?$", re.I))
_BY = (r"(?:(?P<w>\d{2,4})\s*(?:x|\u00d7|by)\s*(?P<h>\d{2,4})(?:\s*(?:px|pixels?))?|(?P<n>\d{2,4})\s*(?:px|pixels?)?\s*(?P<side>wide|high|tall|in\s+width|in\s+height)|(?P<p>2160|1440|1080|720|480|360)\s*p"
       r"|(?P<half>half)(?:\s+(?:of\s+)?(?:its|the)\s+(?:original\s+)?size)?)")
_RESIZE_RE = re.compile(r"^(?:resize|scale|shrink|reduce|make|bring|convert|change)\s+" + _SRC + r"\s*,?\s*(?:down\s+)?(?:(?:in)?to\s+)?" + _BY + "$", re.I)
_LESS = r"(?:under|below|less\s+than|smaller\s+than|at\s+most|no\s+(?:more|bigger|larger)\s+than|max(?:imum)?)\s+(?P<amount>\d+(?:\.\d+)?)\s*(?P<unit>kb|mb|gb|kilobytes?|megabytes?|gigabytes?)(?:\s+(?:in\s+size|big))?"
_WEIGHT_RE = re.compile(r"^(?:(?:make|save|create|give\s+me|get)\s+(?:me\s+)?a\s+(?:smaller\s+)?(?:copy|version)\s+of|compress|shrink|reduce|get|make|bring)\s+" + _P
                        + r"\s*,?\s*(?:(?:that|which)\s+is\s+|so\s+(?:that\s+)?it(?:'s|\s+is)\s+)?(?:down\s+)?(?:to\s+)?(?:be\s+)?" + _LESS + "$", re.I)
_SHOT = r"(?:picture|still|frame|screenshot|image|photo|thumbnail|snapshot)(?:\s+(?:picture|image|frame))?"
_STILL_RES = (re.compile(r"^(?:save|take|get|grab|extract|make|export|create|give\s+me)\s+(?:me\s+)?(?:an?|the)\s+" + _SHOT + r"\s+(?:(?:out\s+)?of|from|in)\s+" + _P + r"\s*,?\s*(?:at|from)\s+(?:the\s+)?" + _T.format("s") + r"(?:\s+mark)?$", re.I),
              re.compile(r"^(?:save|take|get|grab|extract|make|export|create|give\s+me)\s+(?:me\s+)?(?:an?|the)\s+" + _SHOT + r"\s+at\s+(?:the\s+)?" + _T.format("s") + r"(?:\s+mark)?\s+(?:(?:out\s+)?of|from|in)\s+" + _P + "$", re.I))
_FAST = r"(?:(?P<part>twice|half|double)(?:\s+(?:as\s+fast|(?:the\s+|its\s+)?(?:normal\s+)?speed))|(?P<n>\d(?:\.\d+)?)\s*(?:x|times)(?:\s+(?:as\s+fast|faster|(?:the\s+)?(?:normal\s+)?speed))?)"
_SPEED_RE = re.compile(r"^(?:make|play|speed\s+up|slow\s+down|slow|speed|turn|change)\s+" + _P + r"\s*,?\s*(?:(?:up|down)\s+)?(?:(?:run|play)\s+)?(?:(?:to|at|by)\s+)?" + _FAST + "$", re.I)
_TURN_RE = re.compile(r"^(?:rotate|turn)\s+" + _SRC + r"\s*,?\s*(?:by\s+)?(?:(?P<deg>90|180|270)\s*(?:degrees?|\u00b0)?\s*)?(?:(?:to\s+the\s+)?(?P<way>clockwise|(?:counter|anti)[\s-]?clockwise|left|right|upside\s+down))?$", re.I)
_GIF_RES = (re.compile(r"^(?:make|create|save|get|give\s+me)\s+(?:me\s+)?an?\s+(?:animated\s+)?gif\s+(?:(?:out\s+)?of|from|with)\s+" + _P + r"(?:\s*,?\s*" + _FROM_TO + ")?$", re.I),
            re.compile(r"^(?:turn|convert|make|change)\s+" + _P + r"(?:\s*,?\s*" + _FROM_TO + r")?\s+(?:in)?to\s+an?\s+(?:animated\s+)?gif$", re.I))
_ABOUT_RES = (re.compile(r"^how\s+(?:long|many\s+(?:minutes?|seconds?|hours?)(?:\s+long)?)\s+(?:is|does|are)\s+" + _P + r"(?:\s+(?:last|run|take|go\s+on|play))?(?:\s+for)?$", re.I),
              re.compile(r"^(?:what(?:'s|\s+is)?|tell\s+me|give\s+me|show\s+me)\s+the\s+(?:length|duration|running\s+time|play(?:ing)?\s+time|resolution|dimensions|frame\s+size|frame\s+rate|bit\s*rate|codec)\s+(?:of|in)\s+" + _P + "$", re.I))


# other ways to say the same: each put into the words the works above are read from
_SAID_AS = tuple((re.compile(a, re.I), b) for a, b in (
    (r"\s*,?\s+so\s+(?:that\s+)?i\s+can\s+(?:listen\s+to\s+it|play\s+it|(?:e-?mail|send|share|upload)\s+it)(?:\s+(?:anywhere|by\s+(?:e-?mail|mail)))?(?=\s*,|$)", ""),
    (r"^i\s+(?:only|just)\s+(?:need|want)\s+", "keep only "),
    (r"^(?:i\s+(?:need|want))\s+(@\d)\s+as\s+(?=an?\b)", r"convert \1 to "),
    (r"^get\s+rid\s+of\s+", "remove "),
    (r"^(?:take|cut)\s+out\s+(?=(?:the\s+)?(?:first|last|opening|final|part|bit|section|piece|segment)\b)", "remove "),
    (r"^((?:the\s+)?(?:" + _W + r"\s+){0,3}@\d)\s+is\s+too\s+(?:quiet|soft|low|loud)\s*[,.;:]?\s*(?:please\s+)?(?:make|turn)\s+it\s+(louder|up|quieter|softer|down)$",
     lambda m: f"make {m.group(1)} {'louder' if m.group(2).lower() in ('louder', 'up') else 'quieter'}"),
    (r"^(put\s+.+?)\s+(?:one\s+after\s+the\s+other|back\s+to\s+back|in\s+that\s+order)$", r"\1 together"),
    (r"^flip\s+(.+?\s+upside\s+down)$", r"turn \1"),
    (r"^(convert|turn|change)\s+(.+?@\d|@\d)\s+from\s+(?:an?\s+)?\w{3,4}\s+(?=(?:in)?to\b)", r"\1 \2 "),
    (r"^(?:reduce|shrink|cut)\s+the\s+(?:file\s+)?size\s+of\s+", "reduce "),
    (r"^(make\s+.*?@\d)\s+smaller\s*,?\s*(?:to\s+)?(?=under|below|less|at\s+most)", r"\1 "),
    (r"\bseconds\s+(\d+)\s+(?:to|through|until|-)\s+(\d+)\b", r"from #\1 to #\2")))


def _plainly(t: str) -> str:
    for rx, plain in _SAID_AS:
        t = rx.sub(plain, t, count=1)
    return t


def _sources(m: "re.Match[str]", places: List[str], exts: Tuple[str, ...]) -> Optional[Dict[str, Any]]:
    """The files he means: named one by one, or those of a folder. None = not files this module works on."""
    g = m.groupdict()
    if g.get("list"):
        paths = [places[int(i)] for i in re.findall(r"@(\d)", g["list"])]
    elif g.get("x") is not None or g.get("y") is not None:
        paths = [places[int(g["x"] if g.get("x") is not None else g["y"])]]
    else:
        said = re.sub(r"\s+(?:files?|recordings?|clips?|memos?)$", "", g["kind"].lower()).lstrip(".")
        said = said if said in SOUNDS + VIDEOS else said.removesuffix("s")
        kinds = ((said,) if said in SOUNDS + VIDEOS else VIDEOS if said in ("video", "clip", "film", "movie") else () if said == "file" else SOUNDS)
        kinds = tuple(k for k in kinds if k in exts)
        folder = places[int(g["a"])]
        return {"folder": folder, "exts": list(kinds)} if kinds and not F._ext(folder) else None
    return {"paths": paths} if all(F._ext(p) in exts for p in paths) else None


def _work(t: str, places: List[str], to: str) -> Optional[Dict[str, Any]]:
    """The work in *t*, his words (times as #seconds) without the place the result goes to."""
    kind, both = F._ext(to), SOUNDS + VIDEOS

    def first(rxs: Any, exts: Tuple[str, ...] = both) -> Tuple[Optional["re.Match[str]"], Optional[Dict[str, Any]]]:
        for rx in rxs if isinstance(rxs, tuple) else (rxs,):
            m = rx.match(t)
            if m:
                src = _sources(m, places, exts)
                if src:
                    return m, src
        return None, None

    def at(m: "re.Match[str]", key: str) -> Optional[float]:
        return float(m.group(key)) if m.group(key) else None
    m, src = first(_ABOUT_RES)
    if m:
        return None if to else {"op": "about", **src}
    m, src = first(_STILL_RES, VIDEOS)
    if m:
        return {"op": "still", **src, "at": at(m, "s")} if kind in ("", "png", "jpg", "jpeg") else None
    m, src = first(_GIF_RES, VIDEOS)
    if m:
        return {"op": "gif", **src, "start": at(m, "s") or 0, "end": at(m, "e")} if kind in ("", "gif") else None
    m, src = first(_DROP_MID_RE)
    if m:
        return {"op": "drop", **src, "start": at(m, "s"), "end": at(m, "e")} if at(m, "s") < at(m, "e") else None
    m, src = first(_DROP_END_RES)
    if m:
        # "take the first 5 seconds of X" keeps them; only "... off X" takes them away
        if not (re.match(r"take\b", t, re.I) and not re.search(r"\boff\b|\bfrom\s+the\s+(?:start|beginning|front|end)\b", t, re.I)):
            return {"op": "cut", **src, **({"last_off": at(m, "n")} if m.group("which").lower() in ("last", "final", "end") else {"start": at(m, "n"), "end": None})}
    m, src = first(_KEEP_END_RES)
    if m:
        return {"op": "cut", **src, **({"last": at(m, "n")} if (m.group("which") or "").lower() in ("last", "final") else {"start": 0, "end": at(m, "n")})}
    m, src = first(_CUT_RES)
    if m:
        start, end = at(m, "s") or 0, at(m, "e")
        return {"op": "cut", **src, "start": start, "end": end} if (end is None and start) or (end or 0) > start else None
    m, src = first(_MUTE_RES, VIDEOS)
    if m:
        return {"op": "mute", **src}
    m, src = first(_SOUND_RES, VIDEOS)
    if m:
        fmt = (m.group("fmt") or kind or "mp3").lower()
        return {"op": "sound", **src, "format": fmt} if fmt in SOUNDS else None
    m, src = first(_JOIN_RE)
    if m:
        kinds = {F._ext(p) in VIDEOS for p in src["paths"]}
        return {"op": "join", **src} if len(kinds) == 1 and len(set(src["paths"])) == len(src["paths"]) else None
    m, src = first(_LOUD_RES)
    if m:
        g = m.groupdict()
        down = (g.get("more") or "").lower() in ("quieter", "softer") or g.get("part") == "half" or re.match(r"turn\s+down|lower|reduce|decrease", g.get("way") or "", re.I)
        db = float(g.get("db") or (10 if g.get("part") else 6))         # ten decibels is what the ear calls twice as loud
        return {"op": "loud", **src, "db": -db if down else db} if db else None
    m, src = first(_WEIGHT_RE)
    if m:
        return {"op": "weight", **src, "most": int(float(m.group("amount")) * {"k": 1000, "m": 1000 ** 2, "g": 1000 ** 3}[m.group("unit")[0].lower()])}
    m, src = first(_RESIZE_RE, VIDEOS)
    if m:
        g = m.groupdict()
        wide = (g.get("side") or "").lower() in ("wide", "in width")
        size = {"w": int(g["w"]), "h": int(g["h"])} if g["w"] else {"half": True} if g["half"] else {"p": int(g["p"])} if g["p"] else {"w" if wide else "h": int(g["n"])}
        return {"op": "resize", **src, **size}
    m, src = first(_SPEED_RE)
    if m:
        n = {"twice": 2.0, "double": 2.0, "half": 0.5}.get((m.group("part") or "").lower()) or float(m.group("n") or 0)
        slow = re.match(r"slow", t, re.I)
        if slow and n > 1:                                              # "slow it down 2x"
            n = 1 / n
        return {"op": "speed", **src, "factor": n} if 0.25 <= n <= 4 and n != 1 else None
    m, src = first(_TURN_RE, VIDEOS)
    if m and (m.group("deg") or m.group("way")):
        way = re.sub(r"[\s-]+", "", (m.group("way") or "").lower())
        deg = 180 if way == "upsidedown" else int(m.group("deg") or 90)
        return {"op": "turn", **src, "degrees": (360 - deg if way in ("left", "counterclockwise", "anticlockwise") else deg)}
    m, src = first(_CONVERT_RE)
    if m:
        fmt = (m.group("fmt") or kind).lower()
        if fmt not in MADE or "folder" in src and to and kind:
            return None
        if "folder" in src:                                             # those that are that already stay as they are
            src["exts"] = [e for e in src["exts"] if e != fmt]
        elif fmt == F._ext(src["paths"][0]):
            return None                                                 # a copy, which is `named_files`' work
        from_sound = any(e in SOUNDS for e in (src.get("exts") or [F._ext(p) for p in src.get("paths", [])]))
        if from_sound and fmt in VIDEOS or not src.get("exts", True):
            return None
        return {"op": "sound" if fmt in SOUNDS and not from_sound else "convert", **src, "format": fmt}
    return None


def parse(goal: Any) -> Optional[Dict[str, Any]]:
    """The whole request as one of the works, or None."""
    if len(str(goal or "")) > 900 or re.search(r"https?://|\bwww\.", str(goal or ""), re.I):
        return None
    t, places = F._masked(str(goal or ""))
    if not places or len(places) > 9 or not any(F._ext(p) in SOUNDS + VIDEOS or not F._ext(p) for p in places):
        return None
    t = _times(_plainly(t))
    ask, to = None, ""
    m = _TAIL_RE.search(t)
    if m and f"@{m.group('to')}" not in t[:m.start()] and "@" in t[:m.start()]:
        to = places[int(m.group("to"))]
        ask = _work(_plainly(t[:m.start()].rstrip(" ,")), places, to)
    if ask is None:
        to, ask = "", _work(t, places, "")
    if ask is None or len({int(i) for i in re.findall(r"@(\d)", t)}) != len(places):
        return None
    if to:
        ends = F._ext(to)
        if ends and "folder" in ask:
            return None
        if ends and ask["op"] not in ("still", "gif"):
            heard = ask["op"] == "sound" or F._ext(ask["paths"][0]) in SOUNDS
            if ends not in MADE or (ends in SOUNDS) != heard or ask.get("format", ends) != ends:
                return None
        ask["to"] = to
    return ask


def compile_goal(goal: str, host_tools_set: Any, platform: str = "") -> Optional[Dict[str, Any]]:
    ask = parse(goal)
    if ask is None or not {"run_script", "folder_scan"} <= {str(x).lower() for x in host_tools_set or ()}:
        return None
    ask = {**ask, "platform": str(platform or "").lower()}
    # terminal, as own_media's: what could not be done is said, never tried again by typing
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": ask, "steps": [{"tool": STEP, "args": ask}]}


def taken_short(workflow: Any, goal: str, host_tools_set: Any) -> List[str]:
    """The paths, when another route took a request that is read whole here."""
    if not workflow or str(workflow.get("workflow") or "") == WORKFLOW or compile_goal(goal, host_tools_set) is None:
        return []
    return F.local_paths(goal)


# ============================================================================================ the work, on the host
WORKER = r'''# OpenFist: work on sound and video files he named. New files only, each measured after it is written.
import json, os, re, shutil, subprocess, sys, time
ASK = json.loads(__ASK__)
SOUNDS = __SOUNDS__
MOST = 200
UNTIL = time.time() + ASK["seconds"]
QUIET = {"creationflags": 0x08000000} if os.name == "nt" else {}
FF = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-n"]


class No(Exception):
    pass


def ext(p):
    return os.path.splitext(p)[1].lstrip(".").lower()


def stem(p):
    return os.path.splitext(os.path.basename(p))[0]


def natural(name):
    """page2 before page10."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p) for p in re.split(r"(\d+)", name.lower()) if p]


def sources():
    if "paths" in ASK:
        found = [os.path.expanduser(p) for p in ASK["paths"]]
        gone = [p for p in found if not os.path.isfile(p)]
        if gone:
            raise No("there is no file " + ", ".join(gone))
        return found
    folder = os.path.expanduser(ASK["folder"])
    if not os.path.isdir(folder):
        raise No("there is no folder " + folder)
    found = sorted((e.path for e in os.scandir(folder) if e.is_file() and ext(e.name) in ASK["exts"]), key=lambda p: natural(os.path.basename(p)))
    if not found:
        raise No("there are no such files in " + folder)
    if len(found) > MOST:
        raise No("there are %d such files in %s; I take at most %d at a time" % (len(found), folder, MOST))
    return found


def run(argv):
    left = UNTIL - time.time()
    if left < 2:
        raise No("it takes longer than the %d minutes I have for one request" % round(ASK["seconds"] / 60))
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=left, **QUIET)
    except subprocess.TimeoutExpired:
        raise No("it takes longer than the %d minutes I have for one request" % round(ASK["seconds"] / 60))
    said = done.stderr.decode("utf-8", "replace")
    if done.returncode:
        raise No("ffmpeg could not do it: " + (said.strip().splitlines() or ["no reason given"])[-1][-200:])
    return done.stdout, said


def info(path):
    try:
        out, _said = run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path])
    except No as exc:
        if "longer than" in str(exc):
            raise
        raise No(os.path.basename(path) + " cannot be read as sound or video")
    d = json.loads(out.decode("utf-8", "replace"))
    got = {"path": path, "bytes": os.path.getsize(path), "seconds": float(d["format"].get("duration") or 0), "audio": "", "video": "", "cover": False}
    for s in d["streams"]:
        if s["codec_type"] == "audio" and not got["audio"]:
            got["audio"], got["rate"] = s.get("codec_name") or "?", int(s.get("sample_rate") or 0)
        elif s["codec_type"] == "video" and (s.get("disposition") or {}).get("attached_pic"):
            got["cover"] = True
        elif s["codec_type"] == "video" and not got["video"]:
            w, h = int(s["width"]), int(s["height"])
            turned = [x.get("rotation") for x in s.get("side_data_list") or [] if "rotation" in x] + [(s.get("tags") or {}).get("rotate") or 0]
            if abs(int(float(turned[0]))) % 180 == 90:          # a phone's film, held upright
                w, h = h, w
            up, _, down = (s.get("avg_frame_rate") or "0/1").partition("/")
            got.update(video=s.get("codec_name") or "?", size=[w, h], fps=round(float(up) / float(down or 1), 2) if float(down or 1) else 0)
    if not got["audio"] and not got["video"]:
        raise No(os.path.basename(path) + " has neither sound nor video in it")
    return got


def level(path):
    _out, said = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", path, "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"])
    m = re.search(r"mean_volume: (-?[\d.]+) dB", said)
    return float(m.group(1)) if m else None


def sound_codec(kind, src=None):
    if kind == "wav":
        return ["-c:a", src["audio"] if src and src["audio"].startswith("pcm_") and src["audio"].endswith("le") else "pcm_s16le"]
    return {"mp3": ["-c:a", "libmp3lame", "-q:a", "2"], "flac": ["-c:a", "flac"], "ogg": ["-c:a", "libvorbis", "-q:a", "6"], "opus": ["-c:a", "libopus", "-b:a", "128k"],
            "webm": ["-c:a", "libopus", "-b:a", "128k"], "avi": ["-c:a", "libmp3lame", "-q:a", "2"]}.get(kind, ["-c:a", "aac", "-b:a", "192k"])


def film_codec(kind):
    if kind == "webm":
        return ["-c:v", "libvpx-vp9", "-crf", "31", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1"]
    if kind == "avi":
        return ["-c:v", "mpeg4", "-q:v", "3"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"] + (["-movflags", "+faststart"] if kind in ("mp4", "mov", "m4v") else [])


EVEN = "crop=trunc(iw/2)*2:trunc(ih/2)*2"


def whole(src, kind, vf=(), af=()):
    """The maps, filters and codecs of a new file of *kind* made from all of *src*."""
    argv = []
    if kind in SOUNDS:
        argv += ["-map", "0:a:0"]
        if src["cover"] and kind in ("mp3", "m4a", "flac"):
            argv += ["-map", "0:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
    else:
        argv += ["-map", "0:V:0", "-map", "0:a:0?", "-vf", ",".join(list(vf) + [EVEN])] + film_codec(kind)
    if af:
        argv += ["-af", ",".join(af)]
    return argv + sound_codec(kind, src)


def span(src):
    """Where the part he wants begins and how long it is."""
    long = src["seconds"]
    if ASK.get("last") is not None:
        start, end = max(0, long - ASK["last"]), long
    elif ASK.get("last_off") is not None:
        start, end = 0, long - ASK["last_off"]
    else:
        start, end = ASK.get("start") or 0, long if ASK.get("end") is None else ASK["end"]
    if start >= long - 0.05 or end <= 0.05:
        raise No("%s is only %s long" % (os.path.basename(src["path"]), clock(long)))
    return start, min(end, long) - start


def clock(s):
    s = int(round(s))
    return ("%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)) if s >= 3600 else "%d:%02d" % (s // 60, s % 60)


def plan(src, kind):
    """(ffmpeg's words, what the new file must be) for one file."""
    op, inp = ASK["op"], ["-i", src["path"]]
    must = {"seconds": src["seconds"], "audio": bool(src["audio"]), "video": bool(src["video"]) and kind not in SOUNDS, "size": src.get("size")}
    if op in ("sound", "loud") and not src["audio"]:
        raise No(os.path.basename(src["path"]) + " has no sound in it")
    if op in ("mute", "resize", "turn", "still", "gif") and not src["video"]:
        raise No(os.path.basename(src["path"]) + " has no picture in it")
    if op == "cut":
        start, long = span(src)
        must["seconds"] = long
        return ["-ss", "%.3f" % start] + inp + ["-t", "%.3f" % long] + whole(src, kind), must
    if op == "drop":
        a, b = ASK["start"], min(ASK["end"], src["seconds"])
        if a >= src["seconds"]:
            raise No("%s is only %s long" % (os.path.basename(src["path"]), clock(src["seconds"])))
        must["seconds"] = src["seconds"] - (b - a)
        keep = "not(gte(t\\,%.3f)*lt(t\\,%.3f))" % (a, b)
        return inp + whole(src, kind, ["select=" + keep, "setpts=N/FRAME_RATE/TB"], ["aselect=" + keep, "asetpts=N/SR/TB"] if src["audio"] else []), must
    if op in ("convert", "sound"):
        fits = op == "convert" and kind in ("mp4", "mov", "mkv", "m4v") and src["video"] == "h264" and src["audio"] in ("aac", "")
        return inp + (["-map", "0:V:0", "-map", "0:a:0?", "-c", "copy"] if fits else whole(src, kind)), must
    if op == "mute":
        must["audio"] = False
        return inp + ["-map", "0:V:0", "-an", "-c:v", "copy"], must
    if op == "loud":
        af = ["volume=%gdB" % ASK["db"]] + (["alimiter=limit=0.95:level=disabled"] if ASK["db"] > 0 else [])
        if kind in SOUNDS:
            return inp + whole(src, kind, (), af), must
        return inp + ["-map", "0:V:0", "-map", "0:a:0", "-c:v", "copy", "-af", ",".join(af)] + sound_codec(kind, src), must
    if op == "resize":
        w, h = src["size"]
        by = (0.5 if ASK.get("half") else ASK["p"] / min(w, h) if "p" in ASK else min(ASK["w"] / w, ASK["h"] / h) if "w" in ASK and "h" in ASK else ASK["w"] / w if "w" in ASK else ASK["h"] / h)
        must["size"] = [max(2, round(w * by / 2) * 2), max(2, round(h * by / 2) * 2)]
        return inp + whole(src, kind, ["scale=%d:%d" % tuple(must["size"]), "setsar=1"]), must
    if op == "turn":
        if ASK["degrees"] != 180:
            must["size"] = src["size"][::-1]
        return inp + whole(src, kind, {90: ["transpose=1"], 180: ["hflip", "vflip"], 270: ["transpose=2"]}[ASK["degrees"]]), must
    if op == "speed":
        f, steps = ASK["factor"], []
        must["seconds"] = src["seconds"] / f
        while f > 2:
            steps.append(2.0); f /= 2
        while f < 0.5:
            steps.append(0.5); f *= 2
        return inp + whole(src, kind, ["setpts=PTS/%g" % ASK["factor"]], ["atempo=%g" % x for x in steps + [f]] if src["audio"] else []), must
    if op == "still":
        if ASK["at"] >= src["seconds"]:
            raise No("%s is only %s long" % (os.path.basename(src["path"]), clock(src["seconds"])))
        return ["-ss", "%.3f" % ASK["at"]] + inp + ["-map", "0:V:0", "-frames:v", "1"] + (["-q:v", "2"] if kind != "png" else []), {"size": src["size"], "video": True, "audio": False}
    if op == "gif":
        start, long = span(src)
        if long > 60:
            raise No("a gif of %s would be huge; tell me which part, a minute at most" % clock(long))
        w = min(480, src["size"][0])
        return (["-ss", "%.3f" % start, "-t", "%.3f" % long] + inp + ["-filter_complex", "[0:V:0]fps=12,scale=%d:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse" % w, "-an"],
                {"seconds": long, "video": True, "audio": False})
    raise No("I do not know how to do that")


def even(size):
    return [size[0] // 2 * 2, size[1] // 2 * 2]


def check(path, must):
    """The new file, measured: a claim rests on this and on nothing before it."""
    got = info(path)
    wrong = []
    if must.get("seconds") and abs(got["seconds"] - must["seconds"]) > 0.4 + must["seconds"] * 0.01:
        wrong.append("it is %.1f s long and should be %.1f s" % (got["seconds"], must["seconds"]))
    for kind in ("audio", "video"):
        if kind in must and bool(got[kind]) != must[kind]:
            wrong.append("it has %s %s" % ("no" if must[kind] else "still", "sound" if kind == "audio" else "picture"))
    if must.get("video") and must.get("size") and even(got["size"]) != even(must["size"]):
        wrong.append("its frame is %d x %d" % tuple(got["size"]))
    if must.get("most") and got["bytes"] > must["most"]:
        wrong.append("it is still %d bytes" % got["bytes"])
    if wrong:
        raise No("the new file was not right (%s), so I took it away again" % "; ".join(wrong))
    return got


def goes_to(src, mark, kind):
    """Where the new file of *src* goes, by his words or beside it under a name that says what was done."""
    to = os.path.expanduser(ASK.get("to") or "")
    if to and ext(to):
        return to
    return os.path.join(to or os.path.dirname(src), stem(src) + mark + "." + kind)


def free(paths):
    low = [os.path.normcase(os.path.abspath(p)) for p in paths]
    twice = [p for p, n in zip(paths, low) if low.count(n) > 1]
    if twice:
        raise No("more than one of them would be called " + os.path.basename(twice[0]))
    there = [p for p in paths if os.path.exists(p)]
    if there:
        raise No("%s is already there, and I write over nothing" % ", ".join(there[:5]))
    for parent in {os.path.dirname(os.path.abspath(p)) for p in paths}:
        if not os.path.isdir(parent):
            if not os.path.isdir(os.path.dirname(parent)):
                raise No("there is no folder " + parent)
            os.mkdir(parent)


def made(path, argvs, must):
    """Written under a name of its own first: a file that is stopped half way or not right never gets the name he gave."""
    part = os.path.join(os.path.dirname(os.path.abspath(path)), ".openfist-%d-%s" % (os.getpid(), os.path.basename(path)))
    try:
        for argv in argvs:
            run(FF + argv + [part])
        got = check(part, must)
        if os.path.exists(path):
            raise No(path + " is already there, and I write over nothing")
        os.rename(part, path)
        return {**got, "path": path}
    finally:
        if os.path.exists(part):
            os.remove(part)


def lighter(src, path, kind):
    """Under the size he gave: the sound and the picture share the bytes there are; a second try when the first is over."""
    if src["bytes"] <= ASK["most"]:
        raise No("%s is already smaller than that (%d bytes)" % (os.path.basename(src["path"]), src["bytes"]))
    must = {"seconds": src["seconds"], "audio": bool(src["audio"]), "video": bool(src["video"]), "most": ASK["most"]}
    last = None
    for share in (0.93, 0.8):
        rate = ASK["most"] * 8 * share / max(src["seconds"], 0.1) / 1000
        if not src["video"]:
            if kind in ("wav", "flac"):
                raise No("a %s keeps every sound and cannot be made that small; as an MP3 it can" % kind)
            rate = min(rate, 256)
            if rate < 24:
                raise No("%s of sound do not fit in that and stay clear" % clock(src["seconds"]))
            argv = ["-i", src["path"], "-map", "0:a:0"] + sound_codec(kind)[:2] + ["-b:a", "%dk" % rate]
        else:
            heard = min(128, max(32, rate * 0.12)) if src["audio"] else 0
            seen = rate - heard
            if seen < 60:
                raise No("%s of video do not fit in that and stay watchable" % clock(src["seconds"]))
            w, h = src["size"]
            tall = min(h, 1080 if seen > 2500 else 720 if seen > 1000 else 480 if seen > 400 else 360)
            argv = (["-i", src["path"], "-map", "0:V:0", "-map", "0:a:0?", "-vf", "scale=-2:%d,setsar=1" % (tall // 2 * 2)] + film_codec("mp4")[:4]
                    + ["-b:v", "%dk" % seen, "-maxrate", "%dk" % (seen * 1.3), "-bufsize", "%dk" % (seen * 2), "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-c:a", "aac", "-b:a", "%dk" % max(heard, 32)])
        try:
            return made(path, [argv], must)
        except No as exc:
            last = exc
            if "still" not in str(exc):
                raise
    raise last


def joined(srcs):
    kind = ext(srcs[0]["path"]) if ext(srcs[0]["path"]) in __MADE__ else "mp3" if ext(srcs[0]["path"]) in SOUNDS else "mp4"
    path = goes_to(srcs[0]["path"], "-joined", kind)
    kind = ext(path)
    film = kind not in SOUNDS
    if film and not all(s["video"] for s in srcs) or not film and not all(s["audio"] for s in srcs):
        raise No("one of them has no " + ("picture" if film else "sound") + " in it")
    free([path])
    argv, chain, pads = [], [], ""
    heard = any(s["audio"] for s in srcs)
    for i, s in enumerate(srcs):
        argv += ["-i", s["path"]]
        if film:
            w, h = even(srcs[0]["size"])
            chain.append("[%d:V:0]scale=%d:%d:force_original_aspect_ratio=decrease,pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=%g,format=yuv420p[v%d]" % (i, w, h, w, h, srcs[0]["fps"] or 25, i))
            pads += "[v%d]" % i
        if heard:
            chain.append(("[%d:a:0]" % i if s["audio"] else "anullsrc=r=44100:cl=stereo:d=%.3f," % s["seconds"]) + "aresample=44100,aformat=channel_layouts=stereo[a%d]" % i)
            pads += "[a%d]" % i
    chain.append(pads + "concat=n=%d:v=%d:a=%d" % (len(srcs), film, heard) + ("[v]" if film else "") + ("[a]" if heard else ""))
    argv += ["-filter_complex", ";".join(chain)] + (["-map", "[v]"] + film_codec(kind) if film else []) + (["-map", "[a]"] + sound_codec(kind) if heard else [])
    got = made(path, [argv], {"seconds": sum(s["seconds"] for s in srcs), "audio": heard, "video": film})
    return {"joined": got, "parts": [[s["path"], s["seconds"]] for s in srcs]}


MARKS = {"cut": "-part", "drop": "-shorter", "convert": "", "sound": "", "mute": "-silent", "resize": "-small", "speed": "-slow" if ASK.get("factor", 1) < 1 else "-fast", "turn": "-turned", "still": "-still",
         "gif": "", "weight": "-small", "loud": "-quieter" if ASK.get("db", 0) < 0 else "-louder"}


def work():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise No("ffmpeg, which does this work, is not installed on this PC; say \"install ffmpeg\" and I will")
    files = sources()
    if ASK["op"] == "about":
        return {"about": info(files[0])}
    if ASK["op"] == "join":
        return joined([info(p) for p in files])
    outs = []
    for p in files:
        kind = ASK.get("format") or {"still": "png", "gif": "gif"}.get(ASK["op"]) or ext(p)
        if kind not in __MADE__ + ("png", "gif"):              # a wma or a wmv: written as what plays everywhere
            kind = "mp3" if kind in SOUNDS else "mp4"
        if ASK["op"] == "weight" and ext(p) not in SOUNDS:
            kind = "mp4"
        outs.append(goes_to(p, MARKS[ASK["op"]], kind))
    free(outs)
    done, failed = [], []
    for p, path in zip(files, outs):
        try:
            src = info(p)
            if ASK["op"] == "weight":
                got = lighter(src, path, ext(path))
            else:
                argv, must = plan(src, ext(path))
                before = level(p) if ASK["op"] == "loud" else None
                got = made(path, [argv], must)
                if before is not None:
                    got["db"] = [before, level(path)]
                    if (got["db"][1] - before) * ASK["db"] <= 0:
                        os.remove(path)
                        raise No("%s is as loud as it can be without breaking up" % os.path.basename(p))
            done.append({**got, "from": p, "was": src})
        except No as exc:
            if len(files) == 1:
                raise
            failed.append("%s: %s" % (os.path.basename(p), exc))
    return {"made": done, "failed": failed}


try:
    answer = work()
except No as exc:
    answer = {"why": str(exc)}
except OSError as exc:
    answer = {"why": "%s: %s" % (exc.strerror or "the disk said no", exc.filename or "")}
print("OPENFIST_SOUND " + json.dumps(answer))
'''


def worker_script(ask: Dict[str, Any]) -> str:
    said = repr(json.dumps({**{k: v for k, v in ask.items() if k != "platform"}, "seconds": SECONDS - 60}))
    return WORKER.replace("__SOUNDS__", repr(SOUNDS)).replace("__MADE__", repr(MADE)).replace("__ASK__", said, 1)


# ============================================================================================ what he is told
_out = F._out
_DID = {"cut": "Cut", "drop": "Took that part out of", "convert": "Converted", "sound": "Saved the sound of", "mute": "Took the sound off", "resize": "Resized", "speed": "Changed the speed of", "turn": "Turned",
        "still": "Took a picture from", "gif": "Made a gif from", "weight": "Made a smaller copy of", "loud": "Changed the volume of"}


def _long(seconds: float) -> str:
    s = int(round(seconds))
    if s < 60:
        return f"{seconds:.1f}".rstrip("0").rstrip(".") + " seconds"
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d} minutes"


def _one(m: Dict[str, Any], op: str = "") -> str:
    parts = [] if op == "still" else [_long(m["seconds"])]
    if m.get("video"):
        parts.append(f"{m['size'][0]} x {m['size'][1]} pixels")
    return ", ".join(parts + [F._size(m["bytes"])])


def _say(ask: Dict[str, Any], got: Dict[str, Any]) -> Dict[str, Any]:
    if "about" in got:
        a = got["about"]
        facts = ([f"Video: {a['size'][0]} x {a['size'][1]} pixels, {a['fps']:g} pictures a second, {a['video']}."] if a.get("video") else []) + ([f"Sound: {a['audio']}, {a.get('rate', 0)} Hz."] if a.get("audio") else ["It has no sound."])
        return _out(True, f"{a['path']} is **{_long(a['seconds'])}** long ({F._size(a['bytes'])}).\n" + "\n".join(facts), read=a["path"], seconds=round(a["seconds"], 2))
    if "joined" in got:
        parts = [f"{F._leaf(p)} ({_long(s)})" for p, s in got["parts"]]
        return _out(True, f"Made {got['joined']['path']} ({_one(got['joined'])}) from, in this order:\n\n{F._names(parts)}\n\nThe originals are as they were.", path=got["joined"]["path"], seconds=round(got["joined"]["seconds"], 2))
    made, failed = got.get("made") or [], got.get("failed") or []
    if not made:
        return _out(False, "I couldn't make any of them:\n\n" + F._names(failed), made=0)
    if len(made) == 1 and not failed:
        m = made[0]
        more = f" On average it is {abs(m['db'][1] - m['db'][0]):.0f} dB {'louder' if m['db'][1] > m['db'][0] else 'quieter'}." if m.get("db") else ""
        return _out(True, f"{_DID[ask['op']]} {m['from']}: the new file is {m['path']} ({_one(m, ask['op'])}).{more} The original ({_one(m['was'])}) is as it was.", path=m["path"], seconds=round(m["seconds"], 2))
    text = f"{_DID[ask['op']]} {F._s(len(made))}. The new ones, beside originals that are as they were:\n\n" + F._names([f"{m['path']} ({_one(m, ask['op'])})" for m in made])
    return _out(True, text + (f"\n\nNot done, {F._s(len(failed))}:\n\n{F._names(failed)}" if failed else ""), made=len(made), failed=len(failed))


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    ask = dict(raw_step.get("args") or {})
    for key in ("folder", "to"):                                   # "my Music folder" is a place on his disk
        if ask.get(key) and not F._ext(ask[key]):
            ask[key], why = await D._folder({"folder": ask[key]}, ports)
            if not ask[key]:
                return _out(False, f"I couldn't find that folder: {why}.")
    got = await F._call(ports, "run_script", {"script": worker_script(ask), "language": "python"}, SECONDS + 20)
    m = re.search(r"^OPENFIST_SOUND (\{.*\})\s*$", str(got.get("stdout") or ""), re.M)
    if not m:
        return _out(False, f"I couldn't do that: {str(got.get('stderr') or got.get('why') or got.get('stdout') or 'no answer')[-300:]}")
    said = json.loads(m.group(1))
    return _out(False, f"Nothing was made: {said['why'].rstrip('.')}.") if said.get("why") else _say(ask, said)
