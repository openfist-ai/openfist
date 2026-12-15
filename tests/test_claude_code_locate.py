"""11fw (PLAN 10ay): Claude Code is found wherever it is installed -- one lookup, asked fresh every time.

The owner, 2026-12-08: "Claude code is already installed on <his PC>." ... "I'd think we want to detect that if
that's a requirement for self improvement." It was the copy the Claude desktop app keeps, on no PATH, so OpenFist
said "not installed". These tests fake every layout in a temp folder; none depends on this PC having Claude Code.
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import re
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import claude_code_lane as CC  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/*", "host-control-agent/*", "scripts/*")

_spec = importlib.util.spec_from_file_location("claude_code_host_11fw", REPO / "host-control-agent" / "claude_code.py")
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)

NOTHING = lambda tool: None  # noqa: E731 - no PATH hit


@pytest.fixture(autouse=True)
def _no_system_dirs(monkeypatch):
    # /usr/local/bin and /opt/homebrew/bin are real on a test machine (this one may have Claude Code there)
    monkeypatch.setattr(H, "SYSTEM_BIN_DIRS", ())


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("launcher", encoding="utf-8")
    return path


def _answers(stale=()):
    """A fake `--version`: every launcher answers, except those under a stale folder."""
    def run(path):
        if any(s in path for s in stale):
            return False, "--version answered 1 with no version"
        m = re.search(r"(\d+\.\d+\.\d+)", path)
        return True, f"{m.group(1) if m else '9.9.9'} (Claude Code)"
    return run


@pytest.fixture()
def win(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "_os", lambda: "windows")
    home = tmp_path / "home"
    env = {"LOCALAPPDATA": str(home / "AppData" / "Local"), "APPDATA": str(home / "AppData" / "Roaming")}
    return {"home": home, "env": env, "local": Path(env["LOCALAPPDATA"]), "roaming": Path(env["APPDATA"])}


def _locate(ctx, which=NOTHING, registry=(), stale=()):
    return H.locate(which, env=ctx["env"], home=ctx["home"], registry=lambda: list(registry), answers=_answers(stale))


def _desktop(ctx, version, build="b4d854cb6e07"):
    return _touch(ctx["local"] / "Claude-Data" / "claude_pkgid" / "claude-code" / version / build / "claude.exe")


# --------------------------------------------------------------------------- the desktop app's copy (the owner's PC's case)

def test_the_desktop_apps_copy_is_found_when_nothing_else_is(win):
    exe = _desktop(win, "2.1.335")
    found = _locate(win)
    assert found["path"] == str(exe) and found["kind"] == "desktop-app"
    assert found["version"].startswith("2.1.335") and "desktop app" in H.where_text(found)


def test_the_newest_version_that_runs_wins_and_a_stale_folder_is_skipped(win):
    _desktop(win, "2.1.300")
    good = _desktop(win, "2.1.335")
    stale = _desktop(win, "2.1.400", build="deadbeef0000")        # newer, but it no longer runs
    found = _locate(win, stale=("2.1.400",))
    assert found["path"] == str(good)
    assert [s["path"] for s in found["skipped"]] == [str(stale)]


def test_it_is_looked_up_again_every_time(win):
    _desktop(win, "2.1.335")
    assert "2.1.335" in _locate(win)["path"]
    newer = _desktop(win, "2.1.340")                               # the app updated its copy
    assert _locate(win)["path"] == str(newer)


def test_the_3p_and_roaming_app_folders_count_too(win):
    exe = _touch(win["local"] / "Claude-3p" / "claude-code" / "2.2.0" / "abc" / "claude.exe")
    assert _locate(win)["path"] == str(exe)


# --------------------------------------------------------------------------- standalone installs, and the order

def test_the_process_path_comes_first(win):
    _desktop(win, "2.1.335")
    found = _locate(win, which=lambda tool: "C:\\tools\\claude.exe" if tool == "claude" else None)
    assert found["path"] == "C:\\tools\\claude.exe" and found["kind"] == "standalone" and found["how"] == "on PATH"


def test_the_registry_path_is_read_when_this_process_is_older_than_the_install(win, tmp_path):
    folder = tmp_path / "newly-installed"
    exe = _touch(folder / "claude.exe")
    _desktop(win, "2.1.335")
    found = _locate(win, registry=[str(folder)])
    assert found["path"] == str(exe) and found["how"] == "on the PATH in the registry"


@pytest.mark.parametrize("how,rel", [
    ("native installer", ".local/bin/claude.exe"),
    ("npm", "AppData/Roaming/npm/claude.cmd"),
    ("winget", "AppData/Local/Microsoft/WinGet/Links/claude.exe"),
    ("winget", "AppData/Local/Microsoft/WinGet/Packages/Anthropic.ClaudeCode_x/claude.exe"),
    ("scoop", "scoop/shims/claude.exe"),
    ("pnpm", "AppData/Local/pnpm/claude.cmd"),
    ("bun", ".bun/bin/claude.exe"),
    ("Volta", "AppData/Local/Volta/bin/claude.exe"),
])
def test_each_windows_standalone_layout_is_found_and_wins_over_the_apps_copy(win, how, rel):
    exe = _touch(win["home"] / rel)
    _desktop(win, "2.1.335")
    found = _locate(win)
    assert found["path"] == str(exe) and found["kind"] == "standalone" and found["how"] == how


def test_a_standalone_launcher_that_does_not_run_falls_back_to_the_apps_copy(win):
    _touch(win["roaming"] / "npm" / "claude.cmd")                 # a shim left behind by an uninstall
    good = _desktop(win, "2.1.335")
    found = _locate(win, stale=("npm",))
    assert found["path"] == str(good) and found["skipped"][0]["path"].endswith("claude.cmd")


def test_homebrew_and_usr_local_are_tried_on_a_mac(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "_os", lambda: "darwin")
    brew = tmp_path / "opt-homebrew-bin"
    monkeypatch.setattr(H, "SYSTEM_BIN_DIRS", (("Homebrew", str(brew)),))
    exe = _touch(brew / "claude")
    found = H.locate(NOTHING, env={}, home=tmp_path / "home", registry=list, answers=_answers())
    assert found["path"] == str(exe) and found["how"] == "Homebrew"


@pytest.mark.parametrize("platform,how,rel", [
    ("darwin", "native installer", ".local/bin/claude"),
    ("darwin", "bun", ".bun/bin/claude"),
    ("darwin", "Volta", ".volta/bin/claude"),
    ("darwin", "npm", ".npm-global/bin/claude"),
    ("linux", "native installer", ".claude/local/claude"),
])
def test_mac_and_linux_standalone_layouts(tmp_path, monkeypatch, platform, how, rel):
    monkeypatch.setattr(H, "_os", lambda: platform)
    home = tmp_path / "home"
    exe = _touch(home / rel)
    found = H.locate(NOTHING, env={}, home=home, registry=list, answers=_answers())
    assert found["path"] == str(exe) and found["how"] == how


def test_the_mac_desktop_apps_copy_inside_an_app_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "_os", lambda: "darwin")
    home = tmp_path / "home"
    exe = _touch(home / "Library" / "Application Support" / "Claude" / "claude-code" / "2.1.335" / "claude.app"
                 / "Contents" / "MacOS" / "claude")
    found = H.locate(NOTHING, env={}, home=home, registry=list, answers=_answers())
    assert found["path"] == str(exe) and found["kind"] == "desktop-app"


# --------------------------------------------------------------------------- status: what it says, and the offer

def test_status_names_the_copy_and_offers_an_install_only_when_nothing_is_found(win, monkeypatch):
    exe = _desktop(win, "2.1.335")
    real = H.locate
    monkeypatch.setattr(H, "locate", lambda which=None, **k: real(NOTHING, env=win["env"], home=win["home"],
                                                                   registry=list, answers=_answers()))
    st = H.status(lambda tool: "winget" if tool == "winget" else None)
    assert st["installed"] and st["install"] is None and st["kind"] == "desktop-app" and st["path"] == str(exe)
    assert "2.1.335" in st["where"] and "desktop app" in st["where"]
    exe.unlink()
    st = H.status(lambda tool: "winget" if tool == "winget" else None)
    assert st["installed"] is False and st["install"]["how"] == "winget"


def test_claude_code_status_in_his_words_says_which_copy_where_and_its_version(tmp_path, monkeypatch):
    st = {"ok": True, "installed": True, "path": "C:\\x\\claude.exe", "version": "2.1.335 (Claude Code)",
          "kind": "desktop-app", "where": "version 2.1.335 (Claude Code), the Claude desktop app's copy, at C:\\x\\claude.exe"}

    async def fake_call(ports, tool, args, timeout=60):
        assert tool == "claude_code_status"
        return st
    monkeypatch.setattr(CC, "_call", fake_call)
    ok, data, text = asyncio.run(CC.manage("claude_code_status", None, str(tmp_path / "m.db"), run_id="t"))
    assert ok and data["installed"] and "desktop app's copy" in text and "2.1.335" in text and "install claude code" not in text


# --------------------------------------------------------------------------- one lookup: nothing else looks for it

_LOOKUP = re.compile(r"which\(\s*[\"']claude|Get-Command\s+claude\b|\bwhere(?:\.exe)?\s+claude\b|claude\.exe|claude\.cmd|"
                     r"command\s+-v\s+claude\b|Claude-Data|claude-code[\\/]", re.IGNORECASE)


def _code_files():
    for top in ("openfist-service", "host-control-agent", "scripts"):
        for path in (REPO / top).rglob("*"):
            if path.suffix.lower() not in (".py", ".ps1", ".sh") or not path.is_file():
                continue
            if {"__pycache__", "node_modules", "host-files"} & set(path.parts):
                continue
            yield path
    for name in ("install.ps1", "install.sh", "start-stack.ps1", "start-stack.sh"):
        if (REPO / name).is_file():
            yield REPO / name


def test_nothing_but_claude_code_locate_looks_for_claude_code():
    owner = REPO / "host-control-agent" / "claude_code.py"
    hits = [f"{p.relative_to(REPO)}:{n}" for p in _code_files() if p != owner
            for n, line in enumerate(io.open(p, encoding="utf-8", errors="replace"), 1) if _LOOKUP.search(line)]
    assert not hits, "look Claude Code up through claude_code.locate (11fw), not on your own: " + "; ".join(hits)


def test_the_scan_sees_what_it_is_for():
    assert _LOOKUP.search('p = shutil.which("claude")') and _LOOKUP.search("Get-Command claude")
    assert _LOOKUP.search(r"%LOCALAPPDATA%\Claude-Data\x") and not _LOOKUP.search("say install claude code")


def test_the_service_asks_through_one_door():
    lane = io.open(REPO / "openfist-service" / "claude_code_lane.py", encoding="utf-8").read()
    assert lane.count('"claude_code_status"') == 2           # status() and the phrase table, nothing else
    assert "find_claude" not in lane
