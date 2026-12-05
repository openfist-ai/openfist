"""11bx -- LinkedIn and Indeed in assist mode: OpenFist prepares everything, the owner clicks.

Their own terms prohibit automated use (11bv), so this module never navigates, reads or fetches
anything from linkedin.com or indeed.com. Everything happens off their site:

  * the owner PASTES the posting (title, company, description, the questions the form asked);
    a board link alone names the board and is not fetched; company/title come from the pasted
    text, never guessed;
  * the PACKET: the resume to upload (best coverage of the posting), the fit score with reasons
    (job_discovery's scorer), and the answers to the questions those forms ask -- from the same
    answer memory job_apply keeps: contact details, authorization, sponsorship, clearance, salary,
    start date, remote/location, total years, and years-with-X for every skill the posting asks
    years for. Unknowns are ASKED once (same phone dialog) and remembered; essays get a grounded
    draft; nothing is invented;
  * COPIED, not typed: the packet is the answer and, when the host has a clipboard, goes on it;
  * LOGGED like any application (assist_prepared -> submitted (assisted) when he says he sent it),
    so the no-duplicates rule and outcome learning see these too.
"""
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import job_apply
import job_discovery
import job_outcomes

ASSIST_TOOLS: set = set()          # nothing on the host is required; clipboard_write is used when present
BOARD_LABELS = {"LinkedIn": "LinkedIn Easy Apply", "Indeed": "Indeed Apply", "Built In": "Built In"}

# The questions those forms ask, in the order the packet lists them, with the label shown.
STANDARD_QUESTIONS: List[Tuple[str, str]] = [
    ("first_name", "First name"), ("last_name", "Last name"), ("email", "Email"), ("phone", "Phone"),
    ("location", "Location"), ("linkedin_url", "LinkedIn profile"),
    ("work_authorization", "Authorized to work in the US?"), ("sponsorship", "Need sponsorship?"),
    ("clearance", "Security clearance?"), ("years_total", "Total years of experience"),
    ("salary", "Salary expectation"), ("start_date", "Start date / notice"),
    ("work_location_pref", "Remote / hybrid / on-site preference"),
]
# Which standard answers a packet must have before it is worth copying in; the rest are optional.
REQUIRED_KEYS = {"first_name", "last_name", "email", "phone", "work_authorization", "sponsorship"}

_YEARS_IN_JD = re.compile(
    r"(\d{1,2})\s*\+?\s*(?:or more\s+)?years?(?:'|s)?\s+(?:of\s+)?(?:professional\s+|hands-on\s+|relevant\s+|proven\s+|"
    r"industry\s+|recent\s+)?(?:experience\s+)?(?:with|in|using|of|working with|building|managing|leading)\s+"
    r"([A-Za-z][A-Za-z0-9+#./ -]{2,45}?)(?=[,.;:()\n]| and | or | including | such as |$)", re.I)
_SKIP_SKILL = {"experience", "a", "the", "an", "software", "related field", "a related field", "similar role", "which"}


def skills_with_years(description: str) -> List[Tuple[str, int]]:
    """'5+ years with Kubernetes' -> ('kubernetes', 5). The years asked for travel with the skill so the
    packet can say whether the stored answer clears the bar."""
    out: List[Tuple[str, int]] = []
    seen = set()
    for m in _YEARS_IN_JD.finditer(str(description or "")):
        skill = re.sub(r"\s+", " ", m.group(2)).strip(" .-").lower()
        skill = re.sub(r"^(a|an|the)\s+", "", skill)
        if not skill or skill in _SKIP_SKILL or len(skill) > 40 or skill in seen:
            continue
        seen.add(skill)
        out.append((skill, int(m.group(1))))
    return out[:12]


_TITLE_LINE = re.compile(r"^(?:title|role|position)\s*[:\-]\s*(.+)$", re.I | re.M)
_COMPANY_LINE = re.compile(r"^(?:company|employer)\s*[:\-]\s*(.+)$", re.I | re.M)
_AT_COMPANY = re.compile(r"\b(?:at|@)\s+([A-Z][A-Za-z0-9&.'-]*(?:\s+[A-Z][A-Za-z0-9&.'-]*){0,3})")
_ROLE_WORDS = re.compile(r"\b(engineer|manager|director|architect|lead|developer|scientist|analyst|designer|head of|vp|principal|staff)\b", re.I)


