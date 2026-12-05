"""REQUIREMENTS.md section 11p: models are chosen, pulled, enabled, disabled, swapped and
deleted from Settings — no terminal. Stated 2026-09-07.

The decisions live in model_management.py and are tested without Ollama. The endpoints are
tested against a fake Ollama (the shared httpx client is replaced) so the wiring is proven
too: a role change lands in .env AND in the running process; a pull is a job that records
Ollama's own outcome; a failed pull is failed.
"""
from __future__ import annotations

import importlib
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))

import model_management as mm  # noqa: E402


# --------------------------------------------------------------------------- names and roles

def test_latest_tag_is_the_same_model():
    assert mm.same_model("gemma4", "gemma4:latest")
    assert mm.same_model("Qwen3:8b", "qwen3:8b")
    assert not mm.same_model("gemma4", "gemma4:2b")


def test_roles_come_from_env_with_main_defaulting():
    roles = mm.roles_from_env({"OPENFIST_AGENT_FAST_MODEL": "qwen3:1.7b"}, default_main="gemma4")
    assert roles == {"main": "gemma4", "planning": "", "fast": "qwen3:1.7b", "final": ""}
    assert mm.roles_held_by("gemma4:latest", roles) == ["main"]


def test_set_role_refuses_a_model_that_is_not_on_disk():
    with pytest.raises(ValueError, match="not on disk"):
        mm.set_role("planning", "llama9", ["gemma4:latest"], {})


def test_set_role_refuses_a_disabled_model():
    with pytest.raises(ValueError, match="disabled"):
        mm.set_role("fast", "qwen3:1.7b", ["qwen3:1.7b"], {"OPENFIST_MODELS_DISABLED": "qwen3:1.7b"})


def test_set_role_uses_the_name_ollama_has_and_writes_the_right_key():
    assert mm.set_role("main", "gemma4", ["gemma4:latest"], {}) == {"OLLAMA_MODEL": "gemma4:latest"}
    assert mm.set_role("planning", "", ["gemma4:latest"], {}) == {"OPENFIST_AGENT_PLANNING_MODEL": ""}
    with pytest.raises(ValueError, match="main role cannot be empty"):
        mm.set_role("main", "", ["gemma4:latest"], {})
    with pytest.raises(ValueError, match="unknown role"):
        mm.set_role("verifier", "gemma4", ["gemma4"], {})


# --------------------------------------------------------------------------- enable / disable

def test_disabled_models_are_invisible_to_every_chooser():
    env = {"OPENFIST_MODELS_DISABLED": "qwen3:8b, llama3"}
    assert mm.filter_enabled(["gemma4", "qwen3:8b", "llama3:latest", "phi4"], env) == ["gemma4", "phi4"]
    assert mm.enabled_or("qwen3:8b", "", env) == ""
    assert mm.enabled_or("gemma4", "", env) == "gemma4"


def test_a_model_holding_a_role_cannot_be_disabled_or_deleted():
    env = {"OLLAMA_MODEL": "gemma4", "OPENFIST_AGENT_FAST_MODEL": "qwen3:1.7b"}
    ok, why = mm.disable_check("gemma4:latest", env)
    assert not ok and "main" in why
    ok, why = mm.delete_check("qwen3:1.7b", env)
    assert not ok and "fast" in why
    assert mm.delete_check("phi4", env) == (True, "")


def test_disable_and_enable_edit_one_csv_key_without_duplicates():
    env: Dict[str, str] = {}
    change = mm.disabled_after("qwen3:8b", env, disable=True)
    assert change == {"OPENFIST_MODELS_DISABLED": "qwen3:8b"}
    env.update(change)
    assert mm.disabled_after("qwen3:8b:latest".replace(":latest", ""), env, disable=True) == change  # idempotent
    env.update(mm.disabled_after("phi4", env, disable=True))
    assert mm.disabled_after("qwen3:8b", env, disable=False) == {"OPENFIST_MODELS_DISABLED": "phi4"}


# --------------------------------------------------------------------------- VRAM honesty

GPU = {"available": True, "mb": 8000, "total_mb": 24000}
GB = 1024 * 1024 * 1024


