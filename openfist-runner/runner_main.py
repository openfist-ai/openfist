import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import re
import shlex
import subprocess
import threading
import time
from datetime import datetime, timezone
import mimetypes
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import uvicorn



def sign_member_call(key: str, method: str, path: str, body: bytes, now: Optional[float] = None, nonce: Optional[str] = None) -> Dict[str, str]:
    """S14 (11fj.12): the four signing headers for one call to a fleet member (host-control-agent/signing.py's scheme)."""
    kid = key.split("_", 2)[1]
    ts = str(int(time.time() if now is None else now))
    n = nonce or secrets.token_hex(16)
    secret = hashlib.sha256(("openfist-sign:" + key).encode("utf-8")).digest()
    msg = "\n".join([method.upper(), path, hashlib.sha256(body or b"").hexdigest(), ts, n]).encode("utf-8")
    return {"X-Openfist-Key-Id": kid, "X-Openfist-Timestamp": ts, "X-Openfist-Nonce": n,
            "X-Openfist-Signature": hmac.new(secret, msg, hashlib.sha256).hexdigest()}

app = FastAPI(title="Open Fist Tool Runner", version="1.0.0")

RELEASED_HOST_TOOLS = {
    "fleet_browse",    # 11da: listen for machines on the LAN
    "net_probe",       # 11ds: the network ladder's measurements (fixed targets only)
    "lan_neighbors",   # 11ds: the devices this PC has seen on the LAN
    "file_tail",       # 11dt: the new part of a log
    "event_log_read",  # 11dt: the System/Application event log between two times
    "jobs_list",       # 11du: the PC's detached jobs, running and finished
    "gpu_users",       # 11dv: which programs use the graphics card right now
    "file_search",
    "file_fetch",
    "folder_scan",     # 11cd
    "record_start",    # 11ci: "watch me do this"
    "record_status",
    "record_stop",
    "secret_store",    # 11cx: the cloud lane -- nothing without the owner's stored key and the owner's word per request
    "secret_forget",
    "secret_status",
    "cloud_complete",
    "file_move",       # 11cd: inside one standard folder, never overwrites, never deletes
    "browser_open",
    "keyboard_type",
    "keyboard_hotkey",
    "mouse_move",
    "mouse_click",
    "screenshot",
    "screen_capture",
    "app_launch",
    "app_close",
    "window_list",
    "window_focus",
    "window_wait",
    "window_bounds",
    "process_list",
    "clipboard_read",
    "clipboard_write",
    "notification_send",
    "text_insert",
    "active_window_read",
    "file_create",
    "file_read",
    "file_update",
    "file_delete",
    "folder_list",
    "folder_create",
    "browser_session_open",
    "browser_navigate",
    "browser_wait",
    "browser_extract",
    "browser_click",
    "browser_type",
    "browser_find_element",
    "browser_screenshot",
    "browser_upload",
    "browser_select_option",
    # 11z-B: the owner's remote sign-in relay. The runner is a transport gate, not the
    # AI/owner boundary -- that is enforced in the service (runner_execute_tool refuses these,
    # owner_execute_tool serves only these behind the owner's login).
    "browser_owner_view",
    "browser_owner_input",
    "browser_session_tabs",
    "target_discover",
    "observe_state",
    "browser_close",
    "run_script",
    "gpu_status",
    "stack_control",
    "ui_tree",
    "ui_find",
    "ui_click",
    "ui_set_value",
    "ui_wait_change",
    "screenshot_marks",
    "browser_accessibility",
    "browser_attach",
    "browser_tabs",
    "editor_new_document",
    "focused_document",
    "browser_download",
    "window_arrange",   # 10bg CAP2 C2
}

IMPLEMENTED_HOST_TOOLS = set(RELEASED_HOST_TOOLS) | {
    "app_close",
    "process_kill",
    "ocr_read",
    "folder_delete",
    "browser_download",
    # 11bu: restart a LAN Windows machine. Implemented but NOT released by default -- opt in via
    # OPENFIST_ALLOWED_HOST_TOOLS, and it is gated admin_destructive + API-key on the host agent.
    "remote_restart",
}

DEFAULT_WORKSPACE_ROOT = Path(os.getenv("WORKSPACE_ROOT", "/workspace")).resolve()
DEFAULT_TIMEOUT_SECONDS = 20
DEFAULT_ARTIFACT_SCAN_MAX_FILES = max(100, int(os.getenv("OPENFIST_ARTIFACT_SCAN_MAX_FILES", "5000")))
DEFAULT_ARTIFACT_LIST_MAX_FILES = max(
    100,
    int(os.getenv("OPENFIST_ARTIFACT_LIST_MAX_FILES", str(DEFAULT_ARTIFACT_SCAN_MAX_FILES))),
)
DEFAULT_ARTIFACT_LIST_CACHE_SECONDS = max(0, int(os.getenv("OPENFIST_ARTIFACT_LIST_CACHE_SECONDS", "3")))
DEFAULT_HOST_CONTROL_URL = os.getenv("OPENFIST_HOST_CONTROL_URL", "http://host.docker.internal:8091").rstrip("/")
DEFAULT_HOST_CONTROL_FALLBACK_URLS = os.getenv(
    "OPENFIST_HOST_CONTROL_FALLBACK_URLS",
    "http://host.rancher-desktop.internal:8091",
)


