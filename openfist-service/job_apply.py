"""11bv -- apply to a job on the employer's own application form, and get better at it every time.

The owner asked for repetitive tasks to be automated, starting with job applications, "with pattern
recognition". Four patterns are recognised and remembered, all locally:

  * the SITE -- which applicant-tracking system a link is (Greenhouse, Lever, Ashby, ...), so the
    right resume input and application page are known before the page is read;
  * the FIELD -- a label on any form ("Legal first name", "Mobile", "LinkedIn Profile") mapped to one
    canonical key, so a Greenhouse form and a Lever form ask for the same thing by the same name;
  * the QUESTION -- the recurring screening questions (work authorization, sponsorship, salary,
    years with X, clearance, how did you hear) resolved to one key however they are worded; the
    owner answers each ONCE, and a question he has answered before is never asked again. A wording
    he has never seen is asked once and remembered as an alias of the key he chose;
  * the APPLICATION -- every application is logged, so the same job is never applied to twice.

What it will not do, structurally:
  * drive LinkedIn, Indeed or Built In themselves -- all three prohibit automated use in their own
    terms (REQUIREMENTS 11bv); a board link gets an explanation and a request for the employer link;
  * guess. An experience claim, a salary, an authorization answer with no stored answer is ASKED.
    Demographic (EEO) questions default to "decline to self-identify" unless he set an answer;
  * submit without him. The filled form stops at a confirm on his phone; Submit happens only on Yes;
  * create an account or type a password (Workday's account wall is his, like any sign-in -- 11v).

Nothing here imports openfist_main; browser tools, the owner's pending-input door and the document
index arrive as ports (the same Ports object credential_gate uses).
"""
import json
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import campaigns

JOB_WAIT_SECONDS = 900.0
MAX_FORM_PASSES = 2
DECLINE_TEXT = "Decline to self-identify"

# ------------------------------------------------------------------------- which site is this
BOARD_HOSTS = {"linkedin.com": "LinkedIn", "indeed.com": "Indeed", "builtin.com": "Built In"}
BOARD_MESSAGE = (
    "{board}'s terms prohibit automated use of their site, so I won't drive it (REQUIREMENTS 11bv). "
    "Open the listing, press Apply, and send me the link of the page you land on -- the employer's "
    "own application form -- and I'll fill that one. Or paste the posting and say \"help me apply\" "
    "and I'll prepare the resume and every answer for you to copy in (assist mode, 11bx).")
_ATS_HOSTS = [
    ("greenhouse", ("greenhouse.io",)),
    ("lever", ("lever.co",)),
    ("ashby", ("ashbyhq.com",)),
    ("workday", ("myworkdayjobs.com", "myworkday.com", "workday.com")),
    ("icims", ("icims.com",)),
    ("smartrecruiters", ("smartrecruiters.com",)),
]
SUPPORTED_ATS = {"greenhouse", "lever", "ashby"}
ACCOUNT_WALL_ATS = {"workday"}
RESUME_SELECTORS = {
    "greenhouse": ['input#resume', 'input[type="file"][id*="resume" i]', 'input[type="file"]'],
    "lever": ['input[name="resume"]', 'input[type="file"]'],
    "ashby": ['input[type="file"][id*="resume" i]', 'input[type="file"]'],
    "generic": ['input[type="file"][name*="resume" i]', 'input[type="file"][id*="resume" i]', 'input[type="file"]'],
}


def _host(url: str) -> str:
    return (urlparse(str(url or "").strip()).hostname or "").lower().removeprefix("www.")


def board_for(url: str) -> str:
    host = _host(url)
    for domain, name in BOARD_HOSTS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return ""


def ats_for(url: str) -> str:
    host = _host(url)
    for name, domains in _ATS_HOSTS:
        if any(host == d or host.endswith("." + d) for d in domains):
            return name
    return "generic"


def application_url(url: str, ats: str) -> str:
    """The page the form lives on. Lever and Ashby put it one step below the listing."""
    u = str(url or "").strip().split("#")[0].rstrip("/")
    if ats == "lever" and not u.endswith("/apply"):
        return u + "/apply"
    if ats == "ashby" and not u.endswith("/application"):
        return u + "/application"
    return u


def normalize_url(url: str) -> str:
    """One key per job however the link was copied: no scheme, no query, no /apply suffix. Indeed is the
    exception that proves the rule: its job id lives in the query (jk=), so that one parameter is kept."""
    p = urlparse(str(url or "").strip())
    path = re.sub(r"/(apply|application)/?$", "", (p.path or "").rstrip("/"))
    host = (p.hostname or "").lower().removeprefix("www.")
    if "indeed." in host:
        jk = re.search(r"(?:^|&)jk=([^&]+)", p.query or "")
        return (host + "/viewjob?jk=" + jk.group(1)).lower() if jk else (host + path).lower()
    return (host + path).lower()


