"""cloud_lane.py -- 11cx: the opt-in cloud lane (roadmap item 7, "an opt-in per-request cloud lane").

The owner, 2026-10-01: "We need a cloud AI API key lane for sure." His rules, built in rather than written down:

  * per request, never automatic: the local model answers everything unless THIS request says "use the cloud for
    this: ...", "..., use the cloud", "ask claude ..." / "ask gpt ...". No setting flips every run to the cloud;
  * the key lives in the host's credential store (Windows Credential Manager / macOS Keychain) -- typed once into
    the OpenFist window's one-time `secret` dialog, handed to the host, never a file, never logged, never echoed;
    the service never sees it again (the host holds it and makes the call: `cloud_keys.py`);
  * what left is in the ledger line by line: every cloud call is one `cloud_complete` act at the one chokepoint
    (provider/model, bytes out, bytes in) and one egress-log entry under the provider's host, opt_in=cloud:<provider>;
  * not reachable from the phone: a channel message that asks for the cloud is refused before a run starts;
  * the planner never reaches these tools: `secret_*` and `cloud_complete` are owner-lane tools, refused at the
    chokepoint unless the call came through this module's door (`ports.execute_owner_tool`).

Phrases: "connect the cloud" / "add my anthropic key" / "add my openai key"; "forget my anthropic key" /
"disconnect the cloud"; "is the cloud connected"; "set the cloud model to <name>". Using it: "use the cloud for
this: <request>", "<request> (use the cloud)", "ask claude <question>", "ask gpt <question>".
"""
import asyncio
import json
import os
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional, Tuple

import ledger

WORKFLOW = "cloud.manage"
PENDING_KIND = "secret"
PROVIDERS = ("anthropic", "openai")
LABELS = {"anthropic": "Anthropic", "openai": "OpenAI"}
HOSTS = {"anthropic": "api.anthropic.com", "openai": "api.openai.com"}
DEFAULT_MODELS = {"anthropic": "claude-sonnet-5-5", "openai": "gpt-5"}   # 10ba RF3: claude-sonnet-4-5 was retired 2026-11-30; a retired one falls back by itself
KEY_DIALOG_TIMEOUT = 300.0
CALL_TIMEOUT = 180
NOT_FROM_PHONE = "The cloud lane is not reachable from the phone: say it in the OpenFist window."
_KEYS: Dict[str, str] = {}

_PROV = r"(?P<prov>anthropic|claude|openai|gpt|chatgpt)"
_CONNECT_RE = re.compile(r"^(?:please )?(?:connect|set ?up|enable|turn on)(?: the| my)? (?:cloud(?: lane| ai)?|" + _PROV + r")(?: key| api key| lane)?[.!]?$", re.I)
_ADD_KEY_RE = re.compile(r"^(?:please )?(?:add|store|save|use|enter|set) (?:my |an? |the )?" + _PROV + r" (?:api )?key[.!]?$", re.I)
_FORGET_RE = re.compile(r"^(?:please )?(?:forget|remove|delete|drop|disconnect|turn off|disable)(?: the| my)? (?:cloud(?: lane| ai)?(?: key)?|" + _PROV + r"(?: (?:api )?key)?)[.!]?$", re.I)
ACTIONS: Dict[str, Any] = {}   # action -> async (what, ports, db, run_id=) -> (ok, public, summary), registered by the module that owns it
_CC_INSTALL_RE = re.compile(r"^(?:please )?(?:install|set up|setup|get)(?: the)? claude code(?: (?:on|for) (?:this pc|openfist))?[.!]?$", re.I)   # 11fs D3
_CC_STATUS_RE = re.compile(r"^(?:is claude code (?:installed|set up|there|on this pc)|claude code (?:status|runs?)|"
                           r"(?:what|how) (?:did|is) claude code (?:do|doing)(?: on it)?)\??$", re.I)
_CC_CONTEXT_RE = re.compile(r"^(?:please )?(?P<verb>connect|hook up|disconnect|unhook)(?: openfist)?(?: (?:to|from))? claude code"   # 11fq CC4
                            r"(?: (?:to|for|in|with|from|on) (?P<what>[^.!?]{1,80}))?[.!]?$", re.I)
