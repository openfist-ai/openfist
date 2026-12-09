"""claude_burn.py -- 10bb TB1-TB3 (REQUIREMENTS 11fy): where a Claude Code session's tokens go.

The owner, 2026-12-08: OpenFist's frontline toward Claude Code is managing its context, "to reduce token burn on Claude
code instances". This is the one method every number in that track uses (the baseline, each fix's before/after, and
"is openfist saving claude code"), read from Claude Code's own transcript on this PC. Numbers only: nothing here keeps,
logs or returns transcript text.

How a session's input tokens are attributed. Every API call re-sends the whole context, so a tool result added at call
i is paid again on every later call until a compaction drops it. Each call's real input (uncached + cache write +
cache read, from its `usage`) is split over what is in context at that call: each item gets its estimated size
(characters / 4), scaled down if the estimates exceed the real input, and the rest is the session's fixed start (the
system prompt, the tools, CLAUDE.md, the start brief). The cost-weighted figure prices that split the way the API
does: an item new at this call was a cache write (x1.25), an older one a cache read (x0.1), output x5.

Categories, first match wins:
  repeated   a tool result identical to an earlier one in the session (the same output read twice)
  reread     a file or command read again after a compaction dropped it
  polling    waiting on a long job: sleeps, job_wait / job_list / job_tail, wait loops, BashOutput / TaskOutput
  records    REQUIREMENTS / PLAN / NOTES / DECISIONS files
  logs_tests logs, test runs and their output
  tools      every other tool result
  prompts    what he typed;  injected  hook and system additions after the start;  assistant  the model's own words
             and tool calls carried forward;  summary  a compaction's summary;  start  the fixed start (the residual)
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

CATEGORIES = ("start", "records", "logs_tests", "polling", "reread", "repeated", "tools", "prompts", "injected", "assistant", "summary")
LABELS = {"start": "start-of-session context", "records": "reading REQUIREMENTS/PLAN", "logs_tests": "logs and test output",
          "polling": "polling long jobs", "reread": "re-reading after compaction", "repeated": "repeated tool outputs",
          "tools": "other tool output", "prompts": "his prompts", "injected": "hook and system additions",
          "assistant": "Claude's own words and calls", "summary": "compaction summaries"}
WRITE_X, READ_X, OUT_X = 1.25, 0.1, 5.0
_RECORDS = re.compile(r"(?:REQUIREMENTS|PLAN|NOTES|DECISIONS)[^\\/\s\"']*\.md\b", re.I)
_LOGS = re.compile(r"\.log(?:\.\d+)?\b|\.(?:out|err)\.txt\b|\bpytest\b|\bunittest\b|\btest_\w+\.py\b|\btests[\\/]|docker(?:\s+compose)?\s+logs|"
                   r"journalctl|Get-EventLog|Get-WinEvent|evaluation[\\/]detached|lastfailed|\blog_digest\b|\btest_parse\b|\bnpm (?:run )?test\b", re.I)
_POLL = re.compile(r"\bsleep\b|Start-Sleep|\bjob_wait\b|\bjob_list\b|\bjobs_list\b|\bjob_tail\b|\bjob_result\b|\bwait\.py\b|Get-Job|"
                   r"Receive-Job|Wait-Job|\btail\s+-f\b|\bwatch\s|--status\b|\bjob_id\b|\$t\s*=\s*0", re.I)
_POLL_TOOLS = re.compile(r"^(?:BashOutput|TaskOutput|Monitor|KillShell)$|job_(?:wait|list|tail|result)$|jobs_list$", re.I)


def _est(chars: int) -> int:
    return (int(chars) + 3) // 4


IMAGE_TOKENS = 1600                     # what the API charges for a typical screenshot; its base64 is ~40x that in characters


def _text_of(content: Any) -> str:
    """The characters a block costs in context: its text; an image or a document counts as IMAGE_TOKENS, not its base64."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(_text_of(c) for c in content if c is not None)
    if isinstance(content, dict):
        if content.get("type") in ("image", "document"):
            return " " * (IMAGE_TOKENS * 4)
        if "text" in content:
            return str(content.get("text") or "")
        if content.get("type") == "tool_result" or "content" in content:
            return _text_of(content.get("content"))
        return json.dumps(content, default=str)
    return "" if content is None else str(content)


