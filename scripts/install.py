#!/usr/bin/env python3
"""OpenFist installer — one command, any machine, no manual steps.

REQUIREMENTS.md section 11 is the contract this file implements:

  * one command installs everything, on Windows, macOS or Linux;
  * every capability built in this project comes up as part of the same install;
  * running it again repairs and upgrades rather than duplicating or failing;
  * each component is confirmed by a health check before it is reported as installed,
    and an unverified component is reported as unverified rather than as success.

It is deliberately stdlib-only and single-file: it has to run on a machine where nothing
has been set up yet, including pip packages. The two bootstrap wrappers (install.ps1 and
install.sh) do exactly one thing each -- find or provision a Python and hand off to here --
so that all the real logic lives in one place instead of in two shells that drift apart.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

REPO = Path(__file__).resolve().parent.parent
IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"
MIN_PYTHON = (3, 9)

MODEL_URL = ("https://huggingface.co/stabilityai/sdxl-turbo/resolve/main/"
             "sd_xl_turbo_1.0_fp16.safetensors")
MODEL_FILE = "sd_xl_turbo_1.0_fp16.safetensors"
MODEL_MIN_BYTES = 6_000_000_000

IMAGE_PACKAGES = ["diffusers", "transformers", "accelerate", "safetensors",
                  "sentencepiece", "fastapi", "uvicorn", "pillow"]

# ----------------------------------------------------------------------------- reporting

GREEN, YELLOW, RED, DIM, RESET = "\033[32m", "\033[33m", "\033[31m", "\033[2m", "\033[0m"
if IS_WINDOWS and not os.getenv("WT_SESSION") and not os.getenv("ANSICON"):
    GREEN = YELLOW = RED = DIM = RESET = ""


class Report:
    """One status line per component, and a verdict that cannot overstate what was verified."""

    OK, WARN, FAIL, SKIP = "ok", "warn", "fail", "skip"

    def __init__(self) -> None:
        self.rows: List[Tuple[str, str, str]] = []

    def add(self, component: str, state: str, detail: str = "") -> None:
        self.rows.append((component, state, detail))
        colour = {self.OK: GREEN, self.WARN: YELLOW, self.FAIL: RED, self.SKIP: DIM}[state]
        label = {self.OK: "  ok  ", self.WARN: " warn ", self.FAIL: " FAIL ", self.SKIP: " skip "}[state]
        print(f"[{colour}{label}{RESET}] {component:<22} {detail}", flush=True)

    @property
    def failed(self) -> List[Tuple[str, str, str]]:
        return [r for r in self.rows if r[1] == self.FAIL]

    def summary(self) -> str:
        counts: Dict[str, int] = {}
        for _, state, _ in self.rows:
            counts[state] = counts.get(state, 0) + 1
        return "  ".join(f"{state}={counts[state]}" for state in
                         (self.OK, self.WARN, self.FAIL, self.SKIP) if state in counts)


def say(message: str) -> None:
    print(f"[step] {message}", flush=True)


def note(message: str) -> None:
    print(f"{DIM}       {message}{RESET}", flush=True)


# ----------------------------------------------------------------------------- platform

def detect_platform() -> Dict[str, Any]:
    machine = platform.machine().lower()
    info = {
        "os": "windows" if IS_WINDOWS else ("macos" if IS_MAC else "linux"),
        "arch": machine,
        "apple_silicon": IS_MAC and machine in {"arm64", "aarch64"},
        "python": sys.version.split()[0],
    }
    info["nvidia"] = has_nvidia()
    if info["os"] == "macos":
        info["accelerator"] = "mps" if info["apple_silicon"] else "cpu"
    else:
        info["accelerator"] = "cuda" if info["nvidia"] else "cpu"
    return info


def has_nvidia() -> bool:
    if shutil.which("nvidia-smi") is None:
        return False
    try:
        done = quiet_run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=20)
    except Exception:  # pylint: disable=broad-except
        return False
    return done.returncode == 0 and "GPU" in (done.stdout or "")


def torch_install_args(info: Dict[str, Any]) -> List[str]:
    """The single most common way a local image backend ends up 'broken': a plain
    `pip install torch` gives a CPU-only wheel on Windows, and SDXL on CPU is minutes."""
    if info["os"] == "macos":
        return ["torch", "torchvision"]          # the default wheel already carries MPS
    if info["nvidia"]:
        return ["torch", "torchvision", "--index-url", "https://download.pytorch.org/whl/cu121"]
    return ["torch", "torchvision", "--index-url", "https://download.pytorch.org/whl/cpu"]


# ----------------------------------------------------------------------------- python discovery

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")


def _python_version(executable: str) -> Optional[Tuple[int, int, int]]:
    try:
        done = quiet_run([executable, "-c",
                               "import sys;print('%d.%d.%d' % sys.version_info[:3])"],
                              capture_output=True, text=True, timeout=25)
    except Exception:  # pylint: disable=broad-except
        return None
    if done.returncode != 0:
        return None
    match = _VERSION_RE.match((done.stdout or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def candidate_pythons() -> List[str]:
    """Ordered candidates. The owner's machine is the reason for the pyenv-win branch: his `py`
    launcher is installed but has no registered interpreters ("No Installed Pythons Found!"),
    so anything that looks only at `py -3.x` fails on a machine that has Python."""
    found: List[str] = [sys.executable]
    for name in ("python3", "python"):
        which = shutil.which(name)
        if which:
            found.append(which)
    if IS_WINDOWS:
        pyenv = Path(os.path.expanduser("~")) / ".pyenv" / "pyenv-win" / "versions"
        if pyenv.is_dir():
            for entry in sorted(pyenv.iterdir(), reverse=True):
                if any(tag in entry.name for tag in ("a", "b", "rc")):
                    continue                      # skip alphas/betas/release candidates
                exe = entry / "python.exe"
                if exe.is_file():
                    found.append(str(exe))
        launcher = shutil.which("py")
        if launcher:
            try:
                listing = quiet_run([launcher, "-0p"], capture_output=True, text=True, timeout=25)
                for line in (listing.stdout or "").splitlines():
                    match = re.search(r"([A-Za-z]:\\[^\r\n]*python\.exe)", line)
                    if match:
                        found.append(match.group(1))
            except Exception:  # pylint: disable=broad-except
                pass
    else:
        for base in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
            for minor in range(13, 8, -1):
                exe = Path(base) / f"python3.{minor}"
                if exe.is_file():
                    found.append(str(exe))
    seen: set = set()
    ordered: List[str] = []
    for item in found:
        resolved = str(Path(item))
        if resolved not in seen:
            seen.add(resolved)
            ordered.append(resolved)
    return ordered


def find_python(minimum: Tuple[int, int] = MIN_PYTHON) -> Optional[str]:
    for candidate in candidate_pythons():
        version = _python_version(candidate)
        if version and version[:2] >= minimum:
            return candidate
    return None


# ----------------------------------------------------------------------------- env file

def parse_env(text: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value.strip()
    return values


# 11ft: settings a launcher, compose, a container image, the fleet pairing or a command-line tool sets for itself.
# A value in .env would fight whatever sets it, so the backfill never writes these, and tests/test_env_settings.py
# accepts them as declared. Every other setting any file reads is declared in .env.example, as an active KEY=value
# line (written into .env, as always) or a commented "#KEY=default" line (documentation: the code's default applies,
# so a newer release can still improve it).
ENV_INTERNAL_SETTINGS = frozenset({
    # command-line tools, the bench and the release sync read these from their own environment
    "OPENFIST_AGENT_URL", "OPENFIST_KEY", "OPENFIST_URL", "OPENFIST_PLUGINS_DIR", "OPENFIST_PROBE_API",
    "OPENFIST_QUEUE_RUN", "OPENFIST_QUEUE_SCRATCH", "OPENFIST_OLLAMA_URL", "OPENFIST_RELEASE_SYNC", "OPENFIST_RELEASE_SYNC_FOREGROUND", "OPENFIST_RELEASE_SYNC_NOTIFY",
    "OPENFIST_CARD",                                     # 10bn PS3: gpu_report.py hands its own PowerShell the card's name as data
    # start-stack's own switches, per run
    "OPENFIST_PYTHON",                                   # 10bg CAP4 N4: the host agent tells its scripts which Python has its packages
    "OPENFIST_SHEETS_AGAIN",                             # 10bg CAP4 N5: the same, for the spreadsheet and Word worker
    "OPENFIST_MEDIA_AGAIN",                              # 10bg CAP4 N4: a picture script's own child process, so it retries once
    "OPENFIST_NATIVE", "OPENFIST_NO_AUTO_START", "OPENFIST_NO_NATIVE_FALLBACK", "OPENFIST_RESTART",
    "OPENFIST_INITIAL_CHECK_SECONDS", "OPENFIST_DAEMON_TIMEOUT_SECONDS", "OPENFIST_CONTAINER_OLLAMA_PORT",
    # 10bg OC1: what the bench sets for OpenClaw's child process only (Ollama's documented placeholder, not a key)
    "OLLAMA_API_KEY",
    # set by compose, a container image or a launcher (native shape, supervisors)
    "OPENFIST_CAPABILITY", "OPENFIST_CAPABILITY_DIR", "OPENFIST_CAPABILITY_REPO_ROOT", "OPENFIST_DATA_DIR",
    "OPENFIST_ENV_FILE", "OPENFIST_MODEL_CATALOG", "OPENFIST_SKILL_PACK_DIR", "OPENFIST_SKILL_DRAFT_DIR",
    "OPENFIST_TLS_CA_FILE", "OPENFIST_TLS_NATIVE_CADDYFILE", "OPENFIST_TLS_PUBLIC_CADDY", "OPENFIST_HOST",
    "OPENFIST_MATRIX_URL", "OPENFIST_VOICE_SERVICE_URL", "OPENFIST_RUNTIME_MODE", "OPENFIST_IMAGE_HOST",
    "OPENFIST_PIPER_PORT", "OPENFIST_PIPER_REQUEST_TIMEOUT", "OPENFIST_PIPER_START_TIMEOUT", "OPENFIST_BAN_FILE",
    "OPENFIST_HOST_JOBS_DIR", "OPENFIST_HOST_SYNC_DIR", "OPENFIST_HOST_ADDRESS_NOTE", "OPENFIST_HOST_KEY_STORE",
    "OPENFIST_ALLOW_ELEVATED_FRONT", "OPENFIST_BROWSER_PROFILE_DIR", "OPENFIST_SUPERVISED_BY",
    # Ollama's own variables inside the llm container, set by compose (OLLAMA_NUM_GPU from OPENFIST_GPU_MAX_LAYERS)
    "OLLAMA_HOST", "OLLAMA_NUM_GPU",
    # the fleet's pairing, written at join time
    "OPENFIST_FLEET_STACK_KEY_ID", "OPENFIST_FLEET_STACK_CA",
})

ENV_ACTIVE_LINE = re.compile(r"^([A-Z][A-Z0-9_]*)\s*=")
ENV_DOC_LINE = re.compile(r"^#\s?([A-Z][A-Z0-9_]*)=")
ENV_MENTION = re.compile(r"^[ \t]*#?[ \t]*([A-Z][A-Z0-9_]*)[ \t]*=", re.M)
ENV_GROUP_HEADER = re.compile(r"^#\s*-{3}\s.*-{3}\s*$")
UTF8_BOM = b"\xef\xbb\xbf"


def env_example_entries(example_text: str) -> List[Tuple[str, str, str, str, Tuple[str, ...]]]:
    """(kind, key, line, header, comment) for every setting line of .env.example, in order. kind is "active" for a
    KEY=value line and "doc" for a commented "#KEY=default" line; header is the "# --- group ---" line it sits under
    ("" before the first one); comment is the comment lines directly above it (shared by the keys that follow)."""
    entries: List[Tuple[str, str, str, str, Tuple[str, ...]]] = []
    header, comment, after_key = "", [], False
    for raw in example_text.splitlines():
        line = raw.strip()
        if not line:
            comment, after_key = [], False
            continue
        match = ENV_ACTIVE_LINE.match(line) or ENV_DOC_LINE.match(line)
        if match:
            kind = "doc" if line.startswith("#") else "active"
            entries.append((kind, match.group(1), line, header, tuple(comment)))
            after_key = True
        elif line.startswith("#"):
            if ENV_GROUP_HEADER.match(line):
                header, comment, after_key = line, [], False
            else:
                if after_key:
                    comment, after_key = [], False
                comment.append(line)
    return entries


def env_missing_lines(existing_text: str, example_text: str, today: str = "") -> Tuple[List[str], List[str]]:
    """What a .env lacks from .env.example, as (lines to append, names). Two kinds arrive (11ft): an active
    setting the .env does not mention (KEY=value, what the installer always added) and a documented default it does
    not mention at all (the commented line, with its group header and comment). A key the .env mentions in any form,
    his own commented-out line included, is left alone; internal settings are never written."""
    existing = parse_env(existing_text)
    mentioned = set(ENV_MENTION.findall(existing_text)) | set(existing)
    entries = env_example_entries(example_text)
    active_in_example = {key for kind, key, _, _, _ in entries if kind == "active"}
    body: List[str] = []
    names: List[str] = []
    last_header: Optional[str] = None
    last_comment: Optional[Tuple[str, ...]] = None
    for kind, key, line, header, comment in entries:
        if key in ENV_INTERNAL_SETTINGS or key in names or key in mentioned:
            continue
        if kind == "doc" and key in active_in_example:
            continue
        if header and header != last_header:
            body.extend(["", header])
            last_header, last_comment = header, None
        if comment and comment != last_comment:
            body.extend(comment)
        last_comment = comment
        body.append(f"{key}={parse_env(line).get(key, '')}" if kind == "active" else line)
        names.append(key)
    if not names:
        return [], []
    when = today or time.strftime("%Y-%m-%d")
    head = [f"# --- added by OpenFist on {when} (11ft): settings this build knows about ---"]
    if any(line.startswith("#") and ENV_DOC_LINE.match(line) for line in body):
        head.append('# A line starting with "#" is a documented default: the code\'s own default applies until you '
                    'remove the "#" and set a value.')
    return head + body, names


def merge_env(existing_text: str, example_text: str, updates: Dict[str, str], today: str = "") -> str:
    """Idempotent .env authoring: keep every value the user already has, append only keys that
    are genuinely absent, and never reorder or strip his comments. Keeps the file's line endings."""
    existing = parse_env(existing_text)
    newline = "\r\n" if "\r\n" in existing_text else "\n"
    lines = existing_text.splitlines()

    def set_key(key: str, value: str) -> None:
        for index, line in enumerate(lines):
            if line.strip().startswith(f"{key}="):
                lines[index] = f"{key}={value}"
                return
        lines.append(f"{key}={value}")

    for key, value in updates.items():
        if existing.get(key, "") != value:
            set_key(key, value)
        existing[key] = value

    added, _ = env_missing_lines("\n".join(lines), example_text, today)
    if added:
        lines.append("")
        lines.extend(added)

    text = newline.join(lines)
    return text + newline


def read_env_file(path: Path) -> Tuple[str, bool]:
    """The .env's text and whether it starts with a byte-order mark (kept on write)."""
    data = path.read_bytes() if path.is_file() else b""
    bom = data.startswith(UTF8_BOM)
    return data[len(UTF8_BOM):].decode("utf-8") if bom else data.decode("utf-8"), bom


def write_env_file(path: Path, old_text: str, new_text: str, bom: bool) -> None:
    """Write IN PLACE: the .env is a single-file bind mount into the containers, and a rename would leave them on
    the old file. A pure append (the backfill's case) only appends, so nothing he wrote is rewritten."""
    if old_text and new_text.startswith(old_text):
        with open(path, "ab") as handle:
            handle.write(new_text[len(old_text):].encode("utf-8"))
        return
    mode = "r+b" if path.is_file() else "wb"
    with open(path, mode) as handle:
        handle.seek(0)
        handle.write((UTF8_BOM if bom else b"") + new_text.encode("utf-8"))
        handle.truncate()


def backfill_env(env_path: Optional[Path] = None, example_path: Optional[Path] = None,
                 write: bool = True) -> Tuple[List[str], List[str]]:
    """11ft: bring an existing .env up to this build's .env.example. Returns (names added, or with write=False the
    names missing; names in .env that this build does not know). Never changes a value or a comment; no .env, no-op."""
    env_path = env_path or (REPO / ".env")
    example_path = example_path or (REPO / ".env.example")
    if not env_path.is_file() or not example_path.is_file():
        return [], []
    text, bom = read_env_file(env_path)
    example_text, _ = read_env_file(example_path)
    lines, names = env_missing_lines(text, example_text)
    declared = {key for _, key, _, _, _ in env_example_entries(example_text)}
    declared |= set(re.findall(r"\b((?:OPENFIST|OLLAMA)_[A-Z0-9_]+)=", example_text))
    unknown = sorted(k for k in parse_env(text) if re.match(r"(OPENFIST|OLLAMA)_", k)
                     and k not in declared and k not in ENV_INTERNAL_SETTINGS)
    if write and names:
        write_env_file(env_path, text, merge_env(text, example_text, {}), bom)
    return names, unknown