def parse_bool(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def parse_allowed_commands() -> set[str]:
    raw = os.getenv(
        "OPENFIST_ALLOWED_COMMANDS",
        "ls,cat,echo,pwd,python,python3,pip,node,npm,git,curl,grep,find,head,tail,wc,sed,awk,cp,mv,mkdir,touch",
    )
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def parse_allowed_host_tools() -> set[str]:
    raw = os.getenv(
        "OPENFIST_ALLOWED_HOST_TOOLS",
        ",".join(sorted(RELEASED_HOST_TOOLS)),
    )
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def parse_host_control_urls() -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()

    candidates = [DEFAULT_HOST_CONTROL_URL]
    candidates.extend([item.strip() for item in DEFAULT_HOST_CONTROL_FALLBACK_URLS.split(",") if item.strip()])

    for candidate in candidates:
        normalized = candidate.rstrip("/")
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        urls.append(normalized)

    return urls


ALLOWED_COMMANDS = parse_allowed_commands()
# 11bs: read-only tools that reach the owner's own files. Always allowed, whatever an older .env's
# explicit OPENFIST_ALLOWED_HOST_TOOLS list says -- a list written before a tool existed is not a
# decision to exclude it, and "edit your .env" is a manual step (REQUIREMENTS 11).
ALWAYS_ALLOWED_HOST_TOOLS = {"file_search", "file_fetch", "folder_scan", "record_start", "record_status", "record_stop", "fleet_browse"}   # 11ci: observation of the owner's own files and actions needs no opt-in; 11da: nor does listening for machines
# 11cx: the owner's lane -- forwarded whatever the opt-in list says (the service's planner never sees them; its chokepoint
# refuses them off the owner's path), and NOT part of what the planner may plan with, so kept out of ALWAYS_ALLOWED.
OWNER_LANE_HOST_TOOLS = {"secret_store", "secret_forget", "secret_status", "cloud_complete"}
OWNER_LANE_HOST_TOOLS |= {"claude_code_status", "claude_code_install", "claude_code_run", "claude_code_result", "claude_connect"}   # 11fs D3: never forwarded until 11fz found it (403)
OWNER_LANE_HOST_TOOLS |= {"discord_connect", "discord_disconnect", "discord_status", "discord_poll", "discord_reply", "discord_post", "discord_docs", "discord_create_channel"}   # 11fm: the community bot, the owner's lane too
OWNER_LANE_HOST_TOOLS |= {"queue_status"}   # 10bf QR1 part 4: the service notes each queue run's cost (a read; starting one stays the host's)
OWNER_LANE_HOST_TOOLS |= {"key_list", "key_revoke"}   # 10ba KS1: "lock everything down" revokes scoped keys (list + revoke only; the service's chokepoint keeps them off the planner)
# 10ba KS1: never forwarded, whatever an opt-in list says -- nothing in chat mints a key (the owner does that with his master key).
NEVER_FORWARDED_HOST_TOOLS = {"key_create"}
# 11ds-11dv: the owner's diagnosis tools (network checks, log tails, the event log, the PC's jobs, who uses the GPU) --
# observation, forwarded whatever the opt-in list says; used by the owner's workflows and watchers, not planned with.
OWNER_DIAGNOSIS_HOST_TOOLS = {"net_probe", "lan_neighbors", "file_tail", "event_log_read", "jobs_list", "gpu_users"}
# W3.6-W3.8 (11ex.1): project mode, the code worker and the task waker call the W2/W3 typed tools. Forwarded whatever an
# older opt-in list says (it was written before they existed -- 11bs's rule), and, like the owner's lane, not part of
# what the planner plans with. Their gates are the host's trust profile, the service's chokepoint (11ev judges every
# one of them) and the code worker's own rules (inside the project folder, owner-set commands only).
PROJECT_HOST_TOOLS = {"file_get", "file_put", "tree", "grep", "read_range", "repo_map", "build_parse", "test_parse",
                      "changeset_apply", "changeset_rollback", "changeset_list", "changeset_show",
                      "job_start", "job_wait", "job_result", "job_kill", "git", "service_status"}
# 11fc (H1-H6): the PC's own administration, packages, containers, media and office files -- forwarded whatever an older
# opt-in list says (11bs); the host's trust profile and the service's permission door (11fa) are their gates.
EVERYDAY_HOST_TOOLS = {"win_service", "scheduled_task", "firewall_rule", "installed_apps", "drivers", "disk_health", "pc_devices", "package", "container",
                       "media", "office_read", "office_open", "office_write", "office_edit", "ssh_run", "wake_on_lan", "job_connections", "vault_list",
                       "screen_text", "contact_sheet", "forge_list", "forge_write", "forge_test", "forge_enable", "forge_disable",
                       "forge_run", "file_contains", "file_open"}   # 11fj.18-20, 11fk.2
# 11fr / 11fz: the self-improvement night's own checks -- is he away, what else is running -- observation, forwarded
# whatever an older opt-in list says (without them the night could never start: owner_presence answered 403).
NIGHT_HOST_TOOLS = {"owner_presence", "job_list", "holds_status"}
ALLOWED_HOST_TOOLS = parse_allowed_host_tools() | ALWAYS_ALLOWED_HOST_TOOLS | OWNER_LANE_HOST_TOOLS | OWNER_DIAGNOSIS_HOST_TOOLS | PROJECT_HOST_TOOLS | EVERYDAY_HOST_TOOLS | NIGHT_HOST_TOOLS
ALLOWED_HOST_TOOLS -= NEVER_FORWARDED_HOST_TOOLS   # 10ba KS1: last, so no set above (nor his opt-in list) can put key_create back
FORBIDDEN_PATTERNS = ["&&", "||", ";", "`", "$(", "\n", "\r", ">", "<"]
HOST_CONTROL_ENABLED = parse_bool(os.getenv("OPENFIST_HOST_CONTROL_ENABLED", "true"))
HOST_CONTROL_API_KEY = os.getenv("OPENFIST_HOST_CONTROL_API_KEY", "")
HOST_CONTROL_URLS = parse_host_control_urls()
WORKSPACE_WRITE_PROBE_FILE = ".openfist_runner_write_probe.tmp"

ARTIFACT_LIST_CACHE_LOCK = threading.Lock()
ARTIFACT_LIST_CACHE: Dict[str, Any] = {
    "expires_at": 0.0,
    "records": [],
    "scan_limited": False,
    "scanned_file_count": 0,
}


class RunRequest(BaseModel):
    command: str = Field(..., description="Single command to execute")
    timeout_seconds: int = Field(DEFAULT_TIMEOUT_SECONDS, ge=1, le=300)
    cwd: Optional[str] = Field(None, description="Optional relative path under workspace root")


class ToolRequest(BaseModel):
    tool: str = Field(..., description="Tool name exposed by the host-control agent")
    args: Dict[str, Any] = Field(default_factory=dict, description="Arguments for the tool")
    # 11fj.23: up to 30 minutes -- the PC's own tools ask for it (a package upgrade, a video encode, a forged tool's run);
    # at 300 the runner answered 422 and the owner's request failed with a 500 (live, runs 532, 534, 535)
    timeout_seconds: int = Field(DEFAULT_TIMEOUT_SECONDS, ge=1, le=1800)
    host: Optional[Dict[str, Any]] = Field(None, description="11da: a fleet member's {url, api_key, name} for THIS call; absent = this machine's agent")


def resolve_working_directory(cwd: Optional[str]) -> Path:
    if not cwd:
        return DEFAULT_WORKSPACE_ROOT

    requested = (DEFAULT_WORKSPACE_ROOT / cwd).resolve()
    if DEFAULT_WORKSPACE_ROOT not in requested.parents and requested != DEFAULT_WORKSPACE_ROOT:
        raise HTTPException(status_code=400, detail="cwd must remain inside workspace root")
    return requested


def normalize_relative_artifact_path(path_value: str) -> str:
    normalized = str(path_value or "").strip().replace("\\", "/").lstrip("/")
    if normalized in {"", "."}:
        return ""
    return normalized


def resolve_workspace_file(path_value: str) -> Path:
    normalized = normalize_relative_artifact_path(path_value)
    if not normalized:
        raise HTTPException(status_code=400, detail="artifact path is required")

    requested = (DEFAULT_WORKSPACE_ROOT / normalized).resolve()
    if DEFAULT_WORKSPACE_ROOT not in requested.parents and requested != DEFAULT_WORKSPACE_ROOT:
        raise HTTPException(status_code=400, detail="artifact path must remain inside workspace root")
    if not requested.exists() or not requested.is_file():
        raise HTTPException(status_code=404, detail="artifact file not found")

    return requested


def artifact_record_from_path(path: Path) -> Optional[Dict[str, Any]]:
    try:
        resolved = path.resolve()
        if DEFAULT_WORKSPACE_ROOT not in resolved.parents and resolved != DEFAULT_WORKSPACE_ROOT:
            return None

        stat = resolved.stat()
        relative_path = resolved.relative_to(DEFAULT_WORKSPACE_ROOT).as_posix()
        mime_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
        return {
            "path": relative_path,
            "size": stat.st_size,
            "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            "mime_type": mime_type,
            "download_path": f"/artifacts/download?path={quote(relative_path, safe='/')}",
            "delete_path": f"/artifacts?path={quote(relative_path, safe='/')}",
        }
    except OSError:
        return None


def invalidate_artifact_list_cache() -> None:
    with ARTIFACT_LIST_CACHE_LOCK:
        ARTIFACT_LIST_CACHE["expires_at"] = 0.0
        ARTIFACT_LIST_CACHE["records"] = []
        ARTIFACT_LIST_CACHE["scan_limited"] = False
        ARTIFACT_LIST_CACHE["scanned_file_count"] = 0


def scan_workspace_artifacts(max_files: int) -> tuple[list[Dict[str, Any]], bool, int]:
    records: list[Dict[str, Any]] = []
    scanned_file_count = 0

    for file_path in DEFAULT_WORKSPACE_ROOT.rglob("*"):
        if not file_path.is_file():
            continue

        scanned_file_count += 1
        if scanned_file_count > max_files:
            break

        try:
            stat = file_path.stat()
            relative_path = file_path.relative_to(DEFAULT_WORKSPACE_ROOT).as_posix()
            mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
            records.append(
                {
                    "path": relative_path,
                    "size": stat.st_size,
                    "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                    "mime_type": mime_type,
                    "download_path": f"/artifacts/download?path={quote(relative_path, safe='/')}",
                    "delete_path": f"/artifacts?path={quote(relative_path, safe='/')}",
                    "_mtime_ns": int(stat.st_mtime_ns),
                }
            )
        except OSError:
            continue

    scan_limited = scanned_file_count > max_files
    records.sort(key=lambda item: int(item.get("_mtime_ns", 0)), reverse=True)
    return records, scan_limited, scanned_file_count


def get_cached_workspace_artifacts() -> tuple[list[Dict[str, Any]], bool, int]:
    now = time.time()
    with ARTIFACT_LIST_CACHE_LOCK:
        cached_expires_at = float(ARTIFACT_LIST_CACHE.get("expires_at", 0.0))
        if cached_expires_at > now:
            return (
                list(ARTIFACT_LIST_CACHE.get("records", [])),
                bool(ARTIFACT_LIST_CACHE.get("scan_limited", False)),
                int(ARTIFACT_LIST_CACHE.get("scanned_file_count", 0)),
            )

    records, scan_limited, scanned_file_count = scan_workspace_artifacts(DEFAULT_ARTIFACT_LIST_MAX_FILES)

    with ARTIFACT_LIST_CACHE_LOCK:
        ARTIFACT_LIST_CACHE["records"] = records
        ARTIFACT_LIST_CACHE["scan_limited"] = scan_limited
        ARTIFACT_LIST_CACHE["scanned_file_count"] = scanned_file_count
        ARTIFACT_LIST_CACHE["expires_at"] = time.time() + DEFAULT_ARTIFACT_LIST_CACHE_SECONDS

    return list(records), scan_limited, scanned_file_count


def build_workspace_snapshot(max_files: int) -> tuple[Dict[str, Dict[str, int]], bool]:
    snapshot: Dict[str, Dict[str, int]] = {}
    file_count = 0

    for file_path in DEFAULT_WORKSPACE_ROOT.rglob("*"):
        if not file_path.is_file():
            continue

        file_count += 1
        if file_count > max_files:
            return snapshot, True

        try:
            stat = file_path.stat()
            relative_path = file_path.relative_to(DEFAULT_WORKSPACE_ROOT).as_posix()
            snapshot[relative_path] = {
                "size": stat.st_size,
                "mtime_ns": int(stat.st_mtime_ns),
            }
        except OSError:
            continue

    return snapshot, False


def compare_workspace_snapshots(
    before: Dict[str, Dict[str, int]],
    after: Dict[str, Dict[str, int]],
    scan_limited: bool,
) -> Dict[str, Any]:
    created: list[Dict[str, Any]] = []
    modified: list[Dict[str, Any]] = []
    deleted: list[Dict[str, Any]] = []

    for relative_path in sorted(after.keys()):
        if relative_path not in before:
            record = artifact_record_from_path(DEFAULT_WORKSPACE_ROOT / relative_path)
            if record:
                created.append(record)
            continue

        if before[relative_path] != after[relative_path]:
            record = artifact_record_from_path(DEFAULT_WORKSPACE_ROOT / relative_path)
            if record:
                modified.append(record)

    for relative_path in sorted(before.keys()):
        if relative_path not in after:
            deleted.append({"path": relative_path})

    return {
        "created": created,
        "modified": modified,
        "deleted": deleted,
        "count": len(created) + len(modified) + len(deleted),
        "scan_limited": scan_limited,
    }


def collect_run_artifacts(before_snapshot: Dict[str, Dict[str, int]], before_limited: bool) -> Dict[str, Any]:
    after_snapshot, after_limited = build_workspace_snapshot(DEFAULT_ARTIFACT_SCAN_MAX_FILES)
    artifacts = compare_workspace_snapshots(
        before=before_snapshot,
        after=after_snapshot,
        scan_limited=before_limited or after_limited,
    )
    artifacts["workspace_root"] = str(DEFAULT_WORKSPACE_ROOT)
    return artifacts


def list_workspace_artifacts(prefix: Optional[str], limit: int) -> Dict[str, Any]:
    normalized_prefix = normalize_relative_artifact_path(prefix or "")
    indexed_records, scan_limited, scanned_file_count = get_cached_workspace_artifacts()

    filtered: list[Dict[str, Any]] = []
    total_count = 0
    for record in indexed_records:
        record_path = str(record.get("path", ""))
        if normalized_prefix and not record_path.startswith(normalized_prefix):
            continue
        total_count += 1
        if len(filtered) < limit:
            output = dict(record)
            output.pop("_mtime_ns", None)
            filtered.append(output)

    truncated = total_count > limit

    return {
        "ok": True,
        "workspace_root": str(DEFAULT_WORKSPACE_ROOT),
        "prefix": normalized_prefix or None,
        "total_count": total_count,
        "returned_count": len(filtered),
        "truncated": truncated,
        "scan_limited": scan_limited,
        "scanned_file_count": scanned_file_count,
        "artifacts": filtered,
    }


def delete_workspace_artifacts(path: Optional[str], prefix: Optional[str]) -> Dict[str, Any]:
    normalized_prefix = normalize_relative_artifact_path(prefix or "")

    if path:
        artifact_path = resolve_workspace_file(path)
        record = artifact_record_from_path(artifact_path)
        fallback_path = artifact_path.relative_to(DEFAULT_WORKSPACE_ROOT).as_posix()
        try:
            artifact_path.unlink()
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"failed to delete artifact: {exc}") from exc

        invalidate_artifact_list_cache()
        return {
            "ok": True,
            "workspace_root": str(DEFAULT_WORKSPACE_ROOT),
            "prefix": None,
            "deleted_count": 1,
            "failed_count": 0,
            "deleted": [record or {"path": fallback_path}],
            "failed": [],
        }

    deleted: list[Dict[str, Any]] = []
    failed: list[Dict[str, Any]] = []

    for file_path in DEFAULT_WORKSPACE_ROOT.rglob("*"):
        if not file_path.is_file():
            continue

        try:
            resolved = file_path.resolve()
            if DEFAULT_WORKSPACE_ROOT not in resolved.parents and resolved != DEFAULT_WORKSPACE_ROOT:
                continue

            relative_path = resolved.relative_to(DEFAULT_WORKSPACE_ROOT).as_posix()
            if normalized_prefix and not relative_path.startswith(normalized_prefix):
                continue

            record = artifact_record_from_path(resolved) or {"path": relative_path}
            try:
                resolved.unlink()
                deleted.append(record)
            except OSError as exc:
                failed.append({"path": relative_path, "error": str(exc)})
        except OSError as exc:
            failed.append({"path": str(file_path), "error": str(exc)})

    invalidate_artifact_list_cache()
    return {
        "ok": len(failed) == 0,
        "workspace_root": str(DEFAULT_WORKSPACE_ROOT),
        "prefix": normalized_prefix or None,
        "deleted_count": len(deleted),
        "failed_count": len(failed),
        "deleted": deleted,
        "failed": failed,
    }


