"""skill_gate.py -- 11fr SI2 (PLAN 10au): any verified multi-step run proposes a skill; the night checks it and
switches it on.

The owner, 2026-12-06: OpenFist should improve itself, and every kept improvement lives outside the model (11fr). A
skill is one: a verified run, kept as a file, routes the same request the next time with no model call. Until now a
skill FILE draft came only from a run that was exactly one host script (11ai), and it waited for his click. Two
changes, his decision of 2026-12-06 (11fr.1: "more autonomous versus dependent on the human"):

1. **Any verified multi-step run proposes a draft.** The learner (`learned_skills.learn_from_run`) already turns a
   verified planner run into a procedure: its steps, the goal's slots as `{{slot}}`, captures between steps.
   `draft_from_learned` writes that procedure as a skill file in `skill-packs/drafts/` (git-ignored: this install's
   own learning). It is read-only only when every step is a reading tool and any script reads only; otherwise it
   asks first (`confirm: true`). A bench run never proposes one (the bench's goals are the exam), and a draft whose
   trigger is already drafted is not written twice.
2. **The night switches a draft on after it checks it** (`gate`, called from the night's read-back in self_loop).
   A draft goes on when: it validates; every tool it uses is one this service may use; its trigger matches its own
   examples and takes nothing that belongs to someone else -- no fixed, regression or held-out bench goal (this
   month's and next), no shipped skill's example, no example of another draft that is on; and, read-only drafts
   only, one run of it succeeds and prints something. A draft that acts is switched on WITHOUT running it unattended
   and always keeps `confirm: true`, so the permission door asks him when it runs (11fr.1). A draft that fails stays
   off with the reason, and is tried again on the next nights (at most MAX_ATTEMPTS).

The gate's verdicts and his own on/off live in one state file beside the drafts (`drafts/.gate`, git-ignored), never
in a draft file itself: a draft that ships in git (the old fonts example) is never edited by the night, so no night
leaves his tree dirty. His word wins over the gate: "turn off the skill <name>" (or the Turn off button) keeps it off
for good, and a later night never turns it back on. Every switch is a ledger line; a night that switched something
on opens a tray note and the brief says it.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import injection_boundary
import learned_skills
import ledger
import skill_packs

STATE_FILE = ".gate"
MAX_ATTEMPTS = 3
# Tools that only read: what the learner already treats as observation, the content readers, and OpenFist's own
# browser session opening and moving to a page. Anything else in a draft makes it a draft that acts.
READ_STEP_TOOLS = frozenset(set(learned_skills.OBSERVATION_TOOLS) | set(injection_boundary.READ_TOOLS)
                            | {"browser_session_open", "browser_navigate", "browser_wait", "file_search"})
# Tools that can lose work or end something: a draft that uses one is destructive (asks first, never read-only).
DESTRUCTIVE_STEP_TOOLS = frozenset({"file_delete", "folder_delete", "process_kill", "app_close", "remote_restart"})
_SLOT_RE = re.compile(r"\{\{[^}]*\}\}")
_PORTS: Dict[str, Any] = {"fn": None}


# ============================================================================================ proposing
def _step_tools(data: Dict[str, Any]) -> List[str]:
    tools: List[str] = []
    lists = [data.get("steps") or []] + [(spec or {}).get("steps") or [] for spec in (data.get("platforms") or {}).values() if isinstance(spec, dict)]
    for steps in lists:
        tools.extend(str(s.get("tool") or "") for s in steps if isinstance(s, dict))
    if any(isinstance(spec, dict) and spec.get("script") for spec in (data.get("platforms") or {}).values()):
        tools.append("run_script")
    return [t for t in tools if t and not t.startswith("__")]


def draft_from_learned(learned: Optional[Dict[str, Any]], platform: str = "", *, taken_names: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """The draft skill file for a procedure the learner kept from a verified multi-step run, or None.

    One step is not a procedure (draft_from_run covers the one-script case). The trigger is the learner's own goal
    regex (its named groups are the slots), so the file routes exactly what the learned row routes."""
    if not isinstance(learned, dict):
        return None
    steps = [s for s in (learned.get("steps") or []) if isinstance(s, dict)]
    acts = [s for s in steps if not str(s.get("tool") or "").startswith("__")]
    example = re.sub(r"\s+", " ", str(learned.get("example_goal") or "")).strip()
    regex = str(learned.get("goal_regex") or "")
    template = str(learned.get("goal_template") or example)
    if len(acts) < 2 or not example or not regex or len(example) > skill_packs.SEMANTIC_MAX_GOAL_CHARS:
        return None
    tools = [str(s.get("tool") or "") for s in acts]
    scripts = [str((s.get("args") or {}).get("script") or "") for s in acts if str(s.get("tool")) == "run_script"]
    read_only = all(t in READ_STEP_TOOLS for t in tools) and all(skill_packs.script_looks_read_only(s) for s in scripts)
    destructive = any(t in DESTRUCTIVE_STEP_TOOLS for t in tools)
    literal = _SLOT_RE.sub(" ", template)
    name = skill_packs.slug_from_goal(literal if skill_packs._words(literal) else example, taken_names)
    reads = [str((s.get("capture") or {}).get("read_back_key") or "") for s in acts]
    reads = [r for r in reads if r]
    render = f"Ran the steps that did this before: {template}"
    if reads:
        render += "\n\n" + "\n".join("{{%s.title}}\n{{%s.text}}{{%s.content}}" % (r, r, r) for r in reads)
    data: Dict[str, Any] = {
        "name": name,
        "description": f"Draft from a verified run ({len(acts)} steps): {template}"[:300],
        "triggers": [regex],
        "examples": [example, example.rstrip(".!?") + "."],
        "keywords": skill_packs._words(literal)[:6],
        "steps": [{k: v for k, v in s.items() if k in ("tool", "args", "capture", "optional", "timeout_seconds")} for s in steps],
        "render": render,
        "read_only": bool(read_only and not destructive),
        "enabled": False,
        "draft": {"source": "learned", "learned_skill_id": learned.get("id"), "source_run_id": str(learned.get("source_run_id") or ""),
                  "goal": example, "task_class": str(learned.get("task_class") or ""), "created_at": time.time(),
                  "postconditions": learned.get("postconditions") or [], "platform": str(platform or "")},
    }
    if destructive:
        data["destructive"] = True
    if not data["read_only"]:
        data["confirm"] = True
        data["confirm_prompt"] = f"Run the skill '{name.replace('_', ' ')}' now? It was learned from a run and changes this machine."
    try:
        skill_packs.validate_skill(data)
    except skill_packs.SkillError:
        return None
    return data


def already_drafted(directory: Path, data: Dict[str, Any], shipped: Optional[Dict[str, Any]] = None) -> bool:
    """True when a draft (or a shipped skill) already has this trigger or this goal: one draft per procedure."""
    trigger = (data.get("triggers") or [""])[0]
    goal = str((data.get("draft") or {}).get("goal") or "").strip().lower()
    for skill in (shipped or {}).values():
        if any(getattr(p, "pattern", "") == trigger for p in getattr(skill, "triggers", [])):
            return True
    for path in sorted(Path(directory).glob("*.json")) if Path(directory).is_dir() else []:
        try:
            other = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (other.get("triggers") or [None])[0] == trigger or (goal and str((other.get("draft") or {}).get("goal") or "").strip().lower() == goal):
            return True
    return False


def propose(goal: str, trace: List[Dict[str, Any]], learned: Optional[Dict[str, Any]], platform: str, *, directory: Path,
            shipped: Dict[str, Any], run_id: str = "", marker: str = "") -> Optional[Dict[str, Any]]:
    """The one place a run becomes a draft: the one-script draft (11ai) or the learned procedure (SI2). None for a
    bench run (its goals are the exam), a run that is neither, or a procedure that is already drafted."""
    if marker == "bench":
        return None
    taken = set(shipped)
    if Path(directory).is_dir():
        taken |= {p.stem for p in Path(directory).glob("*.json")}
    data = skill_packs.draft_from_run(goal, trace, platform, run_id=str(run_id), taken_names=taken) or draft_from_learned(learned, platform, taken_names=taken)
    if data is None or already_drafted(directory, data, shipped):
        return None
    return data


# ============================================================================================ the state file
def _key(data: Dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps(data.get("triggers") or [], sort_keys=True).encode("utf-8")).hexdigest()[:12]


def read_state(directory: Path) -> Dict[str, Any]:
    try:
        state = json.loads((Path(directory) / STATE_FILE).read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(directory: Path, state: Dict[str, Any]) -> None:
    path = Path(directory) / STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _entry(state: Dict[str, Any], name: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """This draft's state, or {} when the state was written for another file of the same name."""
    st = state.get(name) if isinstance(state.get(name), dict) else {}
    return st if st.get("key") == _key(data) else {}