def company_from_url(url: str, ats: str) -> str:
    parts = [s for s in (urlparse(str(url or "")).path or "").split("/") if s]
    if ats in SUPPORTED_ATS and parts:
        return parts[0].replace("-", " ").strip().title()
    return _host(url)


# ------------------------------------------------------------------------- field / question keys
def normalize_label(label: str) -> str:
    text = str(label or "").lower()
    text = re.sub(r"\(\s*(required|optional)\s*\)", " ", text)
    text = text.replace("*", " ")
    text = re.sub(r"[^a-z0-9+#./ -]+", " ", text)
    return re.sub(r"\s+", " ", text).strip(" .-")


def is_required(label: str) -> bool:
    raw = str(label or "")
    return raw.rstrip().endswith("*") or "(required)" in raw.lower() or bool(re.search(r"\*\s*$", raw))


# Short labels are contact fields; longer ones are questions. "Location" is a field; "Are you willing
# to relocate to our New York City office?" is a question about relocation, not a city.
_CONTACT_RULES: List[Tuple[str, str]] = [
    ("preferred_name", r"\bpreferred (first )?name\b|\bnickname\b"),
    ("first_name", r"\b(legal )?first name\b|\bgiven name\b"),
    ("last_name", r"\b(legal )?last name\b|\bsurname\b|\bfamily name\b"),
    ("full_name", r"^(legal |full )?name$|^your name$|^full (legal )?name\b"),
    ("email", r"\be-?mail\b"),
    ("phone", r"\bphone\b|\bmobile\b|\bcell\b"),
    ("linkedin_url", r"\blinkedin\b"),
    ("github_url", r"\bgithub\b"),
    ("portfolio_url", r"\bportfolio\b|\bwebsite\b|\bpersonal (site|url)\b|\bblog\b|\bother url\b"),
    ("current_company", r"^current (company|employer)$"),
    ("current_title", r"^current (job )?(title|role|position)$"),
    ("location", r"^(current )?location\b|^(current )?city\b|^location city\b"),
    ("resume", r"\bresume\b|\bcv\b|\bcurriculum vitae\b"),
    ("cover_letter", r"\bcover letter\b"),
]
_QUESTION_RULES: List[Tuple[str, str]] = [
    ("eeo_hispanic", r"\bhispanic\b|\blatin[oax]\b"),
    ("eeo_race", r"\brace\b|\bethnicit"),
    ("eeo_gender", r"^gender\b|\bgender identity\b|^sex$|\bwhat is your gender\b"),
    ("eeo_veteran", r"\bveteran\b"),
    ("eeo_disability", r"\bdisabilit"),
    ("eeo_orientation", r"\bsexual orientation\b|\blgbt"),
    ("pronouns", r"\bpronoun"),
    ("work_authorization", r"authori[sz]ed to work|eligible to work|work authori[sz]ation|legally (able|permitted|allowed) to work|right to work"),
    ("sponsorship", r"\bsponsor|\bvisa\b"),
    ("clearance", r"\bclearance\b"),
    ("salary", r"\bsalary\b|\bcompensation\b|\bpay (expectation|range)|\bdesired pay\b|\bexpected (base|pay|comp)"),
    ("start_date", r"\bnotice period\b|\bstart date\b|when can you start|earliest (start|available)|available to start"),
    ("relocation", r"\brelocat"),
    ("work_location_pref", r"\bremote\b|\bhybrid\b|\bon-?site\b|\bin (the )?office\b|\bcommut"),
    ("how_heard", r"how did you (hear|find|learn)|where did you (hear|find|see)|\breferral source\b|^source$"),
    ("referred_by", r"\breferred by\b|\bwho referred\b|\breferral name\b|\breferrer\b"),
    ("former_employee", r"\b(previously|ever|before) (been )?(worked|employed)\b|\bformer employee\b|\bworked (for|at|here) before\b"),
    ("age_18", r"\b(18|eighteen) (years|or older)\b|\blegal age\b"),
    ("consent", r"\b(agree|acknowledge|consent|certify)\b.*\b(privacy|terms|policy|accurate|true|information|processing|data)\b|\bprivacy (policy|notice)\b"),
]
_YEARS_SKILL = re.compile(
    r"years (?:of )?(?:professional |hands-on |relevant |work |industry )?(?:experience|exp)\w* "
    r"(?:do you have )?(?:with|in|using|working with) (?P<skill>[a-z0-9 .+#/-]{1,40}?)\s*\??$")