def validate_command(command: str) -> list[str]:
    normalized = command.strip()
    if not normalized:
        raise HTTPException(status_code=400, detail="command is required")

    for pattern in FORBIDDEN_PATTERNS:
        if pattern in normalized:
            raise HTTPException(
                status_code=400,
                detail=f"command contains forbidden shell pattern: {pattern}",
            )

    try:
        args = shlex.split(normalized)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"invalid command format: {exc}") from exc

    if not args:
        raise HTTPException(status_code=400, detail="command is empty after parsing")

    executable = Path(args[0]).name.lower()
    if executable not in ALLOWED_COMMANDS:
        raise HTTPException(
            status_code=403,
            detail=f"command '{executable}' is not in OPENFIST_ALLOWED_COMMANDS",
        )

    return args


def validate_tool_name(tool_name: str) -> str:
    normalized = tool_name.strip().lower()
    if not normalized:
        raise HTTPException(status_code=400, detail="tool is required")

    if not re.fullmatch(r"[a-z0-9_\-]+", normalized):
        raise HTTPException(status_code=400, detail="tool contains invalid characters")

    if normalized not in ALLOWED_HOST_TOOLS:
        raise HTTPException(
            status_code=403,
            detail=f"tool '{normalized}' is not in OPENFIST_ALLOWED_HOST_TOOLS",
        )

    return normalized


