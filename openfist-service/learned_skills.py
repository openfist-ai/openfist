"""Learned skills: verified runs compiled into executable, parameterised fast-path workflows.

Phase 5 of PLAN.md. The old "promoted skill" was a string of tool names stored in memory; nothing could
execute it. A learned skill is a real workflow (the same shape `execute_host_fast_path_workflow` runs) with:

  * a goal template + regex whose capture groups are the *slots* (text that was typed, a path, an app),
  * the successful tool steps of the run with those slots substituted (observation-only steps dropped,
    ui_set_value re-anchored on the element's name instead of a snapshot-local id),
  * postconditions derived from the run (process running, text visible, file contains), checked with
    real tools after the steps ran — a skill that no longer produces its end state is a failure and the
    orchestrator falls back to the planner,
  * a reliability record (uses / successes / consecutive failures) that gates reuse and auto-disables.

Nothing here talks to a model. Matching is a regex on the normalised goal (exact structure, free slots);
fuzzy/embedding retrieval can be layered on later without changing the schema.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sqlite_conn
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_LOCK = threading.Lock()

OBSERVATION_TOOLS = {
    "screenshot", "screenshot_marks", "screen_capture", "observe_state", "window_list", "process_list",
    "clipboard_read", "active_window_read", "ui_tree", "ui_find", "ui_wait_change", "browser_accessibility",
    "target_discover", "window_wait", "folder_list",
}
# args whose string values are candidate slots (must appear verbatim in the goal)
# (app_id / element names are deliberately NOT slots: a different app is a different procedure)
SLOT_ARG_KEYS = ("text", "content", "path", "url", "query", "value", "keys")
MAX_STEPS = 12
MIN_RELIABILITY = float(os.getenv("OPENFIST_LEARNED_SKILLS_MIN_RELIABILITY", "0.5") or 0.5)
MAX_CONSECUTIVE_FAILURES = int(os.getenv("OPENFIST_LEARNED_SKILLS_MAX_CONSECUTIVE_FAILURES", "3") or 3)


# --------------------------------------------------------------------------- storage
def _db_path() -> Path:
    return Path(os.getenv("OPENFIST_MEMORY_DB", "/data/openfist.db")).resolve()


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite_conn.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_tables() -> None:
    with _LOCK, _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS learned_skills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                task_class TEXT NOT NULL DEFAULT 'general',
                goal_template TEXT NOT NULL,
                goal_regex TEXT NOT NULL UNIQUE,
                example_goal TEXT NOT NULL,
                slots_json TEXT NOT NULL DEFAULT '[]',
                steps_json TEXT NOT NULL,
                postconditions_json TEXT NOT NULL DEFAULT '[]',
                source_run_id TEXT,
                created_at REAL NOT NULL,
                last_used_at REAL,
                uses INTEGER NOT NULL DEFAULT 0,
                successes INTEGER NOT NULL DEFAULT 0,
                failures INTEGER NOT NULL DEFAULT 0,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_error TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_learned_skills_enabled ON learned_skills(enabled)")


def _row_to_skill(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    for key in ("slots_json", "steps_json", "postconditions_json"):
        try:
            d[key[:-5]] = json.loads(d.pop(key) or "[]")
        except (TypeError, ValueError):
            d[key[:-5]] = []
    uses, succ = int(d.get("uses") or 0), int(d.get("successes") or 0)
    d["reliability"] = round((succ + 1) / (uses + 2), 3)   # Laplace-smoothed; a fresh skill starts at 0.5
    return d


def list_skills(include_disabled: bool = True) -> List[Dict[str, Any]]:
    ensure_tables()
    with _LOCK, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM learned_skills" + ("" if include_disabled else " WHERE enabled = 1") + " ORDER BY id DESC"
        ).fetchall()
    return [_row_to_skill(r) for r in rows]


def get_skill(skill_id: int) -> Optional[Dict[str, Any]]:
    ensure_tables()
    with _LOCK, _connect() as conn:
        row = conn.execute("SELECT * FROM learned_skills WHERE id = ?", (int(skill_id),)).fetchone()
    return _row_to_skill(row) if row else None


def delete_skill(skill_id: int) -> bool:
    ensure_tables()
    with _LOCK, _connect() as conn:
        cur = conn.execute("DELETE FROM learned_skills WHERE id = ?", (int(skill_id),))
    return cur.rowcount > 0


def clear_all() -> int:
    """Remove every learned skill (tests, or a user 'forget everything')."""
    ensure_tables()
    with _LOCK, _connect() as conn:
        cur = conn.execute("DELETE FROM learned_skills")
    return cur.rowcount


def set_enabled(skill_id: int, enabled: bool) -> bool:
    ensure_tables()
    with _LOCK, _connect() as conn:
        if enabled:
            # a manual re-enable is "give it another chance": the failure streak that disabled it is forgiven
            cur = conn.execute(
                "UPDATE learned_skills SET enabled = 1, consecutive_failures = 0, uses = successes, failures = 0 WHERE id = ?",
                (int(skill_id),),
            )
        else:
            cur = conn.execute("UPDATE learned_skills SET enabled = 0 WHERE id = ?", (int(skill_id),))
    return cur.rowcount > 0


def record_outcome(skill_id: int, success: bool, error: str = "") -> Dict[str, Any]:
    ensure_tables()
    now = time.time()
    with _LOCK, _connect() as conn:
        if success:
            conn.execute(
                "UPDATE learned_skills SET uses = uses + 1, successes = successes + 1, consecutive_failures = 0, "
                "last_used_at = ?, last_error = NULL WHERE id = ?",
                (now, int(skill_id)),
            )
        else:
            conn.execute(
                "UPDATE learned_skills SET uses = uses + 1, failures = failures + 1, consecutive_failures = consecutive_failures + 1, "
                "last_used_at = ?, last_error = ? WHERE id = ?",
                (now, str(error or "")[:500], int(skill_id)),
            )
            conn.execute(
                "UPDATE learned_skills SET enabled = 0 WHERE id = ? AND consecutive_failures >= ?",
                (int(skill_id), MAX_CONSECUTIVE_FAILURES),
            )
        row = conn.execute("SELECT * FROM learned_skills WHERE id = ?", (int(skill_id),)).fetchone()
    return _row_to_skill(row) if row else {}


# --------------------------------------------------------------------------- compilation
def _normalize_goal(goal: str) -> str:
    return re.sub(r"\s+", " ", str(goal or "")).strip()


def _slot_name(arg_key: str, taken: Dict[str, int]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", str(arg_key or "value").lower()).strip("_") or "value"
    taken[base] = taken.get(base, 0) + 1
    return f"{base}_{taken[base]}"


def extract_slots(goal: str, steps: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Find argument values that occur verbatim in the goal and turn them into {{slots}}.

    Returns (slots, templated_steps). A slot is {"name", "example", "arg_key"}. Values are matched
    case-insensitively; a trailing newline on the value (append mode) is kept outside the slot."""
    norm_goal = _normalize_goal(goal)
    slots: List[Dict[str, Any]] = []
    taken: Dict[str, int] = {}
    value_to_slot: Dict[str, str] = {}
    out_steps: List[Dict[str, Any]] = []

    def slot_for(value: str, arg_key: str) -> Optional[str]:
        core = value.rstrip("\r\n")
        if len(core) < 2 or not core.strip():
            return None
        if core.lower() in value_to_slot:
            return value_to_slot[core.lower()]
        idx = norm_goal.lower().find(core.lower())
        if idx < 0:
            return None
        # word-ish boundaries: don't slot "ban" out of "banana"
        before = norm_goal[idx - 1] if idx > 0 else " "
        after = norm_goal[idx + len(core)] if idx + len(core) < len(norm_goal) else " "
        if before.isalnum() or after.isalnum():
            return None
        name = _slot_name(arg_key, taken)
        slots.append({"name": name, "example": norm_goal[idx: idx + len(core)], "arg_key": arg_key})
        value_to_slot[core.lower()] = name
        return name

    for step in steps:
        step_copy = json.loads(json.dumps(step))
        args = step_copy.get("args") if isinstance(step_copy.get("args"), dict) else {}
        for key in list(args.keys()):
            value = args[key]
            if key in SLOT_ARG_KEYS and isinstance(value, str):
                name = slot_for(value, key)
                if name:
                    suffix = value[len(value.rstrip("\r\n")):]
                    args[key] = "{{" + name + "}}" + suffix
        out_steps.append(step_copy)
    return slots, out_steps