_CC_MEASURE_RE = re.compile(r"^(?:is openfist (?:saving|helping) claude code(?: anything| tokens)?|claude code (?:context|savings|tokens)(?: report)?|"
                            r"measure claude code|how much (?:does|did) openfist save claude code)\??$", re.I)
_STATUS_RE = re.compile(r"^(?:is (?:the )?cloud (?:connected|on|set up)|cloud status|(?:which|what) cloud (?:is|am i) (?:connected|using)|is " + _PROV + r" connected)\??$", re.I)
_MODEL_RE = re.compile(r"^(?:please )?(?:set|use) (?:the )?(?:" + _PROV + r" )?(?:cloud )?model (?:to )?(?P<model>[A-Za-z0-9][\w.\-:]{1,80})[.!]?$", re.I)

_USE_PREFIX_RE = re.compile(r"^(?:use|using|with) the cloud(?: (?:for|on) this(?: one)?)?[:,\-]?\s+(?P<rest>.+)$", re.I | re.S)
_USE_SUFFIX_RE = re.compile(r"^(?P<rest>.+?)(?:[,;.]\s*|\s+)[\(\[]?(?:use|using) the cloud(?: (?:for|on) this(?: one)?)?[\)\]]?[.!]?$", re.I | re.S)
_ASK_RE = re.compile(r"^ask " + _PROV + r"(?: (?:this|about this))?[:,\-]?\s+(?P<rest>.+)$", re.I | re.S)
# 11fs / 10at row D (runs 564, 565, 568): "Using your connection to Claude via API ...", "Leveraging Claude, resume ...",
# "Work on this by leveraging Claude: ..." -- his words naming Claude are the cloud lane, wherever they sit.
_CLAUDE = r"(?:claude|anthropic|(?:your|the|my)\s+(?:connection\s+to\s+)?claude(?:\s+(?:via|through)\s+(?:the\s+)?api)?|(?:the\s+)?claude\s+api)"
_CLAUDE_PREFIX_RE = re.compile(r"^(?:please\s+)?(?:by\s+)?(?:leveraging|using|use|with|via|through)\s+" + _CLAUDE + r"\b[,:\-]?\s+(?P<rest>.+)$", re.I | re.S)
_CLAUDE_INFIX_RE = re.compile(r"^(?P<pre>.{2,80}?)\s+(?:by\s+)?(?:leveraging|using|with|via|through)\s+" + _CLAUDE + r"\s*[:,\-]\s*(?P<rest>.+)$", re.I | re.S)
_CLAUDE_SUFFIX_RE = re.compile(r"^(?P<rest>.+?)(?:[,;.]\s*|\s+)[\(\[]?(?:by\s+)?(?:leveraging|using|with|via)\s+" + _CLAUDE + r"[\)\]]?[.!]?$", re.I | re.S)
_ASK_CLOUD_RE = re.compile(r"^ask the cloud[:,\-]?\s+(?P<rest>.+)$", re.I | re.S)

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS cloud_state (provider TEXT PRIMARY KEY, connected_at TEXT, model TEXT, calls INTEGER DEFAULT 0, "
    "bytes_out INTEGER DEFAULT 0, bytes_in INTEGER DEFAULT 0, last_used_at TEXT, last_error TEXT)",
    "CREATE TABLE IF NOT EXISTS cloud_spend (day TEXT PRIMARY KEY, usd REAL DEFAULT 0, calls INTEGER DEFAULT 0)",
)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=30)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


def provider_name(word: str) -> str:
    w = str(word or "").strip().lower()
    if w in ("anthropic", "claude"):
        return "anthropic"
    if w in ("openai", "gpt", "chatgpt"):
        return "openai"
    return ""


def state(db_path: Any) -> Dict[str, Dict[str, Any]]:
    try:
        with _conn(db_path) as conn:
            rows = conn.execute("SELECT provider, connected_at, model, calls, bytes_out, bytes_in, last_used_at, last_error FROM cloud_state").fetchall()
    except sqlite3.Error:
        return {}
    cols = ("provider", "connected_at", "model", "calls", "bytes_out", "bytes_in", "last_used_at", "last_error")
    return {str(r[0]): dict(zip(cols, r)) for r in rows}


def connected(db_path: Any) -> List[str]:
    return [p for p in PROVIDERS if (state(db_path).get(p) or {}).get("connected_at")]