def check_host_control_health() -> Dict[str, Any]:
    if not HOST_CONTROL_ENABLED:
        return {
            "enabled": True,
            "status": "disabled",
            "urls": HOST_CONTROL_URLS,
            "detail": "Host control is disabled",
        }

    attempts: list[Dict[str, Any]] = []
    # W1 (S4): the agent's /health without its key says only alive/version/boot; the report the stack reads needs the key
    health_headers = {"x-openfist-api-key": HOST_CONTROL_API_KEY} if HOST_CONTROL_API_KEY else {}
    for url in HOST_CONTROL_URLS:
        try:
            with httpx.Client(timeout=4) as client:
                response = client.get(f"{url}/health", headers=health_headers)
                response.raise_for_status()
                data = response.json() if response.text else {}
            return {
                "enabled": True,
                "status": "ok",
                "url": url,
                "urls": HOST_CONTROL_URLS,
                "detail": data,
                "attempts": attempts,
            }
        except Exception as exc:  # pylint: disable=broad-except
            attempts.append({"url": url, "error": str(exc)})

    return {
        "enabled": True,
        "status": "degraded",
        "urls": HOST_CONTROL_URLS,
        "detail": "All host control endpoints failed",
        "attempts": attempts,
    }


def probe_workspace_write_access() -> Dict[str, Any]:
    probe_path = (DEFAULT_WORKSPACE_ROOT / WORKSPACE_WRITE_PROBE_FILE).resolve()
    try:
        if DEFAULT_WORKSPACE_ROOT not in probe_path.parents and probe_path != DEFAULT_WORKSPACE_ROOT:
            return {
                "ok": False,
                "detail": "workspace probe path escaped workspace root",
            }

        probe_path.write_text("openfist-runner-write-probe", encoding="utf-8")
        _ = probe_path.read_text(encoding="utf-8")
        probe_path.unlink(missing_ok=True)
        return {
            "ok": True,
            "detail": "workspace write probe succeeded",
        }
    except Exception as exc:  # pylint: disable=broad-except
        return {
            "ok": False,
            "detail": f"workspace write probe failed: {exc}",
        }