def build_goal_template(goal: str, slots: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Return (template, regex). Longer examples are replaced first so nested values don't collide."""
    norm_goal = _normalize_goal(goal)
    template = norm_goal
    for slot in sorted(slots, key=lambda s: -len(str(s.get("example") or ""))):
        example = str(slot.get("example") or "")
        if not example:
            continue
        pattern = re.compile(re.escape(example), re.IGNORECASE)
        template = pattern.sub("{{" + slot["name"] + "}}", template, count=1)
    parts = re.split(r"(\{\{[a-z0-9_]+\}\})", template)
    regex_parts: List[str] = []
    for part in parts:
        if not part:
            continue
        m = re.fullmatch(r"\{\{([a-z0-9_]+)\}\}", part)
        if m:
            regex_parts.append(f"(?P<{m.group(1)}>.+?)")
            continue
        # literal text: tokens joined by any whitespace run; punctuation between tokens stays literal,
        # trailing sentence punctuation is optional (handled by the anchor below)
        tokens = part.strip().split()
        if not tokens:
            regex_parts.append(r"\s+")
            continue
        lead = r"\s+" if part[0].isspace() else ""
        trail = r"\s+" if part[-1].isspace() else ""
        body = r"\s+".join(re.escape(t) for t in tokens)
        regex_parts.append(lead + body + trail)
    regex = r"^\s*" + "".join(regex_parts) + r"\s*[.!?]*\s*$"
    return template, regex


def _steps_from_trace(trace: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Successful mutating tool steps in order; ui_set_value re-anchored on the element name."""
    steps: List[Dict[str, Any]] = []
    for item in trace:
        if not isinstance(item, dict) or item.get("action") != "run_tool":
            continue
        tool = str(item.get("tool") or "").strip().lower()
        result = item.get("tool_result") if isinstance(item.get("tool_result"), dict) else {}
        if not tool or not bool(result.get("ok", False)) or tool in OBSERVATION_TOOLS:
            continue
        args = dict(item.get("args") or {}) if isinstance(item.get("args"), dict) else {}
        # never persist run-specific ids
        for volatile in ("session_id", "target_pid", "snapshot_id", "window_handle", "pid"):
            args.pop(volatile, None)
        if tool == "browser_session_open":
            steps.append({"tool": tool, "args": args, "capture": {"session_id": "browser_session_id"}})
            continue
        if tool == "browser_open":
            continue   # opens the user's default browser window; it is not part of a session workflow
        if tool.startswith("browser_"):
            args["session_id"] = "{{browser_session_id}}"
        if tool in {"browser_extract", "file_read", "active_window_read"}:
            steps.append({"tool": tool, "args": args, "capture": {"read_back_key": f"answer_{len(steps)}"}})
            continue
        if tool == "ui_set_value":
            payload = result.get("result") if isinstance(result.get("result"), dict) else result
            element = payload.get("element") if isinstance(payload.get("element"), dict) else {}
            name = str(element.get("name") or "").strip()
            etype = str(element.get("type") or "").strip()
            if name or etype:
                find_args: Dict[str, Any] = {}
                if name:
                    find_args["name"] = name
                if etype:
                    find_args["type"] = etype
                steps.append({"tool": "ui_find", "args": find_args, "capture": {"fields": {"ui_target_id": "matches.0.id"}}})
                args["id"] = "{{ui_target_id}}"
        steps.append({"tool": tool, "args": args})
    return steps


def _postconditions_from_steps(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    pcs: List[Dict[str, Any]] = []
    for step in steps:
        tool = str(step.get("tool") or "")
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        if tool == "app_launch" and args.get("app_id"):
            pcs.append({"type": "process_running", "name": str(args["app_id"])})
        elif tool in {"ui_set_value", "text_insert", "keyboard_type"} and str(args.get("text") or "").strip():
            pcs.append({"type": "window_text_contains", "text": str(args["text"]).rstrip("\r\n")})
        elif tool in {"file_create", "file_update"} and args.get("path"):
            pcs.append({"type": "file_contains", "path": str(args["path"]), "text": str(args.get("content") or "").rstrip("\r\n")})
        elif tool == "app_close" and args.get("app_id"):
            pcs.append({"type": "process_not_running", "name": str(args["app_id"])})
    # an app_close after an app_launch of the same app supersedes the running check
    closed = {pc["name"] for pc in pcs if pc["type"] == "process_not_running"}
    return [pc for pc in pcs if not (pc["type"] == "process_running" and pc["name"] in closed)]


MESSY_TRACE_ACTIONS = {
    "alignment_guard_block", "action_dedup_block", "dead_end_detected", "desktop_respond_guard", "invalid_tool_name",
    "verifier_retry", "recycle_and_retry", "expectation_unmet",
}


def run_is_clean(trace: List[Dict[str, Any]]) -> Tuple[bool, str]:
    """Only tidy runs are teachers: no blocked/duplicate/dead-end actions and no failed tool call.
    (The 2 Sept bench learned 'open Paint then close it' from a run that never closed Paint — the
    verifier had accepted a messy run.)"""
    for item in trace:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "")
        if action in MESSY_TRACE_ACTIONS:
            return False, action
        if action == "run_tool":
            result = item.get("tool_result") if isinstance(item.get("tool_result"), dict) else {}
            if not bool(result.get("ok", False)):
                return False, f"failed {item.get('tool')}"
    return True, ""


def goal_requires_close(goal: str) -> bool:
    return bool(re.search(r"\b(?:close|quit|exit|terminate|kill)\b", str(goal or "").lower()))


# 11ce.4 (2026-09-28, the first nightly bench): skill #3 had been learned from a run of "Create a folder X with two
# files inside it: a.txt containing 'alpha' and b.txt containing 'beta'" whose one step was file_create(path=X,
# content='beta') -- it made a FILE named X. The run's own postcondition ("X contains 'beta'") held, so the run was
# "verified", the skill was learned, and every replay since produced the same wrong file and called it done. A run
# may teach a skill only when its steps touched every artifact the goal names: each file name and each quoted
# literal in the goal must appear in the steps' arguments. The goal is the specification; a run that ignored part
# of it did not do it, whatever its own checks said.
_GOAL_FILENAME_RE = re.compile(r"(?<![\w/\\.:-])([A-Za-z0-9_\-]+\.[A-Za-z0-9]{1,5})(?![\w/\\.-])")
_GOAL_QUOTED_RE = re.compile(r"[\'\"\u2018\u2019\u201c\u201d]([^\'\"\u2018\u2019\u201c\u201d]{1,200})[\'\"\u2018\u2019\u201c\u201d]")
_GOAL_ARTIFACT_STOP = {"e.g.", "i.e.", "etc.", "vs.", "a.m.", "p.m."}


def goal_artifacts(goal: str) -> List[str]:
    """The file names and quoted literals a goal names -- what any run of it must have touched."""
    text = str(goal or "")
    out: List[str] = []
    for m in _GOAL_FILENAME_RE.finditer(text):
        name = m.group(1)
        if name.lower() not in _GOAL_ARTIFACT_STOP and not name[0].isdigit() and name.lower() not in out:
            out.append(name.lower())
    for m in _GOAL_QUOTED_RE.finditer(text):
        lit = m.group(1).strip()
        if lit and lit.lower() not in out:
            out.append(lit.lower())
    return out


def missing_goal_artifacts(goal: str, steps: List[Dict[str, Any]]) -> List[str]:
    """Artifacts the goal names that no step's arguments mention."""
    blob = json.dumps([s.get("args") for s in steps if isinstance(s, dict)], ensure_ascii=False).lower()
    return [a for a in goal_artifacts(goal) if a not in blob]


# 11dm.2 (2026-10-21, the bench on the new brain): four skills learned on 2 Sept under older rules were still enabled and
# took the bench's goals away from the planner -- "Open Paint, then close it again" replayed one app_launch, "write the
# word banana ... use Notepad" replayed one app_launch and typed nothing, and two browser goals replayed browser_open
# (the user's own browser window, no longer a learnable step) and answered "Opened <url> in the browser." The rules a
# run must pass to teach a skill are the same rules a stored skill must pass to be used: a skill that would not be
# learned today is retired (disabled, with the reason as its last error) the first time it is matched.
CLOSE_TOOLS = {"app_close", "process_kill", "browser_close"}
TEXT_TOOLS = {"ui_set_value", "text_insert", "keyboard_type", "file_create", "file_update", "run_script", "clipboard_write"}
RETIRED_STEP_TOOLS = {"browser_open"}
_TEXT_VERB_RE = re.compile(r"\b(?:type|write|paste)\b", re.IGNORECASE)


def uncovered_goal_part(goal: str, steps: List[Dict[str, Any]]) -> str:
    """Why these steps do not do this goal ("" when they cover it): what a run must show to teach, and a skill to be used."""
    tools = {str(s.get("tool") or "") for s in steps if isinstance(s, dict)}
    if tools & RETIRED_STEP_TOOLS:
        return "a step that is no longer learned: " + ", ".join(sorted(tools & RETIRED_STEP_TOOLS))
    if goal_requires_close(goal) and not tools & CLOSE_TOOLS:
        return "the goal closes something and the steps never do"
    if _TEXT_VERB_RE.search(str(goal or "")) and not tools & TEXT_TOOLS:
        return "the goal writes text and the steps never do"
    missing = missing_goal_artifacts(goal, steps)
    if missing:
        return "the steps never touch " + ", ".join(missing[:3])
    return ""


def skill_gap(skill: Dict[str, Any]) -> str:
    """uncovered_goal_part for a stored skill, on its own demonstration (slots filled with their examples)."""
    examples = {str(s.get("name")): str(s.get("example") or "") for s in (skill.get("slots") or []) if isinstance(s, dict)}
    steps = _render(skill.get("steps") or [], examples)
    return uncovered_goal_part(str(skill.get("example_goal") or ""), steps if isinstance(steps, list) else [])


def retire_skill(skill_id: int, reason: str) -> None:
    ensure_tables()
    with _LOCK, _connect() as conn:
        conn.execute("UPDATE learned_skills SET enabled = 0, last_error = ? WHERE id = ?", (("retired: " + str(reason))[:500], int(skill_id)))


def usable_skills() -> List[Dict[str, Any]]:
    """Enabled skills that still pass today's learning rules; the others are retired on the way past."""
    out: List[Dict[str, Any]] = []
    for skill in list_skills(include_disabled=False):
        gap = skill_gap(skill)
        if gap:
            retire_skill(int(skill["id"]), gap)
            continue
        out.append(skill)
    return out


def compile_skill(goal: str, trace: List[Dict[str, Any]], task_class: str = "general", run_id: str = "") -> Optional[Dict[str, Any]]:
    """Turn a verified run into a skill dict (not yet stored). None when the run is not worth keeping."""
    # a failed fast path / skill replay before the planner took over is not the planner's fault
    cut = max((i for i, t in enumerate(trace) if isinstance(t, dict) and t.get("action") == "host_fast_path"), default=-1)
    trace = trace[cut + 1:]
    clean, _why = run_is_clean(trace)
    if not clean:
        return None
    steps = _steps_from_trace(trace)
    if not steps or len(steps) > MAX_STEPS:
        return None
    if all(str(s.get("tool")) in OBSERVATION_TOOLS for s in steps):
        return None
    if uncovered_goal_part(goal, steps):         # 11ce.4 / 11dm.2: the run skipped part of what the goal asked for
        return None
    slots, templated_steps = extract_slots(goal, steps)
    template, regex = build_goal_template(goal, slots)
    try:
        compiled = re.compile(regex, re.IGNORECASE)
        m = compiled.match(_normalize_goal(goal))
        if not m:
            return None
        for slot in slots:  # the template must round-trip on its own example
            if m.group(slot["name"]).strip().lower() != str(slot["example"]).strip().lower():
                return None
    except re.error:
        return None
    postconditions = _postconditions_from_steps(templated_steps)
    tools = [str(s.get("tool")) for s in templated_steps if not str(s.get("tool")).startswith("__")]
    name = " -> ".join(dict.fromkeys(tools))[:120] or "skill"
    return {
        "name": name,
        "task_class": str(task_class or "general"),
        "goal_template": template,
        "goal_regex": regex,
        "example_goal": _normalize_goal(goal),
        "slots": slots,
        "steps": templated_steps,
        "postconditions": postconditions,
        "source_run_id": str(run_id or ""),
    }


def save_skill(skill: Dict[str, Any]) -> Optional[int]:
    """Insert (or refresh the steps of) a skill; returns its id."""
    ensure_tables()
    with _LOCK, _connect() as conn:
        existing = conn.execute("SELECT id FROM learned_skills WHERE goal_regex = ?", (skill["goal_regex"],)).fetchone()
        if existing:
            conn.execute(
                "UPDATE learned_skills SET steps_json = ?, postconditions_json = ?, slots_json = ?, enabled = 1, "
                "consecutive_failures = 0, source_run_id = ? WHERE id = ?",
                (json.dumps(skill["steps"]), json.dumps(skill["postconditions"]), json.dumps(skill["slots"]),
                 skill.get("source_run_id") or "", int(existing["id"])),
            )
            return int(existing["id"])
        cur = conn.execute(
            "INSERT INTO learned_skills (name, task_class, goal_template, goal_regex, example_goal, slots_json, steps_json, "
            "postconditions_json, source_run_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (skill["name"], skill["task_class"], skill["goal_template"], skill["goal_regex"], skill["example_goal"],
             json.dumps(skill["slots"]), json.dumps(skill["steps"]), json.dumps(skill["postconditions"]),
             skill.get("source_run_id") or "", time.time()),
        )
        return int(cur.lastrowid)


_UPDATABLE = {"name": "name", "task_class": "task_class", "goal_template": "goal_template", "goal_regex": "goal_regex",
              "example_goal": "example_goal", "slots": "slots_json", "steps": "steps_json", "postconditions": "postconditions_json"}


def update_skill(skill_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
    """11cq: change a skill in place (its steps, slots, trigger or name) and return it. The reliability record stays --
    the owner edited what it does, not how well it has done. Raises ValueError when the new trigger phrase is taken."""
    sets, values = [], []
    for key, value in fields.items():
        if key not in _UPDATABLE:
            raise KeyError(key)
        sets.append(f"{_UPDATABLE[key]} = ?")
        values.append(json.dumps(value) if _UPDATABLE[key].endswith("_json") else value)
    if not sets:
        return get_skill(int(skill_id))
    ensure_tables()
    try:
        with _LOCK, _connect() as conn:
            if "name" in fields:
                taken = conn.execute("SELECT id FROM learned_skills WHERE lower(name) = lower(?) AND id != ?", (str(fields["name"]), int(skill_id))).fetchone()
                if taken:
                    raise sqlite3.IntegrityError("name")
            conn.execute(f"UPDATE learned_skills SET {', '.join(sets)} WHERE id = ?", (*values, int(skill_id)))
    except sqlite3.IntegrityError as exc:
        raise ValueError("another skill already answers to that name") from exc
    return get_skill(int(skill_id))


def learn_from_run(goal: str, trace: List[Dict[str, Any]], task_class: str = "general", run_id: str = "") -> Optional[Dict[str, Any]]:
    skill = compile_skill(goal, trace, task_class=task_class, run_id=run_id)
    if not skill:
        return None
    skill_id = save_skill(skill)
    if skill_id is None:
        return None
    skill["id"] = skill_id
    return skill


def answer_from_context(context: Dict[str, Any]) -> str:
    """Text the replay produced (page extract, file content, window text) for the final response."""
    parts: List[str] = []
    for key in sorted(k for k in context if str(k).startswith("answer_")):
        payload = context.get(key)
        if not isinstance(payload, dict):
            continue
        doc = payload.get("document") if isinstance(payload.get("document"), dict) else {}
        title = str(payload.get("title") or doc.get("title") or "").strip()
        value = payload.get("value")
        text = str(payload.get("text") or payload.get("content") or (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False) if value else "") or "").strip()
        if title:
            parts.append(f"Page title: {title}")
        if text:
            parts.append(text[:1500])
    return "\n\n".join(parts)


# --------------------------------------------------------------------------- matching + rendering
def match_skill(goal: str) -> Optional[Dict[str, Any]]:
    """Best enabled skill whose goal regex matches; returns {"skill", "slot_values"} or None."""
    norm = _normalize_goal(goal)
    if not norm:
        return None
    best: Optional[Tuple[float, int, Dict[str, Any], Dict[str, str]]] = None
    for skill in usable_skills():
        if skill["reliability"] < MIN_RELIABILITY or int(skill.get("consecutive_failures") or 0) >= MAX_CONSECUTIVE_FAILURES:
            continue
        try:
            m = re.compile(skill["goal_regex"], re.IGNORECASE).match(norm)
        except re.error:
            continue
        if not m:
            continue
        values = {k: (v or "").strip() for k, v in m.groupdict().items()}
        defaults = {str(s.get("name")): str(s.get("example") or "") for s in (skill.get("slots") or []) if isinstance(s, dict)}
        values = {k: (v or defaults.get(k, "")) for k, v in values.items()}     # 11ci: a recorded skill's demonstration is the default
        if any(not v for v in values.values()):
            continue
        literal_len = len(re.sub(r"\{\{[a-z0-9_]+\}\}", "", skill["goal_template"]))
        key = (skill["reliability"], literal_len)
        if best is None or key > (best[0], best[1]):
            best = (skill["reliability"], literal_len, skill, values)
    if best is None:
        return None
    return {"skill": best[2], "slot_values": best[3]}


_STOP = {"the", "a", "an", "and", "then", "to", "in", "of", "it", "please", "exactly", "me", "my", "with", "for", "on"}


def _tokens(text: str) -> set:
    return {t for t in re.findall(r"[a-z0-9]+", str(text or "").lower()) if t not in _STOP}


def fuzzy_candidates(goal: str, min_similarity: float = 0.6, limit: int = 3) -> List[Dict[str, Any]]:
    """Skills whose template *literal* tokens overlap the goal (Jaccard) — used when no regex matched.
    The caller fills the slots with a small model and verifies every value occurs verbatim in the goal."""
    goal_tokens = _tokens(goal)
    if not goal_tokens:
        return []
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for skill in usable_skills():
        if skill["reliability"] < MIN_RELIABILITY:
            continue
        literal = re.sub(r"\{\{[a-z0-9_]+\}\}", " ", skill["goal_template"])
        lit_tokens = _tokens(literal)
        if not lit_tokens:
            continue
        sim = len(goal_tokens & lit_tokens) / float(len(goal_tokens | lit_tokens))
        # every literal token of the template should be present: "open notepad" vs "open paint" must not pair
        coverage = len(goal_tokens & lit_tokens) / float(len(lit_tokens))
        if sim >= min_similarity and coverage >= 0.8:
            scored.append((sim, skill))
    scored.sort(key=lambda x: (-x[0], -x[1]["reliability"]))
    return [{"skill": sk, "similarity": round(sim, 3)} for sim, sk in scored[:limit]]


def verify_slot_values(goal: str, skill: Dict[str, Any], values: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """A model-filled slot set is only trusted when every value is a verbatim substring of the goal."""
    norm = _normalize_goal(goal).lower()
    out: Dict[str, str] = {}
    for slot in skill.get("slots") or []:
        name = slot["name"]
        value = str((values or {}).get(name) or "").strip()
        if not value or value.lower() not in norm:
            return None
        out[name] = value
    return out


def _render(value: Any, slot_values: Dict[str, str]) -> Any:
    if isinstance(value, str):
        out = value
        for k, v in slot_values.items():
            out = out.replace("{{" + k + "}}", v)
        return out
    if isinstance(value, list):
        return [_render(v, slot_values) for v in value]
    if isinstance(value, dict):
        return {k: _render(v, slot_values) for k, v in value.items()}
    return value


def postcondition_probe_steps(postconditions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Observation steps whose results let evaluate_postconditions decide, captured under pc_<i>."""
    steps: List[Dict[str, Any]] = []
    need_window_text = False
    for i, pc in enumerate(postconditions):
        t = pc.get("type")
        if t in {"process_running", "process_not_running"}:
            steps.append({"tool": "process_list", "args": {"filter": pc["name"]}, "capture": {"read_back_key": f"pc_{i}"}, "optional": True})
        elif t == "file_contains":
            steps.append({"tool": "file_read", "args": {"path": pc["path"]}, "capture": {"read_back_key": f"pc_{i}"}, "optional": True})
        elif t == "window_text_contains":
            need_window_text = True
    if need_window_text:
        steps.append({"tool": "ui_tree", "args": {}, "capture": {"read_back_key": "pc_ui_tree"}, "optional": True})
        steps.append({"tool": "active_window_read", "args": {"capture_text": True}, "capture": {"read_back_key": "pc_window_text"}, "optional": True})
    return steps


def _process_names(payload: Any) -> List[str]:
    rows = payload.get("processes") if isinstance(payload, dict) else None
    out = []
    for r in rows or []:
        if isinstance(r, dict):
            out.append(str(r.get("name") or r.get("process_name") or r.get("process") or "").lower().removesuffix(".exe"))
    return out


def _window_text_corpus(context: Dict[str, Any]) -> str:
    parts: List[str] = []
    tree = context.get("pc_ui_tree")
    if isinstance(tree, dict):
        for node in tree.get("nodes") or []:
            if isinstance(node, dict):
                parts.append(str(node.get("value") or ""))
                parts.append(str(node.get("name") or ""))
        parts.append(json.dumps(tree.get("window") or {}))
    wt = context.get("pc_window_text")
    if isinstance(wt, dict):
        parts.append(str(wt.get("text") or ""))
        parts.append(str(wt.get("title") or ""))
    return "\n".join(parts).lower()


def evaluate_postconditions(postconditions: List[Dict[str, Any]], context: Dict[str, Any]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for i, pc in enumerate(postconditions):
        t = pc.get("type")
        ok, detail = False, ""
        if t in {"process_running", "process_not_running"}:
            names = _process_names(context.get(f"pc_{i}"))
            wanted = str(pc["name"]).lower().removesuffix(".exe")
            aliases = {wanted, {"paint": "mspaint", "calculator": "calc", "wordpad": "wordpad"}.get(wanted, wanted), "calculatorapp" if wanted in {"calc", "calculator"} else wanted}
            running = any(n in aliases or any(a in n for a in aliases) for n in names)
            ok = running if t == "process_running" else not running
            detail = f"{pc['name']} {'running' if running else 'not running'}"
        elif t == "file_contains":
            payload = context.get(f"pc_{i}")
            content = str(payload.get("content") or "") if isinstance(payload, dict) else ""
            ok = str(pc.get("text") or "") in content
            detail = f"{pc['path']} {'contains' if ok else 'does not contain'} {pc.get('text')!r}"
        elif t == "window_text_contains":
            corpus = _window_text_corpus(context)
            ok = str(pc.get("text") or "").lower() in corpus
            detail = f"window text {'contains' if ok else 'does not contain'} {pc.get('text')!r}"
        else:
            ok, detail = True, f"unknown postcondition {t} (skipped)"
        results.append({"postcondition": pc, "ok": ok, "detail": detail})
    return results


def render_workflow(match: Dict[str, Any]) -> Dict[str, Any]:
    """A workflow dict in the shape execute_host_fast_path_workflow expects, plus skill metadata."""
    skill = match["skill"]
    values = match["slot_values"]
    steps = _render(skill["steps"], values)
    postconditions = _render(skill["postconditions"], values)
    return {
        "workflow": f"learned.{skill['id']}",
        "learned_skill_id": int(skill["id"]),
        "learned_skill_name": skill["name"],
        "inputs": dict(values),
        "steps": list(steps) + postcondition_probe_steps(postconditions),
        "postconditions": postconditions,
    }
