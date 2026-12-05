"""Tests for the .env settings editor.

The editor writes the file the whole stack is configured from, so the tests here
are about the three ways that goes wrong: clobbering a file it should have left
alone, letting the UI imply a saved value is a live value, and handing someone a
way to make the app unreachable from the page they are using.
"""
from __future__ import annotations

import importlib
import io
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))


@pytest.fixture()
def envmod(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Ollama model served by llm container\n"
        "OLLAMA_MODEL=gemma4\n"
        "\n"
        "# Host exposed ports\n"
        "OPENFIST_PORT=8080\n"
        "OPENFIST_HOST_CONTROL_API_KEY=supersecret\n"
        "OPENFIST_IMAGE_STEPS=4\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENFIST_ENV_FILE", str(env_file))
    # 11bl: the editor lives in env_settings.py now, so the constant it reads is owned there.
    # openfist_main still re-exports every name (test_module_split pins that), but a monkeypatch
    # has to land on the module whose globals the function actually resolves.
    import env_settings
    import openfist_main
    importlib.reload(env_settings)
    importlib.reload(openfist_main)
    env_settings.ENV_FILE_PATH = env_file
    openfist_main.ENV_FILE_PATH = env_file
    return openfist_main, env_file


def test_it_reads_keys_with_the_comment_that_documents_them(envmod):
    mod, _ = envmod
    entries = {e["key"]: e for e in mod.read_env_file()}
    assert entries["OLLAMA_MODEL"]["value"] == "gemma4"
    assert "Ollama model" in entries["OLLAMA_MODEL"]["comment"], (
        "the comments are the only documentation these settings have"
    )
    assert entries["OPENFIST_PORT"]["value"] == "8080"


def test_secrets_are_marked(envmod):
    mod, _ = envmod
    entries = {e["key"]: e for e in mod.read_env_file()}
    assert entries["OPENFIST_HOST_CONTROL_API_KEY"]["secret"] is True
    assert entries["OLLAMA_MODEL"]["secret"] is False
    assert mod.env_key_is_secret("SOME_TOKEN")
    assert mod.env_key_is_secret("DB_PASSWORD")
    assert not mod.env_key_is_secret("OPENFIST_IMAGE_STEPS")


def test_writing_changes_one_key_and_leaves_the_rest_alone(envmod):
    mod, env_file = envmod
    before = env_file.read_text(encoding="utf-8")
    result = mod.write_env_changes({"OPENFIST_IMAGE_STEPS": "6"})
    after = env_file.read_text(encoding="utf-8")

    assert result["applied"] == ["OPENFIST_IMAGE_STEPS"]
    assert "OPENFIST_IMAGE_STEPS=6" in after
    assert "OLLAMA_MODEL=gemma4" in after
    assert "# Ollama model served by llm container" in after, "comments must survive a save"
    assert len(after.splitlines()) == len(before.splitlines()), "no lines added or lost"


def test_a_new_key_is_appended_not_silently_dropped(envmod):
    mod, env_file = envmod
    mod.write_env_changes({"OPENFIST_NEW_THING": "yes"})
    text = env_file.read_text(encoding="utf-8")
    assert "OPENFIST_NEW_THING=yes" in text
    assert text.count("OPENFIST_NEW_THING") == 1


def test_writing_is_idempotent(envmod):
    mod, env_file = envmod
    mod.write_env_changes({"OPENFIST_IMAGE_STEPS": "6"})
    once = env_file.read_text(encoding="utf-8")
    mod.write_env_changes({"OPENFIST_IMAGE_STEPS": "6"})
    assert env_file.read_text(encoding="utf-8") == once


def test_it_writes_in_place_rather_than_replacing_the_file(envmod):
    """The real .env is a single-file bind mount. Replacing it by rename swaps the
    mount point inside the container and the host file never changes."""
    mod, env_file = envmod
    inode_before = env_file.stat().st_ino
    mod.write_env_changes({"OPENFIST_IMAGE_STEPS": "8"})
    assert env_file.stat().st_ino == inode_before, (
        "the file was replaced, not written in place; on a bind mount that is a no-op on the host"
    )


def test_the_source_never_rebuilds_the_file_with_a_rename(envmod):
    # 11bl: the function moved to env_settings.py; the rule about it did not.
    source = (REPO / "openfist-service" / "env_settings.py").read_text(encoding="utf-8", errors="replace")
    body = source.split("def write_env_changes(", 1)[1]
    assert ".replace(" not in body and "os.rename" not in body and "shutil.move" not in body


def test_protected_keys_are_named_and_refused(envmod):
    mod, _ = envmod
    assert "OPENFIST_PORT" in mod.ENV_PROTECTED_KEYS, (
        "changing the port from the page served on that port makes the app unreachable"
    )
    assert "OPENFIST_HOST" in mod.ENV_PROTECTED_KEYS


def test_recreate_is_required_for_settings_read_at_container_creation(envmod):
    mod, _ = envmod
    assert mod.write_env_changes({"OLLAMA_MODEL": "qwen3"})["needs_recreate"] is True
    assert mod.write_env_changes({"OPENFIST_AGENT_MAX_STEPS": "20"})["needs_recreate"] is False


def test_saved_is_not_the_same_as_applied(envmod, monkeypatch):
    """The UI must not imply a saved value is the value the app is running with:
    env_file is read once, when the container is created."""
    mod, env_file = envmod
    monkeypatch.setenv("OPENFIST_IMAGE_STEPS", "4")
    mod.write_env_changes({"OPENFIST_IMAGE_STEPS": "12"})
    entries = {e["key"]: e for e in mod.read_env_file()}
    live = os.environ.get("OPENFIST_IMAGE_STEPS")
    assert entries["OPENFIST_IMAGE_STEPS"]["value"] == "12"
    assert live == "4"
    assert live != entries["OPENFIST_IMAGE_STEPS"]["value"], (
        "this disagreement is exactly what pending_restart reports"
    )


def test_the_env_file_is_mounted_into_the_service():
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    block = compose.split("\n  openfist:\n", 1)[1].split("\n  openfist-voice:", 1)[0]
    assert "./.env:/app/.env" in block, (
        "without the bind mount the service cannot see the file it is meant to edit"
    )
