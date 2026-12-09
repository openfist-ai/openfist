"""The .env settings editor: read the file, write it in place, know which keys are secrets.

Extracted from openfist_main.py on 2026-09-15 (11bl), the third seam. Everything here is about one
file on disk and the rules for touching it; the HTTP endpoints that expose it stay in the service.

Nothing here may import openfist_main; tests/test_module_split.py enforces that.
"""
import os
import re
from pathlib import Path
from typing import Any, Dict, List

from fastapi import HTTPException


# ---------------------------------------------------------------------------
# Settings editor (.env)
#
# The file lives on the host; compose bind-mounts it to ENV_FILE_PATH so this
# service can read and write it. Two rules make the difference between a useful
# editor and a footgun:
#
#   * write IN PLACE. The file is a single-file bind mount, so the usual
#     write-temp-then-rename is not possible: the rename replaces the mount
#     point inside the container and the host file never changes.
#   * a value in the file is not necessarily the value this process is running
#     with. env_file is read once, at container start. So every entry reports
#     whether the file and the live process disagree, and the UI can say
#     "restart to apply" instead of implying the change already took effect.
# ---------------------------------------------------------------------------

ENV_FILE_PATH = Path(os.getenv("OPENFIST_ENV_FILE", "/app/.env"))
ENV_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
ENV_SECRET_HINTS = ("API_KEY", "APIKEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL")
ENV_MASK = "________"
# Changing these from a web form would either lock the user out of the app or
# point it at itself. They are shown, and refused on write.
ENV_PROTECTED_KEYS = {"OPENFIST_HOST", "OPENFIST_PORT", "OPENFIST_ENV_FILE"}
# A rebuild is only needed for code; these are read at import or by compose
# itself, so they need the container recreated rather than merely restarted.
ENV_RECREATE_KEYS = ("OLLAMA_", "OPENFIST_RUNNER_", "OPENFIST_VOICE_", "OPENFIST_IMAGE_PORT")


def env_key_is_secret(key: str) -> bool:
    upper = key.upper()
    return any(hint in upper for hint in ENV_SECRET_HINTS)


def read_env_file() -> List[Dict[str, Any]]:
    """Parse .env into ordered entries, carrying the comment that precedes each key.

    Comments are the only documentation these settings have, so they travel with
    the value into the UI rather than being thrown away.
    """
    entries: List[Dict[str, Any]] = []
    if not ENV_FILE_PATH.is_file():
        return entries
    pending: List[str] = []
    for raw in ENV_FILE_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            pending = []
            continue
        if line.startswith("#"):
            pending.append(line.lstrip("#").strip())
            continue
        if "=" not in line:
            pending = []
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not ENV_KEY_RE.match(key):
            pending = []
            continue
        entries.append({
            "key": key,
            "value": value.strip(),
            "comment": " ".join(pending).strip(),
            "secret": env_key_is_secret(key),
            "protected": key in ENV_PROTECTED_KEYS,
        })
        pending = []
    return entries


def write_env_changes(changes: Dict[str, str]) -> Dict[str, Any]:
    """Apply key=value edits in place, preserving order, comments and untouched lines."""
    if not ENV_FILE_PATH.is_file():
        raise HTTPException(status_code=503, detail=(
            f"No .env is visible to this service at {ENV_FILE_PATH}. The compose file must "
            f"bind-mount it (- ./.env:/app/.env) for settings to be editable here."))

    with open(ENV_FILE_PATH, "r", encoding="utf-8", errors="replace", newline="") as handle:   # 11fr: as on disk, so a CRLF file stays CRLF
        text = handle.read()
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    remaining = dict(changes)
    applied: List[str] = []

    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.partition("=")[0].strip()
        if key in remaining:
            lines[index] = f"{key}={remaining.pop(key)}"
            applied.append(key)

    if remaining:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("# --- added from the settings editor ---")
        for key, value in remaining.items():
            lines.append(f"{key}={value}")
            applied.append(key)

    # In place: this is a single-file bind mount, so a rename would swap the
    # mount point and leave the host file untouched.
    with open(ENV_FILE_PATH, "w", encoding="utf-8", newline="") as handle:
        handle.write(newline.join(lines))

    needs_recreate = any(
        key.startswith(prefix) or key == prefix for key in applied for prefix in ENV_RECREATE_KEYS
    )
    return {"applied": applied, "needs_recreate": needs_recreate}


# ---------------------------------------------------------------------------
# 11fu d (PLAN 10aw, runs 570-574): "print out the full openfist /app/.env"
#
# Asked for his .env, OpenFist shows the WHOLE file, every value exactly as written (the owner, 2026-12-08: "if I ask
# for the .env file, I need the full file, not masked pwds, keys, and tokens... show the whole thing"). Runs 570-574
# looked for /app/.env on Windows (/app is the service's view of the install folder), searched for a file NAMED
# "print out env openfist", and wandered for 30 steps. The file is right here: the service reads its own mount.
#
# It is read and shown without a model pass, so the values never enter a prompt. What would carry them on -- the run
# record, memory, the training transcripts, the chat history the next turn's prompt is built from -- goes through
# scrub_env_display(), which keeps the answer's words and drops the file's lines. The chat itself keeps the file (he
# can scroll back to it). Over the phone channel it is not sent: the keys would pass through a chat service's servers
# (item 3: credentials are never sent); the reply says where to ask instead.
# ---------------------------------------------------------------------------

