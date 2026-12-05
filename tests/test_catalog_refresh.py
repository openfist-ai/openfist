"""11de -- the downloadable-model list stays true to the registry. Alex, 2026-10-02: "looking for gemma4:12b / 26b /
qwen3.6:27b ... it did not return anything... why is this model not in openfist's llm list?" The list was a hand-written
snapshot (2026-09-10) that did not know the gemma4 family at all. Now it is dated and says so, carries the current
families with exact registry sizes, and "refresh the model list" re-reads every entry's size and existence from the
registry the pulls already go to, through the host's logged fetch session, into an overlay beside the memory db.
"""
import asyncio
import io
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import catalog_refresh as CR  # noqa: E402
import model_management as MM  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()
CATALOG = json.loads((REPO / "model-catalog.json").read_text(encoding="utf-8"))

MANIFEST = json.dumps({"schemaVersion": 2, "config": {"size": 242}, "layers": [{"mediaType": "application/vnd.ollama.image.model", "size": 7381383680},
                                                                               {"mediaType": "application/vnd.ollama.image.projector", "size": 175115616}, {"mediaType": "x", "size": 13}]})


# ----------------------------------------------------------------------------- the list itself
def test_the_shipped_list_knows_the_current_families_and_is_dated():
    names = {e["name"] for e in CATALOG["models"]}
    for want in ("gemma4:e4b", "gemma4:12b", "gemma4:26b", "gemma4:31b", "qwen3.5:9b", "qwen3.6:27b", "qwen3-coder:30b", "gpt-oss:20b"):
        assert want in names, want
    assert CATALOG["updated"] >= "2026-10-02"
    # the sizes are the registry's (the sum of a manifest's layers), not round guesses
    by = {e["name"]: e for e in CATALOG["models"]}
    assert by["gemma4:12b"]["size"] == 8021618941 and by["qwen3.6:27b"]["size"] == 17769076933


def test_typing_the_first_letters_of_the_new_families_finds_them():
    entries, errors = MM.load_catalog(REPO / "model-catalog.json")
    assert not errors
    gpu = {"available": True, "mb": 24000, "total_mb": 24576}
    assert [r["name"] for r in MM.search_catalog("gemma4", entries, gpu=gpu, limit=10)][:3] == ["gemma4:e2b", "gemma4:e4b", "gemma4:12b"]
    assert "qwen3.6:27b" in [r["name"] for r in MM.search_catalog("qwen3.6", entries, gpu=gpu, limit=10)]


# ----------------------------------------------------------------------------- the registry's word
def test_a_manifest_is_summed_and_anything_else_is_zero():
    assert CR.size_from_manifest(MANIFEST) == 7381383680 + 175115616 + 13 + 242
    assert CR.size_from_manifest("<html><body><pre>" + MANIFEST + "</pre></body></html>") == 7381383680 + 175115616 + 13 + 242
    assert CR.size_from_manifest("404 page not found") == 0 and CR.size_from_manifest("") == 0 and CR.size_from_manifest('{"errors": []}') == 0
    assert CR.manifest_url("gemma4:12b") == "https://registry.ollama.ai/v2/library/gemma4/manifests/12b"
    assert CR.manifest_url("nomic-embed-text") == "https://registry.ollama.ai/v2/library/nomic-embed-text/manifests/latest"


class _Ports:
    """The host's fetch session, faked: a map of URL -> (nav ok, error, body)."""

    def __init__(self, answers):
        self.answers, self.calls, self.egress, self.db_path = answers, [], [], ""
        self.url = ""

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        if tool == "browser_session_open":
            return {"ok": True, "result": {"ok": True, "session_id": "s1"}}
        if tool == "browser_navigate":
            self.url = args["url"]
            ok, err, _body = self.answers.get(self.url, (False, "browser_navigate failed: no route", ""))
            return {"ok": ok, "result": {"ok": ok, "status_code": 200 if ok else 0, "error": err}}
        if tool == "browser_extract":
            return {"ok": True, "result": {"ok": True, "value": self.answers[self.url][2]}}
        return {"ok": True, "result": {"ok": True}}

    def unwrap(self, raw):
        return raw

    def record_egress(self, **kw):
        self.egress.append(kw)


