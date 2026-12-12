"""The page's own scripts and pictures, served by one route (REQUIREMENTS 11fv.5, PLAN 10ax).

Every `/static/<name>` that index.html or the sign-in page names is a file in openfist-service/static/, and this one
route serves any such file. Before it, each script needed a route of its own in openfist_main.py: 11dh's tasks-ui.js
(2026-10-21) and 11fv's dictation.js (2026-12-08) never got one, so the live page fetched them as 404s -- the Tasks
panel's buttons and the Dictate mic did nothing, while the browser test served the files from disk and stayed green.

Only a plain file name directly in static/ with a known picture or script extension is served. The HTML files there are
templates the service fills in (`/` and `/login`), so they are not served raw. Routes registered earlier for one name
(main-ui.js, debug-ui.js, logo.jpg) still answer for that name; register this after them.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

TYPES = {
    ".js": "application/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def asset(static_dir: Path, name: str) -> Optional[Tuple[bytes, str]]:
    """The bytes and media type of static/<name>, or None when that name is not one this route serves."""
    if not isinstance(name, str) or not _NAME.match(name) or ".." in name:
        return None
    media = TYPES.get(Path(name).suffix.lower())
    if media is None:
        return None
    root = Path(static_dir).resolve()
    try:
        path = (root / name).resolve()
    except (OSError, RuntimeError):
        return None
    if path.parent != root or not path.is_file():
        return None
    try:
        return path.read_bytes(), media
    except OSError:
        return None


def register_routes(app, static_dir: Path, headers: Callable[[], Dict[str, str]]) -> None:
    """GET /static/{name} for every script and picture in static_dir; anything else there is a 404."""
    from fastapi import HTTPException
    from fastapi.responses import Response

    @app.get("/static/{name}")
    async def static_asset(name: str):
        found = asset(static_dir, name)
        if found is None:
            raise HTTPException(status_code=404, detail="Not Found")
        body, media = found
        return Response(content=body, media_type=media, headers=headers())
