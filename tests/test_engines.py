"""PLAN 10bh LU3 (a): the pinned engine and model downloader, offline (no network: a fake opener)."""
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import engines  # noqa: E402


class _Resp(io.BytesIO):
    def __init__(self, data, status=200):
        super().__init__(data)
        self.status = status


def _opener(blobs, calls):
    def open_(url, start):
        calls.append((url, start))
        data = blobs[url]
        return _Resp(data[start:], 206 if start else 200)
    return open_


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def _manifest(files, budget_gb=300):
    return {"budget_gb": budget_gb, "engines": {}, "models": {"m": {
        "repo": "o/r", "revision": "a" * 40,
        "files": [{"path": p, "size": len(b), "sha256": _sha(b)} for p, b in files.items()]}}}


def test_the_shipped_manifest_is_pinned_and_ungated_shaped():
    m = engines.load_manifest()
    assert "llama.cpp" in m["engines"] and m["models"]
    for e in m["engines"].values():
        for f in e["files"]:
            assert f["url"].startswith("https://github.com/") and e["version"] in f["url"]
    for model in m["models"].values():
        assert len(model["revision"]) == 40
        assert sum(f["size"] for f in model["files"]) < m["budget_gb"] * 1e9


def test_a_branch_revision_or_a_missing_hash_is_refused(tmp_path):
    bad = _manifest({"x.gguf": b"abc"})
    bad["models"]["m"]["revision"] = "main"
    p = tmp_path / "e.json"
    p.write_text(json.dumps(bad))
    with pytest.raises(engines.EngineError):
        engines.load_manifest(p)
    bad = _manifest({"x.gguf": b"abc"})
    bad["models"]["m"]["files"][0]["sha256"] = ""
    p.write_text(json.dumps(bad))
    with pytest.raises(engines.EngineError):
        engines.load_manifest(p)


def test_fetch_writes_egress_first_checks_the_hash_and_resumes(tmp_path):
    data = b"gguf" * 1000
    m = _manifest({"Q/x.gguf": data})
    url = engines.model_url(m["models"]["m"], m["models"]["m"]["files"][0])
    target = tmp_path / "models" / "m" / "Q" / "x.gguf"
    target.parent.mkdir(parents=True)
    (target.parent / "x.gguf.part").write_bytes(data[:1500])
    calls = []
    out = engines.fetch(m, "m", tmp_path, _opener({url: data}, calls))
    assert target.read_bytes() == data and calls == [(url, 1500)]
    line = json.loads((tmp_path / "egress.jsonl").read_text().splitlines()[0])
    assert line["host"] == "huggingface.co" and line["credentials"] is False and line["opt_in"] == engines.OPT_IN
    assert out["model"] == "m"
    calls.clear()
    engines.fetch(m, "m", tmp_path, _opener({url: data}, calls))
    assert calls == []  # already there and checked: nothing comes down


def test_a_hash_that_differs_deletes_the_file_and_fails(tmp_path):
    m = _manifest({"x.gguf": b"right"})
    url = engines.model_url(m["models"]["m"], m["models"]["m"]["files"][0])
    with pytest.raises(engines.EngineError):
        engines.fetch(m, "m", tmp_path, _opener({url: b"wrong"}, []))
    assert not list((tmp_path / "models").rglob("*.gguf*"))


def test_a_fetch_past_the_budget_is_refused_before_anything_comes_down(tmp_path):
    m = _manifest({"x.gguf": b"x" * 10}, budget_gb=1e-8)  # 10 bytes allowed
    (tmp_path / "models" / "other").mkdir(parents=True)
    (tmp_path / "models" / "other" / "y.gguf").write_bytes(b"y" * 5)
    calls = []
    with pytest.raises(engines.EngineError, match="budget"):
        engines.fetch(m, "m", tmp_path, _opener({}, calls))
    assert calls == [] and not (tmp_path / "egress.jsonl").exists()


