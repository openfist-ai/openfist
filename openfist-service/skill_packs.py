"""Skill packs — declarative host-automation skills, one JSON file each (REQUIREMENTS §11af, §11ag).

Why this exists
---------------
On 2026-09-10 adding "how much disk space is on my system" took seven touch points across two
files of a 22,000-line monolith — a regex parser, a registry entry, a fast-path compile branch, a
synthesis branch, a kwarg threaded through a call site, a runner fix and a dispatch coercion — then
a 95 s image rebuild and a 100 s suite. That is why adding capability felt slow.

The one pattern in this codebase that had already proved FAST was the capability pack: a JSON
manifest, mounted into the container, that the installer walks, the broker schedules from and the
MCP server publishes from — adding one is a restart, not a rebuild. This module applies that exact
pattern to automation skills.

A skill is ONE file in `skill-packs/`. It declares what it does (description), when it applies
(regex triggers + example phrasings), what to run — either a per-OS SCRIPT or a list of host-tool
STEPS (§11ag: open an app, wait for its window, read it back) — how to show the result (a
template), and whether it changes the machine (`destructive` → must `confirm`, and the run asks
the owner through the same pop-up sign-in uses). This module is the single chokepoint that turns
those files into fast-path workflows (checked BEFORE every hand-coded branch), one generic
renderer, workflow-registry entries and MCP tools. A parametrised test walks every file.

Pure and testable: no service imports, no I/O beyond reading the directory.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SKILL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
TOOL_NAME_RE = re.compile(r"^(?:__[a-z_]+__|[a-z][a-z0-9_]{1,48})$")
PLATFORM_KEYS = ("windows", "darwin", "linux")
# A slot that lands in a SHELL SCRIPT may only be a plain identifier/filename. A quote, `;`, `|`,
# backtick, `$` or whitespace is refused before it reaches the machine. Structural, not a filter.
SAFE_SHELL_SLOT_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
# A slot that lands in a TOOL ARGUMENT (clipboard text, a notification, a URL) is data, not code:
# free text, bounded, no control characters, and never a template of its own.
TEXT_SLOT_MAX = 500
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TEMPLATE_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
DEFAULT_TIMEOUT_SECONDS = 30
MAX_TIMEOUT_SECONDS = 120
CONFIRM_TIMEOUT_SECONDS = 600


class SkillError(ValueError):
    """A skill file that must not load. The message names the file and the rule."""


@dataclass
class PlatformScript:
    shell: str            # "powershell" | "bash"
    script: str           # the full script text (lines joined)
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS


@dataclass
class Skill:
    name: str
    description: str
    triggers: List[re.Pattern]
    examples: List[str]
    keywords: List[str]
    platforms: Dict[str, PlatformScript]
    render: str
    steps: List[Dict[str, Any]] = field(default_factory=list)        # platform-independent tool steps
    platform_steps: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    read_only: bool = True
    destructive: bool = False
    confirm: bool = False
    confirm_prompt: str = ""
    enabled: bool = True
    slots: List[str] = field(default_factory=list)      # regex group names the templates may use
    shell_slots: List[str] = field(default_factory=list)  # slots that reach a shell script
    source_path: str = ""

    @property
    def workflow_name(self) -> str:
        return f"skill.{self.name}"

    @property
    def mcp_tool_name(self) -> str:
        return f"skill_{self.name}"

    def runs_on(self, platform: str) -> bool:
        return bool(self.steps) or platform in self.platform_steps or platform in self.platforms


# ---------------------------------------------------------------- loading + validation
def _as_script_text(value: Any, where: str) -> str:
    """A script may be one string or a list of lines (JSON has no heredoc)."""
    if isinstance(value, str):
        text = value
    elif isinstance(value, list) and all(isinstance(v, str) for v in value):
        text = "\n".join(value)
    else:
        raise SkillError(f"{where}: script must be a string or a list of strings")
    if not text.strip():
        raise SkillError(f"{where}: script is empty")
    return text


def _template_names(value: Any) -> List[str]:
    """Every {{name}} / {{name.field}} root used anywhere inside value (strings, lists, dicts)."""
    found: List[str] = []
    if isinstance(value, str):
        for m in _TEMPLATE_RE.finditer(value):
            found.append(m.group(1).split(".")[0])
    elif isinstance(value, dict):
        for v in value.values():
            found.extend(_template_names(v))
    elif isinstance(value, list):
        for v in value:
            found.extend(_template_names(v))
    return found


def _validate_steps(raw: Any, where: str) -> List[Dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise SkillError(f"{where}: steps must be a non-empty list")
    out: List[Dict[str, Any]] = []
    for i, step in enumerate(raw, start=1):
        if not isinstance(step, dict):
            raise SkillError(f"{where}: step {i} must be an object")
        tool = str(step.get("tool") or "").strip()
        if not TOOL_NAME_RE.match(tool):
            raise SkillError(f"{where}: step {i} has no valid 'tool' (got {tool!r})")
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        capture = step.get("capture") if isinstance(step.get("capture"), dict) else {}
        clean: Dict[str, Any] = {"tool": tool, "args": dict(args)}
        if capture:
            clean["capture"] = dict(capture)
        if step.get("optional"):
            clean["optional"] = True
        if step.get("timeout_seconds"):
            clean["timeout_seconds"] = max(1, min(int(step["timeout_seconds"]), MAX_TIMEOUT_SECONDS))
        out.append(clean)
    return out


def validate_skill(data: Dict[str, Any], source_path: str = "") -> Skill:
    """Turn one file's JSON into a Skill, refusing anything that could not work or could lie."""
    where = source_path or "<skill>"
    if not isinstance(data, dict):
        raise SkillError(f"{where}: top level must be an object")

    name = str(data.get("name") or "").strip()
    if not SKILL_NAME_RE.match(name):
        raise SkillError(f"{where}: 'name' must match {SKILL_NAME_RE.pattern!r} (got {name!r})")
    if source_path and Path(source_path).stem != name:
        raise SkillError(f"{where}: file name must equal the skill name {name!r}")

    description = str(data.get("description") or "").strip()
    if len(description) < 12:
        raise SkillError(f"{where}: 'description' is required (it is what the router and MCP read)")

    raw_triggers = data.get("triggers")
    if not isinstance(raw_triggers, list) or not raw_triggers:
        raise SkillError(f"{where}: 'triggers' must be a non-empty list of regex strings")
    triggers: List[re.Pattern] = []
    slots: List[str] = []
    for item in raw_triggers:
        if not isinstance(item, str) or not item.strip():
            raise SkillError(f"{where}: every trigger must be a non-empty regex string")
        try:
            pattern = re.compile(item, re.IGNORECASE)
        except re.error as exc:
            raise SkillError(f"{where}: trigger {item!r} is not a valid regex: {exc}") from exc
        triggers.append(pattern)
        for group in pattern.groupindex:
            if group not in slots:
                slots.append(group)

    examples = [str(e).strip() for e in (data.get("examples") or []) if str(e).strip()]
    if len(examples) < 2:
        raise SkillError(f"{where}: at least 2 'examples' are required — they are the skill's tests")
    for example in examples:
        if not any(p.search(example) for p in triggers):
            raise SkillError(f"{where}: example {example!r} does not match any of its own triggers")

    keywords = [str(k).strip().lower() for k in (data.get("keywords") or []) if str(k).strip()]

    # --- what to run: scripts per OS, and/or tool steps (all platforms or per OS) ---
    platforms: Dict[str, PlatformScript] = {}
    platform_steps: Dict[str, List[Dict[str, Any]]] = {}
    shell_slots: List[str] = []
    raw_platforms = data.get("platforms")
    if raw_platforms is not None:
        if not isinstance(raw_platforms, dict) or not raw_platforms:
            raise SkillError(f"{where}: 'platforms' must map at least one of {PLATFORM_KEYS} to a script or steps")
        for key, spec in raw_platforms.items():
            if key not in PLATFORM_KEYS:
                raise SkillError(f"{where}: unknown platform {key!r} (use one of {PLATFORM_KEYS})")
            if not isinstance(spec, dict):
                raise SkillError(f"{where}: platforms.{key} must be an object")
            if spec.get("steps") is not None:
                platform_steps[key] = _validate_steps(spec.get("steps"), f"{where}: platforms.{key}")
                continue
            shell = str(spec.get("shell") or ("powershell" if key == "windows" else "bash")).strip().lower()
            if shell not in ("powershell", "bash"):
                raise SkillError(f"{where}: platforms.{key}.shell must be 'powershell' or 'bash'")
            script = _as_script_text(spec.get("script"), f"{where}: platforms.{key}")
            timeout = int(spec.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)
            timeout = max(1, min(timeout, MAX_TIMEOUT_SECONDS))
            for used in _template_names(script):
                if used not in slots:
                    raise SkillError(f"{where}: platforms.{key} uses {{{{{used}}}}} but no trigger defines a group named {used!r}")
                if used not in shell_slots:
                    shell_slots.append(used)
            platforms[key] = PlatformScript(shell=shell, script=script, timeout_seconds=timeout)
    steps: List[Dict[str, Any]] = []
    if data.get("steps") is not None:
        steps = _validate_steps(data.get("steps"), where)
    if not platforms and not platform_steps and not steps:
        raise SkillError(f"{where}: a skill needs 'steps' or at least one platform script")
    # Every slot a tool step uses must exist; captured keys (from earlier steps) are also fine.
    captured: set = set()
    for step_list in [steps, *platform_steps.values()]:
        captured = set()
        for st in step_list:
            for used in _template_names(st.get("args")):
                if used not in slots and used not in captured:
                    raise SkillError(f"{where}: step '{st['tool']}' uses {{{{{used}}}}} which is neither a trigger group nor a captured key")
            cap = st.get("capture") or {}
            for k in ("read_back_key", "session_id", "generated_text"):
                if cap.get(k):
                    captured.add(str(cap[k]))
            for k in (cap.get("fields") or {}):
                captured.add(str(k))

    render = str(data.get("render") or "").strip() or "{{stdout}}"

    read_only = bool(data.get("read_only", True))
    destructive = bool(data.get("destructive", False))
    confirm = bool(data.get("confirm", False))
    if destructive and not confirm:
        # A skill that can lose work or kill something, auto-run from a sentence, is how a chat
        # message empties a recycle bin. Destructive means it asks first.
        raise SkillError(f"{where}: a skill with destructive=true must set confirm=true")
    if destructive and read_only:
        raise SkillError(f"{where}: a destructive skill cannot also claim read_only=true")
    confirm_prompt = str(data.get("confirm_prompt") or "").strip()

    return Skill(
        name=name, description=description, triggers=triggers, examples=examples,
        keywords=keywords, platforms=platforms, render=render, steps=steps,
        platform_steps=platform_steps, read_only=read_only, destructive=destructive,
        confirm=confirm, confirm_prompt=confirm_prompt, enabled=bool(data.get("enabled", True)),
        slots=slots, shell_slots=shell_slots, source_path=source_path,
    )


