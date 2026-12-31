"""11bh — splitting openfist_main.py, one seam at a time, with a net under each one.

At 24,108 lines `openfist_main.py` is the first thing a stranger opens and the first reason they
close it. Every review of this project — and every buyer's engineer who ever looks at it — will
flag the single file before anything else. So it gets split. Not in one motion: one self-contained
seam at a time, with `pytest tests/` green after each.

Two rules make that safe, and this file enforces both.

**The names do not move.** Every call site and every test reaches these functions through
`openfist_main`, so each extracted module is re-exported from it. A split that also rewires its
callers is two changes in one commit, and if the suite goes red you cannot tell which half did it.

**The extracted modules never import back.** A module that imports `openfist_main` has not been
extracted; it has been given a second name for the same tangle, and it makes the import graph a
cycle. This is the structural half: a future extraction that reaches back for one convenient
helper fails here rather than quietly re-knotting the thing being undone.

The dependency check is why this file exists at all. `research_routing` imported cleanly and then
raised `NameError: _RESEARCH_QUESTION_REGEX` on its first real call — an import that succeeds
proves nothing about a module that carries its state in module-level constants.
"""
import ast
import importlib.util
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SERVICE = REPO / "openfist-service"
sys.path.insert(0, str(SERVICE))
import openfist_main as mod  # noqa: E402
import answer_formatting  # noqa: E402
import research_routing  # noqa: E402
import env_settings  # noqa: E402
import llm_endpoints  # noqa: E402
import workflow_registry  # noqa: E402
import conversation_context  # noqa: E402
import workflow_context  # noqa: E402
import local_files  # noqa: E402
import document_knowledge  # noqa: E402
import response_gates  # noqa: E402
import credential_gate  # noqa: E402
import job_apply  # noqa: E402
import job_discovery  # noqa: E402
import job_assist  # noqa: E402
import job_outcomes  # noqa: E402
import job_mail  # noqa: E402
import scheduler  # noqa: E402
import ledger  # noqa: E402
import brief  # noqa: E402
import janitor  # noqa: E402
import triggers  # noqa: E402
import netdiag  # noqa: E402
import gpu_courtesy  # noqa: E402
import flightlog  # noqa: E402
import gpu_fit  # noqa: E402
import selfperf  # noqa: E402
import image_requests  # noqa: E402
import reliability  # noqa: E402
import mod_watch  # noqa: E402
import campaigns  # noqa: E402
import recorder  # noqa: E402
import injection_boundary  # noqa: E402
import semantic_index  # noqa: E402
import channel  # noqa: E402
import channel_matrix  # noqa: E402
import cloud_lane  # noqa: E402
import feeds  # noqa: E402
import fleet  # noqa: E402
import catalog_refresh  # noqa: E402
import task_engine  # noqa: E402
import task_tools  # noqa: E402
import tasks  # noqa: E402
import model_residency  # noqa: E402
import activity  # noqa: E402
import confirm_gate  # noqa: E402
import permissions  # noqa: E402
import everyday  # noqa: E402
import office_docs  # noqa: E402
import own_files  # noqa: E402
import own_docs  # noqa: E402
import file_work  # noqa: E402
import own_media  # noqa: E402
import own_sound  # noqa: E402
import own_sheets  # noqa: E402
import own_sheets_worker  # noqa: E402
import sheet_amounts  # noqa: E402
import date_sums  # noqa: E402
import named_files  # noqa: E402
import own_lists  # noqa: E402
import reminders  # noqa: E402
import table_ask  # noqa: E402
import kill_switch  # noqa: E402
import corrections  # noqa: E402
import own_machine  # noqa: E402
import prompt_reuse  # noqa: E402
import verdict_logprob  # noqa: E402
import model_pins  # noqa: E402
import lessons  # noqa: E402
import night_presence  # noqa: E402
import screen_reading  # noqa: E402
import watching  # noqa: E402
import forge_worker  # noqa: E402
import distill  # noqa: E402
import content_find  # noqa: E402
import doc_memory  # noqa: E402
import run_render  # noqa: E402
import intent_alignment  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("*",)