def set_connected(db_path: Any, provider: str, model: str = "") -> None:
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO cloud_state(provider, connected_at, model) VALUES(?,?,?) ON CONFLICT(provider) DO UPDATE SET connected_at=excluded.connected_at, "
                     "model=COALESCE(NULLIF(excluded.model, ''), cloud_state.model), last_error=NULL", (provider, _now(), model or ""))


def set_model(db_path: Any, provider: str, model: str) -> None:
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO cloud_state(provider, model) VALUES(?,?) ON CONFLICT(provider) DO UPDATE SET model=excluded.model", (provider, model))


def clear_connected(db_path: Any, provider: str) -> None:
    with _conn(db_path) as conn:
        conn.execute("DELETE FROM cloud_state WHERE provider=?", (provider,))


USD_PER_MTOK_IN, USD_PER_MTOK_OUT = 3.0, 15.0     # an estimate for the daily budget (11fs), not a bill


def estimate_usd(bytes_out: int, bytes_in: int) -> float:
    return round(bytes_out / 4 / 1e6 * USD_PER_MTOK_IN + bytes_in / 4 / 1e6 * USD_PER_MTOK_OUT, 4)


def spent_today_usd(db_path: Any) -> float:
    try:
        with _conn(db_path) as conn:
            row = conn.execute("SELECT usd FROM cloud_spend WHERE day=?", (time.strftime("%Y-%m-%d"),)).fetchone()
        return float(row[0]) if row else 0.0
    except sqlite3.Error:
        return 0.0


def _count(db_path: Any, provider: str, bytes_out: int, bytes_in: int, error: str = "", usd: Optional[float] = None,
           daily: bool = True) -> None:
    """One call counted: the day's spend (`usd` when the caller knows it -- Claude Code reports its own -- else the
    estimate from bytes) and the provider's totals. `daily=False`: the totals only (a queue run, 10bf QR1 part 4, has
    its own caps and never spends his chat's daily cloud allowance)."""
    try:
        with _conn(db_path) as conn:
            if daily:
                conn.execute("INSERT INTO cloud_spend(day, usd, calls) VALUES(?,?,1) ON CONFLICT(day) DO UPDATE SET "
                             "usd=cloud_spend.usd+excluded.usd, calls=cloud_spend.calls+1",
                             (time.strftime("%Y-%m-%d"), float(usd) if usd is not None else estimate_usd(int(bytes_out), int(bytes_in))))
            conn.execute("INSERT INTO cloud_state(provider, calls, bytes_out, bytes_in, last_used_at, last_error) VALUES(?,?,?,?,?,?) ON CONFLICT(provider) DO UPDATE SET "
                         "calls=cloud_state.calls+excluded.calls, bytes_out=cloud_state.bytes_out+excluded.bytes_out, bytes_in=cloud_state.bytes_in+excluded.bytes_in, "
                         "last_used_at=excluded.last_used_at, last_error=excluded.last_error",
                         (provider, 1, int(bytes_out), int(bytes_in), _now(), error[:200] if error else None))
    except sqlite3.Error:
        pass


def owner_model(db_path: Any, provider: str) -> str:
    """The model he chose ("set the anthropic model to ..."), or '' -- then a tool with its own current default uses it."""
    st = (state(db_path).get(provider) or {}) if db_path else {}
    return str(st.get("model") or os.getenv(f"OPENFIST_CLOUD_MODEL_{provider.upper()}", "") or "")


def model_for(db_path: Any, provider: str) -> str:
    st = (state(db_path).get(provider) or {}) if db_path else {}
    return str(st.get("model") or os.getenv(f"OPENFIST_CLOUD_MODEL_{provider.upper()}", "") or DEFAULT_MODELS[provider])


