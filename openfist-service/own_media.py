"""own_media.py -- 10bg CAP4 N4: everyday work on his pictures and PDFs, done by code and read back.

A picture as another format, smaller, turned, cropped, grey, under a size for a mail, without its place and camera; what
size it is and when it was taken; pictures as one PDF; PDFs put together, taken apart, pages taken out or turned. A whole
folder of pictures at once.

The request is read whole or not at all, like `own_files`: words left over mean the planner's. The work is one script the
host runs beside the files (`WORKER`): Pillow and pypdf, both OpenFist's own packages. It makes new files only, never
writes over one, and opens what it made again before it says so. The original stays as it was.

Nothing here imports openfist_main; host calls go through the ports every delegated step is given."""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import own_docs as D
import own_files as F

WORKFLOW, STEP = "files.media", "__own_media__"
PICS = ("jpg", "jpeg", "png", "webp", "bmp", "gif", "tif", "tiff")
SECONDS = 300          # the longest a script may run on the host

# ============================================================================================ the requests
_NOUN = r"(?:(?:picture|photo|photograph|image|screenshot|pic|scan|logo|pdf|file|document|doc)\s+)"
_P = r"(?:(?:the|my|this)\s+)?" + _NOUN + r"{0,2}(?:(?:called|named|at)\s+)?@(?P<x>\d)"
_MANY = F._ALL + F._KIND + F._IN + F._D.format("a")
_SRC = r"(?:" + _P + "|" + _MANY + ")"
_LIST = (r"(?:the\s+)?(?:(?:pictures?|photos?|images?|scans?|pdfs?|files?|documents?)\s+){0,2}(?P<list>@\d(?:(?:\s*,\s*and\s+|\s*&\s*|\s*,\s*|\s+and\s+|\s+with\s+|\s+then\s+)(?:the\s+)?(?:(?:picture|photo|image|pdf|file)\s+)?@\d)+)")
# where the new file goes: the last place he names, when the words before it say so
_TAIL_RE = re.compile(
    r"\s*,?\s*(?:(?:and|then)\s+)*(?:(?:save|call|name|put|store|write|make)\s+(?:it|that|them|this|the\s+(?:results?|copy|copies|rest|new\s+(?:one|file|picture|pdf)|picture|pdf))\s+(?:(?:as|in|to|into|at|under)\s+)?|save\s+(?:as|in|to|into)\s+"
    r"|(?:as|in|to|into|at|under|called|named)\s+)(?:(?:the|a|an|one|single|new)\s+)*(?:(?:folder|directory|file|pdf|picture|image|photo|copy|document)\s+)*(?:,?\s*(?:called|named|at|as)\s+)?@(?P<to>\d)(?:\s+(?:folder|directory))?$", re.I)
_FMT = r"(?:an?\s+)?(?P<fmt>jpe?g|png|webp|bmp|gif|tiff?)s?(?:\s+(?:files?|pictures?|images?|photos?|format))?"
_CONVERT_RE = re.compile(r"^(?:convert|turn|change|save|export|make)\s+" + _SRC + r"(?:\s+(?:in)?(?:to|as)\s+" + _FMT + ")?$", re.I)
_BY = (r"(?:(?P<w>\d{1,5})\s*(?:x|×|by)\s*(?P<h>\d{1,5})(?:\s*(?:px|pixels?))?|(?P<n>\d{1,5})\s*(?:px|pixels?)?\s*(?:(?P<side>wide|high|tall|in\s+width|in\s+height)|(?:on|at|along)\s+(?:the|its)\s+(?P<long>long(?:est|er)?)\s+(?:side|edge))|"
       r"(?P<n1>\d{1,5})\s*(?:px|pixels?)|(?P<pct>\d{1,3})\s*(?:%|percent)(?:\s+of\s+(?:its|the|their)\s+(?:original\s+)?size)?|(?P<part>half|a\s+quarter|a\s+third|twice|double)(?:\s+(?:as\s+(?:big|large)|(?:of\s+)?(?:its|the|their)\s+(?:original\s+)?size))?)")
_RESIZE_RES = (re.compile(r"^(?:resize|scale|shrink|reduce|enlarge|make|turn|bring|size)\s+" + _SRC + r"\s*,?\s*(?:(?:down|up)\s+)?(?:(?:in)?to\s+|by\s+(?=\d+\s*(?:x|×)))?(?:be\s+)?" + _BY + "$", re.I),
               re.compile(r"^(?:halve|(?P<part>double))\s+the\s+size\s+of\s+" + _SRC + "$", re.I),
               re.compile(r"^(?:make\s+a\s+(?P<part>smaller)\s+(?:version|copy)\s+of|(?:shrink|make\s+smaller))\s+" + _SRC + "$", re.I),
               re.compile(r"^make\s+" + _SRC + r"\s+(?P<part>smaller)$", re.I))
_WEIGHT_RE = re.compile(r"^(?:(?:make|save|create|give\s+me|get)\s+(?:me\s+)?a\s+(?:smaller\s+)?(?:copy|version)\s+of|compress|shrink|reduce|resize|get|make|bring)\s+" + _SRC
                        + r"\s*,?\s*(?:(?:that|which)(?:\s+is|'s)|so\s+(?:that\s+)?(?:it|they|each)(?:\s+(?:is|are|stays?)|'s)|to\s+be|down\s+to|to)?\s*(?:under|below|less\s+than|smaller\s+than|at\s+most|no\s+(?:bigger|larger|more)\s+than|max(?:imum)?|within)?\s*"
                        r"(?P<n>\d{1,5}(?:\.\d+)?)\s*(?P<u>kb|kilobytes?|mb|megabytes?)(?:\s+(?:in\s+size|or\s+(?:less|smaller)|max(?:imum)?))?$", re.I)
