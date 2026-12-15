"""11ft -- settings that new features add reach every install's .env.

The owner, 2026-12-06: "We need to add/backfill the missing .env settings that should be in a .env of openfist, when
new features were added." One install's .env had about 300 lines and another, updated with a pull and a start, under
140: the installer's merge only ran at install. These tests are the net:

* every OPENFIST_* / OLLAMA_* setting that code, compose or a script reads is declared, in .env.example (an active
  KEY=value line, or a commented "#KEY=default" line whose code default applies) or in install.py's
  ENV_INTERNAL_SETTINGS (set by a launcher; never in .env), so a new feature cannot add a setting silently;
* the backfill adds what a short .env lacks, keeps every value and comment, writes no internal key and no secret,
  keeps line endings and a byte-order mark, writes in place, and changes nothing the second time.
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
from pathlib import Path

import pytest

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("*",)

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("openfist_install_env", REPO / "scripts" / "install.py")
assert SPEC and SPEC.loader
install = importlib.util.module_from_spec(SPEC)
sys.modules["openfist_install_env"] = install
SPEC.loader.exec_module(install)

CODE_DIRS = ("openfist-service", "host-control-agent", "openfist-runner", "openfist-voice", "image-backend",
             "native", "scripts", "names-service", "llm")
SKIP_PARTS = {"__pycache__", "vendor", "node_modules", ".venv", "venv"}
SETTING = r"(?:OPENFIST|OLLAMA)_[A-Z0-9_]+"
EXAMPLE = (REPO / ".env.example").read_text(encoding="utf-8")


def _files(patterns):
    for base in CODE_DIRS:
        root = REPO / base
        if not root.is_dir():
            continue
        for pattern in patterns:
            for path in root.rglob(pattern):
                if not SKIP_PARTS.intersection(path.parts) and path.is_file():
                    yield path
    for pattern in patterns:
        if pattern != "*.py":
            for path in REPO.glob(pattern):
                if path.is_file() and not path.name.startswith("_"):   # root `_*` is git-ignored scratch, never shipped
                    yield path


def _reads():
    """{setting: first file that reads it} across Python, compose, shell and PowerShell."""
    found = {}

    def add(key, path):
        if not key.endswith("_"):          # "OPENFIST_VOICE_" is a prefix the code filters by, not a setting
            found.setdefault(key, path.relative_to(REPO).as_posix())

    for path in _files(["*.py"]):
        for key in re.findall(r"[\"'](" + SETTING + r")[\"']", path.read_text(encoding="utf-8", errors="replace")):
            add(key, path)
    for path in _files(["docker-compose*.yml", "*.sh"]):
        for key in re.findall(r"\$\{(" + SETTING + r")", path.read_text(encoding="utf-8", errors="replace")):
            add(key, path)
    for path in _files(["*.ps1"]):
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        for key in re.findall(r"\$env:(" + SETTING + r")", text):
            add(key, path)
        for key in re.findall(r"Get-EnvValueFromFile\s+-Key\s+[\"'](" + SETTING + r")[\"']", text):
            add(key, path)
    return found


def _declared_in_example():
    return set(re.findall(r"\b(" + SETTING + r")=", EXAMPLE))


def test_every_setting_read_anywhere_is_declared():
    declared = _declared_in_example() | set(install.ENV_INTERNAL_SETTINGS)
    undeclared = {k: f for k, f in _reads().items() if k not in declared}
    assert not undeclared, (
        "settings read but not declared (11ft) -- add each to .env.example as an active KEY=value line, or as a\n"
        "commented '#KEY=default' line (the code default applies) under its '# --- file ---' group; or, if a\n"
        "launcher/compose/CLI sets it and it must never be in .env, to ENV_INTERNAL_SETTINGS in scripts/install.py:\n"
        + "\n".join(f"  {k}  (read in {f})" for k, f in sorted(undeclared.items())))


def test_internal_settings_are_not_in_the_example():
    both = set(install.ENV_INTERNAL_SETTINGS) & _declared_in_example()
    assert not both, f"internal settings must never be written to .env, but .env.example declares: {sorted(both)}"


def test_no_secret_value_travels_in_the_example():
    secretish = re.compile(r"(_API_KEY|_KEY|_TOKEN|_PASSWORD|_SECRET)$")
    for _, key, line, _, _ in install.env_example_entries(EXAMPLE):
        if secretish.search(key):
            value = line.split("=", 1)[1].split("#", 1)[0].strip()
            assert value == "", f".env.example carries a value for {key}; secrets are generated per install"


def test_the_backfill_never_writes_an_internal_key():
    example = EXAMPLE + "\nOPENFIST_DATA_DIR=/somewhere\n#OPENFIST_NATIVE=true\n"
    lines, names = install.env_missing_lines("OLLAMA_MODEL=x\n", example, today="2026-01-01")
    assert "OPENFIST_DATA_DIR" not in names and "OPENFIST_NATIVE" not in names
    assert not any("OPENFIST_DATA_DIR" in ln or "OPENFIST_NATIVE=" in ln for ln in lines)


SHORT_ENV = (
    "# my own notes\n"
    "OLLAMA_MODEL=my-model\n"
    "OPENFIST_PORT=9090\n"
    "#OPENFIST_TASKS_ENABLED=false\n"
    "OPENFIST_HOST_CONTROL_API_KEY=keep-me\n"
)


def test_backfill_on_a_short_env_adds_active_and_documented_lines_and_keeps_his():
    merged = install.merge_env(SHORT_ENV, EXAMPLE, {}, today="2026-12-08")
    assert merged.startswith(SHORT_ENV), "nothing he wrote may move or change"
    values = install.parse_env(merged)
    assert values["OLLAMA_MODEL"] == "my-model" and values["OPENFIST_PORT"] == "9090"
    assert values["OPENFIST_HOST_CONTROL_API_KEY"] == "keep-me"
    assert "OPENFIST_TOOL_RUNNER_URL" in values, "an active example setting must arrive, as the installer always did"
    assert "\n#OPENFIST_LLM_TRAINING_CAPTURE=true\n" in merged, "documented defaults arrive commented"
    assert "# --- openfist-service/distill.py ---" in merged, "documented lines keep their group header"
    assert "Training capture is ON by default" in merged, "and the comment that explains them"
    assert "added by OpenFist on 2026-12-08 (11ft)" in merged
    assert merged.count("OPENFIST_TASKS_ENABLED") == 1, "a key he commented out is his choice; not added again"
    for key in install.ENV_INTERNAL_SETTINGS:
        assert not re.search(r"^#?\s?" + key + "=", merged, re.M), f"internal key {key} written"


def test_backfill_is_idempotent():
    once = install.merge_env(SHORT_ENV, EXAMPLE, {}, today="2026-12-08")
    assert install.merge_env(once, EXAMPLE, {}, today="2026-12-09") == once
    assert install.env_missing_lines(once, EXAMPLE) == ([], [])


def test_backfill_keeps_crlf():
    crlf = SHORT_ENV.replace("\n", "\r\n")
    merged = install.merge_env(crlf, EXAMPLE, {}, today="2026-12-08")
    assert merged.startswith(crlf)
    assert "\n" not in merged.replace("\r\n", ""), "a CRLF file stays CRLF"


def _write(path: Path, data: bytes) -> None:
    with open(path, "wb") as handle:
        handle.write(data)


def test_backfill_env_writes_in_place_keeps_bom_and_reports_names(tmp_path):
    env, example = tmp_path / ".env", tmp_path / ".env.example"
    _write(env, install.UTF8_BOM + SHORT_ENV.encode("utf-8"))
    _write(example, EXAMPLE.encode("utf-8"))
    inode = os.stat(env).st_ino
    names, _ = install.backfill_env(env, example)
    assert names and "OPENFIST_LLM_TRAINING_CAPTURE" in names
    data = env.read_bytes()
    assert data.startswith(install.UTF8_BOM + SHORT_ENV.encode("utf-8")), "BOM and his lines stay first"
    assert os.stat(env).st_ino == inode, "the .env is a bind mount: write in place, never a temp-file rename"
    assert install.backfill_env(env, example) == ([], []) or install.backfill_env(env, example)[0] == []


def test_env_check_writes_nothing_and_lists_names(tmp_path, capsys, monkeypatch):
    env, example = tmp_path / ".env", tmp_path / ".env.example"
    _write(env, (SHORT_ENV + "OPENFIST_SOMETHING_OLD=1\n").encode("utf-8"))
    _write(example, EXAMPLE.encode("utf-8"))
    before = env.read_bytes()
    monkeypatch.setattr(install, "REPO", tmp_path)
    assert install.main(["--env-check"]) == 0
    out = capsys.readouterr().out
    assert env.read_bytes() == before, "--env-check must never write"
    assert "[env] missing" in out and "OPENFIST_LLM_TRAINING_CAPTURE" in out
    assert "OPENFIST_SOMETHING_OLD" in out, "a setting nothing declares is listed, never deleted"
    assert "keep-me" not in out, "names only, never values"


def test_env_only_is_quiet_when_nothing_is_missing_and_never_fails(tmp_path, capsys, monkeypatch):
    env, example = tmp_path / ".env", tmp_path / ".env.example"
    _write(example, EXAMPLE.encode("utf-8"))
    _write(env, SHORT_ENV.encode("utf-8"))
    monkeypatch.setattr(install, "REPO", tmp_path)
    assert install.main(["--env-only"]) == 0
    assert capsys.readouterr().out.startswith("[env] added ")
    assert install.main(["--env-only"]) == 0
    assert capsys.readouterr().out == "", "nothing to add, nothing said"
    _write(env, b"\xff\xfe not utf-8 \xff")
    assert install.main(["--env-only"]) == 0, "a broken .env never fails the start"
    assert "skipped" in capsys.readouterr().out


def test_no_env_file_is_a_no_op(tmp_path, monkeypatch):
    _write(tmp_path / ".env.example", EXAMPLE.encode("utf-8"))
    monkeypatch.setattr(install, "REPO", tmp_path)
    assert install.main(["--env-only"]) == 0
    assert not (tmp_path / ".env").exists(), "the installer creates .env; a start never does"
