"""secret_vault.py -- wishlist S7 and S16 (REQUIREMENTS 11fj.6): secrets by handle, masked everywhere they could leak.

A job or a script names a secret as `{{secret:NAME}}`; the agent puts the value into THAT process's environment only
(`OF_SECRET_<NAME>`) and replaces the placeholder with the language's own reference to it, so the value is never in a
script file, never in a prompt, never in the ledger. Everything the agent answers is masked: the exact bytes of every
secret it knows (the vault's, the cloud keys', the `.env` file's keys and tokens) become `«secret:NAME»` -- in a
script's output, a job's log, a service's log, an error. Kept logs on disk are masked too (S16), once a job has ended.

  vault_set     {name, secret}   the owner's own words or the owner's own screen only -- never the AI's path: the AI
                                 never types a credential (REQUIREMENTS, "What OpenFist is for")
  vault_list    {}               names and when each was set; never a value
  vault_forget  {name}
  env_backups   {action: status|tidy}   S16: `.env` copies at the repo root (each may hold live keys) moved into
                                 security/env-backups (owner, SYSTEM and Administrators only); nothing is deleted
                                 unless OPENFIST_ENV_BACKUP_DAYS is set

Values live in the operating system's credential store (Windows Credential Manager, the macOS keychain) through the
same functions as the cloud keys; the agent's own list of names is `secrets.json` beside its key store.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple

import cloud_keys
from quiet_spawn import quiet_run   # every child process, no flashing windows (11r), text read as UTF-8
import tool_specs
from job_tools import ToolError

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
PLACEHOLDER_RE = re.compile(r"\{\{\s*secret:([A-Za-z0-9][A-Za-z0-9._-]{0,63})\s*\}\}")
TARGET_PREFIX = "OpenFist/secret/"
MIN_MASK_LEN = 6
_ENV_SECRET_KEY_RE = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASS)$", re.I)
_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {"root": None, "values": None, "via": None}
UNMASKED_TOOLS = frozenset({"key_create"})      # its reply IS a new key, shown once to the owner who asked for it


def configure(root: Path, repo: Optional[Path] = None, via: Any = None) -> None:
    _STATE.update(root=Path(root), repo=Path(repo) if repo else None, values=None, via=via)


def _from_the_ai() -> bool:
    via = _STATE.get("via")
    try:
        return callable(via) and str(via() or "") == "runner"
    except Exception:  # noqa: BLE001
        return False


def _index_path() -> Path:
    return Path(_STATE["root"] or ".") / "secrets.json"


def _index() -> Dict[str, Dict[str, Any]]:
    try:
        return json.loads(_index_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_index(idx: Dict[str, Dict[str, Any]]) -> None:
    p = _index_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(idx, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def env_name(name: str) -> str:
    return "OF_SECRET_" + re.sub(r"[^A-Za-z0-9]", "_", name).upper()


# ------------------------------------------------------------------ the store (the cloud keys' own OS-store calls)
def _store(name: str, secret: str) -> None:
    target = TARGET_PREFIX + name
    if sys.platform.startswith("win"):
        cloud_keys._win_store(target, secret)
    elif sys.platform == "darwin":
        cloud_keys._mac(["add-generic-password", "-U", "-a", cloud_keys.CRED_USER, "-s", target, "-w", secret], True)
    else:
        raise ToolError(501, "no credential store on this platform (Windows and macOS only)")


def _read(name: str) -> Optional[str]:
    target = TARGET_PREFIX + name
    if sys.platform.startswith("win"):
        return cloud_keys._win_read(target)
    if sys.platform == "darwin":
        cp = cloud_keys._mac(["find-generic-password", "-a", cloud_keys.CRED_USER, "-s", target, "-w"], False)
        return cp.stdout.strip() if cp.returncode == 0 else None
    return None


def _forget(name: str) -> bool:
    target = TARGET_PREFIX + name
    if sys.platform.startswith("win"):
        return bool(cloud_keys._win_forget(target))
    if sys.platform == "darwin":
        return cloud_keys._mac(["delete-generic-password", "-a", cloud_keys.CRED_USER, "-s", target], False).returncode == 0
    return False


def value(name: str) -> Optional[str]:
    """A vault secret's value for the agent's own use (ssh_run's identity); None when there is none."""
    n = str(name or "").strip().lower()
    return _read(n) if NAME_RE.match(n) and n in _index() else None


# ------------------------------------------------------------------ what gets masked
def _env_file_secrets() -> Dict[str, str]:
    repo = _STATE.get("repo")
    out: Dict[str, str] = {}
    if not repo:
        return out
    try:
        for line in (Path(repo) / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            k, sep, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if sep and not k.startswith("#") and _ENV_SECRET_KEY_RE.search(k) and len(v) >= 12:
                out[f"env:{k}"] = v
    except OSError:
        pass
    return out


def known_values(refresh: bool = False) -> Dict[str, str]:
    """name -> value for everything to mask: the vault, the cloud keys, the .env file's keys and tokens."""
    with _LOCK:
        if _STATE.get("values") is not None and not refresh:
            return dict(_STATE["values"])
        vals: Dict[str, str] = {}
        for name in _index():
            try:
                v = _read(name)
            except Exception:  # noqa: BLE001 -- a store that can't be read masks what it can
                v = None
            if v:
                vals[name] = v
        for prov in cloud_keys.PROVIDERS:
            try:
                v = cloud_keys.read_secret(prov)
            except Exception:  # noqa: BLE001
                v = None
            if v:
                vals[f"cloud:{prov}"] = v
        vals.update(_env_file_secrets())
        _STATE["values"] = {k: v for k, v in vals.items() if v and len(v) >= MIN_MASK_LEN}
        return dict(_STATE["values"])


def mask(text: Any, values: Optional[Dict[str, str]] = None) -> Any:
    if not isinstance(text, str) or not text:
        return text
    for name, v in sorted((values if values is not None else known_values()).items(), key=lambda kv: -len(kv[1])):
        if v in text:
            text = text.replace(v, f"«secret:{name}»")
    return text


def mask_obj(obj: Any, values: Optional[Dict[str, str]] = None) -> Any:
    """Every string in a reply, masked (one pass over the JSON shape)."""
    vals = values if values is not None else known_values()
    if not vals:
        return obj
    if isinstance(obj, str):
        return mask(obj, vals)
    if isinstance(obj, dict):
        return {k: mask_obj(v, vals) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_obj(v, vals) for v in obj]
    return obj


# ------------------------------------------------------------------ {{secret:NAME}} in a script
def _reference(lang: str, name: str, quoted: bool) -> str:
    var = env_name(name)
    lang = (lang or "").lower()
    if lang in ("powershell", "pwsh", "ps1"):
        return f'"$env:{var}"' if quoted else f"$env:{var}"
    if lang in ("cmd", "bat", "batch"):
        return f'"%{var}%"' if quoted else f"%{var}%"
    if lang in ("python", "py", "python3"):
        return f"os.environ[{var!r}]"
    return f'"${{{var}}}"' if quoted else f"${{{var}}}"        # bash, sh, zsh


def resolve(script: str, lang: str) -> Tuple[str, Dict[str, str], List[str]]:
    """(script with references, the environment to add, the names used). A name not in the vault is a 404."""
    names = list(dict.fromkeys(m.group(1).lower() for m in PLACEHOLDER_RE.finditer(script or "")))
    if not names:
        return script, {}, []
    env: Dict[str, str] = {}
    for n in names:
        if not NAME_RE.match(n):
            raise ToolError(400, f"not a secret name: {n!r}")
        v = _read(n) if n in _index() else None
        if not v:
            raise ToolError(404, f"no secret named {n!r} in the vault (the owner adds one with vault_set; vault_list shows the names)")
        env[env_name(n)] = v
    out = script
    py = (lang or "").lower() in ("python", "py", "python3")
    if py and "import os" not in out:
        out = "import os\n" + out

    def sub(m: "re.Match[str]") -> str:
        return _reference(lang, m.group(1).lower(), False)
    for q in ('"', "'"):              # a quoted placeholder becomes the language's own quoted reference
        out = re.sub(re.escape(q) + r"\{\{\s*secret:([A-Za-z0-9][A-Za-z0-9._-]{0,63})\s*\}\}" + re.escape(q),
                     lambda m: _reference(lang, m.group(1).lower(), True), out)
    return PLACEHOLDER_RE.sub(sub, out), env, names


# ------------------------------------------------------------------ S16: kept logs and .env copies
def mask_file(path: Path, values: Optional[Dict[str, str]] = None) -> bool:
    """Rewrite one kept log with every known secret masked; True when it changed."""
    vals = values if values is not None else known_values()
    if not vals:
        return False
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return False
    text = raw.decode("utf-8", errors="surrogateescape")
    masked = mask(text, vals)
    if masked == text:
        return False
    tmp = Path(str(path) + ".mask-tmp")
    tmp.write_bytes(masked.encode("utf-8", errors="surrogateescape"))
    os.replace(tmp, path)
    return True


def mask_kept_logs(dirs: Iterable[Path], older_than_s: float = 120.0, since: float = 0.0,
                   exclude: Iterable[str] = ()) -> Dict[str, Any]:
    """Every *.log / *.out / *.err in `dirs` last written before now-older_than_s (and after `since`), masked."""
    vals = known_values()
    skip = set(exclude)
    checked, changed, newest = 0, 0, since
    cutoff = time.time() - older_than_s
    for d in dirs:
        if not Path(d).is_dir():
            continue
        for p in Path(d).iterdir():
            if p.suffix not in (".log", ".out", ".err") or p.name in skip:
                continue
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            if m <= since or m > cutoff:
                continue
            checked += 1
            newest = max(newest, m)
            if vals and mask_file(p, vals):
                changed += 1
    return {"checked": checked, "masked": changed, "cursor": newest}


_ENV_COPY_RE = re.compile(r"^\.env\.(?:bak|backup|old|orig|save)[^/\\]*$|^\.env\..*\.bak$", re.I)


def env_copies(repo: Path) -> List[Path]:
    return sorted(p for p in Path(repo).iterdir() if p.is_file() and _ENV_COPY_RE.match(p.name))


def _protect(folder: Path) -> str:
    """Owner, SYSTEM and Administrators only (Windows ACL); elsewhere 700."""
    if sys.platform.startswith("win"):
        user = os.environ.get("USERNAME") or ""
        argv = ["icacls", str(folder), "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"]
        if user:
            argv += [f"{user}:(OI)(CI)F"]
        cp = quiet_run(argv, capture_output=True, text=True, timeout=60)
        return "protected" if cp.returncode == 0 else f"icacls said: {(cp.stderr or cp.stdout).strip()[:200]}"
    os.chmod(folder, 0o700)
    return "protected"


class VaultSetArgs(tool_specs.ToolArgs):
    name: str
    secret: str


class VaultNameArgs(tool_specs.ToolArgs):
    name: str


class VaultListArgs(tool_specs.ToolArgs):
    pass


class EnvBackupsArgs(tool_specs.ToolArgs):
    action: Literal["status", "tidy"] = "status"


def _check_name(name: str) -> str:
    n = str(name or "").strip().lower()
    if not NAME_RE.match(n):
        raise ToolError(400, "a secret's name is 1-64 characters: lowercase letters, digits, '.', '_' or '-' (e.g. ssh.myserver, ebay.api)")
    return n


@tool_specs.register("vault_set", VaultSetArgs, "Keep a secret in the OS credential store under a name; jobs use it as {{secret:NAME}}. "
                     "The owner's own path only.", group="vault")
def vault_set(a: VaultSetArgs) -> Dict[str, Any]:
    if _from_the_ai():                 # the AI never types a credential: the owner's own screen or words only
        raise ToolError(403, "a secret is set by the owner himself (his screen, or the vault command on the PC), never by the AI")
    n = _check_name(a.name)
    if len(a.secret) < 4 or len(a.secret) > 8192:
        raise ToolError(400, "a secret is 4 to 8,192 characters")
    _store(n, a.secret)
    idx = _index()
    idx[n] = {"set_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "length": len(a.secret)}
    _write_index(idx)
    known_values(refresh=True)
    return {"ok": True, "name": n, "use_as": "{{secret:" + n + "}}", "env": env_name(n)}


@tool_specs.register("vault_list", VaultListArgs, "The vault's secret names and when each was set (never a value).", group="vault", read_only=True)
def vault_list(a: VaultListArgs) -> Dict[str, Any]:
    idx = _index()
    return {"ok": True, "secrets": [{"name": k, "set_at": v.get("set_at"), "use_as": "{{secret:" + k + "}}"} for k, v in sorted(idx.items())]}


@tool_specs.register("vault_forget", VaultNameArgs, "Remove a secret from the vault.", group="vault")
def vault_forget(a: VaultNameArgs) -> Dict[str, Any]:
    n = _check_name(a.name)
    idx = _index()
    gone = _forget(n) if n in idx else False
    idx.pop(n, None)
    _write_index(idx)
    known_values(refresh=True)
    return {"ok": True, "name": n, "removed": bool(gone)}


@tool_specs.register("env_backups", EnvBackupsArgs, "S16: .env copies at the repo root (status), or moved into a protected folder (tidy).",
                     group="vault")
def env_backups(a: EnvBackupsArgs) -> Dict[str, Any]:
    repo = Path(_STATE.get("repo") or ".")
    copies = env_copies(repo)
    dest = repo / "security" / "env-backups"
    if a.action == "status":
        kept = sorted(p.name for p in dest.iterdir()) if dest.is_dir() else []
        return {"ok": True, "at_repo_root": [p.name for p in copies], "in_protected_folder": kept, "folder": str(dest)}
    dest.mkdir(parents=True, exist_ok=True)
    protection = _protect(dest)
    moved = []
    for p in copies:
        target = dest / p.name
        n = 1
        while target.exists():
            target = dest / f"{p.name}.{n}"
            n += 1
        shutil.move(str(p), str(target))
        moved.append(target.name)
    removed: List[str] = []
    days = os.getenv("OPENFIST_ENV_BACKUP_DAYS", "").strip()
    if days.isdigit() and int(days) > 0:          # an age limit only when the owner set one
        cutoff = time.time() - int(days) * 86400
        for p in dest.iterdir():
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()
                removed.append(p.name)
    return {"ok": True, "moved": moved, "removed": removed, "folder": str(dest), "folder_access": protection}