def get_capability_snapshot(include_probes: bool = False) -> Dict[str, Any]:
    host_control = check_host_control_health()
    host_control_status = str(host_control.get("status") or "").strip().lower()
    host_control_enabled = bool(host_control.get("enabled", True))
    host_control_reachable = host_control_status == "ok"
    host_control_detail = host_control.get("detail") if isinstance(host_control.get("detail"), dict) else {}

    allowed_host_tools = sorted(ALLOWED_HOST_TOOLS)
    desktop_tools_available = bool(allowed_host_tools)
    web_lookup_path = host_control_enabled and host_control_reachable and "browser_open" in ALLOWED_HOST_TOOLS

    workspace_write_probe = {"ok": True, "detail": "workspace write probe skipped"}
    if include_probes:
        workspace_write_probe = probe_workspace_write_access()

    return {
        "runner_service": True,
        "workspace_root": str(DEFAULT_WORKSPACE_ROOT),
        "allowed_commands": sorted(ALLOWED_COMMANDS),
        "allowed_host_tools": allowed_host_tools,
        "released_host_tools": sorted(RELEASED_HOST_TOOLS),
        "implemented_host_tools": sorted(IMPLEMENTED_HOST_TOOLS),
        "implemented_not_released_host_tools": sorted(IMPLEMENTED_HOST_TOOLS - RELEASED_HOST_TOOLS),
        "enabled_but_not_released_host_tools": sorted(set(allowed_host_tools) - RELEASED_HOST_TOOLS),
        "host_control": host_control,
        "capability_status": {
            "runner_service": True,
            "host_control_enabled": host_control_enabled,
            "host_control_reachable": host_control_reachable,
            "desktop_tools_available": desktop_tools_available,
            "web_lookup_path": web_lookup_path,
            "local_lookup_path": True,
            "workspace_write_access": bool(workspace_write_probe.get("ok", True)),
            "host_window_management": any(tool in ALLOWED_HOST_TOOLS for tool in {"app_launch", "window_focus", "window_wait"}),
            "clipboard_roundtrip": all(tool in ALLOWED_HOST_TOOLS for tool in {"clipboard_read", "clipboard_write"}),
            "host_file_crud": all(tool in ALLOWED_HOST_TOOLS for tool in {"file_create", "file_read", "file_update", "file_delete"}),
            "browser_session_workflows": all(tool in ALLOWED_HOST_TOOLS for tool in {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}),
            "browser_interactive_workflows": all(tool in ALLOWED_HOST_TOOLS for tool in {"browser_session_open", "browser_navigate", "browser_click", "browser_type"}),
            "target_discovery": "target_discover" in ALLOWED_HOST_TOOLS,
            "world_state_observation": "observe_state" in ALLOWED_HOST_TOOLS,
        },
        "workspace_write_probe": workspace_write_probe,
        "scope_policy": host_control_detail.get("scope_policy") if isinstance(host_control_detail.get("scope_policy"), dict) else {},
        "release_channels": {
            "released_by_default": sorted(RELEASED_HOST_TOOLS),
            "implemented_but_opt_in": sorted(IMPLEMENTED_HOST_TOOLS - RELEASED_HOST_TOOLS),
        },
    }


