"""11fr SI5 (2026-12-09) -- the trainer, downloaded on the owner's word and checked on the card.

The owner, 2026-12-09: "Download the trainer" and "I'd like the trainer download ability and integration to be part of
openfist." So "install the trainer" in OpenFist starts scripts/train/trainer.py as ONE host job; the hosts it downloads
from go in the egress log first; "trainer status" keeps what was installed; the train step reads that record. Nothing
but his words starts it. Every test here is a fake: nothing is downloaded.
"""
import asyncio
import base64
import json
import re
import sqlite3
import sqlite_conn
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.append(str(REPO / "scripts" / "train"))   # after the service: scripts/train/distill.py is the CLI, not the module
import distill as D  # noqa: E402
import trainer as T  # noqa: E402
import trainer_setup as S  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/*.py",)


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("words,what", [
    ("install the trainer", "install"), ("Download the trainer", "install"), ("set up the trainer please", "install"),
    ("get the trainer", "install"), ("reinstall the trainer", "install"), ("trainer status", "status"),
    ("is the trainer installed yet?", "status"), ("how's the trainer download going?", "status"),
    ("what is the trainer status", "status"), ("install the lamp", None), ("train my dog", None),
    ("download the trainer manual for my bike from the web", None), ("trainer", None),
])
def test_his_words(words, what):
    assert S.parse(words) == what
    wf = D.compile_distill(words, set())
    if what:
        assert wf["steps"] == [{"tool": "__distill__", "args": {"trainer": what}}]
    else:
        assert wf is None or "trainer" not in wf["inputs"]


class Ports:
    def __init__(self, db, log_text="", start_ok=True):
        self.db_path, self.calls, self.egress, self.log_text, self.start_ok = db, [], [], log_text, start_ok

    async def execute_tool(self, tool, args, timeout_seconds=60):
        self.calls.append((tool, args))
        if tool == "job_start":
            inner = {"ok": True, "detached": True, "job": "j1", "log": "L1"} if self.start_ok else {"ok": False, "error": "busy"}
            return {"ok": True, "result": inner}
        if tool == "file_fetch":
            return {"ok": True, "result": {"ok": True, "content_base64": base64.b64encode(self.log_text.encode()).decode()}}
        raise AssertionError(tool)

    def record_egress(self, **fields):
        self.egress.append(fields)


DONE = {"state": "installed", "folder": ".venv-trainer", "python": "3.12", "cuda": "12.8", "card": "A Test Card",
        "packages": {"torch": "2.9.1+cu128", "transformers": "4.57.0", "peft": "0.17.0", "trl": "0.24.0", "datasets": "4.1.0",
                     "accelerate": "1.10.0"}, "check": {"ok": True, "loss": 6.2, "seconds": 0.4, "trainable": 4096},
        "size_bytes": 6_100_000_000, "seconds": 900}


def _ledger_rows(db):
    with sqlite_conn.connect(db) as c:
        return [r[0] for r in c.execute("SELECT summary FROM ledger WHERE action='trainer.install' ORDER BY id")]


def test_his_word_starts_one_download_job_and_logs_where_it_comes_from(tmp_path):
    db = str(tmp_path / "m.db")
    ports = Ports(db, log_text="[trainer] PyTorch with CUDA (from download.pytorch.org)\n")
    out = run(D.run_step({"args": {"trainer": "install"}}, {}, run_id="1", ports=ports))
    assert out["ok"] and out["summary"].startswith("Downloading the trainer now") and "egress log" in out["summary"]
    starts = [a for t, a in ports.calls if t == "job_start"]
    assert starts == [{"script": S.COMMAND, "language": "auto", "label": S.LABEL, "holds": [S.HOLD], "on_busy": "refuse"}]
    assert [e["server"] for e in ports.egress] == list(S.HOSTS) and {e["opt_in"] for e in ports.egress} == {"trainer:install"}
    assert S.state(db)["state"] == "installing" and _ledger_rows(db)[0].startswith("started:")
    again = run(D.run_step({"args": {"trainer": "install"}}, {}, run_id="2", ports=ports))
    assert len([1 for t, _ in ports.calls if t == "job_start"]) == 1, "a second ask while it runs starts nothing"
    assert "already downloading" in again["summary"] and "PyTorch with CUDA" in again["summary"]


def test_status_keeps_what_was_installed_and_the_status_answers_say_it(tmp_path):
    db = str(tmp_path / "m.db")
    ports = Ports(db)
    run(S.install(db, ports))
    ports.log_text = "[trainer] checking it on the card\n" + S.RESULT_MARK + json.dumps(DONE) + "\n"
    out = run(D.run_step({"args": {"trainer": "status"}}, {}, run_id="3", ports=ports))
    assert out["public"]["trainer"] == "installed" and "torch 2.9.1+cu128" in out["summary"] and "one LoRA training step" in out["summary"]
    assert ports.egress[-1]["received"] == 6_100_000_000, "what came down, as it landed on disk"
    assert S.state(db)["packages"]["peft"] == "0.17.0" and _ledger_rows(db)[-1].startswith("installed:")
    assert "Trainer: ready in .venv-trainer" in D.render(D.status(db))
    st = run(D.run_step({"args": {}}, {}, run_id="4", ports=ports))
    assert "Trainer: ready" in st["summary"]


def test_a_refused_or_unstarted_install_says_why_and_how_to_try_again(tmp_path):
    db = str(tmp_path / "m.db")
    out = run(D.run_step({"args": {"trainer": "install"}}, {}, run_id="1", ports=Ports(db, start_ok=False)))
    assert not out["ok"] and "could not start" in out["summary"] and S.state(db)["state"] == "not_installed"
    ports = Ports(db)
    run(S.install(db, ports))
    ports.log_text = S.RESULT_MARK + json.dumps({"state": "refused", "why": "training needs an NVIDIA card"}) + "\n"
    out = run(D.run_step({"args": {"trainer": "status"}}, {}, run_id="2", ports=ports))
    assert "was refused: training needs an NVIDIA card" in out["summary"] and 'Say "install the trainer"' in out["summary"]
    assert "Trainer: not installed. Say \"install the trainer\"" in S.line({})


def test_nothing_but_his_words_starts_the_download():
    """No schedule, night, task or other module reaches the install: only distill.run_step, on his parsed words."""
    callers = []
    for path in (REPO / "openfist-service").glob("*.py"):
        if path.name == "trainer_setup.py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"trainer_setup\.(install|run_step)\(", text):
            callers.append(path.name)
    assert callers == ["distill.py"], callers
    src = (REPO / "openfist-service" / "distill.py").read_text(encoding="utf-8")
    assert src.count("trainer_setup.run_step(") == 1
    main = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    sched = main.split("SCHEDULED_ACTIONS = {", 1)[1].split("}", 1)[0]
    assert "trainer" not in sched


# --------------------------------------------------------------------------- the host side, with a fake runner
class Runner:
    def __init__(self, root, fail_step="", cuda_ok=True):
        self.root, self.cmds, self.fail_step, self.cuda_ok = root, [], fail_step, cuda_ok

    def __call__(self, cmd, **kw):
        self.cmds.append((list(cmd), kw.get("env")))
        out, rc = "", 0
        if "venv" in cmd:
            py = T.env_python(self.root)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("", encoding="utf-8")
        if self.fail_step and self.fail_step in cmd:
            rc = 1
        if "-c" in cmd:
            out = json.dumps({"packages": DONE["packages"], "cuda": "12.8", "cuda_ok": self.cuda_ok, "gpu": "A Test Card",
                              "lora_step": {"ok": True, "loss": 6.2, "seconds": 0.4, "trainable": 4096}})
        return types.SimpleNamespace(returncode=rc, stdout=out, stderr="boom" if rc else "")


CARD = {"name": "A Test Card", "driver": "616.92", "driver_major": 616, "memory_mb": "24576"}


def test_the_install_order_keeps_everything_in_its_own_folder(tmp_path, monkeypatch):
    root = tmp_path / ".venv-trainer"
    monkeypatch.setattr(T, "find_uv", lambda: "uv")
    r = Runner(root)
    rec = T.install(root, run=r, card=CARD, free_gb=500)
    assert rec["state"] == "installed" and rec["packages"]["torch"].endswith("+cu128") and rec["card"] == "A Test Card"
    cmds = [c for c, _ in r.cmds]
    assert cmds[0][:4] == ["uv", "venv", "--python", T.PYTHON] and cmds[0][4] == str(root / "env")
    assert cmds[1][-3:] == ["--index-url", T.TORCH_INDEX, "torch"], "torch from PyTorch's CUDA index"
    assert cmds[2][-len(T.LIBRARIES):] == list(T.LIBRARIES) and "--index-url" not in cmds[2], "the libraries from the package index"
    assert cmds[3][1] == "-c" and cmds[4] == ["uv", "cache", "clean"]
    env = r.cmds[1][1]
    assert env["UV_PYTHON_INSTALL_DIR"] == str(root / "python") and env["UV_CACHE_DIR"] == str(root / "cache")
    assert env["UV_PYTHON_PREFERENCE"] == "only-managed", "the trainer's own Python, never the host's"
    assert T.ready(root)["packages"]["peft"] == "0.17.0"
    again = Runner(root)
    T.install(root, run=again, card=CARD, free_gb=500)
    assert "venv" not in again.cmds[0][0], "a second install repairs in place: no new environment"


@pytest.mark.parametrize("card,free,why", [
    (None, 500, "needs an NVIDIA card"), (dict(CARD, driver="531.2", driver_major=531), 500, "570 or newer"),
    (CARD, 5, "it needs 20"),
])
def test_it_refuses_before_downloading_anything(tmp_path, monkeypatch, card, free, why):
    root = tmp_path / ".venv-trainer"
    monkeypatch.setattr(T, "gpu", lambda run=None: None)
    monkeypatch.setattr(T, "find_uv", lambda: "uv")
    r = Runner(root)
    rec = T.install(root, run=r, card=card, free_gb=free) if card else T.install(root, run=r, free_gb=free)
    assert rec["state"] == "refused" and why in rec["why"] and r.cmds == []


def test_a_failed_step_or_a_failed_card_check_leaves_no_record(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "find_uv", lambda: "uv")
    root = tmp_path / "a"
    rec = T.install(root, run=Runner(root, fail_step="torch"), card=CARD, free_gb=500)
    assert rec["state"] == "failed" and rec["why"].startswith("PyTorch with CUDA: boom") and T.ready(root) is None
    root = tmp_path / "b"
    rec = T.install(root, run=Runner(root, cuda_ok=False), card=CARD, free_gb=500)
    assert rec["state"] == "failed" and "does not see the card" in rec["why"] and T.ready(root) is None


def test_no_uv_means_uv_goes_into_the_trainers_folder_not_the_hosts_python(tmp_path, monkeypatch):
    root = tmp_path / ".venv-trainer"
    found = iter([None, "uv"])
    monkeypatch.setattr(T, "find_uv", lambda: next(found))
    r = Runner(root)
    assert T.install(root, run=r, card=CARD, free_gb=500)["state"] == "installed"
    first = r.cmds[0][0]
    assert first[1:4] == ["-m", "pip", "install"] and first[-3:] == ["--target", str(root / "tools"), "uv"]


def test_the_trainer_folder_is_git_ignored_and_the_train_step_reads_its_record(tmp_path, capsys):
    assert ".venv-trainer/" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert T.ROOT == REPO / ".venv-trainer"
    assert T.ready(tmp_path) is None
    assert T.status(tmp_path)["state"] == "not_installed"
    assert "trainer_setup.py" in (REPO / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