_YEARS_SKILL_B = re.compile(r"^(?:how many )?years (?:of )?(?P<skill>[a-z0-9.+#/-]+(?: [a-z0-9.+#/-]+){0,2}) experience\??$")
_YEARS_TOTAL = re.compile(
    r"^(?:how many )?(?:total )?years (?:of )?(?:professional |relevant |work |industry )?experience(?: do you have)?\??$")
EEO_KEYS = {"eeo_gender", "eeo_race", "eeo_hispanic", "eeo_veteran", "eeo_disability", "eeo_orientation"}
_DECLINE_RE = re.compile(r"decline|prefer not|don.?t wish|do not wish|choose not|not to (say|answer|disclose|self)|i don.?t want|rather not", re.I)


def canonical_key(label: str) -> str:
    """The key a label means, or '' when no rule knows it (it becomes a remembered custom question)."""
    norm = normalize_label(label)
    if not norm:
        return ""
    m = _YEARS_SKILL.search(norm) or _YEARS_SKILL_B.search(norm)
    if m:
        return "years:" + re.sub(r"\s+", " ", m.group("skill")).strip(" .?")
    if _YEARS_TOTAL.search(norm):
        return "years_total"
    short = len(norm.split()) <= 5
    for key, pattern in (_CONTACT_RULES + _QUESTION_RULES) if short else _QUESTION_RULES:
        if re.search(pattern, norm):
            return key
    return ""


def _tokens(text: str) -> set:
    return {t for t in normalize_label(text).split() if len(t) > 2}