_TURN_RE = re.compile(r"^(?:rotate|turn)\s+(?:(?P<page>(?:the\s+)?(?:(?:first|last)\s+page|pages?\s+[\d\s,and&-]+?))\s+(?:of|in)\s+)?" + _SRC + r"\s*,?\s*(?:by\s+)?(?:(?P<deg>\d{1,3})\s*(?:degrees?|°|deg)?)?\s*"
                      r"(?P<way>(?:to\s+the\s+)?(?:right|left)|clockwise|(?:counter|anti)[\s-]?clockwise|upside\s+down|on\s+its\s+head)?$", re.I)
_FLIP_RE = re.compile(r"^(?:flip|mirror)\s+" + _SRC + r"\s*(?P<way>horizontally|vertically|left\s+to\s+right|upside\s+down|top\s+to\s+bottom)?$", re.I)
_CROP_RE = re.compile(r"^(?:crop|cut|trim)\s+" + _SRC + r"\s+(?:down\s+)?(?:in)?to\s+(?:(?:a|be)\s+)?(?:(?P<sq>square)|(?P<w>\d{1,5})\s*(?:x|×|by)\s*(?P<h>\d{1,5})(?:\s*(?:px|pixels?))?|(?P<rw>\d{1,2})\s*:\s*(?P<rh>\d{1,2}))(?:\s+(?:shape|format|ratio|picture|image))?$", re.I)
_GREY_RE = re.compile(r"^(?:make|turn|convert|change|save)\s+" + _SRC + r"\s+(?:in)?(?:to\s+|as\s+)?(?:a\s+)?(?:black[\s-]and[\s-]white|b\s*&\s*w|gr[ae]y(?:[\s-]?scale)?)(?:\s+(?:picture|photo|image|one))?$", re.I)
_CLEAN_RE = re.compile(r"^(?:remove|strip|delete|clear|take)\s+(?:all\s+)?(?:the\s+|its\s+)?(?:gps|location|metadata|meta\s+data|exif|camera|personal|hidden)(?:\s+(?:and|or)\s+(?:gps|location|metadata|exif|camera))?(?:\s+(?:data|details?|info(?:rmation)?|tags?|coordinates))?\s+(?:from|of|out\s+of|in)\s+" + _SRC + "$", re.I)
_ONE_PDF = r"\s*(?:together\s*)?(?:(?:in)?to|in|as)\s+(?:(?:a|one|the|single|new)\s+)*pdf(?:\s+(?:file|document))?"
_JOIN_RE = re.compile(r"^(?:merge|combine|join|put|append|turn|convert|make|save|stitch|bind)\s+(?:together\s+)?(?:" + _LIST + "|" + _SRC + r")(?:\s*(?:together))?(?:\s*,?\s*in\s+(?:that|this)\s+order\s*,?)?(?P<pdf>" + _ONE_PDF + ")?$", re.I)
_MAKE_PDF_RE = re.compile(r"^(?:make|create|build)\s+(?:(?:a|one|single|new)\s+)*pdf(?:\s+(?:file|document))?\s+(?:out\s+of|from|of|with)\s+(?:" + _LIST + "|" + _SRC + ")$", re.I)
_PAGES = (r"(?:(?:just|only)\s+)?(?:the\s+)?(?:(?P<end>first|last)\s+(?:(?P<many>\d{1,3}|two|three|four|five|six|seven|eight|nine|ten)\s+)?pages?|pages?\s+(?P<nums>\d{1,4}(?:\s*(?:,\s*and|,|and|&|-|–|to|through|until)\s*\d{1,4})*)|"
          r"(?P<nth>second|third|fourth|fifth)\s+page)")
_TAKE_RE = re.compile(r"^(?:save|extract|take|get|copy|pull(?:\s+out)?|keep|export|(?:make|create)\s+(?:a\s+)?(?:new\s+)?pdf\s+(?:of|with|from))\s+" + _PAGES + r"\s+(?:of|from|out\s+of|in)\s+" + _P + r"(?:\s+(?:in)?(?:to|as)\s+(?:(?:a|new|separate|its\s+own)\s+)*(?:pdf|file)(?:\s+file)?)?$", re.I)
_DROP_RE = re.compile(r"^(?:remove|delete|drop|cut|take|leave)\s+(?:out\s+)?" + _PAGES + r"\s+(?:(?:out\s+)?(?:of|from)|in)\s+" + _P + "$", re.I)
_SPLIT_RE = re.compile(r"^(?:split|separate|break|divide|burst)\s+(?:up\s+)?" + _P + r"(?:\s+up)?(?:\s+(?:in)?to\s+(?:(?:one|a|an|its|their|own|separate|single|individual|different)\s+)*(?:(?:pdfs?|files?|pages?|documents?)\s*)+(?:(?:per|for\s+(?:each|every)|for\s+every\s+single)\s+page)?"
                       r"|\s+(?:by|per)\s+page|\s*,?\s*one\s+(?:pdf|file)\s+(?:per|for\s+(?:each|every))\s+page)?$", re.I)
_ABOUT_RES = (re.compile(r"^(?:what(?:'s|\s+is|\s+are)?|tell\s+me|give\s+me|show\s+me)\s+(?:the\s+)?(?:(?:pixel|image|picture)\s+)?(?P<size>dimensions?|resolution|size|width|height|width\s+and\s+height|format)\s+(?:in\s+pixels\s+)?(?:of|does|has|is)\s+" + _P + "(?:\\s+(?:have|in))?(?:\\s+in\\s+pixels)?$", re.I),
              re.compile(r"^how\s+(?:big|large|wide|tall|high|many\s+(?:mega)?pixels(?:\s+(?:wide|high|tall))?)\s+(?:is|are|has|does)\s+" + _P + r"(?:\s+have)?(?:\s+in\s+pixels)?$", re.I),
              re.compile(r"^(?:when|where|(?:with|on)?\s*(?:what|which)\s+(?:camera|phone|date|day))\s+(?:was|is|took|made)\s+" + _P + r"(?:\s+(?:taken|made|shot|from)(?:\s+(?:with|on))?)?$", re.I))