def run_host_tool(payload: ToolRequest) -> Dict[str, Any]:
    if not HOST_CONTROL_ENABLED:
        raise HTTPException(
            status_code=403,
            detail="host control is disabled (set OPENFIST_HOST_CONTROL_ENABLED=true)",
        )

    tool_name = validate_tool_name(payload.tool)
    headers: Dict[str, str] = {"x-openfist-via": "runner"}   # 11cp: the host de-elevates scripts that come this way
    # 11da: a call addressed to a fleet member carries that member's address and key, for this call only; the service's
    # chokepoint is the only caller and the only place that knows them (fleet.host_for). Absent: this machine's agent.
    member = payload.host if isinstance(payload.host, dict) and str(payload.host.get("url") or "").strip() else None
    urls = [str(member["url"]).strip().rstrip("/")] if member else HOST_CONTROL_URLS
    api_key = str(member.get("api_key") or "") if member else HOST_CONTROL_API_KEY
    body = {
        "tool": tool_name,
        "args": payload.args,
    }
    raw_body = json.dumps(body).encode("utf-8")
    if member and api_key.startswith("ofk_") and api_key.count("_") >= 2:
        # S14 (11fj.12): a paired member takes only its stack's key, SIGNED -- the key never travels (same scheme as the
        # agent's signing.py: HMAC-SHA256 over method, path, body hash, timestamp, nonce)
        headers.update(sign_member_call(api_key, "POST", "/control", raw_body))
    elif api_key:
        headers["x-openfist-api-key"] = api_key
    headers["content-type"] = "application/json"

    start = time.perf_counter()
    errors: list[Dict[str, Any]] = []
    for url in urls:
        try:
            with httpx.Client(timeout=payload.timeout_seconds + 5) as client:
                response = client.post(f"{url}/control", content=raw_body, headers=headers)
                response.raise_for_status()
                data = response.json()

            nested_result = data.get("result") if isinstance(data, dict) else {}
            nested_ok = bool(nested_result.get("ok", True)) if isinstance(nested_result, dict) else bool(data.get("ok", True))

            duration = round(time.perf_counter() - start, 3)
            return {
                "ok": nested_ok,
                "tool": tool_name,
                "args": payload.args,
                "duration_seconds": duration,
                "host_control_url": url,
                "result": data,
            }
        except httpx.HTTPStatusError as exc:
            # Application-level error (4xx/5xx) means the host-control agent is
            # reachable but rejected the request.  Return the error immediately
            # instead of falling through to the next URL.
            duration = round(time.perf_counter() - start, 3)
            error_body: Dict[str, Any] = {}
            try:
                error_body = exc.response.json()
            except Exception:
                error_body = {"detail": exc.response.text}
            return {
                "ok": False,
                "tool": tool_name,
                "args": payload.args,
                "duration_seconds": duration,
                "host_control_url": url,
                "error": f"HTTP {exc.response.status_code}",
                "result": error_body,
            }
        except httpx.HTTPError as exc:
            errors.append({"url": url, "error": str(exc)})

    duration = round(time.perf_counter() - start, 3)
    return {
        "ok": False,
        "tool": tool_name,
        "args": payload.args,
        "duration_seconds": duration,
        "error": (f"the fleet member {member.get('name') or urls[0]} did not answer" if member else "Host control unreachable on all configured endpoints"),
        "attempts": errors,
    }


