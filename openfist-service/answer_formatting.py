"""Turning a model's answer into something you can copy and run.

Extracted from openfist_main.py on 2026-09-13. This is pure text processing: it takes a string
and returns a string, and it knows nothing about the service, the agent loop, the host tools or
the database. That is exactly why it went first -- at 24,108 lines openfist_main.py is the first
thing a stranger opens and the first reason they close it, and the only safe way to shrink it is
one self-contained seam at a time with the whole suite green after each.

The rules in here were each paid for by a live run:

  11ax.1  an answer whose point is a script should leave a runnable file behind
  11ay    single-$ inline math is a liability in a file full of PowerShell variables
  11ay.1  the Copy button belongs on the script, not on the explanation
  11bb    a fence EXISTING is not the same as the script being in it
  11bc    a here-string is atomic, and a regex cannot tell an opening fence from a closing one

Nothing here may import openfist_main; tests/test_module_split.py enforces that.
"""
import hashlib
import re
from typing import Any, Dict, List, Optional, Tuple


_FENCED_SCRIPT_RE = re.compile(
    r"```(?P<lang>powershell|pwsh|ps1|bash|sh|zsh|shell|python|py|cmd|bat|batch)?\s*\n(?P<body>.+?)```",
    re.IGNORECASE | re.DOTALL,
)
_SCRIPT_LANG_EXTENSIONS = {
    "powershell": ("powershell", ".ps1"), "pwsh": ("powershell", ".ps1"), "ps1": ("powershell", ".ps1"),
    "bash": ("bash", ".sh"), "sh": ("bash", ".sh"), "zsh": ("bash", ".sh"), "shell": ("bash", ".sh"),
    "python": ("python", ".py"), "py": ("python", ".py"),
    "cmd": ("cmd", ".cmd"), "bat": ("cmd", ".cmd"), "batch": ("cmd", ".cmd"),
}


def extract_runnable_script(answer: str) -> Optional[Dict[str, str]]:
    """The first fenced, runnable block in a researched answer.

    An answer that is only prose and links is not an answer to "how do I do this" -- the whole
    point is the thing you can run. Blocks with no language tag are ignored: an untagged fence is
    usually sample output or a registry path, and guessing how to execute it is how you run the
    wrong thing.
    """
    for match in _FENCED_SCRIPT_RE.finditer(str(answer or "")):
        lang = (match.group("lang") or "").strip().lower()
        if lang not in _SCRIPT_LANG_EXTENSIONS:
            continue
        body = str(match.group("body") or "").strip()
        if len(body) < 20:
            continue
        language, extension = _SCRIPT_LANG_EXTENSIONS[lang]
        return {"language": language, "extension": extension, "script": body}
    return None