EXTRACTED = {
    "answer_formatting": [
        "_FENCED_SCRIPT_RE", "_SCRIPT_LANG_EXTENSIONS", "_POWERSHELL_LINE_RE",
        "_POWERSHELL_INLINE_RE", "_SHELL_LINE_RE", "_HERE_STRING_OPEN_RE", "_HERE_STRING_CLOSE_RE",
        "_NOT_CODE_SENTINEL", "_here_string_mask", "_code_line_language", "_classify_block",
        "_longest_code_run", "_fence_line_mask", "_absorb_code_left_outside_the_fence",
        "_retag_untagged_fences", "ensure_answer_script_is_fenced", "extract_runnable_script",
    ],
    "research_routing": [
        "_RESEARCH_QUESTION_REGEX", "_RESEARCH_IMPERATIVE_OVERRIDE", "_RESEARCH_BEATS_RECALL",
        "EFFECTFUL_TOOLS", "tool_result_is_progress", "tool_output_digest", "_research_goal_text",
        "_DEFINITIONAL_QUESTION_REGEX", "is_definitional_concept_question",
        "goal_is_research_question", "research_beats_recall", "research_question_core",
        "research_query_variants",
        "_CODE_LANGUAGES", "_CODE_EXAMPLE_REQUEST_REGEX", "_CODE_ARTIFACT_REQUEST_REGEX", "is_code_example_request",
    ],
    "response_gates": ["apply_response_gates"],
    "credential_gate": ["credential_entry_refusal", "site_label"],
    "job_apply": [],
    "job_discovery": [],
    "job_assist": [],
    "job_outcomes": [],
    "job_mail": [],
    "scheduler": [],
    "ledger": [],
    "brief": [],
    "janitor": [],
    "triggers": [],
    "netdiag": [],
    "gpu_courtesy": [],
    "flightlog": [],
    "gpu_fit": [],
    "selfperf": [],
    "image_requests": [],
    "reliability": [],
    "mod_watch": [],
    "campaigns": [],
    "recorder": [],
    "injection_boundary": [],
    "semantic_index": [],
    "channel": [],
    "channel_matrix": [],
    "cloud_lane": [],
    "feeds": [],
    "fleet": [],
    "catalog_refresh": [],
    "task_engine": [],
    "task_tools": [],
    "task_wait": [],
    "fresh_facts": [],
    "research_read": [],
    "code_worker": [],
    "tasks": [],
    "model_residency": [],
    "activity": [],
    "confirm_gate": [],
    "permissions": [],
    "everyday": [],
    "office_docs": [],
    "own_files": [],
    "own_docs": [],
    "file_work": [],
    "own_media": [],
    "own_sound": [],
    "own_sheets": [],
    "own_sheets_worker": [],
    "sheet_amounts": [],
    "date_sums": [],
    "named_files": [],
    "own_lists": [],
    "reminders": [],
    "table_ask": [],
    "kill_switch": [],
    "corrections": [],
    "own_machine": [],
    "prompt_reuse": [],
    "verdict_logprob": [],
    "model_pins": [],
    "lessons": [],
    "night_presence": [],
    "screen_reading": [],
    "watching": [],
    "forge_worker": [],
    "distill": [],
    "content_find": [],
    "doc_memory": [],
    "run_render": ["compose_evidence_backed_response", "attach_trace_alignment_metadata"],
    "intent_alignment": [
        "MEMORY_STOP_WORDS", "tokenize_memory_text", "infer_goal_type", "extract_goal_entity_grounding",
        "build_intent_hypotheses", "select_intent_hypothesis", "evaluate_intent_match",
        "build_capability_preflight_matrix", "evaluate_plan_contract_alignment", "detect_action_context_leak",
        "_BROWSER_OPEN_INTENT_RE", "goal_requests_browser_open",
    ],
    "document_knowledge": [
        "LEARN_VERB_REGEX", "goal_asks_to_learn_folder", "parse_learn_request", "compile_learn_folder",
        "index_document", "search_documents", "documents_context_for", "ingest_matches", "render_learn_answer",
        "DOCUMENT_QUESTION_REGEX",
    ],
    "workflow_context": [
        "render_workflow_template", "extract_quoted_text", "unwrap_runner_tool_payload", "context_path_is_empty",
    ],
    "local_files": [
        "LOCAL_PLACE_REGEX", "goal_names_a_local_place", "goal_asks_to_find_a_file", "names_a_file_on_this_pc", "answer_has_placeholder_path",
        "parse_file_search_request", "compile_local_file_search", "compile_folder_with_files", "deliver_host_file", "render_file_search_answer",
        "workspace_write_base64_port", "delivery_summary", "lookup_evidence_gate",
    ],
    "file_requests": [
        "_TEXT_QUALIFIER_RE", "_FILE_CONTENT_RE", "infer_file_content_from_goal", "strip_text_qualifiers",
        "parse_host_file_crud_goal",
    ],
    "conversation_context": [
        "_CONVERSATIONAL_PATTERNS", "_ACTION_WORDS", "_INTERROGATIVES", "_SMALL_TALK_MAX_WORDS",
        "detect_conversational_goal", "response_echoes_goal", "RECENT_TURNS_LIMIT", "RECENT_TURN_MAX_CHARS",
        "_RESULT_TRAILER_RE", "format_recent_turns", "user_turns_only",
    ],
    "env_settings": [
        "ENV_FILE_PATH", "ENV_KEY_RE", "ENV_SECRET_HINTS", "ENV_MASK", "ENV_PROTECTED_KEYS",
        "ENV_RECREATE_KEYS", "env_key_is_secret", "read_env_file", "write_env_changes",
    ],
    "llm_endpoints": [
        "ollama_runtime_snapshot", "INTERNAL_HOST_NAMES", "is_internal_url", "_LLM_ENDPOINT_STATE", "LLM_ENDPOINT_RECHECK_SECONDS",
        "LLM_ENDPOINT_PROBE_TIMEOUT", "_fallback_endpoint_is_local", "llm_api_candidates", "get_llm_api",
        "runtime_mode", "llm_endpoint_report", "_is_connection_failure",
    ],
    "workflow_registry": [
        "HOST_MANIPULATION_IMPLEMENTED_PHASES", "WINDOWS_COMPANION_RELEASE_STATE",
        "HOST_MANIPULATION_RELEASE_GATE_CONFIG", "HOST_WORKFLOW_REGISTRY",
    ],
}


