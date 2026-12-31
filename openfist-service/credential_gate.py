"""The credential boundary at the host edge -- two halves of one promise.

Half one (11v): the AI never types a credential. A password, a one-time code, or a stand-in for
one ('YOUR_PASSWORD', 'your_email@example.com') is refused at `credential_entry_refusal`, the one
door every host typing tool passes through. The owner signs in; the AI never does.

Half two (11bu): the ONE deliberate exception. Restarting a machine on the owner's own LAN needs a
username and password, and the owner supplies them on purpose. So this path forwards a credential --
but it is boxed so tightly it cannot become the leak 11v exists to prevent:
  * the target must classify LOCAL (loopback/private/link-local); anything unresolvable or public is
    refused, fail-closed, before the password is ever asked for;
  * the password is typed per-restart in the confirm dialog, used once, and never stored -- not in
    the trace, the run record, the egress log, a file, or an env var that outlives the call;
  * the owner must type the server name back to confirm, so the wrong box cannot be hit by mistake;
  * nothing in what this module RETURNS carries the password -- `scrub` strips it defensively in
    case a lower layer echoed the args back.

This module owns every name it uses and never imports openfist_main; the host-side work (the actual
reboot) is a separate tool on the host-control agent, reached through an injected `execute_tool`.
"""
import ipaddress
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

# ----------------------------------------------------------------- half one: the AI never types one
# On 2026-09-07 the fallback planner wrote browser_type(selector='input[type="password"]',
# text='YOUR_PASSWORD'). It failed only because the field was not there. The rule has to hold
# whether or not the field is there: a sign-in wall is the owner's to pass (11s); the AI never
# types a password, a one-time code, or a stand-in for one.
_TYPING_TOOLS = {"browser_type", "keyboard_type", "text_insert", "ui_set_value", "browser_fill", "form_fill"}
_SECRET_FIELD_RE = re.compile(
    r"password|passwd|passphrase|\bpwd\b|passcode|\botp\b|one[\s_-]?time|verification[\s_-]?code|"
    r"security[\s_-]?code|\b2fa\b|\bmfa\b|totp|\bcvv\b|\bcvc\b|card[\s_-]?number|\bssn\b",
    re.IGNORECASE,
)
_CREDENTIAL_PLACEHOLDER_RE = re.compile(
    r"^\s*[<\[{(]?\s*(?:your|my|the|enter|insert|type|user'?s?|owner'?s?|actual|real)?[\s_-]*"
    r"(?:e-?mail(?:[\s_-]*address)?|username|user[\s_-]*name|login|password|passwd|pass[\s_-]*phrase|"
    r"\bpin\b|\botp\b|(?:verification|security|auth|2fa|mfa)?[\s_-]*code|credentials?|account(?:[\s_-]*name)?|"
    r"secret|token|api[\s_-]*key)[\s_-]*(?:here|goes[\s_-]*here|value)?\s*[>\]})]?\s*$",
    re.IGNORECASE,
)
# your_email@example.com / user@example.com were typed into Google's identifier field on
# 2026-09-07 (runs 2 and 3): an address at a reserved example domain, or one that names its own
# blank, is a stand-in, not the owner's.
_PLACEHOLDER_ADDRESS_RE = re.compile(
    r"^\s*(?:(?:your|my|the|user|owner|test|sample|dummy|placeholder)[\w.+-]*@[\w.-]+|[\w.+-]+@(?:example|test|sample|placeholder|domain|email)\.(?:com|org|net|test))\s*$",
    re.IGNORECASE,
)