# The bare cmdlet prefixes that used to live here -- Get-, Set-, Add- and the rest -- were
# removed on 2026-09-13. This rule is case-INSENSITIVE, for `if`/`else`/`foreach`, and under
# that flag `Set-` matched "Set-up is quick" and `Add-` matched "add-on", so an ordinary English
# sentence read as PowerShell. _POWERSHELL_INLINE_RE below recognises cmdlets properly instead:
# Verb-Noun, both halves capitalised, case-sensitively, anywhere in the line including the start.
_POWERSHELL_LINE_RE = re.compile(
    r"^\s*(?:\$\w+\s*=|if\s*\(|else|elseif|foreach|function\s|\}|\{|\[\w+[.\]]"
    r"|@['\"]|['\"]@|param\s*\()",
    re.IGNORECASE,
)
# 11bb: the anchored rule above only sees PowerShell that STARTS a line with an assignment or a
# cmdlet, and real scripts are full of lines that do neither. The two that cost a repair on
# 2026-09-13 were `$processes | ForEach-Object {` -- a variable piped, no `=` and the cmdlet not at
# the start -- and `$_.MainWindowHandle`, a property access. Both read as prose, so the orphaned
# half of a split script scored zero code votes and was left outside the fence.
#
# Deliberately NOT re.IGNORECASE, unlike the anchored rule: unanchored and case-insensitive, `Set-`
# would match "set-up" and `Add-` would match "add-on" in the middle of an English sentence. A
# PowerShell cmdlet is Verb-Noun with both halves capitalised, and that is what is required here.
_POWERSHELL_INLINE_RE = re.compile(
    r"(?:\$[\w:]+\s*\|)"                       # $var | ...
    r"|(?:\$_\.[A-Za-z])"                       # $_.Property
    r"|(?:\$\w+\.[A-Za-z]\w*)"                  # $var.Property
    r"|(?:\b(?:Get|Set|New|Remove|Add|Start|Stop|Write|Select|Where|ForEach|Invoke|Import|Export"
    r"|Test|Sort|Measure|Out|Format|Group|Convert|Join|Split|Wait|Enable|Disable|Clear|Copy|Move"
    r"|Rename|Show|Find|Register|Unregister|Push|Pop|Resolve|Update)-[A-Z][A-Za-z]+\b)"
    # 11bc: the C# that a PowerShell script carries inside an Add-Type here-string. These two are
    # unmistakable, and they are what a P/Invoke block is made of.
    r"|(?:\[DllImport\b)"
    r"|(?:\bpublic\s+static\s+extern\b)"
)
_SHELL_LINE_RE = re.compile(
    r"^\s*(?:#!/|sudo\s|apt(?:-get)?\s|yum\s|brew\s|systemctl\s|docker\s|git\s|curl\s|wget\s"
    r"|export\s+\w+=|echo\s|cd\s|ls\s|grep\s|sed\s|awk\s|chmod\s|chown\s|for\s+\w+\s+in\s|fi$|done$)",
)


# 11bc, 2026-09-13. A PowerShell here-string is ATOMIC: everything between @' (or @") and '@ is
# literal text belonging to the script, whatever language it happens to be written in. That is a
# language fact, not a heuristic, and it is the only honest way to handle an Add-Type block --
# the body is C#, and no amount of PowerShell line-matching will ever recognise
# `public static extern IntPtr FindWindow(...)`.
#
# Without this the run broke on the FIRST line of the here-string, so a script whose whole point
# is a P/Invoke definition scored one code vote and rendered as prose. The opener must end the
# line and the closer must start one, which is what PowerShell itself requires.
_HERE_STRING_OPEN_RE = re.compile(r"@[\"']\s*$")
_HERE_STRING_CLOSE_RE = re.compile(r"^\s*[\"']@")


def _here_string_mask(lines: List[str]) -> List[bool]:
    """True for every line inside a here-string, delimiters included."""
    mask = [False] * len(lines)
    inside = False
    for idx, line in enumerate(lines):
        if inside:
            mask[idx] = True
            if _HERE_STRING_CLOSE_RE.match(line):
                inside = False
            continue
        if _HERE_STRING_OPEN_RE.search(line):
            mask[idx] = True
            inside = True
    return mask


def _code_line_language(line: str) -> str:
    """"powershell", "bash", or "" for one line, judged on its own syntax."""
    if _POWERSHELL_LINE_RE.match(line):
        return "powershell"
    if _SHELL_LINE_RE.match(line):
        return "bash"
    if _POWERSHELL_INLINE_RE.search(line):
        return "powershell"
    return ""


def _classify_block(body: str) -> str:
    """Is this block code, and in what language? "" means prose.

    Comment and closing-brace lines count as part of a script but cannot carry it on their own --
    an explanation full of "# note:" lines is still an explanation.
    """
    raw = body.splitlines()
    here = _here_string_mask(raw)                 # 11bc: a here-string is part of the script
    kept = [(ln, here[idx]) for idx, ln in enumerate(raw) if ln.strip()]
    lines = [ln for ln, _ in kept]
    if len(lines) < 3:
        return ""
    votes = {"powershell": 0, "bash": 0}
    strong = 0
    for line, in_here_string in kept:
        lang = _code_line_language(line)
        if lang:
            votes[lang] += 1
            strong += 1
        elif in_here_string:
            strong += 1                       # literal text inside the script, not prose
        elif re.match(r"^\s*(?:#|//|\}|\)|\]|'@|@')", line):
            strong += 1                       # goes along with code, does not vote for it
    if votes["powershell"] + votes["bash"] == 0:
        return ""
    if strong / len(lines) < 0.6:
        return ""
    return "powershell" if votes["powershell"] >= votes["bash"] else "bash"