def _strip_docstrings(text: str) -> str:
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            if (node.body and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)):
                node.body[0].value.value = ""
    return ast.unparse(tree)


def _module(name):
    """By name, derived rather than kept by hand (a hand-kept list stops being true at module N+1)."""
    return sys.modules.get(name) or importlib.import_module(name)


# --------------------------------------------------------------------------- the names do not move

def test_every_extracted_name_is_still_reachable_from_openfist_main():
    for module_name, names in EXTRACTED.items():
        for name in names:
            assert hasattr(mod, name), f"{name} disappeared from openfist_main when it moved"


def test_the_re_export_is_the_same_object_not_a_copy():
    for module_name, names in EXTRACTED.items():
        source = _module(module_name)
        for name in names:
            assert getattr(mod, name) is getattr(source, name), name


# --------------------------------------------------------------------------- no module imports back

def _imported_names(path: Path):
    tree = ast.parse(io.open(path, encoding="utf-8").read())
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found


def test_no_extracted_module_imports_openfist_main():
    for module_name in EXTRACTED:
        imports = _imported_names(SERVICE / f"{module_name}.py")
        assert "openfist_main" not in imports, (
            f"{module_name} imports openfist_main -- that is a cycle, not an extraction")


def test_each_extracted_module_imports_standalone():
    # Separately from the package-level import above: a fresh spec, with nothing else loaded.
    for module_name in EXTRACTED:
        spec = importlib.util.spec_from_file_location(
            f"_solo_{module_name}", SERVICE / f"{module_name}.py")
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)