def parse_posting(text: str) -> Dict[str, str]:
    """Company and title from what the owner pasted -- explicit 'Company:' / 'Title:' lines first,
    then the first role-shaped line and an 'at <Company>' phrase. '' when nothing supports a value."""
    body = str(text or "").strip()
    company = title = ""
    m = _COMPANY_LINE.search(body)
    if m:
        company = m.group(1).strip()[:80]
    m = _TITLE_LINE.search(body)
    if m:
        title = m.group(1).strip()[:120]
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if not title:
        for ln in lines[:6]:
            if _ROLE_WORDS.search(ln) and len(ln) <= 90 and not ln.endswith("."):
                title = ln[:120]
                break
    if not company:
        m = _AT_COMPANY.search(body[:600])
        if m and m.group(1).lower() not in ("least", "a", "the", "linkedin", "indeed"):
            company = m.group(1).strip()[:80]
    return {"company": company, "title": title}


def _questions_in_text(text: str) -> List[str]:
    """Lines that read like form questions the owner pasted ('Are you willing to relocate?')."""
    out = []
    for ln in str(text or "").splitlines():
        s = ln.strip().lstrip("-*•0123456789. ")
        if s.endswith("?") and 8 <= len(s) <= 220:
            out.append(s)
    return out[:20]


_YES_NO_START = re.compile(r"^(are|do|did|does|have|has|will|would|can|could|is|were|may|should)\b", re.I)


def is_essay_shaped(key: str, question: str) -> bool:
    """A custom question that is not yes/no-shaped wants prose: 'Why do you want to work here?',
    'Describe a time…', 'Tell us about…' -- as opposed to 'Are you willing to relocate?'."""
    return key.startswith("q:") and not _YES_NO_START.match(str(question or "").strip())


def build_packet(db_path: Any, board: str, posting: str, company: str, title: str, url: str,
                 hits: List[Dict[str, Any]], prefs: Dict[str, str], taste: Dict[str, Tuple[int, int]]) -> Dict[str, Any]:
    """Everything known, and exactly what is missing. Deterministic; no model."""
    answers = job_apply.get_answers(db_path)
    aliases = job_apply._aliases(db_path)
    rows: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    for key, label in STANDARD_QUESTIONS:
        val = answers.get(key, "")
        if val:
            rows.append({"key": key, "label": label, "answer": val})
        elif key in REQUIRED_KEYS:
            missing.append({"key": key, "label": label, "options": ["Yes", "No"] if key in ("work_authorization", "sponsorship") else [], "long": False})
    for skill, years in skills_with_years(posting):
        key = "years:" + skill
        val = answers.get(key, "")
        if val:
            note = ""
            try:
                note = " (asks " + str(years) + "+)" + ("" if float(re.sub(r"[^0-9.]", "", val) or 0) >= years else " -- below the bar they name")
            except ValueError:
                note = f" (asks {years}+)"
            rows.append({"key": key, "label": f"Years with {skill}", "answer": val + note})
        else:
            missing.append({"key": key, "label": f"How many years of experience do you have with {skill}?", "options": [], "long": False})
    for q in _questions_in_text(posting):
        key = job_apply.resolve_key(q, aliases)
        if key in {r["key"] for r in rows} or key in {m["key"] for m in missing}:
            continue
        val = answers.get(key, "")
        if val:
            rows.append({"key": key, "label": q, "answer": val})
        elif key in job_apply.EEO_KEYS:
            rows.append({"key": key, "label": q, "answer": job_apply.DECLINE_TEXT + " (default)"})
        else:
            missing.append({"key": key, "label": q, "options": [], "long": is_essay_shaped(key, q)})
    resume = job_apply.choose_resume(hits, answers.get("resume_path", ""), job_outcomes.resume_priors(db_path))
    candidate = {"title": title, "department": "", "location": answers.get("location", ""), "remote": "remote" in posting.lower(),
                 "posted_at": ""}
    score, reasons = job_discovery.score_candidate(candidate, prefs, taste, hits)
    return {"board": board, "company": company, "title": title, "url": url, "resume": resume, "score": score,
            "reasons": reasons, "rows": rows, "missing": missing}


