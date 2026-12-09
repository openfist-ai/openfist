"""cloud_keys.py -- 11cx: the cloud lane's hands (roadmap: the opt-in cloud lane).

The owner, 2026-10-01: "We need a cloud AI API key lane for sure." The rules he set: per request, never automatic;
the key in the host's credential store, never a file; what left in the ledger line by line; not reachable from
the phone. This module is the only code that holds a cloud API key or speaks to a cloud model provider:

  secret_store     {name, secret}  the owner's key for ONE known provider (`cloud:anthropic`, `cloud:openai`),
                                   checked against the provider (a models listing) and put in the operating
                                   system's credential store (Windows Credential Manager / macOS Keychain).
                                   Never a file, never logged, never echoed.
  secret_forget    {name}          removes it.
  secret_status    {name}          {stored}: whether a key is stored (never the key).
  cloud_complete   {provider, model, messages, max_tokens}
                                   one chat completion through the provider's API with the stored key; the
                                   reply carries the text and the byte counts both ways, so the service's
                                   ledger can say exactly what left and what came back. A model the provider
                                   no longer serves (404) is retried once with the newest active model of the
                                   same line from the provider's own listing; the reply then carries
                                   `fallback_from` (10ba RF3).

A key is checked by shape before anything else; a CloudError's text is sanitised of any key before it becomes
an HTTP reply. The two hosts are fixed here (api.anthropic.com, api.openai.com); nothing else is contacted.
"""
import ctypes
import json
import platform
import re
import subprocess
from ctypes import wintypes
from typing import Any, Dict, List, Optional

import httpx

from quiet_spawn import quiet_run   # every child process, no flashing windows (11r), text read as UTF-8

PROVIDERS: Dict[str, Dict[str, Any]] = {
    "anthropic": {"label": "Anthropic", "host": "api.anthropic.com", "key_re": re.compile(r"^sk-ant-[A-Za-z0-9_\-]{20,}$"),
                  "target": "OpenFist/cloud-anthropic"},
    "openai": {"label": "OpenAI", "host": "api.openai.com", "key_re": re.compile(r"^sk-[A-Za-z0-9_\-]{20,}$"),
               "target": "OpenFist/cloud-openai"},
}
CRED_USER = "openfist"
TOOLS = ("secret_store", "secret_forget", "secret_status", "cloud_complete")
MAX_TOKENS = 8192
_KEY_IN_TEXT_RE = re.compile(r"sk-(?:ant-)?[A-Za-z0-9_\-]{20,}")
_ANTHROPIC_VERSION = "2023-06-01"


class CloudError(Exception):
    """Something the provider or the credential store said. The text never carries a key."""

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(sanitize(message))
        self.status = status


def sanitize(text: Any) -> str:
    return _KEY_IN_TEXT_RE.sub("<key>", str(text or ""))


def provider_of(name: str) -> str:
    """`cloud:anthropic` -> `anthropic`; anything else is refused."""
    raw = str(name or "").strip().lower()
    prov = raw[len("cloud:"):] if raw.startswith("cloud:") else raw
    if prov not in PROVIDERS:
        raise CloudError(f"unknown secret name {raw!r}; OpenFist keeps keys for: " + ", ".join(f"cloud:{p}" for p in PROVIDERS), 400)
    return prov


def looks_like_key(provider: str, secret: str) -> bool:
    return bool(PROVIDERS[provider]["key_re"].match(str(secret or "").strip()))