# --------------------------------------------------------------------------- and it actually runs

def test_no_extracted_module_has_an_undefined_name():
    """The check that caught the real bug.

    research_routing imported fine and then raised NameError on its first call, because the
    regexes it uses were still back in openfist_main. An import that succeeds proves nothing
    about a module whose state lives in module-level constants.
    """
    import builtins
    for module_name in EXTRACTED:
        path = SERVICE / f"{module_name}.py"
        tree = ast.parse(io.open(path, encoding="utf-8").read())
        defined, local = set(), set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.add(node.name)
            elif isinstance(node, ast.Assign):
                defined |= {t.id for t in node.targets if isinstance(t, ast.Name)}
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                defined |= {(a.asname or a.name).split(".")[0] for a in node.names}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):   # a nested def or class names itself
                local.add(node.name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):   # a lambda's parameters are its own too
                args = node.args
                local |= {a.arg for a in list(args.args) + list(args.kwonlyargs)}
                if args.vararg:
                    local.add(args.vararg.arg)
                if args.kwarg:
                    local.add(args.kwarg.arg)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                local.add(node.id)
            elif isinstance(node, ast.comprehension) and isinstance(node.target, ast.Name):
                local.add(node.target.id)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                local.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):   # 11fr: a lazy import inside a function binds its name there
                local |= {(a.asname or a.name).split(".")[0] for a in node.names}
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        missing = sorted(used - defined - local - set(dir(builtins)))
        assert not missing, f"{module_name} references names it does not own: {missing}"


def test_the_extracted_behaviour_still_works_end_to_end():
    out = answer_formatting.ensure_answer_script_is_fenced(
        "Here is the fix:\n\n$p = Get-Process claude\nStop-Process -Id $p.Id\nWrite-Host done\n")
    assert "```powershell" in out

    assert research_routing.goal_is_research_question(
        "In Windows, how do I force a window out of always-on-top?")
    assert research_routing.tool_result_is_progress("app_launch", {"ok": True}, set()) is True


# --------------------------------------------------------------------------- the split cannot reverse

def test_openfist_main_is_smaller_than_it_was():
    # 24,108 lines when the split started. This is a ratchet, not a target: it may only go down.
    total = len(io.open(SERVICE / "openfist_main.py", encoding="utf-8").read().splitlines())
    # Ratchet history: 24,108 -> 23,632 (11bh) -> 23,656 (11bl) -> 23,495 (11bn: two more seams,
    # cut the same day the failover code pushed the count over the previous mark) -> 23,438 (11et.5: the research
    # lane's page reader moved to research_read.py) -> 22,933 (2026-12-08: the intent and plan-contract checks moved
    # to intent_alignment.py; the mark is set ~65 lines above it so the Claude Code and self-improvement hooks fit).
    assert total < 23_000, f"openfist_main.py is {total} lines; the split is meant to shrink it"


def test_each_extracted_module_is_small_enough_to_read():
    for module_name in EXTRACTED:
        total = len(io.open(SERVICE / f"{module_name}.py", encoding="utf-8").read().splitlines())
        assert total < 1_000, f"{module_name}.py is {total} lines -- that is a new monolith"


# --------------------------------------------------------------------------- a split deploy is visible

def test_the_build_fingerprint_covers_the_extracted_modules():
    """11bh. Before the split, digesting openfist_main.py WAS digesting the service. Now a deploy
    that copies the main file and forgets its siblings would report a moved fingerprint while
    running half the old code — the stale-build problem 11az exists to kill, reintroduced by the
    fix to a different one."""
    modules = mod.BUILD_FINGERPRINT.get("modules")
    assert modules and modules["count"] >= 2
    assert len(modules["sha256"]) == 64