# other ways to say the same: each put into the words the works above are read from
_X = r"((?:(?:the|my|this|all|these)\s+)*(?:(?:picture|photo|image|pdf|file)s?\s+)*(?:in\s+)?@\d)"
_SAID_AS = tuple((re.compile(a, re.I), b) for a, b in (
    (r"^(?:i\s+(?:need|want)|give\s+me)\s+" + _X + r"\s+as\s+(?=an?\b)", r"convert \1 to "),
    (r"^(?:change|convert)\s+the\s+(?:file\s+)?(?:format|type)\s+of\s+", "convert "),
    (r"^(?:reduce|shrink|cut)\s+the\s+(?:file\s+)?size\s+of\s+", "reduce "),
    (r"^(reduce|shrink|scale)\b(.*)\s+by\s+(?:half|50\s*(?:%|percent))$", r"\1\2 to half"),
    (r"\s*,?\s+(?:small\s+enough\s+(?:to|for)\s+(?:an?\s+)?(?:send(?:\s+by\s+)?|e-?mail|mail)+(?:ing)?)\s*(?:,|and)?\s*(?=under|below|less|smaller|at\s+most)", " "),
    (r"\s+so\s+(?:that\s+)?(?:it|they|each)(?:\s+(?:is|are)|'s)\s+(?=\d+\s*(?:px|pixels?)?\s*(?:wide|high|tall|x|by)\b)", " to "),
    (r"\s+to\s+(?:a|the)\s+(width|height)\s+of\s+(\d+)(?:\s*(?:px|pixels?))?$", r" to \2 pixels in \1"),
    (r"^(rotate|turn)\s+(.+?)\s+((?:(?:counter|anti)[\s-]?)?clockwise|(?:to\s+the\s+)?(?:left|right))\s+(?:by\s+)?(\d+)\s*(?:degrees?|°)?$", r"\1 \2 \4 degrees \3"),
    (r"^(rotate|turn)\s+(?:all|every|each|all\s+of)\s+(?:of\s+)?(?:the\s+)?pages?\s+(?:of|in)\s+", r"\1 "),
    (r"^(?:make|create|save|give\s+me)\s+a\s+(black[\s-]and[\s-]white|gr[ae]y(?:scale)?)\s+(?:version|copy)\s+of\s+(.+)$", r"make \2 \1"),
    (r"^(?:crop|cut)\s+(?:out\s+)?the\s+(?:middle|cent(?:er|re))\s+(\d+\s*(?:x|×|by)\s*\d+)(?:\s*(?:px|pixels?))?\s+(?:(?:out\s+)?of|from)\s+(.+)$", r"crop \2 to \1"),
    (r"^(?:add|append|attach)\s+" + _X + r"\s+(?:to|at|after)\s+(?:the\s+end\s+of\s+)" + _X, r"join \2 and \1"),
    (r"^(?:give|show|get)\s+me\s+(?=(?:(?:just|only)\s+)?(?:the\s+)?(?:pages?|first|last)\b)", "take "),
    (r"^(merge|combine|join|put)\s+(?:together\s+)?(?:these|those|the|my)\s+(?:\w+\s+)?(pdfs?|files?|pictures?|photos?|images?)\s*:\s*", r"\1 the \2 "),
    (r"^(split.*?)\s*,?\s*(?:page\s+by\s+page|(?:with\s+)?one\s+(?:per|for\s+each)\s+page)$", r"\1 by page"),
    (r"^(split.*?\s+(?:in)?to\s+.*?(?:pages|files|pdfs))\s+by\s+page$", r"\1")))


def _plainly(t: str) -> str:
    for rx, plain in _SAID_AS:
        t = rx.sub(plain, t, count=1)
    return t


_COUNTS = {**F._COUNTS, "second": 2, "third": 3, "fourth": 4, "fifth": 5}


def _is_folder(place: str) -> bool:
    return not F._ext(place)


def _sources(m: "re.Match[str]", places: List[str], exts: Tuple[str, ...]) -> Optional[Dict[str, Any]]:
    """The files he means: named one by one, or the pictures (PDFs) of a folder. None = not files this module works on."""
    g = m.groupdict()
    if g.get("list"):
        paths = [places[int(i)] for i in re.findall(r"@(\d)", g["list"])]
    elif g.get("x") is not None:
        paths = [places[int(g["x"])]]
    else:
        kinds = F._exts(g["kind"]) or exts
        folder = places[int(g["a"])]
        kinds = tuple(k for k in kinds if k in exts)
        return {"folder": folder, "exts": list(kinds)} if kinds and _is_folder(folder) else None
    return {"paths": paths} if all(F._ext(p) in exts for p in paths) else None


def _pages(m: "re.Match[str]") -> Dict[str, Any]:
    if m.group("end"):
        n = (m.group("many") or "1").lower()
        return {m.group("end").lower(): _COUNTS.get(n) or int(n)}
    if m.group("nth"):
        return {"pages": [[_COUNTS[m.group("nth").lower()]] * 2]}
    return {"pages": _ranges(m.group("nums"))}


def _ranges(said: str) -> List[List[int]]:
    """"1, 3 and 5-7" as [[1, 1], [3, 3], [5, 7]]."""
    return [[int(a), int(b or a)] for a, b in re.findall(r"(\d+)(?:\s*(?:-|–|to|through|until)\s*(\d+))?", said, re.I)]