def test_a_path_outside_its_folder_is_refused(tmp_path):
    m = _manifest({"../../escape.gguf": b"x"})
    with pytest.raises(engines.EngineError, match="outside"):
        engines.fetch(m, "m", tmp_path, _opener({}, []))
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({"../evil.dll": b"x"}))
    with pytest.raises(engines.EngineError, match="outside"):
        engines.unpack(archive, tmp_path / "out")


def test_install_unpacks_checks_the_server_and_drops_the_archives(tmp_path):
    a = _zip({"llama-server.exe": b"MZ", "ggml.dll": b"d"})
    b = _zip({"cudart64.dll": b"c"})
    urls = ["https://github.com/x/releases/download/b1/a.zip", "https://github.com/x/releases/download/b1/b.zip"]
    m = {"engines": {"llama.cpp": {"version": "b1", "server": "llama-server.exe", "files": [
        {"url": urls[0], "size": len(a), "sha256": _sha(a)}, {"url": urls[1], "size": len(b), "sha256": _sha(b)}]}},
        "models": {}}
    out = engines.install(m, "llama.cpp", tmp_path, _opener(dict(zip(urls, [a, b])), []))
    home = tmp_path / "llama.cpp-b1"
    assert (home / "llama-server.exe").exists() and (home / "cudart64.dll").exists()
    assert out["version"] == "b1" and not list((tmp_path / "downloads").iterdir())
    assert engines.status(m, tmp_path)["engines"] == {"llama.cpp": True}