def _target(name: str, inp: Dict[str, Any]) -> str:
    inp = inp if isinstance(inp, dict) else {}
    bits = [str(inp.get(k) or "") for k in ("file_path", "path", "command", "script", "pattern", "notebook_path", "url", "id", "job_id", "bash_id", "task_id")]
    return (name + " " + " ".join(b for b in bits if b)).strip()


def classify(name: str, target: str) -> str:
    """The category of a tool call's result, before the session-level checks (repeated, reread)."""
    if _POLL_TOOLS.search(name or "") or _POLL.search(target or ""):
        return "polling"
    if _RECORDS.search(target or ""):
        return "records"
    if _LOGS.search(target or ""):
        return "logs_tests"
    return "tools"


def _usage(row: Dict[str, Any]) -> Optional[Dict[str, int]]:
    msg = row.get("message") if isinstance(row.get("message"), dict) else {}
    u = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
    if not u:
        return None
    return {k: int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")}


def burn_session(rows: Iterable[Dict[str, Any]], hook: Optional[Callable[[str], int]] = None) -> Dict[str, Any]:
    """One transcript's rows -> numbers: calls, real token totals, and the per-category attribution (raw and weighted).

    TB4: `hook(prompt_text) -> characters` replays what OpenFist's prompt hook would add to each of his prompts. Each add
    is kept as numbers only, [call it arrives before, call a compaction dropped it or None, tokens], so the net can
    price it the same way as everything else (`addon_cost`)."""
    burn = {c: 0.0 for c in CATEGORIES}
    weighted = {c: 0.0 for c in CATEGORIES}
    added = {c: 0 for c in CATEGORIES}
    counts = {"calls": 0, "compactions": 0, "prompts": 0, "tool_results": 0, "polls": 0, "rereads": 0, "repeats": 0, "subagent_calls": 0}
    totals = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}
    live: List[List[Any]] = []          # [category, est, new_since_last_call]
    pending: Dict[str, Tuple[str, str]] = {}
    seen_hash: set = set()
    read_before: Dict[str, int] = {}    # target -> compaction epoch it was last read in
    epoch, start_tokens, first_at, model, cost = 0, 0, "", "", None
    seen_ids: set = set()
    tool_sizes: Dict[str, int] = {}     # the start's parts, from Claude Code's own record of the request shape
    system_tokens, used = 0, set()
    hook_adds: List[List[Any]] = []     # TB4: [first call it is in, call it left with a compaction or None, tokens]

    def add(cat: str, chars: int) -> None:
        e = _est(chars)
        if e <= 0:
            return
        live.append([cat, e, True])
        added[cat] += e

    for row in rows:
        if not isinstance(row, dict):
            continue
        first_at = first_at or str(row.get("timestamp") or "")
        t = row.get("type")
        if t == "cost-state" and isinstance(row.get("totalCostUSD"), (int, float)):
            cost = float(row["totalCostUSD"])
        if t == "api-request-shape" and isinstance(row.get("shape"), dict):
            shape = row["shape"]
            system_tokens = max(system_tokens, sum(_est(len(json.dumps(x, default=str))) for x in shape.get("system") or []))
            for tool in shape.get("tools") or []:
                if isinstance(tool, dict) and tool.get("name"):
                    tool_sizes[str(tool["name"])] = max(tool_sizes.get(str(tool["name"]), 0), _est(len(json.dumps(tool, default=str))))
        if row.get("subtype") == "compact_boundary":
            counts["compactions"] += 1
            epoch += 1
            live = []
            for h in hook_adds:
                if h[1] is None:
                    h[1] = counts["calls"]
            continue
        if row.get("isSidechain"):
            if t == "assistant" and _usage(row):
                mid = str((row.get("message") or {}).get("id") or row.get("requestId") or id(row))
                if mid not in seen_ids:
                    seen_ids.add(mid)
                    counts["subagent_calls"] += 1
            continue
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        if t == "assistant":
            u = _usage(row)
            mid = str(msg.get("id") or row.get("requestId") or row.get("uuid") or id(row))   # one API reply is split over rows sharing its id
            if u and mid not in seen_ids:
                seen_ids.add(mid)
                model = model or str(msg.get("model") or "")
                counts["calls"] += 1
                for k, src in (("input", "input_tokens"), ("cache_write", "cache_creation_input_tokens"), ("cache_read", "cache_read_input_tokens"), ("output", "output_tokens")):
                    totals[k] += u[src]
                real = u["input_tokens"] + u["cache_creation_input_tokens"] + u["cache_read_input_tokens"]
                start_tokens = start_tokens or real
                cost_in = u["input_tokens"] + WRITE_X * u["cache_creation_input_tokens"] + READ_X * u["cache_read_input_tokens"]
                est = sum(i[1] for i in live)
                scale = min(1.0, real / est) if est else 1.0
                residual = max(0.0, real - est * scale)
                raw_w = {c: 0.0 for c in CATEGORIES}
                for cat, e, new in live:
                    burn[cat] += e * scale
                    raw_w[cat] += e * scale * (WRITE_X if new else READ_X)
                burn["start"] += residual
                raw_w["start"] += residual * (WRITE_X if counts["calls"] == 1 else READ_X)
                tot_w = sum(raw_w.values())
                for c in CATEGORIES:
                    weighted[c] += (raw_w[c] / tot_w * cost_in) if tot_w else 0.0
                weighted["assistant"] += OUT_X * u["output_tokens"]
                for item in live:
                    item[2] = False
            for b in msg.get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    add("assistant", len(str(b.get("text") or "")))
                elif b.get("type") == "tool_use":
                    name = str(b.get("name") or "")
                    used.add(name)
                    target = _target(name, b.get("input") or {})
                    pending[str(b.get("id"))] = (name, target)
                    add("assistant", len(json.dumps(b.get("input") or {}, default=str)))
            continue
        if t == "user":
            content = msg.get("content")
            if row.get("isCompactSummary"):
                add("summary", len(_text_of(content)))
                continue
            if isinstance(content, str) or (isinstance(content, list) and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)):
                text = _text_of(content)
                if row.get("isMeta") or text.lstrip().startswith(("<command-", "<local-command", "<system-reminder")):
                    add("injected", len(text))
                else:
                    counts["prompts"] += 1
                    add("prompts", len(text))
                    if hook is not None:
                        try:
                            extra = int(hook(text.strip()) or 0)
                        except Exception:  # noqa: BLE001 - a replay that fails adds nothing to the projection
                            extra = 0
                        if extra > 0:
                            hook_adds.append([counts["calls"], None, _est(extra)])
                continue
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict) or b.get("type") != "tool_result":
                    continue
                text = _text_of(b.get("content"))
                name, target = pending.get(str(b.get("tool_use_id")), ("", ""))
                counts["tool_results"] += 1
                digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest() if len(text) >= 200 else ""
                key = re.sub(r"\s+", " ", target)[:300]
                if digest and digest in seen_hash:
                    cat = "repeated"
                    counts["repeats"] += 1
                elif key and key in read_before and read_before[key] < epoch and name not in ("Edit", "Write", "MultiEdit"):
                    cat = "reread"
                    counts["rereads"] += 1
                else:
                    cat = classify(name, target)
                    counts["polls"] += 1 if cat == "polling" else 0
                if digest:
                    seen_hash.add(digest)
                if key:
                    read_before[key] = epoch
                add(cat, len(text))
            continue
        if t in ("attachment", "system") and counts["calls"]:
            rendered = row.get("rendered") if isinstance(row.get("rendered"), list) else []
            chars = sum(len(str((r or {}).get("content") or "")) for r in rendered if isinstance(r, dict))
            chars += len(str(row.get("hookAdditionalContext") or "")) if isinstance(row.get("hookAdditionalContext"), str) else 0
            add("injected", chars)
    real_in = totals["input"] + totals["cache_write"] + totals["cache_read"]
    return {"started": first_at, "model": model, **counts, "tokens_at_start": start_tokens, "input_tokens": real_in,
            "uncached_tokens": totals["input"], "cache_write_tokens": totals["cache_write"], "cache_read_tokens": totals["cache_read"], "output_tokens": totals["output"],
            "cost_usd": cost, "weighted_tokens": round(sum(weighted.values())),
            "start_parts": {"system": system_tokens, "tools": sum(tool_sizes.values()), "rest": max(0, start_tokens - system_tokens - sum(tool_sizes.values()))},
            "tool_tokens": tool_sizes, "tools_used": sorted(used),
            "burn": {c: round(v) for c, v in burn.items()}, "burn_weighted": {c: round(v) for c, v in weighted.items()}, "added": added,
            **({"hook_adds": hook_adds} if hook is not None else {})}