def _work(t: str, places: List[str], to: str) -> Optional[Dict[str, Any]]:
    """The work in *t*, his words without the place the result goes to."""
    kind = F._ext(to)
    everything = PICS + ("pdf",)

    def on(m: Optional["re.Match[str]"], exts: Tuple[str, ...] = PICS) -> Optional[Dict[str, Any]]:
        return _sources(m, places, exts) if m else None
    for rx in _ABOUT_RES:
        m = rx.match(t)
        if m:
            src = on(m)
            return {"op": "about", **src} if src and not to else None
    for rx in (_JOIN_RE, _MAKE_PDF_RE):
        m = rx.match(t)
        src = on(m, everything)
        all_pdf = src and [F._ext(p) for p in src.get("paths") or []] == ["pdf"] * max(2, len(src.get("paths") or []))
        if src and (rx is _MAKE_PDF_RE or m.group("pdf") or kind == "pdf" or all_pdf):
            alone = len(src.get("paths") or []) == 1
            if kind in ("", "pdf") and not (alone and F._ext(src["paths"][0]) == "pdf"):
                return {"op": "join", **src}
    m = _TAKE_RE.match(t)
    if m and on(m, ("pdf",)):
        return {"op": "take", **on(m, ("pdf",)), **_pages(m)}
    m = _DROP_RE.match(t)
    if m and on(m, ("pdf",)):
        return {"op": "drop", **on(m, ("pdf",)), **_pages(m)}
    m = _SPLIT_RE.match(t)
    if m and on(m, ("pdf",)):
        return {"op": "split", **on(m, ("pdf",))} if not to or _is_folder(to) else None
    m = _TURN_RE.match(t)
    if m and (m.group("deg") or m.group("way")):
        way = (m.group("way") or "").lower()
        deg = int(m.group("deg") or (180 if "down" in way or "head" in way else 90))
        deg = (360 - deg) % 360 if "left" in way or "counter" in way or "anti" in way else deg % 360
        src = on(m, everything)
        one_kind = src and len({F._ext(p) == "pdf" for p in src.get("paths") or [""]}) == 1
        if src and one_kind and deg:
            pdf = src.get("exts") == ["pdf"] or F._ext((src.get("paths") or [""])[0]) == "pdf"
            page = re.sub(r"^the\s+", "", (m.group("page") or "").lower())
            if pdf:
                if deg % 90 or "folder" in src:
                    return None
                which = {page.split()[0]: 1} if page.startswith(("first", "last")) else {"pages": _ranges(page)} if page else {}
                return {"op": "turn_pdf", **src, "degrees": deg, **which}
            return None if page else {"op": "turn", **({**src, "exts": [e for e in src["exts"] if e != "pdf"]} if "exts" in src else src), "degrees": deg}
    m = _WEIGHT_RE.match(t)
    if m and on(m):
        return {"op": "weight", **on(m), "bytes": int(float(m.group("n")) * (1 << (20 if m.group("u").lower().startswith("m") else 10)))}
    for rx in _RESIZE_RES:
        m = rx.match(t)
        src = on(m)
        if src:
            g = m.groupdict()
            part = re.sub(r"\s+", " ", (g.get("part") or "half").lower())
            if g.get("w"):
                how: Dict[str, Any] = {"box": [int(g["w"]), int(g["h"])]}
            elif g.get("n") or g.get("n1"):
                side = (g.get("side") or "").lower()
                how = {"height" if side in ("high", "tall") or "height" in side else "longest" if g.get("long") else "width": int(g.get("n") or g["n1"])}
            else:
                how = {"percent": int(g["pct"]) if g.get("pct") else {"a quarter": 25, "a third": 100 / 3, "twice": 200, "double": 200}.get(part, 50)}
            return {"op": "resize", **src, **how} if all(v for v in how.values()) else None
    m = _CROP_RE.match(t)
    if m and on(m):
        shape = [1, 1] if m.group("sq") else [int(m.group("rw") or m.group("w")), int(m.group("rh") or m.group("h"))]
        return {"op": "crop", **on(m), "shape": shape, "exact": bool(m.group("w"))} if all(shape) else None
    m = _FLIP_RE.match(t)
    if m and on(m):
        return {"op": "flip", **on(m), "down": bool(re.search(r"vertical|down|bottom", m.group("way") or "", re.I))}
    m = _GREY_RE.match(t)
    if m and on(m):
        return {"op": "grey", **on(m)}
    m = _CLEAN_RE.match(t)
    if m and on(m):
        return {"op": "clean", **on(m)}
    m = _CONVERT_RE.match(t)
    if m and on(m) and (m.group("fmt") or kind in PICS):
        fmt = (m.group("fmt") or kind).lower()
        src, fmt = on(m), _SAME.get(fmt, fmt)
        if "exts" in src:                                          # those that are that already stay as they are
            src["exts"] = [e for e in src["exts"] if _SAME.get(e, e) != fmt]
        return {"op": "convert", **src, "format": fmt} if src.get("exts", True) else None
    return None


_SAME = {"jpeg": "jpg", "tif": "tiff"}


def parse(goal: Any) -> Optional[Dict[str, Any]]:
    """The whole request as one of the works, or None."""
    if len(str(goal or "")) > 900 or re.search(r"https?://|\bwww\.", str(goal or ""), re.I):
        return None
    t, places = F._masked(str(goal or ""))
    if not places or len(places) > 9:
        return None
    to, core = "", t
    t = _plainly(t)
    m = _TAIL_RE.search(t)
    if m and f"@{m.group('to')}" not in t[:m.start()] and "@" in t[:m.start()]:
        to, core = places[int(m.group("to"))], t[:m.start()].rstrip(" ,")
    ask = _work(_plainly(core), places, to) if to else None
    if ask is None:
        to, ask = "", _work(t, places, "")
    if ask is None:
        return None
    named = {int(i) for i in re.findall(r"@(\d)", t)}
    if len(named) != len(places):
        return None
    if to:
        ends = F._ext(to)
        if ask["op"] in ("join", "take", "drop", "turn_pdf") and ends not in ("", "pdf"):
            return None
        if ask["op"] in ("resize", "crop", "turn", "flip", "grey", "clean", "weight", "convert"):
            if ends and (ends not in PICS or "folder" in ask) or ask["op"] == "convert" and ends and _SAME.get(ends, ends) != ask["format"]:
                return None
        ask["to"] = to
    return ask