def _longest_code_run(lines: List[str]) -> Tuple[int, int, str]:
    """The longest run of code-looking lines anywhere in the text: (start, end, language).

    Anywhere, not just at the top. The first attempt only scanned from the first non-empty line,
    so one lead-in sentence -- "Here is a script that will do it:" -- made it give up, which is
    exactly what happened on 2026-09-12.
    """
    here = _here_string_mask(lines)               # 11bc: atomic, whatever is written inside it
    best = (0, -1, "")
    i = 0
    while i < len(lines):
        if not _code_line_language(lines[i]) and not here[i]:
            i += 1
            continue
        j = i
        votes = {"powershell": 0, "bash": 0}
        last_code = i
        while j < len(lines):
            line = lines[j]
            lang = _code_line_language(line)
            if lang:
                votes[lang] += 1
                last_code = j
            elif here[j]:
                last_code = j                 # inside a here-string: nothing here ends the run
            elif line.strip() and re.match(r"^\s*(?:#|//|\}|\)|\]|'@|@'|\{)", line):
                last_code = j                 # trails along with the run
            elif not line.strip():
                nxt_idx = next((k for k in range(j + 1, len(lines)) if lines[k].strip()), None)
                if nxt_idx is None:
                    break
                if not _code_line_language(lines[nxt_idx]) and not here[nxt_idx]:
                    break                     # blank line then prose ends the script
            else:
                break
            j += 1
        if (last_code - i) > (best[1] - best[0]) and (votes["powershell"] + votes["bash"]) >= 3:
            best = (i, last_code, "powershell" if votes["powershell"] >= votes["bash"] else "bash")
        i = max(j, i + 1)
    return best


def _fence_line_mask(lines: List[str]) -> List[bool]:
    """True for every line inside a fence, delimiters included."""
    mask = [False] * len(lines)
    inside = False
    for idx, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            mask[idx] = True
            inside = not inside
            continue
        mask[idx] = inside
    return mask


# A line that is neither blank nor code-looking, used to blind _longest_code_run to the lines
# already inside a fence so a run cannot span across a fence boundary.
_NOT_CODE_SENTINEL = "\x00"


def _absorb_code_left_outside_the_fence(text: str) -> str:
    """Pull script lines the model left OUTSIDE a fence back into it.

    11bb, 2026-09-13. 11ay.1 stopped as soon as it found a tagged fence, on the reasoning that a
    fenced script needs no repair. The screenshot that day showed why that is wrong: the model
    opened ```powershell, wrote five lines, CLOSED the fence in the middle of the script, and
    left the rest -- `$processes | ForEach-Object { ... }` -- as loose body text. So the page
    rendered a POWERSHELL block with a Copy button over the first third of the script and the
    remaining two thirds as prose underneath it. Copy that button and you get a fragment.

    A fence existing is not the same as the script being in it. So when a tagged fence is
    followed by a run of code-looking lines that nothing else separates from it, the fence is
    extended over them rather than a second block being opened: one script, one Copy button.
    An orphan run that is NOT adjacent to a fence gets its own fence, which still beats prose.
    """
    for _ in range(3):          # a fence closed twice mid-script leaves two orphans
        lines = text.splitlines()
        mask = _fence_line_mask(lines)
        if not any(mask):
            return text
        outside = [_NOT_CODE_SENTINEL if flagged else line for line, flagged in zip(lines, mask)]
        start, end, lang = _longest_code_run(outside)
        if end < start or not lang:
            return text
        if len("\n".join(lines[start:end + 1]).strip()) < 40:
            return text

        # Did a fence close just above this run, with nothing but blank lines between? Then the
        # model closed it too early and this is the rest of the same script.
        close_idx = -1
        for idx in range(start - 1, -1, -1):
            if mask[idx] and lines[idx].lstrip().startswith("```"):
                close_idx = idx
                break
            if lines[idx].strip():
                break           # real content in between: a separate block, not a split one
        if close_idx >= 0:
            merged = lines[:close_idx] + lines[close_idx + 1:end + 1] + ["```"] + lines[end + 1:]
            text = "\n".join(merged).rstrip() + "\n"
            continue

        body = "\n".join(lines[start:end + 1]).strip("\n")
        head = "\n".join(lines[:start]).rstrip()
        tail = "\n".join(lines[end + 1:]).lstrip("\n")
        parts = [part for part in (head, "```" + lang + "\n" + body + "\n```", tail) if part.strip()]
        text = "\n\n".join(parts).rstrip() + "\n"
        continue                    # there may be another orphan further down
    return text


