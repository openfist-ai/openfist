"""§11ai: the system writes its own skills -- as DRAFTS. A verified, clean, planner-driven run that
was exactly one host script becomes a disabled skill file the owner can read and enable. The system
proposes; it never turns its own guess into a live route."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))
import skill_packs as sp  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("skill-packs/*",)

SHIPPED, _ = sp.load_skill_packs(REPO / "skill-packs")


def _run(script="Get-ChildItem $env:USERPROFILE\\Downloads | Measure-Object | Select-Object -ExpandProperty Count",
         stdout="142", ok=True, language="powershell", extra=()):
    trace = [{"step": 0, "action": "request_intake_contract"},
             {"step": 1, "action": "run_tool", "tool": "run_script", "args": {"script": script, "language": language},
              "tool_result": {"ok": ok, "result": {"ok": ok, "result": {"stdout": stdout, "exit_code": 0 if ok else 1}}}}]
    trace.extend(extra)
    return trace


def test_one_clean_host_script_with_output_becomes_a_disabled_draft_named_after_the_goal():
    d = sp.draft_from_run("How many files are in my Downloads folder?", _run(), "windows", run_id="77")
    assert d and d["name"] == "files_downloads_folder" and d["enabled"] is False
    assert d["platforms"]["windows"]["shell"] == "powershell"
    assert "Measure-Object" in "\n".join(d["platforms"]["windows"]["script"])
    assert d["read_only"] is True and "confirm" not in d
    assert d["draft"]["source_run_id"] == "77" and d["draft"]["sample_stdout"] == "142"
    skill = sp.validate_skill(d)
    # The goal itself is the trigger and the first example; a trailing '?' or 'please' still matches.
    for phrase in ("how many files are in my downloads folder", "How many files are in my Downloads folder?",
                   "please how many files are in my downloads folder please"):
        assert sp.match_skill(phrase, {skill.name: sp.validate_skill({**d, "enabled": True})}) is not None, phrase
    assert sp.match_skill("how many files are in my documents folder", {skill.name: skill}) is None


def test_a_disabled_draft_never_routes_and_is_not_an_mcp_tool():
    d = sp.draft_from_run("how many files are in my downloads folder", _run(), "windows")
    skill = sp.validate_skill(d)
    assert sp.match_skill("how many files are in my downloads folder", {skill.name: skill}) is None
    assert sp.compile_skill_workflow(skill, "windows", {}) is None
    assert skill.mcp_tool_name not in {t["name"] for t in sp.mcp_tool_specs({skill.name: skill})}


def test_a_script_that_writes_moves_or_downloads_is_drafted_with_confirm():
    for script in ("Remove-Item $env:TEMP\\* -Recurse", "Stop-Process -Name notepad", "echo hi > out.txt",
                   "Invoke-WebRequest https://x/y -OutFile z", "rm -rf /tmp/x", "kill 123"):
        assert not sp.script_looks_read_only(script), script
        d = sp.draft_from_run("tidy the temp folder", _run(script=script), "windows")
        assert d and d["read_only"] is False and d["confirm"] is True and d["confirm_prompt"]
    for script in ("Get-Process | Sort-Object CPU -Descending | Format-Table", "ls -la 2>&1", "df -h", "Get-Date"):
        assert sp.script_looks_read_only(script), script


def test_runs_that_are_not_one_clean_script_are_not_drafted():
    assert sp.draft_from_run("x", _run(ok=False), "windows") is None, "a failed script teaches nothing"
    assert sp.draft_from_run("count downloads", _run(stdout=""), "windows") is None, "no output, no evidence"
    two = _run() + _run()[1:]
    assert sp.draft_from_run("count downloads", two, "windows") is None, "two scripts is a procedure, not a skill"
    mixed = _run(extra=[{"action": "run_tool", "tool": "app_launch", "args": {"app_id": "notepad"}, "tool_result": {"ok": False}}])
    assert sp.draft_from_run("count downloads", mixed, "windows") is None, "a failed sibling tool poisons the run"
    assert sp.draft_from_run("count downloads", _run(script="echo {{x}}"), "windows") is None
    assert sp.draft_from_run("count downloads", _run(language="python"), "windows") is None
    assert sp.draft_from_run("count downloads", _run(), "amiga") is None
    assert sp.draft_from_run("", _run(), "windows") is None


def test_a_draft_never_takes_a_shipped_skills_name():
    d = sp.draft_from_run("disk space", _run(), "windows", taken_names=set(SHIPPED))
    assert d and d["name"] not in SHIPPED and d["name"].startswith("disk_space")


def test_write_list_enable_and_discard_round_trip(tmp_path):
    d = sp.draft_from_run("how many files are in my downloads folder", _run(), "windows", run_id="9")
    path = sp.write_draft(tmp_path, d)
    assert path.name == "files_downloads_folder.json"
    rows = sp.list_drafts(tmp_path)
    assert rows[0]["name"] == "files_downloads_folder" and rows[0]["enabled"] is False
    # Loads beside shipped skills, disabled.
    loaded, errors = sp.load_skill_packs(tmp_path)
    assert not errors and loaded["files_downloads_folder"].enabled is False
    on = sp.set_draft_enabled(tmp_path, "files_downloads_folder", True)
    assert on["enabled"] is True and json.loads(path.read_text(encoding="utf-8"))["enabled"] is True
    loaded, _ = sp.load_skill_packs(tmp_path)
    assert sp.match_skill("how many files are in my downloads folder", loaded) is not None
    with pytest.raises(sp.SkillError):
        sp.set_draft_enabled(tmp_path, "nope", True)
    with pytest.raises(sp.SkillError):
        sp.set_draft_enabled(tmp_path, "../etc/passwd", True)
    assert sp.discard_draft(tmp_path, "files_downloads_folder") is True and not path.exists()
    assert sp.discard_draft(tmp_path, "files_downloads_folder") is False


def test_the_service_writes_drafts_only_from_verified_clean_runs_and_the_owner_flips_them():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    hook = src.index("skill_gate.propose(")   # 11fr SI2: the one place a run becomes a draft (one script, or a learned procedure)
    block = src[hook - 3000: hook]
    # Inside the same guarded block that compiles learned skills: verifier accepted, model-sourced,
    # not a fast path (a skill run is already a file).
    assert 'str(verifier_result.get("source") or "") == "model"' in block and "not _fast_path_succeeded" in block
    after = src[hook: hook + 1500]
    assert '"action": "skill_draft_written"' in after and "load_skill_packs_into_service()" in after
    assert "SKILL_DRAFT_DIR" in src and '"/api/skill-packs/drafts/{name}/enable"' in src
    assert '@app.delete("/api/skill-packs/drafts/{name}")' in src
    load = src[src.index("def load_skill_packs_into_service("):]
    load = load[:load.index("\ndef ", 10)]
    assert "draft shadows the shipped skill" in load, "a draft may never replace a shipped skill of the same name"


def test_the_drafts_folder_is_the_one_writable_corner_of_the_skill_tree():
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./skill-packs:/app/skill-packs:ro" in compose
    assert "./skill-packs/drafts:/app/skill-packs/drafts" in compose
    assert (REPO / "skill-packs" / "drafts" / "README.md").is_file()
    # Drafts are not picked up as shipped skills by the plain loader (non-recursive glob).
    assert not any(p.parent.name == "drafts" for p in (REPO / "skill-packs").glob("*.json"))


def test_the_planner_is_told_to_use_run_script_for_facts_about_this_computer():
    """Live 2026-09-10: 'use powershell to count the files in C:\\Windows\\Fonts' opened a visible
    PowerShell window and TYPED the command (the prompt's TERMINAL COMMANDS rule), then could not read
    the answer back -- 68 s and a verifier fail. 'how many fonts are installed on this pc' went to
    Google. A question about this machine is one run_script; that is also the only kind of run that
    can become a draft skill."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    this = src.index("- THIS COMPUTER: for any fact about the owner's machine")
    terminal = src.index("- TERMINAL COMMANDS: only when the user asks to OPEN or SEE a terminal")
    assert this < terminal, "the run_script rule comes before the visible-terminal rule"
    rule = src[this:terminal]
    assert "use run_script" in rule and "NEVER open a terminal window" in rule and "NEVER " in rule
    assert "search the web for something about this computer" in rule


def test_the_capabilities_modal_shows_drafts_with_an_enable_button_and_the_pack_scoreboard():
    """The API existed for a day with nothing pointing at it. A draft the owner cannot see is a
    draft that never gets enabled."""
    html = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
    js = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    assert 'id="capSkillDrafts"' in html and 'id="capSkillPacks"' in html
    assert "/api/skill-packs/drafts" in js and "'/enable'" in js and "method: 'DELETE'" in js
    assert "capLoadSkillDrafts(), capLoadSkillPacks()" in js, "both sections load with the modal"
    drafts = js[js.index("async function capLoadSkillDrafts("):js.index("async function capLoadSkillPacks(")]
    assert "'Enable'" in drafts and "'Turn off'" in drafts and "'Discard'" in drafts
    assert "asks first" in drafts, "a draft that changes the machine says so before the owner enables it"
    packs = js[js.index("async function capLoadSkillPacks("):js.index("async function loadCapabilities(")]
    assert "success_rate" in packs and "last_error" in packs and "data.errors" in packs, "a file that failed to load is shown, not hidden"