def compile_goal(goal: str, host_tools_set: Any, platform: str = "") -> Optional[Dict[str, Any]]:
    ask = parse(goal)
    if ask is None or not {"run_script", "folder_scan"} <= {str(x).lower() for x in host_tools_set or ()}:
        return None
    ask = {**ask, "platform": str(platform or "").lower()}
    # terminal, as own_docs': what could not be done is said, never tried again by typing
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": ask, "steps": [{"tool": STEP, "args": ask}]}


def taken_short(workflow: Any, goal: str, host_tools_set: Any) -> List[str]:
    """The paths, when another route took a request that is read whole here."""
    if not workflow or str(workflow.get("workflow") or "") == WORKFLOW or compile_goal(goal, host_tools_set) is None:
        return []
    return F.local_paths(goal)


# ============================================================================================ the work, on the host
WORKER = r'''# OpenFist: work on pictures and PDFs he named. New files only, each opened again after it is written.
import io, json, os, subprocess, sys, time
ASK = json.loads(__ASK__)
try:
    from PIL import Image, ImageOps
    import pypdf
except ImportError:
    own = os.environ.get("OPENFIST_PYTHON") or ""
    if not os.path.isfile(own) or os.environ.get("OPENFIST_MEDIA_AGAIN"):
        print(json.dumps({"why": "this PC's Python has no Pillow and pypdf"})); sys.exit(0)
    sys.exit(subprocess.call([own, __file__], env=dict(os.environ, OPENFIST_MEDIA_AGAIN="1")))

FORMATS = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP", "bmp": "BMP", "gif": "GIF", "tif": "TIFF", "tiff": "TIFF"}
MOST = 500


class No(Exception):
    pass


def ext(p):
    return os.path.splitext(p)[1].lstrip(".").lower()


def stem(p):
    return os.path.splitext(os.path.basename(p))[0]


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


def natural(name):
    """page2 before page10."""
    parts, digits = [""], False
    for c in name.lower():
        if c.isdigit() != digits:
            parts.append(""); digits = not digits
        parts[-1] += c
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p) for p in parts if p]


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


def put(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(parent):
        if not os.path.isdir(os.path.dirname(parent)):
            raise No("there is no folder " + parent)
        os.mkdir(parent)
    with open(path, "xb") as f:
        f.write(data)


def opened(src):
    img = Image.open(src)
    if getattr(img, "n_frames", 1) > 1 and ext(src) != "tiff" and ext(src) != "tif" and ASK["op"] != "about":
        raise No("%s is a moving picture, and I would keep only its first frame" % os.path.basename(src))
    if getattr(img, "n_frames", 1) > 1 and ASK["op"] not in ("about", "join"):
        raise No("%s holds %d pages; I work on pictures of one" % (os.path.basename(src), img.n_frames))
    return img


def upright(img):
    """The picture as he sees it: a phone stores it lying down with a note that says how to turn it."""
    return ImageOps.exif_transpose(img)


def data_of(img, kind, src_info, keep=True, quality=92):
    fmt, more = FORMATS[kind], {}
    if fmt in ("JPEG", "BMP") and (img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info):
        clear = img.convert("RGBA")
        img = Image.new("RGB", img.size, (255, 255, 255))
        img.paste(clear, mask=clear.getchannel("A"))
    if fmt == "JPEG" and img.mode not in ("RGB", "L", "CMYK"):
        img = img.convert("RGB")
    if fmt == "BMP" and img.mode not in ("RGB", "L", "P", "1"):
        img = img.convert("RGB")
    if fmt == "WEBP" and img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if "A" in img.getbands() or "transparency" in img.info else "RGB")
    if fmt in ("JPEG", "WEBP"):
        more["quality"] = quality
    if fmt == "JPEG":
        more["optimize"] = True
    if keep and fmt in ("JPEG", "PNG", "WEBP", "TIFF"):
        if src_info.get("icc") and img.mode != "L":
            more["icc_profile"] = src_info["icc"]
        if src_info.get("exif") and fmt != "TIFF":
            more["exif"] = src_info["exif"]
    out = io.BytesIO()
    img.save(out, fmt, **more)
    return out.getvalue()


def info_of(img):
    exif = img.getexif()
    if 0x0112 in exif:
        del exif[0x0112]
    return {"icc": img.info.get("icc_profile"), "exif": exif.tobytes() if len(exif) else None}


def scaled(img, w, h):
    if img.mode in ("P", "1"):
        img = img.convert("RGBA" if "transparency" in img.info else "RGB")
    return img.resize((max(1, int(round(w))), max(1, int(round(h)))), Image.LANCZOS)


def picture(src, kind):
    """(the new picture's bytes, its size) for one picture, as *kind*."""
    op = ASK["op"]
    raw = opened(src)
    lying = raw.getexif().get(0x0112, 1) != 1
    img = upright(raw)
    info = info_of(raw)
    w, h = img.size
    if op == "convert":
        return data_of(img, kind, info), img.size
    if op == "resize":
        if "percent" in ASK:
            f = ASK["percent"] / 100.0
            nw, nh = w * f, h * f
        elif "box" in ASK:                      # inside the box, its shape kept
            f = min(ASK["box"][0] / w, ASK["box"][1] / h)
            nw, nh = w * f, h * f
        else:
            side = "width" if "width" in ASK else "height" if "height" in ASK else "longest"
            f = ASK[side] / {"width": w, "height": h, "longest": max(w, h)}[side]
            nw, nh = w * f, h * f
        if nw * nh > 100000000:
            raise No("that would be a picture of %d by %d pixels" % (nw, nh))
        img = scaled(img, nw, nh)
        return data_of(img, kind, info), img.size
    if op == "crop":
        a, b = ASK["shape"]
        if ASK.get("exact"):
            if a > w or b > h:
                raise No("%s is %d by %d pixels, smaller than %d by %d" % (os.path.basename(src), w, h, a, b))
            cw, ch = a, b
        else:
            f = min(w / a, h / b)
            cw, ch = max(1, int(a * f)), max(1, int(b * f))
        x, y = (w - cw) // 2, (h - ch) // 2
        img = img.crop((x, y, x + cw, y + ch))
        return data_of(img, kind, info), img.size
    if op == "turn":
        turns = {90: Image.ROTATE_270, 180: Image.ROTATE_180, 270: Image.ROTATE_90}
        d = ASK["degrees"]
        if d in turns:
            img = img.transpose(turns[d])
        else:
            img = img.convert("RGBA" if kind in ("png", "webp") else "RGB")
            img = img.rotate(-d, expand=True, resample=Image.BICUBIC, fillcolor=(255, 255, 255, 0) if img.mode == "RGBA" else (255, 255, 255))
        return data_of(img, kind, info, quality=95), img.size
    if op == "flip":
        img = img.transpose(Image.FLIP_TOP_BOTTOM if ASK["down"] else Image.FLIP_LEFT_RIGHT)
        return data_of(img, kind, info, quality=95), img.size
    if op == "grey":
        clear = "A" in img.getbands() or "transparency" in img.info
        img = img.convert("RGBA").convert("LA") if clear else img.convert("L")
        return data_of(img, kind, info), img.size
    if op == "clean":
        if raw.format == "JPEG" and not lying:
            for k in ("comment", "xmp", "photoshop"):
                raw.info.pop(k, None)
            out = io.BytesIO()                  # the same picture bit for bit in quality: only the notes go
            raw.save(out, "JPEG", quality="keep", exif=b"", icc_profile=info["icc"])
            return out.getvalue(), img.size
        img.info = {k: v for k, v in img.info.items() if k == "transparency"}
        return data_of(img, kind, {"icc": info["icc"], "exif": None}, quality=95), img.size
    if op == "weight":
        most = ASK["bytes"]
        if ext(src) == kind and os.path.getsize(src) <= most:
            with open(src, "rb") as f:
                return f.read(), raw.size
        f = 1.0
        for _ in range(16):
            now = img if f == 1.0 else scaled(img, w * f, h * f)
            for q in ((88, 80, 70, 60) if FORMATS[kind] in ("JPEG", "WEBP") else (92,)):
                data = data_of(now, kind, info, quality=q)
                if len(data) <= most:
                    return data, now.size
            f *= max(0.5, min(0.9, (most / len(data)) ** 0.5))
            if min(w * f, h * f) < 16:
                break
        raise No("%s cannot be made that small and still be a picture" % os.path.basename(src))


def pictures(srcs):
    kinds = [ASK["format"] if ASK["op"] == "convert" else ext(ASK.get("to") or "") or ext(s) for s in srcs]
    names = [goes_to(s, marked(), k) for s, k in zip(srcs, kinds)]
    free(names)                                 # all the names first: nothing is made when one of them is taken
    made, failed, until = [], [], time.monotonic() + ASK["seconds"]
    for s, kind, path in zip(srcs, kinds, names):
        try:
            if time.monotonic() > until:
                raise No("I ran out of time before it")
            data, size = picture(s, kind)
            put(path, data)
            with Image.open(path) as back:
                back.load()
                if back.size != tuple(size) or back.format != FORMATS[kind]:
                    raise No("%s does not read back as it was made" % path)
                if ASK["op"] == "clean" and len(back.getexif()):
                    raise No("%s still carries notes" % path)
            made.append({"from": s, "path": path, "size": list(size), "bytes": len(data), "was": os.path.getsize(s)})
        except Exception as exc:
            if len(srcs) == 1:
                raise
            failed.append("%s: %s" % (os.path.basename(s), exc))
    return {"made": made, "failed": failed}


def marked():
    """What the new name says was done, when he gave none."""
    op = ASK["op"]
    if op == "resize":
        n = ASK.get("width") or ASK.get("height") or ASK.get("longest")
        return "-%d%%" % round(ASK["percent"]) if "percent" in ASK else "-%dx%d" % tuple(ASK["box"]) if "box" in ASK else "-%d" % n
    if op == "crop":
        a, b = ASK["shape"]
        return "-%dx%d" % (a, b) if ASK.get("exact") else "-square" if a == b else "-%d-%d" % (a, b)
    return {"convert": "", "turn": "-turned", "flip": "-flipped", "grey": "-grey", "clean": "-clean", "weight": "-small"}[op]


def about(srcs):
    s = srcs[0]
    img = opened(s)
    exif = img.getexif()
    more = exif.get_ifd(0x8769)
    said = {"size": list(upright(img).size), "format": img.format, "bytes": os.path.getsize(s), "frames": getattr(img, "n_frames", 1),
            "taken": str(more.get(0x9003) or "").strip("\x00 "), "camera": " ".join(str(exif.get(t) or "").strip("\x00 ") for t in (0x010F, 0x0110)).strip()}
    try:
        gps = exif.get_ifd(0x8825)
        if gps.get(2) and gps.get(4):
            lat, lon = (sum(float(v) / 60 ** i for i, v in enumerate(gps[t])) for t in (2, 4))
            said["place"] = [round(-lat if str(gps.get(1)) == "S" else lat, 5), round(-lon if str(gps.get(3)) == "W" else lon, 5)]
    except Exception:
        pass
    return {"about": said, "path": s}


def reader(src):
    r = pypdf.PdfReader(src)
    if r.is_encrypted and not r.decrypt(""):
        raise No("%s is locked with a password" % os.path.basename(src))
    return r


def words(page):
    try:
        return "".join((page.extract_text() or "").split())
    except Exception:
        return None


def written(writer, path, like):
    """Write the PDF, then open it: as many pages as meant, each with the words of the page it came from."""
    out = io.BytesIO()
    writer.write(out)
    put(path, out.getvalue())
    back = pypdf.PdfReader(path)
    if len(back.pages) != len(like):
        raise No("%s reads back with %d pages, not %d" % (path, len(back.pages), len(like)))
    for i, page in enumerate(like[:60]):
        was = words(page) if page is not None else None
        if was is not None and words(back.pages[i]) != was:
            raise No("page %d of %s does not read back as it was" % (i + 1, path))
    return len(out.getvalue())


def as_pdf(src):
    """A picture as PDF pages of A4's width, lying or standing as the picture does."""
    whole = pypdf.PdfWriter()
    img = opened(src)
    for n in range(getattr(img, "n_frames", 1)):
        img.seek(n)
        one = upright(img)
        if one.mode in ("RGBA", "LA", "PA") or "transparency" in one.info:
            clear = one.convert("RGBA")
            one = Image.new("RGB", one.size, (255, 255, 255))
            one.paste(clear, mask=clear.getchannel("A"))
        elif one.mode != "L":
            one = one.convert("RGB")
        w, h = one.size
        dpi = max(w / 8.27, h / 11.69) if h >= w else max(w / 11.69, h / 8.27)
        out = io.BytesIO()
        one.save(out, "PDF", resolution=max(dpi, 1.0), quality=90)
        whole.append(io.BytesIO(out.getvalue()))
    return whole


def join(srcs):
    folder = os.path.expanduser(ASK.get("folder") or "")
    to = os.path.expanduser(ASK.get("to") or "")
    if not ext(to):
        name = os.path.basename(folder.rstrip("\\/")) if folder else stem(srcs[0]) + ("-joined" if len(srcs) > 1 else "")
        to = os.path.join(to or folder or os.path.dirname(srcs[0]), name + ".pdf")
    if any(os.path.normcase(os.path.abspath(to)) == os.path.normcase(os.path.abspath(s)) for s in srcs):
        raise No("%s is one of the files that go into it; give the new one another name" % to)
    free([to])
    whole, like, parts = pypdf.PdfWriter(), [], []
    for s in srcs:
        if ext(s) == "pdf":
            r = reader(s)
            pages = list(r.pages)
            whole.append(r)
            like += pages
        else:
            pages = list(as_pdf(s).pages)
            for p in pages:
                whole.add_page(p)
            like += [None] * len(pages)
        parts.append([s, len(pages)])
    size = written(whole, to, like)
    return {"pdf": to, "pages": len(like), "parts": parts, "bytes": size}


def chosen(total):
    if "first" in ASK or "last" in ASK:
        n = ASK.get("first") or ASK.get("last")
        if n > total:
            raise No("it has only %d page%s" % (total, "" if total == 1 else "s"))
        return list(range(n)) if "first" in ASK else list(range(total - n, total))
    out = []
    for a, b in ASK["pages"]:
        if not 1 <= a <= b:
            raise No("I cannot read %d to %d as pages" % (a, b))
        if b > total:
            raise No("it has only %d page%s" % (total, "" if total == 1 else "s"))
        out += [i for i in range(a - 1, b) if i not in out]
    return out


def said_pages(which):
    runs = []
    for i in which:
        if runs and runs[-1][1] == i - 1:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return "-".join(str(a + 1) if a == b else "%dto%d" % (a + 1, b + 1) for a, b in runs[:6])


def pages(srcs):
    s, op = srcs[0], ASK["op"]
    r = reader(s)
    total = len(r.pages)
    w = pypdf.PdfWriter()
    if op == "split":
        if total == 1:
            raise No("it has only one page")
        if total > MOST:
            raise No("it has %d pages; I split at most %d" % (total, MOST))
        folder = os.path.expanduser(ASK.get("to") or "") or os.path.join(os.path.dirname(s), stem(s) + " pages")
        names = [os.path.join(folder, "%s-%0*d.pdf" % (stem(s), len(str(total)), i + 1)) for i in range(total)]
        free(names)
        for i, name in enumerate(names):
            one = pypdf.PdfWriter()
            one.add_page(r.pages[i])
            written(one, name, [r.pages[i]])
        return {"split": folder, "names": [os.path.basename(n) for n in names], "path": s}
    which = chosen(total) if op != "turn_pdf" or "pages" in ASK or "first" in ASK or "last" in ASK else list(range(total))
    if op == "drop":
        gone, which = which, [i for i in range(total) if i not in which]
        if not which:
            raise No("those are all of its pages, and nothing would be left")
        mark = "-without-" + said_pages(gone)
    else:
        mark = "-turned" if op == "turn_pdf" else "-pages-" + said_pages(which)
    to = goes_to(s, mark, "pdf")
    free([to])
    like = [r.pages[i] for i in (range(total) if op == "turn_pdf" else which)]
    was = [p.rotation for p in like]
    for p in like:
        w.add_page(p)
    if op == "turn_pdf":
        for i in which:
            w.pages[i].rotate(ASK["degrees"])
        like = [None] * total                   # turned text may read in another order: the angle is what is read back
    size = written(w, to, like)
    if op == "turn_pdf":
        back = [p.rotation for p in pypdf.PdfReader(to).pages]
        if any((b - a) % 360 != (ASK["degrees"] if i in which else 0) for i, (a, b) in enumerate(zip(was, back))):
            raise No("%s does not read back turned" % to)
    return {"pdf": to, "pages": len(like), "which": [i + 1 for i in (gone if op == "drop" else which)], "total": total, "bytes": size, "path": s}


try:
    srcs = sources()
    op = ASK["op"]
    said = about(srcs) if op == "about" else join(srcs) if op == "join" else pages(srcs) if op in ("take", "drop", "split", "turn_pdf") else pictures(srcs)
except No as exc:
    said = {"why": str(exc)}
except Exception as exc:
    said = {"why": "%s: %s" % (type(exc).__name__, str(exc)[:200])}
print("OPENFIST_MEDIA " + json.dumps(said))
'''