def test_the_folder_is_git_ignored():
    ignore = (Path(engines.REPO) / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".openfist-engines/" in ignore


# LU3 (b): measure's guards, offline (no server is started).
import datetime  # noqa: E402


def test_the_night_window_is_refused():
    assert engines.in_night(datetime.time(1, 30)) and engines.in_night(datetime.time(6, 29))
    assert not engines.in_night(datetime.time(6, 30)) and not engines.in_night(datetime.time(12, 0))


def _ready(tmp_path):
    m = _manifest({"x.gguf": b"x"})
    m["models"]["m"]["engine"] = "llama.cpp"
    m["engines"] = {"llama.cpp": {"version": "b1", "server": "llama-server.exe", "files": []}}
    (tmp_path / "llama.cpp-b1").mkdir()
    (tmp_path / "llama.cpp-b1" / "llama-server.exe").write_bytes(b"MZ")
    (tmp_path / "models" / "m").mkdir(parents=True)
    (tmp_path / "models" / "m" / "x.gguf").write_bytes(b"x")
    return m


def test_measure_starts_nothing_in_the_night_while_the_card_is_his_or_he_is_here(tmp_path, monkeypatch):
    m = _ready(tmp_path)
    started = []
    monkeypatch.setattr(engines, "quiet_popen", lambda *a, **k: started.append(a))
    monkeypatch.setattr(engines, "in_night", lambda now=None: True)
    with pytest.raises(engines.EngineError, match="night"):
        engines.measure(m, "m", home=tmp_path)
    monkeypatch.setattr(engines, "in_night", lambda now=None: False)
    monkeypatch.setattr(engines, "card_free", lambda: False)
    with pytest.raises(engines.EngineError, match="card"):
        engines.measure(m, "m", home=tmp_path)
    monkeypatch.setattr(engines, "card_free", lambda: True)
    monkeypatch.setattr(engines, "owner_here", lambda: "the owner is at the PC")
    with pytest.raises(engines.EngineError, match="at the PC"):
        engines.measure(m, "m", home=tmp_path)
    assert started == []


def test_measure_needs_the_model_fetched(tmp_path):
    m = _ready(tmp_path)
    (tmp_path / "models" / "m" / "x.gguf").unlink()
    with pytest.raises(engines.EngineError, match="fetch"):
        engines.measure(m, "m", home=tmp_path)


def test_a_schema_answer_is_checked_against_the_planner_schema():
    assert engines.check_schema_answer('{"tool": "app_launch", "args": {"name": "notepad"}, "why": "open it"}')
    assert not engines.check_schema_answer('{"tool": "invented_tool", "args": {}, "why": ""}')
    assert not engines.check_schema_answer('{"tool": "done", "args": {}}')
    assert not engines.check_schema_answer("not json")


def test_the_prompt_is_about_the_size_asked():
    words = lambda text: len(text.split())  # noqa: E731  (a stand-in tokenizer)
    text = engines.prompt_of(1849, words)
    assert 1700 <= words(text) <= 1900


def test_keep_for_gives_back_the_time_left():
    import datetime as dt
    now = dt.datetime(2026, 12, 20, 18, 0, tzinfo=dt.timezone.utc)
    assert engines.keep_for("2319-04-01T18:31:05.91852488Z", now) == -1        # "Forever"
    assert engines.keep_for("2026-12-20T18:30:00.5Z", now) == 1800
    assert engines.keep_for("2026-12-20T17:00:00Z", now) == 60                 # already past: a minute, not zero
    assert engines.keep_for("", now) == "30m"


def test_card_free_unloads_each_model_and_gives_it_back():
    calls = []

    def ollama(path, body=None, timeout=15.0):
        calls.append((path, body))
        if path == "/api/ps":
            return {"models": [{"name": "gemma4:26b", "expires_at": "2319-04-01T18:31:05Z"}]}
        return {}
    loaded = engines.free_card(lambda m: None, ollama)
    assert loaded == [{"model": "gemma4:26b", "keep": -1}]
    assert calls[1] == ("/api/generate", {"model": "gemma4:26b", "keep_alive": 0})
    assert engines.give_back(loaded, lambda m: None, ollama) == []
    assert calls[2] == ("/api/generate", {"model": "gemma4:26b", "keep_alive": -1})


def test_give_back_names_a_model_it_could_not_load():
    def ollama(path, body=None, timeout=15.0):
        raise OSError("refused")
    assert engines.give_back([{"model": "m", "keep": -1}], lambda m: None, ollama) == ["m"]


def test_measure_frees_nothing_when_it_refuses(tmp_path, monkeypatch):
    freed = []
    monkeypatch.setattr(engines, "free_card", lambda *a, **k: freed.append(1) or [])
    monkeypatch.setattr(engines, "in_night", lambda: True)
    manifest = engines.load_manifest()
    name = next(iter(manifest["models"]))
    monkeypatch.setattr(engines, "status", lambda m, h=None: {"models": {name: True}})
    eng = manifest["models"][name]["engine"]
    server = engines.engine_dir(tmp_path, eng, manifest["engines"][eng]) / manifest["engines"][eng]["server"]
    server.parent.mkdir(parents=True)
    server.write_bytes(b"")
    with pytest.raises(engines.EngineError, match="night"):
        engines.measure(manifest, name, home=tmp_path, card_free_first=True)
    assert freed == []


# LU3 (d1): a fetched model into the service's own Ollama, and the same calls measured through it.

def _split_ready(tmp_path):
    m = _manifest({"a-00001.gguf": b"aa", "a-00002.gguf": b"bb"})
    m["models"]["m"]["engine"] = "llama.cpp"
    m["engines"] = {"llama.cpp": {"version": "b1", "server": "llama-server.exe", "files": []}}
    (tmp_path / "models" / "m").mkdir(parents=True)
    for p in ("a-00001.gguf", "a-00002.gguf"):
        (tmp_path / "models" / "m" / p).write_bytes(p.encode())
    return m


class _Ollama:
    def __init__(self, tags=(), create="success"):
        self.calls, self.tags, self.create = [], list(tags), create

    def __call__(self, path, body=None, timeout=15.0):
        self.calls.append((path, body))
        if path == "/api/tags":
            return {"models": [{"name": t} for t in self.tags]}
        if path == "/api/create":
            return {"status": self.create}
        return {}


def test_a_split_model_is_merged_sent_once_created_and_the_merge_removed(tmp_path):
    m = _split_ready(tmp_path)
    ran, pushed = [], []

    def run(cmd, **kw):
        ran.append(cmd)
        Path(cmd[-1]).write_bytes(b"merged")
        return type("R", (), {"returncode": 0, "stdout": ""})()
    ol = _Ollama()
    out = engines.to_ollama(m, "m", home=tmp_path, log=lambda s: None, ollama=ol, run=run,
                            blob_exists=lambda b, d: False, push_blob=lambda b, p, d: pushed.append((p.name, d)),
                            base="http://127.0.0.1:1", disk_free=lambda: 10**12)
    assert ran[0][1] == "--merge" and ran[0][2].endswith("a-00001.gguf")
    assert pushed == [("m.gguf", _sha(b"merged"))]
    create = [b for p, b in ol.calls if p == "/api/create"][0]
    assert create["model"] == "lu3-m:latest" and create["files"] == {"m.gguf": "sha256:" + _sha(b"merged")}
    assert out["ollama"] == "lu3-m:latest"
    assert not (tmp_path / "ollama-import" / "m.gguf").exists()


def test_a_model_already_in_ollama_is_left_alone_and_a_refused_create_fails(tmp_path):
    m = _split_ready(tmp_path)
    assert engines.to_ollama(m, "m", home=tmp_path, ollama=_Ollama(tags=["lu3-m:latest"]))["already"]

    def run(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"merged")
        return type("R", (), {"returncode": 0, "stdout": ""})()
    with pytest.raises(engines.EngineError, match="did not create"):
        engines.to_ollama(m, "m", home=tmp_path, log=lambda s: None, ollama=_Ollama(create="unknown architecture"),
                          run=run, blob_exists=lambda b, d: True, base="http://127.0.0.1:1",
                          disk_free=lambda: 10**12)
    assert not (tmp_path / "ollama-import" / "m.gguf").exists()


def test_measure_through_ollama_refuses_first_and_unloads_the_candidate_after(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "in_night", lambda: True)
    ol = _Ollama()
    with pytest.raises(engines.EngineError, match="night"):
        engines.measure_ollama("lu3-m:latest", card_free_first=True, home=tmp_path, ollama=ol)
    assert ol.calls == []
    monkeypatch.setattr(engines, "in_night", lambda: False)
    monkeypatch.setattr(engines, "card_free", lambda: True)
    monkeypatch.setattr(engines, "owner_here", lambda: "")
    monkeypatch.setattr(engines, "gpu_used_mib", lambda: 0)

    def ollama(path, body=None, timeout=15.0):
        ol.calls.append((path, body))
        if path == "/api/generate" and body.get("prompt"):
            n = body["options"]["num_predict"]
            return {"prompt_eval_count": 3000 if n > 1 else 300, "prompt_eval_duration": 1e9,
                    "eval_count": n, "eval_duration": 1e9}
        if path == "/api/chat":
            return {"message": {"content": '{"tool": "app_launch", "args": {}, "why": "open it"}'}}
        return {"models": []} if path == "/api/ps" else {}
    rec = engines.measure_ollama("lu3-m:latest", home=tmp_path, log=lambda s: None, ollama=ollama)
    assert rec["calls"]["median"]["prefill_tps"] == 3000.0 and rec["schema"]["valid"]
    assert ol.calls[-1] == ("/api/generate", {"model": "lu3-m:latest", "keep_alive": 0})
    assert list((tmp_path / "measure").glob("measure-ollama-lu3-m_latest-*.json"))


def test_nothing_is_sent_when_the_runtimes_host_drive_cannot_hold_it(tmp_path):
    """2026-12-20: the runtime's disk said 542 GB free inside; its host drive had 17 GB and the upload filled it."""
    m = _split_ready(tmp_path)
    ran = []
    for free in (None, 17 * 10**9):
        with pytest.raises(engines.EngineError, match="nothing sent"):
            engines.to_ollama(m, "m", home=tmp_path, ollama=_Ollama(), run=lambda *a, **k: ran.append(a),
                              disk_free=lambda: free)
    assert ran == []
    m["models"]["m"]["files"][0]["size"] = 35 * 10**9
    with pytest.raises(engines.EngineError, match="margin"):
        engines.check_runtime_room(35 * 10**9, 50 * 10**9)
    engines.check_runtime_room(35 * 10**9, 60 * 10**9)