# ---------------------------------------------------------------------------------------- phrases
def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 140:
        return None
    m = _CC_CONTEXT_RE.match(text)
    if m:
        verb = m.group("verb").lower()
        return {"action": "claude_context_disconnect" if verb in ("disconnect", "unhook") else "claude_context_connect",
                "what": (m.group("what") or "").strip()}
    if _CC_MEASURE_RE.match(text):
        return {"action": "claude_context_measure"}
    m = _ADD_KEY_RE.match(text) or _CONNECT_RE.match(text)
    if m:
        return {"action": "connect", "provider": provider_name(m.groupdict().get("prov") or "") or ""}
    m = _FORGET_RE.match(text)
    if m:
        return {"action": "disconnect", "provider": provider_name(m.groupdict().get("prov") or "") or ""}
    if _CC_INSTALL_RE.match(text):
        return {"action": "claude_code_install"}
    if _CC_STATUS_RE.match(text):
        return {"action": "claude_code_status"}
    if _STATUS_RE.match(text):
        return {"action": "status"}
    m = _MODEL_RE.match(text)
    if m:
        return {"action": "model", "provider": provider_name(m.group("prov") or "") or "", "model": m.group("model")}
    return None


def compile_cloud(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__cloud__", "args": parsed}]}


def split_request(goal: str) -> Tuple[str, str]:
    """("the request without the cloud words", "anthropic" | "openai" | "cloud" | ""). "cloud" = whichever is connected."""
    text = str(goal or "").strip()
    if not text or parse_request(text):
        return text, ""
    m = _ASK_RE.match(text)
    if m:
        return m.group("rest").strip(), provider_name(m.group("prov"))
    m = _ASK_CLOUD_RE.match(text) or _USE_PREFIX_RE.match(text)
    if m:
        return m.group("rest").strip(), "cloud"
    m = _USE_SUFFIX_RE.match(text)
    if m and m.group("rest").strip():
        return m.group("rest").strip(), "cloud"
    m = _CLAUDE_PREFIX_RE.match(text)
    if m and m.group("rest").strip():
        return m.group("rest").strip(), "anthropic"
    m = _CLAUDE_INFIX_RE.match(text)
    if m and m.group("rest").strip():
        return f"{m.group('pre').strip()}: {m.group('rest').strip()}", "anthropic"
    m = _CLAUDE_SUFFIX_RE.match(text)
    if m and m.group("rest").strip():
        return m.group("rest").strip(), "anthropic"
    return text, ""


def resolve_provider(db_path: Any, want: str) -> Tuple[str, str]:
    """(provider, "") when the request can go, else ("", why not)."""
    have = connected(db_path)
    if want in PROVIDERS:
        if want in have:
            return want, ""
        return "", f"{LABELS[want]} is not connected: say \"add my {want} key\" in the OpenFist window first."
    if not have:
        return "", "No cloud provider is connected: say \"add my anthropic key\" or \"add my openai key\" in the OpenFist window first."
    return have[0], ""


# ---------------------------------------------------------------------------------------- the key dialog
def accept_answer(run_id: Any, entry: Dict[str, Any], payload: Dict[str, Any]) -> str:
    """The pending-input POST for kind=secret: the owner pasted a key. '' when accepted (stashed only here, keyed by
    run, taken once), else why not."""
    secret = str(payload.get("secret") or "").strip()
    if len(secret) < 20 or any(ch.isspace() for ch in secret):
        return "that does not look like an API key (too short, or it contains spaces)"
    _KEYS[str(run_id)] = secret
    return ""


def take_key(run_id: Any) -> Optional[str]:
    return _KEYS.pop(str(run_id), None)


def key_count() -> int:
    return len(_KEYS)


def _inner(result: Any) -> Dict[str, Any]:
    node = result if isinstance(result, dict) else {}
    for _ in range(2):
        nested = node.get("result")
        if isinstance(nested, dict) and any(k in nested for k in ("ok", "stored", "text", "detail", "error", "forgotten")):
            node = nested
        else:
            break
    return node


def _out(ok: bool, public: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "cloud", "ok": ok, "result": public, "public": public, "summary": summary}


def _egress(ports: Any, provider: str, tool: str, allowed: bool, sent: int, received: int, reason: str) -> None:
    rec = getattr(ports, "record_egress", None)
    if rec is None:
        return
    try:
        rec(server=HOSTS[provider], tool=tool, url=f"https://{HOSTS[provider]}/", allowed=allowed, classification="internet",
            bytes=int(sent), received=int(received), reason=reason, opt_in=f"cloud:{provider}")
    except Exception:  # pylint: disable=broad-except
        pass


def _owner_tool(ports: Any) -> Any:
    fn = getattr(ports, "execute_owner_tool", None) or getattr(ports, "execute_tool", None)
    if fn is None:
        raise RuntimeError("no host tool path on ports")
    return fn


async def _connect(run_id: str, ports: Any, db: str, provider: str) -> Dict[str, Any]:
    label = LABELS[provider]
    ports.open_pending(run_id, PENDING_KIND,
                       f"Paste your {label} API key. It goes into this PC's credential store -- never a file -- and is never shown again. "
                       f"After this, nothing goes to {label} unless a request of yours says \"use the cloud for this\".",
                       label=f"{label} API key", placeholder="sk-ant-..." if provider == "anthropic" else "sk-...",
                       hint="Stored on this PC only. Every cloud call is in the ledger with what left and what came back.", button="Connect", provider=provider)
    now = getattr(ports, "now", None) or time.time
    deadline = now() + float(getattr(ports, "timeout_seconds", KEY_DIALOG_TIMEOUT) or KEY_DIALOG_TIMEOUT)
    sleep = getattr(ports, "sleep", None) or asyncio.sleep
    try:
        while True:
            st8 = ports.state(run_id)
            if st8 == "continue":
                break
            if st8 == "abort":
                return _out(False, {"connected": False, "declined": True}, f"Not connected: you cancelled the {label} key dialog.")
            if ports.stopped(run_id):
                return _out(False, {"connected": False}, "Not connected: the run was stopped.")
            if now() >= deadline:
                return _out(False, {"connected": False, "timed_out": True}, f"Not connected: the key dialog waited five minutes with no answer. Say \"add my {provider} key\" again when you have it.")
            await sleep(1.0)
        key = take_key(run_id)
        if not key:
            return _out(False, {"connected": False}, "Not connected: no key arrived with the answer.")
        try:
            res = _inner(await _owner_tool(ports)(tool="secret_store", args={"name": f"cloud:{provider}", "secret": key}, timeout_seconds=45))
        except Exception as exc:  # noqa: BLE001
            _egress(ports, provider, "secret_store", False, 0, 0, str(exc)[:120])
            return _out(False, {"connected": False}, f"Not connected: the host could not check the key ({str(exc)[:160]}).")
        finally:
            key = ""
        _egress(ports, provider, "secret_store", bool(res.get("ok")), 0, 0, f"owner connected {label}" if res.get("ok") else str(res.get("detail") or res.get("error") or "")[:120])
        if not res.get("ok"):
            return _out(False, {"connected": False}, f"Not connected: {res.get('detail') or res.get('error') or label + ' did not accept that key'}.")
        set_connected(db, provider)
        return _out(True, {"connected": True, "provider": provider, "model": model_for(db, provider)},
                    f"Connected to {label} ({model_for(db, provider)}). Nothing goes there on its own: say \"use the cloud for this: <request>\" or "
                    f"\"ask {'claude' if provider == 'anthropic' else 'gpt'} <question>\" when you want it. Every call is in the ledger with what left and what came back. "
                    f"\"set the cloud model to <name>\" changes the model; \"forget my {provider} key\" removes the key from this PC.")
    finally:
        _KEYS.pop(str(run_id), None)
        ports.clear_pending(run_id)


def status_line(db: Any) -> str:
    st = state(db)
    have = [p for p in PROVIDERS if (st.get(p) or {}).get("connected_at")]
    if not have:
        return "Cloud: not connected. Say \"add my anthropic key\" or \"add my openai key\" to connect one; nothing goes to a cloud model unless a request says \"use the cloud for this\"."
    bits = []
    for p in have:
        s = st.get(p) or {}
        line = f"{LABELS[p]} connected ({model_for(db, p)})"
        if int(s.get("calls") or 0):
            line += f": {s.get('calls')} call(s), {int(s.get('bytes_out') or 0):,} B out, {int(s.get('bytes_in') or 0):,} B in"
        if s.get("last_error"):
            line += f"; last problem: {s.get('last_error')}"
        bits.append(line)
    return "Cloud: " + "; ".join(bits) + ". Used only when a request says so."


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return _out(False, {}, "No memory database is configured.")
    what = args.get("action")
    provider = str(args.get("provider") or "")
    if what == "connect":
        return await _connect(str(run_id), ports, db, provider or "anthropic")
    if what == "disconnect":
        targets = [provider] if provider else (connected(db) or list(PROVIDERS))
        gone: List[str] = []
        for p in targets:
            try:
                res = _inner(await _owner_tool(ports)(tool="secret_forget", args={"name": f"cloud:{p}"}, timeout_seconds=30))
            except Exception as exc:  # noqa: BLE001
                return _out(False, {}, f"I couldn't remove the {LABELS[p]} key on the host: {exc}")
            clear_connected(db, p)
            if res.get("forgotten"):
                gone.append(LABELS[p])
        return _out(True, {"connected": connected(db), "forgotten": gone},
                    (f"Removed the {' and '.join(gone)} key from this PC. " if gone else "No key was stored. ") + "Nothing goes to the cloud any more.")
    if what == "model":
        p = provider or (connected(db) or ["anthropic"])[0]
        set_model(db, p, str(args.get("model") or ""))
        return _out(True, {"provider": p, "model": model_for(db, p)}, f"The {LABELS[p]} model is now {model_for(db, p)}.")
    if what == "status":
        return _out(True, {"connected": connected(db)}, status_line(db))
    if what in ACTIONS:     # 11fs D3: Claude Code's install offer and its runs (claude_code_lane registers them)
        ok, public, summary = await ACTIONS[what](what, ports, db, run_id=str(run_id), args=args)
        return _out(ok, public, summary)
    return _out(False, {}, "I didn't understand that cloud request.")


# ---------------------------------------------------------------------------------------- the call itself
def _ollama_shape(res: Dict[str, Any], provider: str) -> Dict[str, Any]:
    return {"message": {"role": "assistant", "content": str(res.get("text") or "")}, "model": str(res.get("model") or ""), "done": True,
            "prompt_eval_count": int(res.get("input_tokens") or 0), "eval_count": int(res.get("output_tokens") or 0),
            "_openfist_model_used": str(res.get("model") or ""), "_openfist_provider": f"cloud:{provider}",
            "_openfist_cloud": {"provider": provider, "bytes_out": int(res.get("bytes_out") or 0), "bytes_in": int(res.get("bytes_in") or 0)}}


def with_schema(messages: List[Dict[str, Any]], schema: Any) -> List[Dict[str, Any]]:
    """11fs: a step call that asks the local runtime for JSON in a schema asks Claude in words (the lane has no format)."""
    if not isinstance(schema, dict) or not schema:
        return list(messages or [])
    rule = "Answer with exactly one JSON object that matches this JSON Schema, and nothing else:\n" + json.dumps(schema)[:6000]
    return list(messages or []) + [{"role": "system", "content": rule}]


# ---------------------------------------------------------------------------------------- 10ba RF3: a failure is a reply
class CloudLaneError(RuntimeError):
    """The cloud lane could not answer. `owner_reply` is a plain sentence that names the cause and what to say; the run
    loop returns it as the run's answer (never an HTTP 500), so str() is that sentence too."""

    def __init__(self, kind: str, owner_reply: str, detail: str = "") -> None:
        super().__init__(owner_reply)
        self.kind, self.owner_reply, self.detail = kind, owner_reply, detail


FAILURE_KINDS = ("model_retired", "model_unknown", "auth", "no_key", "budget", "rate_limit", "overloaded", "too_large",
                 "unreachable", "refused", "other")
_KIND_RES = (   # first match wins: a retired model also says "not found"; a 401 is the key, whatever the words
    ("no_key", re.compile(r"no \w+ key is stored", re.I)),
    ("auth", re.compile(r"rejected the (?:stored )?key|authentication_error|permission_error|invalid x-api-key|invalid api key|incorrect api key", re.I)),
    ("refused", re.compile(r"\brefused\b|openfist-runner|owner_lane|403 Forbidden", re.I)),
    ("model_retired", re.compile(r"\bretired\b|\bdeprecated\b.*\bno longer\b|no longer (?:available|supported|served)", re.I)),
    ("model_unknown", re.compile(r"not_found_error|model_not_found|\bwas not found\b|does not exist|HTTP 404\b|said: model: \S+\s*$", re.I)),
    ("budget", re.compile(r"credit balance|billing|usage limit|spend(?:ing)? limit|insufficient_quota|exceeded your current quota|budget", re.I)),
    ("rate_limit", re.compile(r"rate.?limit|HTTP 429\b|too many requests", re.I)),
    ("overloaded", re.compile(r"overloaded|HTTP 5(?:29|03)\b|api_error|HTTP 500\b|internal server error", re.I)),
    ("too_large", re.compile(r"too large|request_too_large|HTTP 413\b|prompt is too long|context.{0,20}(?:length|window)", re.I)),
    ("unreachable", re.compile(r"unreachable|timed? ?out|ConnectError|ReadTimeout|name resolution|did not answer|host control unreachable", re.I)),
)


def failure_kind(text: Any) -> str:
    """Which of FAILURE_KINDS a lane failure is, from the provider's words and the host's status (cloud_keys keeps both)."""
    t = str(text or "")
    for kind, rx in _KIND_RES:
        if rx.search(t):
            return kind
    return "other"


def failure_reply(kind: str, provider: str, model: str, detail: str = "", tried_default: str = "") -> str:
    """One plain answer per failure shape: what went wrong, then exactly what to say. No stack, no status code."""
    label, p = LABELS.get(provider, provider or "the cloud"), provider or "anthropic"
    local = " Or say it without \"use the cloud\" and the local model answers."
    then = f" I also tried the current default, {tried_default}, and that failed too." if tried_default else ""
    why = {
        "model_retired": f"{label} no longer serves the model {model} (it was retired).{then} Say \"set the cloud model to <name>\" with a current "
                         f"{label} model, then ask again.",
        "model_unknown": f"{label} does not know the model \"{model}\".{then} Say \"set the cloud model to {DEFAULT_MODELS.get(p, '<name>')}\" "
                         f"(or another current {label} model), then ask again.",
        "auth": f"{label} refused the API key stored on this PC (revoked, expired or wrong). Say \"forget my {p} key\", then \"add my {p} key\" with a "
                f"current key.",
        "no_key": f"no {label} key is stored on this PC. Say \"add my {p} key\" in the OpenFist window first.",
        "budget": f"{label} says the account is out of credit or at its spending limit. Add credit or raise the limit in your {label} account, "
                  f"then ask again.{local}",
        "rate_limit": f"{label} is rate-limiting this key right now. Wait a minute and ask again.{local}",
        "overloaded": f"{label} is overloaded or having trouble on their side right now. Ask again in a minute.{local}",
        "too_large": f"the request was larger than {label} accepts in one go. Ask about a smaller piece of it.{local}",
        "unreachable": f"OpenFist could not reach {HOSTS.get(p, label)} (no internet, or it is down). Check the connection and ask again.{local}",
        "refused": f"the call was refused inside OpenFist before it reached {label} ({str(detail)[:120]}). That is OpenFist's fault, not your "
                   f"request; it is in the ledger for a fix.",
    }.get(kind, f"the call to {label} failed ({str(detail)[:160] or 'no answer'}). Ask again.{local}")
    if tried_default and not kind.startswith("model_"):
        why += f" (Before that, {label} said {model} is no longer served, so I also tried the current default, {tried_default}.)"
    return f"I couldn't use {label} for this: {why}"


NOTICES: Dict[str, str] = {}   # run id -> a line the run's answer carries (a model switched under him), taken once


def take_notice(run_id: Any) -> str:
    return NOTICES.pop(str(run_id or ""), "")


def with_notice(text: str, run_id: Any) -> str:
    """The run's answer, plus the lane's notice when this run switched the cloud model (said once, at the end)."""
    note = take_notice(run_id)
    return (str(text or "").rstrip() + "\n\n" + note).strip() if note else text


def _adopt(db: Any, provider: str, old: str, new: str, run_id: str, why: str) -> None:
    """A model the provider no longer serves was replaced: stored (the next call goes straight there), a ledger line,
    and the run's answer says so."""
    if not new or new == old:
        return
    if db:
        set_model(db, provider, new)
        ledger.record(db, source="cloud", action="cloud.model", target=f"{provider}/{new}", ok=True, run_id=str(run_id or ""),
                      summary=f"{LABELS[provider]} no longer serves {old} ({why}); switched the cloud model to {new}, stored"[:400])
    NOTICES[str(run_id or "")] = (f"Note: {LABELS[provider]} no longer serves {old}, so I switched the cloud model to {new}. "
                                  f"Say \"set the cloud model to <name>\" to choose another.")


async def _complete(ports: Any, provider: str, model: str, messages: List[Dict[str, Any]], max_tokens: int) -> Tuple[Dict[str, Any], str]:
    """(the host's reply, '') on success, else ({...}, the failure in words with the host's status kept)."""
    try:
        raw = await _owner_tool(ports)(tool="cloud_complete", args={"provider": provider, "model": model, "messages": list(messages or []),
                                                                  "max_tokens": int(max_tokens) if max_tokens else 0}, timeout_seconds=CALL_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        return {}, str(exc)[:300] or exc.__class__.__name__
    res = _inner(raw)
    if res.get("ok") and "text" in res:
        return res, ""
    outer = str((raw or {}).get("error") or "") if isinstance(raw, dict) else ""
    why = str(res.get("detail") or res.get("error") or outer or "no answer")
    if outer and outer not in why:
        why = f"{why} ({outer})"
    return res, why[:300]


async def chat(ports: Any, provider: str, messages: List[Dict[str, Any]], max_tokens: int = 0, why: str = "", schema: Any = None,
               run_id: Any = "") -> Dict[str, Any]:
    """One completion through the host's `cloud_complete` (the one chokepoint: a ledger line, an egress entry). The
    reply has Ollama's shape so every caller of provider_chat is unchanged. A failure raises CloudLaneError, whose
    words are the run's answer: the owner asked for the cloud, so the run says what went wrong and what to say instead
    of quietly answering locally. A model the provider no longer serves falls back once (the host to the newest of
    its line; else here to the current default), is stored, and the answer says so (10ba RF3)."""
    db = getattr(ports, "db_path", "") or ""
    model = model_for(db, provider)
    messages = with_schema(messages, schema)
    sent = sum(len(str((m or {}).get("content") or "")) for m in messages or [])
    res, fail = await _complete(ports, provider, model, messages, max_tokens)
    tried_default = ""
    if fail:
        kind = failure_kind(fail)
        _egress(ports, provider, "cloud_complete", False, sent, int(res.get("bytes_in") or 0), fail[:120])
        _count(db, provider, int(res.get("bytes_out") or (sent if res else 0)), int(res.get("bytes_in") or 0), fail)
        default = DEFAULT_MODELS[provider]
        if kind in ("model_retired", "model_unknown") and model != default:
            res, fail2 = await _complete(ports, provider, default, messages, max_tokens)
            if not fail2:
                _adopt(db, provider, model, str(res.get("model") or default), str(run_id), kind.replace("model_", ""))
                model, fail = str(res.get("model") or default), ""
            else:
                _egress(ports, provider, "cloud_complete", False, sent, int(res.get("bytes_in") or 0), fail2[:120])
                _count(db, provider, int(res.get("bytes_out") or sent), int(res.get("bytes_in") or 0), fail2)
                tried_default = default
                if failure_kind(fail2) not in ("model_retired", "model_unknown"):
                    kind, fail = failure_kind(fail2), fail2
        if fail:
            raise CloudLaneError(kind, failure_reply(kind, provider, model, fail, tried_default), fail) from None
    if res.get("fallback_from"):   # the host replaced a model the provider no longer serves with the newest of its line
        _adopt(db, provider, str(res.get("fallback_from")), str(res.get("model") or ""), str(run_id), "retired")
        model = str(res.get("model") or model)
    _egress(ports, provider, "cloud_complete", True, int(res.get("bytes_out") or sent), int(res.get("bytes_in") or 0),
            f"{why}: {model}"[:160] if why else f"owner asked for the cloud: {model}")   # 11fs D2: an offer's reason
    _count(db, provider, int(res.get("bytes_out") or sent), int(res.get("bytes_in") or 0))
    return _ollama_shape(res, provider)


def brief_line(db_path: Any) -> str:
    """One line for the morning brief, only when a cloud provider is connected."""
    st = state(db_path)
    have = [p for p in PROVIDERS if (st.get(p) or {}).get("connected_at")]
    if not have:
        return ""
    calls = sum(int((st.get(p) or {}).get("calls") or 0) for p in have)
    out = sum(int((st.get(p) or {}).get("bytes_out") or 0) for p in have)
    return f"Cloud: {', '.join(LABELS[p] for p in have)} connected; {calls} call(s) so far, {out:,} B sent -- only when you asked."