def worker_script(ask: Dict[str, Any]) -> str:
    return WORKER.replace("__ASK__", repr(json.dumps({**{k: v for k, v in ask.items() if k != "platform"}, "seconds": SECONDS - 60})), 1)


# ============================================================================================ what he is told
_DID = {"convert": "Converted", "resize": "Resized", "crop": "Cropped", "turn": "Turned", "flip": "Flipped", "grey": "Made black and white", "clean": "Took the place, camera and other notes out of", "weight": "Made a smaller copy of"}
_out = F._out


def _list_pages(which: List[int]) -> str:
    runs: List[List[int]] = []
    for n in which:
        if runs and runs[-1][1] == n - 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    said = [str(a) if a == b else f"{a} to {b}" if b > a + 1 else f"{a} and {b}" for a, b in runs]
    return f"page{'' if len(which) == 1 else 's'} " + ", ".join(said)


def _say(ask: Dict[str, Any], got: Dict[str, Any]) -> Dict[str, Any]:
    if "about" in got:
        a = got["about"]
        w, h = a["size"]
        lines = [f"{got['path']} is **{w} x {h} pixels** (width x height), a {a['format']} of {F._size(a['bytes'])}" + (f" with {a['frames']} frames or pages" if a.get("frames", 1) > 1 else "") + "."]
        taken = re.match(r"(\d{4}):(\d\d):(\d\d) (\d\d:\d\d)", a.get("taken") or "")
        lines.append(f"Taken: {'-'.join(taken.groups()[:3])} {taken.group(4)}." if taken else "It does not say when it was taken.")
        if a.get("camera"):
            lines.append(f"Camera: {a['camera']}.")
        lines.append(f"Place: {a['place'][0]}, {a['place'][1]} (latitude, longitude)." if a.get("place") else "It does not say where.")
        return _out(True, "\n".join(lines), read=got["path"], size=[w, h])
    if "split" in got:
        return _out(True, f"Split {got['path']} into {F._s(len(got['names']))} of one page each in {got['split']}:\n\n{F._names(got['names'])}\n\nThe original is as it was.", path=got["split"], files=len(got["names"]))
    if ask["op"] == "join":
        parts = [f"{F._leaf(p)} ({F._s(n, 'page')})" for p, n in got["parts"]]
        return _out(True, f"Made {got['pdf']} ({F._s(got['pages'], 'page')}, {F._size(got['bytes'])}) from, in this order:\n\n{F._names(parts)}\n\nThe originals are as they were.", path=got["pdf"], pages=got["pages"])
    if "pdf" in got:
        which = _list_pages(got["which"])
        what = {"take": f"with {which} of {got['path']}", "drop": f"from {got['path']} without {which}",
                "turn_pdf": f"from {got['path']} with {'every page' if len(got['which']) == got['total'] else which} turned {ask.get('degrees')} degrees clockwise"}[ask["op"]]
        return _out(True, f"Made {got['pdf']} {what}: {F._s(got['pages'], 'page')}. The original still has its {got['total']}.", path=got["pdf"], pages=got["pages"])
    made, failed = got.get("made") or [], got.get("failed") or []

    def one(m: Dict[str, Any]) -> str:
        return f"{m['size'][0]} x {m['size'][1]} pixels, {F._size(m['bytes'])}"
    if len(made) == 1 and not failed:
        m = made[0]
        return _out(True, f"{_DID[ask['op']]} {m['from']}: the new picture is {m['path']} ({one(m)}; the original is {F._size(m['was'])} and as it was).", path=m["path"], size=m["size"])
    if not made:
        return _out(False, "I couldn't make any of them:\n\n" + F._names(failed), made=0)
    text = f"{_DID[ask['op']]} {F._s(len(made), 'picture')}. The new ones, beside originals that are as they were:\n\n" + F._names([f"{m['path']} ({one(m)})" for m in made])
    return _out(True, text + (f"\n\nNot done, {F._s(len(failed))}:\n\n{F._names(failed)}" if failed else ""), made=len(made), failed=len(failed))


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    ask = dict(raw_step.get("args") or {})
    for key in ("folder", "to"):                                   # "my Downloads folder" is a place on his disk
        if ask.get(key) and _is_folder(ask[key]):
            ask[key], why = await D._folder({"folder": ask[key]}, ports)
            if not ask[key]:
                return _out(False, f"I couldn't find that folder: {why}.")
    got = await F._call(ports, "run_script", {"script": worker_script(ask), "language": "python"}, SECONDS + 20)
    m = re.search(r"^OPENFIST_MEDIA (\{.*\})\s*$", str(got.get("stdout") or ""), re.M)
    if not m:
        return _out(False, f"I couldn't do that: {str(got.get('stderr') or got.get('why') or got.get('stdout') or 'no answer')[-300:]}")
    said = json.loads(m.group(1))
    return _out(False, f"Nothing was made: {said['why'].rstrip('.')}.") if said.get("why") else _say(ask, said)