def render_packet(p: Dict[str, Any]) -> str:
    label = BOARD_LABELS.get(p.get("board", ""), p.get("board") or "the site")
    head = f"{p['company'] or 'This company'} — {p['title'] or 'the role'} ({label}). OpenFist does not drive {p.get('board') or 'that site'}; copy these in yourself."
    lines = [head, f"Fit {p['score']}/100" + (": " + "; ".join(p["reasons"][:3]) if p.get("reasons") else "")]
    resume = str(p.get("resume") or "")
    lines.append("Resume to upload: " + (resume.replace("\\", "/").rsplit("/", 1)[-1] if resume else "none matched -- pick one"))
    if p["rows"]:
        lines.append("Answers:")
        for r in p["rows"]:
            lines.append(f"- {r['label']}: {r['answer']}")
    if p.get("missing"):
        lines.append(f"Still needed ({len(p['missing'])}): " + "; ".join(m["label"] for m in p["missing"][:6]))
    lines.append("When it's sent, say \"I submitted it\" so it's logged and never applied to twice.")
    return "\n".join(lines)


def _paste_text(p: Dict[str, Any]) -> str:
    out = [f"{p['company']} — {p['title']}", "Resume: " + str(p.get("resume") or "")]
    out += [f"{r['label']}: {r['answer']}" for r in p["rows"]]
    return "\n".join(out)


# ------------------------------------------------------------------------- the run
async def _await_owner(ports: Any, run_id: str, timeout: float) -> str:
    deadline = ports.now() + float(timeout)
    while ports.now() < deadline:
        if ports.stopped(run_id):
            return "stopped"
        state = ports.state(run_id)
        if state in ("continue", "abort"):
            return state
        if getattr(ports, "sleep", None) is not None:
            await ports.sleep(1.0)
    return "timeout"


async def assist(url: str, posting: str, *, run_id: str, ports: Any, clipboard: bool = False) -> Dict[str, Any]:
    db = getattr(ports, "db_path", "") or ""
    board = job_apply.board_for(url) if url else ""
    if url and not board:
        return {"ok": False, "status": "not_a_board", "message": "That link is an employer's own form, so say \"apply to <link>\" and I'll fill it for you."}
    if not str(posting or "").strip():
        return {"ok": False, "status": "need_posting", "board": board,
                "message": (f"I won't drive {board or 'that site'} (its terms prohibit automated use), but I'll prepare everything. "
                            "Paste the posting -- title, company, description and any questions the form asks -- and say "
                            "\"help me apply\" with it. You'll get the resume to upload and every answer to copy in.")}
    meta = parse_posting(posting)
    company, title = meta["company"], meta["title"]
    if url:
        prior = job_apply.find_application(db, url)
        if prior and prior["status"] in ("submitted", "submitted (assisted)"):
            return {"ok": False, "status": "duplicate", "message": f"You already applied to this one ({prior['company']} -- {prior['title']}) on {str(prior['updated_at'])[:10]}."}
    hits = ports.search_docs(title + " " + posting[:1500]) if getattr(ports, "search_docs", None) else []
    packet = build_packet(db, board, posting, company, title, url, hits, job_discovery.get_preferences(db), job_discovery._taste(db))
    asked = 0
    if packet["missing"] and run_id:
        for m in packet["missing"]:
            if job_apply.is_essay_question(m):
                m["draft"] = await job_apply.draft_answer(ports, m["label"], company, title, posting)
        ports.open_pending(run_id, kind="job_questions", ats=(board or "board").lower(), company=company, title=title,
                           questions=packet["missing"], choices=["continue", "abort"],
                           prompt=f"{company or 'This posting'} -- {title or 'the role'}: {len(packet['missing'])} question(s) I don't have answers for. Answer once; I'll remember them.")
        try:
            answer = await _await_owner(ports, run_id, max(float(getattr(ports, "timeout_seconds", 0) or 0), job_apply.JOB_WAIT_SECONDS))
        finally:
            ports.clear_pending(run_id)
        if answer == "continue":
            asked = len(packet["missing"])
            run_only = job_apply.take_run_answers(run_id)
            packet = build_packet(db, board, posting, company, title, url, hits, job_discovery.get_preferences(db), job_discovery._taste(db))
            for key, val in run_only.items():
                packet["rows"].append({"key": key, "label": next((m["label"] for m in packet["missing"] if m["key"] == key), key), "answer": val})
            packet["missing"] = [m for m in packet["missing"] if m["key"] not in run_only]
    text = render_packet(packet)
    copied = False
    if clipboard:
        raw = await ports.execute_tool(tool="clipboard_write", args={"text": _paste_text(packet)}, timeout_seconds=20)
        inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
        copied = bool((inner or raw or {}).get("ok"))
        if copied:
            text += "\nThe answers are on your clipboard."
    if url or company:
        job_apply.log_application(db, url or f"assist:{company}:{title}", status="assist_prepared", company=company, title=title,
                                  ats=(board or "board").lower(), resume=packet["resume"], asked=asked, missing=len(packet["missing"]))
    return {"ok": True, "status": "prepared", "board": board, "company": company, "title": title, "score": packet["score"],
            "answers": len(packet["rows"]), "missing": len(packet["missing"]), "asked": asked, "copied": copied, "message": text}