def fetch_host_frame(image_format: str, timeout_seconds: int) -> Dict[str, Any]:
    if not HOST_CONTROL_ENABLED:
        raise HTTPException(
            status_code=403,
            detail="host control is disabled (set OPENFIST_HOST_CONTROL_ENABLED=true)",
        )

    format_normalized = image_format.strip().lower()
    if format_normalized not in {"png", "jpeg"}:
        raise HTTPException(status_code=400, detail="format must be 'png' or 'jpeg'")

    headers: Dict[str, str] = {}
    if HOST_CONTROL_API_KEY:
        headers["x-openfist-api-key"] = HOST_CONTROL_API_KEY

    start = time.perf_counter()
    errors: list[Dict[str, Any]] = []
    for url in HOST_CONTROL_URLS:
        try:
            with httpx.Client(timeout=timeout_seconds) as client:
                response = client.get(
                    f"{url}/frame",
                    params={"image_format": format_normalized},
                    headers=headers,
                )
                response.raise_for_status()
                payload = response.json()

            duration = round(time.perf_counter() - start, 3)
            return {
                "ok": True,
                "duration_seconds": duration,
                "host_control_url": url,
                "frame": payload,
            }
        except httpx.HTTPStatusError as exc:
            errors.append({"url": url, "error": f"HTTP {exc.response.status_code}: {exc.response.text}"})
        except httpx.HTTPError as exc:
            errors.append({"url": url, "error": str(exc)})

    duration = round(time.perf_counter() - start, 3)
    return {
        "ok": False,
        "duration_seconds": duration,
        "error": "Host control frame unavailable on all configured endpoints",
        "attempts": errors,
    }


@app.get("/health")
def health() -> Dict[str, Any]:
    snapshot = get_capability_snapshot(include_probes=False)
    host_control = snapshot.get("host_control") if isinstance(snapshot.get("host_control"), dict) else {}
    capability_status = snapshot.get("capability_status") if isinstance(snapshot.get("capability_status"), dict) else {}
    host_control_enabled = bool(capability_status.get("host_control_enabled", True))
    host_control_reachable = bool(capability_status.get("host_control_reachable", True))
    status = "ok"
    if host_control_enabled and not host_control_reachable:
        status = "degraded"

    return {
        "service": "openfist-runner",
        "status": status,
        "workspace_root": str(DEFAULT_WORKSPACE_ROOT),
        "artifact_scan_max_files": DEFAULT_ARTIFACT_SCAN_MAX_FILES,
        "artifact_list_max_files": DEFAULT_ARTIFACT_LIST_MAX_FILES,
        "artifact_list_cache_seconds": DEFAULT_ARTIFACT_LIST_CACHE_SECONDS,
        "allowed_commands": sorted(ALLOWED_COMMANDS),
        "allowed_host_tools": sorted(ALLOWED_HOST_TOOLS),
        "host_control": host_control,
        "capability_status": capability_status,
    }


@app.get("/capabilities")
def capabilities(include_probes: bool = Query(default=False)) -> Dict[str, Any]:
    snapshot = get_capability_snapshot(include_probes=include_probes)
    return {
        "service": "openfist-runner",
        "status": "ok",
        **snapshot,
    }


@app.get("/")
def index() -> Dict[str, Any]:
    return {
        "service": "openfist-runner",
        "message": "Tool runner is up. Use /health for status, POST /run for shell commands, POST /tool for host tools, and /artifacts for produced files.",
        "health": "/health",
        "run": "/run",
        "tool": "/tool",
        "tools": "/tools",
        "frame": "/frame",
        "artifacts": "/artifacts",
        "artifact_download": "/artifacts/download?path=...",
    }


@app.get("/tools")
def list_tools() -> Dict[str, Any]:
    return {
        "shell": sorted(ALLOWED_COMMANDS),
        "host_tools": sorted(ALLOWED_HOST_TOOLS),
        "host_control_enabled": HOST_CONTROL_ENABLED,
        "host_control_url": DEFAULT_HOST_CONTROL_URL,
        "host_control_urls": HOST_CONTROL_URLS,
    }


@app.get("/frame")
def get_frame(
    image_format: str = Query(default="jpeg"),
    timeout_seconds: int = Query(default=8, ge=1, le=60),
) -> Dict[str, Any]:
    return fetch_host_frame(image_format=image_format, timeout_seconds=timeout_seconds)


@app.get("/artifacts")
def artifacts(
    prefix: Optional[str] = Query(default=None, description="Optional relative path prefix under workspace root"),
    limit: int = Query(default=200, ge=1, le=2000),
) -> Dict[str, Any]:
    return list_workspace_artifacts(prefix=prefix, limit=limit)


@app.delete("/artifacts")
def delete_artifacts(
    path: Optional[str] = Query(default=None, description="Optional relative file path under workspace root"),
    prefix: Optional[str] = Query(default=None, description="Optional relative path prefix under workspace root"),
) -> Dict[str, Any]:
    return delete_workspace_artifacts(path=path, prefix=prefix)