def test_refresh_reads_each_listed_model_once_logs_each_request_and_writes_the_overlay(tmp_path):
    entries = [{"name": "gemma4:12b", "size": 8000000000}, {"name": "gemma4:13b", "size": 1}, {"name": "qwen3:4b", "size": 2497293931}, {"name": "ghost:1b", "size": 5}]
    ports = _Ports({
        CR.manifest_url("gemma4:12b"): (True, "", MANIFEST),
        CR.manifest_url("gemma4:13b"): (False, "browser_navigate failed: Client error '404 Not Found' for url", ""),
        CR.manifest_url("qwen3:4b"): (True, "", json.dumps({"layers": [{"size": 2497293931}], "config": {"size": 0}})),
        CR.manifest_url("ghost:1b"): (False, "browser_navigate failed: timeout", ""),
    })
    overlay = tmp_path / "model-catalog.refreshed.json"
    rep = asyncio.run(CR.refresh(ports, entries, overlay))
    assert rep["ok"] and rep["checked"] == 3 and rep["unchanged"] == 1
    assert rep["updated"] == [{"name": "gemma4:12b", "was": 8000000000, "now": 7381383680 + 175115616 + 13 + 242}]
    assert rep["unavailable"] == ["gemma4:13b"] and rep["errors"] == ["ghost:1b: browser_navigate failed: timeout"]
    data = json.loads(overlay.read_text())
    assert data["sizes"] == {"gemma4:12b": 7556499551, "qwen3:4b": 2497293931} and data["unavailable"] == ["gemma4:13b"] and data["updated"] >= "2026-10-02"
    # one http-fetch session, one navigate per entry, closed after; every request in the egress log under the opt-in
    tools = [t for t, _ in ports.calls]
    assert tools[0] == "browser_session_open" and tools[-1] == "browser_close" and tools.count("browser_navigate") == 4
    assert all(a.get("browser") == "http-fetch" for t, a in ports.calls if t == "browser_session_open")
    assert len(ports.egress) == 4 and all(e["opt_in"] == "models:catalog" and e["server"] == "registry.ollama.ai" and e["classification"] == "internet" for e in ports.egress)
    assert [e["allowed"] for e in ports.egress] == [True, True, True, False]
    text = CR.summary(rep, 4)
    assert "Checked 3 of 4" in text and "gemma4:12b (8.0 -> 7.6 GB)" in text and "dropped from the suggestions): gemma4:13b" in text and "Could not check: ghost:1b" in text
    # the overlay changes what the list offers, without touching the file
    cache = {}
    loaded, errs = CR.load(_write_catalog(tmp_path, entries), overlay, cache)
    assert [e["name"] for e in loaded] == ["gemma4:12b", "qwen3:4b", "ghost:1b"]
    assert next(e for e in loaded if e["name"] == "gemma4:12b")["size"] == 7556499551 and cache["updated"] == data["updated"]


def _write_catalog(tmp_path, entries):
    rows = [{"name": e["name"], "family": e["name"].split(":")[0], "parameter_size": "4B", "quantization": "Q4_K_M", "size": e["size"], "purpose": "a model, for the test", "tags": ["general"], "roles": ["main"]} for e in entries]
    p = tmp_path / "model-catalog.json"
    p.write_text(json.dumps({"updated": "2026-09-10", "models": rows}), encoding="utf-8")
    return p