_ENV_NAME_RE = re.compile(r"(?<![\w.])\.env(?![\w.])|\b(?:dot\s*env|env\s+file)\b", re.IGNORECASE)
_ENV_WRITE_RE = re.compile(
    r"\b(?:add|set|change|edit|update|remove|delete|append|write|modify|replace|backfill|fix|rename|copy|move|create|"
    r"generate|make|put|insert|uncomment|merge|restore|reset|sync|upload|send\s+it\s+to|email|post)\b", re.IGNORECASE)
_ENV_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s>\"']*|(?<![\w:])/(?:[\w.-]+/)+[\w.-]*")
_ENV_OTHER_PLACE_RE = re.compile(
    r"\b(?:in|from|of|for)\s+(?:my|the)\s+([\w-]+)\s+(?:project|repo|repository|folder|directory|app|site|server)\b",
    re.IGNORECASE)
SHOWN_ENV_INFO = "dotenv"
# a cut-off copy (a preview, a truncated turn) has no closing fence: everything after the opening one goes
_SHOWN_BLOCK_RE = re.compile(r"(`{3,})" + SHOWN_ENV_INFO + r"(?:\\r|\r)?(?:\\n|\n).*?(?:(?:\\r|\r)?(?:\\n|\n)\1(?!`)|\Z)", re.DOTALL)
SCRUBBED_ENV_TEXT = "(the .env file's lines were shown in the chat; they are not kept anywhere else)"
ENV_SHOW_MAX_BYTES = 512 * 1024


def asks_for_env_file(goal: str) -> bool:
    """OpenFist's own .env named, to be seen (not changed): "print out the full openfist /app/.env", "what's in my .env",
    "find the .env file from openfist", a pasted `dir /s .env` of the install folder. A path or a project that is not
    OpenFist's is someone else's .env, and is left to the file search."""
    text = str(goal or "")
    if not _ENV_NAME_RE.search(text) or _ENV_WRITE_RE.search(text):
        return False
    for path in _ENV_PATH_RE.findall(text):
        low = "/".join(path.lower().split("\\"))
        if "openfist" not in low and not low.startswith("/app/"):
            return False
    other = [m.group(1) for m in _ENV_OTHER_PLACE_RE.finditer(text) if m.group(1).lower() not in {"openfist", "own", "this"}]
    return not other


def _fence(content: str) -> str:
    longest = max((len(m.group(0)) for m in re.finditer(r"`{3,}", content)), default=0)
    return "`" * max(3, longest + 1)


def show_env_answer(path: Any = None, via_channel: bool = False) -> str:
    """The answer: the whole file, as written, in one block. Read at answer time, never stored in the workflow."""
    if via_channel:
        return ("Your .env holds your keys and passwords, so I don't send it over the phone channel: it would pass through "
                "the chat service's servers. Ask for it in the OpenFist app and I'll show the whole file there, as written.")
    target = Path(path) if path else ENV_FILE_PATH
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        return (f"OpenFist's settings file isn't where the service reads it (`{target}`), so on this install the settings "
                "come from the environment only. The installer writes it next to `docker-compose.yml`.")
    except OSError as exc:
        return f"I couldn't read OpenFist's settings file (`{target}`): {exc.strerror or exc}."
    cut = len(raw) > ENV_SHOW_MAX_BYTES
    # every value as written; only the line endings are the chat's (a Windows file's CR would print as a stray mark)
    content = re.sub(r"\r\n?", "\n", raw[:ENV_SHOW_MAX_BYTES].decode("utf-8", errors="replace")).rstrip("\n")
    lines = content.count("\n") + 1 if content else 0
    fence = _fence(content)
    where = "OpenFist's install folder" + (f" (`{target}` inside the service)" if str(target).startswith("/app/") else f" (`{target}`)")
    return (f"**Your OpenFist settings file** -- the `.env` in {where}, {lines} lines, exactly as written:\n\n"
            f"{fence}{SHOWN_ENV_INFO}\n{content}\n{fence}"
            + (f"\n\nThe file is larger than {ENV_SHOW_MAX_BYTES // 1024} KB; this is its first part." if cut else ""))


def compile_show_env(goal: str, via_channel: bool = False) -> Any:
    """The road: one deterministic step, no model. The file's text is not in the workflow (the run record keeps the
    workflow); the renderer reads it when it writes the answer."""
    if not asks_for_env_file(goal):
        return None
    return {"workflow": "settings.show_env", "evidence": "captured", "terminal": True,
            "inputs": {"path": str(ENV_FILE_PATH), "via_channel": bool(via_channel)},
            "steps": [{"tool": "__set_context__", "args": {"env_file": "shown"}}]}


def scrub_env_display(text: Any) -> Any:
    """The shown file's lines taken out of anything that would carry them past the chat: a prompt, a memory, a run
    record, a training transcript. Works on the answer as written and on its JSON form. Non-text passes through."""
    if not isinstance(text, str) or SHOWN_ENV_INFO not in text:
        return text
    def _one(m: "re.Match[str]") -> str:
        nl = "\n" if "\n" in m.group(0) else "\\n"        # the JSON form stays valid JSON
        return f"{m.group(1)}{SHOWN_ENV_INFO}{nl}{SCRUBBED_ENV_TEXT}{nl}{m.group(1)}"
    return _SHOWN_BLOCK_RE.sub(_one, text)