# ------------------------------------------------------------------ the operating system's credential store
class _CREDENTIAL(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168


def _advapi() -> Any:
    adv = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    adv.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
    adv.CredWriteW.restype = wintypes.BOOL
    adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
    adv.CredReadW.restype = wintypes.BOOL
    adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    adv.CredDeleteW.restype = wintypes.BOOL
    adv.CredFree.argtypes = [ctypes.c_void_p]
    adv.CredFree.restype = None
    return adv


def _win_store(target: str, secret: str, comment: str = "OpenFist cloud lane key (11cx)") -> None:
    adv = _advapi()
    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIAL()
    cred.Type, cred.Persist = _CRED_TYPE_GENERIC, _CRED_PERSIST_LOCAL_MACHINE
    cred.TargetName, cred.UserName, cred.Comment = target, CRED_USER, comment
    cred.CredentialBlobSize, cred.CredentialBlob = len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    if not adv.CredWriteW(ctypes.byref(cred), 0):
        raise CloudError(f"Credential Manager refused the key (error {ctypes.get_last_error()})", 500)


def _win_read(target: str) -> Optional[str]:
    adv = _advapi()
    pcred = ctypes.POINTER(_CREDENTIAL)()
    if not adv.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
        err = ctypes.get_last_error()
        if err == _ERROR_NOT_FOUND:
            return None
        raise CloudError(f"Credential Manager could not be read (error {err})", 500)
    try:
        size = int(pcred.contents.CredentialBlobSize)
        raw = ctypes.string_at(pcred.contents.CredentialBlob, size) if size else b""
        return raw.decode("utf-16-le") or None
    finally:
        adv.CredFree(pcred)


def _win_forget(target: str) -> bool:
    adv = _advapi()
    if adv.CredDeleteW(target, _CRED_TYPE_GENERIC, 0):
        return True
    if ctypes.get_last_error() == _ERROR_NOT_FOUND:
        return False
    raise CloudError(f"Credential Manager could not delete the key (error {ctypes.get_last_error()})", 500)


def _mac(args: List[str], check: bool) -> subprocess.CompletedProcess:
    return quiet_run(["security", *args], capture_output=True, text=True, timeout=20, check=check)


def store_at(target: str, secret: str, comment: str = "OpenFist cloud lane key (11cx)") -> None:
    """Put one secret in the OS credential store under `target` (also used by discord_bot.py, 11fm)."""
    system = platform.system()
    if system == "Windows":
        return _win_store(target, secret, comment)
    if system == "Darwin":
        _mac(["add-generic-password", "-U", "-a", CRED_USER, "-s", target, "-w", secret], True)
        return None
    raise CloudError("this host has no credential store OpenFist knows (Windows Credential Manager or the macOS Keychain)", 501)


def read_at(target: str) -> Optional[str]:
    system = platform.system()
    if system == "Windows":
        return _win_read(target)
    if system == "Darwin":
        proc = _mac(["find-generic-password", "-a", CRED_USER, "-s", target, "-w"], False)
        return proc.stdout.strip() or None if proc.returncode == 0 else None
    return None


def forget_at(target: str) -> bool:
    system = platform.system()
    if system == "Windows":
        return _win_forget(target)
    if system == "Darwin":
        return _mac(["delete-generic-password", "-a", CRED_USER, "-s", target], False).returncode == 0
    return False


def store_secret(provider: str, secret: str) -> None:
    return store_at(PROVIDERS[provider]["target"], secret)


def read_secret(provider: str) -> Optional[str]:
    return read_at(PROVIDERS[provider]["target"])


def forget_secret(provider: str) -> bool:
    return forget_at(PROVIDERS[provider]["target"])


# ------------------------------------------------------------------------------------- the providers
def _headers(provider: str, key: str) -> Dict[str, str]:
    if provider == "anthropic":
        return {"x-api-key": key, "anthropic-version": _ANTHROPIC_VERSION, "content-type": "application/json"}
    return {"Authorization": f"Bearer {key}", "content-type": "application/json"}


def _request(method: str, provider: str, path: str, key: str, body: Any = None, timeout: float = 30.0) -> httpx.Response:
    url = f"https://{PROVIDERS[provider]['host']}{path}"
    try:
        return httpx.request(method, url, headers=_headers(provider, key), json=body, timeout=timeout)
    except httpx.HTTPError as exc:
        raise CloudError(f"{PROVIDERS[provider]['label']} unreachable: {exc.__class__.__name__}", 502) from None


def _error_text(resp: httpx.Response) -> str:
    """The provider's message, then its status and error type in brackets (10ba RF3: the service tells a retired model
    from a rate limit from a spent budget by these, so the owner gets a reply that names the cause, not a 500)."""
    try:
        data = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}"
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        kind = str(err.get("type") or err.get("code") or "")
        return str(err.get("message") or kind or "no message") + f" (HTTP {resp.status_code}{' ' + kind if kind else ''})"
    return str(err or "no message") + f" (HTTP {resp.status_code})"