def effective(data: Dict[str, Any], st: Dict[str, Any]) -> bool:
    """His word first, then the gate's verdict, then the file's own flag."""
    if "owner" in st:
        return bool(st["owner"])
    if (st.get("gate") or {}).get("verdict") == "on":
        return True
    return bool(data.get("enabled", False))


def load_drafts(directory: Path) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    """skill_packs.load_skill_packs for the drafts folder, with the state file applied. A draft that acts and is on
    always asks first, whatever its file says (the permission door at run time, 11fr.1)."""
    skills, errors = skill_packs.load_skill_packs(Path(directory))
    state = read_state(directory)
    for name, skill in skills.items():
        try:
            data = json.loads(Path(skill.source_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        skill.enabled = effective(data, _entry(state, name, data))
        if skill.enabled and not skill.read_only and not skill.confirm:
            skill.confirm = True
            skill.confirm_prompt = skill.confirm_prompt or f"Run the skill '{name.replace('_', ' ')}' now? It changes this machine."
    return skills, errors


def list_drafts(directory: Path) -> List[Dict[str, Any]]:
    rows = skill_packs.list_drafts(Path(directory))
    state = read_state(directory)
    for row in rows:
        path = Path(directory) / str(row.get("file") or "")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        st = _entry(state, str(row.get("name")), data)
        row["enabled"] = effective(data, st)
        row["gate"] = st.get("gate") or {}
        if "owner" in st:
            row["owner"] = bool(st["owner"])
    return rows


def set_enabled(directory: Path, name: str, enabled: bool) -> Dict[str, Any]:
    """His Enable / Turn off (the button, or "turn off the skill <name>"): recorded in the state, never in the file,
    and it outranks every later night."""
    path = Path(directory) / f"{name}.json"
    if not skill_packs.SKILL_NAME_RE.match(str(name or "")) or not path.is_file():
        raise skill_packs.SkillError(f"no draft named {name!r}")
    data = json.loads(path.read_text(encoding="utf-8"))
    skill_packs.validate_skill({**data, "enabled": True}, source_path=str(path))
    state = read_state(directory)
    st = _entry(state, name, data)
    st.update({"key": _key(data), "owner": bool(enabled), "owner_at": _iso()})
    state[name] = st
    write_state(directory, state)
    return {**data, "enabled": bool(enabled)}


def name_for(directory: Path, said: str) -> str:
    """The draft he named, spaces or underscores, any case; '' when there is none."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(said or "").strip().lower()).strip("_")
    if slug and (Path(directory) / f"{slug}.json").is_file():
        return slug
    return ""


# ============================================================================================ checking
def configure(fn: Callable[[], Dict[str, Any]]) -> None:
    """The service's ports, read when the gate runs: draft_dir, shipped (name -> Skill, the shipped folder only),
    tools (the host tools this service may use), platform, run (async workflow -> result), reload ()."""
    _PORTS["fn"] = fn


def ports() -> Optional[Dict[str, Any]]:
    fn = _PORTS.get("fn")
    try:
        return fn() if callable(fn) else None
    except Exception:  # noqa: BLE001 -- no ports is "not configured", never a crash in the night's read-back
        return None


def _iso(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bench_dirs() -> List[Path]:
    here = Path(__file__).resolve().parent
    return [d for d in (here / "scripts" / "bench", here.parent / "scripts" / "bench") if d.is_dir()]


def bench_goals(now: Optional[datetime] = None) -> List[str]:
    """Every goal the judge asks: the fixed and regression sets, and the held-out set of this month and next (made by
    task_gen's code templates, never a model). A draft that would answer one of them would be teaching to the test."""
    import self_improve   # lazy: self_improve reads the environment at import
    goals: List[str] = []
    for bench in _bench_dirs()[:1]:
        for fname in ("tasks.json", "tasks.regression.json"):
            try:
                raw = json.loads((bench / fname).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            tasks = raw.get("tasks") if isinstance(raw, dict) else raw
            goals.extend(str(t.get("goal") or "") for t in (tasks or []) if isinstance(t, dict) and t.get("goal"))
        try:
            spec = importlib.util.spec_from_file_location("openfist_bench_task_gen", str(bench / "task_gen.py"))
            task_gen = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(task_gen)   # type: ignore[union-attr]
            when = now or datetime.now(timezone.utc)
            months = [(when.year, when.month), (when.year + (when.month == 12), when.month % 12 + 1)]
            for year, month in months:
                for task in task_gen.generate(self_improve.HELDOUT_COUNT, self_improve.heldout_seed(year, month), self_improve.HELDOUT_TEMPLATES):
                    goals.append(str(task.get("goal") or ""))
        except Exception:  # noqa: BLE001 -- no generator: the fixed sets still guard
            pass
    return [g for g in goals if g.strip()]


def draft_platform(data: Dict[str, Any]) -> str:
    """The computer a draft was written on: its script's platform, else the one recorded, else Windows. Drafts are this
    install's own, so that is this computer."""
    keys = sorted((data.get("platforms") or {}).keys())
    return keys[0] if keys else (str((data.get("draft") or {}).get("platform") or "") or "windows")


def check(data: Dict[str, Any], *, name: str, shipped: Dict[str, Any], others: Dict[str, Any], tools: set,
          goals: List[str], platform: str) -> str:
    """'' when the draft may go on (before any run); else why not, in words."""
    try:
        skill = skill_packs.validate_skill({**data, "enabled": True})
    except skill_packs.SkillError as exc:
        return f"it does not load: {exc}"[:240]
    missing = sorted(set(_step_tools(data)) - {t.lower() for t in tools})
    if missing:
        return "it uses tools this service may not use: " + ", ".join(missing)
    if not skill.runs_on(platform):
        return f"it was written for {', '.join(sorted(skill.platforms)) or 'another computer'}, not this one"
    for goal in goals:
        if any(p.search(goal) for p in skill.triggers):
            return f"its trigger would take the bench task \"{goal[:80]}\" (the judge's goals are never a skill's)"
    for other_name, other in list(shipped.items()) + [(k, v) for k, v in others.items() if k != name]:
        if other_name in shipped or getattr(other, "enabled", False):
            for example in getattr(other, "examples", []):
                if any(p.search(example) for p in skill.triggers):
                    return f"its trigger would take \"{example[:80]}\" from the skill {other_name}"
    return ""


def _has_output(skill: Any, context: Dict[str, Any], workflow: Dict[str, Any]) -> bool:
    payload = context.get("skill_output") if isinstance(context.get("skill_output"), dict) else None
    if payload is not None:
        return bool(str(payload.get("stdout") or "").strip())
    for step in workflow.get("steps") or []:
        key = str((step.get("capture") or {}).get("read_back_key") or "")
        got = context.get(key) if key else None
        if isinstance(got, dict) and any(str(got.get(k) or "").strip() for k in ("text", "content", "value", "title")):
            return True
        if isinstance(got, str) and got.strip():
            return True
    return False


async def trial(data: Dict[str, Any], *, platform: str, run: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]) -> str:
    """One run of a read-only draft on its own first example. '' when it succeeded and printed something."""
    skill = skill_packs.validate_skill({**data, "enabled": True})
    example = (data.get("examples") or [""])[0]
    hit = skill_packs.match_skill(example, {skill.name: skill})
    workflow = skill_packs.compile_skill_workflow(skill, platform, (hit or {}).get("slots") or {}, goal=example) if hit else None
    if workflow is None:
        return "it does not compile for its own example"
    try:
        result = await run(workflow)
    except Exception as exc:  # noqa: BLE001
        return f"its run raised: {exc}"[:240]
    if not isinstance(result, dict) or not result.get("ok"):
        tool = (result or {}).get("failure_tool") if isinstance(result, dict) else ""
        err = str(((result or {}).get("failure_result") or {}).get("error") or (result or {}).get("error") or "") if isinstance(result, dict) else ""
        return f"its run failed{' at ' + str(tool) if tool else ''}{': ' + err[:160] if err else ''}"
    if not _has_output(skill, result.get("context") or {}, workflow):
        return "its run printed nothing"
    return ""


async def gate(db: Any, *, dry_run: bool = False, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The night's step: check every draft that is not on yet, switch on what passes. A dry run changes nothing."""
    p = ports()
    if not p or not p.get("draft_dir"):
        return {"on": [], "off": [], "skipped": "not configured"}
    directory = Path(p["draft_dir"])
    if not directory.is_dir():
        return {"on": [], "off": []}
    shipped = dict(p.get("shipped") or {})
    tools = set(p.get("tools") or [])
    platform = str(p.get("platform") or "")
    goals = bench_goals(now)
    others, _errors = load_drafts(directory)
    state = read_state(directory)
    on: List[str] = []
    off: List[Dict[str, str]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        name = path.stem
        st = _entry(state, name, data)
        gate_st = dict(st.get("gate") or {})
        if effective(data, st) or "owner" in st or int(gate_st.get("attempts") or 0) >= MAX_ATTEMPTS:
            continue
        plat = platform or draft_platform(data)
        reason = check(data, name=name, shipped=shipped, others=others, tools=tools, goals=goals, platform=plat)
        reads_only = bool(data.get("read_only", True)) and not data.get("destructive")
        ran = False
        if not reason and reads_only and not dry_run:
            reason = await trial(data, platform=plat, run=p["run"])
            ran = True
        verdict = "off" if reason else "on"
        how = ("after one run that printed something" if ran else "without running it; it asks you first when it runs") if verdict == "on" else reason
        if verdict == "on":
            on.append(name)
        else:
            off.append({"name": name, "reason": reason})
        if dry_run:
            continue
        gate_st.update({"verdict": verdict, "reason": reason, "at": _iso(now), "ran": ran, "attempts": int(gate_st.get("attempts") or 0) + 1})
        state[name] = {**st, "key": _key(data), "gate": gate_st}
        ledger.record(db, source="self", action="skill.gate", target=name, ok=verdict == "on",
                      summary=(f"switched on {how}" if verdict == "on" else f"left off: {reason}")[:300],
                      detail={"read_only": reads_only, "ran": ran, "attempt": gate_st["attempts"]})
    if not dry_run:
        write_state(directory, state)
        if on:
            reload = p.get("reload")
            if callable(reload):
                reload()
            ledger.tray_open(db, "note", f"I switched on {len(on)} skill(s) I learned from your runs: {', '.join(on)[:150]}",
                             detail="Each passed last night's check. A skill that changes something still asks you first.",
                             say=f"turn off the skill {on[0].replace('_', ' ')}", source="self")
    return {"on": on, "off": off, "dry_run": dry_run}


def brief_part(result: Optional[Dict[str, Any]]) -> str:
    """The brief's words for a night's gate result ('' when it switched nothing on)."""
    names = list((result or {}).get("on") or [])
    if not names or (result or {}).get("dry_run"):
        return ""
    return f"Skills switched on: {', '.join(n.replace('_', ' ') for n in names[:4])}" + (f" and {len(names) - 4} more" if len(names) > 4 else "") \
        + " (\"turn off the skill <name>\")"