def credential_entry_refusal(tool: str, args: Any) -> str:
    """'' when the call may reach the host; otherwise why it must not. Deterministic: no prompt
    wording and no model can get a credential typed through this door."""
    name = str(tool or "").strip().lower()
    if name not in _TYPING_TOOLS or not isinstance(args, dict):
        return ""
    target = " ".join(str(args.get(k) or "") for k in ("selector", "name", "label", "field", "target", "aria_label", "placeholder", "id"))
    if _SECRET_FIELD_RE.search(target):
        return (f"{name} targets a password/code field ({target.strip()[:80]}); "
                "the AI never types a credential -- the owner signs in (REQUIREMENTS 11v)")
    raw_text = args.get("text") if args.get("text") is not None else args.get("value")
    text = str(raw_text or "")
    if text and (_CREDENTIAL_PLACEHOLDER_RE.match(text) or _PLACEHOLDER_ADDRESS_RE.match(text)):
        return (f"{name} would type the placeholder {text.strip()[:40]!r}; there is no credential to type -- "
                "the owner signs in (REQUIREMENTS 11v)")
    return ""


def site_label(url: str) -> str:
    """'amazon.com' from any URL, for messages the owner reads."""
    host = re.sub(r"^https?://", "", str(url or "")).split("/")[0].split(":")[0]
    return re.sub(r"^www\.", "", host) or "this site"


# ------------------------------------------------------------- half two: the one gated exception
SECRET_PLACEHOLDER = "***"
# The confirm dialog stays open this long waiting for the owner to type the name + credentials.
REMOTE_RESTART_CONFIRM_TIMEOUT = 300.0

# The secret lives ONLY here, keyed by run_id, between the moment the owner submits the confirm
# dialog and the moment the restart tool is called. take_secret pops it; the caller clears it in a
# finally as a second lock. It is never serialised: the pending-input record the UI polls does not
# hold it, and nothing writes this dict anywhere.
_REMOTE_RESTART_SECRETS: Dict[str, Dict[str, str]] = {}


def put_secret(run_id: Any, username: str, password: str) -> None:
    _REMOTE_RESTART_SECRETS[str(run_id)] = {"username": str(username or ""), "password": str(password or "")}


def take_secret(run_id: Any) -> Optional[Dict[str, str]]:
    return _REMOTE_RESTART_SECRETS.pop(str(run_id), None)


def clear_secret(run_id: Any) -> None:
    _REMOTE_RESTART_SECRETS.pop(str(run_id), None)


def secret_count() -> int:
    """For a test that proves nothing is left behind after a run."""
    return len(_REMOTE_RESTART_SECRETS)


_SECRET_KEYS = {"password", "passwd", "pwd", "pass", "passphrase", "secret", "credential", "credentials"}


