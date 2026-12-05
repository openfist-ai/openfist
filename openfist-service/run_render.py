"""run_render.py -- the reply's last mile (11cr seam, twenty-seventh): the criteria block and the collapsed trace
under an answer, and the trace-alignment stamps. Pure functions of dicts; nothing here reads state or talks to a model."""
import os
from typing import Any, Dict, List

# 11df (the owner, 2026-10-04): "Clean up the answer outputs to just contain the answer. I don't want any debug or test
# info in there anymore." The reply is the answer; the criteria block and the step list stay in the run record (the
# "Thinking" panel, the ledger, the run history) and come back under the answer only with OPENFIST_SHOW_RUN_DETAILS=true.
# What is never hidden: WHY a run was blocked, and that a run was not confirmed -- an answer is not a debug line.


def show_run_details() -> bool:
    return os.getenv("OPENFIST_SHOW_RUN_DETAILS", "false").strip().lower() in {"1", "true", "yes", "on"}


def compose_evidence_backed_response(
    base_response: str,
    mapping: Dict[str, Any],
    evidence_blocks: List[Dict[str, Any]],
) -> str:
    response_text = str(base_response or "").strip()
    safe_mapping = mapping if isinstance(mapping, dict) else {}
    mappings = safe_mapping.get("mappings") if isinstance(safe_mapping.get("mappings"), list) else []
    unmet = [str(item).strip() for item in (safe_mapping.get("unmet") or []) if str(item).strip()]

    lines: List[str] = []
    if response_text:
        lines.append(response_text)
    else:
        lines.append("Done.")

    if not show_run_details():
        if unmet:
            lines.append("")
            for reason in unmet[:4]:
                lines.append(f"> **Blocked:** {reason}")
        elif any(isinstance(m, dict) and not m.get("satisfied") for m in mappings):
            lines.append("")
            lines.append("> **Not confirmed:** I could not verify that this worked. Say **work on it** and I'll keep at it in the background.")   # 11dh
        return "\n".join(lines).strip()

    # --- Criteria section (concise) ---
    met_count = sum(1 for m in mappings if isinstance(m, dict) and m.get("satisfied"))
    total_count = len(mappings)
    if total_count > 0:
        lines.append("")
        lines.append(f"---")
        lines.append(f"**Results: {met_count}/{total_count} criteria met**")
        for item in mappings:
            if not isinstance(item, dict):
                continue
            criterion = str(item.get("criterion") or "").strip()
            satisfied = bool(item.get("satisfied", False))
            icon = "\u2705" if satisfied else "\u274c"  # ✅ or ❌
            lines.append(f"- {icon} {criterion}")
    # Say WHY it was blocked, not just that it was. The gate already knows -- the
    # reason was going into the trace only, so the user saw "0/1 criteria met" with
    # no hint that the missing piece was a music backend. His rule is to say what
    # is missing rather than fail vaguely.
    if unmet:
        lines.append("")
        for reason in unmet[:4]:
            lines.append(f"> **Blocked:** {reason}")

    # --- Evidence section (collapsed by default, clean format) ---
    if evidence_blocks:
        ok_count = sum(1 for b in evidence_blocks if isinstance(b, dict) and b.get("ok"))
        lines.append("")
        lines.append(f"<details><summary>\U0001f4cb Execution trace ({ok_count}/{len(evidence_blocks)} steps succeeded)</summary>")
        lines.append("")
        for block in evidence_blocks[:12]:
            if not isinstance(block, dict):
                continue
            ok = bool(block.get("ok", False))
            icon = "\u2705" if ok else "\u274c"
            summary = str(block.get("summary") or "").strip()
            # Clean up tool= prefix into more readable format
            if summary.startswith("tool="):
                parts = summary.split(" ", 1)
                tool_name = parts[0].replace("tool=", "")
                rest = parts[1] if len(parts) > 1 else ""
                summary = f"`{tool_name}` {rest}".strip()
            elif summary.startswith("command="):
                parts = summary.split(" ", 1)
                cmd = parts[0].replace("command=", "")
                rest = parts[1] if len(parts) > 1 else ""
                summary = f"`{cmd}` {rest}".strip()
            lines.append(f"- {icon} {summary}")
        lines.append("")
        lines.append("</details>")

    return "\n".join(lines).strip()


def attach_trace_alignment_metadata(
    trace: List[Dict[str, Any]],
    run_context_token: str,
    contract_id: str,
) -> None:
    safe_run_token = str(run_context_token or "").strip()
    safe_contract_id = str(contract_id or "").strip()
    if not safe_run_token and not safe_contract_id:
        return
    for item in trace:
        if not isinstance(item, dict):
            continue
        if safe_run_token and not str(item.get("run_context_token") or "").strip():
            item["run_context_token"] = safe_run_token
        if safe_contract_id and not str(item.get("contract_id") or "").strip():
            item["contract_id"] = safe_contract_id