def env_only(check: bool) -> int:
    """--env-only / --env-check: quick, quiet when there is nothing to say, never fails the start that calls it."""
    try:
        names, unknown = backfill_env(write=not check)
    except Exception as exc:  # a broken .env must never stop the stack from starting
        print(f"[env] settings backfill skipped: {exc}")
        return 0
    if check:
        print(f"[env] missing {len(names)}: {', '.join(names)}" if names
              else "[env] .env has every setting this build knows about")
        if unknown:
            print(f"[env] in .env but unknown to this build (kept, never deleted): {', '.join(unknown)}")
    elif names:
        print(f"[env] added {len(names)} settings: {', '.join(names)}")
    return 0


HOST_TOOL_LIST_KEYS = ("OPENFIST_ALLOWED_HOST_TOOLS", "OPENFIST_AGENT_HOST_TOOLS")


def released_host_tools() -> List[str]:
    """Every host tool the runner is willing to forward, read from its source."""
    runner = REPO / "openfist-runner" / "runner_main.py"
    if not runner.is_file():
        return []
    text = runner.read_text(encoding="utf-8", errors="replace")
    block = re.search(r"RELEASED_HOST_TOOLS[^{]*\{(.*?)\}", text, re.S)
    if not block:
        return []
    return sorted(set(re.findall(r"[\"']([a-z][a-z0-9_]+)[\"']", block.group(1))))


def reconcile_host_tool_allowlists(env: Dict[str, str], report: Report) -> Dict[str, str]:
    """Add newly released host tools to the allow-lists in .env.

    There are FOUR allow-lists between the agent and a host tool: the host agent's
    trust profile, the runner's released set, the compose defaults, and explicit
    overrides in .env. A value set in .env wins over the compose default, so a list
    written months ago silently disables every tool added since -- and the symptom is
    not an error, it is a capability quietly reporting "unavailable".

    Measured on 2026-09-05: gpu_status was released, allowed by the trust profile and
    present in the compose defaults, and the broker still saw 0 MB free on a card with
    10.8 GB free, because .env pinned an older list.
    """
    released = set(released_host_tools())
    if not released:
        return {}

    updates: Dict[str, str] = {}
    for key in HOST_TOOL_LIST_KEYS:
        current = env.get(key, "")
        if not current.strip():
            continue                      # unset means the compose default applies; leave it
        have = [t.strip() for t in current.split(",") if t.strip()]
        missing = [t for t in sorted(released) if t not in have]
        if missing:
            updates[key] = ",".join(have + missing)
            report.add(key, Report.OK, f"added {', '.join(missing)}")
    if not updates:
        report.add("host tool allow-lists", Report.OK, "already current")
    return updates


def image_api_url(info: Dict[str, Any], port: int) -> str:
    """The service runs in a container, so 127.0.0.1 there is the container, not the machine."""
    return f"http://host.docker.internal:{port}"


def ensure_env(info: Dict[str, Any], report: Report) -> Dict[str, str]:
    env_path = REPO / ".env"
    example_path = REPO / ".env.example"
    existing_text, bom = read_env_file(env_path)
    example_text, _ = read_env_file(example_path)
    current = parse_env(existing_text)

    updates: Dict[str, str] = {}
    if not current.get("OPENFIST_HOST_CONTROL_API_KEY"):
        updates["OPENFIST_HOST_CONTROL_API_KEY"] = secrets.token_urlsafe(32)
    if not current.get("OPENFIST_LOCAL_API_TOKEN"):
        # The owner's own automation on this machine (self-test, bench) signs in with this instead
        # of a password + authenticator code; honoured only from a private/loopback address.
        updates["OPENFIST_LOCAL_API_TOKEN"] = secrets.token_urlsafe(32)
    if not current.get("OPENFIST_MATRIX_REGISTRATION_TOKEN"):
        # 11cw: the stack's own chat server takes a new account (the bot, the owner's phone) only with this.
        updates["OPENFIST_MATRIX_REGISTRATION_TOKEN"] = secrets.token_urlsafe(24)
    image_port = current.get("OPENFIST_IMAGE_PORT") or "7860"
    updates.setdefault("OPENFIST_IMAGE_PORT", image_port)
    if not current.get("OPENFIST_IMAGE_API_URL"):
        updates["OPENFIST_IMAGE_API_URL"] = image_api_url(info, int(image_port))
    if not current.get("OPENFIST_IMAGE_DEVICE") and info["accelerator"] in {"cuda", "mps"}:
        updates["OPENFIST_IMAGE_DEVICE"] = info["accelerator"]

    updates.update(reconcile_host_tool_allowlists(current, report))

    # HTTPS (REQUIREMENTS.md 11h): the certificate must cover every name this machine answers
    # to, and addresses change, so the site list is recomputed on every run -- as a union, so a
    # name someone added by hand is kept.
    tls_port = current.get("OPENFIST_TLS_PORT") or "8443"
    updates.setdefault("OPENFIST_TLS_PORT", tls_port)
    sites = tls_sites(int(tls_port), current.get("OPENFIST_TLS_SITES", ""))
    if sites != current.get("OPENFIST_TLS_SITES", ""):
        updates["OPENFIST_TLS_SITES"] = sites
    primary = primary_lan_address()
    if primary != current.get("OPENFIST_TLS_DEFAULT_SNI", ""):
        updates["OPENFIST_TLS_DEFAULT_SNI"] = primary   # the certificate served when a browser sends no SNI (IP URLs)
    updates.update(register_with_names_service(current, report))

    # The native front (REQUIREMENTS.md 11n): the service and the voice port listen on loopback
    # only, so the ONLY way in from the LAN or the internet is through Caddy -- which is what
    # makes its X-Forwarded-For trustworthy. Rancher/Docker still rewrite Caddy's own address on
    # the way into the container, so those ranges are the trusted proxies.
    mode = tls_front_mode({**current, **updates})
    updates.setdefault("OPENFIST_TLS_FRONT", mode)
    wanted_bind = "127.0.0.1" if mode == "native" else "0.0.0.0"
    if current.get("OPENFIST_BIND", "") != wanted_bind:
        updates["OPENFIST_BIND"] = wanted_bind
    if not current.get("OPENFIST_TRUSTED_PROXIES"):
        updates["OPENFIST_TRUSTED_PROXIES"] = "172.16.0.0/12,192.168.127.0/24,192.168.143.0/24,127.0.0.0/8"

    merged = merge_env(existing_text, example_text, updates)
    if merged != existing_text:
        write_env_file(env_path, existing_text, merged, bom)
        report.add(".env", Report.OK,
                   ("created" if not existing_text else "updated") +
                   (f" ({', '.join(sorted(updates))})" if updates else " (new keys added)"))
    else:
        report.add(".env", Report.OK, "already complete")
    return parse_env(merged)


# ----------------------------------------------------------------------------- processes

# Every child process the installer starts, without a console window flashing on the desktop
# (stated 2026-09-07: "make sure they run minimized across the system instead of brief pop-up
# windows"). CREATE_NO_WINDOW is what suppresses it; DETACHED_PROCESS suppresses CREATE_NO_WINDOW,
# so a detached child gets CREATE_NO_WINDOW + its own process group instead.
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200


def quiet_creationflags(existing: int = 0) -> int:
    if not IS_WINDOWS:
        return existing
    if existing & CREATE_NEW_CONSOLE:
        return existing
    if existing & DETACHED_PROCESS:
        existing = (existing & ~DETACHED_PROCESS) | CREATE_NEW_PROCESS_GROUP
    return existing | CREATE_NO_WINDOW


def quiet_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
    if IS_WINDOWS:
        kwargs["creationflags"] = quiet_creationflags(int(kwargs.get("creationflags", 0) or 0))
    return subprocess.run(*args, **kwargs)


def quiet_popen(*args: Any, **kwargs: Any) -> subprocess.Popen:
    if IS_WINDOWS:
        kwargs["creationflags"] = quiet_creationflags(int(kwargs.get("creationflags", 0) or 0))
    return subprocess.Popen(*args, **kwargs)


def run(cmd: Sequence[str], cwd: Optional[Path] = None, timeout: int = 1800,
        env: Optional[Dict[str, str]] = None, check: bool = False) -> subprocess.CompletedProcess:
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    done = quiet_run(list(cmd), cwd=str(cwd or REPO), capture_output=True, text=True,
                          timeout=timeout, env=merged_env)
    if check and done.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed ({done.returncode}): "
                           f"{(done.stderr or done.stdout or '').strip()[:500]}")
    return done


def start_detached(cmd: Sequence[str], log_path: Path, cwd: Optional[Path] = None,
                   env: Optional[Dict[str, str]] = None) -> int:
    """Launch a long-lived service that outlives this installer, with its output on disk.
    A service whose log goes nowhere cannot be diagnosed, and every start problem in this
    project so far was visible in the first ten lines of a log nobody had."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(log_path, "ab", buffering=0)  # pylint: disable=consider-using-with
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    kwargs: Dict[str, Any] = {"cwd": str(cwd or REPO), "stdout": handle, "stderr": handle,
                              "stdin": subprocess.DEVNULL, "env": merged_env}
    if IS_WINDOWS:
        kwargs["creationflags"] = quiet_creationflags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs["start_new_session"] = True
    return quiet_popen(list(cmd), **kwargs).pid  # pylint: disable=consider-using-with


def port_owner_pids(port: int) -> List[int]:
    pids: List[int] = []
    try:
        if IS_WINDOWS:
            done = quiet_run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                  text=True, timeout=30)
            for line in (done.stdout or "").splitlines():
                if f":{port} " in line and "LISTENING" in line:
                    parts = line.split()
                    if parts and parts[-1].isdigit():
                        pids.append(int(parts[-1]))
        else:
            done = quiet_run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
                                  capture_output=True, text=True, timeout=30)
            pids = [int(x) for x in (done.stdout or "").split() if x.isdigit()]
    except Exception:  # pylint: disable=broad-except
        return []
    return sorted(set(pids))


def free_port(port: int) -> bool:
    """A survivor on the port is why 'the restart did nothing' -- the new process dies on bind
    while the old one keeps serving stale code. Kill first, then start."""
    pids = port_owner_pids(port)
    if not pids:
        return True
    for pid in pids:
        try:
            if IS_WINDOWS:
                quiet_run(["taskkill", "/PID", str(pid), "/F", "/T"],
                               capture_output=True, timeout=30)
            else:
                os.kill(pid, 15)
        except Exception:  # pylint: disable=broad-except
            pass
    time.sleep(2.0)
    return not port_owner_pids(port)


def http_get(url: str, timeout: float = 5.0) -> Tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # nosec B310
            return response.getcode(), response.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception:  # pylint: disable=broad-except
        return 0, ""


def wait_http(url: str, seconds: float, interval: float = 2.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        code, _ = http_get(url, timeout=4.0)
        if 200 <= code < 500:
            return True
        time.sleep(interval)
    return False


# ----------------------------------------------------------------------------- venvs

def venv_python(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


def ensure_venv(venv_dir: Path, base_python: str, report: Report, label: str) -> Optional[Path]:
    if not base_python:
        return None   # PU5 part 4b: new_venv_base found no base at the venv's floor and said why; nothing is made
    python = venv_python(venv_dir)
    if not python.is_file():
        say(f"creating {label} virtual environment")
        done = run([base_python, "-m", "venv", str(venv_dir)], timeout=600)
        if done.returncode != 0 or not python.is_file():
            report.add(label, Report.FAIL,
                       f"could not create a venv: {(done.stderr or done.stdout).strip()[:200]}")
            return None
    run([str(python), "-m", "pip", "install", "--quiet", "--upgrade", "pip"], timeout=900)
    return python


def pip_install(python: Path, packages: Sequence[str], timeout: int = 3600) -> subprocess.CompletedProcess:
    return run([str(python), "-m", "pip", "install", "--quiet", *packages], timeout=timeout)


def python_minor(python: str) -> Optional[Tuple[int, int]]:
    """(major, minor) as the Python itself says it; None when it does not answer (a venv whose base is gone)."""
    try:
        done = run([str(python), "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.fullmatch(r"(\d+)\.(\d+)", (done.stdout or "").strip()) if done.returncode == 0 else None
    return (int(m.group(1)), int(m.group(2))) if m else None


def lock_args(python: Path) -> Tuple[List[str], str]:
    """PU3 part 2b (11ga): `-c locks/host-py<minor>.txt` when the lock of this Python's minor exists (it covers the
    agent's, the service's, the runner's and the tests' requirements: scripts/pylocks.py's "host"), so a native venv gets
    the versions the suite proved; else nothing, and why. The minor is asked of the Python itself."""
    got = python_minor(str(python))
    if got is None:
        return [], "unlocked: could not ask the Python its version"
    minor = "%d.%d" % got
    lock = REPO / "locks" / f"host-py{minor}.txt"
    if lock.is_file():
        return ["-c", str(lock)], f"locked to {lock.relative_to(REPO).as_posix()}"
    return [], f"unlocked: no lock for Python {minor}"


def install_requirements(python: Path, files: Sequence[Path], timeout: int = 3600) -> Tuple[subprocess.CompletedProcess, str]:
    """The one way the installer installs a requirements file the host lock covers (tests/test_pu3_locks.py fails on a
    pip_install of one that bypasses it): each file as written, constrained by the lock of the Python's minor."""
    args, said = lock_args(python)
    reqs = [a for f in files if f.is_file() for a in ("-r", str(f))]
    return pip_install(python, reqs + args, timeout=timeout), said


# ----------------------------------------------------------------------------- OpenFist's own Python (11ga, PLAN 10bc PU1c)

# The image venv's minor: torch's CUDA index (cu121) has no wheels past 3.12. PU5 part 4c: also the image backend's code
# floor; start-image-backend.ps1's $imageMinor and tests/test_py39_compat.py's FLOORS["image-backend"] are the same
# (tests/test_pu5_image_floor.py holds the three equal), and .venv-image is made only on OpenFist's own Python of this
# minor (new_venv_base(minor=)). The service's and the runner's venvs use the active environment's interpreter (the suite
# runs their code on it every push).
IMAGE_MINOR = "3.12"
# PU5 part 4b: the oldest Python .venv-service and .venv-runner may be on: their code's floor (tests/test_py39_compat.py's
# FLOORS, their images' Python). start-stack.sh's NATIVE_FLOOR and start-stack.ps1's $nativeFloor are the same
# (tests/test_pu5_native_floor.py holds the four equal); new_venv_base(floor=) keeps nothing below it.
NATIVE_FLOOR = (3, 11)