def test_the_module_digest_moves_when_an_extracted_module_changes():
    import hashlib
    source = SERVICE / "openfist_main.py"
    entries = [p.name + ":" + hashlib.sha256(p.read_bytes()).hexdigest()
               for p in mod._local_module_paths(source)]
    baseline = hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()
    assert baseline == mod.BUILD_FINGERPRINT["modules"]["sha256"]
    entries[0] += "x"
    assert hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest() != baseline


def test_both_extracted_modules_are_in_the_digest():
    names = [p.name for p in mod._local_module_paths(SERVICE / "openfist_main.py")]
    for module_name in EXTRACTED:
        assert f"{module_name}.py" in names, module_name


def test_the_module_list_is_derived_not_maintained():
    # A hand-kept list is an audit: it stops being true at module N+1. Both sides parse the same
    # source for its imports instead.
    comparator = io.open(REPO / "scripts" / "which-build.py", encoding="utf-8").read()
    assert "def local_module_paths(" in comparator
    assert "import|from" in comparator


def test_the_comparator_still_agrees_with_the_service():
    spec = importlib.util.spec_from_file_location("which_build_11bh", REPO / "scripts" / "which-build.py")
    comparator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(comparator)
    disk = comparator.repo_fingerprint()
    assert disk["modules"]["sha256"] == mod.BUILD_FINGERPRINT["modules"]["sha256"]
    assert disk["modules"]["count"] == mod.BUILD_FINGERPRINT["modules"]["count"]


def test_every_extracted_module_is_copied_into_the_image():
    # tests/test_learned_routes.py already enforces this for every local import; named here too
    # because it is the specific way this split could ship a container that will not start.
    dockerfile = io.open(SERVICE / "Dockerfile", encoding="utf-8").read()
    for module_name in EXTRACTED:
        assert f"COPY {module_name}.py" in dockerfile, module_name



# --------------------------------------------------------------------------- patches must land where the globals live

def test_no_test_patches_an_extracted_constant_on_openfist_main_alone():
    """The third trap, found on the third seam (11bl).

    `write_env_changes` reads ENV_FILE_PATH from its own module's globals. Two test files set
    `openfist_main.ENV_FILE_PATH = ...` -- which, after the extraction, changed a re-exported name
    and reached nothing: the function kept writing to the real path, and one of the two tests
    failed with PermissionError on /data. Neither the re-export test nor the undefined-name test
    could see it, because both are about the module, not about who patches it.

    So: any test that assigns or setattr()s an extracted constant on openfist_main must ALSO do it
    on the owning module. A patch that lands on the re-export alone is a patch that does nothing.
    """
    import re
    tests_dir = REPO / "tests"
    constants = {name for names in EXTRACTED.values() for name in names if name.isupper() or name.startswith("_") and name.upper() == name}
    offenders = []
    for path in sorted(tests_dir.rglob("test_*.py")):
        if path.name == "test_module_split.py":
            continue                       # this docstring names the pattern; do not match it
        # Code only: a comment or docstring that DESCRIBES the mistake is not an instance of it.
        raw = io.open(path, encoding="utf-8-sig", errors="replace").read()   # some files carry a BOM
        try:
            text = _strip_docstrings(raw)
        except SyntaxError:
            text = raw
        for const in constants:
            patched_on_main = re.search(rf"(?:openfist_main|\bmod|MOD)\s*\.\s*{const}\s*=", text) or \
                              re.search(rf"setattr\(\s*(?:openfist_main|mod|MOD)\s*,\s*['\"]{const}['\"]", text)
            if not patched_on_main:
                continue
            owner = next(m for m, names in EXTRACTED.items() if const in names)
            patched_on_owner = re.search(rf"{owner}\s*\.\s*{const}\s*=", text) or \
                               re.search(rf"setattr\(\s*{owner}\s*,\s*['\"]{const}['\"]", text)
            if not patched_on_owner:
                offenders.append(f"{path.name}: patches openfist_main.{const} but not {owner}.{const}")
    assert not offenders, "\n".join(offenders)