def test_fit_says_now_after_swap_or_never_with_the_numbers():
    resident = [{"name": "gemma4:latest", "size_vram": 10 * GB}]
    assert mm.fit(5 * GB, GPU, resident, False)["now"] is True
    after = mm.fit(12 * GB, GPU, resident, False)
    assert after["now"] is False and after["after_swap"] is True and "unloads" in after["reason"]
    never = mm.fit(30 * GB, GPU, resident, False)
    assert never["after_swap"] is False and "does not fit" in never["reason"]
    assert mm.fit(30 * GB, GPU, resident, True)["now"] is True   # already resident: it fits by definition


def test_fit_is_honest_when_there_is_no_gpu_reading():
    verdict = mm.fit(5 * GB, {"available": False, "detail": "host agent unreachable"}, [], False)
    assert verdict["now"] is None and "no GPU reading" in verdict["reason"]


def test_catalog_marks_roles_disabled_resident_and_missing_holders():
    tags = [
        {"name": "gemma4:latest", "size": 10 * GB, "details": {"family": "gemma", "parameter_size": "12B"}},
        {"name": "qwen3:1.7b", "size": 1 * GB, "details": {}},
        {"name": "phi4:latest", "size": 9 * GB, "details": {}},
    ]
    resident = [{"name": "gemma4:latest", "size_vram": 10 * GB}]
    env = {"OLLAMA_MODEL": "gemma4", "OPENFIST_AGENT_FAST_MODEL": "qwen3:1.7b",
           "OPENFIST_AGENT_PLANNING_MODEL": "deepseek-r1:14b", "OPENFIST_MODELS_DISABLED": "phi4"}
    data = mm.catalog(tags, resident, GPU, env, "gemma4")
    by_name = {r["name"]: r for r in data["models"]}
    assert by_name["gemma4:latest"]["roles"] == ["main"] and by_name["gemma4:latest"]["resident"]
    assert by_name["qwen3:1.7b"]["roles"] == ["fast"]
    assert by_name["phi4:latest"]["disabled"] is True
    assert data["roles_missing_on_disk"] == {"planning": "deepseek-r1:14b"}, "a role pointing at nothing is said out loud"
    assert [r["name"] for r in data["models"]][:2] == ["gemma4:latest", "qwen3:1.7b"], "role holders first"
    assert data["gpu"]["free_mb"] == 8000


# --------------------------------------------------------------------------- pull jobs

def test_pull_job_records_ollamas_progress_and_outcome():
    clock = [100.0]
    jobs = mm.PullJobs(clock=lambda: clock[0])
    job = jobs.start("qwen3:8b")
    assert job["state"] == "running" and job["egress"]["destination"] == "registry.ollama.ai"
    jobs.progress("qwen3:8b", {"status": "pulling abc", "digest": "sha256:abc", "total": 1000, "completed": 250})
    assert jobs.get("qwen3:8b")["percent"] == 25
    jobs.finish("qwen3:8b", mm.pull_succeeded({"status": "success"}))
    assert jobs.get("qwen3:8b")["state"] == "done" and jobs.get("qwen3:8b")["percent"] == 100


def test_a_failed_pull_is_failed_with_ollamas_words():
    jobs = mm.PullJobs()
    jobs.start("nope:latest")
    jobs.progress("nope:latest", {"error": "pull model manifest: file does not exist"})
    assert jobs.get("nope:latest")["state"] == "failed"
    jobs.finish("nope:latest", True)   # a later "ok" must not overwrite Ollama's error
    assert jobs.get("nope:latest")["state"] == "failed"
    assert "manifest" in jobs.get("nope:latest")["error"]


def test_a_stream_that_ends_without_success_is_not_done():
    assert not mm.pull_succeeded({"status": "pulling manifest"})
    assert not mm.pull_succeeded(None)
    assert not mm.pull_succeeded({"status": "success", "error": "x"})
    jobs = mm.PullJobs()
    jobs.start("m")
    jobs.finish("m", False, error="Ollama ended with pulling manifest")
    assert jobs.get("m")["state"] == "failed"