@app.get("/artifacts/download")
def artifact_download(path: str = Query(..., description="Relative file path under workspace root")) -> FileResponse:
    artifact_path = resolve_workspace_file(path)
    media_type = mimetypes.guess_type(artifact_path.name)[0] or "application/octet-stream"
    return FileResponse(path=str(artifact_path), media_type=media_type, filename=artifact_path.name)


class WorkspaceWriteRequest(BaseModel):
    path: str = Field(..., description="Relative file path under workspace root")
    content: str = Field(..., description="File content to write")
    encoding: str = Field("utf-8", description="'utf-8' for text, or 'base64' to decode content into bytes (images, PDFs)")


@app.post("/workspace/write")
def workspace_write(payload: WorkspaceWriteRequest) -> Dict[str, Any]:
    normalized = normalize_relative_artifact_path(payload.path)
    if not normalized:
        raise HTTPException(status_code=400, detail="path is required")
    dest = (DEFAULT_WORKSPACE_ROOT / normalized).resolve()
    if DEFAULT_WORKSPACE_ROOT not in dest.parents and dest != DEFAULT_WORKSPACE_ROOT:
        raise HTTPException(status_code=400, detail="path must remain inside workspace root")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if str(payload.encoding or "").strip().lower() in {"base64", "b64"}:
        # Binary artifacts (agent screenshots) — the workspace is the only place the UI can download
        # from, and the service container has no volume of its own.
        try:
            dest.write_bytes(base64.b64decode(payload.content, validate=False))
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"content is not valid base64: {exc}") from exc
    else:
        dest.write_text(payload.content, encoding="utf-8")
    invalidate_artifact_list_cache()
    record = artifact_record_from_path(dest)
    return {"ok": True, "path": normalized, "artifact": record}


def native_mode() -> bool:
    """11fk.3 (PLAN §10s's open item): started by start-stack's native path, the runner is a plain process on the owner's
    machine -- no container around /run -- so a command here would skip the host agent's gates (permission door, file
    plane, ledger). In that mode /run refuses and names the way that has them."""
    return os.getenv("OPENFIST_RUNTIME_MODE", "").strip().lower() == "native"


@app.post("/run")
def run_command(payload: RunRequest) -> Dict[str, Any]:
    if native_mode():
        raise HTTPException(status_code=409, detail="run_command is off in native mode: there is no sandbox around the workspace, "
                                                    "so commands go through the host agent's run_script (its permission door and ledger)")
    args = validate_command(payload.command)
    cwd_path = resolve_working_directory(payload.cwd)
    before_snapshot, before_snapshot_limited = build_workspace_snapshot(DEFAULT_ARTIFACT_SCAN_MAX_FILES)

    start = time.perf_counter()
    try:
        result = subprocess.run(
            args,
            cwd=str(cwd_path),
            capture_output=True,
            text=True,
            timeout=payload.timeout_seconds,
            check=False,
        )
        duration = round(time.perf_counter() - start, 3)
        invalidate_artifact_list_cache()
        return {
            "ok": result.returncode == 0,
            "exit_code": result.returncode,
            "command": payload.command,
            "argv": args,
            "cwd": str(cwd_path),
            "duration_seconds": duration,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "artifacts": collect_run_artifacts(before_snapshot, before_snapshot_limited),
        }
    except subprocess.TimeoutExpired as exc:
        duration = round(time.perf_counter() - start, 3)
        invalidate_artifact_list_cache()
        return {
            "ok": False,
            "exit_code": -1,
            "command": payload.command,
            "argv": args,
            "cwd": str(cwd_path),
            "duration_seconds": duration,
            "stdout": exc.stdout or "",
            "stderr": (exc.stderr or "") + f"\nTimed out after {payload.timeout_seconds}s",
            "artifacts": collect_run_artifacts(before_snapshot, before_snapshot_limited),
        }
    except (FileNotFoundError, PermissionError, NotADirectoryError) as exc:
        # 2026-09-10: only TimeoutExpired was caught, so a command the sandbox does not have
        # (wmic, systeminfo, fsutil -- Windows binaries that do not exist in this Linux container)
        # raised out of the handler as a 500, which the service turned into an opaque exit_code=-1
        # with no reason. The model could not tell "not found" from "failed" and looped. Return a
        # legible not-found (127, the shell convention) instead. Host-OS commands should never reach
        # here -- the service routes them to run_script on the host (see maybe_route_host_system_command).
        duration = round(time.perf_counter() - start, 3)
        exe = args[0] if args else payload.command
        return {
            "ok": False,
            "exit_code": 127,
            "command": payload.command,
            "argv": args,
            "cwd": str(cwd_path),
            "duration_seconds": duration,
            "stdout": "",
            "stderr": (f"command not found in the workspace sandbox: {exe!r} ({exc.__class__.__name__}). "
                       "This is a Linux container; a command that targets the host OS must run via the "
                       "run_script host tool, not run_command."),
            "artifacts": collect_run_artifacts(before_snapshot, before_snapshot_limited),
        }


@app.post("/tool")
def execute_tool(payload: ToolRequest) -> Dict[str, Any]:
    return run_host_tool(payload)


if __name__ == "__main__":
    host = os.getenv("RUNNER_HOST", "0.0.0.0")
    port = int(os.getenv("RUNNER_PORT", "8090"))
    DEFAULT_WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)
    uvicorn.run(app, host=host, port=port)