def load_skill_packs(directory: Path) -> Tuple[Dict[str, Skill], List[Dict[str, str]]]:
    """Load every *.json in `directory`. Bad files are reported, never crash the service."""
    skills: Dict[str, Skill] = {}
    errors: List[Dict[str, str]] = []
    directory = Path(directory)
    if not directory.is_dir():
        return skills, errors
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            skill = validate_skill(data, source_path=str(path))
        except (OSError, ValueError) as exc:   # SkillError is a ValueError; so is JSONDecodeError
            errors.append({"file": path.name, "error": str(exc)})
            continue
        if skill.name in skills:
            errors.append({"file": path.name, "error": f"duplicate skill name {skill.name!r}"})
            continue
        skills[skill.name] = skill
    return skills, errors


# ---------------------------------------------------------------- drafts the system writes itself (§11ai)
# A clean, verified planner run that was ONE host script becomes a draft skill file: disabled, named
# after the goal, its trigger the goal itself. The owner reads it, edits the trigger if he likes, and
# enables it. The system proposes; it never turns its own guess into a live route.
DRAFT_SUBDIR = "drafts"
DRAFT_MAX_SCRIPT_CHARS = 4000
_MUTATING_SCRIPT_RE = re.compile(
    r"(?i)\b(?:remove-item|set-item|set-content|add-content|out-file|new-item|rename-item|move-item|copy-item|"
    r"stop-process|start-process|stop-service|start-service|restart-service|restart-computer|stop-computer|"
    r"set-itemproperty|remove-itemproperty|clear-content|clear-recyclebin|invoke-webrequest|invoke-restmethod|"
    r"rm|rmdir|del|erase|mv|cp|mkdir|touch|kill|killall|pkill|shutdown|reboot|reg\s+add|reg\s+delete|"
    r"sc\s+(?:stop|start|delete)|schtasks|net\s+user|chmod|chown|mkfs|diskpart|curl|wget|tee)\b|(?<!\d)>>?|\|\s*sh\b"
)