def _retag_untagged_fences(text: str) -> str:
    """Tag every untagged fence whose body is code; unwrap the ones whose body is prose.

    Walks the lines and pairs openers with closers IN DOCUMENT ORDER. The first version of this
    was a regex -- ```[ \\t]*\\n(?P<body>.*?)``` -- and that is wrong the moment an answer has two
    code blocks: the regex has no idea which ``` are openers and which are closers, so it
    happily matched block one's CLOSING fence as an opener, took the prose between the blocks as
    its body, decided that body was prose, and unwrapped it -- deleting block one's closer and
    the backticks off block two's ```powershell opener, which then rendered as the literal word
    "powershell" above an unfenced script. With one code block it never bit; 11bb made two
    blocks ordinary, and it bit immediately (found by the idempotency check, 2026-09-13).
    """
    lines = text.splitlines()
    out: List[str] = []
    idx = 0
    while idx < len(lines):
        if not lines[idx].lstrip().startswith("```"):
            out.append(lines[idx])
            idx += 1
            continue
        tag = lines[idx].lstrip()[3:].strip()
        close = next((k for k in range(idx + 1, len(lines))
                      if lines[k].lstrip().startswith("```")), None)
        if close is None:                     # an opener with no closer: leave it alone
            out.append(lines[idx])
            idx += 1
            continue
        body = lines[idx + 1:close]
        if tag:
            out.append(lines[idx])
            out.extend(body)
            out.append(lines[close])
        else:
            lang = _classify_block("\n".join(body))
            if lang:
                out.append("```" + lang)
                out.extend(body)
                out.append("```")
            else:
                # Prose that was fenced. Unwrap it: a Copy button on an explanation is worse than
                # none, because it is the button you press when you want the script.
                out.extend(body)
        idx = close + 1
    rebuilt = "\n".join(out)
    return rebuilt + "\n" if text.endswith("\n") and not rebuilt.endswith("\n") else rebuilt


def ensure_answer_script_is_fenced(answer: str) -> str:
    """Guarantee the script in a researched answer sits inside a tagged code fence, and that
    nothing else does.

    2026-09-12, twice. First the model wrote the PowerShell with no fence at all. Then it wrote the
    script bare and fenced the EXPLANATION, so the Copy button sat on three sentences of prose and
    the script -- the only part worth copying -- was loose text. Asking the model more firmly is not
    a guarantee; repairing the output is.

    Three passes, in order:
      1. close an unclosed fence (an odd count makes the renderer pair the wrong ends);
      2. look inside every UNTAGGED fence: tag it if it is code, unwrap it if it is prose;
      3. if there is still no tagged runnable fence, wrap the longest run of code-looking lines
         ANYWHERE in the answer.
    """
    text = str(answer or "")
    if not text.strip():
        return text

    if text.count("```") % 2 == 1:
        text = text.rstrip() + "\n```\n"

    # 2. An untagged fence is the model guessing. Judge its contents instead.
    text = _retag_untagged_fences(text)

    if _FENCED_SCRIPT_RE.search(text):
        # 11bb: a fence exists -- that is not the same as the script being in it.
        return _absorb_code_left_outside_the_fence(text)

    # 3. Wrap the real script, wherever in the answer it ended up.
    lines = text.splitlines()
    start, end, lang = _longest_code_run(lines)
    if end < start or not lang:
        return text
    body = "\n".join(lines[start:end + 1]).strip("\n")
    if len(body.strip()) < 40:
        return text
    head = "\n".join(lines[:start]).rstrip()
    tail = "\n".join(lines[end + 1:]).lstrip("\n")
    parts = [p for p in (head, f"```{lang}\n{body}\n```", tail) if p.strip()]
    return "\n\n".join(parts).rstrip() + "\n"