def test_no_session_is_a_clear_failure_and_nothing_is_written(tmp_path):
    class _NoSession(_Ports):
        async def execute_tool(self, tool, args, timeout_seconds):
            return {"ok": False, "error": "host unreachable"}
    overlay = tmp_path / "o.json"
    rep = asyncio.run(CR.refresh(_NoSession({}), [{"name": "a:1b", "size": 1}], overlay))
    assert not rep["ok"] and "could not open a fetch session" in rep["errors"][0] and not overlay.exists()
    assert CR.summary(rep, 1).startswith("I couldn't refresh the model list: could not open a fetch session")
    # without an overlay the file's own date is the list's date
    cache = {}
    CR.load(_write_catalog(tmp_path, [{"name": "a:1b", "size": 1}]), overlay, cache)
    assert cache["updated"] == "2026-09-10"


# ----------------------------------------------------------------------------- the phrase, the step, the route
@pytest.mark.parametrize("goal,hit", [
    ("refresh the model list", True), ("Refresh the model catalog.", True), ("update the LLM list", True), ("recheck the downloadable models list from the registry", True),
    ("refresh my feeds", False), ("list my models", False), ("refresh the page", False), ("download gemma4:12b", False),
])
def test_the_phrase(goal, hit):
    assert (CR.parse_request(goal) is not None) is hit


def test_compile_step_and_route(tmp_path, monkeypatch):
    wf = CR.compile_catalog_refresh("refresh the model list", {"browser_session_open", "browser_navigate", "browser_extract"})
    assert wf["workflow"] == "models.catalog_refresh" and wf["steps"] == [{"tool": "__catalog_refresh__", "args": {"action": "refresh"}}]
    assert CR.compile_catalog_refresh("refresh the model list", {"screenshot"})["inputs"]["action"] == "unavailable"
    assert CR.compile_catalog_refresh("brief me", {"browser_navigate"}) is None
    calls = []

    async def run():
        calls.append(1)
        return {"ok": True, "checked": 2, "updated": [], "unavailable": [], "errors": [], "unchanged": 2, "stamp": "2026-10-02"}, 2
    app = FastAPI()
    CR.register_routes(app, run)
    r = TestClient(app).post("/api/models/catalog/refresh")
    assert r.status_code == 200 and r.json()["checked"] == 2 and "Every size was already right" in r.json()["summary"]
    out = asyncio.run(CR.run_step({"tool": "__catalog_refresh__", "args": {"action": "refresh"}}, {}, run_id="r", ports=None))
    assert out["ok"] and out["public"]["checked"] == 2 and "Checked 2 of 2" in out["summary"] and calls == [1, 1]
    out = asyncio.run(CR.run_step({"tool": "__catalog_refresh__", "args": {"action": "unavailable", "tools": ["browser_navigate"]}}, {}, run_id="r", ports=None))
    assert not out["ok"] and "fetch session tools are not available" in out["summary"]


def test_the_service_and_the_box_are_wired():
    assert "import catalog_refresh\n" in MAIN and '"__catalog_refresh__": catalog_refresh.run_step' in MAIN
    assert "catalog_refresh.compile_catalog_refresh(_og, host_tools_set)" in MAIN and "catalog_refresh.register_routes(app, refresh_model_catalog)" in MAIN
    assert "return catalog_refresh.load(MODEL_CATALOG_PATH, catalog_refresh.overlay_path(get_memory_db_path()), _MODEL_CATALOG_CACHE, LOGGER)" in MAIN
    assert '"updated": str(_MODEL_CATALOG_CACHE.get("updated") or "")' in MAIN
    assert "COPY catalog_refresh.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
    # the box: the date, the "any tag downloads" line, the re-check button
    assert "(list dated ' + catalogUpdated + ')" in UI and "press Download to pull \"' + query + '\" as typed" in UI
    assert "Re-check the list against the registry" in UI and "/api/models/catalog/refresh" in UI and "catalogUpdated = String(data.updated || '')" in UI
    import workflow_registry
    assert "models.catalog_refresh" in workflow_registry.HOST_WORKFLOW_REGISTRY
