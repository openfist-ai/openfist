"""Skill packs: one file per skill, and every file ships with its tests already written (§11af).

This is the exponential lever. There is no hand-written test per skill: this module walks
`skill-packs/` and, for EVERY file, checks that it validates, that each of its example phrasings
routes to it and to nothing else, that every platform it claims has a script, and that it renders
a real answer. Add a skill file, get its tests. Break a trigger so it collides with another
skill's, and the suite says which two.

Plus the structural guarantees that make the design hold: the compiler consults skills BEFORE
the hand-coded parsers, a slot value with shell metacharacters is refused before it reaches the
machine, a destructive skill must ask first (and the unattended MCP door refuses it), and the MCP
list carries every enabled skill.

§11ag adds skills that ACT: tool steps instead of a script (`open_app`, `clipboard_write`, ...),
slots that resolve through the service's app catalog (`{{app.app_id}}`), and a confirm door that
reuses the sign-in pop-up so the phone can answer it.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO / "skill-packs"
sys.path.insert(0, str(REPO / "openfist-service"))
import skill_packs as sp  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("skill-packs/*.json",)

SKILLS, LOAD_ERRORS = sp.load_skill_packs(SKILL_DIR)
SKILL_FILES = sorted(SKILL_DIR.glob("*.json"))


# ---------------------------------------------------------------- every file, every time
def test_the_repo_skill_directory_loads_with_zero_errors():
    assert SKILL_FILES, "no skill files found"
    assert not LOAD_ERRORS, LOAD_ERRORS


@pytest.mark.parametrize("path", SKILL_FILES, ids=lambda p: p.stem)
def test_each_skill_file_validates_on_its_own(path):
    sp.validate_skill(json.loads(path.read_text(encoding="utf-8")), source_path=str(path))


@pytest.mark.parametrize("skill", list(SKILLS.values()), ids=lambda s: s.name)
def test_each_example_routes_to_its_own_skill_and_no_other(skill):
    for example in skill.examples:
        hit = sp.match_skill(example, SKILLS)
        assert hit is not None, f"{skill.name}: example {example!r} routes nowhere"
        assert hit["skill"].name == skill.name, (
            f"{skill.name}: example {example!r} routed to {hit['skill'].name!r} instead")
        others = [t.name for t in SKILLS.values() if t.name != skill.name and any(p.search(example) for p in t.triggers)]
        assert not others, f"{skill.name}: example {example!r} ALSO matches {others} -- triggers collide"


def _fake_app_resolver(raw):
    return {"app_id": raw.replace(" ", ""), "process": raw.replace(" ", "") + ".exe", "title_hint": raw.title()}


RESOLVERS = {"app": _fake_app_resolver}


@pytest.mark.parametrize("skill", list(SKILLS.values()), ids=lambda s: s.name)
def test_each_skill_compiles_on_every_platform_it_declares(skill):
    platforms = list(skill.platforms) + list(skill.platform_steps) + (list(sp.PLATFORM_KEYS) if skill.steps else [])
    assert platforms, f"{skill.name} runs nowhere"
    for platform in dict.fromkeys(platforms):
        slots = {name: "sample" for name in skill.slots}
        wf = sp.compile_skill_workflow(skill, platform, slots, goal="x", resolvers=RESOLVERS)
        assert wf is not None, f"{skill.name} does not compile on {platform}"
        assert wf["workflow"] == f"skill.{skill.name}"
        assert wf["steps"], f"{skill.name} compiled to no steps"
        for step in wf["steps"]:
            blob = json.dumps(step["args"])
            for name in skill.slots:
                assert "{{" + name not in blob, f"{skill.name}: an unfilled slot reached a step on {platform}"
            # a captured key ({{launched_pid}}) is filled at run time from an earlier step's result
            for m in sp._TEMPLATE_RE.finditer(blob):
                assert m.group(1).split(".")[0] not in skill.slots
        if platform in skill.platforms:
            step = wf["steps"][0]
            assert step["tool"] == "run_script"
            assert step["args"]["language"] in ("powershell", "bash")
            assert step["capture"]["read_back_key"] == "skill_output"
        # A confirm skill compiles WITH its question attached; one without never carries one.
        if skill.confirm:
            assert wf.get("requires_confirmation"), f"{skill.name} asks first but compiled without a question"
            assert "{{" not in wf["requires_confirmation"]
        else:
            assert "requires_confirmation" not in wf
        # Destructive means it asks. No exceptions, no matter what the file says elsewhere.
        if skill.destructive:
            assert skill.confirm and not skill.read_only


@pytest.mark.parametrize("skill", list(SKILLS.values()), ids=lambda s: s.name)
def test_each_skill_renders_a_real_answer_never_a_success_banner(skill):
    values = sp.resolve_slots(skill, {name: "sample" for name in skill.slots}, RESOLVERS) or {}
    wf = {"inputs": {**values}, "slot_values": values}
    names = [m.group(1) for m in sp._TEMPLATE_RE.finditer(skill.render)]
    assert names, f"{skill.name}: the answer template shows nothing it captured or was asked"
    # Every captured key the template dots into gets a marker value; slots come from resolve_slots.
    context = {"skill_output": {"stdout": "SAMPLE OUTPUT 42", "exit_code": 0}}
    for dotted in names:
        head, *rest = dotted.split(".")
        if head in values or head in ("stdout", "stderr", "exit_code", "skill"):
            continue
        if not rest:
            context[head] = "SAMPLE OUTPUT 42"
            continue
        node = context.setdefault(head, {})
        for part in rest[:-1]:
            node = node.setdefault(part, {})
        node[rest[-1]] = "SAMPLE OUTPUT 42"
    text = sp.render_skill_result(skill, context, wf)
    assert "SAMPLE OUTPUT 42" in text or "sample" in text.lower(), f"{skill.name} rendered {text!r}"
    assert "succeeded" not in text.lower() and "successfully" not in text.lower()
    if skill.platforms and not skill.steps and not skill.platform_steps:
        empty = sp.render_skill_result(skill, {"skill_output": {"stdout": "", "stderr": "boom", "exit_code": 1}}, wf)
        assert "boom" in empty or "nothing readable" in empty


# ---------------------------------------------------------------- structural guarantees
def test_a_skill_with_no_examples_cannot_load():
    with pytest.raises(sp.SkillError):
        sp.validate_skill({"name": "x_y", "description": "does a thing for testing", "triggers": ["x"],
                           "examples": ["x"], "platforms": {"linux": {"script": "echo"}}})


def test_an_example_that_its_own_triggers_do_not_match_is_refused():
    with pytest.raises(sp.SkillError):
        sp.validate_skill({"name": "x_y", "description": "does a thing for testing", "triggers": ["alpha"],
                           "examples": ["alpha please", "totally unrelated"], "platforms": {"linux": {"script": "echo"}}})


def test_a_destructive_skill_must_ask_first_and_a_confirm_skill_compiles_with_its_question():
    base = {"name": "wipe_it", "description": "deletes things for testing", "triggers": ["wipe"],
            "examples": ["wipe a", "wipe b"], "platforms": {"linux": {"script": "rm -rf x"}}, "read_only": False}
    with pytest.raises(sp.SkillError):
        sp.validate_skill({**base, "destructive": True})
    with pytest.raises(sp.SkillError):
        sp.validate_skill({**base, "destructive": True, "confirm": True, "read_only": True})
    ok = sp.validate_skill({**base, "destructive": True, "confirm": True, "confirm_prompt": "Wipe x?"})
    wf = sp.compile_skill_workflow(ok, "linux", {})
    assert wf is not None and wf["requires_confirmation"] == "Wipe x?", "a confirm skill compiles; the STAGE asks"
    assert wf["destructive"] is True
    # A confirm skill with no prompt still gets a question rather than running silently.
    quiet = sp.validate_skill({**base, "confirm": True})
    assert "wipe it" in sp.compile_skill_workflow(quiet, "linux", {})["requires_confirmation"]
    # And a plain read-only skill never carries one.
    ro = sp.validate_skill({"name": "look", "description": "looks at things for testing", "triggers": ["look"],
                            "examples": ["look a", "look b"], "platforms": {"linux": {"script": "ls"}}})
    assert "requires_confirmation" not in sp.compile_skill_workflow(ro, "linux", {})


def test_a_script_slot_with_no_trigger_group_is_refused():
    with pytest.raises(sp.SkillError):
        sp.validate_skill({"name": "x_y", "description": "does a thing for testing", "triggers": ["run it"],
                           "examples": ["run it", "run it now"], "platforms": {"linux": {"script": "echo {{name}}"}}})


def test_shell_metacharacters_in_a_slot_never_reach_the_script():
    skill = sp.validate_skill({"name": "find_it", "description": "finds a process for testing",
                               "triggers": [r"is (?P<name>\S+) running"], "examples": ["is chrome running", "is node running"],
                               "platforms": {"linux": {"script": "pgrep {{name}}"}}})
    for hostile in ("chrome; rm -rf /", "a|b", "$(id)", "`ls`", "a b", "x'y"):
        assert sp.compile_skill_workflow(skill, "linux", {"name": hostile}) is None, hostile
    good = sp.compile_skill_workflow(skill, "linux", {"name": "node.exe"})
    assert good and "pgrep node.exe" in good["steps"][0]["args"]["script"]


def test_the_compiler_consults_skill_packs_before_the_hand_coded_parsers():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "compile_host_fast_path_workflow")
    body_src = ast.get_source_segment(src, fn) or ""
    skill_call = body_src.index("_skill_packs.compile_for_goal")
    first_parser = min(i for i in [body_src.find("parse_desktop_open_and_run_command_goal"),
                                   body_src.find("parse_desktop_open_and_type_goal")] if i >= 0)
    assert skill_call < first_parser, "skill packs must be the first thing the compiler checks"


def test_synthesis_has_one_generic_renderer_for_all_skills_not_a_branch_per_skill():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert 'workflow_name.startswith("skill.")' in src
    assert "_skill_packs.render_skill_result" in src
    # No skill is special-cased by name in the monolith.
    for s in SKILLS.values():
        assert f'workflow_name == "skill.{s.name}"' not in src, f"{s.name} grew a hand-written branch"


def test_every_enabled_skill_is_an_mcp_tool():
    specs = sp.mcp_tool_specs(SKILLS)
    names = {t["name"] for t in specs}
    for s in SKILLS.values():
        if s.enabled:
            assert s.mcp_tool_name in names
    for t in specs:
        assert t["description"] and t["inputSchema"]["type"] == "object"


def test_the_service_mounts_the_directory_and_ships_the_module():
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./skill-packs:/app/skill-packs:ro" in compose, "skills must be mounted so adding one is not a rebuild"
    dockerfile = (REPO / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY skill_packs.py" in dockerfile


def test_platform_key_picks_by_shell_then_platform():
    assert sp.platform_key("Windows", "powershell") == "windows"
    assert sp.platform_key("", "powershell") == "windows"
    assert sp.platform_key("Darwin", "bash") == "darwin"
    assert sp.platform_key("Linux", "bash") == "linux"
    assert sp.platform_key("", "") == "linux"


def test_a_skill_that_needs_a_slot_does_not_run_without_it():
    skill = SKILLS["find_process"]
    assert sp.compile_skill_workflow(skill, "windows", {}) is None
    hit = sp.match_skill("find process ollama", SKILLS)
    assert hit and hit["skill"].name == "find_process" and hit["slots"]["name"] == "ollama"
    wf = sp.compile_skill_workflow(skill, "windows", hit["slots"])
    assert wf and "ollama" in wf["steps"][0]["args"]["script"]


def test_the_scoreboard_reports_a_real_success_rate():
    view = sp.describe(SKILLS, [], {"disk_space": {"runs": 4, "ok": 3, "last_used": "t"}})
    row = next(r for r in view["skills"] if r["name"] == "disk_space")
    assert row["success_rate"] == 0.75 and row["runs"] == 4
    assert view["count"] == len(SKILLS)


# ---------------------------------------------------------------- the two live failures of 2026-09-10
def test_a_skill_match_silences_the_intake_clarification_question():
    """'top processes' was answered with 'local files or web?' because the intake gate ran before
    skill routing. A deterministic skill match is the objective; the gate must yield to it."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    detect = src.index("missing_intake_field = detect_missing_intake_field(")
    gate = src.index("if missing_intake_field:", detect)
    guard = src.index("_skill_packs.match_skill(goal, SKILL_PACKS)", detect)
    assert detect < guard < gate, "the skill-match guard must sit between detecting the missing field and asking about it"
    assert "clarification_skipped" in src


def test_skill_output_is_evidence_and_the_model_verifier_may_not_rewrite_it():
    """The verifier saw a truncated preview of nvidia-smi, called it incomplete, and replaced the
    real answer with 'I cannot provide the GPU model'. A skill's captured output IS the evidence:
    no model verdict, no rewrite. (§11al: the rule lives in fast_path_stage.py now.)"""
    stage = (REPO / "openfist-service" / "fast_path_stage.py").read_text(encoding="utf-8")
    assert '"source": "skill_evidence"' in stage
    block = stage[stage.index("if bool(result.get(\"ok\", False)):"):]
    block = block[:block.index('return StageOutcome(kind="completed"')]
    assert "if is_evidence_backed(workflow):" in block and "skill_evidence_verdict(" in block
    # The evidence path is chosen INSTEAD of calling the model verifier, not in addition to it.
    assert "else:" in block and "await ports.verify(" in block


# ---------------------------------------------------------------- §11ag: skills that act, and skills that ask first
def _step_skill(**over):
    data = {"name": "say_it", "description": "puts text on the clipboard for testing",
            "triggers": [r"^say (?P<text>.+)$"], "examples": ["say hello", "say goodbye"],
            "steps": [{"tool": "clipboard_write", "args": {"text": "{{text}}"}},
                      {"tool": "clipboard_read", "args": {}, "capture": {"read_back_key": "clip"}}],
            "render": "Copied: {{clip.text}}", "read_only": False}
    data.update(over)
    return sp.validate_skill(data)


def test_a_step_skill_runs_on_every_platform_and_fills_tool_args_not_a_script():
    skill = _step_skill()
    for platform in sp.PLATFORM_KEYS:
        wf = sp.compile_skill_workflow(skill, platform, {"text": "hello world"})
        assert wf and wf["steps"][0] == {"tool": "clipboard_write", "args": {"text": "hello world"}}
        assert wf["steps"][1]["capture"]["read_back_key"] == "clip"
    assert sp.render_skill_result(skill, {"clip": {"text": "hello world"}}, wf) == "Copied: hello world"


def test_a_text_slot_may_hold_punctuation_a_shell_slot_may_not():
    """Clipboard text and notification bodies are tool ARGUMENTS -- the tool receives them as data,
    so 'hello; rm -rf /' is fine there. The same value in a shell script is not."""
    stepped = _step_skill()
    wf = sp.compile_skill_workflow(stepped, "windows", {"text": "hello; rm -rf / $(id) it's fine"})
    assert wf and wf["steps"][0]["args"]["text"] == "hello; rm -rf / $(id) it's fine"
    assert sp.compile_skill_workflow(stepped, "windows", {"text": "x" * (sp.TEXT_SLOT_MAX + 1)}) is None
    assert sp.compile_skill_workflow(stepped, "windows", {"text": "bad\x00byte"}) is None
    assert sp.compile_skill_workflow(stepped, "windows", {"text": "nested {{template}}"}) is None
    scripted = sp.validate_skill({"name": "grep_it", "description": "greps a name for testing",
                                  "triggers": [r"^grep (?P<text>\S+)$"], "examples": ["grep a", "grep b"],
                                  "platforms": {"linux": {"script": "pgrep {{text}}"}}})
    assert "text" in scripted.shell_slots and "text" not in stepped.shell_slots
    assert sp.compile_skill_workflow(scripted, "linux", {"text": "hello;id"}) is None


def test_a_resolver_turns_a_raw_slot_into_a_record_the_template_can_dot_into():
    opener = SKILLS["open_app"]
    assert "app" in opener.slots
    hit = sp.match_skill("open notepad", SKILLS)
    assert hit and hit["skill"].name == "open_app" and hit["slots"]["app"] == "notepad"
    # Without a resolver an app slot is just text and cannot fill {{app.app_id}} -> no workflow.
    assert sp.compile_skill_workflow(opener, "windows", hit["slots"]) is None
    wf = sp.compile_skill_workflow(opener, "windows", hit["slots"], resolvers=RESOLVERS)
    assert wf and wf["steps"][0]["tool"] == "app_launch" and wf["steps"][0]["args"]["app_id"] == "notepad"
    assert wf["slot_values"]["app"]["raw"] == "notepad" and wf["inputs"]["app"] == "notepad"
    # An app the catalog does not know never becomes a launch.
    assert sp.compile_skill_workflow(opener, "windows", {"app": "zzz"}, resolvers={"app": lambda raw: None}) is None


def test_the_service_hands_its_real_app_catalog_to_the_compiler():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    call = src[src.index("_skill_wf = _skill_packs.compile_for_goal("):]
    call = call[:call.index(")\n")]
    assert 'resolvers={"app": resolve_app_alias}' in call


def test_compile_for_goal_refuses_a_skill_whose_tools_this_host_lacks():
    wf = sp.compile_for_goal("open notepad", SKILLS, "windows", host_tools_set={"run_script"}, resolvers=RESOLVERS)
    assert wf is None, "app_launch is not in the host tool set, so the skill must not compile"
    wf = sp.compile_for_goal("open notepad", SKILLS, "windows",
                             host_tools_set={"app_launch", "window_wait", "active_window_read", "run_script"}, resolvers=RESOLVERS)
    assert wf and wf["skill"] == "open_app"


def test_close_app_asks_with_the_apps_name_and_the_mcp_door_refuses_it():
    hit = sp.match_skill("close notepad", SKILLS)
    assert hit and hit["skill"].name == "close_app"
    wf = sp.compile_skill_workflow(hit["skill"], "windows", hit["slots"], resolvers=RESOLVERS)
    assert wf and wf["requires_confirmation"].startswith("Close Notepad?")
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = src[src.index("async def _run_skill_pack_as_mcp_tool"):]
    fn = fn[:fn.index("\nasync def ")]
    assert "if skill.confirm:" in fn and "cannot run unattended over MCP" in fn


def test_the_stage_asks_through_the_sign_in_door_before_running_a_confirm_skill():
    """One door for every question the owner is asked: the pending-input pop-up the phone already
    polls. The gate sits before execution; a 'no' or silence changes nothing."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = src[src.index("async def wait_for_owner_confirmation("):]
    fn = fn[:fn.index("\nasync def ")]
    assert 'kind="confirm"' in fn and "open_pending_input(" in fn
    assert "pending_input_state(" in fn and "clear_pending_input(" in fn
    assert '"action_needed"' in fn and "notification_send" in fn
    assert "_skill_packs.CONFIRM_TIMEOUT_SECONDS" in fn
    stage = (REPO / "openfist-service" / "fast_path_stage.py").read_text(encoding="utf-8")
    gate = stage.index('workflow.get("requires_confirmation")')
    run = stage.index("await ports.execute(workflow)", gate)
    assert gate < run, "the confirmation gate must sit before the workflow runs"
    between = stage[gate:run]
    assert "ports.wait_for_confirmation(" in between and "Not done:" in between and "record_skill_outcome(" in between
    assert 'if _outcome.kind == "declined":' in src


def test_the_ui_pop_up_renders_a_confirm_question_without_sign_in_wording():
    js = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    # 11bv: the confirm branch is its own function now; the pop-up dispatches to it.
    assert "if (kind === 'confirm') return openConfirmDialog(" in js
    start = js.index("function openConfirmDialog(")
    block = js[start: js.index("return;", start)]
    assert "answerSignIn('continue'" in block and "answerSignIn('abort'" in block
    assert "el.live.hidden = true" in block, "no live browser view for a plain yes/no question"
    assert "sign in" not in block.lower().replace("answersignin", "").replace("signin", "")
    assert "will not change anything until you answer" in block


def test_every_action_skill_in_the_repo_declares_what_it_changes():
    """Anything that is not read-only says so; anything that can lose work asks; every action
    skill answers with what it did, not a success banner."""
    action = [s for s in SKILLS.values() if not s.read_only]
    assert len(action) >= 9, "the action skills went missing"
    stepped = [s for s in SKILLS.values() if s.steps or s.platform_steps]
    assert len(stepped) >= 8, "the tool-step skills went missing"
    for s in action + stepped:
        assert s.render.strip() and "success" not in s.render.lower()
    for s in SKILLS.values():
        if s.name in ("close_app", "kill_process", "empty_recycle_bin"):
            assert s.destructive and s.confirm and not s.read_only, s.name
        if s.name == "lock_screen":
            assert s.confirm and not s.read_only
        if s.name in ("open_app", "focus_window", "open_url", "clipboard_write", "notify"):
            assert not s.read_only and not s.confirm, f"{s.name} is harmless and must not nag"
        if s.name in ("clipboard_read", "list_windows", "what_is_focused", "recent_downloads"):
            assert s.read_only and not s.confirm, s.name


def test_a_tool_step_skill_is_evidence_too_not_just_a_script_with_stdout():
    """Live 2026-09-10: 'what is on my clipboard' ran clipboard_read fine, then the model verifier
    (3 votes, ~10 s) rewrote the rendered answer into prose. Any skill workflow that ran to
    completion is the evidence; stdout is not the gate."""
    stage = (REPO / "openfist-service" / "fast_path_stage.py").read_text(encoding="utf-8")
    fn = stage[stage.index("def skill_evidence_verdict("):]
    fn = fn[:fn.index("\ndef ", 10)]
    assert '"captured": captured' in fn
    assert "if is_skill_workflow(workflow):" in stage and "and _skill_stdout" not in stage


def test_a_captured_list_of_records_renders_as_lines_not_json():
    """Live 2026-09-10: 'what window is active' answered with a JSON blob. Tool payloads are
    records; the owner reads lines."""
    skill = _step_skill(render="Windows:\n{{wins.windows}}")
    ctx = {"wins": {"ok": True, "windows": [{"pid": 1, "process": "Notepad", "title": "Untitled - Notepad", "window_handle": 55},
                                             {"pid": 2, "process": "claude", "title": "Claude", "window_handle": 56}]}}
    text = sp.render_skill_result(skill, ctx, {})
    assert "- Untitled - Notepad (pid: 1, process: Notepad)" in text
    assert "- Claude (pid: 2, process: claude)" in text
    assert "window_handle" not in text and "{" not in text
    focused = SKILLS["what_is_focused"]
    text = sp.render_skill_result(focused, {"active": {"ok": True, "window": {"title": "Claude", "process": "claude", "pid": 9}}}, {})
    assert text == "Active window: **Claude** (claude, pid 9)"



# ---------------------------------------------------------------- §11ag second half: the hand-coded desktop paths are files
def test_the_three_hand_coded_desktop_workflows_are_files_now_and_the_code_is_gone():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    for gone in ("def parse_desktop_open_then_close_goal(", '"workflow": "desktop.open_then_close",\n                "inputs"',
                 'if workflow_name == "desktop.launch_and_verify"', 'if workflow_name == "desktop.open_then_close"',
                 'if workflow_name == "desktop.ensure_app_closed"', '    "desktop.launch_and_verify": {', '    "desktop.open_then_close": {'):
        assert gone not in src, gone
    for name in ("open_app", "open_then_close", "close_app"):
        assert name in SKILLS


def test_open_then_close_closes_only_the_instance_it_launched():
    """The old branch called app_close(app_id), which closes EVERY instance -- on 2026-09-10 that
    took a second Notepad the owner had open. The file captures the launched pid and closes that."""
    skill = SKILLS["open_then_close"]
    hit = sp.match_skill("Open Paint, then close it again", SKILLS)
    assert hit and hit["skill"].name == "open_then_close" and hit["slots"]["app"] == "Paint"
    wf = sp.compile_skill_workflow(skill, "windows", hit["slots"], resolvers=RESOLVERS)
    assert wf and not wf.get("requires_confirmation")
    launch = wf["steps"][0]
    assert launch["tool"] == "app_launch" and launch["capture"]["fields"] == {"launched_pid": "pid"}
    close = next(s for s in wf["steps"] if s["tool"] == "app_close")
    assert close["args"] == {"pid": "{{launched_pid}}"}, "close by the captured pid, never by app_id"
    assert "app_id" not in close["args"]
    text = sp.render_skill_result(skill, {"launched_pid": 4242, "process_state": {"count": 0, "processes": []}}, wf)
    assert "pid 4242" in text and "still running: 0" in text


def test_open_app_takes_the_phrasings_the_deleted_parser_took():
    for phrase in ("run notepad local desktop application", "open notepad in windows", "can you open chrome for me",
                   "open notepad please", "Launch Calculator."):
        hit = sp.match_skill(phrase, SKILLS)
        assert hit and hit["skill"].name == "open_app", phrase
    # ...but not a sentence that goes on to type: that is the open-and-type path's.
    assert sp.match_skill("open notepad and type hello", SKILLS) is None
    assert sp.match_skill("open notepad and write a poem", SKILLS) is None


def test_close_app_takes_the_ensure_closed_phrasings_and_still_asks():
    for phrase in ("make sure notepad is closed", "ensure paint is not running", "notepad is not running"):
        hit = sp.match_skill(phrase, SKILLS)
        assert hit and hit["skill"].name == "close_app", phrase
        wf = sp.compile_skill_workflow(hit["skill"], "windows", hit["slots"], resolvers=RESOLVERS)
        assert wf and wf["requires_confirmation"]
    assert sp.match_skill("is ollama running", SKILLS) is None      # 10bm NL2: a yes or a no, never a process listing (everyday)