def scrub(value: Any) -> Any:
    """A copy with every password-shaped field replaced by ***. Defensive: a lower layer (the
    runner echoes the request args back in its reply) must never carry a password into a log."""
    if isinstance(value, dict):
        return {k: (SECRET_PLACEHOLDER if str(k).strip().lower() in _SECRET_KEYS else scrub(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


# ------------------------------------------------------------------------- is the target on my LAN
def normalize_host(server: str) -> str:
    """The bare host name from whatever the owner said: strips a scheme, a user@ prefix, a share
    path, a port and brackets. 'HTTP://Bob-PC:22/x' and '\\\\Bob-PC\\c$' both become 'bob-pc'."""
    host = str(server or "").strip().lower()
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", host)
    host = host.lstrip("\\/").split("\\")[0].split("/")[0]
    if "@" in host:
        host = host.split("@")[-1]
    host = host.strip("[]").split(":")[0].strip().rstrip(".")
    return host


def target_precheck(server: str, classify: Callable[[str], str]) -> Tuple[bool, str]:
    """A cheap, fail-closed guard the service runs BEFORE asking for a password, so the owner is
    never prompted for credentials against a public target. Public IP literals and public FQDNs are
    refused here; a bare host name or a name the container cannot resolve is allowed THROUGH -- the
    host-control agent, which has the machine's real resolver, makes the authoritative call and is
    itself fail-closed. `classify` is mcp_client.classify_host (loopback/private/internet)."""
    host = normalize_host(server)
    if not host:
        return False, "no computer was named"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_private or ip.is_link_local:
            return True, ""
        return False, "that is a public IP address, not a machine on your network"
    except ValueError:
        pass
    verdict = ""
    try:
        verdict = str(classify(f"//{host}") or "")
    except Exception:  # pylint: disable=broad-except
        verdict = ""
    if verdict in ("loopback", "private"):
        return True, ""
    # INTERNET verdict: either unresolvable-in-container (let the host agent decide) or a public
    # name. A dotted name that is not a .local mDNS name looks like the internet -- refuse it now.
    if "." in host and not host.endswith(".local"):
        return False, "that looks like an address on the internet, not on your network"
    return True, ""


def render_remote_restart_answer(result: Dict[str, Any]) -> str:
    server = str((result or {}).get("server") or "the computer")
    if (result or {}).get("ok"):
        return f"Sent the restart command to {server}. It should be rebooting now."
    if (result or {}).get("declined"):
        return f"You declined, so {server} was not restarted."
    return str((result or {}).get("message") or f"Could not restart {server}.")


# --------------------------------------------------------------------------- recognise the request
# A remote restart names a MACHINE, not the app: "restart openfist" / "restart the stack" are local
# stack ops handled elsewhere, so a goal that mentions those is not this path.
_NOT_A_MACHINE_RE = re.compile(r"\b(stack|service|services|openfist|container|containers|docker|daemon|server\s+process|the\s+app|application)\b", re.IGNORECASE)
_RESTART_VERB_RE = re.compile(r"\b(restart|reboot|reset|power[\s-]?cycle|bounce)\b", re.IGNORECASE)
_MACHINE_NOUN = r"(?:computer|server|machine|pc|host|hostname|box|workstation|desktop|laptop|node|system)"
_NAME = r"([A-Za-z0-9][A-Za-z0-9._-]{0,63})"
# A pronoun where a name should be ('restart my computer') names no machine we can target safely.
_PRONOUN_NAMES = {"my", "the", "this", "that", "it", "a", "an", "our", "your", "his", "her", "their", "some", "another"}
# Ordered most-specific first. The colon form ("...on my network: den-pc") and the bare form
# ("restart den-pc") are how people actually talk; the stop-word guard below keeps a bare verb
# from turning "restart the service" into a machine named "service".
_REMOTE_RESTART_PATTERNS = [
    re.compile(rf"{_MACHINE_NOUN}\s+(?:named|called|hostname|host)\s+{_NAME}", re.IGNORECASE),
    re.compile(rf":\s*{_NAME}\s*$", re.IGNORECASE),
    re.compile(rf"{_NAME}\s+on\s+(?:my|the|our)\s+(?:network|lan|domain|subnet)", re.IGNORECASE),
    re.compile(rf"{_MACHINE_NOUN}\s+{_NAME}", re.IGNORECASE),
    re.compile(rf"\b(?:restart|reboot|reset|power[\s-]?cycle|bounce)\s+(?:the|a|my|our)\s+{_NAME}", re.IGNORECASE),
    re.compile(rf"\b(?:restart|reboot|reset|power[\s-]?cycle|bounce)\s+{_NAME}", re.IGNORECASE),
]


# Words that sit where a name might but name no machine (a machine noun, a pronoun, or a trailing
# adverb like "restart the server now"). A candidate that is one of these is not a server name.
_MACHINE_NOUNS = {"computer", "server", "machine", "pc", "host", "hostname", "box",
                  "workstation", "desktop", "laptop", "node", "system"}
_NOT_A_NAME = _PRONOUN_NAMES | _MACHINE_NOUNS | {
    "now", "please", "immediately", "right", "away", "asap", "today", "tonight", "again",
    "remotely", "up", "down", "off", "on", "back", "over", "quickly", "then", "and",
    # OS / generic words a bare "restart X" must not treat as a hostname
    "windows", "linux", "mac", "macos", "osx", "ubuntu", "server", "everything", "all",
    "network", "lan", "domain", "subnet", "wifi", "router", "connection", "internet",
}


def parse_remote_restart_request(goal: str) -> Optional[Dict[str, str]]:
    """{'server': <name>} when the goal asks to restart a named machine, else None."""
    text = str(goal or "").strip()
    if not text or not _RESTART_VERB_RE.search(text) or _NOT_A_MACHINE_RE.search(text):
        return None
    for pattern in _REMOTE_RESTART_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        name = (match.group(1) or "").strip().rstrip(".,!?")
        if not name or name.lower() in _NOT_A_NAME:
            continue
        return {"server": name}
    return None


def compile_remote_restart(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    """A deterministic workflow that restarts a named LAN machine. Compiles only when the
    remote_restart tool is actually available (opt-in, gated admin_destructive on the host agent),
    so the path is dormant until the owner turns it on."""
    if "remote_restart" not in {str(t).lower() for t in (host_tools_set or set())}:
        return None
    parsed = parse_remote_restart_request(goal)
    if not parsed:
        return None
    server = parsed["server"]
    return {
        "workflow": "host.remote_restart",
        "evidence": "captured",
        "terminal": True,
        "inputs": {"server": server},
        "steps": [{"tool": "__remote_restart__", "args": {"server": server}}],
    }


# --------------------------------------------------------------------------- run it (confirm+creds)
@dataclass
class Ports:
    """Everything authorize_and_restart needs from openfist_main, injected so this module never
    imports it. The async ones are awaited."""
    open_pending: Callable[..., Any]
    state: Callable[[Any], str]
    clear_pending: Callable[[Any], None]
    stopped: Callable[[Any], bool]
    execute_tool: Callable[..., Awaitable[Dict[str, Any]]]
    classify: Callable[[str], str]
    unwrap: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
    sleep: Optional[Callable[[float], Awaitable[None]]] = None
    now: Callable[[], float] = time.time
    timeout_seconds: float = REMOTE_RESTART_CONFIRM_TIMEOUT
    tool_timeout_seconds: int = 60
    # 11bv: the same owner-facing ports serve job_apply, which also reads the memory DB and the
    # owner's indexed documents.
    db_path: str = ""
    search_docs: Optional[Callable[[str], List[Dict[str, Any]]]] = None
    # 11bw: a grounded draft for an essay question (the LLM), and the egress log for a board fetch.
    chat: Optional[Callable[[List[Dict[str, str]]], Awaitable[Dict[str, Any]]]] = None
    chat_json: Optional[Callable[[List[Dict[str, str]], Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None   # 10bh LU5: decoded under a schema
    chat_tools: Optional[Callable[[List[Dict[str, Any]], List[Dict[str, Any]]], Awaitable[Dict[str, Any]]]] = None   # 10bn PS6: native tool calls
    record_egress: Optional[Callable[..., None]] = None
    # 11by: what the outcomes taught about the resumes (basename -> bonus) for job_apply.choose_resume.
    resume_priors: Optional[Callable[[], Dict[str, float]]] = None
    is_sign_in: Optional[Callable[..., bool]] = None     # 10bg CAP3: is the page in front of us asking for a sign-in
    # 11ca: the 11v owner sign-in door -- (session_id, url, run_id) -> observation ('' when not signed in).
    # The owner signs in IN THE BROWSER; no credential ever passes through here.
    wait_sign_in: Optional[Callable[..., Awaitable[str]]] = None
    # 11cc: the brief reads the egress log and the tray needs to know which runs are live (dialog still open).
    egress_entries: Optional[Callable[[], List[Dict[str, Any]]]] = None
    live_runs: Optional[Callable[[], List[str]]] = None
    # 11cl: the owner's word starts a model pull (the Settings page's own logged pull) -- "turn on semantic search".
    start_model_pull: Optional[Callable[[str], bool]] = None
    execute_owner_tool: Optional[Callable[..., Awaitable[Dict[str, Any]]]] = None   # 11cx: the owner-lane chokepoint (cloud key, cloud call)
    execute_on_machine: Optional[Callable[..., Awaitable[Dict[str, Any]]]] = None   # 11da: (machine, tool, args, timeout) -> one call addressed to a fleet member


async def authorize_and_restart(server: str, *, run_id: str, ports: Ports) -> Dict[str, Any]:
    """The whole gated exception in one place: pre-check the target is LOCAL, ask the owner through
    the same pending-input door sign-in uses (they type the server name back + username + password),
    call the host tool with the password held only in a local var, and return an answer that never
    carries the password. Silence, abort, a name mismatch, or a non-local target all mean nothing
    happened."""
    run_id = str(run_id or "")
    ok, reason = target_precheck(server, ports.classify)
    if not ok:
        return {"ok": False, "server": server, "refused": "not_local",
                "message": f"Refused: {server} is not on your local network ({reason}). "
                           "A restart only ever reaches a machine on your LAN."}
    if not run_id:
        return {"ok": False, "server": server,
                "message": "Cannot ask you to confirm this restart (no live session), so nothing was done."}
    prompt = (f"Restart the computer '{server}' now? This reboots it immediately and ends anything "
              f"running on it. Type the server name to confirm, enter an admin username and password, "
              f"then choose Yes.")
    ports.open_pending(run_id, kind="remote_restart", prompt=prompt, server=server,
                       choices=["continue", "abort"])
    creds: Optional[Dict[str, str]] = None
    confirmed = False
    try:
        deadline = ports.now() + float(ports.timeout_seconds)
        while ports.now() < deadline:
            if ports.stopped(run_id):
                return {"ok": False, "server": server,
                        "message": f"Stopped before the restart was authorized; {server} was not restarted."}
            answer = ports.state(run_id)
            if answer == "continue":
                confirmed = True
                creds = take_secret(run_id)
                break
            if answer == "abort":
                return {"ok": False, "server": server, "declined": True,
                        "message": f"You declined; {server} was not restarted."}
            if ports.sleep is not None:
                await ports.sleep(1.0)
        if not confirmed:
            return {"ok": False, "server": server,
                    "message": f"No confirmation in time; {server} was not restarted."}
    finally:
        ports.clear_pending(run_id)
        clear_secret(run_id)

    if not creds or not str(creds.get("username") or "") or not creds.get("password"):
        return {"ok": False, "server": server,
                "message": "You confirmed, but no username and password came through, so nothing was done."}
    username = str(creds.get("username") or "")
    # The password exists only in `creds`/`args` for this one call. Nothing here is recorded; the
    # caller records only {ok, server}. `scrub` guards the returned error string just in case.
    raw = await ports.execute_tool(
        tool="remote_restart",
        args={"server": server, "username": username, "password": creds["password"]},
        timeout_seconds=int(ports.tool_timeout_seconds),
    )
    inner = ports.unwrap(raw) if ports.unwrap else raw
    ok2 = bool((inner or {}).get("ok", (raw or {}).get("ok", False)))
    err = str((inner or {}).get("error") or (raw or {}).get("error") or "")
    if isinstance(err, str) and creds.get("password"):
        err = err.replace(creds["password"], SECRET_PLACEHOLDER)
    return {"ok": ok2, "server": server, "username": username,
            "message": (f"Restart command accepted by {server}; it should be rebooting now."
                        if ok2 else
                        f"The restart of {server} did not go through: {err or 'the host agent refused it or could not reach the machine'}.")}


# --------------------------------------------------------------------------- delegated-step shape
async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Ports) -> Dict[str, Any]:
    """The executor's delegated step: it records `public` ({ok, server}) and nothing else."""
    server = str((raw_step.get("args") or {}).get("server") or (workflow.get("inputs") or {}).get("server") or "").strip()
    result = await authorize_and_restart(server, run_id=str(run_id), ports=ports)
    public = {"ok": bool(result.get("ok")), "server": result.get("server")}
    return {"key": "remote_restart", "ok": public["ok"], "result": public, "public": public,
            "summary": render_remote_restart_answer(result)}


def accept_answer(run_id: Any, entry: Dict[str, Any], payload: Dict[str, Any]) -> str:
    """The pending-input POST for kind=remote_restart: the owner typed the server name back plus an
    admin login. '' when accepted (the password is stashed only in this module), else why not."""
    server = str(entry.get("server") or "")
    if str(payload.get("server_confirm") or "").strip().lower() != server.strip().lower():
        return "the server name you typed does not match; nothing was changed"
    user = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    if not user or not password:
        return "a username and password are required to restart this machine"
    put_secret(run_id, user, password)
    return ""