def _family(model_id: str, lines: List[str]) -> str:
    """Which line a model id belongs to: the models listing's `line` when the id names it ("claude-sonnet-4-5",
    "claude-3-7-sonnet-20250219" -> "sonnet"), else ''."""
    words = set(re.split(r"[^a-z0-9]+", str(model_id or "").lower()))
    for line in lines:
        if line and line.lower() in words:
            return line.lower()
    return ""


def newest_like(provider: str, key: str, model: str) -> str:
    """10ba RF3: the newest ACTIVE model of the same line as `model` (a retired sonnet -> the newest sonnet), read from
    the provider's own models listing, newest first. '' when the provider has no lines (OpenAI) or none match: then
    the service falls back to its current default once, and failing that the owner is told what to say."""
    if provider != "anthropic":
        return ""
    resp = _request("GET", provider, "/v1/models?limit=100", key, timeout=20.0)
    if resp.status_code >= 400:
        return ""
    try:
        data = resp.json().get("data") or []
    except (ValueError, AttributeError):
        return ""
    rows = [m for m in data if isinstance(m, dict) and m.get("id") and str(m.get("lifecycle") or "active") == "active"]
    lines = sorted({str(m.get("line") or "") for m in rows if m.get("line")} | {"opus", "sonnet", "haiku"}, key=len, reverse=True)
    want = _family(model, lines)
    if not want:
        return ""
    rows.sort(key=lambda m: str(m.get("created_at") or ""), reverse=True)   # the listing is newest first; sorting keeps it so if it ever is not
    for m in rows:
        if str(m.get("id")) != model and (str(m.get("line") or "").lower() or _family(str(m.get("id")), lines)) == want:
            return str(m.get("id"))
    return ""


def check_key(provider: str, key: str) -> Dict[str, Any]:
    """The cheapest authenticated call each provider has: its models listing. 401/403 = the key is wrong."""
    resp = _request("GET", provider, "/v1/models", key, timeout=20.0)
    if resp.status_code in (401, 403):
        raise CloudError(f"{PROVIDERS[provider]['label']} rejected the key ({_error_text(resp)})", 401)
    if resp.status_code >= 400:
        raise CloudError(f"{PROVIDERS[provider]['label']} said: {_error_text(resp)}", 502)
    try:
        data = resp.json()
    except ValueError:
        data = {}
    models = data.get("data") if isinstance(data, dict) else None
    return {"ok": True, "models": len(models) if isinstance(models, list) else 0}


def _split_system(messages: List[Dict[str, Any]]) -> Any:
    system_parts: List[str] = []
    turns: List[Dict[str, str]] = []
    for m in messages or []:
        role = str((m or {}).get("role") or "user")
        content = str((m or {}).get("content") or "")
        if role == "system":
            system_parts.append(content)
        else:
            turns.append({"role": "assistant" if role == "assistant" else "user", "content": content})
    if not turns:
        turns = [{"role": "user", "content": "\n\n".join(system_parts) or "(empty)"}]
        system_parts = []
    return "\n\n".join(system_parts).strip(), turns


