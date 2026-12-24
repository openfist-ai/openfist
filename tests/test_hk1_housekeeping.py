"""10bl HK1 and HK2 (REQUIREMENTS 11gj): OpenFist cleans up after itself.

Done means: scratch older than seven days goes and nothing git tracks, nothing new and nothing a job names ever does; a
model a setting, the code, the plan or last month's calls name is kept; Docker's cache is trimmed to its cap; only
OpenFist's own images that nothing uses go, never by force; no command ever removes a volume; what cannot be read means
nothing is removed; and the night says it in one Updates line. The files part runs against a real git repo in a temp
folder; Docker is a fake that records every command.
"""
from __future__ import annotations

import json
import os
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "scripts" / "selfimprove"))

import housekeeping as H  # noqa: E402
from quiet_spawn import quiet_run  # noqa: E402

NOW = datetime(2027, 1, 20, 12, 0).timestamp()
OLD, NEW = NOW - 8 * H.DAY_S, NOW - 6 * H.DAY_S
FULL = (500 * 10**9, None, None)


def put(path: Path, text: str = "x", at: float = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(str(path), (at, at))
    return path


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path / "openfist"
    root.mkdir()
    put(root / ".gitignore", "/_*\n/evaluation/*\n")
    quiet_run(["git", "init", "-q"], cwd=str(root), check=True, capture_output=True, timeout=60)
    put(root / "_tracked.py")
    quiet_run(["git", "add", "-f", "_tracked.py", ".gitignore"], cwd=str(root), check=True, capture_output=True, timeout=60)
    return root


# --------------------------------------------------------------------------- 1. files
def test_old_scratch_goes_and_everything_else_stays(repo):
    gone = [put(repo / "_q_old.py"), put(repo / "evaluation" / "_old.log"),
            put(repo / H.QUEUE_SCRATCH / "qr-1" / "sub" / "a.txt").parents[1]]
    kept = [put(repo / "_q_new.py", at=NEW), put(repo / "_queue_run.lock"), repo / "_tracked.py", put(repo / "__pycache__" / "a.pyc"),
            put(repo / "_folder" / "his.txt"), put(repo / "notes.txt"), put(repo / "evaluation" / "report.json"),
            put(repo / H.QUEUE_SCRATCH / "qr-2" / "a.txt")]
    put(repo / H.QUEUE_SCRATCH / "qr-2" / "b.txt", at=NEW)       # one new file keeps its run's whole folder
    out = H.clean_files(repo, NOW, [], quiet_run, False)
    assert sorted(out["removed"]) == ["_q_old.py", "evaluation/_old.log", "evaluation/queue-scratch/qr-1"]
    assert not any(p.exists() for p in gone) and all(p.exists() for p in kept) and out["freed"] == 3


def test_a_holding_folder_goes_seven_whole_days_after_the_day_in_its_name(repo):
    put(repo / "_cleanup-20261224" / "root" / "a.txt", at=OLD - 90 * H.DAY_S)     # what was moved in keeps its old date
    on = lambda d: datetime(2026, 12, d, 23, 0).timestamp()  # noqa: E731
    assert H.old_scratch(repo, on(24)) == [] and H.old_scratch(repo, on(31)) == []
    assert [p.name for p, _ in H.old_scratch(repo, datetime(2027, 1, 1, 1, 0).timestamp())] == ["_cleanup-20261224"]


def test_work_git_does_not_ignore_and_what_a_job_names_are_kept(repo):
    put(repo / ".gitignore", "/_q_*\n")
    mine, held = put(repo / "_new_module.py"), put(repo / "_q_running.ps1")
    out = H.clean_files(repo, NOW, [{"label": "run .\\_q_running.ps1"}], quiet_run, False)
    assert mine.exists() and held.exists() and out["removed"] == []


def test_a_folder_holding_a_tracked_file_is_kept(repo):
    f = put(repo / H.QUEUE_SCRATCH / "qr-1" / "a.txt")
    quiet_run(["git", "add", "-f", str(f)], cwd=str(repo), check=True, capture_output=True, timeout=60)
    assert H.clean_files(repo, NOW, [], quiet_run, False)["removed"] == [] and f.exists()


def test_where_git_cannot_say_nothing_goes(tmp_path):
    f = put(tmp_path / "_q_old.py")

    def broken(argv, **kw):
        raise OSError("no git")
    assert H.clean_files(tmp_path, NOW, [], broken, False)["removed"] == [] and f.exists()


@pytest.mark.skipif(os.name != "nt", reason="a junction is Windows' own")
def test_a_junction_is_never_followed(repo, tmp_path):
    outside = put(tmp_path / "his" / "keep.txt")
    run = put(repo / H.QUEUE_SCRATCH / "qr-1" / "a.txt").parent
    for link in (repo / "_cleanup-20261201", run / "link"):
        made = quiet_run(["cmd", "/c", "mklink", "/J", str(link), str(outside.parent)], capture_output=True, timeout=30)
        assert made.returncode == 0
    H.clean_files(repo, NOW, [], quiet_run, False)
    assert outside.exists()


# --------------------------------------------------------------------------- the fake Docker
def image(repo_name, iid, days=30, tag="latest", size="1GB"):
    at = datetime.fromtimestamp(NOW - days * H.DAY_S, timezone.utc).strftime("%Y-%m-%d %H:%M:%S +0000 UTC")
    return {"Repository": repo_name, "Tag": tag, "ID": "sha256:" + iid, "CreatedAt": at, "Size": size}


class Docker:
    def __init__(self):
        self.calls, self.cache, self.broken = [], "324GB", ()
        self.images = [image("openfist-openfist", "run"), image("openfist-qwen", "qwen", size="8GB"), image("openfist-openfist-tls", "tls"),
                       image("openfist-fresh", "fresh", days=2), image("openfist-stopped", "stopped"), image("hisgame-server", "game"),
                       image("other/analytics", "other")]
        self.loose = [image("<none>", "superseded", tag="<none>"), image("<none>", "stillrunning", tag="<none>")]
        self.models = "NAME  ID  SIZE  MODIFIED\n"
        self.called = ["gemma4:26b"]
        self.volumes = [{"Name": "old_models", "Links": "0", "Size": "24.53GB"}, {"Name": "in_use", "Links": "1", "Size": "20GB"},
                        {"Name": "empty", "Links": "0", "Size": "0B"}, {"Name": "openfist_tls_config", "Links": "0", "Size": "1.957kB"}]

    def __call__(self, argv, **kw):
        if argv[0] == "git":
            return quiet_run(argv, **kw)
        self.calls.append(argv)
        line = " ".join(argv)
        if any(b in line for b in self.broken):
            return types.SimpleNamespace(returncode=1, stdout="")
        rows = lambda xs: "\n".join(json.dumps(x) for x in xs)  # noqa: E731
        if line.startswith("docker system df -v"):
            out = json.dumps(self.volumes)
        elif line.startswith("docker system df"):
            out = rows([{"Type": "Images", "Size": "1GB"}, {"Type": "Build Cache", "Size": self.cache}])
        elif line.startswith("docker buildx prune"):
            self.cache, out = "59.5GB", ""
        elif line.startswith("docker ps"):
            out = "c1\nc2\nc3\n"
        elif line.startswith("docker inspect"):
            out = "sha256:run openfist-openfist\nsha256:stopped openfist-stopped\nsha256:stillrunning openfist-openfist-voice\n"
        elif "dangling=true" in line:
            out = rows(self.loose)
        elif line.startswith("docker image ls"):
            out = rows(self.images + self.loose)
        elif line.startswith("docker exec openfist python"):
            out = json.dumps(self.called)
        elif line == "docker exec llm ollama list":
            out = self.models
        else:
            out = ""
        return types.SimpleNamespace(returncode=0, stdout=out)

    def did(self, start):
        return [" ".join(c) for c in self.calls if " ".join(c).startswith(start)]


COMPOSE = ("services:\n  openfist:\n    build: ./x\n  openfist-tls:\n    profiles: [\"tls\"]\n    build: ./tls\n"
           "  search:\n    image: searx/searx:1\nvolumes:\n  tls_config:\n    name: openfist_tls_config\n")


@pytest.fixture()
def docker(repo):
    put(repo / "docker-compose.yml", COMPOSE)
    put(repo / ".env", "OLLAMA_MODEL=gemma4:26b\nOPENFIST_MODEL_FALLBACKS=qwen3:1.7b\n# OPENFIST_X=commented:1b\n")
    put(repo / "openfist-service" / "semantic_index.py", 'DEFAULT_EMBED_MODEL = "nomic-embed-text"\n')
    put(repo / "PLAN.md", "**Next agent starts here.** try handover:3b.\n\n| A | uses planned:7b | \u23ed next |\n| B | used past:7b | \u2705 |\n")
    return Docker()


def go(repo, docker, **kw):
    kw.setdefault("room", lambda: FULL)
    kw.setdefault("now", NOW)
    return H.housekeep(repo, repo / "evaluation" / "self-improve", docker, kw.pop("jobs", []), **kw)


# --------------------------------------------------------------------------- 2. models
def test_only_a_model_nothing_names_or_calls_is_deleted(repo, docker):
    keep = ["gemma4:26b", "qwen3:1.7b", "nomic-embed-text:latest", "handover:3b", "planned:7b", "called:2b"]
    docker.called = ["gemma4:26b", "called:2b"]
    old = keep + ["past:7b", "commented:1b", "gemma4:12b"]
    docker.models += "".join(f"{n}    abc    2.0 GB    2 months ago\n" for n in old) + "brandnew:9b    abc    9 GB    3 days ago\n"
    out = go(repo, docker)
    assert out["models"]["removed"] == ["past:7b", "commented:1b", "gemma4:12b"] and out["models"]["freed"] == 6 * 10**9
    assert docker.did("docker exec llm ollama rm") == [f"docker exec llm ollama rm {n}" for n in out["models"]["removed"]]


@pytest.mark.parametrize("break_it", ["calls", "no calls", "settings", "code", "shared folder"])
def test_no_model_goes_when_its_use_cannot_be_told(repo, docker, break_it):
    docker.models += "past:7b    abc    2.0 GB    2 months ago\n"
    if break_it == "calls":
        docker.broken = ("docker exec openfist",)
    elif break_it == "no calls":
        docker.called = []
    elif break_it == "settings":
        (repo / ".env").unlink()
    elif break_it == "code":
        (repo / "openfist-service" / "semantic_index.py").unlink()
    else:
        put(repo / ".env", "OLLAMA_MODEL=gemma4:26b\nOPENFIST_OLLAMA_MODELS_DIR=/shared\n")
    assert go(repo, docker)["models"]["removed"] == [] and not docker.did("docker exec llm ollama rm")


def test_downloaded_engine_models_follow_the_same_rule(repo, docker):
    store = repo / ".openfist-engines" / "models"
    ages = {"unused-9b": 40, "young-9b": 10, "base-1b": 40}
    for name, days in ages.items():
        put(store / name / "m.gguf", at=NOW - days * H.DAY_S)
    put(repo / "scripts" / "selfimprove" / "train_night.py", 'BASE = "base-1b"\n')
    assert go(repo, docker)["models"]["removed"] == ["unused-9b"]
    assert sorted(p.name for p in store.iterdir()) == ["base-1b", "young-9b"]


# --------------------------------------------------------------------------- 3. Docker
def test_the_cache_is_trimmed_to_its_cap_and_left_alone_under_it_or_when_off(repo, docker):
    out = go(repo, docker, setting=lambda k: "80" if k == H.CACHE_KEY else "")
    assert docker.did("docker buildx prune") == ["docker buildx prune --force --max-used-space 80000000000"]
    assert out["cache"]["freed"] == int(324e9 - 59.5e9)
    docker.calls.clear()
    go(repo, docker)                                   # 59.5 GB now, under the default 60
    docker.cache = "324GB"
    go(repo, docker, setting=lambda k: "0" if k == H.CACHE_KEY else "")
    assert not docker.did("docker buildx prune")
    assert H.cache_cap("") == H.cache_cap("nonsense") == 60 * 10**9 and H.cache_cap("off") is None


def test_only_openfists_own_unused_images_go_and_never_by_force(repo, docker):
    out = go(repo, docker)
    assert sorted(out["images"]["removed"]) == ["openfist-qwen:latest", "sha256:superseded"]
    assert sorted(docker.did("docker image rm")) == ["docker image rm openfist-qwen:latest", "docker image rm sha256:superseded"]


@pytest.mark.parametrize("broken", ["docker ps", "docker inspect", "docker image ls"])
def test_no_image_goes_when_docker_cannot_say_what_is_used(repo, docker, broken):
    docker.broken = (broken,)
    assert go(repo, docker)["images"]["removed"] == [] and not docker.did("docker image rm")


def test_every_real_compose_service_is_kept_whatever_its_profile():
    keep = H.compose_images(REPO, "openfist")
    assert {"openfist-openfist", "openfist-openfist-tls", "openfist-openfist-voice", "openfist-openfist-runner", "openfist-llm"} <= keep
    assert any(k.startswith("searxng/") for k in keep) and "openfist-qwen" not in keep


def test_no_command_can_remove_a_volume_or_prune_the_system(repo, docker):
    go(repo, docker)
    for c in docker.calls:
        assert "volume" not in c and "--volumes" not in c and "--force" not in c[:3] and c[:3] != ["docker", "system", "prune"], c
    src = (REPO / "scripts" / "selfimprove" / "housekeeping.py").read_text(encoding="utf-8")
    assert '"volume"' not in src and '"--volumes"' not in src and '"--all"' not in src


# --------------------------------------------------------------------------- 4. what is said, and when
def test_unused_volumes_are_said_once_and_again_only_when_the_list_changes(repo, docker):
    first = go(repo, docker)["summary"]
    assert "old_models (24.5 GB)" in first and "in_use" not in first and "empty" not in first
    assert "openfist_tls_config" not in first, "a volume a profile of ours names is not a leftover"
    assert "old_models" not in go(repo, docker)["summary"]
    docker.volumes.append({"Name": "another", "Links": "0", "Size": "1GB"})
    assert "another" in go(repo, docker)["summary"]


def test_a_drive_running_low_is_said_with_what_a_compact_gives_back(repo, docker):
    out = go(repo, docker, room=lambda: (18 * 10**9, 443 * 10**9, 150 * 10**9))
    assert "18.0 GB free" in out["summary"] and "give back about 293.0 GB" in out["summary"]
    assert H.drive_line(None, None, None) == "" == H.drive_line(*FULL)


def test_other_work_or_a_game_makes_docker_and_models_wait_not_the_files(repo, docker):
    f = put(repo / "_q_old.py")
    out = go(repo, docker, wait="another job is running on the host: a build")
    assert not f.exists() and docker.calls == [] and out["waits"] and "1 old scratch item" in out["summary"]


def test_an_unreadable_job_list_or_the_switch_off_removes_nothing(repo, docker):
    f = put(repo / "_q_old.py")
    assert go(repo, docker, jobs=None)["state"] == "skipped"
    assert go(repo, docker, setting=lambda k: "false" if k == H.ON_KEY else "")["state"] == "skipped"
    assert f.exists() and docker.calls == []


def test_a_dry_run_says_what_would_go_and_touches_nothing(repo, docker):
    f = put(repo / "_q_old.py")
    docker.models += "past:7b    abc    2.0 GB    2 months ago\n"
    out = go(repo, docker, dry_run=True)
    assert out["summary"].startswith("Would remove") and f.exists()
    assert not docker.did("docker image rm") + docker.did("docker buildx prune") + docker.did("docker exec llm ollama rm")
    assert not (repo / "evaluation" / "self-improve" / H.STATE_FILE).exists()


def test_a_queue_runs_line_waits_for_the_nights(repo, docker):
    put(repo / "_q_old.py")
    assert go(repo, docker, files_only=True)["summary"] and docker.calls == []
    assert go(repo, docker)["summary"].count("1 old scratch item") == 1
    assert "scratch" not in go(repo, docker)["summary"]


def test_one_part_that_breaks_costs_the_others_nothing(repo, docker, monkeypatch):
    f = put(repo / "_q_old.py")
    monkeypatch.setattr(H, "clean_images", lambda *a: 1 / 0)
    out = go(repo, docker)
    assert not f.exists() and "ZeroDivisionError" in out["images"]["error"] and out["cache"]["freed"]


# --------------------------------------------------------------------------- the seams
def test_the_night_cleans_first_and_no_test_ever_cleans_for_real():
    import loop as L
    src = (REPO / "scripts" / "selfimprove" / "loop.py").read_text(encoding="utf-8")
    cycle = src[src.index("def cmd_cycle("):]
    assert cycle.index("sweep_leftovers(log)") < cycle.index("housekeeping_step(log") < cycle.index('run_bench("si-base"')
    assert L.housekeeping_step(lambda m: None)["state"] == "skipped"


def test_the_nights_line_reaches_updates_once_and_an_empty_one_does_not(tmp_path):
    import ledger
    import self_loop as S
    db = tmp_path / "of.db"
    assert S.housekeeping_note(db, {"summary": "Removed 3 old scratch items: 2 MB"})
    for nothing in (None, {}, {"summary": ""}, {"summary": "Would remove x", "dry_run": True}):
        assert not S.housekeeping_note(db, nothing)
    notes = [t["title"] for t in ledger.tray_items(str(db))]
    assert notes == ["I cleaned up after myself: Removed 3 old scratch items: 2 MB"]


@pytest.mark.parametrize("ps", [True, False])
def test_a_queue_run_gets_its_own_folder_and_ends_by_cleaning(ps):
    import queue_runs as Q
    text = Q.script_for(root="r", prompt="p", out="o", argv=["claude"], powershell=ps, scratch=f"{Q.SCRATCH}/qr-1")
    order = [text.index(x) for x in ("evaluation/queue-scratch/qr-1", "QUEUE_STAGE claude", "QUEUE_EXIT", Q.HOUSEKEEP, Q.DONE)]
    assert order == sorted(order) and "OPENFIST_QUEUE_SCRATCH" in text and Q.SCRATCH == H.QUEUE_SCRATCH


def test_the_queues_prompt_puts_no_scratch_in_the_repo_root():
    prompt = (REPO / "scripts" / "queue" / "PROMPT.md").read_text(encoding="utf-8")
    assert "evaluation/queue-scratch/<run id>" in prompt
    assert not any(x in prompt for x in ("_q_", "_msg_", "_push_"))