def script_looks_read_only(script: str) -> bool:
    """A conservative guess for a draft: any verb that writes, moves, stops or downloads makes it NOT
    read-only, so the draft is written with confirm=true. The owner can relax it after reading."""
    return not _MUTATING_SCRIPT_RE.search(str(script or ""))


def slug_from_goal(goal: str, taken: Optional[set] = None, max_words: int = 5) -> str:
    words = _words(goal)[:max_words] or ["skill"]
    base = re.sub(r"[^a-z0-9_]", "_", "_".join(words)).strip("_")[:40] or "skill"
    if not re.match(r"^[a-z]", base):
        base = "s_" + base
    name = base
    n = 2
    while taken and name in taken:
        name = f"{base}_{n}"
        n += 1
    return name


def draft_from_run(goal: str, trace: List[Dict[str, Any]], platform: str, *,
                   run_id: str = "", taken_names: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """The draft skill for a run that was exactly one successful host `run_script` and nothing else
    that changed the machine. Returns the file's JSON (validated) or None when the run is not that."""
    text = str(goal or "").strip().rstrip("?.! ")
    if not text or len(text) > SEMANTIC_MAX_GOAL_CHARS or platform not in PLATFORM_KEYS:
        return None
    scripts: List[Dict[str, Any]] = []
    for item in trace:
        if not isinstance(item, dict) or item.get("action") != "run_tool":
            continue
        tool = str(item.get("tool") or "").strip().lower()
        result = item.get("tool_result") if isinstance(item.get("tool_result"), dict) else {}
        if tool == "run_script":
            if not bool(result.get("ok", False)):
                return None
            scripts.append(item)
        elif tool and not bool(result.get("ok", False)):
            return None
    if len(scripts) != 1:
        return None
    args = scripts[0].get("args") if isinstance(scripts[0].get("args"), dict) else {}
    script = str(args.get("script") or "").strip()
    language = str(args.get("language") or "").strip().lower()
    if language == "auto" or not language:
        language = "powershell" if platform == "windows" else "bash"
    if language not in ("powershell", "bash") or not script or len(script) > DRAFT_MAX_SCRIPT_CHARS:
        return None
    if "{{" in script:
        return None
    stdout = ""
    node: Any = scripts[0].get("tool_result") or {}
    for _ in range(4):   # {ok, result:{ok, result:{stdout}}} or flat {ok, stdout}
        if not isinstance(node, dict):
            break
        if str(node.get("stdout") or "").strip():
            stdout = str(node.get("stdout")).strip()
            break
        node = node.get("result")
    if not stdout:
        return None   # a script that printed nothing taught nothing
    read_only = script_looks_read_only(script)
    name = slug_from_goal(text, taken_names)
    trigger = r"^\s*(?:please\s+)?" + re.escape(text.lower()).replace("\\ ", r"\s+") + r"\s*\??\s*(?:please)?\s*$"
    data: Dict[str, Any] = {
        "name": name,
        "description": f"Draft from a verified run: {text}",
        "triggers": [trigger],
        "examples": [text, f"{text} please"],
        "keywords": _words(text)[:6],
        "platforms": {platform: {"shell": language, "script": script.splitlines()}},
        "render": f"{text}:\n\n```\n{{{{stdout}}}}\n```",
        "read_only": read_only,
        "enabled": False,
        "draft": {"source_run_id": str(run_id or ""), "goal": text, "created_at": time.time(),
                  "sample_stdout": stdout[:400]},
    }
    if not read_only:
        data["confirm"] = True
        data["confirm_prompt"] = f"Run the draft skill '{name.replace('_', ' ')}' now? It was written from a run and may change this machine."
    try:
        validate_skill(data)
    except SkillError:
        return None
    return data


def write_draft(directory: Path, data: Dict[str, Any]) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{data['name']}.json"
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def list_drafts(directory: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    directory = Path(directory)
    if not directory.is_dir():
        return rows
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            rows.append({"name": path.stem, "file": path.name, "error": str(exc)})
            continue
        rows.append({
            "name": str(data.get("name") or path.stem), "file": path.name,
            "description": str(data.get("description") or ""), "enabled": bool(data.get("enabled", False)),
            "read_only": bool(data.get("read_only", True)), "confirm": bool(data.get("confirm", False)),
            "examples": list(data.get("examples") or []), "draft": data.get("draft") or {},
            "platforms": sorted((data.get("platforms") or {}).keys()),
        })
    return rows


def set_draft_enabled(directory: Path, name: str, enabled: bool) -> Dict[str, Any]:
    path = Path(directory) / f"{name}.json"
    if not SKILL_NAME_RE.match(str(name or "")) or not path.is_file():
        raise SkillError(f"no draft named {name!r}")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["enabled"] = bool(enabled)
    validate_skill(data, source_path=str(path))
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return data


def discard_draft(directory: Path, name: str) -> bool:
    path = Path(directory) / f"{name}.json"
    if not SKILL_NAME_RE.match(str(name or "")) or not path.is_file():
        return False
    path.unlink()
    return True


# ---------------------------------------------------------------- routing
def platform_key(host_platform: str = "", native_shell: str = "") -> str:
    shell = (native_shell or "").strip().lower()
    plat = (host_platform or "").strip().lower()
    if shell in ("powershell", "pwsh") or plat.startswith("win"):
        return "windows"
    if plat.startswith("darwin") or plat.startswith("mac"):
        return "darwin"
    return "linux"


# 11fr SI2: a sentence ABOUT a skill ("turn off the skill disk space system") is his word on that skill, never a run
# of whichever skill its name happens to trigger. Both lanes (regex and semantic) step aside for it.
SKILL_SWITCH_RE = re.compile(
    r"^(?:please\s+)?(?P<verb>turn off|switch off|disable|stop using|turn on|switch on|enable)\s+(?:the\s+)?(?:learned\s+)?skill\s+"
    r"(?:called\s+|named\s+)?[\"'\u201c]?(?P<name>[A-Za-z0-9][A-Za-z0-9 _.-]{1,60}?)[\"'\u201d]?$", re.IGNORECASE)


def about_a_skill(goal: str) -> Optional[re.Match]:
    return SKILL_SWITCH_RE.match(re.sub(r"\s+", " ", str(goal or "")).strip().rstrip("?!."))


def match_skill(goal: str, skills: Dict[str, Skill]) -> Optional[Dict[str, Any]]:
    """The deterministic fast lane: the first enabled skill whose trigger matches the goal.
    Regex triggers are exact and cheap; keyword score breaks ties. Semantic matching (next
    phase) slots in here and must never outrank a regex hit."""
    text = str(goal or "").strip()
    if not text or about_a_skill(text):
        return None
    lowered = text.lower()
    best: Optional[Dict[str, Any]] = None
    for skill in skills.values():
        if not skill.enabled:
            continue
        for pattern in skill.triggers:
            found = pattern.search(text)
            if not found:
                continue
            slots = {k: (v or "").strip() for k, v in found.groupdict().items()}
            score = 1.0 + sum(1 for k in skill.keywords if k in lowered) * 0.01
            candidate = {"skill": skill, "score": score, "slots": slots, "trigger": pattern.pattern}
            if best is None or score > best["score"]:
                best = candidate
            break
    return best


# ---------------------------------------------------------------- the semantic lane (§11ah)
# Regex triggers are the deterministic fast lane. For a phrasing no regex anticipated ("put hello on
# the clipboard for me"), a small model picks among a SHORT list of candidate skills chosen by
# vocabulary overlap, and its answer is accepted only when every slot value it returns occurs
# verbatim in the goal. It never outranks a regex hit, and it costs one fast-model call only when
# the goal shares vocabulary with some skill -- a chat message about dinner never pays for it.
SEMANTIC_MAX_CANDIDATES = 6
SEMANTIC_MIN_CONFIDENCE_READ_ONLY = 0.75
SEMANTIC_MIN_CONFIDENCE_ACTION = 0.85
SEMANTIC_MAX_GOAL_CHARS = 240
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+#.\-]{1,}")
_STOPWORDS = frozenset("""a an the and or of to for on in at by with from is are was were be been do does did
me my mine i you your it its this that these those what which who how much many please can could would
should will just now then there here into onto about up down out over some any all also very really
show tell give get let make want need like some thing things one ones""".split())


def _words(text: str) -> List[str]:
    return [w for w in _WORD_RE.findall(str(text or "").lower()) if w not in _STOPWORDS]


def skill_vocabulary(skill: Skill) -> set:
    """The words a skill is about: its name parts, keywords, description and examples."""
    vocab: set = set(skill.name.split("_"))
    vocab.update(w.lower() for w in skill.keywords)
    vocab.update(_words(skill.description))
    for ex in skill.examples:
        vocab.update(_words(ex))
    return {w for w in vocab if w and w not in _STOPWORDS}


def semantic_candidates(goal: str, skills: Dict[str, Skill], limit: int = SEMANTIC_MAX_CANDIDATES) -> List[Dict[str, Any]]:
    """Skills whose vocabulary overlaps the goal, best first. Empty means: do not spend a model call."""
    text = str(goal or "").strip()
    if not text or len(text) > SEMANTIC_MAX_GOAL_CHARS or about_a_skill(text):
        return []
    goal_words = set(_words(text))
    if not goal_words:
        return []
    scored: List[Dict[str, Any]] = []
    for skill in skills.values():
        if not skill.enabled:
            continue
        overlap = goal_words & skill_vocabulary(skill)
        if not overlap:
            continue
        # Keywords are the skill author's own "this is what it is about"; they weigh double.
        score = sum(2 if w in {k.lower() for k in skill.keywords} else 1 for w in overlap)
        scored.append({"skill": skill, "score": score, "overlap": sorted(overlap)})
    scored.sort(key=lambda c: (-c["score"], c["skill"].name))
    return scored[:limit]


def build_semantic_route_messages(goal: str, candidates: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """The one prompt: a short catalog, the goal, a strict JSON answer."""
    rows = []
    for c in candidates:
        s = c["skill"]
        slots = ", ".join(s.slots) if s.slots else "none"
        rows.append(f"- {s.name}: {s.description} Slots: {slots}. Examples: " + "; ".join(repr(e) for e in s.examples[:3]))
    catalog = "\n".join(rows)
    return [
        {"role": "system", "content": (
            "You route a user's request to ONE of the listed skills, or to none. A skill fits only if it does "
            "exactly what the request asks -- not something related. Slot values must be copied EXACTLY as they "
            "appear in the request, never paraphrased or invented. Return JSON only: "
            '{"skill": "<name or none>", "slots": {"<slot>": "<value>"}, "confidence": <0..1>}'
        )},
        {"role": "user", "content": f"Skills:\n{catalog}\n\nRequest: {goal}\n\nJSON:"},
    ]


# 11dm.6 (2026-10-21): "Open https://example.com in a browser session and tell me the exact page title" was routed to
# open_url, which opens a page and reports only that it did: "Opened `https://example.com` in the browser." A goal that
# asks for something back cannot be served by a skill that hands nothing back.
_ASKS_RE = re.compile(r"\b(?:tell\s+me|what|which|how\s+(?:many|much|long|big)|find\s+out|summari[sz]e|whether|is\s+there|are\s+there)\b|\?", re.IGNORECASE)


def reports_something(skill: Skill) -> bool:
    """Does the skill hand back something it observed (script output, a captured value), not only its own slots?"""
    return bool(skill.platforms) or any(n not in set(skill.slots) for n in _template_names(skill.render))


def verify_semantic_choice(goal: str, choice: Any, candidates: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Accept the model's pick only when it is a listed candidate, confident enough for what the
    skill does, and every slot value is verbatim in the goal (a paraphrase can reuse a skill; it can
    never invent its arguments). Returns {skill, slots, confidence} or None with a reason."""
    if not isinstance(choice, dict):
        return None
    name = str(choice.get("skill") or "").strip().lower()
    if not name or name == "none":
        return None
    by_name = {c["skill"].name: c["skill"] for c in candidates}
    skill = by_name.get(name)
    if skill is None:
        return None
    try:
        confidence = float(choice.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    floor = SEMANTIC_MIN_CONFIDENCE_READ_ONLY if skill.read_only else SEMANTIC_MIN_CONFIDENCE_ACTION
    if confidence < floor:
        return None
    if _ASKS_RE.search(str(goal or "")) and not reports_something(skill):    # 11dm.6
        return None
    raw_slots = choice.get("slots") if isinstance(choice.get("slots"), dict) else {}
    lowered_goal = str(goal or "").lower()
    slots: Dict[str, str] = {}
    for slot in skill.slots:
        value = str(raw_slots.get(slot) or "").strip().strip("\"'“”")
        if not value or value.lower() not in lowered_goal:
            return None
        slots[slot] = value
    return {"skill": skill, "slots": slots, "confidence": confidence}


# ---------------------------------------------------------------- compiling to a workflow
Resolver = Callable[[str], Optional[Dict[str, Any]]]


def _lookup(values: Dict[str, Any], dotted: str) -> Any:
    node: Any = values
    for part in dotted.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node


def _fill(text: str, values: Dict[str, Any], shell: bool) -> str:
    def _sub(m: re.Match) -> str:
        value = _lookup(values, m.group(1))
        if value is None:
            raise SkillError(f"template {m.group(1)!r} has no value")
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False, indent=2) if isinstance(value, (dict, list)) else str(value)
        if shell:
            if not SAFE_SHELL_SLOT_RE.match(value):
                raise SkillError(f"slot {m.group(1)!r} value {value!r} is not a plain identifier; refusing to put it in a shell script")
        else:
            if len(value) > TEXT_SLOT_MAX or _CONTROL_RE.search(value) or "{{" in value:
                raise SkillError(f"slot {m.group(1)!r} value is not acceptable as a tool argument")
        return value
    return _TEMPLATE_RE.sub(_sub, text)


def _fill_args(value: Any, values: Dict[str, Any]) -> Any:
    """Fill {{slot}} in tool args. Captured keys are left for the executor's own templating."""
    if isinstance(value, str):
        def _sub(m: re.Match) -> str:
            root = m.group(1).split(".")[0]
            if _lookup(values, m.group(1)) is None and root not in values:
                return m.group(0)            # a captured key: the executor fills it at run time
            return _fill(m.group(0), values, shell=False)
        return _TEMPLATE_RE.sub(_sub, value)
    if isinstance(value, dict):
        return {k: _fill_args(v, values) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill_args(v, values) for v in value]
    return value


def resolve_slots(skill: Skill, slots: Dict[str, str], resolvers: Optional[Dict[str, Resolver]] = None) -> Optional[Dict[str, Any]]:
    """Raw regex groups -> template values. A slot with a resolver (e.g. `app` -> the app alias
    catalog) becomes a dict, so templates can say {{app.app_id}}. Missing or unresolvable -> None."""
    values: Dict[str, Any] = {}
    for name in skill.slots:
        raw = str((slots or {}).get(name) or "").strip()
        if not raw:
            return None
        resolver = (resolvers or {}).get(name)
        if resolver is not None:
            resolved = resolver(raw)
            if not isinstance(resolved, dict) or not resolved:
                return None
            values[name] = {**resolved, "raw": raw}
        else:
            values[name] = raw
    return values


def compile_skill_workflow(skill: Skill, platform: str, slots: Optional[Dict[str, str]] = None,
                           goal: str = "", resolvers: Optional[Dict[str, Resolver]] = None) -> Optional[Dict[str, Any]]:
    """The fast-path workflow for a skill on this platform, or None when it cannot run here.

    Shape matches what `execute_host_fast_path_workflow` already runs. A `confirm` skill compiles
    too, carrying `requires_confirmation`; the agent stage asks the owner before executing it, and
    the unattended MCP door refuses it.
    """
    if not skill.enabled or not skill.runs_on(platform):
        return None
    values = resolve_slots(skill, slots or {}, resolvers)
    if values is None:
        return None
    try:
        if platform in skill.platform_steps or (skill.steps and platform not in skill.platforms):
            step_list = skill.platform_steps.get(platform) or skill.steps
            steps = [{**st, "args": _fill_args(st.get("args") or {}, values)} for st in step_list]
        else:
            spec = skill.platforms[platform]
            steps = [{
                "tool": "run_script",
                "args": {"script": _fill(spec.script, values, shell=True), "language": spec.shell},
                "timeout_seconds": spec.timeout_seconds,
                "capture": {"read_back_key": "skill_output"},
            }]
    except SkillError:
        return None
    flat_inputs = {k: (v.get("raw") if isinstance(v, dict) else v) for k, v in values.items()}
    wf: Dict[str, Any] = {
        "workflow": skill.workflow_name,
        "skill": skill.name,
        "inputs": {"platform": platform, **flat_inputs, "goal": goal},
        "slot_values": values,
        "read_only": skill.read_only,
        "destructive": skill.destructive,
        "steps": steps,
    }
    if skill.confirm:
        prompt = skill.confirm_prompt or f"Run '{skill.name.replace('_', ' ')}' now?"
        try:
            prompt = _fill(prompt, values, shell=False)
        except SkillError:
            pass
        wf["requires_confirmation"] = prompt
    return wf


def compile_for_goal(goal: str, skills: Dict[str, Skill], platform: str,
                     host_tools_set: Any = None, resolvers: Optional[Dict[str, Resolver]] = None) -> Optional[Dict[str, Any]]:
    """Route a goal to a skill and compile it, or None. The one call the service makes."""
    hit = match_skill(goal, skills)
    if not hit:
        return None
    wf = compile_skill_workflow(hit["skill"], platform, hit["slots"], goal=goal, resolvers=resolvers)
    if wf is None:
        return None
    if host_tools_set is not None:
        needed = {str(s.get("tool")) for s in wf["steps"] if not str(s.get("tool", "")).startswith("__")}
        if not needed.issubset(set(host_tools_set)):
            return None
    return wf


# ---------------------------------------------------------------- rendering
def render_skill_result(skill: Skill, context: Dict[str, Any], workflow: Optional[Dict[str, Any]] = None) -> str:
    """One renderer for every skill: the template over captured context. Never 'succeeded'."""
    payload = context.get("skill_output") if isinstance(context.get("skill_output"), dict) else {}
    stdout = str(payload.get("stdout") or "").strip()
    stderr = str(payload.get("stderr") or "").strip()
    exit_code = payload.get("exit_code")
    values: Dict[str, Any] = {k: v for k, v in (context or {}).items()}
    values.update({"stdout": stdout, "stderr": stderr, "exit_code": str(exit_code), "skill": skill.name})
    inputs = (workflow or {}).get("slot_values") if isinstance((workflow or {}).get("slot_values"), dict) else {}
    values.update(inputs)
    if skill.platforms and not skill.steps and not skill.platform_steps and not stdout:
        detail = stderr or (f"exit code {exit_code}" if exit_code not in (None, 0) else "no output")
        return f"I ran the {skill.name.replace('_', ' ')} check but got nothing readable back ({detail})."

    def _sub(m: re.Match) -> str:
        value = _lookup(values, m.group(1))
        if value is None:
            return ""
        if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            return "\n".join(f"- {_format_row(v)}" for v in value)
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, indent=2)
        return str(value)
    return _TEMPLATE_RE.sub(_sub, skill.render).strip()


def _format_row(row: Dict[str, Any]) -> str:
    """A window / process / file record as one readable line: the title or name first, the other
    scalar fields after it. A list of these is what a tool hands back; the owner should not read JSON."""
    lead = ""
    for key in ("title", "name", "app_id", "path"):
        if str(row.get(key) or "").strip():
            lead = str(row[key]).strip()
            break
    rest = [f"{k}: {v}" for k, v in row.items()
            if k not in ("title", "name", "app_id", "path", "window_handle", "ok")
            and isinstance(v, (str, int, float, bool)) and str(v).strip() != ""]
    if lead and rest:
        return f"{lead} ({', '.join(rest)})"
    return lead or ", ".join(rest) or json.dumps(row, ensure_ascii=False)


# ---------------------------------------------------------------- exposure
def registry_entries(skills: Dict[str, Skill]) -> Dict[str, Dict[str, Any]]:
    return {
        s.workflow_name: {
            "version": "1.0.0", "phase": "skill_pack",
            "release_state": "released" if s.enabled else "disabled",
            "trust_label": "desktop_assist", "description": s.description,
            "read_only": s.read_only, "destructive": s.destructive, "confirm": s.confirm,
            "platforms": sorted(set(s.platforms) | set(s.platform_steps)) or ["windows", "darwin", "linux"],
            "source": s.source_path,
        }
        for s in skills.values()
    }


def mcp_tool_specs(skills: Dict[str, Skill]) -> List[Dict[str, Any]]:
    """Every enabled skill as an MCP tool. A confirm skill is listed with the flag so a client can
    see it needs the owner; the call path refuses it unattended."""
    specs: List[Dict[str, Any]] = []
    for s in sorted(skills.values(), key=lambda x: x.name):
        if not s.enabled:
            continue
        props = {name: {"type": "string", "description": f"the {name} from the request"} for name in s.slots}
        specs.append({
            "name": s.mcp_tool_name,
            "description": s.description + (" (requires the owner's confirmation; not runnable unattended)" if s.confirm else ""),
            "inputSchema": {"type": "object", "properties": props, "required": list(s.slots)},
            "_meta": {"openfist/skill": s.name, "openfist/read_only": s.read_only,
                      "openfist/destructive": s.destructive, "openfist/confirm": s.confirm},
        })
    return specs


def describe(skills: Dict[str, Skill], errors: List[Dict[str, str]], stats: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    stats = stats or {}
    rows = []
    for s in sorted(skills.values(), key=lambda x: x.name):
        st = stats.get(s.name) or {}
        runs = int(st.get("runs") or 0)
        ok = int(st.get("ok") or 0)
        rows.append({
            "name": s.name, "description": s.description, "enabled": s.enabled,
            "read_only": s.read_only, "destructive": s.destructive, "confirm": s.confirm,
            "kind": "steps" if (s.steps or s.platform_steps) else "script",
            "platforms": sorted(set(s.platforms) | set(s.platform_steps)) or ["windows", "darwin", "linux"],
            "slots": list(s.slots), "examples": list(s.examples), "source": s.source_path,
            "runs": runs, "ok": ok, "success_rate": (round(ok / runs, 3) if runs else None),
            "last_used": st.get("last_used"), "last_error": st.get("last_error") or "",
        })
    return {"count": len(rows), "skills": rows, "errors": list(errors), "generated_at": time.time()}