def complete(provider: str, model: str, messages: List[Dict[str, Any]], max_tokens: int = MAX_TOKENS) -> Dict[str, Any]:
    """One completion. Returns {text, model, input_tokens, output_tokens, bytes_out, bytes_in, stop}."""
    key = read_secret(provider)
    if not key:
        raise CloudError(f"no {PROVIDERS[provider]['label']} key is stored on this host; say \"add my {provider} key\" in OpenFist first", 409)
    max_tokens = max(16, min(int(max_tokens or MAX_TOKENS), 32000))
    if provider == "anthropic":
        system_text, turns = _split_system(messages)
        body: Dict[str, Any] = {"model": model, "max_tokens": max_tokens, "messages": turns}
        if system_text:
            body["system"] = system_text
        path = "/v1/messages"
    else:
        body = {"model": model, "max_tokens": max_tokens,
                "messages": [{"role": str(m.get("role") or "user"), "content": str(m.get("content") or "")} for m in (messages or []) if isinstance(m, dict)]}
        path = "/v1/chat/completions"
    raw = json.dumps(body).encode("utf-8")
    resp = _request("POST", provider, path, key, body=body, timeout=180.0)
    fallback_from = ""
    if resp.status_code == 404:   # 10ba RF3: a retired or unknown model -> the newest of its line, once, and the reply says so
        newer = newest_like(provider, key, model)
        if newer:
            fallback_from, model = model, newer
            body["model"] = newer
            raw = json.dumps(body).encode("utf-8")
            resp = _request("POST", provider, path, key, body=body, timeout=180.0)
    key = ""
    if resp.status_code in (401, 403):
        raise CloudError(f"{PROVIDERS[provider]['label']} rejected the stored key ({_error_text(resp)}); say \"forget my {provider} key\" and add it again", 401)
    if resp.status_code >= 400:
        raise CloudError(f"{PROVIDERS[provider]['label']} said: {_error_text(resp)}", 502)
    try:
        data = resp.json()
    except ValueError:
        raise CloudError(f"{PROVIDERS[provider]['label']} answered without JSON", 502) from None
    if provider == "anthropic":
        text = "".join(str(b.get("text") or "") for b in (data.get("content") or []) if isinstance(b, dict) and b.get("type") == "text")
        usage = data.get("usage") or {}
        out = {"text": text, "model": str(data.get("model") or model), "input_tokens": int(usage.get("input_tokens") or 0),
               "output_tokens": int(usage.get("output_tokens") or 0), "stop": str(data.get("stop_reason") or "")}
    else:
        choice = ((data.get("choices") or [{}])[0] or {})
        text = str(((choice.get("message") or {}).get("content")) or "")
        usage = data.get("usage") or {}
        out = {"text": text, "model": str(data.get("model") or model), "input_tokens": int(usage.get("prompt_tokens") or 0),
               "output_tokens": int(usage.get("completion_tokens") or 0), "stop": str(choice.get("finish_reason") or "")}
    out.update({"ok": True, "provider": provider, "bytes_out": len(raw), "bytes_in": len(resp.content or b"")})
    if fallback_from:
        out["fallback_from"] = fallback_from
    return out


# ------------------------------------------------------------------------------------- the four tools
def handle(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    args = args if isinstance(args, dict) else {}
    if tool == "secret_store":
        provider = provider_of(str(args.get("name") or ""))
        secret = str(args.get("secret") or "").strip()
        if not looks_like_key(provider, secret):
            raise CloudError(f"that does not look like an {PROVIDERS[provider]['label']} API key", 400)
        checked = check_key(provider, secret)
        store_secret(provider, secret)
        secret = ""
        return {"ok": True, "name": f"cloud:{provider}", "provider": provider, "label": PROVIDERS[provider]["label"], "models": checked.get("models", 0)}
    if tool == "secret_forget":
        provider = provider_of(str(args.get("name") or ""))
        return {"ok": True, "name": f"cloud:{provider}", "forgotten": forget_secret(provider)}
    if tool == "secret_status":
        provider = provider_of(str(args.get("name") or ""))
        return {"ok": True, "name": f"cloud:{provider}", "stored": bool(read_secret(provider))}
    if tool == "cloud_complete":
        provider = provider_of(str(args.get("provider") or ""))
        model = str(args.get("model") or "").strip()
        if not model:
            raise CloudError("cloud_complete needs a model", 400)
        messages = args.get("messages") if isinstance(args.get("messages"), list) else []
        if not messages:
            raise CloudError("cloud_complete needs messages", 400)
        return complete(provider, model, messages, int(args.get("max_tokens") or MAX_TOKENS))
    raise CloudError(f"unknown cloud tool {tool}", 400)