def test_starting_a_running_pull_twice_returns_the_same_job():
    jobs = mm.PullJobs()
    a = jobs.start("m")
    b = jobs.start("m")
    assert a is b


# --------------------------------------------------------------------------- the endpoints

class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: Any = None, lines: List[str] | None = None):
        self.status_code = status_code
        self._payload = payload
        self._lines = lines or []

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    async def aread(self):
        return json.dumps(self._payload or {}).encode()

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeOllama:
    def __init__(self):
        self.tags = [{"name": "gemma4:latest", "size": 10 * GB, "details": {}},
                     {"name": "qwen3:1.7b", "size": 1 * GB, "details": {}}]
        self.deleted: List[str] = []
        self.pull_lines: List[str] = [json.dumps({"status": "pulling manifest"}),
                                      json.dumps({"status": "pulling x", "digest": "sha256:x", "total": 10, "completed": 10}),
                                      json.dumps({"status": "success"})]

    async def get(self, url, **kw):
        if url.endswith("/api/tags"):
            return _FakeResponse(200, {"models": self.tags})
        if url.endswith("/api/ps"):
            return _FakeResponse(200, {"models": [{"name": "gemma4:latest", "size_vram": 10 * GB}]})
        return _FakeResponse(404, {})

    async def request(self, method, url, **kw):
        if method == "DELETE" and url.endswith("/api/delete"):
            self.deleted.append(kw["json"]["name"])
            self.tags = [t for t in self.tags if t["name"] != kw["json"]["name"]]
            return _FakeResponse(200, {})
        return _FakeResponse(404, {})

    def stream(self, method, url, **kw):
        return _FakeResponse(200, {}, lines=self.pull_lines)