def mark_submitted(db_path: Any) -> Dict[str, Any]:
    """'I submitted it': the most recent assist_prepared application becomes submitted (assisted)."""
    rows = job_apply.list_applications(db_path, limit=20)
    for r in rows:
        if r.get("status") == "assist_prepared":
            job_apply.log_application(db_path, r["url"], status="submitted (assisted)", app_id=r["id"], company=r.get("company"), title=r.get("title"))
            return {"ok": True, "message": f"Logged: applied to {r.get('company') or 'the company'} — {r.get('title') or 'the role'} (assisted). It won't be applied to twice."}
    return {"ok": False, "message": "I don't have a prepared application waiting to mark as submitted."}


# ------------------------------------------------------------------------- recognising the request
_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)
_ASSIST_RE = re.compile(r"\b(help me apply|assist (me )?(with|on)|prep(are)? (me |my )?(for|answers|application)|prepare (the |my )?(answers|application|packet)|apply)\b", re.I)
_SUBMITTED_RE = re.compile(r"^\s*i\s+(just\s+)?((submitted|applied)\b(\s+(it|that|the application|my application|the job|for it))?|sent\s+(the|my)\s+application)\s*[.!]?\s*$", re.I)


def parse_assist_request(goal: str) -> Optional[Dict[str, Any]]:
    text = str(goal or "").strip()
    if not text:
        return None
    if _SUBMITTED_RE.match(text):
        return {"action": "submitted"}
    urls = _URL_RE.findall(text)
    board_url = next((u for u in urls if job_apply.board_for(u)), "")
    has_verb = bool(_ASSIST_RE.search(text))
    explicit = bool(re.search(r"\b(help me apply|assist|prep|prepare)\b", text, re.I))
    if board_url and has_verb:
        posting = text.replace(board_url, " ")
        posting = re.sub(r"^\W*(help me apply( to| for)?|apply to|assist (me )?(with|on)|prep(are)?( me| my)?( for| answers| application)?)\W*", "", posting.strip(), flags=re.I)
        return {"action": "assist", "url": board_url, "posting": posting.strip() if len(posting.strip()) > 40 else ""}
    if explicit and not urls and len(text) > 120:
        posting = re.sub(r"^\W*(help me apply( to| for)?|assist (me )?(with|on)|prep(are)?( me| my)?( for| answers| application| the answers)?)\W*[:\-]?\s*", "", text, flags=re.I)
        return {"action": "assist", "url": "", "posting": posting.strip()}
    return None


def compile_job_assist(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_assist_request(goal)
    if not parsed:
        return None
    tools = {str(t).lower() for t in (host_tools_set or set())}
    inputs = dict(parsed, clipboard="clipboard_write" in tools)
    return {"workflow": "job.assist", "evidence": "captured", "terminal": True, "inputs": inputs,
            "steps": [{"tool": "__job_assist__", "args": inputs}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    if args.get("action") == "submitted":
        r = mark_submitted(getattr(ports, "db_path", "") or "")
        public = {"action": "submitted", "ok": r["ok"]}
        return {"key": "job_assist", "ok": r["ok"], "result": public, "public": public, "summary": r["message"]}
    r = await assist(str(args.get("url") or ""), str(args.get("posting") or ""), run_id=str(run_id), ports=ports,
                     clipboard=bool(args.get("clipboard")))
    public = {k: r.get(k) for k in ("ok", "status", "board", "company", "title", "score", "answers", "missing", "asked", "copied") if k in r}
    return {"key": "job_assist", "ok": bool(r.get("ok")), "result": public, "public": public, "summary": str(r.get("message") or "")}
