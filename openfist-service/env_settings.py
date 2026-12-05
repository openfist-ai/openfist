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

    text = ENV_FILE_PATH.read_text(encoding="utf-8", errors="replace")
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