def _pyruntime() -> Any:
    """scripts/pyruntime.py: OpenFist's own Python (build / activate / interpreter)."""
    scripts = str(REPO / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import pyruntime  # noqa: WPS433  -- loaded when used: a checkout without the agent's folder never needs it
    return pyruntime


def own_python_environment(report: Report, runtime: Any = None) -> Optional[Path]:
    """PU1c: the host agent's environment on a new machine is OpenFist's own Python, built and checked by
    scripts/pyruntime.py, and made the production agent's when none is yet (or the one named is gone), so the start
    scripts run it from the agent's first start and nothing goes into the PC's Python. A working active one is kept: a
    newer build waits for the night's proof (PU2) and the staging agent runs it. None when it cannot be had (no uv, no
    way to github.com): the caller falls back to .venv-host from the PC's Python, as before PU1c."""
    try:
        pr = runtime if runtime is not None else _pyruntime()
    except Exception as exc:  # pylint: disable=broad-except
        report.add("openfist python", Report.WARN, f"scripts/pyruntime.py did not load ({exc}); the agent's venv comes "
                   "from the PC's Python (.venv-host)")
        return None
    say("OpenFist's own Python (uv's CPython, into .openfist-python; the PC's Python is not changed)")
    built = pr.build()
    if built.get("state") != "built":
        report.add("openfist python", Report.WARN, f"{str(built.get('why') or 'not built')[:200]} -- the agent's venv comes "
                   "from the PC's Python instead (.venv-host); re-running the installer tries again")
        return None
    rec = pr.load()
    entry = rec.get("envs", {}).get(rec.get("active") or "") or {}
    if not entry.get("python") or not Path(str(entry["python"])).is_file():
        done = pr.activate(name=built.get("env"))
        if done.get("state") != "active":
            report.add("openfist python", Report.WARN, f"{done.get('why')} -- the agent's venv comes from the PC's Python")
            return None
        rec = pr.load()
        entry = rec.get("envs", {}).get(rec.get("active") or "") or {}
    active = str(rec.get("active") or "")
    kept = "" if active == built.get("env") else f"; {built.get('env')} built, the staging agent runs it until it is proven"
    report.add("openfist python", Report.OK, f"{active} is the agent's (Python {entry.get('version')}){kept}")
    return Path(str(entry.get("python")))


def agent_environment(base_python: str, report: Report, runtime: Any = None) -> Optional[Path]:
    """The interpreter the host agent runs on: OpenFist's own (PU1c), else .venv-host from the PC's Python."""
    own = own_python_environment(report, runtime)
    if own is not None:
        return own
    return ensure_venv(REPO / ".venv-host", base_python, report, "host agent venv")


def new_venv_base(venv_dir: Path, base_python: str, report: Report, minor: Optional[str] = None,
                  runtime: Any = None, floor: Optional[Tuple[int, int]] = None) -> str:
    """PU1c: the interpreter a NEW .venv-service / .venv-runner / .venv-image is made from: OpenFist's own -- the active
    environment's interpreter, or uv's CPython `minor` when the venv's packages need another minor -- else the PC's
    Python. A venv that exists is repaired in place on whatever made it; moving one is the updater's (PLAN 10bc PU2).
    Every venv the installer makes, other than the .venv-host fallback, gets its base here
    (tests/test_pu1c_install.py fails on one that does not).

    PU5 part 4b: with `floor` (NATIVE_FLOOR: .venv-service / .venv-runner) nothing below it is kept or made. One that is
    there below it, or whose Python does not answer, is made again (remake_below_floor); a new one's base must be at or
    above it. '' when that cannot be had here: a warning says why, and ensure_venv makes nothing.

    PU5 part 4c: with `minor` (IMAGE_MINOR: .venv-image) the venv's code and packages need exactly that minor. A new one is
    made only on OpenFist's own Python of it, never the PC's ('' and a warning when that cannot be had); one that is there
    is kept as it is, with a warning when it is on another minor or does not answer (on_minor): moving it needs the card,
    which is scripts/pyvenvs.py image's. Keep start-image-backend.ps1 the same."""
    if venv_python(venv_dir).is_file() and floor is not None:
        have = python_minor(str(venv_python(venv_dir)))
        if have is None or have < floor:
            return remake_below_floor(venv_dir, base_python, report, floor, have, runtime)
    if venv_python(venv_dir).is_file():
        if minor:
            on_minor(venv_dir, minor, report)
        return base_python
    try:
        pr = runtime if runtime is not None else _pyruntime()
        if minor:
            got = pr.interpreter(minor=minor)
            path = str(got.get("interpreter") or "") if got.get("state") == "ready" else ""
            why = "" if path else str(got.get("why") or "")
        else:
            rec = pr.load()
            entry = rec.get("envs", {}).get(rec.get("active") or "") or {}
            path, why = str(entry.get("interpreter") or ""), "no active environment"
    except Exception as exc:  # pylint: disable=broad-except
        path, why = "", str(exc)
    if path and Path(path).is_file():
        say(f"{venv_dir.name} from OpenFist's own Python ({path})")
        return at_floor(path, venv_dir, report, floor)
    if minor:
        report.add(venv_dir.name, Report.WARN, f"not made: it is made only on OpenFist's own Python {minor}, never the "
                   f"PC's, and that one could not be had ({(why or 'not found')[:160]}); re-running the installer tries again")
        return ""
    if not at_floor(base_python, venv_dir, report, floor):
        return ""
    report.add(venv_dir.name, Report.WARN, f"made from the PC's Python: OpenFist's own was not there ({why[:160]})")
    return base_python


def on_minor(venv_dir: Path, minor: str, report: Report) -> None:
    """PU5 part 4c: an existing .venv-image is kept as it is: moving it needs the card (scripts/pyvenvs.py image makes it
    again beside the running one, smokes it and switches through the image backend's task). On another minor than its
    code's, or not answering, a warning says so and how. start-image-backend.ps1 says the same when it starts it."""
    have = python_minor(str(venv_python(venv_dir)))
    if have is None:
        report.add(venv_dir.name, Report.WARN, "does not answer (the Python it was made from may be gone): move it aside "
                   f"and re-run the installer, which makes it on OpenFist's own Python {minor}")
    elif "%d.%d" % have != minor:
        report.add(venv_dir.name, Report.WARN, "on Python %d.%d, not its code's %s: kept as it is; `python -B "
                   "scripts/pyruntime.py run scripts/pyvenvs.py image` makes it again on OpenFist's own Python %s beside it, "
                   "smokes it on the card and switches (run it when no game is running)" % (have + (minor, minor)))


def at_floor(base: str, venv_dir: Path, report: Report, floor: Optional[Tuple[int, int]]) -> str:
    """PU5 part 4b: `base` when it is at or above `floor` (or there is none); else '' and a warning why."""
    if floor is None:
        return base
    got = python_minor(base)
    if got is not None and got >= floor:
        return base
    report.add(venv_dir.name, Report.WARN, "not made: its code needs Python %d.%d or newer and %s is %s; OpenFist's own "
               "Python (which this installer makes when it can reach github.com) is" % (
                   floor + (base, "Python %d.%d" % got if got else "a Python that does not answer")))
    return ""


def remake_below_floor(venv_dir: Path, base_python: str, report: Report, floor: Tuple[int, int],
                       have: Optional[Tuple[int, int]], runtime: Any = None) -> str:
    """PU5 part 4b: a native venv below its code's floor (or whose Python does not answer) is never kept. Where
    OpenFist's own Python is installed the door's scripts/pyvenvs.py makes it again on it (the old one kept a week in
    .openfist-python/kept/, put back on red); elsewhere it is set aside into kept/ and made new from `base_python` when
    that one is at the floor. `base_python` when the venv is ready to be repaired or made; '' when not, said why (the
    old one then stays where it was). Keep start-stack's ensure_native_venv / Ensure-NativeVenv the same."""
    said = "Python %d.%d" % have if have else "a Python that does not answer"
    want = "%d.%d" % floor
    try:
        pr = runtime if runtime is not None else _pyruntime()
        root = Path(pr.ROOT)
        own = (root / pr.RECORD).is_file()
    except Exception:  # pylint: disable=broad-except
        pr, root, own = None, REPO / ".openfist-python", False
    py = venv_python(venv_dir)
    if own:
        say(f"{venv_dir.name} is on {said}, below its code's {want}: made again on OpenFist's own Python")
        done = run([sys.executable, "-B", str(REPO / "scripts" / "pyruntime.py"), "run", str(REPO / "scripts" / "pyvenvs.py"),
                    "move", "--venv", venv_dir.name], timeout=3600)
        now = python_minor(str(py)) if py.is_file() else None
        if now is not None and now >= floor:
            report.add(venv_dir.name, Report.OK, f"made again on OpenFist's own Python {now[0]}.{now[1]} (it was on {said})")
            return base_python
        tail = ((done.stdout or "") + (done.stderr or "")).strip()[-200:]
        report.add(venv_dir.name, Report.WARN, f"on {said}, below its code's {want}, and not made again ({tail}); "
                   "`python scripts/pyruntime.py run scripts/pyvenvs.py status` says why")
        return ""
    if not at_floor(base_python, venv_dir, report, floor):
        return ""
    aside = root / "kept" / ("%s-%s-%s" % (venv_dir.name.lstrip("."), "%d.%d" % have if have else "unknown",
                                           time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
    try:
        if pr is not None and hasattr(pr, "writable"):
            pr.writable(root)
        aside.parent.mkdir(parents=True, exist_ok=True)
        os.replace(str(venv_dir), str(aside))
    except (OSError, RuntimeError) as exc:
        report.add(venv_dir.name, Report.WARN, f"on {said}, below its code's {want}, and could not be set aside "
                   f"({type(exc).__name__}: a program may run from it)")
        return ""
    say(f"{venv_dir.name} was on {said}, below its code's {want}: set aside into {aside} and made again")
    return base_python


# ----------------------------------------------------------------------------- downloads

def download_resumable(url: str, dest: Path, min_bytes: int, report: Report,
                       label: str, attempts: int = 6) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size >= min_bytes:
        report.add(label, Report.OK, f"already present ({dest.stat().st_size / 1e9:.2f} GB)")
        return True
    partial = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, attempts + 1):
        have = partial.stat().st_size if partial.is_file() else 0
        request = urllib.request.Request(url, headers={"User-Agent": "openfist-installer"})
        if have:
            request.add_header("Range", f"bytes={have}-")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # nosec B310
                mode = "ab" if have and response.getcode() == 206 else "wb"
                if mode == "wb":
                    have = 0
                with open(partial, mode) as handle:
                    while True:
                        chunk = response.read(1 << 20)
                        if not chunk:
                            break
                        handle.write(chunk)
                        have += len(chunk)
                        if have % (256 << 20) < (1 << 20):
                            note(f"{label}: {have / 1e9:.2f} GB")
        except Exception as exc:  # pylint: disable=broad-except
            note(f"{label}: transfer interrupted ({exc}); resuming (attempt {attempt}/{attempts})")
            time.sleep(min(30, 3 * attempt))
            continue
        size = partial.stat().st_size if partial.is_file() else 0
        if size >= min_bytes:
            partial.replace(dest)
            report.add(label, Report.OK, f"downloaded ({size / 1e9:.2f} GB)")
            return True
        note(f"{label}: got {size / 1e9:.2f} GB, expected at least {min_bytes / 1e9:.2f} GB; resuming")
    report.add(label, Report.FAIL, "download did not complete; re-run the installer to resume")
    return False


# ----------------------------------------------------------------------------- docker

def compose_command() -> Optional[List[str]]:
    docker = shutil.which("docker")
    if docker:
        probe = quiet_run([docker, "compose", "version"], capture_output=True,
                               text=True, timeout=60)
        if probe.returncode == 0:
            return [docker, "compose"]
    legacy = shutil.which("docker-compose")
    return [legacy] if legacy else None


def docker_start_hint() -> str:
    """How THIS operating system starts its Docker daemon.

    11bd: the failure message used to say "Start Docker Desktop" on every platform. On Linux
    there is no Docker Desktop -- it is Docker Engine under systemd -- so the one instruction
    the installer gave a Linux user was an instruction they could not follow.
    """
    if IS_WINDOWS:
        return "start Docker Desktop or Rancher Desktop"
    if IS_MAC:
        return "start Docker Desktop (`open -a Docker`)"
    return "start it with `sudo systemctl start docker`"


def docker_daemon_ready(timeout: int = 180) -> bool:
    """Is the Docker daemon answering? Waits for one that is starting, out loud.

    11bd, found by running this installer on a machine that had never seen OpenFist
    (2026-09-13): the old loop probed every 5 s for three minutes and printed NOTHING the whole
    time. On a box with a docker CLI and no daemon -- which is most freshly-provisioned Linux --
    the one-command install sat mute for three minutes and then failed. Nobody waits that out;
    they conclude it hung and kill it. The very first impression the project makes was a hang.

    The wait itself is right: Docker Desktop genuinely takes ~60 s to come up, and failing on the
    first probe would break the install-then-start-Docker order people actually use. What was
    wrong is that the wait was invisible. So: probe once, and if that fails, say what is being
    waited for and how to fix it BEFORE spending the time, then tick while waiting.
    """
    docker = shutil.which("docker")
    if not docker:
        return False

    def probe() -> bool:
        return quiet_run([docker, "info"], capture_output=True, timeout=60).returncode == 0

    if probe():
        return True

    say(f"the docker daemon is not answering yet -- waiting up to {timeout}s in case it is "
        f"still starting")
    note(f"if it is not running, {docker_start_hint()}; this installer will pick up from here")
    deadline = time.time() + timeout
    waited = 0
    while time.time() < deadline:
        time.sleep(5)
        waited += 5
        if probe():
            say(f"the docker daemon came up after {waited}s")
            return True
        if waited % 30 == 0:
            note(f"still waiting for the docker daemon ({waited}s of {timeout}s)")
    return False


def docker_gpu_runtime() -> str:
    """Which GPU path Docker can actually offer: "nvidia", "wsl2" or "".

    This is not cosmetic. Without a device reservation the llm container has no
    GPU at all and Ollama silently falls back to CPU -- the agent's hot path,
    every planning and verification call, running on the processor while a 24 GB
    card sits idle. `start-stack.ps1` has probed for this for a long time; the
    installer did not, so installing the "supported" way was slower than the old
    script it replaced.
    """
    docker = shutil.which("docker")
    if not docker or not has_nvidia():
        return ""
    try:
        info = quiet_run([docker, "info"], capture_output=True, text=True, timeout=60)
    except Exception:  # pylint: disable=broad-except
        return ""
    text = (info.stdout or "") + (info.stderr or "")
    if "nvidia" in text.lower():
        return "nvidia"
    # Docker Desktop / Rancher Desktop on WSL2 exposes the driver by bind mount
    # rather than by registering a runtime.
    if IS_WINDOWS or Path("/usr/lib/wsl/drivers").exists():
        return "wsl2"
    return ""


def compose_files(gpu_mode: str, env: Optional[Dict[str, str]] = None) -> List[str]:
    """Base compose plus the ONE override that matches how this host exposes the GPU.

    The two overrides are mutually exclusive, and merging both is a failure:

      * docker-compose.gpu.yml asks for `deploy.resources.reservations.devices:
        driver: nvidia`, which needs the nvidia container runtime registered.
      * docker-compose.wsl2-gpu.yml maps /dev/dxg and bind-mounts the WSL driver
        instead, which is how Docker Desktop and Rancher Desktop expose the card.

    Measured on the 3090 box (2026-09-05): `docker info` lists only
    io.containerd.runc.v2 -- no nvidia runtime -- while /dev/dxg exists on the
    host VM and /usr/lib/wsl/lib carries libcuda. Merging the nvidia reservation
    there fails with "could not select device driver", so the WSL2 path must be
    used ALONE.
    """
    files = ["-f", "docker-compose.yml"]
    if tls_front_mode(env or {}) == "container":
        files += ["--profile", "tls-container"]     # the openfist-tls service only exists in container mode
    if gpu_mode == "wsl2" and (REPO / "docker-compose.wsl2-gpu.yml").is_file():
        files += ["-f", "docker-compose.wsl2-gpu.yml"]
    elif gpu_mode == "nvidia" and (REPO / "docker-compose.gpu.yml").is_file():
        files += ["-f", "docker-compose.gpu.yml"]
    # docker-compose.public-tls.yml (ports 80/443 for the HTTP challenge) is only for a name that
    # must be reachable from the internet. It is merged only when asked for by name AND the login
    # is on -- an exposed desktop controller without a login is not a configuration. The default
    # public route (REQUIREMENTS.md 11k) is the DNS challenge, which opens no port at all.
    public = (env or {}).get("OPENFIST_TLS_PUBLIC_PORTS", "").strip().lower() in {"1", "true", "yes", "on"}
    auth_on = str((env or {}).get("OPENFIST_AUTH_ENABLED", "")).strip().lower() in {"1", "true", "yes", "on"}
    if public and auth_on and (REPO / "docker-compose.public-tls.yml").is_file():
        files += ["-f", "docker-compose.public-tls.yml"]
    return files


def install_stack(env: Dict[str, str], report: Report, rebuild: bool) -> bool:
    compose = compose_command()
    if compose is None:
        report.add("docker", Report.FAIL,
                   "Docker is not installed. Install Docker Desktop (Windows/macOS) or Docker "
                   "Engine (Linux), then re-run this installer -- it will pick up from here.")
        return False
    if not docker_daemon_ready():
        report.add("docker", Report.FAIL,
                   "Docker is installed but its daemon is not running -- "
                   f"{docker_start_hint()}, then re-run this installer.")
        return False
    report.add("docker", Report.OK, " ".join(compose))

    gpu_mode = docker_gpu_runtime()
    if gpu_mode:
        report.add("gpu passthrough", Report.OK, f"{gpu_mode} — the llm container gets the card")
    elif has_nvidia():
        report.add("gpu passthrough", Report.WARN,
                   "an NVIDIA GPU is present but Docker cannot pass it through; Ollama will run "
                   "on CPU. On Docker Desktop / Rancher Desktop, enable GPU support in settings.")
    else:
        report.add("gpu passthrough", Report.SKIP, "no NVIDIA GPU on this machine")

    if env.get("OPENFIST_TLS_PUBLIC_PORTS", "").strip() and "docker-compose.public-tls.yml" not in " ".join(compose_files(gpu_mode, env)):
        report.add("public ports", Report.FAIL,
                   "OPENFIST_TLS_PUBLIC_PORTS is set but OPENFIST_AUTH_ENABLED is not true -- opening "
                   "80/443 publishes a desktop controller; turn the login on first")
    say("building and starting the container stack (first run pulls base images)")
    args = [*compose, *compose_files(gpu_mode, env), "up", "-d"]
    if rebuild:
        args.append("--build")
    done = run(args, timeout=5400)
    if done.returncode != 0:
        report.add("stack", Report.FAIL, (done.stderr or done.stdout).strip()[-400:])
        return False

    port = env.get("OPENFIST_PORT", "8080")
    if wait_http(f"http://127.0.0.1:{port}/health", 420):
        report.add("openfist service", Report.OK, f"healthy on :{port}")
    else:
        report.add("openfist service", Report.FAIL,
                   f"did not answer /health on :{port} within 7 minutes -- "
                   f"`{' '.join(compose)} logs openfist`")
        return False
    return True


def report_llm_placement(report: Report) -> None:
    """Say out loud whether the model is on the GPU or the CPU.

    This is the check that would have caught the 2026-09-05 regression on its own.
    The stack came up healthy, every health check passed, and the agent's hot path
    was running at 19 tok/s on the CPU instead of 288 tok/s on an idle RTX 3090 --
    a 15x loss that nothing reported, because "healthy" and "fast" are not the same
    claim. An installer that verifies must verify this too.
    """
    docker = shutil.which("docker")
    if not docker:
        return
    done = run([docker, "exec", "llm", "ollama", "ps"], timeout=90)
    text = (done.stdout or "")
    if done.returncode != 0 or "PROCESSOR" not in text:
        # No model resident yet is normal right after a start; the log still knows.
        logs = run([docker, "logs", "--tail", "400", "llm"], timeout=90)
        blob = (logs.stdout or "") + (logs.stderr or "")
        if "library=CUDA" in blob or "library=ROCm" in blob or "library=Metal" in blob:
            report.add("llm placement", Report.OK, "accelerator detected by the model server")
        elif "library=cpu" in blob:
            report.add("llm placement", Report.WARN,
                       "the model server sees only the CPU. If this machine has a GPU, the "
                       "container is not getting it -- re-run the installer.")
        return

    if "% GPU" in text:
        line = next((l for l in text.splitlines() if "% GPU" in l), "").strip()
        report.add("llm placement", Report.OK, line or "on GPU")
    elif "% CPU" in text:
        line = next((l for l in text.splitlines() if "% CPU" in l), "").strip()
        report.add("llm placement", Report.WARN,
                   f"running on the CPU: {line}. Expect roughly 15x slower agent steps.")


def pull_model(env: Dict[str, str], report: Report) -> None:
    model = env.get("OLLAMA_MODEL", "gemma4")
    docker = shutil.which("docker")
    if not docker:
        report.add(f"model {model}", Report.SKIP, "docker unavailable")
        return
    listing = run([docker, "exec", "llm", "ollama", "list"], timeout=120)
    if listing.returncode == 0 and model.split(":")[0] in (listing.stdout or ""):
        report.add(f"model {model}", Report.OK, "already pulled")
        return
    say(f"pulling {model} into the llm container (several GB, once)")
    done = run([docker, "exec", "llm", "ollama", "pull", model], timeout=5400)
    if done.returncode == 0:
        report.add(f"model {model}", Report.OK, "pulled")
    else:
        report.add(f"model {model}", Report.WARN,
                   f"pull failed: {(done.stderr or done.stdout).strip()[-200:]}")



# ----------------------------------------------------------------------------- native supervision (§11q)

NATIVE_TASK_PATH = "\\OpenFist\\"
NATIVE_TASK_NAMES = ("OpenFist Host Control", "OpenFist Image Backend", "OpenFist Music Backend", "OpenFist TLS Front")


def native_task_script_paths() -> Dict[str, str]:
    """name -> the script path each registered OpenFist task actually runs. Empty when none."""
    if not IS_WINDOWS:
        return {}
    done = run(["powershell", "-NoProfile", "-Command",
                "Get-ScheduledTask -TaskPath '" + NATIVE_TASK_PATH + "' -ErrorAction SilentlyContinue | "
                "ForEach-Object { $_.TaskName + '|' + ($_.Actions | Select-Object -First 1).Arguments }"],
               timeout=30)
    out: Dict[str, str] = {}
    for line in (done.stdout or "").splitlines():
        if "|" not in line:
            continue
        name, args = line.split("|", 1)
        m = re.search(r'-File\s+"([^"]+)"', args)
        out[name.strip()] = (m.group(1) if m else args).strip()
    return out


def native_tasks_point_here() -> Tuple[bool, str]:
    """True when every registered OpenFist task runs a script under THIS checkout. After a move
    (§11q) the tasks still point at the old directory; that is the case this exists to catch."""
    paths = native_task_script_paths()
    if not paths:
        return False, "no supervised tasks registered"
    root = str(REPO).lower().rstrip("\\")
    stale = [f"{n} -> {p}" for n, p in paths.items() if not p.lower().startswith(root + "\\")]
    if stale:
        return False, "registered against another directory: " + "; ".join(stale)
    return True, f"{len(paths)} tasks registered under {REPO}"


def supervise_native_services(report: Report, start: bool, env: Optional[Dict[str, str]] = None, agent_only: bool = False) -> bool:
    """Register (or re-register from this directory) the Task Scheduler jobs that keep the native
    services alive. Returns True when the services are supervised from here, so the per-service
    installers must not start their own unsupervised copies."""
    if not IS_WINDOWS:
        return False
    here, why = native_tasks_point_here()
    if not windows_is_elevated():
        if here:
            report.add("supervision", Report.OK, why)
            return True
        report.add("supervision", Report.WARN,
                   why + " -- run the installer elevated once so the tasks are registered from here")
        return False
    script = REPO / "scripts" / "install-services.ps1"
    if not script.is_file():
        report.add("supervision", Report.SKIP, "scripts/install-services.ps1 not present")
        return False
    if env is not None and tls_front_mode(env) == "native":
        # The front's task starts right after registration: give it a Caddyfile for this directory
        # (a copied one still names the old directory's CA and log paths), public names included.
        write_native_caddyfile(env)
    say("registering the native services with Task Scheduler" + ("" if here else f" ({why})"))
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    if not start:
        cmd.append("-NoStart")
    if agent_only:
        cmd.append("-AgentOnly")   # 11da: a fleet member runs only the host agent
    done = run(cmd, cwd=REPO, timeout=900)
    here, why = native_tasks_point_here()
    if done.returncode == 0 and here:
        report.add("supervision", Report.OK, why)
        return True
    report.add("supervision", Report.FAIL, (done.stderr or done.stdout or why).strip()[-300:])
    return False

def supervise_mac_agent(report: Report) -> bool:
    """11dr: register the host agent with launchd (scripts/install-services.sh) and wait for it.
    True when launchd owns the job and /health answers."""
    script = REPO / "scripts" / "install-services.sh"
    if not script.is_file():
        report.add("supervision", Report.SKIP, "scripts/install-services.sh not present")
        return False
    say("registering the host control agent with launchd (starts at login, restarts itself)")
    done = run(["bash", str(script)], cwd=REPO, timeout=300)
    if done.returncode == 0:
        report.add("supervision", Report.OK, "launchd job com.openfist.host-control")
        return True
    report.add("supervision", Report.FAIL, (done.stdout or done.stderr or "").strip()[-300:])
    return False


# ----------------------------------------------------------------------------- host agent

def install_host_agent(base_python: str, env: Dict[str, str], report: Report,
                       start: bool, supervised: bool = False, python: Optional[Path] = None) -> None:
    agent_dir = REPO / "host-control-agent"
    if not (agent_dir / "host_control_main.py").is_file():
        report.add("host agent", Report.SKIP, "not present in this checkout")
        return
    if python is None:   # main() prepares it before the tasks start the agent (PU1c); a direct call gets it here
        python = agent_environment(base_python, report)
    if python is None:
        return
    say("installing host control agent dependencies")
    requirements = agent_dir / "requirements.txt"
    packages = _requirements_list(requirements)   # uiautomation carries its Windows marker (PU3 part 1): pip skips it elsewhere
    locked = ""
    if packages:
        done, locked = install_requirements(python, [requirements])
        if done.returncode != 0:
            report.add("host agent deps", Report.FAIL, (done.stderr or done.stdout).strip()[-300:])
            return
    report.add("host agent deps", Report.OK, f"{len(packages)} packages" + (f" ({locked})" if packages else ""))

    browsers = run([str(python), "-m", "playwright", "install", "chromium"], timeout=1800)
    report.add("playwright chromium", Report.OK if browsers.returncode == 0 else Report.WARN,
               "installed" if browsers.returncode == 0
               else (browsers.stderr or browsers.stdout).strip()[-160:])

    if not start:
        report.add("host agent", Report.SKIP, "--no-start")
        return

    port = int(env.get("OPENFIST_HOST_CONTROL_PORT", "8091") or 8091)
    if IS_MAC:
        # 11dr: launchd is the Mac's supervisor -- registered here, after the venv exists, so the job
        # runs on it. It replaces the detached start below: launchd starts the agent now, at every login,
        # and whenever it exits.
        if supervise_mac_agent(report):
            report.add("host agent", Report.OK, f"healthy on :{port} (supervised by launchd, com.openfist.host-control)")
        else:
            report.add("host agent", Report.FAIL, f"launchd did not bring the agent up on :{port} -- "
                       "bash scripts/install-services.sh --status, and .openfist-host-control.log")
        return
    if supervised:
        # The task is the supervisor (scripts/install-services.ps1). Starting a detached copy here
        # would kill the supervised one and leave a child nothing restarts.
        if wait_http(f"http://127.0.0.1:{port}/health", 120):
            report.add("host agent", Report.OK, f"healthy on :{port} (supervised by the 'OpenFist Host Control' task)")
        else:
            report.add("host agent", Report.FAIL, f"the 'OpenFist Host Control' task did not answer on :{port} -- see evaluation/host-control.log")
        return
    if not free_port(port):
        report.add("host agent", Report.FAIL,
                   f"something else is holding :{port} and would not release it")
        return
    log = REPO / "evaluation" / "host-control.log"
    say(f"starting the host control agent on :{port}")
    agent_env = {"OPENFIST_HOST_CONTROL_API_KEY": env.get("OPENFIST_HOST_CONTROL_API_KEY", ""),
                 "OPENFIST_HOST_CONTROL_PORT": str(port),
                 "PYTHONUNBUFFERED": "1"}
    start_detached([str(python), str(agent_dir / "host_control_main.py")], log, agent_dir, agent_env)
    if wait_http(f"http://127.0.0.1:{port}/health", 90):
        report.add("host agent", Report.OK, f"healthy on :{port}")
    else:
        report.add("host agent", Report.FAIL, f"no /health on :{port} -- see {log}")


# ----------------------------------------------------------------------------- native fallback (11bn)

def _requirements_list(path: Path) -> List[str]:
    packages: List[str] = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            entry = line.strip()
            if entry and not entry.startswith("#"):
                packages.append(entry)
    return packages


def install_native_fallback_venvs(base_python: str, report: Report) -> None:
    """Build the venvs that let the service and runner run WITHOUT Docker.

    11bn, 2026-09-17: Rancher Desktop wedged and every container went with it. The four native
    services (host agent, image, music, TLS front) were fine, because they never depended on
    Docker. The service and runner are plain Python too -- nothing in them needs a container
    except the runner's isolation -- so they can have native venvs as well, and start-stack.ps1
    can fall back to them when the daemon will not come up.

    Built HERE, at install time, not at fallback time: a fallback that has to pip-install thirty
    packages while Docker is down is not a fallback, it is a second install. Idempotent like the
    rest of this installer.
    """
    service_dir = REPO / "openfist-service"
    runner_dir = REPO / "openfist-runner"
    if not (service_dir / "openfist_main.py").is_file():
        report.add("native service venv", Report.SKIP, "service not present in this checkout")
        return

    venv = REPO / ".venv-service"
    python = ensure_venv(venv, new_venv_base(venv, base_python, report, floor=NATIVE_FLOOR), report, "native service venv")
    if python is not None:
        packages = _requirements_list(service_dir / "requirements.txt")
        done, locked = install_requirements(python, [service_dir / "requirements.txt"]) if packages else (None, "")
        if done is not None and done.returncode != 0:
            report.add("native service deps", Report.FAIL, (done.stderr or done.stdout).strip()[-300:])
        else:
            report.add("native service deps", Report.OK, f"{len(packages)} packages (.venv-service{'; ' + locked if locked else ''})")

    if (runner_dir / "runner_main.py").is_file():
        venv = REPO / ".venv-runner"
        python = ensure_venv(venv, new_venv_base(venv, base_python, report, floor=NATIVE_FLOOR), report, "native runner venv")
        if python is not None:
            packages = _requirements_list(runner_dir / "requirements.txt")
            done, locked = install_requirements(python, [runner_dir / "requirements.txt"]) if packages else (None, "")
            if done is not None and done.returncode != 0:
                report.add("native runner deps", Report.FAIL, (done.stderr or done.stdout).strip()[-300:])
            else:
                report.add("native runner deps", Report.OK, f"{len(packages)} packages (.venv-runner{'; ' + locked if locked else ''})")

    ollama = native_ollama_path()
    if ollama:
        report.add("native ollama", Report.OK, f"{ollama} -- the LLM survives Docker going down")
    else:
        report.add("native ollama", Report.WARN,
                   "not installed. Without it the native fallback has no model to talk to; "
                   "install Ollama for Windows/macOS (or set OPENFIST_LLM_API_FALLBACKS to a "
                   "reachable local Ollama) to make the LLM redundant too.")


def native_ollama_path() -> str:
    """Where a native Ollama lives, or "" -- it is what the LLM fails over to when the llm
    container is gone with the daemon."""
    found = shutil.which("ollama")
    if found:
        return found
    candidates = []
    if IS_WINDOWS:
        candidates += [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
            Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Ollama" / "ollama.exe",
        ]
    elif IS_MAC:
        candidates += [Path("/usr/local/bin/ollama"), Path("/opt/homebrew/bin/ollama"),
                       Path("/Applications/Ollama.app/Contents/Resources/ollama")]
    else:
        candidates += [Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama")]
    for candidate in candidates:
        if str(candidate) and candidate.is_file():
            return str(candidate)
    return ""


# ----------------------------------------------------------------------------- image backend

def install_image_backend(base_python: str, env: Dict[str, str], info: Dict[str, Any],
                          report: Report, start: bool, supervised: bool = False) -> None:
    image_dir = REPO / "image-backend"
    if not (image_dir / "imaged.py").is_file():
        report.add("image backend", Report.SKIP, "not present in this checkout")
        return
    if info["accelerator"] == "cpu" and not env.get("OPENFIST_IMAGE_ALLOW_CPU"):
        report.add("image backend", Report.SKIP,
                   "no GPU on this machine (no CUDA, no Apple Silicon). Set "
                   "OPENFIST_IMAGE_ALLOW_CPU=1 in .env to install it anyway -- minutes per image.")
        return

    venv = REPO / ".venv-image"
    python = ensure_venv(venv, new_venv_base(venv, base_python, report, minor=IMAGE_MINOR), report, "image venv")
    if python is None:
        return

    probe = run([str(python), "-c", "import torch, diffusers; print(torch.__version__)"], timeout=120)
    if probe.returncode != 0:
        args = torch_install_args(info)
        say(f"installing torch for {info['accelerator']} (several GB, once)")
        done = pip_install(python, args)
        if done.returncode != 0:
            report.add("torch", Report.FAIL, (done.stderr or done.stdout).strip()[-300:])
            return
        say("installing diffusers and friends")
        done = pip_install(python, IMAGE_PACKAGES)
        if done.returncode != 0:
            report.add("image deps", Report.FAIL, (done.stderr or done.stdout).strip()[-300:])
            return

    check = run([str(python), "-c",
                 "import torch;"
                 "cuda=torch.cuda.is_available();"
                 "mps=getattr(getattr(torch,'backends',None),'mps',None) is not None and "
                 "torch.backends.mps.is_available();"
                 "print('cuda' if cuda else ('mps' if mps else 'cpu'));"
                 "print(torch.cuda.get_device_name(0) if cuda else '')"], timeout=180)
    lines = [line.strip() for line in (check.stdout or "").splitlines() if line.strip()]
    device = lines[0] if lines else "unknown"
    device_name = lines[1] if len(lines) > 1 else ""
    if device == "cpu" and info["accelerator"] != "cpu":
        report.add("torch", Report.FAIL,
                   f"torch installed but sees no {info['accelerator']} device -- the CPU-only wheel "
                   f"is the usual cause. Delete .venv-image and re-run the installer.")
        return
    report.add("torch", Report.OK, f"{device}{(' | ' + device_name) if device_name else ''}")

    model_dir = Path(env.get("OPENFIST_IMAGE_MODEL_DIR") or (image_dir / "models"))
    if not download_resumable(MODEL_URL, model_dir / MODEL_FILE, MODEL_MIN_BYTES,
                              report, "image model"):
        return

    if not start:
        report.add("image daemon", Report.SKIP, "--no-start")
        return

    port = int(env.get("OPENFIST_IMAGE_PORT", "7860") or 7860)
    if supervised:
        if wait_http(f"http://127.0.0.1:{port}/health", 240):
            report.add("image daemon", Report.OK, f"healthy on :{port} (supervised by the 'OpenFist Image Backend' task)")
        else:
            report.add("image daemon", Report.WARN, f"the 'OpenFist Image Backend' task is not answering on :{port} yet (model load) -- see evaluation/image-backend.log")
        return
    if not free_port(port):
        report.add("image daemon", Report.FAIL, f"something else is holding :{port}")
        return
    log = REPO / "evaluation" / "image-backend.log"
    say(f"starting the image daemon on :{port}")
    start_detached([str(python), str(image_dir / "imaged.py")], log, image_dir,
                   {"OPENFIST_IMAGE_PORT": str(port),
                    "OPENFIST_IMAGE_MODEL_DIR": str(model_dir),
                    "PYTHONUNBUFFERED": "1"})
    if wait_http(f"http://127.0.0.1:{port}/health", 180):
        report.add("image daemon", Report.OK, f"healthy on :{port}")
    else:
        report.add("image daemon", Report.FAIL, f"no /health on :{port} -- see {log}")


# ----------------------------------------------------------------------------- verify

# ----------------------------------------------------------------------------- https

TLS_CA_PATH = REPO / "tls" / "data" / "caddy" / "pki" / "authorities" / "local" / "root.crt"


def lan_addresses() -> List[str]:
    """Every IPv4 address this machine answers on, LAN first. Extra names in a certificate are
    harmless; a missing one is a browser warning on the address someone actually typed."""
    found: List[str] = []

    def add(addr: str) -> None:
        if addr and not addr.startswith("127.") and not addr.startswith("169.254.") and addr not in found:
            found.append(addr)

    try:  # the address the default route uses -- what the phone will type
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("10.255.255.255", 1))
        add(probe.getsockname()[0])
        probe.close()
    except OSError:
        pass
    try:
        for addr in socket.gethostbyname_ex(socket.gethostname())[2]:
            add(addr)
    except OSError:
        pass
    return found


def primary_lan_address(addresses: Optional[List[str]] = None) -> str:
    """The address a phone on the house network types. The default-route probe picked a VPN /
    virtual adapter (10.42.135.18) over the real LAN (192.168.1.10) on 2026-09-06, so prefer
    the home-router range, then 10/8, then 172.16/12, then whatever is left."""
    addrs = list(addresses if addresses is not None else lan_addresses())
    if not addrs:
        return "localhost"
    def rank(a: str) -> int:
        if a.startswith("192.168."):
            return 0
        if a.startswith("10."):
            return 1
        if re.match(r"172\.(1[6-9]|2\d|3[01])\.", a):
            return 2
        return 3
    return sorted(addrs, key=rank)[0]


def tls_sites(port: int, existing: str = "") -> str:
    """The comma-separated site list Caddy serves: localhost, each LAN address, the hostname,
    plus anything already in .env (kept -- union, never replace)."""
    names = ["localhost", "127.0.0.1", *lan_addresses()]
    host = socket.gethostname().strip().lower()
    if host and host not in names:
        names.append(host)
    sites = [f"https://{n}:{port}" for n in names]
    for item in (existing or "").split(","):
        item = item.strip()
        if item and item not in sites:
            sites.append(item)
    return ", ".join(sites)


def windows_is_elevated() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:  # pylint: disable=broad-except
        return False


def trust_ca_on_this_machine(ca_path: Path, info: Dict[str, Any], report: Report) -> bool:
    """Trust the stack's CA where THIS machine's browsers look. User stores first: they need no
    elevation, which is what "no manual steps" requires. Reported honestly when it cannot."""
    if not ca_path.is_file():
        report.add("https trust", Report.WARN, f"CA certificate not found at {ca_path}")
        return False
    try:
        if info["os"] == "windows":
            # Windows always shows a consent dialog for the CURRENT-USER Root store -- there is
            # no silent path by design, and 2026-09-06 that dialog hung the installer for 60 s
            # behind a hidden window. The MACHINE store has no dialog but needs elevation. So:
            # elevated -> machine store, silent; otherwise the user store, with the dialog
            # named and time to answer it.
            if windows_is_elevated():
                done = run(["certutil", "-addstore", "-f", "Root", str(ca_path)], timeout=60)
                where = "machine Root store (elevated, no prompt)"
            else:
                say("Windows will ask once whether to install the OpenFist certificate -- answer Yes")
                done = run(["certutil", "-user", "-addstore", "-f", "Root", str(ca_path)], timeout=300)
                where = "current-user Root store (you approved the Windows prompt)"
            ok = done.returncode == 0
            detail = where if ok else (done.stdout or done.stderr).strip()[-200:]
        elif info["os"] == "macos":
            keychain = Path.home() / "Library" / "Keychains" / "login.keychain-db"
            done = run(["security", "add-trusted-cert", "-r", "trustRoot", "-k", str(keychain), str(ca_path)], timeout=120)
            ok = done.returncode == 0
            detail = "login keychain" if ok else (done.stderr or done.stdout).strip()[-200:]
        else:
            target = Path("/usr/local/share/ca-certificates/openfist-root-ca.crt")
            try:
                shutil.copyfile(ca_path, target)
                done = run(["update-ca-certificates"], timeout=120)
                ok = done.returncode == 0
                detail = str(target) if ok else (done.stderr or done.stdout).strip()[-200:]
            except PermissionError:
                ok, detail = False, (f"needs root: sudo cp {ca_path} {target} && sudo update-ca-certificates")
    except FileNotFoundError as exc:
        ok, detail = False, f"trust tool missing: {exc}"
    except subprocess.TimeoutExpired:
        ok, detail = False, "the trust prompt was not answered; re-run the installer (elevated on Windows to skip the prompt)"
    report.add("https trust", Report.OK if ok else Report.WARN, detail)
    return ok


def allow_inbound_port_windows(port: int, name: str, report: Report) -> None:
    """Windows Firewall blocks a new listener from the LAN until a rule exists. Best effort:
    needs elevation, and the phone cannot reach https without it."""
    try:
        done = run(["netsh", "advfirewall", "firewall", "add", "rule", f"name={name}", "dir=in",
                    "action=allow", "protocol=TCP", f"localport={port}"], timeout=60)
    except FileNotFoundError:
        return
    if done.returncode == 0:
        report.add("firewall", Report.OK, f"inbound TCP {port} allowed ({name})")
    else:
        report.add("firewall", Report.WARN,
                   f"could not add an inbound rule for {port} (run the installer elevated once); "
                   f"until then only this machine can reach https")


# ----------------------------------------------------------------------------- public certificate

PUBLIC_CADDY_PATH = REPO / "tls" / "conf.d" / "public.caddy"


# No built-in service: an install that opts in names the service it trusts (REQUIREMENTS 11l, 11eu). A personal
# default here would point every stranger's install at one person's domain.
DEFAULT_NAMES_SERVICE = ""


NAMES_SERVICE_UNNAMED = ("opting in to a trusted https name needs the address of a name service you trust: "
                         "`install --trusted-name https://names.example.com` (nothing was sent anywhere)")


def trusted_name_choice(arg: str, env: Dict[str, str]) -> str:
    """The service `--trusted-name [URL]` opts in to: the URL given, else the one already in .env, else the
    built-in default (none). Empty = nothing named, so nothing is turned on."""
    named = (arg or "").strip().rstrip("/")
    if named:
        return named
    current = env.get("OPENFIST_NAMES_SERVICE", "").strip().rstrip("/")
    if current.lower().startswith(("https://", "http://")):
        return current
    return DEFAULT_NAMES_SERVICE


def names_service_url(env: Dict[str, str]) -> str:
    """The OpenFist name service (REQUIREMENTS.md 11l) -- OPT-IN, off by default. This is an
    offline, privacy-guarding system; nothing leaves an install unless the person asks for a
    trusted https name (`install --trusted-name`, or OPENFIST_NAMES_SERVICE in Settings)."""
    value = env.get("OPENFIST_NAMES_SERVICE", "").strip()
    if not value or value.lower() in {"off", "none", "false", "0"}:
        return ""
    if value.lower() in {"on", "true", "yes", "1", "default"}:
        return DEFAULT_NAMES_SERVICE
    return value.rstrip("/")


def tls_front_mode(env: Dict[str, str]) -> str:
    """'native' (Caddy as a supervised Windows process, sees real client addresses) or
    'container' (the openfist-tls service). Docker Desktop / Rancher masquerade every client, so
    on Windows and macOS the native front is the default (REQUIREMENTS.md 11n); Linux Docker
    preserves addresses and keeps the container."""
    value = env.get("OPENFIST_TLS_FRONT", "").strip().lower()
    if value in {"native", "container"}:
        return value
    return "native" if (IS_WINDOWS or IS_MAC) else "container"


def tls_upstream(env: Dict[str, str]) -> str:
    port = env.get("OPENFIST_PORT", "8080").strip() or "8080"
    return f"127.0.0.1:{port}" if tls_front_mode(env) == "native" else "openfist:8080"


def public_tls_configs(env: Dict[str, str]) -> List[Dict[str, str]]:
    """Every public certificate this install should hold: the user's own name (when set) AND
    the OpenFist name-service name (when opted in and registered). Own name first."""
    port = env.get("OPENFIST_TLS_PORT", "8443").strip() or "8443"
    upstream = tls_upstream(env)
    out: List[Dict[str, str]] = []
    domain = env.get("OPENFIST_TLS_DOMAIN", "").strip().lower().rstrip(".")
    if domain and not domain.endswith(".invalid") and not domain.endswith(".example.com"):
        provider = (env.get("OPENFIST_TLS_DNS_PROVIDER", "") or "porkbun").strip().lower()
        out.append({
            "domain": domain,
            "provider": provider,
            "api_key": env.get("OPENFIST_TLS_DNS_API_KEY", "").strip(),
            "api_secret": env.get("OPENFIST_TLS_DNS_API_SECRET", "").strip(),
            "email": env.get("OPENFIST_TLS_ACME_EMAIL", "").strip(),
            "port": port,
            "upstream": upstream,
            # A house name for the internet: CNAME to the dynamic-DNS name instead of an A
            # record to the LAN address (REQUIREMENTS.md 11n).
            "target": env.get("OPENFIST_TLS_DOMAIN_TARGET", "").strip().lower().rstrip("."),
            # Probed once by the installer and remembered in .env, so rendering the front's
            # configuration never needs the network (11u).
            "resolvers": env.get("OPENFIST_TLS_DNS_RESOLVERS", "").strip(),
        })
    names_id = env.get("OPENFIST_NAMES_ID", "").strip().lower()
    names_key = env.get("OPENFIST_NAMES_KEY", "").strip()
    names_domain = env.get("OPENFIST_NAMES_DOMAIN", "").strip().lower()
    service = names_service_url(env)
    if names_id and names_key and names_domain and service:
        out.append({
            "domain": names_domain,
            "provider": "acmedns",
            "api_key": names_key,
            "api_secret": "",
            "acmedns_user": names_id,
            "acmedns_server": service,
            "email": env.get("OPENFIST_TLS_ACME_EMAIL", "").strip(),
            "port": port,
            "upstream": upstream,
            "target": "",
            "resolvers": env.get("OPENFIST_TLS_DNS_RESOLVERS", "").strip(),
        })
    return out


def public_config_credentials_missing(cfg: Dict[str, str]) -> List[str]:
    """The .env keys a public name still needs before its site block can exist at all: a block
    with an empty credential placeholder would stop the whole front from starting."""
    keys = ("api_key",) + (("api_secret",) if cfg["provider"] == "porkbun" else ())
    return ["OPENFIST_TLS_DNS_" + k.upper() for k in keys if not cfg.get(k)]


def remember_env_value(env: Dict[str, str], key: str, value: str) -> None:
    """Write one installer-discovered value to .env (and the live dict), keeping everything else."""
    env[key] = value
    env_path = REPO / ".env"
    if not env_path.is_file():
        return
    text = env_path.read_text(encoding="utf-8")
    merged = merge_env(text, "", {key: value})
    if merged != text:
        env_path.write_text(merged, encoding="utf-8")


def public_tls_config(env: Dict[str, str]) -> Optional[Dict[str, str]]:
    configs = public_tls_configs(env)
    return configs[0] if configs else None


def register_with_names_service(env: Dict[str, str], report: Report) -> Dict[str, str]:
    """A name for this install from the OpenFist name service, once. Skipped when the user has
    their own domain, has turned the service off, or is already registered. Failure is a WARN --
    the local CA still works -- never a stop."""
    own_domain = env.get("OPENFIST_TLS_DOMAIN", "").strip()
    if own_domain and not own_domain.endswith((".invalid", ".example.com")):
        return {}
    if env.get("OPENFIST_NAMES_ID", "").strip() and env.get("OPENFIST_NAMES_KEY", "").strip() and env.get("OPENFIST_NAMES_DOMAIN", "").strip():
        return {}
    service = names_service_url(env)
    if not service:
        asked = env.get("OPENFIST_NAMES_SERVICE", "").strip().lower() in {"on", "true", "yes", "1", "default"}
        report.add("https name", Report.WARN if asked else Report.SKIP,
                   NAMES_SERVICE_UNNAMED if asked else
                   "optional; not requested. `install --trusted-name https://<service>` gives this install a trusted "
                   "https name (sends a random id and its private LAN address to the name service you name)")
        return {}
    say(f"outbound: {service}/register, asking for a name for this install")
    try:
        code, data = _json_post(f"{service}/register", {})
    except (urllib.error.URLError, OSError) as exc:
        report.add("https name", Report.WARN, f"name service unreachable ({exc}); using the local CA")
        return {}
    if code != 201 or not data.get("username") or not data.get("password") or not data.get("name"):
        report.add("https name", Report.WARN, f"name service refused ({code}): {data.get('error') or data}; using the local CA")
        return {}
    report.add("https name", Report.OK, f"this install is {data['name']}")
    return {
        "OPENFIST_NAMES_ID": str(data["username"]),
        "OPENFIST_NAMES_KEY": str(data["password"]),
        "OPENFIST_NAMES_DOMAIN": str(data["name"]).lower(),
    }


def host_dns_servers() -> List[str]:
    """Every resolver this host is configured with, in order."""
    found: List[str] = []
    try:
        if IS_WINDOWS:
            done = run(["powershell", "-NoProfile", "-Command",
                        "(Get-DnsClientServerAddress -AddressFamily IPv4 | ForEach-Object { $_.ServerAddresses }) -join ' '"],
                       timeout=30)
            found = [x for x in (done.stdout or "").split() if re.match(r"^\d+\.\d+\.\d+\.\d+$", x)]
        elif IS_MAC:
            done = run(["scutil", "--dns"], timeout=30)
            found = re.findall(r"nameserver\[\d+\]\s*:\s*(\d+\.\d+\.\d+\.\d+)", done.stdout or "")
        else:
            text = Path("/etc/resolv.conf").read_text(encoding="utf-8", errors="replace")
            found = re.findall(r"^nameserver\s+(\d+\.\d+\.\d+\.\d+)", text, re.MULTILINE)
    except Exception:  # pylint: disable=broad-except
        pass
    ordered: List[str] = []
    for addr in found + ["1.1.1.1", "8.8.8.8"]:
        if addr not in ordered and not addr.startswith("127."):
            ordered.append(addr)
    return ordered


def resolver_answers_soa(server: str, name: str, timeout: float = 2.5) -> bool:
    """One raw DNS SOA query over UDP: does this resolver return authority data? The ACME
    solver locates the zone with an SOA walk, and Rancher's DNS shim answers A records but
    NOTHING for SOA (2026-09-06: 'could not find the start of authority')."""
    import struct
    txn = secrets.randbits(16)
    header = struct.pack(">HHHHHH", txn, 0x0100, 1, 0, 0, 0)
    question = b"".join(bytes([len(part)]) + part.encode("ascii") for part in name.strip(".").split(".")) + b"\x00"
    packet = header + question + struct.pack(">HH", 6, 1)   # QTYPE SOA, QCLASS IN
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(packet, (server, 53))
        data, _ = sock.recvfrom(1024)
    except OSError:
        return False
    finally:
        sock.close()
    if len(data) < 12:
        return False
    rid, flags, _qd, an, ns, _ar = struct.unpack(">HHHHHH", data[:12])
    return rid == txn and (flags & 0x000F) == 0 and (an + ns) > 0


def working_dns_resolvers(zone: str) -> List[str]:
    return [srv for srv in host_dns_servers() if resolver_answers_soa(srv, zone)]


def render_public_caddy(cfg: Dict[str, str]) -> str:
    """The site block for one public name. Credentials come from the front's environment (.env:
    env_file for the container, start-tls-front.ps1 for the native task), never written here."""
    if cfg["provider"] == "acmedns":
        dns = ("dns acmedns {\n"
               "\t\t\tusername {$OPENFIST_NAMES_ID}\n"
               "\t\t\tpassword {$OPENFIST_NAMES_KEY}\n"
               "\t\t\tsubdomain {$OPENFIST_NAMES_ID}\n"
               f"\t\t\tserver_url {cfg['acmedns_server']}\n"
               "\t\t}")
    elif cfg["provider"] == "cloudflare":
        dns = "dns cloudflare {$OPENFIST_TLS_DNS_API_KEY}"
    elif cfg["provider"] == "porkbun":
        dns = "dns porkbun {\n\t\t\tapi_key {$OPENFIST_TLS_DNS_API_KEY}\n\t\t\tapi_secret_key {$OPENFIST_TLS_DNS_API_SECRET}\n\t\t}"
    else:
        raise ValueError(f"unsupported DNS provider {cfg['provider']!r} (porkbun, cloudflare or acmedns)")
    email = f"\t\temail {cfg['email']}\n" if cfg["email"] else ""
    # Resolvers that answer SOA, for the solver's zone lookup. Docker's/Rancher's shim does not.
    resolvers = (f"\t\t# Resolvers that answer SOA queries from this host (probed by the installer).\n"
                 f"\t\tresolvers {cfg['resolvers']}\n") if cfg.get("resolvers") else ""
    return (
        "# Written by scripts/install.py from OPENFIST_TLS_* in .env. A publicly trusted certificate\n"
        "# for this name, obtained through the DNS challenge: no port is opened.\n"
        f"https://{cfg['domain']}:{cfg['port']} {{\n"
        "\ttls {\n"
        f"{email}"
        f"\t\t{dns}\n"
        "\t\t# No local propagation wait: this machine's resolver may be a VPN's that never sees the\n"
        "\t\t# record (2026-09-06). Let's Encrypt checks with its own resolvers.\n"
        "\t\tpropagation_timeout -1\n"
        "\t\t# ...but give the authoritative edge a moment before validation is requested: with\n"
        "\t\t# no delay Let's Encrypt saw the previous attempt's value (2026-09-06).\n"
        "\t\tpropagation_delay 30s\n"
        f"{resolvers}"
        "\t}\n"
        f"\treverse_proxy {cfg.get('upstream') or 'openfist:8080'}\n"
        "}\n"
    )


def _split_domain(domain: str) -> Tuple[str, str]:
    """openfist.example.com -> (openfist, example.com). Two-label names have no host."""
    parts = domain.split(".")
    if len(parts) <= 2:
        return "", domain
    return ".".join(parts[:-2]), ".".join(parts[-2:])


def _json_post(url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None,
               method: str = "POST", timeout: float = 20.0) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    # Cloudflare's Browser Integrity Check answers Python's default User-Agent with error 1010
    # (seen 2026-09-06 on the first --trusted-name run). Say who we are.
    request = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "OpenFist-installer/1.0 (+https://github.com/openfist-ai/openfist)",
                                              **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(body) if body.strip() else {})
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"error": body[:300]}


