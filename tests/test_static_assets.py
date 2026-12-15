"""11fv.5 (PLAN 10ax): every script and picture the page names is served by the service.

The live page fetched /static/tasks-ui.js (11dh, 2026-10-21) and /static/dictation.js (11fv, 2026-12-08) as 404s: each
script had needed a route of its own in openfist_main.py and those two never got one, so the Tasks panel's buttons and
the Dictate mic did nothing while the browser test, serving files from disk, stayed green. One route now serves every
script and picture in static/ (`static_assets`), and these tests hold the page to it: a name the page uses that the
service would not serve fails here, whoever adds it.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SERVICE = REPO / "openfist-service"
STATIC = SERVICE / "static"
sys.path.insert(0, str(SERVICE))
import static_assets  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/static/*.html",)

MAIN = (SERVICE / "openfist_main.py").read_text(encoding="utf-8")
EXPLICIT = set(re.findall(r'@app\.get\("/static/([^"{}]+)"', MAIN))
_REF = re.compile(r'(?:src|href)\s*=\s*["\']/static/([^"\'?#]+)')


def _named(text):
    return sorted(set(_REF.findall(text)))


def _pages():
    pages = {p.name: p.read_text(encoding="utf-8") for p in sorted(STATIC.glob("*.html"))}
    pages["openfist_main.py"] = MAIN      # the pages the service writes itself (the loader, the sign-in page)
    return pages


def test_the_pages_name_static_assets_at_all():
    names = _named((STATIC / "index.html").read_text(encoding="utf-8"))
    assert {"main-ui.js", "tasks-ui.js", "dictation.js"} <= set(names), names


@pytest.mark.parametrize("page", sorted(_pages()))
def test_every_static_asset_a_page_names_is_served(page):
    missing = [n for n in _named(_pages()[page]) if n not in EXPLICIT and static_assets.asset(STATIC, n) is None]
    assert not missing, f"{page} names /static/{missing} but the service would answer 404"


def test_the_one_route_is_registered_after_the_routes_that_keep_their_names():
    call = MAIN.index("static_assets.register_routes(app, _STATIC_DIR")
    for name in EXPLICIT:
        assert MAIN.index(f'@app.get("/static/{name}"') < call, f"/static/{name} would be shadowed by the one route"


def test_the_image_copies_the_module_and_the_folder():
    docker = (SERVICE / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY static_assets.py " in docker
    assert re.search(r"^COPY static \S", docker, re.M)


@pytest.mark.parametrize("name", ["../.env", "..%2F.env", "sub/x.js", ".hidden.js", "index.html", "login.html",
                                  "nothing-here.js", "", "x.py", "a" * 200 + ".js"])
def test_only_a_plain_script_or_picture_in_the_folder_is_served(tmp_path, name):
    static = tmp_path / "static"
    (static / "sub").mkdir(parents=True)
    (static / "index.html").write_text("<html>__UI_VERSION__</html>", encoding="utf-8")
    (static / "login.html").write_text("<html></html>", encoding="utf-8")
    (static / ".hidden.js").write_text("x", encoding="utf-8")
    (static / "x.py").write_text("x", encoding="utf-8")
    (static / "sub" / "x.js").write_text("x", encoding="utf-8")
    (tmp_path / ".env").write_text("NOT_A_SECRET=1", encoding="utf-8")     # beside the folder, as the real .env is
    assert static_assets.asset(static, name) is None


def test_the_route_serves_a_script_with_its_type_and_refuses_the_rest(tmp_path):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    (tmp_path / "dictation.js").write_text("window.ok = 1;", encoding="utf-8")
    (tmp_path / "pic.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "index.html").write_text("<html>__UI_VERSION__</html>", encoding="utf-8")
    app = fastapi.FastAPI()
    static_assets.register_routes(app, tmp_path, lambda: {"Cache-Control": "no-store"})
    client = TestClient(app)
    r = client.get("/static/dictation.js?v=1")
    assert r.status_code == 200 and r.text == "window.ok = 1;"
    assert r.headers["content-type"].startswith("application/javascript") and r.headers["cache-control"] == "no-store"
    assert client.get("/static/pic.svg").headers["content-type"].startswith("image/svg+xml")
    for path in ("/static/index.html", "/static/missing.js", "/static/..%2Findex.html", "/static/../index.html"):
        assert client.get(path).status_code == 404, path