def summarize(sessions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Several sessions -> totals, per call, and each category's share of the input (raw) and of the cost (weighted)."""
    n_calls = sum(int(s.get("calls") or 0) for s in sessions)
    raw = {c: sum(int((s.get("burn") or {}).get(c) or 0) for s in sessions) for c in CATEGORIES}
    w = {c: sum(int((s.get("burn_weighted") or {}).get(c) or 0) for s in sessions) for c in CATEGORIES}
    tin, tw = sum(raw.values()) or 1, sum(w.values()) or 1
    return {"sessions": len(sessions), "calls": n_calls, "input_tokens": sum(int(s.get("input_tokens") or 0) for s in sessions),
            "output_tokens": sum(int(s.get("output_tokens") or 0) for s in sessions), "weighted_tokens": sum(w.values()),
            "compactions": sum(int(s.get("compactions") or 0) for s in sessions), "prompts": sum(int(s.get("prompts") or 0) for s in sessions),
            "cost_usd": round(sum(float(s.get("cost_usd") or 0) for s in sessions), 2),
            "per_call": {c: round(raw[c] / n_calls) if n_calls else 0 for c in CATEGORIES},
            "share": {c: round(100.0 * raw[c] / tin, 1) for c in CATEGORIES}, "share_weighted": {c: round(100.0 * w[c] / tw, 1) for c in CATEGORIES},
            "tokens_at_start": round(sum(int(s.get("tokens_at_start") or 0) for s in sessions) / len(sessions)) if sessions else 0}


def compare(before: Dict[str, Any], after: Dict[str, Any]) -> List[str]:
    """TB3: "is openfist saving claude code" -- each category's tokens per call, after connecting against the baseline."""
    if not before.get("calls") or not after.get("calls"):
        return []
    lines = []
    for c in sorted(CATEGORIES, key=lambda k: -int((before.get("per_call") or {}).get(k) or 0)):
        b, a = int(before["per_call"].get(c) or 0), int(after["per_call"].get(c) or 0)
        if not b and not a:
            continue
        pct = f"{round(100.0 * (a - b) / b):+d}%" if b else "new"
        lines.append(f"{LABELS[c]}: {b:,} -> {a:,} tokens per call ({pct})")
    return lines


# ------------------------------------------------------------------------------- TB2: trimming the start
# Tools Claude Code lets ONE project switch off in its own `.claude/settings.local.json` (documented keys only), and
# the value that switches each off. The connect writes a switch only when every measured session of that repo left
# the tool unused and he has not set the key himself; disconnect takes back only what it wrote.
SWITCHES = {"Artifact": ("enableArtifact", False)}


def unused_tools(sessions: List[Dict[str, Any]]) -> List[Tuple[str, int]]:
    """(tool, tokens it adds to every call) for tools present in the start but never called in any of these sessions,
    largest first."""
    used = set()
    sizes: Dict[str, int] = {}
    for s in sessions:
        used |= set(s.get("tools_used") or [])
        for name, tok in (s.get("tool_tokens") or {}).items():
            sizes[name] = max(sizes.get(name, 0), int(tok or 0))
    return sorted(((n, t) for n, t in sizes.items() if n not in used), key=lambda x: -x[1])


def trim_plan(sessions: List[Dict[str, Any]], settings: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The switches to write: a never-used tool Claude Code lets this project turn off, whose key he has not set."""
    if not sessions:
        return []
    out = []
    for name, tokens in unused_tools(sessions):
        if name in SWITCHES and SWITCHES[name][0] not in (settings or {}):
            key, value = SWITCHES[name]
            out.append({"tool": name, "key": key, "value": value, "tokens_per_call": tokens})
    return out


def projected_saving(sessions: List[Dict[str, Any]], tokens_per_call: int) -> Dict[str, int]:
    """TB2's before/after by the same method: the same sessions with `tokens_per_call` fewer in the start (each call's
    real input less that much; the first call's share was a cache write, the rest cache reads)."""
    calls = sum(int(s.get("calls") or 0) for s in sessions)
    firsts = sum(1 for s in sessions if int(s.get("calls") or 0))
    raw = tokens_per_call * calls
    weighted = round(tokens_per_call * (firsts * WRITE_X + (calls - firsts) * READ_X))
    return {"calls": calls, "raw_tokens": raw, "weighted_tokens": weighted}


# ------------------------------------------------------------------------------- TB4: what OpenFist adds, net
def addon_cost(sessions: List[Dict[str, Any]]) -> Dict[str, int]:
    """The prompt hook's replayed adds priced like everything else: an add of t tokens in context for n calls is t*n
    input tokens, a cache write once and cache reads after (t*(1.25 + 0.1*(n-1)) cost-weighted)."""
    raw, weighted, adds = 0, 0.0, 0
    for s in sessions:
        calls = int(s.get("calls") or 0)
        for first, last, tokens in s.get("hook_adds") or []:
            n = max(0, int(calls if last is None else last) - int(first))
            if n <= 0:
                continue
            adds += 1
            raw += int(tokens) * n
            weighted += int(tokens) * (WRITE_X + READ_X * (n - 1))
    return {"adds": adds, "raw_tokens": raw, "weighted_tokens": round(weighted)}


def net(sessions: List[Dict[str, Any]], *, fixed: Dict[str, int], saves: Dict[str, int]) -> Dict[str, Any]:
    """TB4: on the baseline's own calls, what connecting OpenFist ADDS against what it SAVES, in the same units.

    `fixed` -- tokens OpenFist puts in EVERY call, by part (its MCP tools as Claude Code sends them, the server's
    instructions, the start brief); `saves` -- tokens it takes out of every call, by part (TB2's trims). The prompt
    hook's adds come from each session's replay (`hook_adds`). Every part is priced by the method the baseline uses:
    raw input tokens, and cost-weighted (first call a cache write, the rest cache reads)."""
    calls = sum(int(s.get("calls") or 0) for s in sessions)
    hooks = addon_cost(sessions)
    parts: List[Dict[str, Any]] = []
    for name, tok in fixed.items():
        pr = projected_saving(sessions, int(tok))
        parts.append({"part": name, "side": "adds", "tokens_per_call": int(tok), "raw_tokens": pr["raw_tokens"], "weighted_tokens": pr["weighted_tokens"]})
    parts.append({"part": "prompt hook (records)", "side": "adds", "tokens_per_call": round(hooks["raw_tokens"] / calls) if calls else 0,
                  "raw_tokens": hooks["raw_tokens"], "weighted_tokens": hooks["weighted_tokens"], "adds": hooks["adds"],
                  "replayed": any("hook_adds" in s for s in sessions)})
    for name, tok in saves.items():
        pr = projected_saving(sessions, int(tok))
        parts.append({"part": name, "side": "saves", "tokens_per_call": int(tok), "raw_tokens": pr["raw_tokens"], "weighted_tokens": pr["weighted_tokens"]})
    add_raw = sum(p["raw_tokens"] for p in parts if p["side"] == "adds")
    add_w = sum(p["weighted_tokens"] for p in parts if p["side"] == "adds")
    save_raw = sum(p["raw_tokens"] for p in parts if p["side"] == "saves")
    save_w = sum(p["weighted_tokens"] for p in parts if p["side"] == "saves")
    per = (lambda v: round(v / calls) if calls else 0)
    return {"calls": calls, "sessions": len(sessions), "parts": parts,
            "adds_per_call": per(add_raw), "saves_per_call": per(save_raw), "net_per_call": per(save_raw - add_raw),
            "adds_weighted": add_w, "saves_weighted": save_w, "net_weighted": save_w - add_w,
            "net_weighted_per_call": per(save_w - add_w), "positive": calls > 0 and save_w - add_w > 0 and save_raw - add_raw > 0}