def ensure_dns_record(cfg: Dict[str, str], address: str, report: Report) -> bool:
    """Make <domain> resolve to this machine's LAN address at the registrar. Idempotent: an
    existing record with the right value is left alone; a wrong one is corrected."""
    host, root = _split_domain(cfg["domain"])
    rtype, content = ("CNAME", cfg["target"]) if cfg.get("target") else ("A", address)
    say(f"outbound: {cfg['provider']} API, to point {cfg['domain']} at {content}")
    try:
        if cfg["provider"] == "acmedns":
            headers = {"X-Api-User": cfg["acmedns_user"], "X-Api-Key": cfg["api_key"]}
            code, data = _json_post(f"{cfg['acmedns_server']}/address", {"ip": address}, headers)
            ok = code == 200 and data.get("ip") == address
            report.add("dns record", Report.OK if ok else Report.FAIL,
                       f"{cfg['domain']} -> {address} ({data.get('result', 'set')})" if ok
                       else f"name service refused ({code}): {data.get('error') or data}")
            return ok
        if cfg["provider"] == "porkbun":
            auth = {"apikey": cfg["api_key"], "secretapikey": cfg["api_secret"]}
            code, data = _json_post(f"https://api.porkbun.com/api/json/v3/dns/retrieveByNameType/{root}/{rtype}/{host}", auth)
            if code != 200 or data.get("status") != "SUCCESS":
                report.add("dns record", Report.FAIL, f"porkbun refused ({code}): {data.get('message') or data}")
                return False
            existing = data.get("records") or []
            if any(str(r.get("content")) == content for r in existing):
                report.add("dns record", Report.OK, f"{cfg['domain']} -> {content} (already set)")
                return True
            if existing:
                code, data = _json_post(f"https://api.porkbun.com/api/json/v3/dns/editByNameType/{root}/{rtype}/{host}",
                                        {**auth, "content": content, "ttl": "300"})
            else:
                code, data = _json_post(f"https://api.porkbun.com/api/json/v3/dns/create/{root}",
                                        {**auth, "name": host, "type": rtype, "content": content, "ttl": "300"})
            ok = code == 200 and data.get("status") == "SUCCESS"
            report.add("dns record", Report.OK if ok else Report.FAIL,
                       f"{cfg['domain']} -> {content}" if ok else f"porkbun refused ({code}): {data.get('message') or data}")
            return ok
        if cfg["provider"] == "cloudflare":
            headers = {"Authorization": f"Bearer {cfg['api_key']}"}
            code, data = _json_post(f"https://api.cloudflare.com/client/v4/zones?name={root}", None, headers, method="GET")
            zones = (data.get("result") or []) if code == 200 else []
            if not zones:
                report.add("dns record", Report.FAIL, f"cloudflare: no zone {root} for this token ({code})")
                return False
            zone_id = zones[0]["id"]
            code, data = _json_post(f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records?type={rtype}&name={cfg['domain']}",
                                    None, headers, method="GET")
            existing = (data.get("result") or []) if code == 200 else []
            body = {"type": rtype, "name": cfg["domain"], "content": content, "ttl": 300, "proxied": False}
            if any(r.get("content") == content for r in existing):
                report.add("dns record", Report.OK, f"{cfg['domain']} -> {content} (already set)")
                return True
            if existing:
                code, data = _json_post(f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records/{existing[0]['id']}",
                                        body, headers, method="PUT")
            else:
                code, data = _json_post(f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records", body, headers)
            ok = code in (200, 201) and data.get("success") is True
            report.add("dns record", Report.OK if ok else Report.FAIL,
                       f"{cfg['domain']} -> {content}" if ok else f"cloudflare refused ({code}): {data.get('errors') or data}")
            return ok
        report.add("dns record", Report.FAIL, f"unsupported DNS provider {cfg['provider']!r}")
        return False
    except (urllib.error.URLError, OSError) as exc:
        report.add("dns record", Report.FAIL, f"could not reach the {cfg['provider']} API: {exc}")
        return False


def public_block_path(env: Dict[str, str]) -> Path:
    """Where the active front's public site blocks live: inside the native front's own Caddyfile,
    or the file the container front imports."""
    return (NATIVE_DIR / "Caddyfile") if tls_front_mode(env) == "native" else PUBLIC_CADDY_PATH


def configure_public_tls(env: Dict[str, str], report: Report) -> Optional[Dict[str, str]]:
    """Before the front starts: the DNS record for every public name, the resolvers that can see
    its zone, and -- for the container front only -- the imported site block.

    The NATIVE front's public blocks are rendered into its Caddyfile from .env alone
    (render_native_caddyfile, 11u): this function writes no side file for it, so nothing here can
    take a name away. On 2026-09-06 a public.caddy in native/conf.d vanished and the house name
    was silently gone from the internet at the front's next restart, hours later. A DNS-API
    failure is reported; it never removes a block that already serves.

    Returns the first active config (None when there is none)."""
    native = tls_front_mode(env) == "native"
    legacy = NATIVE_DIR / "conf.d" / "public.caddy"
    if legacy.is_file():                # imported by pre-11u fronts; now it would duplicate the site
        legacy.unlink()
    path = PUBLIC_CADDY_PATH
    active: List[Dict[str, str]] = []
    for cfg in public_tls_configs(env):
        missing = public_config_credentials_missing(cfg)
        if missing:
            report.add("public https", Report.FAIL,
                       f"{cfg['domain']}: the {cfg['provider']} credentials are missing "
                       f"({', '.join(missing)}); skipped")
            continue
        record_ok = ensure_dns_record(cfg, primary_lan_address(), report)
        _host, root = _split_domain(cfg["domain"])
        good = working_dns_resolvers(root)
        if good:
            cfg["resolvers"] = " ".join(good[:3])
            report.add("dns resolvers", Report.OK, f"answer SOA for {root}: {cfg['resolvers']}")
            if env.get("OPENFIST_TLS_DNS_RESOLVERS", "") != cfg["resolvers"]:
                remember_env_value(env, "OPENFIST_TLS_DNS_RESOLVERS", cfg["resolvers"])
        elif cfg.get("resolvers"):
            report.add("dns resolvers", Report.WARN,
                       f"none of this host's resolvers answer SOA for {root} right now; keeping the "
                       f"remembered ones ({cfg['resolvers']})")
        else:
            report.add("dns resolvers", Report.WARN,
                       f"none of this host's resolvers answer SOA for {root}; certificate issuance may "
                       f"fail with 'could not find the start of authority'")
        via = "the OpenFist name service" if cfg["provider"] == "acmedns" else f"{cfg['provider']} DNS challenge"
        if record_ok:
            report.add("public https", Report.OK, f"{cfg['domain']}:{cfg['port']} via {via}")
        else:
            report.add("public https", Report.WARN,
                       f"{cfg['domain']}:{cfg['port']} via {via} -- the DNS record could not be confirmed "
                       f"this run; the site block stays as it is")
        active.append(cfg)
    if native:
        if path.is_file():              # the container front's file is not the active front's
            path.unlink()
        if not active:
            report.add("public https", Report.SKIP, "no public name -- using the local CA (see /trust)")
            return None
        return active[0]
    if not active:
        if path.is_file():
            path.unlink()
        report.add("public https", Report.SKIP, "no public name -- using the local CA (see /trust)")
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(render_public_caddy(cfg) + "\n" for cfg in active)
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        active[0]["block_changed"] = "1"
    return active[0]


def restart_tls_front(report: Report, env: Optional[Dict[str, str]] = None) -> None:
    """Caddy reads conf.d at start and its admin API is off, so a changed site block needs a
    restart of the front -- `up -d` alone leaves the running container as it was (2026-09-06)."""
    if env is not None and tls_front_mode(env) == "native":
        start_native_front(env, report, restart=True)
        return
    compose = compose_command()
    if compose is None:
        return
    done = run([*compose, *compose_files(docker_gpu_runtime()), "restart", "openfist-tls"], timeout=120)
    report.add("tls front", Report.OK if done.returncode == 0 else Report.WARN,
               "restarted to load the public site block" if done.returncode == 0 else (done.stderr or done.stdout).strip()[-200:])


# ----------------------------------------------------------------------------- native front (11n)

NATIVE_DIR = REPO / "native"


def render_native_public_blocks(env: Dict[str, str]) -> str:
    """Every public name's site block, from .env alone (11u). A name whose credentials are
    missing gets no block rather than one that stops the front from starting."""
    blocks = [render_public_caddy(cfg) for cfg in public_tls_configs(env)
              if not public_config_credentials_missing(cfg)]
    if not blocks:
        return ""
    return ("# The public names (REQUIREMENTS.md 11u): part of this file, rendered from .env, so a\n"
            "# restart or a move cannot lose them. Credentials stay in .env; Caddy reads {$...}.\n"
            + "\n".join(blocks))


def write_native_caddyfile(env: Dict[str, str]) -> bool:
    """native/Caddyfile is a function of .env and nothing else: LAN sites, health listener AND
    the public names. Writes it when the rendering differs; says whether it did. The one file
    an older front imported for its public block is removed (it would duplicate a site now)."""
    NATIVE_DIR.mkdir(parents=True, exist_ok=True)
    (NATIVE_DIR / "conf.d").mkdir(parents=True, exist_ok=True)
    legacy = NATIVE_DIR / "conf.d" / "public.caddy"
    if legacy.is_file():
        legacy.unlink()
    caddyfile = NATIVE_DIR / "Caddyfile"
    text = render_native_caddyfile(env)
    if caddyfile.is_file() and caddyfile.read_text(encoding="utf-8") == text:
        return False
    caddyfile.write_text(text, encoding="utf-8")
    return True


def render_native_caddyfile(env: Dict[str, str]) -> str:
    """The native front's Caddyfile: the same local-CA sites as the container front, the same
    /openfist-root-ca.crt handler, a plain-http health listener for the supervisor, the public
    names' blocks (from .env, 11u), and an import of native/conf.d for anything hand-added.
    Real client addresses reach the service in X-Forwarded-For because nothing rewrites them
    on the way."""
    sites = env.get("OPENFIST_TLS_SITES", "").strip() or f"https://localhost:{env.get('OPENFIST_TLS_PORT', '8443')}"
    default_sni = env.get("OPENFIST_TLS_DEFAULT_SNI", "").strip() or "localhost"
    upstream = tls_upstream(env)
    public = render_native_public_blocks(env)
    return f"""# Written by scripts/install.py -- the NATIVE TLS front (REQUIREMENTS.md 11n). Do not edit;
# re-run the installer. Runs as the "OpenFist TLS Front" scheduled task (scripts/start-tls-front.ps1).
{{
\tadmin off
\tauto_https disable_redirects
\tskip_install_trust
\tdefault_sni {default_sni}
\t# The task runs hidden with no console: the log must be a file or it does not exist.
\tlog {{
\t\toutput file {str(REPO / 'evaluation' / 'tls-front.log').replace(chr(92), '/')} {{
\t\t\troll_size 10mb
\t\t\troll_keep 3
\t\t}}
\t\tlevel INFO
\t}}
}}

# Plain http, loopback only: the supervisor's health probe.
http://127.0.0.1:8442 {{
\trespond /health `{{"service":"openfist-tls-front","ok":true}}` 200
}}

{sites} {{
\ttls internal
\thandle /openfist-root-ca.crt {{
\t\troot * {str(REPO / 'tls' / 'data' / 'caddy' / 'pki' / 'authorities' / 'local').replace(chr(92), '/')}
\t\trewrite * /root.crt
\t\theader Content-Type "application/x-x509-ca-cert"
\t\theader Content-Disposition "attachment; filename=\\"openfist-root-ca.crt\\""
\t\tfile_server
\t}}
\thandle {{
\t\treverse_proxy {upstream}
\t}}
}}

{public}
import {str(NATIVE_DIR / 'conf.d').replace(chr(92), '/')}/*.caddy
"""


CADDY_DOWNLOAD_URL = ("https://caddyserver.com/api/download?os=windows&arch=amd64"
                      "&p=github.com/caddy-dns/cloudflare&p=github.com/caddy-dns/porkbun&p=github.com/caddy-dns/acmedns")


def ensure_native_caddy(report: Report) -> bool:
    """native/caddy.exe with the DNS modules. caddyserver.com builds it on demand -- over a
    minute -- so the installer fetches it here with a long timeout rather than leaving it to
    the start script (2026-09-06: the front's health window expired mid-download)."""
    exe = NATIVE_DIR / "caddy.exe"
    if exe.is_file():
        done = run([str(exe), "list-modules"], timeout=30)
        if "dns.providers.acmedns" in (done.stdout or ""):
            return True
    say("outbound: caddyserver.com, downloading Caddy with the DNS modules (built on demand; a minute or two)")
    NATIVE_DIR.mkdir(parents=True, exist_ok=True)
    part = NATIVE_DIR / "caddy.exe.part"
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if curl:
        done = run([curl, "-sS", "-L", "--max-time", "900", "-o", str(part), CADDY_DOWNLOAD_URL], timeout=960)
        ok = done.returncode == 0 and part.is_file() and part.stat().st_size > 10_000_000
    else:
        try:
            urllib.request.urlretrieve(CADDY_DOWNLOAD_URL, str(part))   # nosec - pinned URL
            ok = part.is_file() and part.stat().st_size > 10_000_000
        except Exception:  # pylint: disable=broad-except
            ok = False
    if not ok:
        report.add("tls front", Report.FAIL, "could not download Caddy from caddyserver.com")
        return False
    part.replace(exe)
    done = run([str(exe), "version"], timeout=30)
    report.add("caddy", Report.OK, (done.stdout or "").strip().split()[0] if done.stdout else "downloaded")
    return True


def native_front_task_registered() -> bool:
    if not IS_WINDOWS:
        return False
    done = run(["powershell", "-NoProfile", "-Command",
                "if (Get-ScheduledTask -TaskPath '\\OpenFist\\' -TaskName 'OpenFist TLS Front' -ErrorAction SilentlyContinue) { 'yes' } else { 'no' }"],
               timeout=30)
    return (done.stdout or "").strip().lower().startswith("yes")


def start_native_front(env: Dict[str, str], report: Report, restart: bool = False) -> bool:
    """Write the Caddyfile, then start the front: through its scheduled task when registered,
    otherwise detached from the start script (the task, once registered, takes over)."""
    if write_native_caddyfile(env):
        restart = True
    if not IS_WINDOWS:
        report.add("tls front", Report.WARN, "the native front is Windows-only so far; use OPENFIST_TLS_FRONT=container")
        return False
    script = REPO / "scripts" / "start-tls-front.ps1"
    if not ensure_native_caddy(report):
        return False
    if native_front_task_registered():
        verb = "Restart" if restart else "Start"
        run(["powershell", "-NoProfile", "-Command",
             f"Stop-ScheduledTask -TaskPath '\\OpenFist\\' -TaskName 'OpenFist TLS Front' -ErrorAction SilentlyContinue; "
             f"Start-ScheduledTask -TaskPath '\\OpenFist\\' -TaskName 'OpenFist TLS Front'"], timeout=60)
        how = f"{verb.lower()}ed the 'OpenFist TLS Front' task"
    else:
        if restart or not wait_http("http://127.0.0.1:8442/health", 1):
            start_detached(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                           REPO / "evaluation" / "tls-front.log", REPO, {})
        how = "started from scripts/start-tls-front.ps1 (register the task with scripts/install-services.ps1 to supervise it)"
    if wait_http("http://127.0.0.1:8442/health", 120):
        report.add("tls front", Report.OK, f"native Caddy on :{env.get('OPENFIST_TLS_PORT', '8443')}; {how}")
        return True
    report.add("tls front", Report.FAIL, f"native Caddy did not answer its health listener -- see evaluation/tls-front.log")
    return False


def stop_container_front(report: Report) -> None:
    """In native mode the openfist-tls container must not hold :8443. It is stateless (the CA
    and certificates live in tls/data on the host), so removing it loses nothing."""
    compose = compose_command()
    if compose is None:
        return
    run([*compose, *compose_files(docker_gpu_runtime()), "--profile", "tls-container", "stop", "openfist-tls"], timeout=120)
    run([*compose, *compose_files(docker_gpu_runtime()), "--profile", "tls-container", "rm", "-f", "openfist-tls"], timeout=120)


def public_dns_answer(domain: str) -> List[str]:
    """What the public DNS says, asked over HTTPS -- immune to a local resolver that filters or
    intercepts port 53. Distinguishes "record wrong" from "this machine cannot see it"."""
    request = urllib.request.Request(
        f"https://cloudflare-dns.com/dns-query?name={domain}&type=A",
        headers={"accept": "application/dns-json", "User-Agent": "OpenFist-installer/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:  # pylint: disable=broad-except
        return []
    return [a.get("data", "") for a in data.get("Answer", []) if a.get("type") == 1]


HOSTS_MARK = "# openfist-name"


def hosts_file_path() -> Path:
    if IS_WINDOWS:
        return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"
    return Path("/etc/hosts")


def ensure_hosts_entry(domain: str, address: str, report: Report) -> bool:
    """This machine must reach its own name whatever resolver a VPN imposes on it (2026-09-06:
    the PC's first resolver, a VPN's, answered NXDOMAIN and blocked 1.1.1.1). One managed line
    in the hosts file; replaced in place when the address or name changes."""
    path = hosts_file_path()
    try:
        text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        lines = [ln for ln in text.splitlines() if HOSTS_MARK not in ln]
        wanted = f"{address} {domain} {HOSTS_MARK}"
        if wanted in text.splitlines():
            report.add("hosts entry", Report.OK, f"{domain} -> {address} (already present)")
            return True
        lines.append(wanted)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        report.add("hosts entry", Report.OK, f"{domain} -> {address} written to {path}")
        return True
    except PermissionError:
        report.add("hosts entry", Report.WARN,
                   f"cannot write {path} (run the installer elevated); this machine will rely on its resolver for {domain}")
        return False


def resolver_returns_lan_address(domain: str, address: str) -> Tuple[bool, str]:
    """Home routers with DNS-rebind protection drop public answers that point at private
    addresses -- then the name resolves for the world and not for the house."""
    try:
        answers = sorted({item[4][0] for item in socket.getaddrinfo(domain, None, socket.AF_INET)})
    except OSError as exc:
        return False, f"does not resolve here yet: {exc}"
    if address in answers:
        return True, f"resolves to {address}"
    return False, f"resolves to {', '.join(answers) or 'nothing'} here, not {address}"


def fetch_with_os_trust(url: str) -> Tuple[bool, str]:
    """Does THIS machine, the way its browsers do it, trust the certificate? On Windows that is
    Schannel -- curl.exe ships with Windows and uses it. Python's own OpenSSL is not the browser:
    on 2026-09-06 it rejected a valid Let's Encrypt chain as "certificate has expired" (an old
    cross-sign path) while curl.exe, PowerShell and every browser accepted it."""
    if IS_WINDOWS and shutil.which("curl.exe"):
        done = run(["curl.exe", "-s", "-o", "NUL", "-w", "%{http_code}", "--max-time", "10", url], timeout=20)
        code = (done.stdout or "").strip()
        return code.startswith("2"), f"curl.exe: HTTP {code or 'no response'} {(done.stderr or '').strip()[-120:]}"
    if IS_MAC and shutil.which("curl"):   # Apple's curl uses the keychain
        done = run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10", url], timeout=20)
        code = (done.stdout or "").strip()
        return code.startswith("2"), f"curl: HTTP {code or 'no response'} {(done.stderr or '').strip()[-120:]}"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:   # Linux: the system CA bundle
            return 200 <= resp.status < 300, f"HTTP {resp.status}"
    except Exception as exc:  # pylint: disable=broad-except
        return False, str(exc)


def verify_public_tls(cfg: Dict[str, str], report: Report) -> None:
    """The proof of "no warning": the system trust store, no CA file, answers 200."""
    address = primary_lan_address()
    public = public_dns_answer(cfg["domain"])
    if public and address not in public:
        report.add("public dns", Report.FAIL, f"{cfg['domain']} publicly resolves to {', '.join(public)}, not {address}")
    elif public:
        report.add("public dns", Report.OK, f"{cfg['domain']} -> {address} (Cloudflare DNS over HTTPS)")
    else:
        report.add("public dns", Report.WARN, f"{cfg['domain']} has no public answer yet (propagation)")
    ok, detail = resolver_returns_lan_address(cfg["domain"], address)
    if not ok:
        report.add("local resolver", Report.WARN,
                   f"{cfg['domain']} {detail}. This machine's resolver hides the private answer "
                   f"(a VPN resolver, or router DNS-rebind protection). This machine uses its hosts "
                   f"entry; phones on the house Wi-Fi ask the router -- if they fail too, allow "
                   f"{cfg['domain']} in the router's rebind settings")
    else:
        report.add("local resolver", Report.OK, f"{cfg['domain']} {detail}")
    url = f"https://{cfg['domain']}:{cfg['port']}/health"
    deadline = time.time() + 240   # first issuance: DNS propagation + ACME
    last = ""
    while time.time() < deadline:
        ok, last = fetch_with_os_trust(url)
        if ok:
            report.add("public https", Report.OK, f"{url} trusted by this machine's own store -- no warning")
            return
        time.sleep(6)
    report.add("public https", Report.FAIL, f"{url} not trusted/answering after 4 min: {last[-200:]} -- `docker compose logs openfist-tls`")


def readiness_through_the_front(env: Dict[str, str]) -> Dict[str, Any]:
    """Ask /api/auth/readiness the way a visitor arrives -- through the TLS front -- so the
    masquerade verdict is about the real path, not about a direct loopback call."""
    port = env.get("OPENFIST_TLS_PORT", "8443")
    try:
        import ssl
        ctx = ssl.create_default_context(cafile=str(TLS_CA_PATH)) if TLS_CA_PATH.is_file() else ssl.create_default_context()
        with urllib.request.urlopen(f"https://localhost:{port}/api/auth/readiness", timeout=10, context=ctx) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:  # pylint: disable=broad-except
        code, body = http_get(f"http://127.0.0.1:{env.get('OPENFIST_PORT', '8080')}/api/auth/readiness", timeout=8.0)
        try:
            return json.loads(body) if 200 <= code < 300 else {}
        except ValueError:
            return {}


def exposure_report(env: Dict[str, str], report: Report) -> bool:
    """Internet exposure (REQUIREMENTS.md 11n) is READY only when every condition holds. The
    router rule is printed only then; nothing here opens a port."""
    if env.get("OPENFIST_EXPOSURE", "").strip().lower() != "internet":
        report.add("internet access", Report.SKIP, "not requested (OPENFIST_EXPOSURE=internet turns the checks on)")
        return False
    problems: List[str] = []
    if env.get("OPENFIST_AUTH_ENABLED", "").strip().lower() not in {"1", "true", "yes", "on"}:
        problems.append("the login is off (OPENFIST_AUTH_ENABLED)")
    if tls_front_mode(env) != "native":
        problems.append("the TLS front is the container: client addresses are masqueraded, bans cannot work")
    if env.get("OPENFIST_BIND", "") != "127.0.0.1":
        problems.append("the service is not bound to loopback (OPENFIST_BIND), so the front could be bypassed")
    house = [c for c in public_tls_configs(env) if c.get("target")]
    if not house:
        problems.append("no public house name (OPENFIST_TLS_DOMAIN + OPENFIST_TLS_DOMAIN_TARGET, e.g. a dynamic-DNS name)")
    # The accounts live in the service's database (a Docker volume); it answers, on loopback
    # only, how many exist and how many lack an authenticator -- counts, never names.
    readiness = readiness_through_the_front(env)
    if not readiness:
        problems.append("the service did not answer /api/auth/readiness")
    else:
        if readiness.get("masqueraded"):
            problems.append("client addresses arrive masqueraded (Docker networking); the native front is not in the path")
        if int(readiness.get("users", 0)) == 0:
            problems.append("no account exists yet (create one at /login from the LAN)")
        if int(readiness.get("users_without_totp", 0)) > 0:
            problems.append(f"{readiness['users_without_totp']} account(s) without an authenticator app")
    if problems:
        report.add("internet access", Report.FAIL, "NOT ready: " + "; ".join(problems))
        return False
    name = house[0]["domain"]
    port = house[0]["port"]
    # The end-to-end proof: connect to the address the house name resolves to, on the public
    # side, with the house name as SNI, and check that OpenFist's own certificate comes back.
    # That proves the DNS, the router forward (hairpin) and the certificate in one step, with no
    # "what is my address" lookup -- which, on 2026-09-07, came back with the VPN's address.
    answers = public_dns_answer(name)
    if not answers:
        report.add("internet access", Report.WARN, f"{name} has no public answer yet; the router rule is still the same")
    else:
        ok, detail = front_answers_with_certificate_for(answers[0], int(port), name)
        if ok:
            report.add("internet access", Report.OK,
                       f"READY and PROVEN: {name} -> {answers[0]}:{port} answers with OpenFist's certificate. "
                       f"Open https://{name}:{port} from anywhere.")
            return True
        report.add("internet access", Report.WARN,
                   f"{name} -> {answers[0]}:{port} did not answer with OpenFist's certificate ({detail}). Either the "
                   f"dynamic-DNS target ({house[0]['target']}) is stale, the router forward is missing, or the router "
                   f"does not hairpin -- test from a phone on cellular")
    report.add("internet access", Report.OK,
               f"READY on this side. Router rule: forward TCP {port} -> {primary_lan_address()}:{port}. Then https://{name}:{port}")
    return True


def front_answers_with_certificate_for(address: str, port: int, name: str) -> Tuple[bool, str]:
    """TLS to address:port with `name` as SNI; True when the certificate is for `name`."""
    import ssl
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE       # identity is checked by name below; trust is checked elsewhere
    try:
        with socket.create_connection((address, port), timeout=10) as raw:
            with ctx.wrap_socket(raw, server_hostname=name) as tls:
                der = tls.getpeercert(binary_form=True)
        cert = ssl.DER_cert_to_PEM_cert(der)
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as fh:
            fh.write(cert)
            pem_path = fh.name
        try:
            info = ssl._ssl._test_decode_cert(pem_path)  # type: ignore[attr-defined]  # stdlib, no OpenSSL binary needed
        finally:
            os.unlink(pem_path)
        names = {v for k, v in info.get("subjectAltName", ()) if k == "DNS"}
        subject = {v for rdn in info.get("subject", ()) for k, v in rdn if k == "commonName"}
        if name in names or name in subject:
            return True, "certificate matches"
        return False, f"certificate is for {', '.join(sorted(names or subject)) or 'unknown'}"
    except Exception as exc:  # pylint: disable=broad-except
        return False, str(exc)[-160:]


def install_tls(env: Dict[str, str], info: Dict[str, Any], report: Report) -> None:
    """After the stack is up: wait for the CA the TLS front minted, trust it here, verify https."""
    port = env.get("OPENFIST_TLS_PORT", "8443")
    native = tls_front_mode(env) == "native"
    if native:
        stop_container_front(report)
        if not start_native_front(env, report):
            return
    deadline = time.time() + 90
    while not TLS_CA_PATH.is_file() and time.time() < deadline:
        time.sleep(2)
    if not TLS_CA_PATH.is_file():
        report.add("https", Report.FAIL, "the TLS front did not mint its CA -- " +
                   ("see evaluation/tls-front.log" if native else "`docker compose logs openfist-tls`"))
        return
    if info["os"] == "windows":
        allow_inbound_port_windows(int(port), "OpenFist HTTPS", report)
    trust_ca_on_this_machine(TLS_CA_PATH, info, report)
    # Prove the front works using the CA directly -- independent of the trust store, so a
    # broken proxy and a missing trust are reported as two different things.
    try:
        import ssl
        ctx = ssl.create_default_context(cafile=str(TLS_CA_PATH))
        with urllib.request.urlopen(f"https://localhost:{port}/health", timeout=10, context=ctx) as resp:
            ok = 200 <= resp.status < 300
    except Exception as exc:  # pylint: disable=broad-except
        ok, exc_text = False, str(exc)
    if ok:
        sites = [x.strip() for x in env.get("OPENFIST_TLS_SITES", "").split(",") if x.strip()]
        report.add("https", Report.OK, f"serving {', '.join(sites) or 'https://localhost:' + port}; other devices: /trust")
    else:
        report.add("https", Report.FAIL, f"https://localhost:{port}/health failed: {exc_text[-200:]}")
    configs = public_tls_configs(env)
    if configs and public_block_path(env).is_file():
        if env.get("_TLS_BLOCK_CHANGED") and not native:      # native already (re)started with the block in place
            restart_tls_front(report, env)
        for cfg in configs:
            if cfg.get("target"):
                continue          # a house name for the internet resolves to the public address, not this LAN
            ensure_hosts_entry(cfg["domain"], primary_lan_address(), report)
            verify_public_tls(cfg, report)
    exposure_report(env, report)


def verify(env: Dict[str, str], report: Report, strict: bool = False) -> None:
    """Health-check what is installed.

    `strict` is what --verify-only passes. 11bd: --verify-only used to `return 0` no matter what
    it found, so on a box where NOTHING was running -- no service, no host agent, no image daemon
    -- the command whose entire job is to answer "is this working?" printed four warnings and
    exited 0. A check that cannot fail is not a check; it is the same shape as the Rebuild button
    reporting success from the container it was replacing.

    Mid-install a service that has not started yet is genuinely just a warning, which is why this
    is a flag and not a change of the default. But the openfist service IS the product: if it is
    not answering, a verify run has to say so in its exit code, because that exit code is what a
    script or a person actually reads.
    """
    checks = [
        ("openfist service", f"http://127.0.0.1:{env.get('OPENFIST_PORT', '8080')}/health"),
        ("host agent", f"http://127.0.0.1:{env.get('OPENFIST_HOST_CONTROL_PORT', '8091')}/health"),
        ("image daemon", f"http://127.0.0.1:{env.get('OPENFIST_IMAGE_PORT', '7860')}/health"),
    ]
    tls_port = env.get("OPENFIST_TLS_PORT", "8443")
    if TLS_CA_PATH.is_file():
        try:
            import ssl
            ctx = ssl.create_default_context(cafile=str(TLS_CA_PATH))
            # localhost, not 127.0.0.1: an IP URL sends no SNI and gets the default (LAN) certificate
            with urllib.request.urlopen(f"https://localhost:{tls_port}/health", timeout=8, context=ctx) as resp:
                report.add("https front", Report.OK if 200 <= resp.status < 300 else Report.WARN, f"on :{tls_port}")
        except Exception as exc:  # pylint: disable=broad-except
            report.add("https front", Report.WARN, f"not answering on :{tls_port}: {str(exc)[-120:]}")
    else:
        report.add("https front", Report.WARN, "no CA minted yet (tls/data is empty)")
    for label, url in checks:
        code, body = http_get(url, timeout=8.0)
        if 200 <= code < 300:
            detail = ""
            try:
                data = json.loads(body)
                detail = " ".join(f"{k}={data[k]}" for k in ("device", "model_present", "status")
                                  if k in data)
            except Exception:  # pylint: disable=broad-except
                pass
            report.add(label, Report.OK, (detail or "healthy").strip())
        elif strict and label == "openfist service":
            # The service is the product. Everything else can be absent and this install still
            # does something; without this, it does nothing.
            report.add(label, Report.FAIL,
                       f"not answering at {url} -- OpenFist is not running. "
                       "Run the installer without --verify-only to start it.")
        else:
            report.add(label, Report.WARN, f"not answering at {url}")


# ----------------------------------------------------------------------------- fleet: join a stack (11da)

FLEET_CA_PATH = REPO / "tls" / "stack-ca.crt"
JOIN_PROFILES = ("observe_only", "desktop_assist", "admin_destructive")
MAX_JOIN_CODE_TRIES = 5


def _ssl_context_for(ca_path: Optional[Path]) -> Any:
    """Verify against the public roots, or against the stack's own CA once its fingerprint was checked."""
    if ca_path is not None and Path(ca_path).is_file():
        return ssl.create_default_context(cafile=str(ca_path))
    return ssl.create_default_context()


def fleet_http(url: str, payload: Optional[Dict[str, Any]], ca_path: Optional[Path], timeout: float = 20.0,
               method: str = "POST", insecure: bool = False) -> Tuple[int, Any]:
    """One request to the stack's front. `insecure` is used for exactly one thing: fetching the stack's own CA
    certificate, whose fingerprint is then checked before anything else is said over that connection."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "OpenFist-installer/1.0"})
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    else:
        ctx = _ssl_context_for(ca_path)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=ctx) as resp:  # nosec B310
            body = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, (json.loads(body) if body.strip() else {})
            except ValueError:
                return resp.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"detail": body[:300]}
    except (urllib.error.URLError, OSError, ssl.SSLError) as exc:
        return 0, {"detail": str(getattr(exc, "reason", None) or exc)[:300]}


def fleet_discover(venv_python: Path, seconds: float = 3.0) -> Dict[str, Any]:
    """Listen on the LAN for stacks and agents, through the agent venv (zeroconf lives there)."""
    code = ("import json, sys; sys.path.insert(0, r'%s'); import fleet_beacon; print(json.dumps(fleet_beacon.browse(%s)))"
            % (str(REPO / "host-control-agent"), float(seconds)))
    done = run([str(venv_python), "-c", code], timeout=60)
    try:
        return json.loads((done.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "stacks": [], "agents": [], "detail": (done.stderr or done.stdout or "no answer").strip()[-200:]}


def resolve_stack(target: str, venv_python: Optional[Path], report: Report) -> Tuple[str, str]:
    """(front url, advertised CA fingerprint or '') for `--join <name|url>`."""
    t = str(target or "").strip()
    if t.lower().startswith("https://") or t.lower().startswith("http://"):
        return t.rstrip("/") + "/", ""
    if venv_python is None:
        report.add("fleet", Report.FAIL, "no agent venv to listen with; give the stack's address (--join https://...)")
        return "", ""
    say(f"listening for a stack called {t} on the LAN")
    heard = fleet_discover(venv_python)
    for s in heard.get("stacks") or []:
        if str(s.get("name") or "").lower() == t.lower() and s.get("front"):
            return str(s["front"]).rstrip("/") + "/", str(s.get("ca_sha256") or "")
    names = ", ".join(str(s.get("name") or "?") for s in (heard.get("stacks") or [])) or "none"
    report.add("fleet", Report.FAIL, f"no stack called {t} heard on the LAN (heard: {names}); give its address with --join https://<front>:8443/")
    return "", ""


def fetch_stack_ca(front: str, expected_fp: str, report: Report, ask: Any = None) -> Optional[Path]:
    """The stack's own CA, trusted only after its fingerprint matches what mDNS advertised (or --ca-fingerprint),
    or, with neither, after the owner compares it with the stack's window by eye."""
    status, body = fleet_http(front + "openfist-root-ca.crt", None, None, method="GET", insecure=True)
    pem = body if isinstance(body, str) else ""
    if status != 200 or "BEGIN CERTIFICATE" not in pem:
        report.add("fleet", Report.FAIL, f"the stack's front did not hand out its CA certificate (HTTP {status})")
        return None
    der = base64.b64decode("".join(ln.strip() for ln in pem.splitlines() if ln and not ln.startswith("-----")))
    fp = hashlib.sha256(der).hexdigest()
    if expected_fp:
        if fp.lower() != expected_fp.lower():
            report.add("fleet", Report.FAIL, f"the stack's CA fingerprint {fp[:16]}... does not match the advertised {expected_fp[:16]}...; not joining")
            return None
    else:
        shown = " ".join(fp[i:i + 4] for i in range(0, 32, 4))
        answer = (ask or input)(f"The stack's CA fingerprint is {shown} ... -- does it match the one on the stack's OpenFist page (Settings > HTTPS)? [y/N] ")
        if str(answer or "").strip().lower() not in {"y", "yes"}:
            report.add("fleet", Report.FAIL, "CA fingerprint not confirmed; not joining")
            return None
    FLEET_CA_PATH.parent.mkdir(parents=True, exist_ok=True)
    FLEET_CA_PATH.write_text(pem, encoding="utf-8")
    report.add("fleet CA", Report.OK, f"pinned {fp[:16]}... at {FLEET_CA_PATH}")
    return FLEET_CA_PATH


def drive_roots() -> List[str]:
    """Every drive of this machine (Windows) or / -- the reach a stack has on a member, as a scoped key's roots."""
    if os.name == "nt":
        import string  # noqa: PLC0415
        return [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    return ["/"]


def mint_stack_key(stack: str, profile: str, report: Report) -> Tuple[str, str]:
    """S14 (11fj.12): a scoped key for the stack this machine joins -- its own id in this agent's key store, revocable
    here ("key_revoke"), signed on every call (the runner signs it), and the only key the network may use once paired.
    Admin rights only when the member's profile is admin_destructive. ('', '') when the key store can't be reached:
    the join then sends the master key, as before, and the member is not locked to its stack."""
    try:
        sys.path.insert(0, str(REPO / "host-control-agent"))
        import key_store  # noqa: WPS433
        store = key_store.Store(Path(os.getenv("OPENFIST_HOST_KEY_STORE", "") or (REPO / "security" / "host-keys.json")))
        key, rec = store.create(name=f"stack {stack}"[:120], tools=["*"], roots=drive_roots(), elevate=profile == "admin_destructive",
                                owner_words=True, days=3650)
        return key, str(rec["id"])
    except Exception as exc:  # pylint: disable=broad-except
        report.add("fleet", Report.WARN, f"could not mint the stack's own key ({type(exc).__name__}: {exc}); sending this agent's key instead")
        return "", ""


def join_fleet(args: Any, info: Dict[str, Any], report: Report, base_python: Optional[str], ask: Any = None) -> int:
    """`install.py --join <stack>`: install only the host agent on this machine, pair it with the stack, start it."""
    profile = str(args.profile or "observe_only").strip().lower()
    if profile not in JOIN_PROFILES:
        report.add("fleet", Report.FAIL, f"--profile must be one of {', '.join(JOIN_PROFILES)}")
        return 2
    env_path = REPO / ".env"
    existing = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
    env = parse_env(existing)
    updates: Dict[str, str] = {}
    if not env.get("OPENFIST_HOST_CONTROL_API_KEY"):
        updates["OPENFIST_HOST_CONTROL_API_KEY"] = secrets.token_urlsafe(32)
    name = str(args.name or env.get("OPENFIST_FLEET_NAME") or socket.gethostname().split(".")[0]).strip()
    updates.update({"OPENFIST_FLEET_NAME": name, "OPENFIST_HOST_CONTROL_TRUST_PROFILE": profile, "OPENFIST_HOST_CONTROL_ENABLED": "true"})
    env.update(updates)
    venv_python: Optional[Path] = None
    if base_python:
        venv_python = agent_environment(base_python, report)   # PU1c: OpenFist's own Python, else .venv-host
        if venv_python is not None and not args.no_start:
            install_host_agent(base_python, env, report, start=False, python=venv_python)
    front, advertised_fp = resolve_stack(str(args.join), venv_python, report)
    if not front:
        return 1
    port = int(env.get("OPENFIST_HOST_CONTROL_PORT", "8091") or 8091)
    version, my_address, my_macs = "", "", []
    try:
        sys.path.insert(0, str(REPO / "host-control-agent"))
        import fleet_beacon  # noqa: WPS433
        version, my_address = fleet_beacon.agent_version(), fleet_beacon.lan_address()
        my_macs = fleet_beacon.mac_addresses()            # C5 (11fj.28): so the stack can wake this machine later
    except Exception:  # pylint: disable=broad-except
        pass
    ca_path: Optional[Path] = None
    ask_body = {"name": name, "agent_version": version, "profile": profile, "address": my_address}
    status, body = fleet_http(front + "api/fleet/join", ask_body, None)
    if status == 0 and "CERTIFICATE_VERIFY_FAILED" in str((body or {}).get("detail", "")):
        # the stack's own CA (REQUIREMENTS 11h): fetched once, trusted only after its fingerprint is checked
        ca_path = fetch_stack_ca(front, str(args.ca_fingerprint or advertised_fp or ""), report, ask)
        if ca_path is None:
            return 1
        status, body = fleet_http(front + "api/fleet/join", ask_body, ca_path)
    if status != 200 or not isinstance(body, dict) or not body.get("ok"):
        report.add("fleet", Report.FAIL, f"the stack refused the join request (HTTP {status}: {(body or {}).get('detail') if isinstance(body, dict) else body})")
        return 1
    say(f"the stack shows a six-character code on its OpenFist window (and tray, and phone) for {name}")
    stack_key, stack_key_id = mint_stack_key(front, profile, report)   # S14 (11fj.12): the stack gets ITS key, not the master
    for attempt in range(MAX_JOIN_CODE_TRIES):
        code = str((ask or input)("Type that code here: ") or "").strip().upper()
        status, body = fleet_http(front + "api/fleet/join/confirm",
                                  {"name": name, "code": code, "api_key": stack_key or env["OPENFIST_HOST_CONTROL_API_KEY"], "port": port, "profile": profile,
                                   "agent_version": version, "os": info.get("os", ""), "address": my_address, "mac": my_macs}, ca_path)
        if status == 200 and isinstance(body, dict) and body.get("ok"):
            break
        detail = (body or {}).get("detail") if isinstance(body, dict) else body
        say(f"not accepted: {detail}")
        if (status == 403 and "dropped" in str(detail)) or status in (404, 410):
            report.add("fleet", Report.FAIL, str(detail))
            return 1
    else:
        report.add("fleet", Report.FAIL, "no accepted code")
        return 1
    updates["OPENFIST_FLEET_STACK"] = front
    if stack_key_id:
        updates["OPENFIST_FLEET_STACK_KEY_ID"] = stack_key_id    # from now on the network gets only that key, signed
    if ca_path is not None:
        updates["OPENFIST_FLEET_STACK_CA"] = str(ca_path)
    merged = merge_env(existing, "", updates)
    if merged != existing:
        env_path.write_text(merged, encoding="utf-8")
    report.add("fleet", Report.OK, f"joined {front} as {name} ({profile}); the stack {'can reach this machine' if body.get('reachable') else 'could NOT reach this machine yet: ' + str(body.get('reach_detail') or '')}")
    if not args.no_start and venv_python is not None:
        supervised = supervise_native_services(report, start=True, env=env, agent_only=True)
        install_host_agent(base_python or "", env, report, start=True, supervised=supervised, python=venv_python)
    return 0


# ----------------------------------------------------------------------------- main

def claude_code_switch(action: str, repos: List[str], call: Optional[Callable[[str, Dict[str, Any]], Any]] = None) -> int:
    """11fq CC4: `install.py --claude-code connect|disconnect|status|measure [--repo PATH]` -- the same host tool the
    chat's "connect claude code" uses, called with the owner's key from .env on this machine's agent."""
    if call is None:
        env = parse_env((REPO / ".env").read_text(encoding="utf-8")) if (REPO / ".env").is_file() else {}
        key = env.get("OPENFIST_HOST_CONTROL_API_KEY", "")
        if not key:
            print("no OPENFIST_HOST_CONTROL_API_KEY in .env: install first")
            return 1
        sys.path.insert(0, str(REPO / "host-control-agent"))
        import openfist_client  # noqa: WPS433
        client = openfist_client.Client(f"http://127.0.0.1:{env.get('OPENFIST_HOST_CONTROL_PORT', '8091') or 8091}", key, timeout=120)
        call = client.call_args
    try:
        out = call("claude_connect", {"action": action, "repos": [str(Path(r).resolve()) for r in repos]})
    except Exception as exc:  # pylint: disable=broad-except
        print(f"the host agent did not answer: {exc}")
        return 1
    res = out.get("result", out) if isinstance(out, dict) else {}
    print(json.dumps(res, indent=1, default=str))
    return 0 if isinstance(res, dict) and res.get("ok") else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Install OpenFist and everything it can do.")
    parser.add_argument("--skip-docker", action="store_true", help="leave the container stack alone")
    parser.add_argument("--skip-host-agent", action="store_true")
    parser.add_argument("--skip-image", action="store_true", help="skip the image backend and its weights")
    parser.add_argument("--skip-model-pull", action="store_true")
    parser.add_argument("--no-start", action="store_true", help="install but do not launch services")
    parser.add_argument("--no-rebuild", action="store_true", help="docker compose up without --build")
    parser.add_argument("--verify-only", action="store_true", help="health-check what is already installed")
    parser.add_argument("--skip-native-fallback", action="store_true",
                        help="do not build the .venv-service / .venv-runner that let the stack run without Docker")
    parser.add_argument("--trusted-name", nargs="?", const="", default=None, metavar="URL",
                        help="OPTIONAL: get a publicly trusted https name for this install from a name service "
                             "you trust (`--trusted-name https://names.example.com`; alone, it reuses the service "
                             "already in .env). Sends a random id and this machine's private LAN address; "
                             "nothing else. Off unless asked.")
    parser.add_argument("--no-trusted-name", action="store_true", help="turn the optional name service off again")
    parser.add_argument("--join", metavar="STACK", default="",
                        help="11da: make THIS machine a member of an existing OpenFist stack: install only the host agent and pair it. "
                             "STACK is the stack's name as heard on the LAN, or its https address (https://<front>:8443/).")
    parser.add_argument("--profile", default="", help="with --join: observe_only (default), desktop_assist or admin_destructive -- what the stack may do here")
    parser.add_argument("--name", default="", help="with --join: this machine's name in the fleet (default: the hostname)")
    parser.add_argument("--ca-fingerprint", default="", help="with --join: the stack's CA sha256 to pin, when the LAN did not advertise it")
    parser.add_argument("--env-only", action="store_true",
                        help="11ft: add the settings this build knows about to .env (defaults only; never a secret, "
                             "never a changed value) and stop. Every start-stack runs it")
    parser.add_argument("--env-check", action="store_true",
                        help="11ft: list the settings .env is missing, by name only; writes nothing")
    parser.add_argument("--claude-code", choices=("connect", "disconnect", "status", "measure"), default=None,
                        help="11fq: OpenFist as Claude Code's context manager -- hooks, the MCP entry and a key scoped to the "
                             "repo (kept in the OS credential store) for --repo (default: this install's own repo); "
                             "disconnect removes them; measure compares sessions before and after")
    parser.add_argument("--repo", action="append", default=[], help="with --claude-code: a repo folder (repeatable)")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.env_only or args.env_check:
        return env_only(check=args.env_check)
    if args.claude_code:
        return claude_code_switch(args.claude_code, list(args.repo))

    info = detect_platform()
    report = Report()
    print(f"\nOpenFist installer — {info['os']}/{info['arch']} — "
          f"accelerator: {info['accelerator']} — python {info['python']}\n")

    if args.verify_only:
        env = parse_env((REPO / ".env").read_text(encoding="utf-8")) if (REPO / ".env").is_file() else {}
        verify(env, report, strict=True)
        print(f"\n{report.summary()}\n")
        if report.failed:
            for component, _, detail in report.failed:
                print(f"  - {component}: {detail}")
            print("")
            return 1
        return 0

    if args.trusted_name is not None or args.no_trusted_name:
        env_path = REPO / ".env"
        text = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
        wanted = "off" if args.no_trusted_name else trusted_name_choice(args.trusted_name, parse_env(text))
        if not wanted:
            report.add("https name", Report.WARN, NAMES_SERVICE_UNNAMED)
        else:
            merged = merge_env(text, "", {"OPENFIST_NAMES_SERVICE": wanted})
            if merged != text:
                env_path.write_text(merged, encoding="utf-8")
            report.add("https name", Report.OK,
                       f"OPENFIST_NAMES_SERVICE={wanted} ({'opted out' if args.no_trusted_name else 'opted in'})")
    if args.join:
        # 11da: a fleet member. No stack, no model, no containers here: the agent, paired with the stack, supervised.
        base_python = find_python()
        code = join_fleet(args, info, report, base_python)
        print(f"\n{report.summary()}\n")
        for component, _, detail in report.failed:
            print(f"  - {component}: {detail}")
        return code
    env = ensure_env(info, report)

    base_python = find_python()
    if base_python is None:
        report.add("python", Report.FAIL,
                   f"no Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ found. The bootstrap script "
                   f"(install.ps1 / install.sh) installs one; run that instead of this file.")
        return 2
    report.add("python", Report.OK, f"{base_python} ({'.'.join(str(p) for p in _python_version(base_python) or ())})")

    # PU1c (11ga): the agent's environment is OpenFist's own Python, made BEFORE the tasks are registered, so the
    # agent's task finds it at its first start (the start scripts read .openfist-python's pointer) and nothing is
    # pip-installed into the PC's Python.
    agent_python: Optional[Path] = None
    if not args.skip_host_agent and (REPO / "host-control-agent" / "host_control_main.py").is_file():
        agent_python = agent_environment(base_python, report)

    # §11q: the tasks are registered from wherever this checkout lives; after a move they are
    # re-registered here first (the native front included, with a Caddyfile rendered for THIS
    # directory), and the services below are then started by their tasks, not by us.
    supervised = supervise_native_services(report, start=not args.no_start, env=env)

    stack_ok = True
    if args.skip_docker:
        report.add("stack", Report.SKIP, "--skip-docker")
    else:
        public_cfg = configure_public_tls(env, report)
        if public_cfg and public_cfg.get("block_changed"):
            env["_TLS_BLOCK_CHANGED"] = "1"
        stack_ok = install_stack(env, report, rebuild=not args.no_rebuild)
        if stack_ok and not args.skip_model_pull:
            pull_model(env, report)
        if stack_ok:
            report_llm_placement(report)
            install_tls(env, info, report)

    if args.skip_host_agent:
        report.add("host agent", Report.SKIP, "--skip-host-agent")
    else:
        install_host_agent(base_python, env, report, start=not args.no_start, supervised=supervised,
                           python=agent_python)
        if not args.skip_native_fallback:
            install_native_fallback_venvs(base_python, report)
        else:
            report.add("native service venv", Report.SKIP, "--skip-native-fallback")

    if args.skip_image:
        report.add("image backend", Report.SKIP, "--skip-image")
    else:
        install_image_backend(base_python, env, info, report, start=not args.no_start, supervised=supervised)

    print("")
    if report.failed:
        print(f"{RED}Install incomplete.{RESET} {report.summary()}")
        for component, _, detail in report.failed:
            print(f"  - {component}: {detail}")
        print("\nRe-running the installer is safe: it resumes downloads and repairs in place.")
        return 1

    port = env.get("OPENFIST_PORT", "8080")
    print(f"{GREEN}OpenFist is installed and verified.{RESET} {report.summary()}")
    cfg = public_tls_config(env)
    if cfg is not None and PUBLIC_CADDY_PATH.is_file():
        print(f"  Open https://{cfg['domain']}:{cfg['port']}  (from any device, no warning, nothing to install)")
    else:
        print(f"  Open http://localhost:{port}  (https://localhost:{env.get('OPENFIST_TLS_PORT', '8443')} from other devices, after /trust)")
    print("  Re-run this installer any time to upgrade or repair; it is idempotent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