# ------------------------------------------------------------------------- local memory
_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS job_answers (key TEXT PRIMARY KEY, answer TEXT NOT NULL,
       label TEXT, updated_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS job_label_aliases (label_norm TEXT PRIMARY KEY, key TEXT NOT NULL,
       ats TEXT, hits INTEGER DEFAULT 1, updated_at TEXT)""",
    # job_applications is a view over campaign_outcomes (kind='job') since 11ch -- see campaigns.py
]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    campaigns.ensure(conn)                   # the generic tables and the job views over them, first
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


def get_answers(db_path: Any) -> Dict[str, str]:
    with _conn(db_path) as conn:
        return {k: a for k, a in conn.execute("SELECT key, answer FROM job_answers")}


def remember_answer(db_path: Any, key: str, answer: str, label: str = "") -> None:
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO job_answers(key, answer, label, updated_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(key) DO UPDATE SET answer=excluded.answer, label=excluded.label, updated_at=excluded.updated_at",
                     (key, str(answer), str(label or ""), _now()))


def learn_alias(db_path: Any, label: str, key: str, ats: str = "") -> None:
    norm = normalize_label(label)
    if not norm or not key:
        return
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO job_label_aliases(label_norm, key, ats, hits, updated_at) VALUES(?,?,?,1,?) "
                     "ON CONFLICT(label_norm) DO UPDATE SET key=excluded.key, hits=hits+1, updated_at=excluded.updated_at",
                     (norm, key, ats, _now()))


def _aliases(db_path: Any) -> Dict[str, str]:
    with _conn(db_path) as conn:
        return {n: k for n, k in conn.execute("SELECT label_norm, key FROM job_label_aliases")}


def resolve_key(label: str, aliases: Dict[str, str]) -> str:
    """Learned wording first (exact, then a near-identical one), then the built-in rules, then the
    label itself as a custom question -- so an answer given once is found again next time."""
    norm = normalize_label(label)
    if norm in aliases:
        return aliases[norm]
    rule = canonical_key(label)
    if rule:
        return rule
    mine = _tokens(label)
    best, best_score = "", 0.0
    for known, key in aliases.items():
        theirs = {t for t in known.split() if len(t) > 2}
        if mine and theirs:
            score = len(mine & theirs) / len(mine | theirs)
            if score > best_score:
                best, best_score = key, score
    if best_score >= 0.8:
        return best
    return "q:" + norm


def find_application(db_path: Any, url: str) -> Optional[Dict[str, Any]]:
    with _conn(db_path) as conn:
        row = conn.execute("SELECT id, status, company, title, updated_at FROM job_applications "
                           "WHERE url_norm=? ORDER BY id DESC LIMIT 1", (normalize_url(url),)).fetchone()
    return {"id": row[0], "status": row[1], "company": row[2], "title": row[3], "updated_at": row[4]} if row else None


def log_application(db_path: Any, url: str, *, status: str, app_id: Optional[int] = None, **fields: Any) -> int:
    detail = json.dumps({k: v for k, v in fields.items() if k not in ("company", "title", "ats", "resume")}, default=str)
    with _conn(db_path) as conn:
        if app_id:
            conn.execute("UPDATE job_applications SET status=?, company=COALESCE(?,company), title=COALESCE(?,title), "
                         "ats=COALESCE(?,ats), resume=COALESCE(?,resume), detail_json=?, updated_at=? WHERE id=?",
                         (status, fields.get("company"), fields.get("title"), fields.get("ats"), fields.get("resume"),
                          detail, _now(), app_id))
            return int(app_id)
        conn.execute("INSERT INTO job_applications(url, url_norm, company, title, ats, resume, status, detail_json, "
                     "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (url, normalize_url(url), fields.get("company"), fields.get("title"), fields.get("ats"),
                      fields.get("resume"), status, detail, _now(), _now()))
        # the row went in through a view (11ch): lastrowid does not survive an INSTEAD OF trigger, the row does
        return int(conn.execute("SELECT MAX(id) FROM job_applications WHERE url_norm=?", (normalize_url(url),)).fetchone()[0])


def list_applications(db_path: Any, limit: int = 50) -> List[Dict[str, Any]]:
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT id, url, company, title, ats, resume, status, created_at, updated_at "
                            "FROM job_applications ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    cols = ("id", "url", "company", "title", "ats", "resume", "status", "created_at", "updated_at")
    return [dict(zip(cols, r)) for r in rows]


# ------------------------------------------------------------------------- reading the form
_OPTION_ROLES = {"option", "radio", "menuitemradio", "checkbox", "menuitemcheckbox"}
_SUBMIT_RE = re.compile(r"^(submit( your)?( application)?|apply( now| for this job)?|send( my)? application)$", re.I)


def parse_fields(nodes: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
    """Accessibility nodes -> form fields, and the submit button's name ('' if none)."""
    fields: List[Dict[str, Any]] = []
    submit = ""
    i = 0
    while i < len(nodes):
        n = nodes[i] if isinstance(nodes[i], dict) else {}
        role, name, depth = str(n.get("role") or ""), str(n.get("name") or "").strip(), int(n.get("depth") or 0)
        if role == "button" and _SUBMIT_RE.match(normalize_label(name)):
            submit = name
        if role in ("combobox", "listbox", "radiogroup", "group"):
            options, j = [], i + 1
            while j < len(nodes) and int(nodes[j].get("depth") or 0) > depth:
                if str(nodes[j].get("role") or "") in _OPTION_ROLES and str(nodes[j].get("name") or "").strip():
                    options.append(str(nodes[j]["name"]).strip())
                j += 1
            child_roles = {str(nodes[k].get("role") or "") for k in range(i + 1, j)}
            if role == "group" and not (child_roles & {"radio", "checkbox"}):
                i += 1
                continue
            if name:
                control = "select" if role in ("combobox", "listbox") else ("checkgroup" if "checkbox" in child_roles and "radio" not in child_roles else "radio")
                fields.append({"kind": "choice", "control": control, "role": role, "label": name, "options": options,
                               "value": str(n.get("value") or ""), "required": is_required(name)})
            i = j if role != "combobox" else i + 1
            continue
        if role in ("textbox", "searchbox", "spinbutton") and name:
            fields.append({"kind": "text", "role": role, "label": name, "value": str(n.get("value") or ""),
                           "required": is_required(name), "long": bool(n.get("multiline"))})
        elif role == "checkbox" and name:
            fields.append({"kind": "check", "role": role, "label": name, "checked": bool(n.get("checked")),
                           "required": is_required(name)})
        i += 1
    return fields, submit


def match_option(answer: str, options: List[str]) -> str:
    a = normalize_label(answer)
    if not a or not options:
        return ""
    norm = {o: normalize_label(o) for o in options}
    for o, n in norm.items():
        if n == a:
            return o
    if a in ("yes", "no"):
        for o, n in norm.items():
            if n.split(" ")[0].rstrip(",") == a:
                return o
        return ""
    for o, n in norm.items():
        if n.startswith(a) or a.startswith(n):
            return o
    mine = set(a.split())
    best, score = "", 0.0
    for o, n in norm.items():
        theirs = set(n.split())
        s = len(mine & theirs) / max(1, len(mine | theirs))
        if s > score:
            best, score = o, s
    return best if score >= 0.5 else ""


def option_signature(key: str, options: List[str]) -> str:
    """The same question with a different set of answer choices is a different pattern: "Yes" on one
    form and "I am authorized to work for any employer" on another must not overwrite each other."""
    if not options:
        return key
    return key + "::" + "|".join(sorted(normalize_label(o) for o in options))[:240]


def plan_fill(fields: List[Dict[str, Any]], answers: Dict[str, str], aliases: Dict[str, str]) -> Dict[str, Any]:
    """What to put in each field, and which required fields need the owner. Never invents a value."""
    actions: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    for f in fields:
        key = resolve_key(f["label"], aliases)
        if key == "resume" or key == "cover_letter":
            continue
        if f["kind"] == "text" and f.get("value"):
            continue
        variant = option_signature(key, f.get("options") or []) if f["kind"] == "choice" else key
        answer = answers.get(variant) or answers.get(key, "")
        if not answer and key in EEO_KEYS and f["kind"] == "choice":
            decline = next((o for o in f["options"] if _DECLINE_RE.search(o)), "")
            if decline:
                actions.append({**f, "key": key, "answer": decline, "option": decline, "default": True})
                continue
        if f["kind"] == "choice":
            option = match_option(answer, f["options"]) if answer else ""
            if option:
                actions.append({**f, "key": key, "answer": answer, "option": option})
            elif f["required"] or (answer and not option):
                missing.append({"key": key, "variant": variant, "label": f["label"], "options": f["options"], "long": False})
            continue
        if f["kind"] == "check":
            if answer:
                if normalize_label(answer) in ("yes", "true", "agree", "i agree", "checked") and not f.get("checked"):
                    actions.append({**f, "key": key, "answer": answer})
            elif f["required"]:
                missing.append({"key": key, "label": f["label"], "options": ["Yes", "No"], "long": False})
            continue
        if answer:
            actions.append({**f, "key": key, "answer": answer})
        elif f["required"]:
            missing.append({"key": key, "label": f["label"], "options": [], "long": bool(f.get("long"))})
    seen, unique_missing = set(), []
    for m in missing:
        if m["key"] not in seen:
            seen.add(m["key"])
            unique_missing.append(m)
    return {"actions": actions, "missing": unique_missing}


def _rx(label: str) -> str:
    """An exact, case-insensitive name match for a Playwright role selector."""
    return "/^" + re.escape(str(label)).replace("/", "\\/") + "$/i"


def action_call(a: Dict[str, Any], session_id: str) -> Tuple[str, Dict[str, Any]]:
    role, name = a.get("role", "textbox"), a["label"]
    if a["kind"] == "text":
        return "browser_type", {"session_id": session_id, "selector": f"role={role}[name={_rx(name)}]",
                                "text": a["answer"], "clear_first": True}
    if a["kind"] == "check":
        return "browser_click", {"session_id": session_id, "selector": f"role=checkbox[name={_rx(name)}]"}
    if a.get("control") == "select":
        return "browser_select_option", {"session_id": session_id, "selector": f"role={role}[name={_rx(name)}]",
                                         "label": a["option"]}
    inner = "checkbox" if a.get("control") == "checkgroup" else "radio"
    return "browser_click", {"session_id": session_id,
                             "selector": f"role={role}[name={_rx(name)}] >> role={inner}[name={_rx(a['option'])}]"}


# ------------------------------------------------------------------------- picking the resume
_RESUME_NAME = re.compile(r"resume|\bcv\b|curriculum", re.I)


def choose_resume(hits: List[Dict[str, Any]], preferred: str = "", priors: Optional[Dict[str, float]] = None) -> str:
    """The resume file whose passages best cover the listing. Only real resume files (.pdf/.docx).
    `priors` (11by, basename -> bonus) is what the outcomes taught: the resume that gets replies wins a close call."""
    scores: Dict[str, float] = {}
    for h in hits or []:
        path = str(h.get("source_path") or "")
        if not path or not _RESUME_NAME.search(str(h.get("filename") or path)):
            continue
        if not re.search(r"\.(pdf|docx)$", path, re.I):
            continue
        scores[path] = scores.get(path, 0.0) + float(h.get("covered") or 0) + 0.1
    for path in list(scores):
        scores[path] += float((priors or {}).get(path.replace("\\", "/").rsplit("/", 1)[-1], 0.0))
    best_path, best_rank = preferred, (-1.0, False)
    for path, score in scores.items():
        rank = (score, path == preferred)
        if rank > best_rank:
            best_path, best_rank = path, rank
    return best_path


# ------------------------------------------------------------------------- drafted essay answers (11bw)
DRAFT_SYSTEM = (
    "You draft a short first-person answer to one job-application question for the applicant. Use ONLY the facts in "
    "the applicant's document passages and the job listing below. Never invent employers, dates, numbers, titles or "
    "achievements; if the passages do not support a claim, leave it out. 3 to 6 sentences, plain prose, no headings, "
    "no placeholders like [X]. Write the answer only.")


# Essay answers are written for one company, so they are not remembered -- but this run still needs
# them. They ride here, keyed by run id, from the dialog's POST to the fill, then are dropped.
_RUN_ANSWERS: Dict[str, Dict[str, str]] = {}


def take_run_answers(run_id: Any) -> Dict[str, str]:
    return _RUN_ANSWERS.pop(str(run_id), {})


def is_essay_question(missing: Dict[str, Any]) -> bool:
    return bool(missing.get("long")) and str(missing.get("key") or "").startswith("q:")


async def draft_answer(ports: Any, question: str, company: str, title: str, listing: str) -> str:
    """A grounded draft for the owner to edit -- never sent on its own. '' when no model port or it fails."""
    chat = getattr(ports, "chat", None)
    if chat is None:
        return ""
    hits = ports.search_docs(question + " " + title + " " + listing[:600]) if getattr(ports, "search_docs", None) else []
    passages = "\n".join(f"- [{h.get('filename')}] {str(h.get('content') or '')[:500]}" for h in (hits or [])[:8])
    if not passages:
        return ""
    user = (f"Company: {company}\nRole: {title}\nQuestion: {question}\n\nApplicant's document passages:\n{passages}\n\n"
            f"Job listing (excerpt):\n{listing[:1200]}")
    try:
        reply = await chat([{"role": "system", "content": DRAFT_SYSTEM}, {"role": "user", "content": user}])
    except Exception:  # pylint: disable=broad-except
        return ""
    text = str((reply or {}).get("content") or ((reply or {}).get("message") or {}).get("content") or "").strip()
    text = re.sub(r"^```.*?\n|```$", "", text, flags=re.S).strip()
    if not text or re.search(r"\[[^\]]{1,30}\]", text):          # a placeholder means it guessed; no draft
        return ""
    return text[:1800]


# ------------------------------------------------------------------------- the owner's answers
def accept_answers(db_path: Any, run_id: Any, entry: Dict[str, Any], payload: Dict[str, Any]) -> str:
    """The pending-input POST for kind=job_questions. '' when stored, else why not (-> HTTP 400).
    Only keys the dialog asked are accepted; each answer is remembered with the wording it answered,
    which is how the next form's wording of the same question is recognised."""
    asked = {str(q.get("key")): q for q in (entry.get("questions") or []) if isinstance(q, dict)}
    answers = payload.get("answers") if isinstance(payload.get("answers"), dict) else {}
    empty = [q["label"] for k, q in asked.items() if not str(answers.get(k, "")).strip()]
    if empty:
        return "please answer: " + "; ".join(empty[:3])
    ats = str(entry.get("ats") or "")
    for key, q in asked.items():
        options = q.get("options") or []
        if options and str(answers.get(key, "")).strip() not in options:
            return f"'{answers.get(key)}' is not one of the choices for: {q.get('label', key)}"
    known = get_answers(db_path)
    for key, q in asked.items():
        value = str(answers.get(key, "")).strip()
        learn_alias(db_path, q.get("label", ""), key, ats)
        if is_essay_question(q):
            _RUN_ANSWERS.setdefault(str(run_id), {})[key] = value   # this application only
            continue
        variant = str(q.get("variant") or key)
        remember_answer(db_path, variant, value, q.get("label", ""))
        if variant != key and not known.get(key):
            remember_answer(db_path, key, value, q.get("label", ""))
    return ""


# ------------------------------------------------------------------------- the run
async def _call(ports: Any, tool: str, args: Dict[str, Any], timeout: Optional[int] = None) -> Dict[str, Any]:
    raw = await ports.execute_tool(tool=tool, args=args, timeout_seconds=int(timeout or ports.tool_timeout_seconds))
    inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
    inner = inner if isinstance(inner, dict) else {}
    ok = bool(inner.get("ok", (raw or {}).get("ok", False))) if inner else bool((raw or {}).get("ok", False))
    return {**inner, "ok": ok, "error": str(inner.get("error") or inner.get("detail") or (raw or {}).get("error") or "")}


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


def _result(status: str, ok: bool, message: str, **extra: Any) -> Dict[str, Any]:
    return {"ok": ok, "status": status, "message": message, **extra}


async def apply_to_job(url: str, *, run_id: str, ports: Any) -> Dict[str, Any]:
    url = str(url or "").strip()
    db = getattr(ports, "db_path", "") or ""
    if not url:
        return _result("refused", False, "No job link was given.")
    board = board_for(url)
    if board:
        return _result("refused_board", False, BOARD_MESSAGE.format(board=board), board=board, url=url)
    ats = ats_for(url)
    if ats in ACCOUNT_WALL_ATS:
        return _result("unsupported", False,
                       "This is a Workday application, which needs an account per employer. I don't create "
                       "accounts, and Workday isn't supported yet -- apply there directly.", ats=ats, url=url)
    prior = find_application(db, url)
    if prior and prior["status"] == "submitted":
        return _result("duplicate", False, f"You already applied to this job ({prior['company']} -- {prior['title']}) "
                                           f"on {str(prior['updated_at'])[:10]}; not applying twice.", url=url)
    if not run_id:
        return _result("refused", False, "Can't ask you to confirm (no live session), so nothing was done.")

    company, title = company_from_url(url, ats), ""
    app_id = log_application(db, url, status="preparing", company=company, ats=ats)
    opened = await _call(ports, "browser_session_open", {"browser": "chromium"})
    sid = str(opened.get("session_id") or "")
    if not sid:
        log_application(db, url, status="failed", app_id=app_id, error=opened.get("error"))
        return _result("failed", False, f"Couldn't open the browser: {opened.get('error') or 'no session'}.")
    try:
        form_url = application_url(url, ats)
        nav = await _call(ports, "browser_navigate", {"session_id": sid, "url": form_url}, 60)
        if not nav["ok"]:
            log_application(db, url, status="failed", app_id=app_id, error=nav["error"])
            return _result("failed", False, f"Couldn't open the application page: {nav['error']}.")
        page = await _call(ports, "browser_extract", {"session_id": sid})
        title = str(page.get("title") or "").split("|")[0].split(" - ")[0].strip()[:120] or title
        listing = " ".join([title, str(page.get("text") or "")[:1500]])

        # the resume first: Greenhouse and Lever autofill the form from it, and filled fields are skipped
        hits = ports.search_docs(listing) if getattr(ports, "search_docs", None) else []
        resume = choose_resume(hits, get_answers(db).get("resume_path", ""), ports.resume_priors() if getattr(ports, "resume_priors", None) else None)
        uploaded = False
        if resume:
            for sel in RESUME_SELECTORS.get(ats, RESUME_SELECTORS["generic"]):
                up = await _call(ports, "browser_upload", {"session_id": sid, "selector": sel, "path": resume})
                if up["ok"]:
                    uploaded = True
                    break
            if uploaded and getattr(ports, "sleep", None) is not None:
                await ports.sleep(3.0)

        filled: List[str] = []
        asked: List[str] = []
        failed: List[str] = []
        submit_name = ""
        run_only: Dict[str, str] = {}
        for _pass in range(MAX_FORM_PASSES):
            snap = await _call(ports, "browser_accessibility", {"session_id": sid, "max_nodes": 800})
            fields, submit_name = parse_fields(snap.get("nodes") or [])
            plan = plan_fill(fields, {**get_answers(db), **run_only}, _aliases(db))
            if plan["missing"]:
                for m in plan["missing"]:
                    if is_essay_question(m):
                        m["draft"] = await draft_answer(ports, m["label"], company, title, listing)
                ports.open_pending(run_id, kind="job_questions", ats=ats, company=company, title=title,
                                   questions=plan["missing"], choices=["continue", "abort"],
                                   prompt=(f"{company} -- {title}: {len(plan['missing'])} question(s) I haven't seen "
                                           "before. Answer once; I'll remember them for every application after this."))
                try:
                    answer = await _await_owner(ports, run_id, max(float(getattr(ports, "timeout_seconds", 0) or 0), JOB_WAIT_SECONDS))
                finally:
                    ports.clear_pending(run_id)
                if answer != "continue":
                    log_application(db, url, status="aborted", app_id=app_id, company=company, title=title, reason=answer)
                    return _result("aborted", False, f"Stopped before submitting ({answer}); nothing was sent to {company}.",
                                   company=company, title=title, ats=ats)
                asked += [m["label"] for m in plan["missing"]]
                run_only.update(take_run_answers(run_id))
                plan = plan_fill(fields, {**get_answers(db), **run_only}, _aliases(db))
            new = [a for a in plan["actions"] if a["label"] not in filled and a["label"] not in failed]
            for a in new:
                tool, args = action_call(a, sid)
                done = await _call(ports, tool, args, 30)
                (filled if done["ok"] else failed).append(a["label"])
            if not new:
                break

        if not submit_name:
            log_application(db, url, status="prepared", app_id=app_id, company=company, title=title, resume=resume,
                            filled=filled, failed=failed)
            return _result("prepared", False, f"Filled {len(filled)} field(s) for {company} -- {title}, but I couldn't find "
                                              "the Submit button. The form is open in OpenFist's browser for you to finish.",
                           company=company, title=title, ats=ats, filled=len(filled), unfilled=failed, resume=resume)

        resume_name = resume.replace("\\", "/").rsplit("/", 1)[-1] if resume else "none attached"
        prompt = (f"Submit your application to {company} -- {title}? Resume: {resume_name}. Filled {len(filled)} field(s)"
                  + (f"; could not fill: {', '.join(failed[:4])}" if failed else "")
                  + f". This sends your details to {_host(form_url)}.")
        ports.open_pending(run_id, kind="confirm", prompt=prompt, skill="job_apply", choices=["continue", "abort"])
        try:
            decision = await _await_owner(ports, run_id, max(float(getattr(ports, "timeout_seconds", 0) or 0), JOB_WAIT_SECONDS))
        finally:
            ports.clear_pending(run_id)
        if decision != "continue":
            log_application(db, url, status="aborted", app_id=app_id, company=company, title=title, resume=resume,
                            filled=filled, reason=decision)
            return _result("aborted", False, f"Not submitted ({decision}); nothing was sent to {company}.",
                           company=company, title=title, ats=ats, filled=len(filled))
        clicked = await _call(ports, "browser_click", {"session_id": sid, "selector": f"role=button[name={_rx(submit_name)}]"}, 45)
        if getattr(ports, "sleep", None) is not None:
            await ports.sleep(4.0)
        after = await _call(ports, "browser_extract", {"session_id": sid})
        text = (str(after.get("title") or "") + " " + str(after.get("text") or "")).lower()
        confirmed = bool(re.search(r"thank you|application (has been |was )?(submitted|received)|we('ve| have) received|"
                                   r"successfully (submitted|applied)|application complete", text))
        status = "submitted" if clicked["ok"] and confirmed else ("submit_unconfirmed" if clicked["ok"] else "failed")
        log_application(db, url, status=status, app_id=app_id, company=company, title=title, resume=resume,
                        filled=filled, failed=failed, asked=asked)
        if status == "submitted":
            return _result("submitted", True, f"Applied to {company} -- {title}. Resume: {resume_name}. Filled {len(filled)} "
                                              f"field(s){'; learned ' + str(len(asked)) + ' new answer(s)' if asked else ''}.",
                           company=company, title=title, ats=ats, filled=len(filled), asked=len(asked), resume=resume)
        return _result(status, False, (f"I pressed Submit for {company} -- {title}, but the page didn't confirm it. "
                                       "Check the form in OpenFist's browser.") if clicked["ok"] else
                       f"Submit failed for {company} -- {title}: {clicked['error']}.",
                       company=company, title=title, ats=ats, filled=len(filled))
    finally:
        take_run_answers(run_id)
        await _call(ports, "browser_close", {"session_id": sid}, 20)


def render_job_apply_answer(result: Dict[str, Any]) -> str:
    return str((result or {}).get("message") or "The application did not complete.")


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    """The executor's delegated step. What it records is `public` -- no answers, no personal data."""
    url = str((raw_step.get("args") or {}).get("url") or (workflow.get("inputs") or {}).get("url") or "")
    result = await apply_to_job(url, run_id=str(run_id), ports=ports)
    public = {k: result.get(k) for k in ("ok", "status", "company", "title", "ats", "filled", "asked") if k in result}
    return {"key": "job_apply", "ok": bool(result.get("ok")), "result": public, "public": public,
            "summary": render_job_apply_answer(result)}


# ------------------------------------------------------------------------- recognising the request
_APPLY_RE = re.compile(r"\b(apply|submit (an |my )?application)\b", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)
JOB_TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "browser_accessibility",
             "browser_type", "browser_click", "browser_select_option", "browser_upload", "browser_close"}


def parse_apply_request(goal: str) -> Optional[Dict[str, str]]:
    text = str(goal or "")
    urls = _URL_RE.findall(text)
    if not urls or not _APPLY_RE.search(text):
        return None
    return {"url": urls[0].rstrip(".,;")}


def compile_job_apply(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    tools = {str(t).lower() for t in (host_tools_set or set())}
    if not JOB_TOOLS <= tools:
        return None
    parsed = parse_apply_request(goal)
    if not parsed:
        return None
    return {"workflow": "job.apply", "evidence": "captured", "terminal": True, "inputs": {"url": parsed["url"]},
            "steps": [{"tool": "__job_apply__", "args": {"url": parsed["url"]}}]}