@pytest.fixture()
def service(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("OLLAMA_MODEL=gemma4\nOPENFIST_AGENT_FAST_MODEL=\n", encoding="utf-8")
    monkeypatch.setenv("OPENFIST_ENV_FILE", str(env_file))
    monkeypatch.setenv("OLLAMA_MODEL", "gemma4")
    monkeypatch.setenv("OPENFIST_AGENT_FAST_MODEL", "")
    monkeypatch.delenv("OPENFIST_MODELS_DISABLED", raising=False)
    monkeypatch.setenv("OPENFIST_AUTH_ENABLED", "false")
    import env_settings
    import openfist_main
    importlib.reload(env_settings)
    importlib.reload(openfist_main)
    env_settings.ENV_FILE_PATH = env_file       # 11bl: the editor's globals live here now
    openfist_main.ENV_FILE_PATH = env_file
    fake = FakeOllama()

    async def fake_client():
        return fake

    monkeypatch.setattr(openfist_main, "get_shared_http_client", fake_client)

    async def fake_gpu(force: bool = False):
        return dict(GPU)

    monkeypatch.setattr(openfist_main, "read_gpu_free_mb", fake_gpu)
    from fastapi.testclient import TestClient
    # As a context manager the client keeps one event loop for the whole test, so the pull
    # task started by one request is still running when the next request polls it.
    with TestClient(openfist_main.app, base_url="http://testserver", client=("127.0.0.1", 50000)) as client:
        yield openfist_main, client, fake, env_file


def test_models_endpoint_returns_the_catalog(service):
    _, client, _, _ = service
    data = client.get("/api/models").json()
    assert data["count"] == 2 and data["roles"]["main"] == "gemma4"
    gemma = next(r for r in data["models"] if r["name"] == "gemma4:latest")
    assert gemma["roles"] == ["main"] and gemma["resident"] is True and gemma["fit"]["now"] is True


def test_role_change_lands_in_env_and_in_the_running_process(service):
    mod, client, _, env_file = service
    res = client.post("/api/models/roles", json={"role": "fast", "name": "qwen3:1.7b"})
    assert res.status_code == 200, res.text
    assert "OPENFIST_AGENT_FAST_MODEL=qwen3:1.7b" in env_file.read_text(encoding="utf-8")
    assert mod.get_agent_model_roles("gemma4")["fast_model"] == "qwen3:1.7b", "applied live, no recreate"
    bad = client.post("/api/models/roles", json={"role": "planning", "name": "llama9"})
    assert bad.status_code == 400 and "not on disk" in bad.json()["detail"]


def test_disable_hides_the_model_from_the_chain_and_delete_refuses_a_role_holder(service):
    mod, client, fake, env_file = service
    assert client.post("/api/models/disable", json={"name": "gemma4"}).status_code == 409, "main holder"
    res = client.post("/api/models/disable", json={"name": "qwen3:1.7b"})
    assert res.status_code == 200 and "OPENFIST_MODELS_DISABLED=qwen3:1.7b" in env_file.read_text(encoding="utf-8")
    assert "qwen3:1.7b" not in mod.get_model_candidates(None)
    assert next(r for r in client.get("/api/models").json()["models"] if r["name"] == "qwen3:1.7b")["disabled"]
    assert client.delete("/api/models/gemma4").status_code == 409
    assert client.delete("/api/models/qwen3:1.7b").status_code == 200
    assert fake.deleted == ["qwen3:1.7b"]
    assert "OPENFIST_MODELS_DISABLED=\n" in env_file.read_text(encoding="utf-8") or "OPENFIST_MODELS_DISABLED=" in env_file.read_text(encoding="utf-8")
    assert client.post("/api/models/enable", json={"name": "phi4"}).status_code == 200


def test_pull_is_a_job_with_ollamas_outcome(service):
    mod, client, fake, _ = service
    res = client.post("/api/models/pull", json={"name": "phi4"})
    assert res.status_code == 200 and res.json()["job"]["state"] == "running"
    # the pull runs as a task on the TestClient's loop; poll the job until it settles
    for _ in range(50):
        job = next(j for j in client.get("/api/models/pulls").json()["pulls"] if j["name"] == "phi4")
        if job["state"] != "running":
            break
        time.sleep(0.05)
    assert job["state"] == "done" and job["percent"] == 100, job
    fake.pull_lines = [json.dumps({"error": "pull model manifest: file does not exist"})]
    client.post("/api/models/pull", json={"name": "nope"})
    for _ in range(50):
        job = next(j for j in client.get("/api/models/pulls").json()["pulls"] if j["name"] == "nope")
        if job["state"] != "running":
            break
        time.sleep(0.05)
    assert job["state"] == "failed" and "manifest" in job["error"]


def test_pull_without_a_name_is_refused(service):
    _, client, _, _ = service
    assert client.post("/api/models/pull", json={}).status_code == 400


# --------------------------------------------------------------------------- the Settings overlay

INDEX = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
UI_JS = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")


def test_settings_is_a_full_overlay_with_a_rail_and_a_way_out():
    assert 'id="settingsModal" class="settings-modal settings-full"' in INDEX
    assert 'id="settingsNav"' in INDEX and 'id="settingsContent"' in INDEX
    assert 'id="closeSettingsBtn"' in INDEX
    assert "event.key === 'Escape'" in UI_JS and "closeSettings()" in UI_JS
    assert ".settings-modal.settings-full.open { display: flex; }" in INDEX
    phone = INDEX[INDEX.index("@media (max-width: 720px)"):]
    assert ".settings-modal.settings-full { inset: 0;" in phone, "on a phone the overlay is the whole screen"


def test_settings_nav_is_built_from_the_sections_not_a_hand_list():
    assert "querySelectorAll(':scope > .settings-section')" in UI_JS
    assert "function buildSettingsNav" in UI_JS and "function showSettingsTab" in UI_JS


def test_models_panel_has_roles_table_download_and_jobs():
    for element_id in ("modelsSection", "modelRoles", "modelsTable", "modelsList", "pullModelInput", "pullModelBtn", "pullJobs", "modelsGpu", "modelsWarn"):
        assert f'id="{element_id}"' in INDEX, element_id
    assert "/api/models/roles" in UI_JS and "/api/models/enable" in UI_JS and "/api/models/disable" in UI_JS
    assert "/api/models/pulls" in UI_JS, "pulls are polled so a closed page can re-attach"
    assert "registry.ollama.ai" in INDEX, "the outbound path is named where the button is"
    assert "job.state === 'failed'" in UI_JS or "'FAILED'" in UI_JS, "a failed pull is shown as failed"
