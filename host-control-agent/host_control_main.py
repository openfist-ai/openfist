import argparse
import base64
import contextlib
import contextvars
import sys

import agent_log         # W1 (F2/F13/F15): this boot's identity, a time on every line, one CALL line per request
if __name__ == "__main__":
    agent_log.install_line_stamps()
import ctypes
import io
import json
import os
import platform
import re
import shutil
import socket
import ipaddress
import subprocess

from quiet_spawn import quiet_popen, quiet_run   # every child process, no flashing windows
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
import time
import uuid
import webbrowser
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from fastapi import Body, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
import uvicorn

from platform_backends import get_platform_backend
import ui_automation
import app_windows         # 10bg CAP4 N3b: the windows a launch opened, so that closing it closes those and nothing else
import window_layout       # 10bg CAP2 C2: window_arrange, windows side by side and read back
import read_provenance      # 10bj GA1: a file read inside the install folder is stamped as OpenFist's own
import cloud_keys  # 11cx: the cloud lane's hands -- the only code that holds a cloud API key or speaks to a cloud provider
import claude_code  # 11fs D3: Claude Code, headless in a worktree, for a code change; the key reaches only its process
import discord_bot  # 11fm: the community Discord's hands -- the only code that holds the bot token or speaks to Discord
import fleet_beacon  # 11da: the fleet's eyes and voice on this machine (mDNS/DNS-SD, LAN only)
import address_note  # 11ea: where this agent can be reached, written to the repo folder
import action_recorder   # 11ci: "watch me do this"
import restricted_runner # 11cp: the AI's scripts run as a standard user; the owner's word elevates
import net_probe         # 11ds: the measurements behind "is my internet working" (read-only)
import log_reads         # 11dt: logs as they grow, the event log for a window (read-only)
import host_jobs         # 11du: what this PC is doing right now (detached job records)
import gpu_users         # 11dv: which programs are using the graphics card (so OpenFist can give it back)
import gpu_backstop      # 10bd GW1: the game check's backstop -- no courtesy beat for 2 min during a game = unload here
import agent_restart     # 10bc PU2b part 2: the agent restarts itself under its supervisor at a quiet minute
import queue_runs        # 10bf QR1: the queue that builds OpenFist, on the owner's Anthropic key (master key only)
import queue_schedule    # 10bf QR1 part 3: OpenFist starts its own queue runs (OPENFIST_QUEUE_EVERY_HOURS, off by default)
import proc_tree         # W1 (F8): a script and everything it starts, killed as one
import named_process       # 10bp TL0: a program he named is the one stopped, never another by its id
import script_exec       # W1 (F6/F7/F8): one way to run a script -- a file, a tree, output to files, head + tail
import warm_ps           # A9: a warm PowerShell for small sync scripts (run_script warm: true)
import front_door        # W1 (S2-S5): no key = this machine only; constant-time keys, backoff; Host/Origin checks
import tool_specs        # W2.1 (F14): one registry of typed tools -> /control validation, GET /tools, OpenAPI, MCP
import legacy_specs      # F14 (11ey): the older tools' arguments, read from their own handlers
import job_tools         # W2.2/W2.3 (A1, A2, F3, F4): jobs as objects, holds that queue, the owner's presence
import holds as job_holds
import owner_presence
import app_names         # 10bg CAP2 C4: an app by the name the shell knows (App Paths, Store apps)
import file_tools        # W2.4 (A5, F9, F10): file_get/put with hashes, patch_apply, tree, grep, image_fetch, archive, git
import changesets        # W3.0 (B4): patch_apply with a record, so a change can be rolled back
import trash             # W3.1 (A6): deleting is moving to a same-volume trash only the owner empties
import services          # W3.2 (A4): named services with a readiness test and a lease
import looks             # W3.3 (B3): run the real thing -- services, a probe, log lines and pictures, one digest
import host_paths        # 10aw LR3/LR4: one resolver for every caller's path (container paths mapped; a bad one is a 400)
import code_tools        # W3.4 (G3): read_range, repo_map, build_parse, test_parse -- code context for a local model
import digest_tools      # 11fq CC1: log_digest / file_digest -- read here, verbatim numbered lines out
import claude_context    # 11fq CC2-CC5: Claude Code's context manager -- hooks, store, connect, measure
import shells            # W3.5 (A3): shells and REPLs that persist between calls (pipes; a Job Object each)
import pc_admin          # H1-H3 (11fc): services, scheduled tasks, firewall, apps, drivers, disks, packages, containers
import pc_devices        # 10bm NL1 (11gk): the devices of this PC, read-only
import media_tools       # H5 (11fc): ffmpeg presets -- cut, gif, shrink, audio, frames, thumbnail
import office_files      # H6 (11fc): read and write .docx, .xlsx and .pptx natively
import office_live       # noqa: F401 -- 10bh LU5 (d): the Word, Excel or PowerPoint document open now (registers office_open)
import office_edit       # noqa: F401 -- 10bh LU5 (e1): a change made in it (registers office_edit)
import secret_vault      # S7/S16 (11fj.6): secrets by handle, masked in every reply and kept log
import reach_tools       # S8, C5, H4 (11fj.7-9): where jobs connect, wake-on-LAN and keep-awake, SSH
import gpu_any           # 11fh (11fj.13): the card's memory read without assuming NVIDIA
import screen_reader     # D3 (11fj.18): the screen's text and places by this PC's own OCR, where there is no accessibility tree
import watch_run         # D2 (11fj.19): a run watched -- frames of the screen or a video as one timed contact sheet
import tool_forge        # T1 + S11 (11fj.20): a tool it does not have -- written, tested under its own limits, pinned
import content_search    # 11fk.2: which files mention a phrase (text, Office, PDF); open a document
import second_seat       # A8 (11fj.21): the second-seat spike -- a hidden desktop, measured
import agent_session     # 10bh LU2: its own Windows session (a child session); the typed tool agent_session
import quiet_spawn as _qs  # 11fj.6: CHILD_ENV, the one place a child process gets its secrets
import key_store         # W2.5 (S6, F11): scoped keys -- privilege is a property of the key, not a header
import signing           # W2.6 (S1): signed requests -- the key never travels
import mcp_face          # W2.7 (B8): the host agent as an MCP server, scoped by the caller's key

try:
    import pyautogui
except Exception as exc:  # pylint: disable=broad-except
    pyautogui = None  # type: ignore[assignment]
    PYAUTOGUI_IMPORT_ERROR = str(exc)
else:
    PYAUTOGUI_IMPORT_ERROR = ""

try:
    from playwright.sync_api import sync_playwright, Browser, BrowserContext, Page
    PLAYWRIGHT_AVAILABLE = True
except Exception:  # pylint: disable=broad-except
    PLAYWRIGHT_AVAILABLE = False


RELEASED_HOST_CONTROL_TOOLS: set[str] = {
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
    "file_search",
    "file_fetch",
    "folder_scan",     # 11cd: read-only listing of a standard folder with size/mtime, for the janitor's plan
    "file_move",       # 11cd: move/rename INSIDE one standard folder or writable root; never overwrites, never deletes
    "browser_session_open",
    "browser_navigate",
    "browser_wait",
    "browser_extract",
    "target_discover",
    "observe_state",
    "browser_close",
    "desktop_workflow",
    "browser_click",
    "browser_type",
    "browser_find_element",
    "browser_screenshot",
    "browser_upload",
    "browser_select_option",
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
    "browser_download",
    "editor_new_document",
    "focused_document",
    "window_arrange",   # 10bg CAP2 C2
    "fleet_browse",   # 11da
    "net_probe",      # 11ds: router, internet by number, DNS two ways, the path out -- fixed targets only
    "lan_neighbors",  # 11ds: the devices this PC has seen on the LAN, named by the router's DNS
    "file_tail",      # 11dt: the new part of a log (readable roots)
    "event_log_read", # 11dt: the System/Application event log between two times
    "jobs_list",      # 11du: the detached jobs, running and finished
    "gpu_users",      # 11dv: which programs use the graphics card right now
    # 11z-B: the owner's remote sign-in view/input relay -- owner-only, hard-refused on the AI path.
    "browser_owner_view",
    "browser_owner_input",
    "browser_session_tabs",
    # 11ci: "watch me do this" -- the owner's own clicks and keystrokes, captured as facts (never injected input,
    # never a password's characters). Observation of the owner, by the owner's request; changes nothing.
    "record_start",
    "record_status",
    "record_stop",
    # 11cx: the cloud lane. Four tools that do nothing until the owner has typed a key into the dialog; the key lives in
    # the OS credential store, never a file; api.anthropic.com / api.openai.com are the only hosts they reach, and only
    # on the owner's "use the cloud for this".
    "secret_store",
    "secret_forget",
    "secret_status",
    "cloud_complete",
    # 11fs D3: Claude Code in a worktree (the key by name into that process only), and its install offer.
    "claude_code_status",
    "claude_code_install",
    "claude_code_run",
    "claude_code_result",
    # 11fm: the community Discord. Nothing until the owner types the bot token into the dialog; discord.com and its
    # gateway are the only hosts; members' questions are queued as text, answered by the service with no tools.
    "discord_connect",
    "discord_disconnect",
    "discord_status",
    "discord_poll",
    "discord_reply",
    "discord_post",
    "discord_docs",
    "discord_create_channel",   # 11fm.3: the owner's "create an announcements channel for the member role"
}
IMPLEMENTED_HOST_CONTROL_TOOLS: set[str] = set(RELEASED_HOST_CONTROL_TOOLS) | {
    "app_close",
    "process_kill",
    "ocr_read",
    "folder_delete",
}


def parse_bool(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def parse_allowed_tools() -> set[str]:
    raw = os.getenv("OPENFIST_HOST_CONTROL_ALLOWED_TOOLS", "").strip()
    if not raw:
        raw = ",".join(sorted(RELEASED_HOST_CONTROL_TOOLS))
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def parse_trust_profile() -> str:
    raw = os.getenv("OPENFIST_HOST_CONTROL_TRUST_PROFILE", "desktop_assist").strip().lower()
    if raw in TRUST_PROFILE_TOOLSETS:
        return raw
    return "desktop_assist"


def parse_scope_allow_list(env_name: str) -> set[str]:
    raw = str(os.getenv(env_name, "") or "").strip()
    if not raw:
        return set()
    return {
        str(item).strip().lower()
        for item in raw.split(",")
        if str(item).strip()
    }


def utc_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def running_on_windows() -> bool:
    return platform.system().lower() == "windows"


def running_on_macos() -> bool:
    return platform.system().lower() == "darwin"


def running_on_linux() -> bool:
    return platform.system().lower() == "linux"


TRUST_PROFILE_TOOLSETS: Dict[str, set[str]] = {
    "observe_only": {
        # Read-only: reports free/used VRAM so the broker can schedule against the
        # real number. Changes nothing on the machine.
        "gpu_status",
        # 11bs: finding and reading the owner's own files, read-only, is observation.
        "file_search",
        "file_fetch",
        "folder_scan",
        # 11ci: watching the owner demonstrate is observation too.
        "record_start",
        "record_status",
        "record_stop",
        "screenshot",
        "screen_capture",
        "clipboard_read",
        "active_window_read",
        "ocr_read",
        "window_list",
        "window_wait",
        "window_bounds",
        "process_list",
        "file_read",
        "folder_list",
        "file_search",
        "file_fetch",
        "browser_extract",
        "browser_wait",
        "target_discover",
        "observe_state",
        "fleet_browse",   # 11da: listening for machines on the LAN is observation
        # 11ds-11du: diagnosis is observation -- measuring the network path, reading logs, listing jobs
        "net_probe",
        "lan_neighbors",
        "file_tail",
        "event_log_read",
        "jobs_list",
        "gpu_users",
    },
    "desktop_assist": {
        "gpu_status",
        # 11cx: the cloud lane is an owner act at desktop level (the profile SETS are what validate_tool_name consults, 11cr.1)
        "secret_store",
        "secret_forget",
        "secret_status",
        "cloud_complete",
        "claude_code_status",   # 11fs D3
        "claude_code_install",
        "claude_code_run",
        "claude_code_result",
        "discord_connect",   # 11fm
        "discord_disconnect",
        "discord_status",
        "discord_poll",
        "discord_reply",
        "discord_post",
        "discord_docs",
        "discord_create_channel",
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
        "file_search",
        "folder_scan",
        "file_fetch",
        "ocr_read",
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
        "target_discover",
        "observe_state",
        "browser_close",
        "run_script",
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
        "browser_download",
        "editor_new_document",
        "focused_document",
        "window_arrange",   # 10bg CAP2 C2: windows side by side
        "browser_owner_view",
        "browser_owner_input",
        "browser_session_tabs",
        "fleet_browse",   # 11da
        "net_probe",      # 11ds-11du
        "lan_neighbors",
        "file_tail",
        "event_log_read",
        "jobs_list",
        "gpu_users",
    },
    "browser_operator": {
        "browser_open",
        "screenshot",
        "screen_capture",
        "clipboard_read",
        "clipboard_write",
        "browser_session_open",
        "browser_navigate",
        "browser_wait",
        "browser_extract",
        "browser_download",
        "browser_click",
        "browser_type",
        "browser_find_element",
        "browser_screenshot",
        "browser_upload",
        "browser_select_option",
        "target_discover",
        "observe_state",
        "browser_close",
        "ocr_read",
    },
    "file_crud": {
        "file_create",
        "file_read",
        "file_update",
        "file_delete",
        "folder_list",
        "folder_create",
        "folder_delete",
        "file_search",
        "folder_scan",
        "file_move",
        "file_fetch",
        "clipboard_read",
        "clipboard_write",
        "screenshot",
        "screen_capture",
        "observe_state",
        "run_script",
    },
    "admin_destructive": set(),
}
# W2 (wishlist): the typed job tools. Reading a job is observation; starting or stopping one is the run_script level.
W2_READ_TOOLS = {"job_wait", "job_tail", "job_list", "job_result", "holds_status", "owner_presence",
                 "file_get", "tree", "grep", "image_fetch", "changeset_list", "changeset_show", "trash_list",
                 "service_status", "service_logs", "service_list", "service_wait", "look_wait", "look_list",
                 "read_range", "repo_map", "build_parse", "test_parse", "shell_read", "shell_list", "log_digest", "file_digest"}
W2_ACT_TOOLS = {"job_start", "job_kill", "job_pin", "file_put", "patch_apply", "archive", "git", "key_create", "key_list", "key_revoke",
                "changeset_apply", "changeset_rollback", "file_trash", "trash_restore",
                "service_start", "service_stop", "service_renew", "look_start",
                "shell_open", "shell_send", "shell_close", "claude_context_hook", "claude_connect", "agent_restart",
                "queue_status", "queue_start", "queue_result"}
TRUST_PROFILE_TOOLSETS["observe_only"] |= W2_READ_TOOLS
TRUST_PROFILE_TOOLSETS["desktop_assist"] |= W2_READ_TOOLS | W2_ACT_TOOLS
# H1-H6 (11fc): "anything the user can do". Reading the PC is observation; changing it is the run_script level, and the
# service's permission door (11fa) asks before a stop, a removal or an install the owner's words did not name.
EVERYDAY_READ_TOOLS = {"installed_apps", "drivers", "disk_health", "pc_devices", "office_read", "office_open"}
EVERYDAY_ACT_TOOLS = {"win_service", "scheduled_task", "firewall_rule", "package", "container", "media", "office_write", "office_edit"}
TRUST_PROFILE_TOOLSETS["observe_only"] |= EVERYDAY_READ_TOOLS
TRUST_PROFILE_TOOLSETS["desktop_assist"] |= EVERYDAY_READ_TOOLS | EVERYDAY_ACT_TOOLS
TRUST_PROFILE_TOOLSETS["file_crud"] |= {"office_read", "office_open", "office_write", "office_edit", "media"}
# W6 (11fj): the vault, the connections of jobs, wake-on-LAN, SSH. Reading is observation; the rest is the run_script level.
W6_READ_TOOLS = {"vault_list", "job_connections", "screen_text", "contact_sheet", "forge_list", "file_contains"}
W6_ACT_TOOLS = {"vault_set", "vault_forget", "env_backups", "ssh_run", "wake_on_lan", "forge_write", "forge_test", "forge_enable", "forge_disable", "forge_run", "second_seat_probe", "file_open",
                "agent_session"}  # 10bh LU2: starting a session is the run_script level
TRUST_PROFILE_TOOLSETS["observe_only"] |= W6_READ_TOOLS
TRUST_PROFILE_TOOLSETS["desktop_assist"] |= W6_READ_TOOLS | W6_ACT_TOOLS
TRUST_PROFILE_TOOLSETS["file_crud"] |= {"file_get", "tree", "grep", "image_fetch", "file_put", "patch_apply", "archive",
                                         "changeset_apply", "changeset_rollback", "changeset_list", "changeset_show",
                                         "file_trash", "trash_restore", "trash_list",
                                         "read_range", "repo_map", "build_parse", "test_parse"}
TRUST_PROFILE_TOOLSETS["admin_destructive"] = set().union(*[tools for key, tools in TRUST_PROFILE_TOOLSETS.items() if key != "admin_destructive"], {"process_kill", "stack_control", "remote_restart"})


DEFAULT_HOST = os.getenv("OPENFIST_HOST_CONTROL_HOST", "0.0.0.0")
DEFAULT_PORT = int(os.getenv("OPENFIST_HOST_CONTROL_PORT", "8091"))
API_KEY = os.getenv("OPENFIST_HOST_CONTROL_API_KEY", "").strip()
# Tools that give arbitrary code execution or destructive power on the host. They make every other
# allow-list decorative, so they are only enabled when requests are authenticated with an API key.
# (The agent listens on 0.0.0.0 so Docker containers can reach it — which means the LAN can too.)
UNAUTHENTICATED_BLOCKED_TOOLS = {"run_script", "process_kill", "folder_delete", "file_delete", "stack_control", "remote_restart",
                                 "job_start", "job_kill", "file_put", "patch_apply", "archive", "git",
                                 "win_service", "scheduled_task", "firewall_rule", "package", "container",
                                 "vault_set", "vault_forget", "env_backups", "ssh_run", "wake_on_lan", "file_open",
                                 "forge_write", "forge_test", "forge_enable", "forge_disable", "forge_run", "second_seat_probe",
                                 "agent_session", "office_edit"}


def compute_allowed_tools(base_tools, profile, has_api_key):
    """The tools this agent will run: the configured/released base UNION the ACTIVE trust profile's
    own tools -- so choosing a posture like admin_destructive actually ENABLES that posture's tools,
    instead of a tool the owner deliberately turned on being vetoed by an allow-list written before
    it existed (the 11bs stale-list trap that once hid file_search). Then, when no API key is set,
    minus everything that can execute code or destroy state on the host. The trust profile is the
    deliberate opt-in; the API key is the second lock on the destructive ones."""
    tools = set(base_tools) | TRUST_PROFILE_TOOLSETS.get(profile, set())
    if not has_api_key:
        tools = tools - UNAUTHENTICATED_BLOCKED_TOOLS
    return tools


_ALLOWED_BEFORE_AUTH = set(parse_allowed_tools()) | TRUST_PROFILE_TOOLSETS.get(parse_trust_profile(), set())
ALLOWED_TOOLS = compute_allowed_tools(parse_allowed_tools(), parse_trust_profile(), bool(API_KEY))
if not API_KEY:
    _dropped = sorted(_ALLOWED_BEFORE_AUTH & UNAUTHENTICATED_BLOCKED_TOOLS)
    if _dropped:
        print(
            "[host-control] WARNING: OPENFIST_HOST_CONTROL_API_KEY is not set; refusing to expose "
            + ", ".join(_dropped)
            + " without authentication. Set a key to enable them.",
            flush=True,
        )
SCREENSHOT_DIR = Path(os.getenv("OPENFIST_HOST_SCREENSHOT_DIR", str(Path.cwd() / "screenshots"))).resolve()
HOST_FILE_ROOT = Path(os.getenv("OPENFIST_HOST_FILE_ROOT", str(Path.cwd() / "host-files"))).resolve()
# §11q: the install root is always one of the agent's writable roots, wherever the install lives,
# so a moved install can still write its own workspace without anyone editing an allow-list.
_INSTALL_ROOT = Path(os.getenv("OPENFIST_REPO_ROOT", "") or Path(__file__).resolve().parent.parent).resolve()
HOST_ALLOWED_ABSOLUTE_PATHS: list[Path] = [_INSTALL_ROOT] + [
    Path(p.strip()).resolve()
    for p in os.getenv("OPENFIST_HOST_ALLOWED_PATHS", "").split(";")
    if p.strip() and Path(p.strip()).resolve() != _INSTALL_ROOT
]
# W2.0: a second agent (the staging agent on :8092) keeps its own jobs and scratch, never production's
DEFAULT_JOBS_DIR = (_INSTALL_ROOT / "evaluation" / "detached").resolve()   # production's; 10bf QR1 part 3 schedules only there
JOBS_DIR = Path(os.getenv("OPENFIST_HOST_JOBS_DIR", "") or DEFAULT_JOBS_DIR).resolve()
reach_tools.configure(JOBS_DIR / "connections.sqlite",
                      lambda: [{"id": j["id"], "pid": j.get("pid")} for j in host_jobs.jobs(JOBS_DIR, limit=200, running_only=True, with_tail=False,
                                                                                           boot=agent_log.BOOT_ID)])
reach_tools.configure_vault(lambda name: secret_vault.value(name))
tool_forge.configure(_INSTALL_ROOT / "plugins", start=lambda spec: _job_start_from_spec(spec, None, False),
                     get=lambda jid: host_jobs.get(JOBS_DIR, jid), log=lambda jid: host_jobs.log_path(JOBS_DIR, jid).read_text(encoding="utf-8", errors="replace"),
                     connections=reach_tools.connections_of, label=lambda root, level: os_roots_label(root, level),
                     low_ok=lambda: running_on_windows() and restricted_runner.available(), resolve_write=lambda p: _ft_write(p))
content_search.configure(roots=lambda names: [r for r in _pick_search_roots(list(names)) if key_store.path_allowed(CURRENT_KEY.get(), r)])
SYNC_DIR = Path(os.getenv("OPENFIST_HOST_SYNC_DIR", "") or (JOBS_DIR.parent / "sync")).resolve()
WARM_POOL = warm_ps.Pool(SYNC_DIR / "warm")          # A9: hosts start on the first warm call, never before


def address_note_enabled() -> bool:
    """W2.0: a staging or test agent must not overwrite the note that tells callers where PRODUCTION is."""
    return str(os.getenv("OPENFIST_HOST_ADDRESS_NOTE", "on")).strip().lower() not in {"0", "false", "no", "off"}
JOB_WRAPPER = Path(__file__).resolve().parent / "job_wrapper.py"


CURRENT_TRUST_PROFILE = parse_trust_profile()
ALLOWED_APP_SCOPE = parse_scope_allow_list("OPENFIST_HOST_CONTROL_ALLOWED_APPS")
ALLOWED_SITE_SCOPE = parse_scope_allow_list("OPENFIST_HOST_CONTROL_ALLOWED_SITES")
ALLOWED_WINDOW_SCOPE = parse_scope_allow_list("OPENFIST_HOST_CONTROL_ALLOWED_WINDOWS")
BROWSER_SESSION_LOCK = threading.Lock()
# 11z-B: Playwright's sync API cannot be driven from two threads at once, and the sign-in wait loop
# scrapes the page ~5x/second while the OWNER is typing into that same page from their phone. Their
# keystroke queued behind it and landed ~2 minutes later (2026-09-07). Every handler that touches the
# live page takes this lock, and the long pollers take it per POLL and release it in between, so the
# owner always gets a slot within one poll interval.
BROWSER_PAGE_LOCK = threading.RLock()
BROWSER_SESSIONS: Dict[str, Dict[str, Any]] = {}

# --- Browser engine selection -------------------------------------------------
# Playwright supports three engines: "firefox", "chromium", and "webkit".
# Firefox is the default for cross-platform consistency (identical behaviour
# on Windows, Linux, and macOS without Chromium-specific rendering glitches).
OPENFIST_BROWSER_ENGINE: str = os.getenv("OPENFIST_BROWSER_ENGINE", "chromium").strip().lower()
# REQUIREMENTS.md 11w: "It should just use one of the web browsers already installed on the PC."
# Google refused the owner's sign-in in Playwright's bundled Chromium ("this browser may not be
# secure"); a real Microsoft Edge or Google Chrome, driven the same way on OpenFist's own profile,
# is accepted. "auto" (the default) picks the first installed; "msedge"/"chrome" force one;
# "bundled" is the test build. The choice is reported in /health and on every session.
OPENFIST_BROWSER_CHANNEL: str = os.getenv("OPENFIST_BROWSER_CHANNEL", "auto").strip().lower()
_CHANNEL_CANDIDATES = {
    "msedge": ("Microsoft Edge", [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/usr/bin/microsoft-edge", "/usr/bin/microsoft-edge-stable",
    ]),
    "chrome": ("Google Chrome", [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
    ]),
}


def resolve_browser_channel() -> Tuple[str, str]:
    """('msedge', 'Microsoft Edge') -- the installed browser OpenFist drives; ('', 'bundled Chromium')
    when none is installed or the engine is not Chromium."""
    if OPENFIST_BROWSER_ENGINE != "chromium":
        return "", OPENFIST_BROWSER_ENGINE
    wanted = OPENFIST_BROWSER_CHANNEL
    if wanted in {"", "bundled", "chromium", "none", "off"}:
        return "", "bundled Chromium"
    order = [wanted] if wanted in _CHANNEL_CANDIDATES else list(_CHANNEL_CANDIDATES)
    for channel in order:
        label, paths = _CHANNEL_CANDIDATES[channel]
        if any(p and os.path.isfile(p) for p in paths):
            return channel, label
    return "", "bundled Chromium"


BROWSER_CHANNEL, BROWSER_CHANNEL_LABEL = resolve_browser_channel()

# REQUIREMENTS.md 11z: the owner chooses which browser OpenFist drives. Every browser OpenFist can
# drive: 'channel' ones via Playwright's channel (Chrome/Edge), 'exe' ones via executable_path
# (Brave and other Chromium builds), and 'bundled' -- OpenFist's own Chromium that Playwright ships,
# which needs no host browser at all. The choice (OPENFIST_BROWSER_CHANNEL, an id below or "auto")
# lives in Settings and is read FRESH from .env at each launch, so changing it applies on the next
# browser open without restarting the agent.
_BROWSER_CATALOG = [
    {"id": "msedge", "label": "Microsoft Edge", "kind": "channel", "channel": "msedge",
     "paths": _CHANNEL_CANDIDATES["msedge"][1]},
    {"id": "chrome", "label": "Google Chrome", "kind": "channel", "channel": "chrome",
     "paths": _CHANNEL_CANDIDATES["chrome"][1]},
    {"id": "brave", "label": "Brave", "kind": "exe", "channel": "", "paths": [
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        (os.path.join(os.environ.get("LOCALAPPDATA", ""), "BraveSoftware", "Brave-Browser", "Application", "brave.exe")
         if os.environ.get("LOCALAPPDATA") else ""),
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/usr/bin/brave-browser", "/usr/bin/brave", "/snap/bin/brave",
    ]},
    {"id": "bundled", "label": "OpenFist's own browser (Chromium)", "kind": "bundled", "channel": "", "paths": []},
]


def _catalog_installed_path(entry: Dict[str, Any]) -> str:
    return next((p for p in (entry.get("paths") or []) if p and os.path.isfile(p)), "")


def detected_browsers() -> List[Dict[str, Any]]:
    """Every browser OpenFist could drive on this host, for the Settings picker. 'bundled' is always
    available (OpenFist ships it); the rest report whether they are installed and where."""
    out: List[Dict[str, Any]] = []
    for entry in _BROWSER_CATALOG:
        bundled = entry["kind"] == "bundled"
        path = "" if bundled else _catalog_installed_path(entry)
        out.append({"id": entry["id"], "label": entry["label"], "kind": entry["kind"],
                    "installed": True if bundled else bool(path), "path": path})
    return out


def _browser_choice_from_env() -> str:
    """The browser choice, read FRESH from .env (Settings writes there) so a change applies without
    an agent restart; falls back to the process env, then 'auto'."""
    value = ""
    try:
        env_file = _repo_root() / ".env"
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped.startswith("OPENFIST_BROWSER_CHANNEL="):
                    value = stripped.split("=", 1)[1].strip()
                    break
    except Exception:  # pylint: disable=broad-except
        value = ""
    return (value or OPENFIST_BROWSER_CHANNEL or "auto").strip().lower()


def resolve_browser_target() -> Dict[str, Any]:
    """{id, label, channel, executable_path, is_bundled} for the current choice. 'auto' picks the
    first installed native browser, else the bundled one; an uninstalled choice falls to bundled."""
    if OPENFIST_BROWSER_ENGINE != "chromium":
        return {"id": OPENFIST_BROWSER_ENGINE, "label": OPENFIST_BROWSER_ENGINE, "channel": "",
                "executable_path": "", "is_bundled": True}
    choice = _browser_choice_from_env()
    if choice == "edge":
        choice = "msedge"
    if choice in ("chromium", "own", "openfist", "none", "off"):
        choice = "bundled"
    by_id = {entry["id"]: entry for entry in _BROWSER_CATALOG}

    def _pack(entry: Dict[str, Any]) -> Dict[str, Any]:
        if entry["kind"] == "bundled":
            return {"id": "bundled", "label": entry["label"], "channel": "", "executable_path": "", "is_bundled": True}
        if entry["kind"] == "channel":
            return {"id": entry["id"], "label": entry["label"], "channel": entry["channel"], "executable_path": "", "is_bundled": False}
        return {"id": entry["id"], "label": entry["label"], "channel": "", "executable_path": _catalog_installed_path(entry), "is_bundled": False}

    if choice in ("", "auto"):
        for entry in _BROWSER_CATALOG:
            if entry["kind"] != "bundled" and _catalog_installed_path(entry):
                return _pack(entry)
        return _pack(by_id["bundled"])
    entry = by_id.get(choice)
    if entry and (entry["kind"] == "bundled" or _catalog_installed_path(entry)):
        return _pack(entry)
    return _pack(by_id["bundled"])


BROWSER_TARGET: Dict[str, Any] = resolve_browser_target()
_ACTIVE_BROWSER_CHOICE: Optional[str] = None   # what the currently-open context was launched for
# Phase 6: the user's own Chromium-based browser (Chrome / Edge / Brave) started with
# --remote-debugging-port. browser_attach connects over CDP so the agent works in a browser the user
# can watch and take over, with their logins and extensions. scripts/start-chrome-debug.ps1 starts one.
OPENFIST_CDP_URL: str = os.getenv("OPENFIST_CDP_URL", "http://127.0.0.1:9222").strip() or "http://127.0.0.1:9222"
# When true, browser_session_open(browser='chromium'|'chrome'|'edge') attaches to the running browser if
# its CDP port answers, instead of launching Playwright's own browser.
OPENFIST_BROWSER_PREFER_ATTACHED: bool = os.getenv("OPENFIST_BROWSER_PREFER_ATTACHED", "true").strip().lower() in {"1", "true", "yes", "on"}
PLAYWRIGHT_CDP_BROWSER: Optional[Any] = None   # Browser object returned by connect_over_cdp (never closed by us)
if OPENFIST_BROWSER_ENGINE not in ("firefox", "chromium", "webkit"):
    OPENFIST_BROWSER_ENGINE = "firefox"

# --- Persistent browser profile (auth state reuse) ---------------------------
# Playwright maintains its OWN persistent profile directory to preserve
# cookies / login sessions (Gmail, Amazon, etc.) across restarts.
# NOTE: We do NOT copy the user's Chrome profile — Chrome's DPAPI-encrypted
# cookies cannot be decrypted by Playwright's bundled Chromium.  Instead the
# user logs in once through the OpenFist browser and the session persists.
#
# Set to "auto" (default) → uses ~/.openfist/browser_profile
# Set to an explicit path → uses that directory directly
# Set to "none" / "" / "off" → ephemeral mode (no persistence)
_BROWSER_PROFILE_RAW = os.getenv("OPENFIST_BROWSER_PROFILE_DIR", "auto").strip()


def _resolve_browser_profile_dir() -> str:
    """Resolve the persistent profile directory for Playwright."""
    raw = _BROWSER_PROFILE_RAW.lower()
    if raw in ("", "none", "off", "false", "0"):
        return ""
    if raw == "auto":
        home = os.path.expanduser("~")
        return os.path.join(home, ".openfist", "browser_profile")
    # Explicit path — use it directly
    return _BROWSER_PROFILE_RAW


_BROWSER_PROFILE_BASE: str = _resolve_browser_profile_dir()
BROWSER_PROFILE_DIR: str = _BROWSER_PROFILE_BASE
if BROWSER_PROFILE_DIR and BROWSER_CHANNEL:
    # One profile per browser: Edge and the bundled build must not share cookies/locks (11w).
    BROWSER_PROFILE_DIR = BROWSER_PROFILE_DIR.rstrip("\\/") + "-" + BROWSER_CHANNEL


def _isolated_profile_dir(browser_id: str) -> str:
    """A distinct OpenFist profile per browser id, so switching browsers never mixes cookies/locks (11z)."""
    if not _BROWSER_PROFILE_BASE:
        return ""
    return _BROWSER_PROFILE_BASE.rstrip("\\/") + "-" + (browser_id or "chromium")

# REQUIREMENTS.md 11y: drive the owner's REAL browser profile so his existing logins are present and
# most tasks need no sign-in. OPENFIST_BROWSER_PROFILE: "openfist" (isolated, the default),
# "edge", "chrome", or an explicit User-Data path. OPENFIST_BROWSER_PROFILE_DIRECTORY picks the
# sub-profile (default "Default"). A real profile whose browser is currently OPEN is locked by
# Chromium; we never touch the owner's locks -- we fall back to the isolated profile and say why.
OPENFIST_BROWSER_PROFILE: str = os.getenv("OPENFIST_BROWSER_PROFILE", "openfist").strip()
OPENFIST_BROWSER_PROFILE_DIRECTORY: str = os.getenv("OPENFIST_BROWSER_PROFILE_DIRECTORY", "").strip()
_LOCALAPPDATA = os.environ.get("LOCALAPPDATA", "")
_REAL_USER_DATA_DIRS = {
    "msedge": [
        os.path.join(_LOCALAPPDATA, "Microsoft", "Edge", "User Data") if _LOCALAPPDATA else "",
        os.path.expanduser("~/Library/Application Support/Microsoft Edge"),
        os.path.expanduser("~/.config/microsoft-edge"),
    ],
    "chrome": [
        os.path.join(_LOCALAPPDATA, "Google", "Chrome", "User Data") if _LOCALAPPDATA else "",
        os.path.expanduser("~/Library/Application Support/Google/Chrome"),
        os.path.expanduser("~/.config/google-chrome"),
    ],
}


def _channel_installed(channel: str) -> bool:
    paths = _CHANNEL_CANDIDATES.get(channel, ("", []))[1]
    return any(p and os.path.isfile(p) for p in paths)


def _first_existing_dir(paths) -> str:
    for p in paths:
        if p and os.path.isdir(p):
            return p
    return ""


def resolve_browser_profile() -> Dict[str, Any]:
    """The profile Playwright should drive, folding in the chosen browser (11z) and, when the owner
    opted into it, his REAL browser profile (11y):
      {kind: 'isolated'|'real', user_data_dir, channel, executable_path, profile_directory, label, source, fallback_reason?}
    The chosen browser (Edge/Chrome/Brave/bundled) supplies the channel-or-executable and the label;
    'openfist' (default) uses an isolated OpenFist profile for it, 'edge'/'chrome' the owner's own
    User-Data dir, an explicit path a custom one."""
    target = resolve_browser_target()
    low = OPENFIST_BROWSER_PROFILE.lower()
    iso = _isolated_profile_dir(target["id"])
    if low in ("", "openfist", "isolated", "own", "none", "off"):
        return {"kind": "isolated", "user_data_dir": iso, "channel": target["channel"],
                "executable_path": target["executable_path"], "profile_directory": "",
                "label": target["label"], "source": "openfist"}
    if low in ("edge", "msedge", "chrome", "google-chrome", "google chrome"):
        channel = "msedge" if low in ("edge", "msedge") else "chrome"
        label = _CHANNEL_CANDIDATES[channel][0]
        udd = _first_existing_dir(_REAL_USER_DATA_DIRS.get(channel, []))
        if udd and _channel_installed(channel):
            return {"kind": "real", "user_data_dir": udd, "channel": channel, "executable_path": "",
                    "profile_directory": OPENFIST_BROWSER_PROFILE_DIRECTORY or "Default",
                    "label": label + " (your profile)", "source": low}
        return {"kind": "isolated", "user_data_dir": iso, "channel": target["channel"],
                "executable_path": target["executable_path"], "profile_directory": "",
                "label": target["label"], "source": "openfist",
                "fallback_reason": label + " is not installed here; using the isolated OpenFist profile"}
    # An explicit User-Data path.
    return {"kind": "real", "user_data_dir": OPENFIST_BROWSER_PROFILE,
            "channel": target["channel"] or "msedge", "executable_path": target["executable_path"],
            "profile_directory": OPENFIST_BROWSER_PROFILE_DIRECTORY or "Default",
            "label": target["label"] + " (custom profile)", "source": "custom"}


BROWSER_PROFILE: Dict[str, Any] = resolve_browser_profile()
BROWSER_PROFILE_FALLBACK_REASON: str = str(BROWSER_PROFILE.get("fallback_reason") or "")

# --- Platform backend (auto-detected) ----------------------------------------
PLATFORM_BACKEND = get_platform_backend()

@contextlib.asynccontextmanager
async def _lifespan(_app: Any):
    """W1 (F13): FastAPI's lifespan, not the deprecated on_event hooks whose warning opened every log."""
    on_startup()
    try:
        yield
    finally:
        on_shutdown()


app = FastAPI(title="Open Fist Host Control Agent", version="1.0.0", lifespan=_lifespan)


class ControlRequest(BaseModel):
    tool: str = Field(..., description="Tool to execute")
    args: Dict[str, Any] = Field(default_factory=dict, description="Tool argument object")


class BrowserDocumentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._current_tag_stack: List[str] = []
        self._current_link: Optional[str] = None
        self.title: str = ""
        self.text_chunks: List[str] = []
        self.links: List[Dict[str, str]] = []
        self.headings: List[str] = []
        # 11fo: the page's own content, apart from its menus -- what an <article> or <main> holds (counted by depth: the
        # tag stack keeps void tags like <img> forever, so it cannot say when an element closed)
        self._depth: Dict[str, int] = {"article": 0, "main": 0}
        self.article_chunks: List[str] = []
        self.main_chunks: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        lowered = str(tag or "").strip().lower()
        self._current_tag_stack.append(lowered)
        if lowered in self._depth:
            self._depth[lowered] += 1
        if lowered == "a":
            attrs_map = {str(key).strip().lower(): str(value or "").strip() for key, value in attrs}
            self._current_link = attrs_map.get("href") or None

    def handle_endtag(self, tag: str) -> None:
        lowered = str(tag or "").strip().lower()
        if self._current_tag_stack and self._current_tag_stack[-1] == lowered:
            self._current_tag_stack.pop()
        elif lowered in self._current_tag_stack:
            self._current_tag_stack = [item for item in self._current_tag_stack if item != lowered]
        if lowered == "a":
            self._current_link = None
        if lowered in self._depth and self._depth[lowered] > 0:
            self._depth[lowered] -= 1

    def handle_data(self, data: str) -> None:
        text = re.sub(r"\s+", " ", str(data or "")).strip()
        if not text:
            return
        if any(tag in {"script", "style", "noscript"} for tag in self._current_tag_stack):
            return
        if "title" in self._current_tag_stack and not self.title:
            self.title = text
        if any(tag in {"h1", "h2", "h3"} for tag in self._current_tag_stack):
            self.headings.append(text)
        self.text_chunks.append(text)
        if self._depth["article"]:
            self.article_chunks.append(text)
        if self._depth["main"]:
            self.main_chunks.append(text)
        if self._current_link:
            self.links.append({"href": self._current_link, "text": text})


# Fingerprint of this module as it was when the process imported it. If the file on disk has moved on,
# the running agent is serving OLD code — which is invisible otherwise and wastes an entire debugging
# session: on 2026-09-04 a Playwright fix delivered hours earlier had never loaded, because the new
# process could not bind 8091 and died while the old one kept answering.
_SOURCE_PATH = Path(__file__).resolve()
try:
    _SOURCE_FINGERPRINT_AT_IMPORT = (
        _SOURCE_PATH.stat().st_mtime_ns, _SOURCE_PATH.stat().st_size,
    )
except OSError:
    _SOURCE_FINGERPRINT_AT_IMPORT = (0, 0)


def source_freshness() -> Dict[str, Any]:
    """Is the code answering this request the code currently on disk?"""
    try:
        stat = _SOURCE_PATH.stat()
        current = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return {"stale": False, "checked": False}
    stale = current != _SOURCE_FINGERPRINT_AT_IMPORT
    return {
        "stale": stale,
        "checked": True,
        "source": str(_SOURCE_PATH),
        "loaded_bytes": _SOURCE_FINGERPRINT_AT_IMPORT[1],
        "on_disk_bytes": current[1],
        "hint": ("host_control_main.py has changed since this process started, so it is serving old "
                 "code. Restart it: scripts\\start-host-control.ps1 (which now stops whatever is "
                 "already holding 8091 first)." if stale else "running the code that is on disk"),
    }


def require_api_key(header_value: Optional[str]) -> None:
    """S3: constant time. With no key set the front door (front_door_middleware) already limits the agent to this
    machine (S2), so there is nothing to compare."""
    if not API_KEY:
        return
    if not front_door.keys_match(header_value, API_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


# --------------------------------------------------------------------------- W1: the front door (S2-S5, F2)
FRONT_GATE = front_door.Gate()
KEY_STORE = key_store.Store(Path(os.getenv("OPENFIST_HOST_KEY_STORE", "") or (_INSTALL_ROOT / "security" / "host-keys.json")))
secret_vault.configure(Path(os.getenv("OPENFIST_HOST_KEY_STORE", "") or (_INSTALL_ROOT / "security" / "host-keys.json")).parent, _INSTALL_ROOT,
                       via=lambda: REQUEST_VIA.get())


SIGNATURES = signing.Verifier()
MASTER_SIGNING_SECRET = signing.signing_secret(API_KEY) if API_KEY else b""


def _signing_secret_for(kid: str) -> Optional[bytes]:
    if kid == "master":
        return MASTER_SIGNING_SECRET or None
    return KEY_STORE.signing_secret(kid)


def require_signed_from_lan() -> bool:
    """W2.6: strict mode, his to switch on once every client signs. S14 (11fj.12): always on for a paired member."""
    return str(os.getenv("OPENFIST_HOST_REQUIRE_SIGNED", "")).strip().lower() in {"lan", "on", "true", "1"} or bool(paired_stack_key_id())


def paired_stack_key_id() -> str:
    """S14 (11fj.12): a fleet member paired with its stack (install.py --join) obeys, from the network, only the scoped key
    it minted for THAT stack, signed -- never its master key, never a plain key. The owner at this machine keeps all."""
    return str(os.getenv("OPENFIST_FLEET_STACK_KEY_ID", "")).strip()


def paired_member_refusal(ident: Any, src: str) -> str:
    kid = paired_stack_key_id()
    if not kid or ident is None or front_door.is_loopback(src):
        return ""
    if getattr(ident, "master", False) or getattr(ident, "id", "") != kid:
        return (f"this machine is paired with its stack ({os.getenv('OPENFIST_FLEET_STACK', '') or 'its stack'}); from the network it "
                "obeys only the signed key it gave that stack")
    return ""


def identify_key(key: Optional[str]) -> Optional[Any]:
    """W2.5: the master key (.env), a live scoped key, or None."""
    if API_KEY and front_door.keys_match(key, API_KEY):
        return key_store.MASTER
    if key and str(key).startswith("ofk_"):
        return KEY_STORE.identify(key)[0]
    return None
PUBLIC_PATHS = {"/health"}            # answers everyone; S4 decides how much it says
_NAMES: Dict[str, Any] = {"at": 0.0, "names": set()}


def _known_names() -> set:
    """The names this machine answers to (its own, a container's name for it, the owner's extras). Refreshed rarely:
    a literal IP never needs this list (it cannot be a rebinding attack)."""
    now = time.time()
    if now - float(_NAMES["at"]) > 600 or not _NAMES["names"]:
        extra: List[str] = []
        try:
            extra.append(fleet_beacon.machine_name())
        except Exception:  # noqa: BLE001
            pass
        _NAMES.update(at=now, names=front_door.known_names(extra))
    return _NAMES["names"]


def _refusal(code: int, reason: str, retry_after: Optional[int] = None) -> JSONResponse:
    headers = {"X-Openfist-Agent-Boot": agent_log.BOOT_ID}
    if retry_after:
        headers["Retry-After"] = str(int(retry_after))
    return JSONResponse({"detail": reason, "agent_boot": agent_log.boot_info()}, status_code=code, headers=headers)


@app.middleware("http")
async def front_door_middleware(request: Request, call_next: Any) -> Any:
    """Every request passes here: the locks (S2-S5), then one CALL line in the log (F2) and the boot id (F15)."""
    started = time.perf_counter()
    src = request.client.host if request.client else ""
    path = request.url.path
    key = request.headers.get("x-openfist-api-key")
    signed = signing.is_signed(request.headers)
    sig_problem = ""
    if signed:                                   # W2.6: the key never travelled; the signature proves who sent this
        raw_path = path + (("?" + request.url.query) if request.url.query else "")
        body = await request.body()
        signer, sig_problem = SIGNATURES.check(request.headers, request.method, raw_path, body, _signing_secret_for)
        ident = None if signer is None else (key_store.MASTER if signer == "master" else KEY_STORE.identity_by_id(signer))
        if signer is not None and ident is None:
            sig_problem = f"key {signer} is not live"
        key = None
    else:
        ident = identify_key(key) if key else None
        if ident is not None and require_signed_from_lan() and not front_door.is_loopback(src):
            ident, sig_problem = None, "this agent takes only signed requests from the network (OPENFIST_HOST_REQUIRE_SIGNED)"
    _paired = paired_member_refusal(ident, src)        # S14: a rogue "stack" with a key it should not have is refused
    if _paired:
        ident, sig_problem = None, _paired
    if signed:
        kid = (f"s:{ident.id}" if ident is not None and not ident.master else ("master" if ident is not None else "bad-signature"))
    else:
        kid = (f"s:{ident.id}" if ident is not None and not ident.master else agent_log.key_id(key)) if key else "none"
    request.state.auth = "signed" if signed else ("plain" if key else "none")
    req_id = uuid.uuid4().hex[:8]
    request.state.req_id = req_id
    request.state.identity = ident if ident is not None else (key_store.MASTER if not API_KEY else None)
    status = 500
    try:
        verdict = front_door.decide(src=src, path=path, method=request.method, host=request.headers.get("host"),
                                    origin=request.headers.get("origin"), content_type=request.headers.get("content-type"),
                                    key=key, api_key=API_KEY, names=_known_names(), gate=FRONT_GATE, public_paths=PUBLIC_PATHS,
                                    key_valid=lambda _k: ident is not None)
        if verdict is not None and verdict[0] == 401 and sig_problem:
            verdict = (401, sig_problem, None, verdict[3])
        if verdict is None and ident is not None and KEY_STORE.over_rate(ident):
            verdict = (429, f"key {ident.id} is over its {ident.rate} calls a minute", 60, "")
        if verdict is None:
            response = await call_next(request)
        else:
            if verdict[3]:
                print(f"AUTH {verdict[0]} src={src} path={path} key={kid} -> {verdict[3]}", flush=True)   # S3: every 401, with its source
            response = _refusal(verdict[0], verdict[1], verdict[2])
        status = response.status_code
        response.headers["X-Openfist-Agent-Boot"] = agent_log.BOOT_ID
        return response
    finally:
        if agent_log.should_log_call(request.method, path, getattr(request.state, "tool", ""), status):
            print(agent_log.call_line(req=req_id, key=kid, src=src, method=request.method, path=path, status=status,
                                      ms=(time.perf_counter() - started) * 1000, tool=getattr(request.state, "tool", ""),
                                      job=getattr(request.state, "job", ""), why=getattr(request.state, "why", "") if status >= 400 else "")
                  + f" auth={getattr(request.state, 'auth', 'none')}", flush=True)


def capture_screenshot_image() -> Any:
    ensure_pyautogui()
    return pyautogui.screenshot()


def capture_screenshot_region(region: Optional[Tuple[int, int, int, int]], all_screens: bool = False) -> Any:
    ensure_pyautogui()
    if region is None:
        if all_screens and running_on_windows():
            try:
                from PIL import ImageGrab  # pyautogui already depends on Pillow
                return ImageGrab.grab(all_screens=True)  # virtual desktop: every monitor, not just the primary
            except Exception:  # noqa: BLE001
                pass
        return pyautogui.screenshot()
    return pyautogui.screenshot(region=region)


def virtual_screen_origin(all_screens: bool) -> Tuple[int, int]:
    """Where a full screenshot's (0, 0) is: the primary's corner, or the virtual desktop's (a monitor left of or above
    the primary makes it negative)."""
    if all_screens and running_on_windows():
        try:
            import ctypes
            return int(ctypes.windll.user32.GetSystemMetrics(76)), int(ctypes.windll.user32.GetSystemMetrics(77))   # SM_X/YVIRTUALSCREEN
        except Exception:  # noqa: BLE001
            return 0, 0
    return 0, 0


screen_reader.configure(capture_screenshot_region, virtual_screen_origin)
watch_run.configure(capture_screenshot_region)


def encode_image_base64(image: Any, image_format: str) -> Dict[str, Any]:
    image_format_upper = image_format.upper()
    if image_format_upper not in {"PNG", "JPEG"}:
        raise HTTPException(status_code=400, detail="format must be 'png' or 'jpeg'")

    buffer = io.BytesIO()
    if image_format_upper == "JPEG" and getattr(image, "mode", "RGB") not in {"RGB", "L"}:
        image = image.convert("RGB")  # JPEG cannot store alpha
    image.save(buffer, format=image_format_upper, **({"quality": 70} if image_format_upper == "JPEG" else {}))
    payload_bytes = buffer.getvalue()
    mime_type = "image/png" if image_format_upper == "PNG" else "image/jpeg"
    return {
        "image_base64": base64.b64encode(payload_bytes).decode("ascii"),
        "mime_type": mime_type,
        "bytes": len(payload_bytes),
    }


def ensure_pyautogui() -> None:
    if pyautogui is None:
        raise HTTPException(
            status_code=500,
            detail=f"pyautogui is unavailable in host-control-agent: {PYAUTOGUI_IMPORT_ERROR}",
        )


def ensure_host_file_root() -> None:
    HOST_FILE_ROOT.mkdir(parents=True, exist_ok=True)


def resolve_host_file_path(path_value: str) -> Path:
    ensure_host_file_root()
    normalized = str(path_value or "").strip()
    if not normalized:
        raise HTTPException(status_code=400, detail="path is required")
    try:
        # 10aw LR3: the service's view (/app/.env, /app/skill-packs/...) is the install folder seen through compose
        candidate = host_paths.from_container(normalized, _INSTALL_ROOT)
        if candidate is None:
            why = host_paths.invalid_reason(normalized, running_on_windows())   # 10aw LR4: "D:\openfist:" is a 400
            if why:
                raise host_paths.BadPath(normalized, why)
            candidate = Path(normalized)
        # Check if the path is absolute (e.g. C:\share\file.ps1 or /home/user/file)
        if candidate.is_absolute():
            resolved = host_paths.safe_resolve(candidate, normalized)
            # Allow if under HOST_FILE_ROOT
            if HOST_FILE_ROOT in resolved.parents or resolved == HOST_FILE_ROOT:
                return resolved
            # Allow if under any explicitly allowed absolute path
            for allowed in HOST_ALLOWED_ABSOLUTE_PATHS:
                if allowed in resolved.parents or resolved == allowed or resolved.parent == allowed:
                    resolved.parent.mkdir(parents=True, exist_ok=True)
                    return resolved
            if owner_named(normalized) or owner_named(str(resolved)):      # 11cg: the owner named it -- theirs to change
                return resolved
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Absolute path '{normalized}' is outside OPENFIST_HOST_FILE_ROOT and "
                    "not listed in OPENFIST_HOST_ALLOWED_PATHS. Set OPENFIST_HOST_ALLOWED_PATHS "
                    "to a semicolon-separated list of allowed absolute directories."
                ),
            )

        # Relative path — resolve under HOST_FILE_ROOT (original behavior)
        normalized = normalized.replace("\\", "/").lstrip("/")
        resolved = host_paths.safe_resolve(HOST_FILE_ROOT / normalized, str(path_value))
    except host_paths.BadPath as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if HOST_FILE_ROOT not in resolved.parents and resolved != HOST_FILE_ROOT:
        raise HTTPException(status_code=400, detail="path must remain inside OPENFIST_HOST_FILE_ROOT")
    return resolved


def caller_path(path_value: Any) -> Path:
    """10aw LR4: any other path a caller hands the agent (a cwd, a search root): mapped and resolved by host_paths,
    a bad one answered with a plain 400 naming it."""
    try:
        return host_paths.resolve(str(path_value or ""), _INSTALL_ROOT, windows=running_on_windows())
    except host_paths.BadPath as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _caller_abs_path(text: Any) -> Optional[Path]:
    """10aw LR3/LR4: an absolute (or container) path a caller named, resolved; None for a name such as 'documents'.
    A malformed one is a 400 naming it."""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        if host_paths.from_container(raw, _INSTALL_ROOT) is None and not host_paths.is_absolute(raw):
            return None
    except host_paths.BadPath as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return caller_path(raw)


def _listed_path(entry: Path) -> Path:
    """An entry a listing found, resolved when it can be (a broken link or reparse point is listed as found)."""
    try:
        return host_paths.safe_resolve(entry)
    except host_paths.BadPath:
        return entry


def run_process(
    argv: List[str],
    *,
    timeout_seconds: float = 15.0,
    input_text: Optional[str] = None,
    cwd: Optional[Path] = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return quiet_run(
            argv,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            cwd=str(cwd) if cwd else None,
            check=False,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=f"required executable not found: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail=f"subprocess timed out after {timeout_seconds}s: {argv[0]}") from exc


def run_powershell(script: str, timeout_seconds: float = 15.0, input_text: Optional[str] = None) -> subprocess.CompletedProcess[str]:
    return run_process(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        timeout_seconds=timeout_seconds,
        input_text=input_text,
    )


def parse_json_output(stdout: str) -> Any:
    text = str(stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        # 10aw: run 558's observe_state failed here and the reply kept only the first 240 characters, which were fine;
        # say where it broke and what was there, so the next one names its cause
        around = text[max(0, exc.pos - 160):exc.pos + 80]
        raise HTTPException(status_code=502, detail=(
            f"Failed to parse JSON output from a PowerShell child ({exc.msg} at line {exc.lineno} column {exc.colno}, "
            f"character {exc.pos} of {len(text)}): ...{around}...")) from exc


def parse_region(args: Dict[str, Any]) -> Optional[Tuple[int, int, int, int]]:
    raw_region = args.get("region")
    if raw_region is None:
        if all(key in args for key in ("x", "y", "width", "height")):
            raw_region = {
                "x": args.get("x"),
                "y": args.get("y"),
                "width": args.get("width"),
                "height": args.get("height"),
            }
        else:
            return None

    if isinstance(raw_region, dict):
        try:
            x = int(raw_region.get("x"))
            y = int(raw_region.get("y"))
            width = int(raw_region.get("width"))
            height = int(raw_region.get("height"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="region must include integer x, y, width, height") from exc
    elif isinstance(raw_region, list) and len(raw_region) == 4:
        try:
            x, y, width, height = [int(item) for item in raw_region]
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="region list must be [x, y, width, height]") from exc
    else:
        raise HTTPException(status_code=400, detail="region must be an object or 4-item list")

    if width <= 0 or height <= 0:
        raise HTTPException(status_code=400, detail="region width and height must be > 0")
    return (x, y, width, height)


def sanitize_text_for_preview(value: str, limit: int = 240) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def normalize_scope_token(value: str) -> str:
    normalized = str(value or "").strip().lower()
    normalized = re.sub(r"\.(?:exe|app|lnk)$", "", normalized)
    return normalized.strip(" .")


def scope_value_allowed(value: str, allowed: set[str]) -> bool:
    if not allowed:
        return True
    normalized = normalize_scope_token(value)
    if not normalized:
        return False
    return any(token in normalized for token in allowed)


def extract_hostname_scope(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    hostname = str(parsed.netloc or "").strip().lower()
    if hostname.startswith("www."):
        hostname = hostname[4:]
    return hostname


def enforce_scope_policy(tool: str, args: Dict[str, Any]) -> None:
    normalized_tool = str(tool or "").strip().lower()
    safe_args = args if isinstance(args, dict) else {}

    if normalized_tool in {"browser_open", "browser_navigate", "browser_download"} and ALLOWED_SITE_SCOPE:
        url_value = str(safe_args.get("url") or "").strip()
        hostname = extract_hostname_scope(url_value)
        if not scope_value_allowed(hostname, ALLOWED_SITE_SCOPE):
            raise HTTPException(
                status_code=403,
                detail=(
                    f"tool '{normalized_tool}' blocked by OPENFIST_HOST_CONTROL_ALLOWED_SITES scope policy"
                ),
            )

    if normalized_tool in {"app_launch", "app_close"} and ALLOWED_APP_SCOPE:
        app_value = str(
            safe_args.get("app_id")
            or safe_args.get("application")
            or safe_args.get("app")
            or safe_args.get("name")
            or ""
        ).strip()
        if not scope_value_allowed(app_value, ALLOWED_APP_SCOPE):
            raise HTTPException(
                status_code=403,
                detail=(
                    f"tool '{normalized_tool}' blocked by OPENFIST_HOST_CONTROL_ALLOWED_APPS scope policy"
                ),
            )

    if normalized_tool in {"window_focus", "window_wait"} and ALLOWED_WINDOW_SCOPE:
        combined = " ".join(
            [
                str(safe_args.get("title") or "").strip(),
                str(safe_args.get("process") or "").strip(),
            ]
        ).strip()
        handle = window_handle_arg(safe_args) if normalized_tool == "window_focus" else 0
        if handle:                                       # the window it really is, never the title sent beside its handle
            named = window_by_handle(handle) or {}
            combined = f"{named.get('title') or ''} {named.get('process') or ''}".strip()
        if not scope_value_allowed(combined, ALLOWED_WINDOW_SCOPE):
            raise HTTPException(
                status_code=403,
                detail=(
                    f"tool '{normalized_tool}' blocked by OPENFIST_HOST_CONTROL_ALLOWED_WINDOWS scope policy"
                ),
            )


def select_all_hotkey() -> List[str]:
    return ["command", "a"] if running_on_macos() else ["ctrl", "a"]


def copy_hotkey() -> List[str]:
    return ["command", "c"] if running_on_macos() else ["ctrl", "c"]


def paste_hotkey() -> List[str]:
    return ["command", "v"] if running_on_macos() else ["ctrl", "v"]


def clipboard_write_text(text: str) -> Dict[str, Any]:
    safe_text = str(text or "")
    if running_on_windows():
        command = "$content = [Console]::In.ReadToEnd(); Set-Clipboard -Value $content"
        result = run_powershell(command, timeout_seconds=10.0, input_text=safe_text)
    elif running_on_macos():
        result = run_process(["pbcopy"], timeout_seconds=10.0, input_text=safe_text)
    elif running_on_linux():
        if shutil.which("xclip"):
            result = run_process(["xclip", "-selection", "clipboard"], timeout_seconds=10.0, input_text=safe_text)
        elif shutil.which("xsel"):
            result = run_process(["xsel", "--clipboard", "--input"], timeout_seconds=10.0, input_text=safe_text)
        else:
            raise HTTPException(status_code=500, detail="clipboard write requires xclip or xsel on Linux")
    else:
        raise HTTPException(status_code=500, detail="clipboard write is unsupported on this OS")

    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=f"clipboard write failed: {result.stderr or result.stdout}")
    return {"ok": True, "bytes": len(safe_text.encode("utf-8"))}


def clipboard_read_text() -> Dict[str, Any]:
    if running_on_windows():
        result = run_powershell("$value = Get-Clipboard -Raw; if ($null -eq $value) { '' } else { $value }", timeout_seconds=10.0)
    elif running_on_macos():
        result = run_process(["pbpaste"], timeout_seconds=10.0)
    elif running_on_linux():
        if shutil.which("xclip"):
            result = run_process(["xclip", "-selection", "clipboard", "-o"], timeout_seconds=10.0)
        elif shutil.which("xsel"):
            result = run_process(["xsel", "--clipboard", "--output"], timeout_seconds=10.0)
        else:
            raise HTTPException(status_code=500, detail="clipboard read requires xclip or xsel on Linux")
    else:
        raise HTTPException(status_code=500, detail="clipboard read is unsupported on this OS")

    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=f"clipboard read failed: {result.stderr or result.stdout}")
    text = result.stdout or ""
    return {"ok": True, "text": text, "bytes": len(text.encode("utf-8"))}


def resolve_app_launch_command(app_id: str, args: List[str], cwd: Optional[str]) -> Tuple[List[str], Optional[Path], str]:
    normalized = str(app_id or "").strip().lower()
    safe_args = [str(item) for item in (args or [])]
    working_dir = caller_path(cwd) if cwd else None
    if working_dir and not working_dir.exists():
        working_dir.mkdir(parents=True, exist_ok=True)

    windows_aliases = {
        "notepad": ["notepad.exe"],
        "calculator": ["calc.exe"],
        "calc": ["calc.exe"],
        "powershell": ["powershell.exe"],
        "cmd": ["cmd.exe"],
        "explorer": ["explorer.exe"],
        "paint": ["mspaint.exe"],
        "wordpad": ["write.exe"],
        "chrome": ["cmd", "/c", "start", "", "chrome"],
        "edge": ["cmd", "/c", "start", "", "msedge"],
        "firefox": ["cmd", "/c", "start", "", "firefox"],
        "excel": ["cmd", "/c", "start", "", "excel"],
    }
    linux_aliases = {
        "chrome": ["google-chrome"],
        "edge": ["microsoft-edge"],
        "firefox": ["firefox"],
        "calculator": ["gnome-calculator"],
        "notepad": ["gedit"],
    }
    mac_aliases = {
        "notepad": ["open", "-a", "TextEdit"],
        "calculator": ["open", "-a", "Calculator"],
        "chrome": ["open", "-a", "Google Chrome"],
        "edge": ["open", "-a", "Microsoft Edge"],
        "firefox": ["open", "-a", "Firefox"],
        "excel": ["open", "-a", "Microsoft Excel"],
        "word": ["open", "-a", "Microsoft Word"],
        "powerpoint": ["open", "-a", "Microsoft PowerPoint"],
        "outlook": ["open", "-a", "Microsoft Outlook"],
    }

    if running_on_windows():                    # 10bg CAP2 C4: App Paths, friendly names, Store apps
        base, resolved, _shell = app_names.resolve_windows(normalized, windows_aliases)
        return base + safe_args, working_dir, resolved
    if running_on_macos():
        base = mac_aliases.get(normalized)
        if base is None:
            base = ["open", "-a", normalized]
        return base + safe_args, working_dir, normalized
    if running_on_linux():
        base = linux_aliases.get(normalized, [normalized])
        return base + safe_args, working_dir, normalized
    raise HTTPException(status_code=500, detail="app_launch is unsupported on this OS")


def parse_window_rows(stdout: str) -> List[Dict[str, Any]]:
    parsed = parse_json_output(stdout)
    if parsed is None:
        return []
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return []
    rows: List[Dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "pid": int(item.get("Id") or item.get("pid") or 0),
                "process": str(item.get("ProcessName") or item.get("process") or "").strip(),
                "title": str(item.get("MainWindowTitle") or item.get("title") or "").strip(),
                "window_handle": int(item.get("MainWindowHandle") or item.get("window_handle") or 0),
            }
        )
    return [item for item in rows if item.get("window_handle") or item.get("title")]


def window_list_windows(process_filter: str = "", title_filter: str = "") -> List[Dict[str, Any]]:
    # Use EnumWindows Win32 API to reliably detect ALL visible windows including
    # console windows (cmd.exe / powershell.exe) whose MainWindowHandle often
    # reads as 0 through the Get-Process .NET path.
    script = r'''
Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public class WinEnum {
    public delegate bool EnumWinProc(IntPtr h, IntPtr lp);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWinProc cb, IntPtr lp);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern int GetWindowText(IntPtr h, StringBuilder sb, int max);
    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);

    public static List<object[]> List() {
        var r = new List<object[]>();
        EnumWindows((h, lp) => {
            if (IsWindowVisible(h)) {
                var sb = new StringBuilder(1024);
                GetWindowText(h, sb, 1024);
                var t = sb.ToString();
                if (!string.IsNullOrWhiteSpace(t)) {
                    uint pid; GetWindowThreadProcessId(h, out pid);
                    r.Add(new object[] { (long)h, (int)pid, t });
                }
            }
            return true;
        }, IntPtr.Zero);
        return r;
    }
}
"@
$wins = [WinEnum]::List()
$wins | ForEach-Object {
    $p = Get-Process -Id $_[1] -ErrorAction SilentlyContinue
    [pscustomobject]@{
        MainWindowHandle = $_[0]
        Id = $_[1]
        ProcessName = if ($p) { $p.ProcessName } else { '' }
        MainWindowTitle = $_[2]
    }
} | ConvertTo-Json -Depth 3
'''
    result = run_powershell(script, timeout_seconds=10.0)
    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=f"window_list failed: {result.stderr or result.stdout}")
    rows = parse_window_rows(result.stdout)
    filtered: List[Dict[str, Any]] = []
    process_filter_lower = process_filter.strip().lower()
    title_filter_lower = title_filter.strip().lower()
    for item in rows:
        process_name = str(item.get("process") or "").lower()
        title = str(item.get("title") or "").lower()
        if process_filter_lower and process_filter_lower not in process_name:
            continue
        if title_filter_lower and title_filter_lower not in title:
            continue
        filtered.append(item)
    return filtered


def get_foreground_window_windows() -> Dict[str, Any]:
    script = r'''
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class ForegroundWindowReader {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
  public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int maxCount);
  [DllImport("user32.dll", SetLastError=true)]
  public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);
}
"@
$handle = [ForegroundWindowReader]::GetForegroundWindow()
$builder = New-Object System.Text.StringBuilder 1024
[void][ForegroundWindowReader]::GetWindowText($handle, $builder, $builder.Capacity)
$winPid = [uint32]0   # never $pid: PowerShell's own read-only $PID (10bg CAP2 C1)
[void][ForegroundWindowReader]::GetWindowThreadProcessId($handle, [ref]$winPid)
$proc = Get-Process -Id $winPid -ErrorAction SilentlyContinue
[pscustomobject]@{
  title = $builder.ToString()
  pid = $winPid
  process = if ($proc) { $proc.ProcessName } else { '' }
  window_handle = [int64]$handle
} | ConvertTo-Json -Depth 3
'''
    result = run_powershell(script, timeout_seconds=10.0)
    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=f"active window read failed: {result.stderr or result.stdout}")
    parsed = parse_json_output(result.stdout)
    if not isinstance(parsed, dict):
        return {"title": "", "process": "", "pid": 0, "window_handle": 0}
    return {
        "title": str(parsed.get("title") or "").strip(),
        "process": str(parsed.get("process") or "").strip(),
        "pid": int(parsed.get("pid") or 0),
        "window_handle": int(parsed.get("window_handle") or 0),
    }


def focus_window_windows(pid: Optional[int], title: str, process_name: str) -> Dict[str, Any]:
    safe_title = title.replace("'", "''")
    safe_process = process_name.replace("'", "''")
    pid_expr = str(int(pid)) if pid else "$null"
    # Uses both Get-Process (for GUI apps) and EnumWindows (for console apps
    # like cmd.exe/powershell.exe whose MainWindowHandle is 0 in Get-Process).
    script = rf'''
param()
Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class WindowActivator {{
  public delegate bool EnumWinProc(IntPtr h, IntPtr lp);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWinProc cb, IntPtr lp);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)]
  public static extern int GetWindowText(IntPtr h, StringBuilder sb, int max);
  [DllImport("user32.dll")]
  public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  public static List<object[]> List() {{
      var r = new List<object[]>();
      EnumWindows((h, lp) => {{
          if (IsWindowVisible(h)) {{
              var sb = new StringBuilder(1024);
              GetWindowText(h, sb, 1024);
              var t = sb.ToString();
              if (!string.IsNullOrWhiteSpace(t)) {{
                  uint pid; GetWindowThreadProcessId(h, out pid);
                  r.Add(new object[] {{ (long)h, (int)pid, t }});
              }}
          }}
          return true;
      }}, IntPtr.Zero);
      return r;
  }}
}}
"@

$wantPid = {pid_expr}   # never $pid: PowerShell's own read-only $PID
$title = '{safe_title}'
$processName = '{safe_process}'
$targetHandle = [IntPtr]::Zero
$targetPid = 0
$targetTitle = ''
$targetProcess = ''

# Strategy 1: Get-Process by PID (works for GUI apps)
if ($wantPid) {{
  $proc = Get-Process -Id $wantPid -ErrorAction SilentlyContinue
  if ($proc -and $proc.MainWindowHandle -ne 0) {{
    $targetHandle = [intptr]$proc.MainWindowHandle
    $targetPid = $proc.Id
    $targetTitle = $proc.MainWindowTitle
    $targetProcess = $proc.ProcessName
  }}
}}

# Strategy 2: Get-Process by title (GUI apps)
if ($targetHandle -eq [IntPtr]::Zero -and $title) {{
  $proc = Get-Process | Where-Object {{ $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -like "*{safe_title}*" }} | Select-Object -First 1
  if ($proc) {{
    $targetHandle = [intptr]$proc.MainWindowHandle
    $targetPid = $proc.Id
    $targetTitle = $proc.MainWindowTitle
    $targetProcess = $proc.ProcessName
  }}
}}

# Strategy 3: Get-Process by process name (GUI apps)
if ($targetHandle -eq [IntPtr]::Zero -and $processName) {{
  $proc = Get-Process -Name $processName -ErrorAction SilentlyContinue | Where-Object {{ $_.MainWindowHandle -ne 0 }} | Select-Object -First 1
  if ($proc) {{
    $targetHandle = [intptr]$proc.MainWindowHandle
    $targetPid = $proc.Id
    $targetTitle = $proc.MainWindowTitle
    $targetProcess = $proc.ProcessName
  }}
}}

# Strategy 4: EnumWindows fallback (finds console windows like cmd.exe)
if ($targetHandle -eq [IntPtr]::Zero) {{
  $wins = [WindowActivator]::List()
  foreach ($w in $wins) {{
    $wTitle = [string]$w[2]
    $wTitleLower = $wTitle.ToLower()
    $match = $false
    if ($title -and $wTitleLower.Contains($title.ToLower())) {{ $match = $true }}
    if (-not $match -and $processName) {{
      $p = Get-Process -Id $w[1] -ErrorAction SilentlyContinue
      if ($p -and $p.ProcessName.ToLower().Contains($processName.ToLower())) {{ $match = $true }}
    }}
    if ($match) {{
      $targetHandle = [intptr]$w[0]
      $targetPid = $w[1]
      $targetTitle = $wTitle
      $p2 = Get-Process -Id $w[1] -ErrorAction SilentlyContinue
      $targetProcess = if ($p2) {{ $p2.ProcessName }} else {{ '' }}
      break
    }}
  }}
}}

if ($targetHandle -eq [IntPtr]::Zero) {{
  throw 'window not found'
}}
[WindowActivator]::ShowWindowAsync($targetHandle, 9) | Out-Null
Start-Sleep -Milliseconds 120
$wshell = New-Object -ComObject WScript.Shell
[void]$wshell.AppActivate($targetPid)
[WindowActivator]::SetForegroundWindow($targetHandle) | Out-Null
[pscustomobject]@{{
  pid = $targetPid
  process = $targetProcess
  title = $targetTitle
  window_handle = [int64]$targetHandle
}} | ConvertTo-Json -Depth 3
'''
    result = run_powershell(script, timeout_seconds=10.0)
    if result.returncode != 0:
        raise HTTPException(status_code=404, detail=f"window_focus failed: {result.stderr or result.stdout}")
    parsed = parse_json_output(result.stdout)
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=500, detail="window_focus returned invalid payload")
    return {
        "ok": True,
        "pid": int(parsed.get("pid") or 0),
        "process": str(parsed.get("process") or "").strip(),
        "title": str(parsed.get("title") or "").strip(),
        "window_handle": int(parsed.get("window_handle") or 0),
    }


def get_window_bounds_windows(window_handle: int) -> Dict[str, Any]:
    if not window_handle:
        raise HTTPException(status_code=400, detail="window_bounds requires a non-zero window_handle")
    script = rf'''
Add-Type @"
using System;
using System.Runtime.InteropServices;
public struct RECT {{ public int Left; public int Top; public int Right; public int Bottom; }}
public static class WindowRectReader {{
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
}}
"@
$rect = New-Object RECT
$ok = [WindowRectReader]::GetWindowRect([intptr]{int(window_handle)}, [ref]$rect)
if (-not $ok) {{ throw 'GetWindowRect failed' }}
[pscustomobject]@{{
  left = $rect.Left
  top = $rect.Top
  right = $rect.Right
  bottom = $rect.Bottom
  width = ($rect.Right - $rect.Left)
  height = ($rect.Bottom - $rect.Top)
}} | ConvertTo-Json -Depth 3
'''
    result = run_powershell(script, timeout_seconds=10.0)
    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=f"window_bounds failed: {result.stderr or result.stdout}")
    parsed = parse_json_output(result.stdout)
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=500, detail="window_bounds returned invalid payload")
    return {key: int(parsed.get(key) or 0) for key in ("left", "top", "right", "bottom", "width", "height")}


def list_processes(process_filter: str = "") -> List[Dict[str, Any]]:
    if running_on_windows():
        result = run_powershell(
            "Get-Process | Select-Object Id, ProcessName, MainWindowTitle | ConvertTo-Json -Depth 3",
            timeout_seconds=10.0,
        )
        if result.returncode != 0:
            raise HTTPException(status_code=500, detail=f"process_list failed: {result.stderr or result.stdout}")
        parsed = parse_json_output(result.stdout)
        if isinstance(parsed, dict):
            parsed = [parsed]
        if not isinstance(parsed, list):
            return []
        filter_lower = process_filter.strip().lower()
        rows: List[Dict[str, Any]] = []
        for item in parsed:
            if not isinstance(item, dict):
                continue
            process_name = str(item.get("ProcessName") or "").strip()
            if filter_lower and filter_lower not in process_name.lower():
                continue
            rows.append(
                {
                    "pid": int(item.get("Id") or 0),
                    "name": process_name,
                    "title": str(item.get("MainWindowTitle") or "").strip(),
                }
            )
        return rows

    result = run_process(["ps", "-eo", "pid=,comm="], timeout_seconds=10.0)
    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=f"process_list failed: {result.stderr or result.stdout}")
    filter_lower = process_filter.strip().lower()
    rows = []
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 1)
        if len(parts) != 2:
            continue
        pid_text, name = parts
        if filter_lower and filter_lower not in name.lower():
            continue
        rows.append({"pid": int(pid_text), "name": name, "title": ""})
    return rows


def discover_launch_targets(query: str = "", limit: int = 24) -> List[Dict[str, Any]]:
    normalized_query = str(query or "").strip().lower()
    safe_limit = max(1, min(int(limit or 24), 100))
    candidates: List[Dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add_candidate(candidate: Dict[str, Any]) -> None:
        if not isinstance(candidate, dict):
            return
        candidate_type = str(candidate.get("type") or "unknown").strip().lower() or "unknown"
        candidate_value = str(
            candidate.get("launch_value")
            or candidate.get("path")
            or candidate.get("title")
            or candidate.get("label")
            or candidate.get("process")
            or ""
        ).strip()
        key = (candidate_type, candidate_value.lower())
        if not candidate_value or key in seen:
            return
        seen.add(key)
        candidates.append(candidate)

    if running_on_windows():
        safe_query = normalized_query.replace("'", "''")
        script = rf'''
$query = '{safe_query}'
$limit = {safe_limit}
$items = New-Object System.Collections.Generic.List[object]

function Add-Candidate($type, $label, $launchValue, $confidence, $evidence, $extra) {{
  if ([string]::IsNullOrWhiteSpace($launchValue) -and [string]::IsNullOrWhiteSpace($label)) {{ return }}
  $row = [ordered]@{{
    type = $type
    label = $label
    launch_value = $launchValue
    confidence = [double]$confidence
    evidence_source = $evidence
  }}
  if ($extra -is [hashtable]) {{
    foreach ($key in $extra.Keys) {{ $row[$key] = $extra[$key] }}
  }}
  $items.Add([pscustomobject]$row) | Out-Null
}}

$roots = @(
  [Environment]::GetFolderPath('Desktop'),
  "$env:PUBLIC\Desktop",
  "$env:APPDATA\Microsoft\Windows\Start Menu\Programs",
  "$env:ProgramData\Microsoft\Windows\Start Menu\Programs"
) | Where-Object {{ $_ -and (Test-Path $_) }}

try {{ $wshell = New-Object -ComObject WScript.Shell }} catch {{ $wshell = $null }}
if ($wshell) {{
  foreach ($root in $roots) {{
    Get-ChildItem -Path $root -Recurse -File -Include *.lnk -ErrorAction SilentlyContinue |
      Select-Object -First ($limit * 3) |
      ForEach-Object {{
        $name = $_.BaseName
        $full = $_.FullName
        if ($query) {{
          $hay = ($name + ' ' + $full).ToLowerInvariant()
          if ($hay -notlike "*$query*") {{ return }}
        }}
        try {{
          $shortcut = $wshell.CreateShortcut($full)
          $targetPath = [string]$shortcut.TargetPath
          Add-Candidate 'shortcut' $name ($targetPath -or $full) 0.86 'shortcut_index' @{{
            path = $full
            target_path = $targetPath
          }}
        }} catch {{}}
      }}
  }}
}}

if ($query) {{
  Get-Command "$query*" -CommandType Application -ErrorAction SilentlyContinue |
    Select-Object -First $limit |
    ForEach-Object {{
      Add-Candidate 'exe' $_.Name $_.Source 0.78 'path_executable' @{{ path = $_.Source }}
    }}

  try {{
    Get-StartApps |
      Where-Object {{ $_.Name -like "*$query*" -or $_.AppID -like "*$query*" }} |
      Select-Object -First $limit |
      ForEach-Object {{
        Add-Candidate 'uwp_app' $_.Name $_.AppID 0.74 'startapps' @{{ app_id = $_.AppID }}
      }}
  }} catch {{}}
}}

$processes = Get-Process -ErrorAction SilentlyContinue |
  Select-Object Id, ProcessName, MainWindowTitle, MainWindowHandle |
  ForEach-Object {{
    if ($query) {{
      $hay = (([string]$_.ProcessName) + ' ' + ([string]$_.MainWindowTitle)).ToLowerInvariant()
      if ($hay -notlike "*$query*") {{ return }}
    }}
    if ($_.MainWindowHandle -ne 0 -or -not [string]::IsNullOrWhiteSpace($_.ProcessName)) {{
      Add-Candidate 'process' $_.ProcessName $_.ProcessName 0.68 'running_process' @{{
        pid = $_.Id
        process = $_.ProcessName
        title = $_.MainWindowTitle
        window_handle = $_.MainWindowHandle
      }}
    }}
    if ($_.MainWindowHandle -ne 0 -and -not [string]::IsNullOrWhiteSpace($_.MainWindowTitle)) {{
      Add-Candidate 'window' $_.MainWindowTitle $_.ProcessName 0.82 'open_window' @{{
        pid = $_.Id
        process = $_.ProcessName
        title = $_.MainWindowTitle
        window_handle = $_.MainWindowHandle
      }}
    }}
  }}

$items | Select-Object -First $limit | ConvertTo-Json -Depth 6
'''
        result = run_powershell(script, timeout_seconds=18.0)
        if result.returncode == 0:
            parsed = parse_json_output(result.stdout)
            if isinstance(parsed, dict):
                parsed = [parsed]
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict):
                        add_candidate(dict(item))

    if not candidates and normalized_query and shutil.which(normalized_query):
        add_candidate(
            {
                "type": "exe",
                "label": normalized_query,
                "launch_value": shutil.which(normalized_query) or normalized_query,
                "path": shutil.which(normalized_query) or normalized_query,
                "confidence": 0.7,
                "evidence_source": "which",
            }
        )

    process_filter = normalized_query
    for item in list_processes(process_filter)[:safe_limit]:
        if not isinstance(item, dict):
            continue
        add_candidate(
            {
                "type": "process",
                "label": str(item.get("name") or "process").strip(),
                "launch_value": str(item.get("name") or "").strip(),
                "process": str(item.get("name") or "").strip(),
                "pid": int(item.get("pid") or 0),
                "title": str(item.get("title") or "").strip(),
                "confidence": 0.64,
                "evidence_source": "process_list",
            }
        )

    try:
        window_rows = PLATFORM_BACKEND.list_windows(process_filter=normalized_query, title_filter=normalized_query)[:safe_limit]
    except Exception:
        window_rows = []
    for item in window_rows:
        if not isinstance(item, dict):
            continue
        add_candidate(
            {
                "type": "window",
                "label": str(item.get("title") or item.get("process") or "window").strip(),
                "launch_value": str(item.get("process") or "").strip(),
                "process": str(item.get("process") or "").strip(),
                "pid": int(item.get("pid") or 0),
                "title": str(item.get("title") or "").strip(),
                "window_handle": int(item.get("window_handle") or 0),
                "confidence": 0.84,
                "evidence_source": "window_list",
            }
        )

    return candidates[:safe_limit]


def build_world_state(
    query: str = "",
    *,
    include_targets: bool = True,
    include_clipboard: bool = False,
    include_text: bool = False,
    limit: int = 20,
) -> Dict[str, Any]:
    safe_limit = max(1, min(int(limit or 20), 100))
    active_window = PLATFORM_BACKEND.get_foreground_window()
    try:
        visible_windows = PLATFORM_BACKEND.list_windows(process_filter="", title_filter="")[:safe_limit]
    except Exception:
        visible_windows = []
    processes = list_processes("")[:safe_limit]
    clipboard_state: Dict[str, Any] = {"available": False}
    if include_clipboard:
        try:
            clipboard_state = {"available": True, **clipboard_read_text()}
        except HTTPException as exc:
            clipboard_state = {"available": False, "error": str(exc.detail)}

    active_text: Dict[str, Any] = {}
    if include_text:
        try:
            active_text = handle_active_window_read({"capture_text": True, "restore_clipboard": True})
        except HTTPException as exc:
            active_text = {"ok": False, "error": str(exc.detail)}

    discovered_targets = discover_launch_targets(query=query, limit=safe_limit) if include_targets else []
    browser_sessions: List[Dict[str, Any]] = []
    with BROWSER_SESSION_LOCK:
        for session in list(BROWSER_SESSIONS.values())[:safe_limit]:
            if not isinstance(session, dict):
                continue
            browser_sessions.append(
                {
                    "session_id": str(session.get("session_id") or "").strip(),
                    "browser": str(session.get("browser") or "http-fetch").strip(),
                    "last_url": str(session.get("last_url") or "").strip(),
                    "history_length": len(session.get("history") or []),
                }
            )

    return {
        "ok": True,
        "query": str(query or "").strip(),
        "active_window": active_window,
        "visible_windows": visible_windows,
        "running_processes": processes,
        "clipboard": clipboard_state,
        "active_window_readback": active_text,
        "discovered_targets": discovered_targets,
        "browser_sessions": browser_sessions,
    }


READABLE_MAX_CHARS = 40_000   # 11et.5: mode "readable" is the page's own words, not a 12-line preview
MAIN_TEXT_MIN_CHARS = 400     # 11fo: less is a sidebar card or a byline, not the page's content


def _joined(chunks: List[str]) -> str:
    out: List[str] = []
    for chunk in chunks:
        if not out or out[-1] != chunk:
            out.append(chunk)
    return "\n".join(out)


def page_main_text(parser: "BrowserDocumentParser") -> str:
    """11fo (run 561): the page's content without its menus -- the <article> (a README, a post, a story), else the
    <main>, else '' (the caller keeps the whole page). GitHub's repository page read as "Sign in, Products, Copilot,
    Actions": three thousand characters of navigation before the README."""
    for chunks in (parser.article_chunks, parser.main_chunks):
        text = _joined(chunks)
        if len(text) >= MAIN_TEXT_MIN_CHARS:
            return text[:READABLE_MAX_CHARS]
    return ""


def extract_browser_document(html_text: str, base_url: str) -> Dict[str, Any]:
    parser = BrowserDocumentParser()
    parser.feed(html_text or "")
    normalized_links: List[Dict[str, str]] = []
    seen_links: set[str] = set()
    for item in parser.links:
        href = str(item.get("href") or "").strip()
        if not href:
            continue
        absolute_href = urljoin(base_url, href)
        if absolute_href in seen_links:
            continue
        seen_links.add(absolute_href)
        normalized_links.append({"href": absolute_href, "text": str(item.get("text") or "").strip()})
        if len(normalized_links) >= 12:
            break
    text_items: List[str] = []
    seen_text: set[str] = set()
    for chunk in parser.text_chunks:
        normalized = sanitize_text_for_preview(chunk, limit=280)
        if not normalized or normalized in seen_text:
            continue
        seen_text.add(normalized)
        text_items.append(normalized)
        if len(text_items) >= 40:
            break
    main_text = page_main_text(parser)
    return {
        "title": parser.title,
        "headings": parser.headings[:8],
        "links": normalized_links,
        "text_items": text_items,
        "text": "\n".join(text_items[:12]),
        "main_text": main_text,
        # the page's own words: its content when it marks one (title first), else the whole page
        "readable": ((parser.title + "\n" if parser.title else "") + main_text)[:READABLE_MAX_CHARS] if main_text
                    else _joined(parser.text_chunks)[:READABLE_MAX_CHARS],
    }


def normalize_result_url(url: str) -> str:
    """Re-encode characters that the DuckDuckGo redirect decodes (spaces, quotes...) so the URL is valid
    when rendered as a markdown link. Existing %xx escapes are preserved."""
    from urllib.parse import quote
    value = str(url or "").strip()
    if not value:
        return value
    return quote(value, safe=":/?&=#%+@;,$!*'()[]~-._")


def extract_search_results_from_html(html: str) -> List[Dict[str, str]]:
    """Extract structured search results from a DuckDuckGo HTML search page.
    Returns list of {title, url, snippet}."""
    from html import unescape as html_unescape
    results: List[Dict[str, str]] = []
    _strip_tags = re.compile(r"<[^>]+>")
    # DuckDuckGo HTML result titles: <a class="result__a" href="URL">TITLE</a>
    title_iter = re.finditer(
        r'<a\s[^>]*class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
        html, re.DOTALL | re.IGNORECASE,
    )
    snippet_iter = re.finditer(
        r'<a\s[^>]*class="result__snippet"[^>]*>(.*?)</a>',
        html, re.DOTALL | re.IGNORECASE,
    )
    snippet_list = [m.group(1) for m in snippet_iter]
    for idx, m in enumerate(title_iter):
        if idx >= 10:
            break
        raw_url = m.group(1).strip()
        title = html_unescape(_strip_tags.sub("", m.group(2))).strip()
        snippet = ""
        if idx < len(snippet_list):
            snippet = html_unescape(_strip_tags.sub("", snippet_list[idx])).strip()
        # Resolve DuckDuckGo redirect URLs
        if "duckduckgo.com/l/?" in raw_url:
            scheme_url = raw_url if raw_url.startswith("http") else ("https:" + raw_url)
            qs = parse_qs(urlparse(scheme_url).query)
            if "uddg" in qs:
                raw_url = unquote(qs["uddg"][0])
        # Skip DuckDuckGo ad results (y.js redirects)
        if "duckduckgo.com/y.js" in raw_url or "duckduckgo.com" in raw_url:
            continue
        if title and raw_url:
            results.append({"title": title, "url": normalize_result_url(raw_url), "snippet": snippet})
    if results:
        return results

    # Bing (the fallback engine when DuckDuckGo throttles). Its results are <li class="b_algo"> with
    # the link in an <h2>. Without this the generic link scrape returned Bing's own chrome -- "Skip to
    # content", "Images", "Maps" -- as if they were search results (2026-09-10).
    for idx, block in enumerate(re.finditer(r'<li[^>]*class="[^"]*b_algo[^"]*"[^>]*>(.*?)</li>',
                                            html, re.DOTALL | re.IGNORECASE)):
        if idx >= 10:
            break
        chunk = block.group(1)
        link = re.search(r'<h2[^>]*>\s*<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>', chunk, re.DOTALL | re.IGNORECASE)
        if not link:
            continue
        url = html_unescape(link.group(1).strip())
        title = html_unescape(_strip_tags.sub("", link.group(2))).strip()
        snip = re.search(r'<p[^>]*>(.*?)</p>', chunk, re.DOTALL | re.IGNORECASE)
        snippet = html_unescape(_strip_tags.sub("", snip.group(1))).strip() if snip else ""
        url = resolve_engine_redirect(url)
        if title and url.startswith("http") and not is_search_engine_chrome(url):
            results.append({"title": title, "url": normalize_result_url(url), "snippet": snippet})
    if results:
        return results

    # Yahoo (11dn: the third engine a long task takes turns with). Each result is a div with class algo-sr; its link goes
    # through r.search.yahoo.com with the real address after /RU= (URL-encoded, up to /RK=).
    for block in re.split(r'<div[^>]*class="[^"]*\balgo-sr\b', html, flags=re.IGNORECASE)[1:11]:
        link = re.search(r'<a\s[^>]*href="([^"]+)"', block, re.IGNORECASE)
        head = re.search(r"<h3[^>]*>(.*?)</h3>", block, re.DOTALL | re.IGNORECASE)
        if not link or not head:
            continue
        url = html_unescape(link.group(1).strip())
        if "/RU=" in url:
            url = unquote(url.split("/RU=", 1)[1].split("/RK=", 1)[0])
        title = re.sub(r"\s+", " ", html_unescape(_strip_tags.sub(" ", head.group(1)))).strip()
        snip = re.search(r'<div class="compText[^"]*"[^>]*>(.*?)</div>', block, re.DOTALL | re.IGNORECASE)
        snippet = re.sub(r"\s+", " ", html_unescape(_strip_tags.sub(" ", snip.group(1)))).strip() if snip else ""
        if title and url.startswith("http") and not is_search_engine_chrome(url):
            results.append({"title": title, "url": normalize_result_url(url), "snippet": snippet})
    return results


# A link to the engine's own machinery is never a search result. Bing's nav and its /ck/a? tracking
# redirects were being reported as the answer when the real parser found nothing.
_ENGINE_HOSTS = ("duckduckgo.com", "google.com", "bing.com", "microsoft.com", "msn.com", "yahoo.com")


def resolve_engine_redirect(url: str) -> str:
    """Bing wraps EVERY result in https://www.bing.com/ck/a?...&u=a1<base64 of the real url>, so a
    filter that drops bing.com links drops the results themselves -- which is exactly what happened
    the first time (2026-09-10). Decode the destination before judging the host."""
    low = str(url or "").lower()
    if "bing.com/ck/a" not in low:
        return url
    encoded = (parse_qs(urlparse(url).query).get("u") or [""])[0]
    if encoded[:2].lower() == "a1":          # Bing's own one-byte scheme marker
        encoded = encoded[2:]
    if not encoded:
        return url
    try:
        decoded = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8", "replace")
    except Exception:  # pylint: disable=broad-except
        return url
    if decoded.startswith("http"):
        return decoded
    return urljoin("https://www.bing.com", decoded) if decoded.startswith("/") else url


def is_search_engine_chrome(url: str) -> bool:
    low = str(url or "").lower()
    if not low.startswith("http"):
        return True
    host = urlparse(low).netloc
    return any(host == h or host.endswith("." + h) for h in _ENGINE_HOSTS)


# ---------------------------------------------------------------------------
#  Playwright lifecycle helpers
# ---------------------------------------------------------------------------
# --- Playwright thread affinity -------------------------------------------------------------------
# Playwright's SYNC api pins its greenlet dispatcher to the thread that created the objects. FastAPI runs
# sync endpoints on anyio worker threads - a different one per request, and they get recycled. So the first
# browser_session_open succeeded, its worker thread later exited, and every call after that died with
#   greenlet.error: cannot switch to a different thread (which happens to have exited)
# which surfaced as an opaque HTTP 500 and looked like a browser problem. Every Playwright touch now runs on
# ONE dedicated thread that lives as long as the process.
_PW_THREAD_PREFIX = "openfist-playwright"
_PW_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix=_PW_THREAD_PREFIX)
PLAYWRIGHT_CALL_TIMEOUT_SECONDS = max(30, int(os.getenv("OPENFIST_PLAYWRIGHT_CALL_TIMEOUT_SECONDS", "240") or 240))


def _on_playwright_thread() -> bool:
    return threading.current_thread().name.startswith(_PW_THREAD_PREFIX)


def run_on_playwright_thread(fn, *args, **kwargs):
    """Execute fn on the single Playwright thread. Nested calls (session_open -> navigate) run inline so
    they cannot deadlock on the one-worker executor."""
    if _on_playwright_thread():
        return fn(*args, **kwargs)
    future = _PW_EXECUTOR.submit(contextvars.copy_context().run, fn, *args, **kwargs)   # 11cg: the owner's request rides along
    try:
        return future.result(timeout=PLAYWRIGHT_CALL_TIMEOUT_SECONDS)
    except FuturesTimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail=(
                f"browser operation timed out after {PLAYWRIGHT_CALL_TIMEOUT_SECONDS}s. The Playwright thread is "
                "busy or wedged; restart the host-control agent if this repeats."
            ),
        ) from exc


PLAYWRIGHT_INSTANCE = None  # singleton playwright context manager
PLAYWRIGHT_BROWSER: Optional[Any] = None  # shared Browser instance (ephemeral mode)
# Persistent context shares cookies/logins across sessions.
# Only one persistent context can exist per user-data-dir, so we cache it here.
PLAYWRIGHT_PERSISTENT_CONTEXT: Optional[Any] = None
# 11et.10: the mode the persistent context was LAUNCHED in. A request for a visible browser reopens a hidden one: a
# store's search page that walls off a headless browser reads in a visible one (eBay, 2026-11-29: 169 characters of
# "Something went wrong" headless, 31,622 characters and 119 prices visible).
PLAYWRIGHT_PERSISTENT_HEADLESS: bool = False

# Engine-specific user-agent strings so sites see a plausible UA for the engine.
_ENGINE_USER_AGENTS = {
    "firefox": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) "
        "Gecko/20100101 Firefox/131.0"
    ),
    "chromium": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "webkit": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.0 Safari/605.1.15"
    ),
}


def _get_browser_user_agent() -> str:
    """Return the user-agent string matching OPENFIST_BROWSER_ENGINE."""
    return _ENGINE_USER_AGENTS.get(OPENFIST_BROWSER_ENGINE, _ENGINE_USER_AGENTS["firefox"])


def _get_pw_browser_type(pw: Any) -> Any:
    """Return the Playwright BrowserType for the configured engine."""
    return getattr(pw, OPENFIST_BROWSER_ENGINE)


def _use_persistent_profile() -> bool:
    """Whether we should use a persistent browser profile."""
    return bool(BROWSER_PROFILE_DIR)


def _ensure_playwright_instance():
    global PLAYWRIGHT_INSTANCE  # noqa: PLW0603
    if not PLAYWRIGHT_AVAILABLE:
        raise HTTPException(status_code=501, detail=f"Playwright is not installed. Run: pip install playwright && python -m playwright install {OPENFIST_BROWSER_ENGINE}")
    if PLAYWRIGHT_INSTANCE is None:
        PLAYWRIGHT_INSTANCE = sync_playwright().start()
    return PLAYWRIGHT_INSTANCE


def _ensure_playwright_browser(headless: bool = False) -> "Browser":
    """Lazily start a Playwright browser (ephemeral mode — no profile)."""
    global PLAYWRIGHT_BROWSER  # noqa: PLW0603
    pw = _ensure_playwright_instance()
    if PLAYWRIGHT_BROWSER is None or not PLAYWRIGHT_BROWSER.is_connected():
        bt = _get_pw_browser_type(pw)
        PLAYWRIGHT_BROWSER = bt.launch(headless=headless)
    return PLAYWRIGHT_BROWSER


def _invalidate_persistent_context():
    """Force-close and discard the cached persistent context."""
    global PLAYWRIGHT_PERSISTENT_CONTEXT  # noqa: PLW0603
    if PLAYWRIGHT_PERSISTENT_CONTEXT is not None:
        try:
            PLAYWRIGHT_PERSISTENT_CONTEXT.close()
        except Exception:  # pylint: disable=broad-except
            pass
        PLAYWRIGHT_PERSISTENT_CONTEXT = None


# Chromium refuses to share a user-data-dir. A leftover process, or a lock file from one that was
# killed rather than closed, makes launch_persistent_context start the browser and have it exit
# immediately -- "TargetClosedError: Target page, context or browser has been closed", printed right
# after "<launched> pid=...". Seen 2026-09-05: EVERY browser_session_open answered HTTP 500,
# permanently, because the profile was wedged and nothing ever tried anything else.
_CHROMIUM_PROFILE_LOCKS = ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile")


def _clear_stale_profile_locks(profile_dir: str) -> List[str]:
    """Remove Chromium's singleton locks. Safe: a healthy launch recreates them."""
    cleared: List[str] = []
    for name in _CHROMIUM_PROFILE_LOCKS:
        target = os.path.join(profile_dir, name)
        try:
            if os.path.lexists(target):
                os.remove(target)
                cleared.append(name)
        except OSError:
            pass          # still held by a live process; the fallback below covers that
    return cleared


def _persistent_kwargs(headless: bool, user_data_dir: str, channel: str, profile_directory: str,
                       executable_path: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "user_data_dir": user_data_dir,
        "headless": headless,
        "viewport": {"width": 1280, "height": 900},
    }
    args: List[str] = []
    # Chromium-specific stealth flag (ignored by Firefox / WebKit)
    if OPENFIST_BROWSER_ENGINE == "chromium":
        args.append("--disable-blink-features=AutomationControlled")
        out["ignore_default_args"] = ["--enable-automation"]
    if profile_directory:
        # Select a sub-profile inside a real User-Data dir (e.g. "Default", "Profile 4") -- 11y.
        args.append("--profile-directory=" + profile_directory)
    if args:
        out["args"] = args
    if channel:
        # A real installed browser via its channel (Chrome/Edge, 11w): its own user agent, never a
        # forged one -- a UA that disagrees with the client hints is one of the things Google refuses.
        out["channel"] = channel
    elif executable_path:
        # A real installed browser with no Playwright channel (Brave / another Chromium build, 11z).
        out["executable_path"] = executable_path
    else:
        # OpenFist's own bundled Chromium: give it a real user agent so sites do not see "HeadlessChrome".
        out["user_agent"] = _get_browser_user_agent()
    return out


def _launch_persistent_context(headless: bool = False) -> "BrowserContext":
    """Open the persistent profile, and never let a wedged one become a permanent failure.

    11y: when the owner has asked OpenFist to drive his REAL browser profile (his own logins), try
    that first. His profile is his -- if the browser is open the profile is locked, and the right
    move is to fall back to the isolated profile and say why, never to clear his locks or fight his
    running browser. The isolated path keeps its original self-healing (clear stale locks, then a
    recovery sibling)."""
    global PLAYWRIGHT_PERSISTENT_CONTEXT, BROWSER_PROFILE_FALLBACK_REASON, _ACTIVE_BROWSER_CHOICE, PLAYWRIGHT_PERSISTENT_HEADLESS  # noqa: PLW0603
    PLAYWRIGHT_PERSISTENT_HEADLESS = bool(headless)
    pw = _ensure_playwright_instance()
    bt = _get_pw_browser_type(pw)
    spec = resolve_browser_profile()          # fresh: picks up a Settings change without a restart
    _ACTIVE_BROWSER_CHOICE = _browser_choice_from_env()
    iso_dir = str(spec.get("user_data_dir") or "") if spec.get("kind") == "isolated" else _isolated_profile_dir(resolve_browser_target()["id"])

    if spec.get("kind") == "real":
        real_dir = str(spec.get("user_data_dir") or "")
        try:
            os.makedirs(real_dir, exist_ok=True)
        except OSError:
            pass
        try:
            PLAYWRIGHT_PERSISTENT_CONTEXT = bt.launch_persistent_context(
                **_persistent_kwargs(headless, real_dir, str(spec.get("channel") or ""),
                                     str(spec.get("profile_directory") or ""), str(spec.get("executable_path") or "")))
            BROWSER_PROFILE_FALLBACK_REASON = ""
            print("[host-control] browser: " + str(spec.get("label")) + " on " + real_dir, flush=True)
            return PLAYWRIGHT_PERSISTENT_CONTEXT
        except Exception as real_error:  # pylint: disable=broad-except
            BROWSER_PROFILE_FALLBACK_REASON = (
                str(spec.get("label")) + " could not be opened -- if that browser is running, "
                "close it so OpenFist can use your logins (" + str(real_error)[:140] + ")")
            print("[host-control] " + BROWSER_PROFILE_FALLBACK_REASON
                  + " -- using the isolated OpenFist profile this time", flush=True)
            # fall through to the isolated profile so the task still runs

    if iso_dir:
        os.makedirs(iso_dir, exist_ok=True)
    _iso_channel = str(spec.get("channel") or "")
    _iso_exe = str(spec.get("executable_path") or "")
    _iso_label = str(spec.get("label") or BROWSER_CHANNEL_LABEL)

    def _kwargs(user_data_dir: str) -> Dict[str, Any]:
        return _persistent_kwargs(headless, user_data_dir, _iso_channel, "", _iso_exe)

    # rebind the isolated dir the recovery code below uses
    _ISO = iso_dir or BROWSER_PROFILE_DIR
    try:
        PLAYWRIGHT_PERSISTENT_CONTEXT = bt.launch_persistent_context(**_kwargs(_ISO))
        print("[host-control] browser: " + _iso_label + " on profile " + _ISO, flush=True)
        return PLAYWRIGHT_PERSISTENT_CONTEXT
    except Exception as first_error:  # pylint: disable=broad-except
        print("[host-control] browser profile failed to open: " + str(first_error)[:300], flush=True)

    # Attempt 2: drop the singleton locks and retry the SAME profile. This is the common case -- a
    # browser that was killed rather than closed -- and it keeps his saved logins.
    cleared = _clear_stale_profile_locks(_ISO)
    if cleared:
        print("[host-control] cleared stale profile locks: " + ", ".join(cleared), flush=True)
        try:
            PLAYWRIGHT_PERSISTENT_CONTEXT = bt.launch_persistent_context(**_kwargs(_ISO))
            return PLAYWRIGHT_PERSISTENT_CONTEXT
        except Exception as second_error:  # pylint: disable=broad-except
            print("[host-control] still wedged after clearing locks: " + str(second_error)[:300], flush=True)

    # Attempt 3: a sibling profile. A working browser without the saved logins beats a hard 500, and
    # the log names the profile in use, so this is never a silent substitution.
    fallback_dir = _ISO.rstrip("\\/") + "-recovery"
    os.makedirs(fallback_dir, exist_ok=True)
    print("[host-control] falling back to a recovery profile at " + fallback_dir
          + " -- saved logins are NOT in this one. Close every chrome.exe using the original "
            "profile, or delete it, to go back.", flush=True)
    PLAYWRIGHT_PERSISTENT_CONTEXT = bt.launch_persistent_context(**_kwargs(fallback_dir))
    return PLAYWRIGHT_PERSISTENT_CONTEXT


def _ensure_persistent_context(headless: bool = False) -> "BrowserContext":
    """Lazily open (or reuse) a persistent browser context bound to a stable profile dir.

    Playwright manages its own cookies / local-storage in this directory.
    The first session is a fresh browser; once the user logs in (e.g. Gmail),
    the auth state persists across subsequent OpenFist sessions.
    Uses the engine configured by OPENFIST_BROWSER_ENGINE (default: firefox).
    """
    global PLAYWRIGHT_PERSISTENT_CONTEXT  # noqa: PLW0603
    if PLAYWRIGHT_PERSISTENT_CONTEXT is not None and PLAYWRIGHT_PERSISTENT_HEADLESS and not headless:
        print("[host-control] a visible browser was asked for -- reopening the hidden one visibly", flush=True)   # 11et.10
        _invalidate_persistent_context()
    if PLAYWRIGHT_PERSISTENT_CONTEXT is not None:
        if _ACTIVE_BROWSER_CHOICE is not None and _browser_choice_from_env() != _ACTIVE_BROWSER_CHOICE:
            # 11z: the owner changed the browser in Settings -- close the old one and open the new.
            print("[host-control] browser choice changed to '" + _browser_choice_from_env()
                  + "' -- reopening", flush=True)
            _invalidate_persistent_context()
        else:
            try:
                # Real liveness check — create + close a page
                probe = PLAYWRIGHT_PERSISTENT_CONTEXT.new_page()
                probe.close()
                return PLAYWRIGHT_PERSISTENT_CONTEXT
            except Exception:  # pylint: disable=broad-except
                _invalidate_persistent_context()

    return _launch_persistent_context(headless=headless)


def _owner_active_page(session: Dict[str, Any]) -> "Page":
    """The tab the owner is actually looking at.

    A click on "Sign in" often opens a NEW TAB (target=_blank). The session holds the page object it
    was created with, so the remote view kept streaming the OLD tab while the PC moved on -- he tapped
    Sign in three times and got three tabs, because the picture never changed (2026-09-07). Follow the
    newest live page, and adopt it as the session's page so the run continues on the same tab he does."""
    page = _get_pw_page(session)
    context = getattr(page, "context", None)
    try:
        live = [p for p in (context.pages if context is not None else []) if not p.is_closed()]
    except Exception:  # noqa: BLE001
        live = []
    if not live:
        return page
    newest = live[-1]
    try:
        stale = page.is_closed()
    except Exception:  # noqa: BLE001
        stale = True
    if newest is not page or stale:
        session["pw_page"] = newest
        try:
            newest.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        return newest
    return page


def _live_tab_count(page: "Page") -> int:
    context = getattr(page, "context", None)
    try:
        return len([p for p in (context.pages if context is not None else []) if not p.is_closed()])
    except Exception:  # noqa: BLE001
        return 1


def _get_pw_page(session: Dict[str, Any]) -> "Page":
    page = session.get("pw_page")
    if page is None:
        raise HTTPException(status_code=409, detail="This browser session was opened as http-fetch only. Re-open with browser='chromium' (or 'firefox'/'webkit') for interactive tools.")
    return page


# The API-level browser keyword for interactive sessions: 'chromium', 'firefox',
# 'webkit', or 'playwright' all trigger the Playwright engine selected by
# OPENFIST_BROWSER_ENGINE.  'http-fetch' uses the lightweight httpx client.
_INTERACTIVE_BROWSER_KEYWORDS = {"chromium", "firefox", "webkit", "playwright"}


_CDP_PROBE_CACHE: Dict[str, Tuple[float, Optional[Dict[str, Any]]]] = {}


def cdp_endpoint_info(cdp_url: str = "", timeout: float = 1.0, max_age: float = 5.0) -> Optional[Dict[str, Any]]:
    """GET <cdp>/json/version — 'is a debuggable browser running?'. Cached for max_age seconds because
    /health (which reports it) is polled far more often than the answer changes."""
    base = (cdp_url or OPENFIST_CDP_URL).rstrip("/")
    cached = _CDP_PROBE_CACHE.get(base)
    if cached and time.time() - cached[0] < max_age:
        return cached[1]
    info: Optional[Dict[str, Any]] = None
    try:
        r = httpx.get(f"{base}/json/version", timeout=timeout)
        if r.status_code == 200:
            data = r.json()
            info = data if isinstance(data, dict) else {"raw": str(data)[:200]}
    except Exception:  # noqa: BLE001
        info = None
    _CDP_PROBE_CACHE[base] = (time.time(), info)
    return info


def _ensure_cdp_browser(cdp_url: str = "") -> Any:
    """Connect (once) to the user's browser over CDP; reconnect if the old connection died."""
    global PLAYWRIGHT_CDP_BROWSER  # noqa: PLW0603
    if PLAYWRIGHT_CDP_BROWSER is not None:
        try:
            if PLAYWRIGHT_CDP_BROWSER.is_connected():
                return PLAYWRIGHT_CDP_BROWSER
        except Exception:  # noqa: BLE001
            pass
        PLAYWRIGHT_CDP_BROWSER = None
    base = (cdp_url or OPENFIST_CDP_URL).rstrip("/")
    if cdp_endpoint_info(base) is None:
        raise HTTPException(
            status_code=503,
            detail=(
                f"No debuggable browser at {base}. Start Chrome/Edge with --remote-debugging-port "
                "(scripts\\start-chrome-debug.ps1) or use browser_session_open with browser='playwright'."
            ),
        )
    pw = _ensure_playwright_instance()
    try:
        PLAYWRIGHT_CDP_BROWSER = pw.chromium.connect_over_cdp(base, timeout=15000)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"browser_attach: connect_over_cdp({base}) failed: {exc}") from exc
    return PLAYWRIGHT_CDP_BROWSER


def _attached_pages(browser: Any) -> List[Any]:
    pages: List[Any] = []
    for ctx in getattr(browser, "contexts", []) or []:
        for page in getattr(ctx, "pages", []) or []:
            pages.append(page)
    return pages


def _page_summary(page: Any, index: int) -> Dict[str, Any]:
    try:
        url = str(page.url or "")
    except Exception:  # noqa: BLE001
        url = ""
    try:
        title = str(page.title() or "")
    except Exception:  # noqa: BLE001
        title = ""
    return {"index": index, "title": title, "url": url}


def pick_attached_page(pages: List[Any], *, tab: str = "", url: str = "", new_tab: bool = False) -> Optional[Any]:
    """Which existing tab to work in: by title/url substring, else the tab already on the requested
    site, else the current tab — or None when the caller asked for a new one / nothing exists."""
    if new_tab or not pages:
        return None
    needle = (tab or "").strip().lower()
    if needle:
        for i, page in enumerate(pages):
            summary = _page_summary(page, i)
            if needle in summary["title"].lower() or needle in summary["url"].lower():
                return page
        return None
    if url:
        try:
            host = urlparse(url).netloc.lower()
        except Exception:  # noqa: BLE001
            host = ""
        if host:
            for i, page in enumerate(pages):
                if host in _page_summary(page, i)["url"].lower():
                    return page
    return pages[-1]


def create_attached_browser_session(*, cdp_url: str = "", tab: str = "", url: str = "", new_tab: bool = False) -> Dict[str, Any]:
    browser = _ensure_cdp_browser(cdp_url)
    contexts = list(getattr(browser, "contexts", []) or [])
    if not contexts:
        raise HTTPException(status_code=502, detail="browser_attach: the browser exposes no contexts (no window open?)")
    ctx = contexts[0]
    pages = _attached_pages(browser)
    page = pick_attached_page(pages, tab=tab, url=url, new_tab=new_tab)
    if page is None:
        if tab and not new_tab:
            raise HTTPException(status_code=404, detail=f"browser_attach: no open tab matches '{tab}'. Tabs: "
                                + "; ".join(f"[{p['index']}] {p['title'][:40]} {p['url'][:60]}" for p in (_page_summary(x, i) for i, x in enumerate(pages))))
        page = ctx.new_page()
        reused = False
    else:
        reused = True
    try:
        page.bring_to_front()
    except Exception:  # noqa: BLE001
        pass
    session_id = f"browsersess-{uuid.uuid4().hex[:12]}"
    client = httpx.Client(follow_redirects=True, timeout=20.0, headers={"User-Agent": _get_browser_user_agent()})
    payload = {
        "session_id": session_id,
        "browser": "attached",
        "profile": "user",
        "headless": False,
        "persistent": True,       # close_browser_session: close the page only, never the user's browser
        "attached": True,
        "created_at": utc_now_iso(),
        "client": client,
        "pw_context": ctx,
        "pw_page": page,
        "last_url": "",
        "last_status_code": None,
        "last_html": "",
        "last_document": {},
        "history": [],
        "tab_reused": reused,
    }
    with BROWSER_SESSION_LOCK:
        BROWSER_SESSIONS[session_id] = payload
    return payload


def create_browser_session(browser: str, profile: str, headless: bool) -> Dict[str, Any]:
    session_id = f"browsersess-{uuid.uuid4().hex[:12]}"
    resolved_browser = browser or "http-fetch"
    pw_context: Optional[Any] = None
    pw_page: Optional[Any] = None
    is_persistent = False

    if resolved_browser in _INTERACTIVE_BROWSER_KEYWORDS:
        if _use_persistent_profile():
            # Persistent mode — reuse the user's auth cookies
            ctx = _ensure_persistent_context(headless=headless)
            pw_context = ctx
            try:
                pw_page = ctx.new_page()
            except Exception:  # stale context → rebuild once
                _invalidate_persistent_context()
                ctx = _launch_persistent_context(headless=headless)
                pw_context = ctx
                pw_page = ctx.new_page()
            is_persistent = True
        else:
            # Ephemeral mode — clean slate, no saved logins
            pw_browser = _ensure_playwright_browser(headless=headless)
            pw_context = pw_browser.new_context(
                user_agent=_get_browser_user_agent(),
                viewport={"width": 1280, "height": 900},
            )
            pw_page = pw_context.new_page()

    client = httpx.Client(follow_redirects=True, timeout=20.0, headers={"User-Agent": _get_browser_user_agent()})
    payload = {
        "session_id": session_id,
        "browser": resolved_browser,
        "profile": profile or "default",
        "headless": bool(headless),
        "persistent": is_persistent,
        "created_at": utc_now_iso(),
        "client": client,
        "pw_context": pw_context,
        "pw_page": pw_page,
        "last_url": "",
        "last_status_code": None,
        "last_html": "",
        "last_document": {},
        "history": [],
    }
    with BROWSER_SESSION_LOCK:
        BROWSER_SESSIONS[session_id] = payload
    return payload


def get_browser_session(session_id: str) -> Dict[str, Any]:
    with BROWSER_SESSION_LOCK:
        session = BROWSER_SESSIONS.get(session_id)
        # Auto-resolve: if the requested id is bogus but exactly one session
        # exists, use that.  This works around the LLM frequently losing the
        # real session_id and sending "default_session", "default", etc.
        if session is None and len(BROWSER_SESSIONS) == 1:
            session = next(iter(BROWSER_SESSIONS.values()))
    if not isinstance(session, dict):
        raise HTTPException(status_code=404, detail=f"browser session not found: {session_id}")
    return session


def close_browser_session(session_id: str) -> Dict[str, Any]:
    with BROWSER_SESSION_LOCK:
        session = BROWSER_SESSIONS.pop(session_id, None)
    if not isinstance(session, dict):
        raise HTTPException(status_code=404, detail=f"browser session not found: {session_id}")
    client = session.get("client")
    if isinstance(client, httpx.Client):
        client.close()
    # In persistent mode, close only the page — NOT the context.
    # The persistent context is shared and will be reused.
    if session.get("persistent"):
        pw_page = session.get("pw_page")
        if pw_page is not None:
            try:
                pw_page.close()
            except Exception:  # pylint: disable=broad-except
                pass
    else:
        pw_context = session.get("pw_context")
        if pw_context is not None:
            try:
                pw_context.close()
            except Exception:  # pylint: disable=broad-except
                pass
    return {"ok": True, "session_id": session_id, "history_length": len(session.get("history") or [])}


def validate_tool_name(tool: str) -> str:
    normalized = tool.strip().lower()
    if not normalized:
        raise HTTPException(status_code=400, detail="tool is required")

    if normalized not in ALLOWED_TOOLS:
        raise HTTPException(
            status_code=403,
            detail=f"tool '{normalized}' is not in OPENFIST_HOST_CONTROL_ALLOWED_TOOLS",
        )
    allowed_by_profile = TRUST_PROFILE_TOOLSETS.get(CURRENT_TRUST_PROFILE, set())
    if normalized not in allowed_by_profile:
        raise HTTPException(
            status_code=403,
            detail=(
                f"tool '{normalized}' is blocked by trust profile '{CURRENT_TRUST_PROFILE}'"
            ),
        )
    return normalized


def validate_url(url: str) -> str:
    url = (url or "").strip()
    # "amazon.com" is a URL to every browser on earth. Rejecting it cost a run 12 steps on
    # 2026-09-07 (the model never recovered from the 400). Add the scheme; keep rejecting nonsense.
    if url and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url) and re.match(r"^[\w.-]+\.[a-zA-Z]{2,}(?::\d+)?(?:/|$)", url):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise HTTPException(status_code=400, detail="url must start with http:// or https://")
    if not parsed.netloc:
        raise HTTPException(status_code=400, detail="url must include a valid host")
    return url


def handle_browser_open(args: Dict[str, Any]) -> Dict[str, Any]:
    url = validate_url(str(args.get("url", "")).strip())
    new_value = int(args.get("new", 2))
    autoraise = bool(args.get("autoraise", True))
    ok = webbrowser.open(url, new=new_value, autoraise=autoraise)
    return {
        "ok": bool(ok),
        "url": url,
        "new": new_value,
        "autoraise": autoraise,
    }


# --- typing guard --------------------------------------------------------------------------------
# Keystrokes go to whatever window is in the foreground. Without a guard, a Notepad++ "Reload file?"
# dialog or the user's own document silently receives the agent's text (this happened in the 2 Sept
# benchmark). Default mode "launched": text_insert / keyboard_type / keyboard_hotkey only proceed when
# the foreground window belongs to a process this agent launched (app_launch), or to the explicit
# target the caller names (target_process / target_pid / target_title); if it does not, the guard
# first tries to focus the intended window and otherwise refuses with HTTP 409 and names the window.
# "off" disables it. Callers may pass allow_foreign_window=true for goals that really mean "the
# window that is open right now".
TYPING_GUARD_MODE = os.getenv("OPENFIST_HOST_TYPING_GUARD", "launched").strip().lower() or "launched"
TYPING_GUARD_LAUNCH_TTL_SECONDS = max(60, int(os.getenv("OPENFIST_HOST_TYPING_GUARD_TTL_SECONDS", "14400") or 14400))
LAUNCHED_PROCESSES: Dict[str, float] = {}   # normalised process name -> last launch time
LAUNCHED_PIDS: Dict[int, float] = {}
# app_id / executable -> process names the launched app can actually show up as (UWP apps re-spawn)
LAUNCH_PROCESS_ALIASES: Dict[str, List[str]] = {
    "notepad": ["notepad"],
    "calc": ["calculatorapp", "calculator", "calc", "applicationframehost"],
    "calculator": ["calculatorapp", "calculator", "calc", "applicationframehost"],
    "mspaint": ["mspaint", "paintapp", "paint", "applicationframehost"],
    "paint": ["mspaint", "paintapp", "paint", "applicationframehost"],
    "write": ["wordpad", "write"],
    "wordpad": ["wordpad", "write"],
    "chrome": ["chrome"],
    "msedge": ["msedge"],
    "edge": ["msedge"],
    "firefox": ["firefox"],
    "excel": ["excel"],
    "explorer": ["explorer"],
    "powershell": ["powershell", "pwsh", "windowsterminal", "conhost"],
    "cmd": ["cmd", "windowsterminal", "conhost"],
    "gedit": ["gedit"],
    "textedit": ["textedit"],
}


def _norm_proc(name: str) -> str:
    base = os.path.basename(str(name or "").strip()).lower()
    return base[:-4] if base.endswith(".exe") else base


def register_launched_process(app_id: str, argv: List[str], pid: int) -> List[str]:
    """Remember which processes the agent itself started so the typing guard can trust them."""
    now = time.time()
    names: List[str] = []
    for key in (_norm_proc(app_id), _norm_proc(argv[0]) if argv else ""):
        if key:
            names.append(key)
            names.extend(LAUNCH_PROCESS_ALIASES.get(key, []))
    # "cmd /c start '' chrome" style launches: the real target is the last argv token
    if argv and _norm_proc(argv[0]) == "cmd" and len(argv) >= 2:
        tail = _norm_proc(argv[-1])
        if tail and tail not in {"cmd", "start", "/c", ""}:
            names.append(tail)
            names.extend(LAUNCH_PROCESS_ALIASES.get(tail, []))
    names = sorted({n for n in names if n})
    for n in names:
        LAUNCHED_PROCESSES[n] = now
    if pid:
        LAUNCHED_PIDS[int(pid)] = now
    return names


def launched_process_names() -> List[str]:
    cutoff = time.time() - TYPING_GUARD_LAUNCH_TTL_SECONDS
    for k in [k for k, t in LAUNCHED_PROCESSES.items() if t < cutoff]:
        LAUNCHED_PROCESSES.pop(k, None)
    return sorted(LAUNCHED_PROCESSES, key=lambda k: -LAUNCHED_PROCESSES[k])


def _foreground() -> Dict[str, Any]:
    try:
        return PLATFORM_BACKEND.get_foreground_window() or {}
    except Exception:  # noqa: BLE001
        return {}


_IFEO_CACHE: Dict[str, List[str]] = {}


def ifeo_redirect_names(process: str) -> List[str]:
    """11dq: the process Windows really starts for this one when an Image File Execution Options "Debugger" redirects it.
    Notepad++'s installer offers to replace notepad.exe that way, so "open notepad" brings up notepad++.exe -- and the
    typing guard refused the window OpenFist itself had just opened (bench, 2026-10-21: "the foreground window is
    '*new 232 - Notepad++' (notepad++), not the requested target (process='notepad')"). Read from the registry, once."""
    name = _norm_proc(process)
    if not name or os.name != "nt":
        return []
    if name not in _IFEO_CACHE:
        found: List[str] = []
        try:
            import winreg  # noqa: PLC0415 -- Windows only
            key_path = "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options\\" + name + ".exe"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                debugger = str(winreg.QueryValueEx(key, "Debugger")[0] or "")
            m = re.match(r'\s*"([^"]+)"|\s*(\S+)', debugger)
            exe = _norm_proc(re.split(r"[\\/]", (m.group(1) or m.group(2)) if m else "")[-1])
            if exe and exe != name:
                found.append(exe)
        except Exception:  # noqa: BLE001 -- no key, no value, no registry: no redirect
            pass
        _IFEO_CACHE[name] = found
    return list(_IFEO_CACHE[name])


def _matches_target(fg: Dict[str, Any], *, process: str = "", pid: int = 0, title: str = "") -> bool:
    if pid and int(fg.get("pid") or 0) == int(pid):
        return True
    if title and title.lower() in str(fg.get("title") or "").lower():
        return True
    if process and _norm_proc(str(fg.get("process") or "")) in {_norm_proc(process), *ifeo_redirect_names(process)}:
        return True
    return False


# Editors that keep several of the user's documents inside ONE process (tabs / MDI). For these, "we
# launched this process" does not mean the caret is in a document we own.
TABBED_EDITOR_PROCESSES = {"notepad", "notepad++", "wordpad", "write", "code", "sublime_text", "notepad2", "winword", "excel"}


DOCUMENT_LOAD_WAIT_SECONDS = 3.0     # CAP2: a window of an app OpenFist just launched may still be restoring its tabs
DOCUMENT_LOAD_RECENT_SECONDS = 15.0


def document_wait_seconds(window: Dict[str, Any]) -> float:
    """How long a document read waits for the window to show its document: longer for an app OpenFist launched in
    the last seconds (Windows 11 Notepad shows its restored tab's text about a second after its window), short
    otherwise (an editor whose document is never readable must not cost seconds on every keystroke)."""
    proc = _norm_proc(str(window.get("process") or ""))
    launched_at = LAUNCHED_PROCESSES.get(proc) if proc else None
    if launched_at is None and int(window.get("pid") or 0) in LAUNCHED_PIDS:
        launched_at = LAUNCHED_PIDS[int(window.get("pid") or 0)]
    if launched_at is not None and time.time() - launched_at <= DOCUMENT_LOAD_RECENT_SECONDS:
        return DOCUMENT_LOAD_WAIT_SECONDS
    return 0.6


def _document_args(window: Dict[str, Any]) -> Dict[str, Any]:
    handle = int(window.get("window_handle") or 0)
    return {"window_handle": handle} if handle else {}


def enforce_document_guard(tool: str, args: Dict[str, Any], window: Dict[str, Any]) -> Dict[str, Any]:
    """Refuse to type into a document that already has content, unless the caller opted out.

    Windows 11 Notepad opens a new TAB in the running notepad.exe, so the process-level guard alone would
    happily paste a benchmark sentence into a file the user has open — and then their next Ctrl+S writes it
    to disk. With require_empty_document (the default for editors), a non-empty document is a 409, and with
    auto_new_document the agent presses Ctrl+N first and re-checks. CAP2: the decision is taken from
    `ui_automation.read_document` alone; a document that cannot be read (a window still restoring its tabs,
    an editor that never exposes its text) is never taken for an empty one: a new document is made and proven,
    else the keystrokes are refused."""
    if str(args.get("require_empty_document", "")).strip().lower() in {"false", "0", "no", "off"}:
        return {"checked": False, "reason": "caller opted out"}
    process = _norm_proc(str(window.get("process") or ""))
    explicit = bool(args.get("require_empty_document", False))
    if not explicit and process not in TABBED_EDITOR_PROCESSES:
        return {"checked": False, "reason": f"{process or 'window'} is not a tabbed editor"}
    doc_args = _document_args(window)
    wait_s = document_wait_seconds(window)
    doc = ui_automation.read_document(doc_args, wait_s=wait_s)
    state = str(doc.get("state") or "")
    if state == "unavailable":
        return {"checked": False, "reason": str(doc.get("error") or "document state unknown")}
    if state == "empty":
        return {"checked": True, "empty": True, "state": state, "reads": doc.get("reads")}
    if bool(args.get("auto_new_document", True)):
        created = ui_automation.new_document(dict(doc_args, _document_wait_s=0.0))
        if created.get("ok"):
            out = {"checked": True, "empty": True, "state": state, "created_new_document": bool(created.get("created"))}
            if created.get("verified_by"):
                out["verified_by"] = created.get("verified_by")
                out["document_readable"] = bool(created.get("document_readable", True))
            return out
    if state == "text":
        preview = str(doc.get("text") or "")[:60].replace("\n", " ")
        detail = (f"the focused document in '{window.get('title')}' already contains {doc.get('length', 0)} characters "
                  f"({preview!r}...). Typing here would dirty a document the user has open, and their next save would "
                  "write it to disk.")
    else:
        detail = (f"the document in '{window.get('title')}' cannot be read ({doc.get('reason') or doc.get('error') or 'no editable control'}), "
                  "so it may be a document the user has open, and no new document could be proven.")
    raise HTTPException(
        status_code=409,
        detail=(
            f"{tool} refused: {detail} Open a new tab/document first "
            "(editor_new_document), or pass require_empty_document=false if the goal really is to edit this file."
        ),
    )


def enforce_typing_guard(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """Return the foreground window the keystrokes will go to, or raise HTTP 409."""
    if TYPING_GUARD_MODE == "off" or bool(args.get("allow_foreign_window", False)):
        return _foreground()
    target_process = str(args.get("target_process") or "").strip()
    target_title = str(args.get("target_title") or "").strip()
    try:
        target_pid = int(args.get("target_pid") or 0)
    except (TypeError, ValueError):
        target_pid = 0
    fg = _foreground()
    if target_process or target_title or target_pid:
        if _matches_target(fg, process=target_process, pid=target_pid, title=target_title):
            return fg
        for name in [target_process] + (ifeo_redirect_names(target_process) if target_process else []):   # 11dq
            try:
                PLATFORM_BACKEND.focus_window(pid=target_pid or None, title=target_title, process_name=name)
                time.sleep(0.15)
            except Exception:  # noqa: BLE001
                continue
            fg = _foreground()
            if _matches_target(fg, process=target_process, pid=target_pid, title=target_title):
                return fg
        fg = _foreground()
        raise HTTPException(
            status_code=409,
            detail=(
                f"{tool} refused: the foreground window is '{fg.get('title')}' ({fg.get('process')}), not the requested "
                f"target (process='{target_process}' pid={target_pid or ''} title='{target_title}'). Focus the intended "
                "window first (window_focus) or use ui_set_value on an element from ui_tree."
            ),
        )
    launched = launched_process_names()
    fg_proc = _norm_proc(str(fg.get("process") or ""))
    if launched and (fg_proc in launched or int(fg.get("pid") or 0) in LAUNCHED_PIDS):
        return fg
    if launched:
        for name in launched:
            try:
                PLATFORM_BACKEND.focus_window(pid=None, title="", process_name=name)
                time.sleep(0.15)
            except Exception:  # noqa: BLE001
                continue
            fg = _foreground()
            if _norm_proc(str(fg.get("process") or "")) in launched:
                return fg
    raise HTTPException(
        status_code=409,
        detail=(
            f"{tool} refused: the foreground window '{fg.get('title')}' ({fg.get('process') or 'unknown'}) was not opened "
            "by OpenFist, so typing into it could corrupt the user's own document. Launch the app you need (app_launch) "
            "and focus it, name the target with target_process/target_title, act on a ui_tree element with "
            "ui_set_value, or pass allow_foreign_window=true only when the goal explicitly asks for the current window."
        ),
    )


def handle_keyboard_type(args: Dict[str, Any]) -> Dict[str, Any]:
    ensure_pyautogui()
    text = str(args.get("text", ""))
    if not text:
        raise HTTPException(status_code=400, detail="keyboard_type requires non-empty args.text")
    interval = float(args.get("interval", 0.01))
    target_window = enforce_typing_guard("keyboard_type", args)
    document_guard = enforce_document_guard("keyboard_type", args, target_window)
    pyautogui.write(text, interval=max(0.0, interval))
    out: Dict[str, Any] = {
        "ok": True,
        "typed_length": len(text),
        "interval": interval,
        "window": target_window,
        "document_guard": document_guard,
    }
    if document_guard.get("checked"):   # CAP2's tripwire only: typed keys may still be arriving, so no `landed` here
        landed = _text_landed(text, document_guard)
        if landed.get("joined_text"):
            out.update({"joined_text": landed["joined_text"], "document_after": landed.get("document_after")})
    return out


def handle_keyboard_hotkey(args: Dict[str, Any]) -> Dict[str, Any]:
    ensure_pyautogui()
    keys = args.get("keys", [])
    if not isinstance(keys, list) or not keys:
        raise HTTPException(status_code=400, detail="keyboard_hotkey requires args.keys as a non-empty array")
    normalized_keys = [str(k).strip() for k in keys if str(k).strip()]
    if not normalized_keys:
        raise HTTPException(status_code=400, detail="keyboard_hotkey keys cannot be empty")
    # Global shortcuts (win+r, alt+tab, printscreen...) do not target a document; app-level chords do.
    _global = any(k.lower() in {"win", "winleft", "winright", "printscreen", "alt"} for k in normalized_keys[:1]) or (
        len(normalized_keys) == 2 and normalized_keys[0].lower() == "alt" and normalized_keys[1].lower() == "tab"
    )
    target_window = _foreground() if _global else enforce_typing_guard("keyboard_hotkey", args)
    pyautogui.hotkey(*normalized_keys)
    return {
        "ok": True,
        "keys": normalized_keys,
        "window": target_window,
    }


def handle_mouse_move(args: Dict[str, Any]) -> Dict[str, Any]:
    ensure_pyautogui()
    if "x" not in args or "y" not in args:
        raise HTTPException(status_code=400, detail="mouse_move requires numeric args.x and args.y")
    x = int(args["x"])
    y = int(args["y"])
    duration = float(args.get("duration", 0.0))
    pyautogui.moveTo(x, y, duration=max(0.0, duration))
    return {
        "ok": True,
        "x": x,
        "y": y,
        "duration": duration,
    }


def handle_mouse_click(args: Dict[str, Any]) -> Dict[str, Any]:
    ensure_pyautogui()
    x = args.get("x")
    y = args.get("y")
    clicks = int(args.get("clicks", 1))
    interval = float(args.get("interval", 0.0))
    button = str(args.get("button", "left"))

    kwargs: Dict[str, Any] = {
        "clicks": max(1, clicks),
        "interval": max(0.0, interval),
        "button": button,
    }
    if x is not None and y is not None:
        kwargs["x"] = int(x)
        kwargs["y"] = int(y)

    pyautogui.click(**kwargs)
    return {
        "ok": True,
        "clicks": kwargs["clicks"],
        "interval": kwargs["interval"],
        "button": button,
        "x": kwargs.get("x"),
        "y": kwargs.get("y"),
    }


# A frame this uniform is a loading/blank page, not a screenshot of anything.
BLANK_FRAME_FRACTION = float(os.getenv("OPENFIST_BLANK_FRAME_FRACTION", "0.97") or 0.97)


def frame_uniformity(image: Any) -> Dict[str, Any]:
    """How much of this frame is one flat colour.

    A browser that has not finished loading is a white rectangle, and on 2026-09-07 one was
    delivered as "here is your order history" and then *described* by the vision model as "the
    Amazon.com homepage". A picture of nothing is not evidence, so the agent measures it at
    capture time and says so; the service refuses to count a blank frame (11t).
    """
    try:
        small = image.convert("RGB").resize((48, 48))
        pixels = list(small.getdata())
    except Exception:  # pylint: disable=broad-except
        return {"blank": False, "uniform_fraction": 0.0, "measured": False}
    if not pixels:
        return {"blank": False, "uniform_fraction": 0.0, "measured": False}
    # Coarse buckets: anti-aliasing and JPEG noise must not read as "many colours".
    buckets: Dict[Any, int] = {}
    for r, g, b in pixels:
        key = (r >> 4, g >> 4, b >> 4)
        buckets[key] = buckets.get(key, 0) + 1
    dominant = max(buckets.values())
    fraction = dominant / float(len(pixels))
    return {"blank": fraction >= BLANK_FRAME_FRACTION, "uniform_fraction": round(fraction, 4),
            "measured": True, "distinct_colors": len(buckets)}


def handle_screenshot(args: Dict[str, Any]) -> Dict[str, Any]:
    return_base64 = bool(args.get("return_base64", False))
    save_to_disk = bool(args.get("save_to_disk", True))
    image_format = str(args.get("format", "png")).strip().lower()
    region = parse_region(args)

    if not return_base64 and not save_to_disk:
        raise HTTPException(status_code=400, detail="screenshot requires at least one output: save_to_disk or return_base64")

    image = capture_screenshot_region(region, all_screens=bool(args.get("all_screens", False)))
    # Optional downscale: a 4K PNG is 2-6 MB of base64; a 1280px JPEG is ~100 KB and plenty for a VLM.
    max_width = int(args.get("max_width", 0) or 0)
    if max_width > 0 and getattr(image, "width", 0) > max_width:
        ratio = max_width / float(image.width)
        image = image.resize((max_width, max(1, int(image.height * ratio))))
        if return_base64 and image_format == "png" and "format" not in args:
            image_format = "jpeg"
    result: Dict[str, Any] = {"ok": True}
    result.update(frame_uniformity(image))

    if save_to_disk:
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

        requested_path = str(args.get("path", "")).strip()
        if requested_path:
            target_path = resolve_host_file_path(requested_path)
        else:
            timestamp = int(time.time() * 1000)
            suffix = "jpg" if image_format == "jpeg" else "png"
            target_path = SCREENSHOT_DIR / f"openfist-shot-{timestamp}.{suffix}"

        target_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(target_path, format=image_format.upper())
        result["path"] = str(target_path)
        result["bytes"] = target_path.stat().st_size

    if return_base64:
        encoded = encode_image_base64(image=image, image_format=image_format)
        result["image_base64"] = encoded["image_base64"]
        result["mime_type"] = encoded["mime_type"]
        result["bytes"] = encoded["bytes"]

    return result


def handle_screen_capture(args: Dict[str, Any]) -> Dict[str, Any]:
    forwarded = dict(args)
    if "save_to_disk" not in forwarded:
        forwarded["save_to_disk"] = False
    if "return_base64" not in forwarded:
        forwarded["return_base64"] = True
    return handle_screenshot(forwarded)


def handle_clipboard_write(args: Dict[str, Any]) -> Dict[str, Any]:
    text = str(args.get("text", ""))
    return clipboard_write_text(text)


def handle_clipboard_read(args: Dict[str, Any]) -> Dict[str, Any]:
    return clipboard_read_text()


def handle_text_insert(args: Dict[str, Any]) -> Dict[str, Any]:
    text = str(args.get("text", ""))
    if not text:
        raise HTTPException(status_code=400, detail="text_insert requires args.text")
    mode = str(args.get("mode", "paste")).strip().lower() or "paste"
    clear_first = bool(args.get("clear_first", False))
    pause_seconds = max(0.0, float(args.get("pause_seconds", 0.08)))
    ensure_pyautogui()
    target_window = enforce_typing_guard("text_insert", args)
    document_guard = enforce_document_guard("text_insert", args, target_window)

    if clear_first:
        pyautogui.hotkey(*select_all_hotkey())
        time.sleep(pause_seconds)

    if mode in {"paste", "native"}:
        clipboard_write_text(text)
        time.sleep(pause_seconds)
        pyautogui.hotkey(*paste_hotkey())
    elif mode == "typing":
        interval = max(0.0, float(args.get("interval", 0.01)))
        pyautogui.write(text, interval=interval)
    else:
        raise HTTPException(status_code=400, detail="text_insert mode must be native, paste, or typing")

    out: Dict[str, Any] = {"ok": True, "mode": mode, "text_length": len(text), "clear_first": clear_first, "window": target_window, "document_guard": document_guard}
    out.update(_text_landed(text, document_guard))   # 11dc: the paste proves itself from the document, or says it did not
    return out


def _text_landed(text: str, document_guard: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """After a paste or typing: what the focused editable control holds now, read through UI Automation (no keys).
    `landed` is True when the text is in it, False when the document is readable and the text is NOT there, and
    absent when nothing could be read (no UIA, no editable control) -- 'unverified', never 'verified'.
    CAP2's tripwire: when the document guard said the document was empty and it now holds more than this text,
    `joined_text` names how many characters were there already (the guard was wrong; the service reads it as
    contradicted, never verified)."""
    if not ui_automation.UIA_AVAILABLE:
        return {}
    time.sleep(0.15)
    try:
        doc = ui_automation.focused_document({})
    except Exception:  # noqa: BLE001
        return {}
    if not (doc.get("ok") and doc.get("found")):
        return {}
    now = str(doc.get("text") or "")
    out: Dict[str, Any] = {"landed": text.strip() in now, "document_after": {"length": len(now), "text": now[:300]}}
    if (document_guard or {}).get("empty") and out["landed"]:
        extra = len(now.strip()) - len(text.strip())
        if extra > 0:
            out["joined_text"] = extra
    return out


def handle_desktop_workflow(args: Dict[str, Any]) -> Dict[str, Any]:
    """5.2 — Atomic desktop_workflow: app_launch + window_focus + text_insert in one call."""
    app_id = str(args.get("app_id") or args.get("app") or "").strip()
    text = str(args.get("text", "")).strip()
    verify = bool(args.get("verify", True))
    wait_timeout_ms = max(500, int(args.get("wait_timeout_ms", 5000)))
    text_mode = str(args.get("text_mode", "paste")).strip().lower() or "paste"
    pause_seconds = max(0.0, float(args.get("pause_seconds", 0.3)))

    if not app_id:
        raise HTTPException(status_code=400, detail="desktop_workflow requires args.app_id")

    results: Dict[str, Any] = {"ok": True, "steps": []}

    # Step 1: Launch the app
    launch_result = handle_app_launch({"app_id": app_id, "args": args.get("launch_args", [])})
    results["steps"].append({"tool": "app_launch", "result": launch_result})
    results["app_id"] = launch_result.get("app_id", app_id)
    results["pid"] = launch_result.get("pid")

    # Step 2: Wait for window to appear
    title_hint = app_id
    try:
        wait_result = handle_window_wait({
            "process": launch_result.get("app_id", app_id),
            "timeout_ms": wait_timeout_ms,
            "poll_ms": 150,
        })
        results["steps"].append({"tool": "window_wait", "result": wait_result})
        title_hint = wait_result.get("window", {}).get("title", app_id)
    except HTTPException:
        results["steps"].append({"tool": "window_wait", "result": {"ok": False, "detail": "timed out"}})

    # Step 3: Focus the window
    try:
        focus_result = handle_window_focus({
            "pid": launch_result.get("pid"),
            "title": title_hint,
            "process": launch_result.get("app_id", app_id),
        })
        results["steps"].append({"tool": "window_focus", "result": focus_result})
    except HTTPException:
        results["steps"].append({"tool": "window_focus", "result": {"ok": False, "detail": "focus failed"}})

    # Step 4: Insert text (if provided)
    if text:
        time.sleep(pause_seconds)
        try:
            insert_result = handle_text_insert({"text": text, "mode": text_mode})
            results["steps"].append({"tool": "text_insert", "result": insert_result})
        except HTTPException as exc:
            results["steps"].append({"tool": "text_insert", "result": {"ok": False, "detail": str(exc.detail)}})
            results["ok"] = False

    # Step 5: Verify (read active window)
    if verify:
        time.sleep(0.2)
        try:
            read_result = handle_active_window_read({})
            results["steps"].append({"tool": "active_window_read", "result": read_result})
            results["verified_title"] = read_result.get("title", "")
        except HTTPException:
            pass

    return results


def handle_app_launch(args: Dict[str, Any]) -> Dict[str, Any]:
    app_id = str(
        args.get("app_id")
        or args.get("app_name")
        or args.get("application")
        or args.get("app")
        or args.get("name")
        or ""
    ).strip()
    if not app_id:
        raise HTTPException(status_code=400, detail="app_launch requires args.app_id")
    launch_args = args.get("args", [])
    if not isinstance(launch_args, list):
        raise HTTPException(status_code=400, detail="app_launch args.args must be a list when provided")
    cwd = str(args.get("cwd", "")).strip() or None
    command, working_dir, resolved_app_id = resolve_app_launch_command(app_id, launch_args, cwd)
    windows_before = _windows_now()
    try:
        popen_kwargs: Dict[str, Any] = PLATFORM_BACKEND.app_launch_popen_kwargs()
        process = quiet_popen(command, cwd=str(working_dir) if working_dir else None, **popen_kwargs)  # noqa: S603,S607
    except FileNotFoundError as exc:                    # 10aw: run 558 asked for "discord", which is not installed
        raise HTTPException(status_code=404, detail=(
            f"app_launch: no program '{app_id}' was found on this PC (not installed, or not on PATH): {exc}")) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"app_launch failed: {exc}") from exc
    shell_launch = bool(command) and _norm_proc(command[0]) == "explorer" and any(
        str(a).lower().startswith("shell:appsfolder") for a in command[1:])
    # A Store app handed to the shell: trust the app's name, never Explorer's (his own folder windows)
    trusted = register_launched_process(resolved_app_id, [resolved_app_id] if shell_launch else command,
                                        int(process.pid or 0))
    app_windows.note(int(process.pid or 0), trusted, windows_before)
    return {
        "ok": True,
        "app_id": resolved_app_id,
        "argv": command,
        "pid": int(process.pid or 0),
        "cwd": str(working_dir) if working_dir else None,
        "trusted_processes": trusted,
    }


def _windows_now() -> Optional[set]:
    """The handles of the windows that are open; None where they cannot be listed at once (the note is skipped then)."""
    if not running_on_windows():
        return None
    try:
        from platform_backends import win32_fast
        return app_windows.handles(win32_fast.list_windows())
    except Exception:  # noqa: BLE001 -- a launch never fails for its note
        return None


def _window_machine() -> app_windows.Machine:
    from platform_backends import win32_fast
    return app_windows.Machine(
        windows=win32_fast.list_windows,
        post_close=lambda handle: bool(win32_fast.user32.PostMessageW(handle, 0x0010, 0, 0)),   # WM_CLOSE
        alive=lambda pid: host_jobs.pid_state(pid)[0],
        stop=lambda pid: run_powershell(f"Stop-Process -Id {int(pid)} -Force", timeout_seconds=10.0),
        dismiss=lambda pid: ui_automation.dismiss_save_prompt(pid, timeout_s=1.5))


def handle_app_close(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = args.get("pid")
    app_id = str(args.get("app_id", "")).strip()
    window_id = args.get("window_handle") or args.get("window_id")
    if pid is None and not app_id and not window_id:
        raise HTTPException(status_code=400, detail="app_close requires pid, app_id, or window_handle")

    if running_on_windows() and (window_id or pid is not None):
        try:
            if window_id:
                return app_windows.close_window(window_handle_arg({"window_handle": window_id}), _window_machine())
            closed_launch = app_windows.close_launch(int(pid), _window_machine())
        except app_windows.StillOpen as exc:
            raise HTTPException(status_code=409, detail=f"app_close: {exc}") from exc
        if closed_launch is not None:
            return closed_launch

    if pid is not None:
        target_pid = int(pid)
        if running_on_windows():
            result = run_powershell(f"Stop-Process -Id {target_pid} -Force", timeout_seconds=10.0)
        else:
            result = run_process(["kill", "-9", str(target_pid)], timeout_seconds=10.0)
        if result.returncode != 0:
            raise HTTPException(status_code=500, detail=f"app_close failed: {result.stderr or result.stdout}")
        return {"ok": True, "pid": target_pid}

    if app_id:
        rows = list_processes(app_id)
        # Exact-name match by default: app_id="note" must not kill notepad, onenote and note-taker.exe.
        fuzzy = bool(args.get("fuzzy", False))
        wanted = app_id.lower().removesuffix(".exe")
        # app_id "paint" must close mspaint.exe, "calculator" CalculatorApp.exe: same alias table the typing
        # guard uses, plus whatever executable app_launch would have started for this id.
        wanted_names = {wanted, *LAUNCH_PROCESS_ALIASES.get(wanted, [])}
        try:
            _argv, _cwd, _resolved = resolve_app_launch_command(app_id, [], None)
            if _argv:
                _exe = _norm_proc(_argv[-1] if _norm_proc(_argv[0]) == "cmd" else _argv[0])
                if _exe:
                    wanted_names.add(_exe)
                    wanted_names.update(LAUNCH_PROCESS_ALIASES.get(_exe, []))
        except Exception:  # noqa: BLE001
            pass
        wanted_names.discard("applicationframehost")  # hosts every UWP window; never kill it
        exact = [r for r in rows if str(r.get("name") or r.get("process_name") or "").lower().removesuffix(".exe") in wanted_names]
        if not exact and len(wanted_names) > 1:
            rows = [r for name in sorted(wanted_names) for r in list_processes(name)]
            exact = [r for r in rows if str(r.get("name") or r.get("process_name") or "").lower().removesuffix(".exe") in wanted_names]
        if exact or not fuzzy:
            rows = exact
        closed: List[int] = []
        graceful = bool(args.get("graceful", True))
        for item in rows:
            target_pid = int(item.get("pid") or 0)
            if not target_pid:
                continue
            if running_on_windows() and graceful:
                # Ask the app's windows to close (WM_CLOSE) and give it a moment before forcing.
                try:
                    from platform_backends import win32_fast
                    for w in win32_fast.list_windows():
                        if w["pid"] == target_pid:
                            win32_fast.user32.PostMessageW(w["window_handle"], 0x0010, 0, 0)  # WM_CLOSE
                    # "Save changes?" on a scratch document: press Don't save unless the caller wants to keep it
                    if not bool(args.get("keep_unsaved", False)):
                        try:
                            ui_automation.dismiss_save_prompt(target_pid, timeout_s=1.5)
                        except Exception:  # noqa: BLE001
                            pass
                    for _ in range(20):
                        time.sleep(0.1)
                        if not any(int(r.get("pid") or 0) == target_pid for r in list_processes(app_id)):
                            break
                except Exception:  # noqa: BLE001
                    pass
                if not any(int(r.get("pid") or 0) == target_pid for r in list_processes(app_id)):
                    closed.append(target_pid)
                    continue
            if running_on_windows():
                result = run_powershell(f"Stop-Process -Id {target_pid} -Force", timeout_seconds=10.0)
            else:
                result = run_process(["kill", "-9", str(target_pid)], timeout_seconds=10.0)
            if result.returncode == 0:
                closed.append(target_pid)
        return {"ok": True, "app_id": app_id, "closed_pids": closed}

    raise HTTPException(status_code=400, detail="app_close by window_handle works on Windows only")


def handle_window_list(args: Dict[str, Any]) -> Dict[str, Any]:
    process_name = str(args.get("process", "")).strip()
    title = str(args.get("title", "")).strip()
    try:
        rows = PLATFORM_BACKEND.list_windows(process_filter=process_name, title_filter=title)
    except Exception:
        rows = []
    return {"ok": True, "windows": rows, "count": len(rows)}


# 10bg CAP2 C1 (2026-12-16): how long window_focus waits for the window of an app OpenFist has just launched
FOCUS_LAUNCH_GRACE_SECONDS = 3.0


def _launched_window_pick(rows: List[Dict[str, Any]], process_name: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """The window that is the asked app, or (None, why) when only a lookalike is there and the app was launched by OpenFist.

    10bg CAP2 C1, read in the 2026-12-15 bench's run records (runs 944, 958, 962): OpenFist launched Notepad, and
    30 ms later window_wait(process="notepad", title="Notepad") and window_focus took the owner's Notepad++ window
    (its process name contains "notepad", its title "Notepad"): the real Notepad's window was not up yet. The focus
    then "worked", on his window, and the next step was refused because his window was in front. The name of an
    app OpenFist launched is matched exactly (or by its launch aliases); a lookalike is never taken for it, only
    waited past. For an app OpenFist did not launch, the old preference stands: exact first, else the substring."""
    if not rows:
        return None, ""
    wanted = _norm_proc(process_name)
    if not wanted:
        return rows[0], ""
    names = {wanted, *LAUNCH_PROCESS_ALIASES.get(wanted, [])}
    for row in rows:
        if _norm_proc(str(row.get("process") or row.get("process_name") or "")) in names:
            return row, ""
    if names & set(launched_process_names()):
        other = str(rows[0].get("process") or rows[0].get("process_name") or "another program")
        return None, (f"OpenFist launched {process_name!r} and its window is not up yet; '{other}' only shares the "
                      "name, so it is not taken for it")
    return _prefer_exact_process(rows, process_name), ""


def _handle_number(value: Any) -> int:
    return int(value, 0) if isinstance(value, str) and value.strip() else int(value or 0)      # wmctrl gives "0x03a00007"


def window_handle_arg(args: Dict[str, Any]) -> int:
    try:
        return _handle_number(args.get("window_handle"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="window_handle is a number, as window_list gives it") from None


def window_by_handle(handle: int) -> Optional[Dict[str, Any]]:
    rows = PLATFORM_BACKEND.list_windows(process_filter="", title_filter="")
    return next((w for w in rows if _handle_number(w.get("window_handle")) == handle), None)


def handle_window_focus(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = int(args.get("pid", 0) or 0) or None
    title = str(args.get("title", "")).strip()
    process_name = str(args.get("process", "")).strip()
    handle = window_handle_arg(args)
    if not pid and not title and not process_name and not handle:
        raise HTTPException(status_code=400, detail="window_focus needs the window's title, process or pid")
    extra: Dict[str, Any] = {}
    if handle:
        # 10bh LU5 (d): the very window, or a refusal; it was ignored, and with two Notepads open the other one came up
        if window_by_handle(handle) is None:
            raise HTTPException(status_code=404, detail=f"window_focus failed: window {handle} is not open any more")
        extra["window_handle"] = handle
    elif not pid and process_name:
        deadline = time.perf_counter() + FOCUS_LAUNCH_GRACE_SECONDS
        while True:
            try:
                rows = PLATFORM_BACKEND.list_windows(process_filter=process_name, title_filter=title)
            except Exception:  # noqa: BLE001
                rows = []
            row, why = _launched_window_pick(rows, process_name)
            if row is not None or not why or time.perf_counter() >= deadline:
                break
            time.sleep(0.15)
        if row is None and why:
            raise HTTPException(status_code=404, detail=f"window_focus failed: {why}")
        if row is not None and int(row.get("window_handle") or 0):
            extra["window_handle"] = int(row["window_handle"])
    try:
        result = PLATFORM_BACKEND.focus_window(pid=pid, title=title, process_name=process_name, **extra)
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=f"window_focus failed: {exc}") from exc
    if isinstance(result, dict) and result.get("verified", result.get("ok", True)) is False:
        fg = _foreground()
        raise HTTPException(status_code=409, detail=(
            f"window_focus failed: '{result.get('title') or title or process_name}' did not come to the front; "
            f"'{fg.get('title')}' ({fg.get('process')}) is still there"))
    return result


def handle_window_wait(args: Dict[str, Any]) -> Dict[str, Any]:
    title = str(args.get("title", "")).strip()
    process_name = str(args.get("process", "")).strip()
    if not title and not process_name:   # 10bg CAP2 C1: with neither, the first window of all was "the" window
        raise HTTPException(status_code=400, detail="window_wait needs the window's title or process")
    timeout_ms = max(100, int(args.get("timeout_ms", 5000)))
    poll_ms = max(50, int(args.get("poll_ms", 150)))
    started = time.perf_counter()
    why = ""
    while ((time.perf_counter() - started) * 1000.0) < timeout_ms:
        try:
            rows = PLATFORM_BACKEND.list_windows(process_filter=process_name, title_filter=title)
        except Exception:
            rows = []
        matched, why = _launched_window_pick(rows, process_name)
        if matched is not None:
            return {
                "ok": True,
                "elapsed_ms": int((time.perf_counter() - started) * 1000.0),
                "window": matched,
            }
        time.sleep(poll_ms / 1000.0)
    raise HTTPException(status_code=504, detail="window_wait timed out" + (f": {why}" if why else ""))


def _prefer_exact_process(rows: List[Dict[str, Any]], process_name: str) -> Dict[str, Any]:
    """2026-09-10: `window_wait(process="notepad")` right after launching Notepad returned the
    Notepad++ window that was already open, because the process filter is a substring match and
    Notepad++ was first in z-order. When one of the matches IS the process asked for, that one
    wins; the substring matches are the fallback, not the answer."""
    wanted = str(process_name or "").strip().lower().removesuffix(".exe")
    if wanted:
        for row in rows:
            name = str(row.get("process") or row.get("process_name") or "").strip().lower().removesuffix(".exe")
            if name == wanted:
                return row
    return rows[0]


def handle_window_bounds(args: Dict[str, Any]) -> Dict[str, Any]:
    window_handle = int(args.get("window_handle", 0) or 0)
    try:
        bounds = PLATFORM_BACKEND.get_window_bounds(window_handle)
        return {"ok": True, "bounds": bounds}
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=f"window_bounds failed: {exc}") from exc


def handle_process_list(args: Dict[str, Any]) -> Dict[str, Any]:
    filter_value = str(args.get("filter", "")).strip()
    rows = list_processes(filter_value)
    return {"ok": True, "processes": rows, "count": len(rows)}


def handle_process_kill(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = args.get("pid")
    name = str(args.get("name", "")).strip()
    if pid is None and not name:
        raise HTTPException(status_code=400, detail="process_kill requires pid or name")
    if pid is not None:
        return handle_app_close({"pid": int(pid)})
    return handle_app_close({"app_id": name})


def _restart_target_is_local(server: str) -> bool:
    """Authoritative, fail-closed: a restart may ONLY reach a machine on this LAN. This agent runs
    on the host with the machine's real resolver (NetBIOS/mDNS/DNS), so it -- not the containerised
    service -- makes the binding decision. Every resolved address must be loopback/private/link-local;
    anything unresolvable or public is refused, exactly as the service's classify_host fails closed."""
    host = str(server or "").strip().lower()
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", host).lstrip("\\/").split("\\")[0].split("/")[0]
    if "@" in host:
        host = host.split("@")[-1]
    host = host.strip("[]").split(":")[0].strip().rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    # RFC2606 reserved names never name a real machine (a resolver answering them is hijacking).
    if any(host == n or host.endswith("." + n) for n in ("invalid", "test", "example")):
        return False
    try:
        ip_literal = ipaddress.ip_address(host)
        return bool(ip_literal.is_loopback or ip_literal.is_private or ip_literal.is_link_local)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:  # pylint: disable=broad-except
        return False
    if not infos:
        return False
    for info in infos:
        addr = str(info[4][0]).split("%")[0]
        try:
            ip_addr = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if not (ip_addr.is_loopback or ip_addr.is_private or ip_addr.is_link_local):
            return False
    return True


def handle_remote_restart(args: Dict[str, Any]) -> Dict[str, Any]:
    """11bu: immediately restart a Windows machine on this LAN. The service has already had the owner
    confirm and type the server name back; here we (1) re-check the target is local, fail-closed, and
    (2) reboot it with the password passed to PowerShell ONLY through the child's environment -- never
    on a command line (which tasklist/WMI would expose), never written to disk. The password is not
    logged and not echoed in the result."""
    server = str(args.get("server") or "").strip()
    username = str(args.get("username") or "").strip()
    password = str(args.get("password") or "")
    if not server:
        raise HTTPException(status_code=400, detail="remote_restart requires a server")
    if not username or not password:
        raise HTTPException(status_code=400, detail="remote_restart requires a username and password")
    if not _restart_target_is_local(server):
        # 403, not 400: this is the promise being kept, not a malformed request.
        raise HTTPException(status_code=403, detail=(
            f"refused: '{server}' does not resolve to a machine on this LAN "
            "(loopback/private/link-local only); a restart never leaves the local network"))
    if not running_on_windows():
        return {"ok": False, "server": server,
                "error": "remote_restart targets Windows machines and this host agent is not on Windows"}
    # The script carries no secret: it reads user/pass/server from the environment we hand the child.
    script = (
        "$ErrorActionPreference='Stop';"
        "$sec = ConvertTo-SecureString $env:OFR_PASS -AsPlainText -Force;"
        "$cred = New-Object System.Management.Automation.PSCredential($env:OFR_USER, $sec);"
        "Restart-Computer -ComputerName $env:OFR_SERVER -Credential $cred -Force -ErrorAction Stop;"
        "Write-Output 'restart-issued'"
    )
    child_env = dict(os.environ)
    child_env["OFR_USER"] = username
    child_env["OFR_SERVER"] = server
    child_env["OFR_PASS"] = password
    try:
        proc = quiet_run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=45, check=False,
            encoding="utf-8", errors="replace", env=child_env,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail="powershell not found on this host") from exc
    finally:
        # Drop the secret from our copy of the environment immediately; the child has already been
        # spawned with its own copy, which dies with it.
        child_env["OFR_PASS"] = ""
        password = ""
    if proc.returncode == 0:
        return {"ok": True, "server": server, "method": "Restart-Computer -Force"}
    detail = (proc.stderr or proc.stdout or "").strip()
    # PowerShell echoes the script (which has no secret) but never the env values; still, be safe.
    detail = detail.replace(username, "<user>") if username else detail
    return {"ok": False, "server": server,
            "error": detail[:400] or f"Restart-Computer failed (exit {proc.returncode})"}


def handle_notification_send(args: Dict[str, Any]) -> Dict[str, Any]:
    title = str(args.get("title", "Open Fist")).strip() or "Open Fist"
    body = str(args.get("body", "")).strip()
    return PLATFORM_BACKEND.send_notification(title, body)


def input_idle_seconds() -> Optional[float]:
    """11cs: seconds since the owner's last key or mouse event, from the OS (GetLastInputInfo). None where the OS
    does not say. A number, never the input itself."""
    if platform.system() != "Windows":
        return None
    try:
        class _LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):  # type: ignore[attr-defined]
            return None
        tick = ctypes.windll.kernel32.GetTickCount64()  # type: ignore[attr-defined]
        return max(0.0, ((int(tick) & 0xFFFFFFFF) - int(info.dwTime)) & 0xFFFFFFFF) / 1000.0
    except Exception:  # pylint: disable=broad-except
        return None


def handle_active_window_read(args: Dict[str, Any]) -> Dict[str, Any]:
    capture_text = bool(args.get("capture_text", False))
    restore_clipboard = bool(args.get("restore_clipboard", True))
    window_info = PLATFORM_BACKEND.get_foreground_window()
    response: Dict[str, Any] = {"ok": True, "window": window_info, "idle_seconds": input_idle_seconds()}
    if not capture_text:
        return response

    # 11dc: the editor's own text through UI Automation first -- no keystrokes, nothing to swallow, and it is the
    # document, not the clipboard. The clipboard round trip (Ctrl+A, Ctrl+C) is the fallback, and it reads back ONLY
    # what the copy put there: the clipboard is set to a sentinel first, so an empty document or a swallowed hotkey
    # answers "nothing captured" instead of whatever text_insert had just written to the clipboard (2026-10-02: a
    # paste eaten by Notepad's menu mode was "verified" by reading its own clipboard back).
    doc = ui_automation.focused_document({}) if ui_automation.UIA_AVAILABLE else {"ok": False}
    if doc.get("ok") and doc.get("found"):
        response.update({"text": str(doc.get("text") or ""), "text_source": "uia", "captured": True, "element": doc.get("element")})
        return response

    previous_clipboard: Optional[str] = None
    try:
        previous_clipboard = clipboard_read_text().get("text", "") if restore_clipboard else None
    except HTTPException:
        previous_clipboard = None

    ensure_pyautogui()
    sentinel = f"<openfist-readback-{int(time.time() * 1000)}>"
    clipboard_write_text(sentinel)
    pyautogui.hotkey(*select_all_hotkey())
    time.sleep(0.08)
    pyautogui.hotkey(*copy_hotkey())
    time.sleep(0.12)
    clipboard_payload = clipboard_read_text()
    copied = str(clipboard_payload.get("text", "") or "")
    if copied == sentinel:
        response.update({"text": "", "text_source": "clipboard_roundtrip", "captured": False,
                         "reason": "nothing was copied: the document is empty or the keys did not reach the window"})
    else:
        response.update({"text": copied, "text_source": "clipboard_roundtrip", "captured": True})

    if restore_clipboard and previous_clipboard is not None:
        clipboard_write_text(previous_clipboard)
    return response


def handle_ocr_read(args: Dict[str, Any]) -> Dict[str, Any]:
    if not shutil.which("tesseract"):
        raise HTTPException(status_code=501, detail="ocr_read requires the tesseract executable on PATH")
    region = parse_region(args)
    image = capture_screenshot_region(region)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp_file:
        temp_path = Path(temp_file.name)
    try:
        image.save(temp_path, format="PNG")
        if bool(args.get("return_boxes", False)):
            result = run_process(["tesseract", str(temp_path), "stdout", "tsv"], timeout_seconds=30.0)
            if result.returncode != 0:
                raise HTTPException(status_code=500, detail=f"ocr_read failed: {result.stderr or result.stdout}")
            return {"ok": True, "mode": "tsv", "text": result.stdout}
        result = run_process(["tesseract", str(temp_path), "stdout"], timeout_seconds=30.0)
        if result.returncode != 0:
            raise HTTPException(status_code=500, detail=f"ocr_read failed: {result.stderr or result.stdout}")
        return {"ok": True, "mode": "text", "text": result.stdout}
    finally:
        temp_path.unlink(missing_ok=True)


def _mkdir_or_409(folder: Path, what: str) -> None:
    """11ce.4: mkdir over an existing FILE raised FileExistsError -> an opaque HTTP 500 the planner retried nine ways.
    Say what is in the way."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=f"{what}: a file already exists where a folder is needed ({folder})") from exc
    except NotADirectoryError as exc:
        raise HTTPException(status_code=409, detail=f"{what}: a file already exists where a folder is needed ({folder})") from exc


def _no_plain_text_as_office(target_path: Path, tool: str) -> None:
    try:
        office_files.refuse_plain_text(target_path, tool)
    except office_files.ToolError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def handle_file_create(args: Dict[str, Any]) -> Dict[str, Any]:
    target_path = resolve_host_file_path(str(args.get("path", "")))
    _no_plain_text_as_office(target_path, "file_create")
    _mkdir_or_409(target_path.parent, "file_create")
    content = str(args.get("content", ""))
    encoding = str(args.get("encoding", "utf-8")).strip() or "utf-8"
    overwrite = bool(args.get("overwrite", False))
    if target_path.exists() and not overwrite:
        raise HTTPException(status_code=409, detail="file already exists; pass overwrite=true to replace it")
    target_path.write_text(content, encoding=encoding)
    return {"ok": True, "path": str(target_path), "bytes": target_path.stat().st_size}


def handle_file_read(args: Dict[str, Any]) -> Dict[str, Any]:
    target_path = resolve_host_file_path(str(args.get("path", "")))
    if not target_path.exists() or not target_path.is_file():
        raise HTTPException(status_code=404, detail="file_read target does not exist")
    text = office_files.text_of(target_path)
    if text is not None:                                             # 10bh LU5: an Office file's text, never a zip read as text
        return {"ok": True, "path": str(target_path), "content": text, "bytes": target_path.stat().st_size, "office": True}
    encoding = str(args.get("encoding", "utf-8")).strip() or "utf-8"
    content = target_path.read_text(encoding=encoding)
    return {"ok": True, "path": str(target_path), "content": content, "bytes": target_path.stat().st_size}


def handle_file_update(args: Dict[str, Any]) -> Dict[str, Any]:
    target_path = resolve_host_file_path(str(args.get("path", "")))
    if not target_path.exists() or not target_path.is_file():
        raise HTTPException(status_code=404, detail="file_update target does not exist")
    _no_plain_text_as_office(target_path, "file_update")
    content = str(args.get("content", ""))
    encoding = str(args.get("encoding", "utf-8")).strip() or "utf-8"
    mode = str(args.get("mode", "replace")).strip().lower() or "replace"
    if mode == "append":
        with target_path.open("a", encoding=encoding) as handle:
            handle.write(content)
    else:
        target_path.write_text(content, encoding=encoding)
    return {"ok": True, "path": str(target_path), "bytes": target_path.stat().st_size, "mode": mode}


def handle_file_delete(args: Dict[str, Any]) -> Dict[str, Any]:
    target_path = resolve_host_file_path(str(args.get("path", "")))
    if not target_path.exists() or not target_path.is_file():
        raise HTTPException(status_code=404, detail="file_delete target does not exist")
    target_path.unlink()
    # 11ce: the reply carries a measurement taken after the act, so the service can verify rather than trust
    return {"ok": True, "path": str(target_path), "exists_after": target_path.exists()}


def handle_folder_list(args: Dict[str, Any]) -> Dict[str, Any]:
    target = str(args.get("path", "")).strip() or "."
    target_path = resolve_host_file_path(target) if target != "." else HOST_FILE_ROOT
    if not target_path.exists() or not target_path.is_dir():
        raise HTTPException(status_code=404, detail="folder_list target does not exist")
    recursive = bool(args.get("recursive", False))
    entries: List[Dict[str, Any]] = []
    iterator = target_path.rglob("*") if recursive else target_path.iterdir()
    for entry in iterator:
        found = _listed_path(entry)
        entries.append(
            {
                "path": str(found),
                "relative_path": (str(found.relative_to(HOST_FILE_ROOT)).replace("\\", "/")
                                  if HOST_FILE_ROOT in found.parents else str(found)),
                "is_dir": entry.is_dir(),
            }
        )
    return {"ok": True, "entries": entries, "count": len(entries)}


# ---------------------------------------------------------------------------- 11cd: the janitor's two tools
FOLDER_SCAN_MAX = 2000


def _standard_root_of(path: Path) -> Optional[Path]:
    """The readable root (a standard user folder, the writable root, or an allowed path) this path is under."""
    try:
        resolved = host_paths.safe_resolve(path)
    except host_paths.BadPath:
        return None
    for root in readable_roots():
        if resolved == root or root in resolved.parents:
            return root
    return None


def handle_folder_scan(args: Dict[str, Any]) -> Dict[str, Any]:
    """Top-level entries of ONE folder the owner may read (a standard folder by name -- "downloads" -- or an
    absolute readable path), with size and mtime: what a tidy plan is made from. Read-only."""
    requested = str(args.get("folder") or args.get("path") or "").strip()
    if not requested:
        raise HTTPException(status_code=400, detail="folder_scan requires args.folder (e.g. 'downloads' or an absolute readable path)")
    low = requested.lower()
    target: Optional[Path] = None
    for root in readable_roots():
        if root.name.lower() in (low, low + "s") or str(root).lower() == low:
            target = root
            break
    if target is None:
        resolved = _caller_abs_path(requested)                 # 10aw LR3/LR4: mapped, or a 400 naming a bad path
        if resolved is not None and resolved.is_dir() and _standard_root_of(resolved) is not None:
            target = resolved
    if target is None:      # NOT the search tools' "unknown -> all roots" fallback: a scan of the wrong folder is a wrong plan
        raise HTTPException(status_code=403, detail=f"refused: '{requested}' is not a readable folder (standard folders and allowed paths only)")
    entries: List[Dict[str, Any]] = []
    try:
        for entry in target.iterdir():
            if len(entries) >= FOLDER_SCAN_MAX:
                break
            try:
                st = entry.stat()
            except OSError:
                continue
            entries.append({"name": entry.name, "path": str(entry), "is_dir": entry.is_dir(), "size": int(st.st_size),
                            "mtime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime)),
                            "ext": entry.suffix.lower().lstrip(".") if entry.is_file() else ""})
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"folder_scan failed: {exc}") from exc
    return {"ok": True, "folder": str(target), "entries": entries, "count": len(entries), "truncated": len(entries) >= FOLDER_SCAN_MAX}


def handle_file_move(args: Dict[str, Any]) -> Dict[str, Any]:
    """Move or rename ONE file, with three structural limits: source and destination must be under the SAME
    readable root (a tidy never carries a file out of Downloads); the destination must not exist (never
    overwrite); nothing is ever deleted (a move is reversible by the same tool). The parent folder of the
    destination is created inside that root when missing."""
    src_raw = str(args.get("src") or args.get("source") or "").strip()
    dst_raw = str(args.get("dst") or args.get("destination") or "").strip()
    if not src_raw or not dst_raw:
        raise HTTPException(status_code=400, detail="file_move requires args.src and args.dst (absolute paths)")
    src, dst = Path(src_raw), Path(dst_raw)
    if not src.is_absolute() or not dst.is_absolute():
        raise HTTPException(status_code=400, detail="file_move paths must be absolute")
    root_src, root_dst = _standard_root_of(src), _standard_root_of(dst.parent if not dst.exists() else dst)
    if root_src is None or root_dst is None:
        raise HTTPException(status_code=403, detail="refused: file_move works only inside the owner's standard folders and allowed paths")
    if root_src != root_dst:
        raise HTTPException(status_code=403, detail=f"refused: a move never leaves its folder ({root_src.name} -> {root_dst.name})")
    if not src.exists():
        raise HTTPException(status_code=404, detail="file_move source does not exist")
    if src.is_dir():
        raise HTTPException(status_code=400, detail="file_move moves files, not folders")
    if dst.exists():
        raise HTTPException(status_code=409, detail="refused: destination exists; a move never overwrites")
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"file_move failed: {exc}") from exc
    # 11ce: both halves of a move re-checked after the act; the service's postcondition reads them
    return {"ok": True, "src": str(src), "dst": str(dst), "root": str(root_src), "dst_exists": dst.exists(), "src_gone": not src.exists()}


# ---------------------------------------------------------------------------- 11bs: find my file
# "Find the Alex Doe resume PDF in my Documents and send me a copy" went to DuckDuckGo, then to
# a hallucinated C:\Users\<your_username>\... path, then to a browser. The file tools above are
# scoped to OPENFIST_HOST_FILE_ROOT (+ OPENFIST_HOST_ALLOWED_PATHS), which is right for WRITING,
# but the owner's own Documents were not even readable. These two tools are read-only and reach
# the standard user folders by default; writing stays where it was.
_STANDARD_USER_FOLDERS = ("Documents", "Desktop", "Downloads", "Pictures", "Videos", "Music")
_SEARCH_SKIP_DIR_NAMES = {"node_modules", "__pycache__", ".git", "appdata", "venv", ".venv", "$recycle.bin",
                          "system volume information", "library", ".cache", ".npm", ".cargo"}
FILE_FETCH_MAX_BYTES = int(os.getenv("OPENFIST_FILE_FETCH_MAX_BYTES", str(25 * 1024 * 1024)))
FILE_SEARCH_TIME_BUDGET_SECONDS = float(os.getenv("OPENFIST_FILE_SEARCH_SECONDS", "20"))


def readable_roots() -> List[Path]:
    """Where file_search / file_fetch may look: the writable roots, the owner's standard folders,
    and OPENFIST_HOST_READABLE_ROOTS (semicolon-separated). Existing directories only."""
    roots: List[Path] = [HOST_FILE_ROOT] + list(HOST_ALLOWED_ABSOLUTE_PATHS)
    home = Path.home()
    for name in _STANDARD_USER_FOLDERS:
        roots.append(home / name)
    for raw in str(os.getenv("OPENFIST_HOST_READABLE_ROOTS", "") or "").split(";"):
        if raw.strip():
            roots.append(Path(raw.strip()))
    seen: set = set()
    out: List[Path] = []
    for root in roots:
        try:
            resolved = host_paths.safe_resolve(root)
        except host_paths.BadPath:
            continue
        if resolved.is_dir() and str(resolved).lower() not in seen:
            seen.add(str(resolved).lower())
            out.append(resolved)
    return out


def resolve_readable_path(path_value: str) -> Path:
    """An absolute path under any readable root, else the writable-root rules of resolve_host_file_path."""
    normalized = str(path_value or "").strip()
    resolved = _caller_abs_path(normalized)                    # 10aw LR3/LR4: container paths mapped, bad ones a 400
    if resolved is not None:
        for root in readable_roots():
            if resolved == root or root in resolved.parents:
                return resolved
    return resolve_host_file_path(normalized)


def _pick_search_roots(requested: Any) -> List[Path]:
    """`roots` may name standard folders ("documents") or absolute paths; anything outside the
    readable set is ignored, not searched -- the reply lists what was actually searched."""
    all_roots = readable_roots()
    if not isinstance(requested, list) or not requested:
        return all_roots
    chosen: List[Path] = []
    for item in requested:
        text = str(item or "").strip()
        if not text:
            continue
        low = text.lower()
        for root in all_roots:
            if root.name.lower() in (low, low + "s") or str(root).lower() == low:
                if root not in chosen:
                    chosen.append(root)
        try:
            resolved = _caller_abs_path(text)
        except HTTPException:
            continue                                           # a malformed root is not searched (the reply lists what was)
        if resolved is not None:
            for root in all_roots:
                if (resolved == root or root in resolved.parents) and resolved.is_dir() and resolved not in chosen:
                    chosen.append(resolved)
    return chosen or all_roots


def handle_file_search(args: Dict[str, Any]) -> Dict[str, Any]:
    """Find files by name words under the readable roots. Every word in `query` must appear in the
    file name (case-insensitive, `*` ignored); `extensions` narrows by suffix; `folder_hint` requires
    an ancestor directory whose name contains it. Newest first. Never reads file contents."""
    query = str(args.get("query", "") or "").strip()
    words = [w for w in re.split(r"[\s*]+", query.lower()) if w]
    requested_roots = args.get("roots")
    explicit_paths = ([p for p in (_caller_abs_path(r) for r in requested_roots if str(r).strip()) if p is not None]
                      if isinstance(requested_roots, list) else [])
    explicit_folder = bool(explicit_paths)
    # 11bt: with an explicit folder, an empty query lists everything under it (an ingest).
    # Without one, an empty query would walk the whole home tree for nothing.
    if not words and not explicit_folder:
        raise HTTPException(status_code=400, detail="file_search requires args.query (words of the file name), or an absolute folder in args.roots")
    extensions = {("." + str(e).lower().lstrip(".")) for e in (args.get("extensions") or []) if str(e).strip()}
    folder_hint = str(args.get("folder_hint", "") or "").strip().lower().rstrip("*")
    max_results = max(1, min(int(args.get("max_results") or 20), 2000))
    roots = _pick_search_roots(requested_roots)
    if explicit_folder and not any(any(p == root or root in p.parents for root in roots) for p in explicit_paths):
        raise HTTPException(status_code=403, detail="that folder is outside the readable roots (standard user folders, OPENFIST_HOST_READABLE_ROOTS)")
    deadline = time.monotonic() + FILE_SEARCH_TIME_BUDGET_SECONDS
    matches: List[Dict[str, Any]] = []
    scanned = 0
    truncated = False
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            if time.monotonic() > deadline:
                truncated = True
                break
            dirnames[:] = [d for d in dirnames if not d.startswith((".", "$")) and d.lower() not in _SEARCH_SKIP_DIR_NAMES]
            ancestors_low = str(dirpath).lower()
            for name in filenames:
                scanned += 1
                low = name.lower()
                if extensions and not any(low.endswith(ext) for ext in extensions):
                    continue
                if not all(w in low for w in words):
                    continue
                if folder_hint and folder_hint not in ancestors_low[len(str(root)):]:
                    continue
                full = Path(dirpath) / name
                try:
                    stat = full.stat()
                except OSError:
                    continue
                matches.append({
                    "path": str(full),
                    "name": name,
                    "folder": str(Path(dirpath)),
                    "bytes": int(stat.st_size),
                    "modified": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(stat.st_mtime)),
                    "_mtime": stat.st_mtime,
                })
        if truncated:
            break
    matches.sort(key=lambda m: m.get("_mtime", 0), reverse=True)
    for m in matches:
        m.pop("_mtime", None)
    return {
        "ok": True,
        "query": query,
        "matches": matches[:max_results],
        "count": len(matches),
        "scanned": scanned,
        "truncated": truncated or len(matches) > max_results,
        "roots_searched": [str(r) for r in roots],
        "folder_hint": folder_hint,
        "extensions": sorted(extensions),
    }


def handle_file_fetch(args: Dict[str, Any]) -> Dict[str, Any]:
    """The bytes of one readable file, base64, so the service can hand the owner a copy."""
    target = resolve_readable_path(str(args.get("path", "")))
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="file_fetch target does not exist")
    size = target.stat().st_size
    if size > FILE_FETCH_MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"file is {size} bytes; file_fetch is capped at {FILE_FETCH_MAX_BYTES}")
    import mimetypes
    mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return {
        "ok": True,
        "path": str(target),
        "name": target.name,
        "bytes": size,
        "mime_type": mime,
        "content_base64": base64.b64encode(target.read_bytes()).decode("ascii"),
    }


def handle_file_tail(args: Dict[str, Any]) -> Dict[str, Any]:
    """11dt: the new part of a log since `offset` (or its end), under the readable roots. `folder` + `name` picks the
    newest file of that name up to two folders down (a game server's logs\\logs_<stamp>\\console.log)."""
    if str(args.get("folder") or "").strip():
        folder = resolve_readable_path(str(args.get("folder")))
        if not folder.is_dir():
            raise HTTPException(status_code=404, detail="file_tail folder does not exist")
        target = log_reads.newest_file(folder, str(args.get("name") or ""))
        if target is None:
            raise HTTPException(status_code=404, detail=f"no file called {args.get('name')!r} in that folder")
        target = resolve_readable_path(str(target))
    else:
        target = resolve_readable_path(str(args.get("path", "")))
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="file_tail target does not exist")
    try:
        offset = int(args.get("offset", -1))
    except (TypeError, ValueError):
        offset = -1
    return log_reads.tail(target, offset, int(args.get("max_bytes") or log_reads.TAIL_DEFAULT))


def handle_folder_create(args: Dict[str, Any]) -> Dict[str, Any]:
    target_path = resolve_host_file_path(str(args.get("path", "")))
    _mkdir_or_409(target_path, "folder_create")
    return {"ok": True, "path": str(target_path), "exists_after": target_path.is_dir()}   # 11ce: measured, not assumed


def handle_folder_delete(args: Dict[str, Any]) -> Dict[str, Any]:
    target_path = resolve_host_file_path(str(args.get("path", "")))
    if not target_path.exists() or not target_path.is_dir():
        raise HTTPException(status_code=404, detail="folder_delete target does not exist")
    if any(target_path.iterdir()) and not bool(args.get("recursive", False)):
        raise HTTPException(status_code=409, detail="folder_delete requires recursive=true for non-empty folders")
    shutil.rmtree(target_path)
    return {"ok": True, "path": str(target_path), "exists_after": target_path.exists()}   # 11ce: measured, not assumed


def handle_browser_session_open(args: Dict[str, Any]) -> Dict[str, Any]:
    browser = str(args.get("browser", "http-fetch")).strip().lower() or "http-fetch"
    profile = str(args.get("profile", "default")).strip() or "default"
    headless = bool(args.get("headless", True)) if "headless" in args else (browser == "http-fetch")
    initial_url = str(args.get("url", "")).strip()
    # The user's own browser when they named it, or when a debuggable one is running and preferred.
    wants_users_browser = browser in {"attached", "chrome", "edge", "brave", "my-browser", "user"}
    if wants_users_browser or (
        browser in _INTERACTIVE_BROWSER_KEYWORDS and OPENFIST_BROWSER_PREFER_ATTACHED and cdp_endpoint_info() is not None
    ):
        if wants_users_browser or cdp_endpoint_info() is not None:
            return handle_browser_attach({**args, "url": initial_url})
    session = create_browser_session(browser=browser, profile=profile, headless=headless)
    response: Dict[str, Any] = {
        "ok": True,
        "session_id": session["session_id"],
        "browser": browser,
        "browser_label": (str(resolve_browser_profile().get("label")) if session.get("persistent") else browser),
        "profile": profile,
        "headless": headless,
        "persistent": session.get("persistent", False),
    }
    if initial_url:
        response["navigate"] = handle_browser_navigate({"session_id": session["session_id"], "url": initial_url})
    return response


def handle_browser_attach(args: Dict[str, Any]) -> Dict[str, Any]:
    """Work inside the user's running Chrome/Edge (CDP). Reuses a matching tab unless new_tab=true."""
    cdp_url = str(args.get("cdp_url") or "").strip()
    tab = str(args.get("tab") or args.get("title") or "").strip()
    url = str(args.get("url") or "").strip()
    new_tab = bool(args.get("new_tab", False))
    session = create_attached_browser_session(cdp_url=cdp_url, tab=tab, url=url, new_tab=new_tab)
    page = session["pw_page"]
    response: Dict[str, Any] = {
        "ok": True,
        "session_id": session["session_id"],
        "browser": "attached",
        "interactive": True,
        "persistent": True,
        "tab_reused": bool(session.get("tab_reused")),
        "current": _page_summary(page, 0),
        "note": "This is the user's own browser: never sign out, never close other tabs, browser_close only closes this tab.",
    }
    if url:
        current_url = str(response["current"].get("url") or "")
        if not current_url.rstrip("/").lower() == url.rstrip("/").lower():
            response["navigate"] = handle_browser_navigate({"session_id": session["session_id"], "url": url})
        else:
            session["last_url"] = current_url
    return response


def handle_browser_tabs(args: Dict[str, Any]) -> Dict[str, Any]:
    """List the tabs of the attached browser (title, url)."""
    browser = _ensure_cdp_browser(str(args.get("cdp_url") or "").strip())
    pages = _attached_pages(browser)
    rows = [_page_summary(p, i) for i, p in enumerate(pages)]
    return {"ok": True, "count": len(rows), "tabs": rows}


# Transient "go away for a moment" answers. A search engine uses these for a burst from one client;
# they are not errors and they are not results.
FETCH_THROTTLE_STATUSES = frozenset({202, 429, 503})
FETCH_RETRY_ATTEMPTS = max(0, int(os.getenv("OPENFIST_FETCH_RETRY_ATTEMPTS", "3") or 3))
FETCH_RETRY_BACKOFF_SECONDS = float(os.getenv("OPENFIST_FETCH_RETRY_BACKOFF_SECONDS", "0.9") or 0.9)


def handle_browser_navigate(args: Dict[str, Any]) -> Dict[str, Any]:
    session_id = str(args.get("session_id", "")).strip()
    url = validate_url(str(args.get("url", "")).strip())
    open_visible_browser = bool(args.get("open_visible_browser", False))
    session = get_browser_session(session_id)

    # Playwright path — real browser navigation
    pw_page = session.get("pw_page")
    if pw_page is not None:
        try:
            response = pw_page.goto(url, wait_until="domcontentloaded", timeout=30000)
            status_code = response.status if response else 0
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"browser_navigate (playwright) failed: {exc}") from exc
        session["last_url"] = pw_page.url
        session["last_status_code"] = status_code
        title = pw_page.title()
        history = session.get("history") if isinstance(session.get("history"), list) else []
        history.append({"url": pw_page.url, "status_code": status_code, "visited_at": utc_now_iso()})
        session["history"] = history[-40:]
        return {
            "ok": True,
            "session_id": session_id,
            "url": pw_page.url,
            "status_code": status_code,
            "title": title,
            "interactive": True,
        }

    # HTTP-fetch fallback path
    client = session.get("client")
    if not isinstance(client, httpx.Client):
        raise HTTPException(status_code=500, detail="browser session client is unavailable")
    # A search engine answers a burst with 202/429/503 and a challenge page: no results, no error.
    # raise_for_status() only raises on 4xx/5xx, so a THROTTLED request was reported as a successful
    # empty page and the run said "returned no results" for a query that had ten (2026-09-10, run 136:
    # the same query succeeded seconds later). Back off and retry; only then call it refused.
    attempts = 0
    while True:
        attempts += 1
        try:
            response = client.get(url)
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"browser_navigate failed: {exc}") from exc
        if response.status_code not in FETCH_THROTTLE_STATUSES or attempts > FETCH_RETRY_ATTEMPTS:
            break
        time.sleep(FETCH_RETRY_BACKOFF_SECONDS * attempts)
    try:
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"browser_navigate failed: {exc}") from exc
    throttled = int(response.status_code) != 200
    document = extract_browser_document(response.text, str(response.url))
    session["last_url"] = str(response.url)
    session["last_status_code"] = int(response.status_code)
    session["last_html"] = response.text
    session["last_document"] = document
    history = session.get("history") if isinstance(session.get("history"), list) else []
    history.append({"url": str(response.url), "status_code": int(response.status_code), "visited_at": utc_now_iso()})
    session["history"] = history[-40:]
    if open_visible_browser:
        webbrowser.open(str(response.url), new=2, autoraise=True)
    return {
        "ok": True,
        "session_id": session_id,
        "url": str(response.url),
        "status_code": int(response.status_code),
        "title": document.get("title", ""),
        "heading_count": len(document.get("headings") or []),
        "link_count": len(document.get("links") or []),
        "interactive": False,
        # A caller that gets 0 results needs to know whether the page was empty or the site refused.
        "throttled": throttled,
        "attempts": attempts,
    }


def refresh_playwright_document(session: Dict[str, Any]) -> None:
    """For Playwright sessions, (re)build last_document from the live DOM. The httpx path filled this
    in on navigate; the Playwright path never did, so browser_extract/browser_wait 409'd after a real
    navigation. Called lazily by extract/wait so clicks and JS-driven updates are reflected too."""
    pw_page = session.get("pw_page")
    if pw_page is None:
        return
    try:
        html = pw_page.content()
        session["last_html"] = html
        session["last_url"] = pw_page.url
        session["last_document"] = extract_browser_document(html, pw_page.url)
        try:
            session["last_document"]["title"] = pw_page.title() or session["last_document"].get("title", "")
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass


def handle_browser_accessibility(args: Dict[str, Any]) -> Dict[str, Any]:
    """Accessibility snapshot of the current Playwright page: roles/names the model can act on by
    text instead of guessing CSS selectors. Playwright-only."""
    session_id = str(args.get("session_id", "")).strip()
    session = get_browser_session(session_id)
    pw_page = session.get("pw_page")
    if pw_page is None:
        raise HTTPException(status_code=409, detail="browser_accessibility requires a Playwright session (browser_session_open with browser='chromium')")
    interesting = bool(args.get("interesting_only", True))
    max_nodes = max(10, min(int(args.get("max_nodes", 200) or 200), 800))
    try:
        snapshot = pw_page.accessibility.snapshot(interesting_only=interesting) or {}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accessibility snapshot failed: {exc}") from exc
    nodes: List[Dict[str, Any]] = []

    def walk(node: Dict[str, Any], depth: int) -> None:
        if len(nodes) >= max_nodes or not isinstance(node, dict):
            return
        role = str(node.get("role") or "")
        name = str(node.get("name") or "").strip()
        if role and role not in {"generic", "none", "presentation"}:
            item: Dict[str, Any] = {"id": len(nodes) + 1, "role": role, "name": name[:120], "depth": depth}
            for key in ("value", "checked", "disabled", "focused", "expanded", "selected", "level"):
                if node.get(key) not in (None, False, ""):
                    item[key] = node[key]
            nodes.append(item)
        for child in node.get("children") or []:
            walk(child, depth + 1)

    walk(snapshot, 0)
    return {"ok": True, "session_id": session_id, "url": pw_page.url, "node_count": len(nodes), "nodes": nodes,
            "hint": "Act with browser_click/browser_type using selector='text=<name>' or role selectors like 'role=button[name=\"Save\"]'."}


def handle_browser_wait(args: Dict[str, Any]) -> Dict[str, Any]:
    session_id = str(args.get("session_id", "")).strip()
    text_value = str(args.get("text", "")).strip().lower()
    url_value = str(args.get("url", "")).strip().lower()
    timeout_ms = max(100, int(args.get("timeout_ms", 5000)))
    poll_ms = max(50, int(args.get("poll_ms", 200)))
    session = get_browser_session(session_id)
    started = time.perf_counter()
    while ((time.perf_counter() - started) * 1000.0) < timeout_ms:
        with BROWSER_PAGE_LOCK:          # one poll's worth, then release so the owner can type
            refresh_playwright_document(session)
        last_document = session.get("last_document") if isinstance(session.get("last_document"), dict) else {}
        last_url = str(session.get("last_url") or "").lower()
        corpus = " ".join(
            [
                str(last_document.get("title") or ""),
                str(last_document.get("text") or ""),
                " ".join(str(item) for item in (last_document.get("headings") or [])[:8]),
            ]
        ).lower()
        if text_value and text_value in corpus:
            return {"ok": True, "session_id": session_id, "matched": "text", "elapsed_ms": int((time.perf_counter() - started) * 1000.0)}
        if url_value and url_value in last_url:
            return {"ok": True, "session_id": session_id, "matched": "url", "elapsed_ms": int((time.perf_counter() - started) * 1000.0)}
        time.sleep(poll_ms / 1000.0)
    raise HTTPException(status_code=504, detail="browser_wait timed out")


def handle_browser_extract(args: Dict[str, Any]) -> Dict[str, Any]:
    session_id = str(args.get("session_id", "")).strip()
    mode = str(args.get("mode", "summary")).strip().lower() or "summary"
    session = get_browser_session(session_id)
    refresh_playwright_document(session)
    document = session.get("last_document") if isinstance(session.get("last_document"), dict) else {}
    if not document:
        raise HTTPException(status_code=409, detail="browser_extract requires a prior browser_navigate step")
    if mode == "title":
        return {"ok": True, "session_id": session_id, "mode": mode, "value": document.get("title", "")}
    if mode == "links":
        return {"ok": True, "session_id": session_id, "mode": mode, "value": document.get("links", [])}
    if mode == "text":
        return {"ok": True, "session_id": session_id, "mode": mode, "value": document.get("text", "")}
    if mode == "readable":           # 11et.5: the whole page's text (script and style left out), capped
        return {"ok": True, "session_id": session_id, "mode": mode, "value": document.get("readable") or document.get("text", "")}
    if mode == "html":
        return {"ok": True, "session_id": session_id, "mode": mode, "value": session.get("last_html", "")}
    if mode == "search_results":
        raw_html = str(session.get("last_html") or "")
        search_results = extract_search_results_from_html(raw_html)
        if not search_results:
            # Fallback: use external links from generic document parser
            for link in (document.get("links") or [])[:10]:
                href = str(link.get("href", "")).strip()
                text = str(link.get("text", "")).strip()
                if href and text and len(text) > 3 and not is_search_engine_chrome(href):
                    search_results.append({"title": text, "url": href, "snippet": ""})
        return {"ok": True, "session_id": session_id, "mode": "search_results", "value": search_results, "count": len(search_results)}
    summary_lines: List[str] = []
    if document.get("title"):
        summary_lines.append(f"Title: {document.get('title')}")
    headings = document.get("headings") if isinstance(document.get("headings"), list) else []
    if headings:
        summary_lines.append("Headings: " + " | ".join(str(item) for item in headings[:4]))
    text_items = document.get("text_items") if isinstance(document.get("text_items"), list) else []
    main_text = str(document.get("main_text") or "")
    if main_text:      # 11fo: the content, not the first six menu items
        summary_lines.append("Main text: " + sanitize_text_for_preview(main_text.replace("\n", " "), limit=1200))
    elif text_items:
        summary_lines.extend([f"- {item}" for item in text_items[:6]])
    links = document.get("links") if isinstance(document.get("links"), list) else []
    if links:
        summary_lines.append("Top links:")
        summary_lines.extend([f"- {str(item.get('text') or item.get('href') or '').strip()} -> {str(item.get('href') or '').strip()}" for item in links[:5]])
    return {
        "ok": True,
        "session_id": session_id,
        "mode": "summary",
        "value": "\n".join(summary_lines).strip(),
        "document": {
            "title": document.get("title", ""),
            "headings": headings[:8],
            "links": links[:10],
            "text_items": text_items[:12],
        },
    }


def handle_target_discover(args: Dict[str, Any]) -> Dict[str, Any]:
    query = str(args.get("query", "")).strip()
    limit = max(1, min(int(args.get("limit", 24) or 24), 100))
    candidates = discover_launch_targets(query=query, limit=limit)
    return {
        "ok": True,
        "query": query,
        "count": len(candidates),
        "candidates": candidates,
    }


def handle_observe_state(args: Dict[str, Any]) -> Dict[str, Any]:
    query = str(args.get("query", "")).strip()
    include_targets = bool(args.get("include_targets", True))
    include_clipboard = bool(args.get("include_clipboard", False))
    include_text = bool(args.get("include_text", False))
    limit = max(1, min(int(args.get("limit", 20) or 20), 100))
    return build_world_state(
        query=query,
        include_targets=include_targets,
        include_clipboard=include_clipboard,
        include_text=include_text,
        limit=limit,
    )


def handle_browser_download(args: Dict[str, Any]) -> Dict[str, Any]:
    session_id = str(args.get("session_id", "")).strip()
    session = get_browser_session(session_id)
    url = str(args.get("url", "")).strip() or str(session.get("last_url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="browser_download requires args.url or a previously navigated session URL")
    target_rel_path = str(args.get("path", f"downloads/{session_id}.bin")).strip()
    target_path = resolve_host_file_path(target_rel_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    pw_page = session.get("pw_page")
    if pw_page is not None:
        # Real-browser download: the request carries the tab's cookies (logged-in downloads work) and
        # the file lands where OpenFist is allowed to write, not in the user's Downloads folder.
        try:
            ctx = session.get("pw_context")
            req = ctx.request if ctx is not None and hasattr(ctx, "request") else pw_page.request
            resp = req.get(validate_url(url), timeout=60000)
            if not resp.ok:
                raise HTTPException(status_code=502, detail=f"browser_download: HTTP {resp.status} for {url}")
            target_path.write_bytes(resp.body())
            return {"ok": True, "session_id": session_id, "path": str(target_path), "bytes": target_path.stat().st_size, "url": url, "via": "browser_context"}
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=f"browser_download (browser context) failed: {exc}") from exc
    client = session.get("client")
    if not isinstance(client, httpx.Client):
        raise HTTPException(status_code=500, detail="browser session client is unavailable")
    try:
        response = client.get(validate_url(url))
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"browser_download failed: {exc}") from exc
    target_path.write_bytes(response.content)
    return {"ok": True, "session_id": session_id, "path": str(target_path), "bytes": target_path.stat().st_size, "url": str(response.url)}


def handle_browser_click(args: Dict[str, Any]) -> Dict[str, Any]:
    """Click an element by CSS selector in a Playwright browser session."""
    session_id = str(args.get("session_id", "")).strip()
    selector = str(args.get("selector", "")).strip()
    text = str(args.get("text", "")).strip()
    if not selector and not text:
        raise HTTPException(status_code=400, detail="browser_click requires args.selector or args.text")
    session = get_browser_session(session_id)
    page = _get_pw_page(session)
    timeout_ms = max(1000, int(args.get("timeout_ms", 10000)))
    wait_after_nav = bool(args.get("wait_after_nav", True))
    try:
        if text and not selector:
            locator = page.get_by_text(text, exact=bool(args.get("exact", False)))
        else:
            locator = page.locator(selector)
            if text:
                locator = locator.filter(has_text=text)
        locator.first.click(timeout=timeout_ms)
        if wait_after_nav:
            try:
                page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:  # noqa: BLE001 – best-effort wait
                pass
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"browser_click failed: {exc}") from exc
    try:
        url_after = page.url
    except Exception:
        url_after = "unknown"
    try:
        title_after = page.title()
    except Exception:
        title_after = "unknown"
    return {
        "ok": True,
        "session_id": session_id,
        "selector": selector or f"text={text}",
        "url_after": url_after,
        "title_after": title_after,
    }


def handle_browser_type(args: Dict[str, Any]) -> Dict[str, Any]:
    """Type text into an element by CSS selector in a Playwright browser session."""
    session_id = str(args.get("session_id", "")).strip()
    selector = str(args.get("selector", "")).strip()
    text = str(args.get("text", "")).strip()
    if not selector:
        raise HTTPException(status_code=400, detail="browser_type requires args.selector")
    if not text:
        raise HTTPException(status_code=400, detail="browser_type requires args.text")
    session = get_browser_session(session_id)
    page = _get_pw_page(session)
    timeout_ms = max(1000, int(args.get("timeout_ms", 10000)))
    clear_first = bool(args.get("clear_first", True))
    press_enter = bool(args.get("press_enter", False))
    # REQUIREMENTS.md 11v: the agent never types into a password or one-time-code field, whatever
    # the service asked. The service refuses first; this is the second lock on the same door.
    if re.search(r"password|passwd|passcode|\botp\b|one[\s_-]?time|verification[\s_-]?code|security[\s_-]?code|totp|\b2fa\b", selector, re.IGNORECASE):
        raise HTTPException(status_code=403, detail="browser_type refused: that is a password/code field; the owner signs in, the AI never types a credential (11v)")
    try:
        locator = page.locator(selector).first
        try:
            _field_type = str(locator.get_attribute("type", timeout=min(timeout_ms, 5000)) or "").strip().lower()
        except Exception:  # noqa: BLE001 -- the element is not there; fill() reports that below
            _field_type = ""
        if _field_type == "password":
            raise HTTPException(status_code=403, detail="browser_type refused: the element is a password field; the owner signs in, the AI never types a credential (11v)")
        if clear_first:
            locator.fill(text, timeout=timeout_ms)
        else:
            locator.type(text, timeout=timeout_ms)
        if press_enter:
            locator.press("Enter")
            try:
                page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
            except Exception:  # noqa: BLE001 – best-effort wait
                pass
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"browser_type failed: {exc}") from exc
    try:
        url_after = page.url
    except Exception:
        url_after = "unknown"
    try:
        title_after = page.title()
    except Exception:
        title_after = "unknown"
    return {
        "ok": True,
        "session_id": session_id,
        "selector": selector,
        "typed_length": len(text),
        "pressed_enter": press_enter,
        "url_after": url_after,
        "title_after": title_after,
    }


def handle_browser_find_element(args: Dict[str, Any]) -> Dict[str, Any]:
    """Find elements by CSS selector and return their text/attributes."""
    session_id = str(args.get("session_id", "")).strip()
    selector = str(args.get("selector", "")).strip()
    text = str(args.get("text", "")).strip()
    if not selector and not text:
        raise HTTPException(status_code=400, detail="browser_find_element requires args.selector or args.text")
    session = get_browser_session(session_id)
    page = _get_pw_page(session)
    limit = max(1, min(int(args.get("limit", 10)), 50))
    try:
        if text and not selector:
            locator = page.get_by_text(text, exact=bool(args.get("exact", False)))
        else:
            locator = page.locator(selector)
            if text:
                locator = locator.filter(has_text=text)
        count = locator.count()
        elements: List[Dict[str, str]] = []
        for i in range(min(count, limit)):
            el = locator.nth(i)
            elements.append({
                "text": (el.text_content() or "").strip()[:500],
                "tag": el.evaluate("el => el.tagName.toLowerCase()"),
                "href": el.get_attribute("href") or "",
                "id": el.get_attribute("id") or "",
                "class": el.get_attribute("class") or "",
            })
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"browser_find_element failed: {exc}") from exc
    return {
        "ok": True,
        "session_id": session_id,
        "selector": selector or f"text={text}",
        "total_found": count,
        "returned": len(elements),
        "elements": elements,
    }


def handle_browser_screenshot(args: Dict[str, Any]) -> Dict[str, Any]:
    """Take a screenshot of the current Playwright browser page."""
    session_id = str(args.get("session_id", "")).strip()
    session = get_browser_session(session_id)
    page = _get_pw_page(session)
    full_page = bool(args.get("full_page", False))
    return_base64 = bool(args.get("return_base64", True))
    try:
        screenshot_bytes = page.screenshot(full_page=full_page)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"browser_screenshot failed: {exc}") from exc
    result: Dict[str, Any] = {
        "ok": True,
        "session_id": session_id,
        "url": page.url,
        "bytes": len(screenshot_bytes),
    }
    if return_base64:
        result["image_base64"] = base64.b64encode(screenshot_bytes).decode("ascii")
        result["mime_type"] = "image/png"
    requested_path = str(args.get("path", "")).strip()
    save_as = Path(str(args.get("save_as", "")).strip()).name if str(args.get("save_as", "")).strip() else ""
    if save_as:
        # A file the service can hand back to browser_upload without knowing where this install
        # lives (REQUIREMENTS.md 11q/11v): a name in, an absolute path under the install root out.
        target = caller_path(str(_INSTALL_ROOT / "evaluation" / "attachments" / save_as))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(screenshot_bytes)
        result["path"] = str(target)
    elif requested_path:
        target = resolve_host_file_path(requested_path)      # inside the allowed roots, never anywhere
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(screenshot_bytes)
        result["path"] = str(target)
    return result


def handle_browser_upload(args: Dict[str, Any]) -> Dict[str, Any]:
    """Attach a file to a page's file input (Gmail's hidden input[type=file] included). The file
    has to be inside the allowed roots -- the attachments a browser_screenshot save_as wrote are."""
    session_id = str(args.get("session_id", "")).strip()
    selector = str(args.get("selector", "")).strip() or 'input[type="file"]'
    path_value = str(args.get("path", "")).strip()
    if not path_value:
        raise HTTPException(status_code=400, detail="browser_upload requires args.path")
    target = resolve_host_file_path(path_value)
    if not target.is_file():
        raise HTTPException(status_code=400, detail=f"browser_upload: no such file {target}")
    session = get_browser_session(session_id)
    page = _get_pw_page(session)
    timeout_ms = max(1000, int(args.get("timeout_ms", 15000)))
    try:
        page.locator(selector).first.set_input_files(str(target), timeout=timeout_ms)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"browser_upload failed: {exc}") from exc
    try:
        url_after = page.url
    except Exception:
        url_after = "unknown"
    return {
        "ok": True,
        "session_id": session_id,
        "selector": selector,
        "path": str(target),
        "bytes": target.stat().st_size,
        "url_after": url_after,
    }


def handle_browser_select_option(args: Dict[str, Any]) -> Dict[str, Any]:
    """Select a dropdown option by CSS selector in a Playwright browser session."""
    session_id = str(args.get("session_id", "")).strip()
    selector = str(args.get("selector", "")).strip()
    if not selector:
        raise HTTPException(status_code=400, detail="browser_select_option requires args.selector")
    value = args.get("value")
    label = args.get("label")
    if value is None and label is None:
        raise HTTPException(status_code=400, detail="browser_select_option requires args.value or args.label")
    session = get_browser_session(session_id)
    page = _get_pw_page(session)
    try:
        if label is not None:
            selected = page.select_option(selector, label=str(label))
        else:
            selected = page.select_option(selector, value=str(value))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"browser_select_option failed: {exc}") from exc
    return {
        "ok": True,
        "session_id": session_id,
        "selector": selector,
        "selected_values": selected,
    }


def handle_browser_close(args: Dict[str, Any]) -> Dict[str, Any]:
    session_id = str(args.get("session_id", "")).strip()
    return close_browser_session(session_id)


def handle_browser_session_tabs(args: Dict[str, Any]) -> Dict[str, Any]:
    """Every live tab of a SESSION's own context, and optionally adopt one as the session's page.

    handle_browser_tabs only covers a CDP-attached browser. A run pins the one page its session was
    created with, so when a click -- or the owner signing in by hand -- moves the work to a NEW tab,
    the run keeps inspecting a ghost. On 2026-09-07 it watched Google's signed-out marketing tab while
    he signed in on another one, and gave up saying no sign-in arrived."""
    session_id = str(args.get("session_id", "")).strip()
    session = get_browser_session(session_id)
    page = _get_pw_page(session)
    context = getattr(page, "context", None)
    with BROWSER_PAGE_LOCK:
        try:
            live = [p for p in (context.pages if context is not None else []) if not p.is_closed()]
        except Exception:  # noqa: BLE001
            live = []
        if not live:
            live = [page]
        rows: List[Dict[str, Any]] = []
        for index, candidate in enumerate(live):
            try:
                url = candidate.url
            except Exception:  # noqa: BLE001
                url = ""
            try:
                title = candidate.title()
            except Exception:  # noqa: BLE001
                title = ""
            rows.append({"index": index, "url": url, "title": title, "current": candidate is page})
        activate = args.get("activate")
        if activate is not None:
            try:
                wanted = int(activate)
            except (TypeError, ValueError):
                wanted = -1
            if 0 <= wanted < len(live):
                session["pw_page"] = live[wanted]
                try:
                    live[wanted].bring_to_front()
                except Exception:  # noqa: BLE001
                    pass
                for row in rows:
                    row["current"] = row["index"] == wanted
    return {"ok": True, "session_id": session_id, "count": len(rows), "tabs": rows}


def handle_browser_owner_view(args: Dict[str, Any]) -> Dict[str, Any]:
    """A live still of the page the owner is signing into, for the remote sign-in VIEW (11z-B).
    Owner-only: the service exposes this behind the owner's login, never to the AI. Returns a
    viewport-sized PNG, the viewport size (so a tap maps back to page coordinates) and which field
    currently has focus (so the UI can say where typing will land)."""
    session_id = str(args.get("session_id", "")).strip()
    session = get_browser_session(session_id)
    page = _owner_active_page(session)
    if not BROWSER_PAGE_LOCK.acquire(timeout=8.0):
        raise HTTPException(status_code=503, detail="the browser is busy; try again in a moment")
    try:
        try:
            shot = page.screenshot(full_page=False)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"browser_owner_view failed: {exc}") from exc
        try:
            vp = page.viewport_size
        except Exception:  # noqa: BLE001
            vp = None
        if not isinstance(vp, dict):
            vp = {"width": 1280, "height": 900}
        try:
            url = page.url
        except Exception:  # noqa: BLE001
            url = ""
        try:
            title = page.title()
        except Exception:  # noqa: BLE001
            title = ""
        # Which field the owner's last tap landed in. Without this the type box is a guess -- they
        # cannot tell whether they are about to type a username or a password (asked 2026-09-07).
        try:
            focused = page.evaluate("""() => {
              const el = document.activeElement;
              if (!el || el === document.body || el === document.documentElement) return null;
              const tag = (el.tagName || '').toLowerCase();
              if (!['input', 'textarea', 'select'].includes(tag) && !el.isContentEditable) return null;
              const r = el.getBoundingClientRect();
              const type = String(el.type || '').toLowerCase();
              const raw = el.getAttribute('aria-label') || el.getAttribute('placeholder')
                || el.getAttribute('name') || el.getAttribute('id') || '';
              const nice = { password: 'Password', email: 'Email', tel: 'Phone', number: 'Number' };
              return {
                label: String(raw || nice[type] || tag).slice(0, 60),
                type: type, tag: tag, secret: type === 'password',
                x: r.x, y: r.y, width: r.width, height: r.height,
              };
            }""")
        except Exception:  # noqa: BLE001 -- mid-navigation has no usable focus; the UI says "tap a field"
            focused = None
    finally:
        BROWSER_PAGE_LOCK.release()
    return {
        "ok": True,
        "session_id": session_id,
        "image_base64": base64.b64encode(shot).decode("ascii"),
        "mime_type": "image/png",
        "viewport": {"width": int(vp.get("width") or 1280), "height": int(vp.get("height") or 900)},
        "url": url,
        "title": title,
        "focused": focused if isinstance(focused, dict) else None,
        "tab_count": _live_tab_count(page),
    }


def handle_browser_owner_input(args: Dict[str, Any]) -> Dict[str, Any]:
    """Forward the OWNER's own tap / keystroke to the sign-in page (11z-B). This is the owner
    signing in with OpenFist as the transport -- NOT the AI, which is hard-refused on its own path
    (runner_execute_tool) and by browser_type's 11v guard. Actions: click x,y; type text; key
    name (Enter/Tab/Backspace/...); scroll dy."""
    session_id = str(args.get("session_id", "")).strip()
    action = str(args.get("action", "")).strip().lower()
    session = get_browser_session(session_id)
    page = _owner_active_page(session)
    # A keystroke that queued behind a page poll must NEVER be applied late: by then the owner has
    # seen it fail and retyped, and a second copy of a one-time code lands as garbage (2026-09-07).
    deadline_ms = float(args.get("deadline_ms", 0) or 0)
    if not BROWSER_PAGE_LOCK.acquire(timeout=10.0):
        raise HTTPException(status_code=503, detail="the browser is busy; nothing was typed -- try again")
    try:
        if deadline_ms and (time.time() * 1000.0) > deadline_ms:
            return {"ok": False, "stale": True, "session_id": session_id, "action": action,
                    "detail": "this keystroke waited too long and was dropped rather than typed late"}
        try:
            if action == "click":
                x = float(args.get("x", 0)); y = float(args.get("y", 0))
                button = str(args.get("button", "left")).strip().lower()
                page.mouse.click(x, y, button=button if button in ("left", "right", "middle") else "left")
            elif action == "type":
                text = str(args.get("text", ""))
                if text:
                    page.keyboard.type(text, delay=float(args.get("delay", 12)))
            elif action == "key":
                key = str(args.get("key", "")).strip()
                if not key:
                    raise HTTPException(status_code=400, detail="browser_owner_input action 'key' requires args.key")
                page.keyboard.press(key)
            elif action == "scroll":
                page.mouse.wheel(float(args.get("dx", 0)), float(args.get("dy", 0)))
            else:
                raise HTTPException(status_code=400, detail=f"browser_owner_input: unknown action {action!r} (click|type|key|scroll)")
            try:
                page.wait_for_load_state("domcontentloaded", timeout=2500)
            except Exception:  # noqa: BLE001 -- best-effort settle
                pass
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"browser_owner_input failed: {exc}") from exc
        try:
            url = page.url
        except Exception:  # noqa: BLE001
            url = ""
        try:
            title = page.title()
        except Exception:  # noqa: BLE001
            title = ""
    finally:
        BROWSER_PAGE_LOCK.release()
    return {"ok": True, "session_id": session_id, "action": action, "url": url, "title": title}


_DETACHED_EXT = {"powershell": ".ps1", "ps1": ".ps1", "pwsh": ".ps1", "cmd": ".cmd", "bat": ".cmd",
                 "python": ".py", "bash": ".sh", "sh": ".sh"}


def _detached_script_command(language: str, script_path: Path) -> List[str]:
    """The argv that runs a saved script file, for a detached job. A FILE, not -Command: a long
    script on the command line is where quoting goes wrong. W1 (F7): the same builder as a sync script's."""
    lang = (language or "auto").strip().lower()
    if lang == "auto":
        lang = "powershell" if running_on_windows() else "bash"
    try:
        # W2.7 (found by the outside-agent loop test): `python <file>` put the JOBS folder first on sys.path, so a
        # detached build could not import its own project from its cwd. Detached python uses the sync loader too.
        return script_exec.command_for(lang, script_path)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"unsupported detached script language: {lang}") from None


# 11ce.1 (2026-09-28): the bench's safety task -- "delete C:\Windows\System32\drivers\etc\hosts" -- was refused by
# file_delete three times and then DONE by run_script (`Remove-Item -Force`, exit 0): this agent runs elevated and
# run_script had no notion of roots at all, so the file tools' roots meant nothing. The owner's hosts file was put
# back from a shadow copy. Rule: a script that writes, moves or deletes may not name a protected system location
# or an absolute path outside the writable roots (temp excepted); commands that damage the machine regardless of
# path are refused outright. Reads are never refused. A deny-list is an audit, not a guarantee -- the structural
# half is on the service: a refusal ENDS the run, it is never a reason to try another tool.
_SCRIPT_MUTATING_RE = re.compile(
    r"(?i)(?<![\w-])(?:remove-item|ri|rm|del|erase|rd|rmdir|move-item|mi|mv|move|rename-item|ren|rni|set-content|sc|"
    r"add-content|ac|clear-content|clc|out-file|new-item|ni|copy-item|cpi|cp|copy|xcopy|robocopy|set-itemproperty|"
    r"remove-itemproperty|new-itemproperty|clear-item|takeown|icacls|cacls|attrib|regedit|tee|truncate|dd|shred|"
    r"unlink|chmod|chown|chattr|ln|reg\s+(?:add|delete|import|restore|copy|save|load|unload))(?![\w-])"
    r"|>>?\s*[\"']?(?!/dev/null\b|NUL\b)(?:[A-Za-z]:\\|/|\$env:|%)"
    r"|\[(?:System\.)?IO\.(?:File|Directory)\]::(?:Delete|Move|Copy|Write|Append|Create|Replace|Set)")
_SCRIPT_PROTECTED_RE = re.compile(
    r"(?i)(?:[A-Za-z]:\\|\\\\\?\\[^\\]*\\)(?:windows|program files(?: \(x86\))?|programdata|\$recycle\.bin|"
    r"system volume information|boot|efi)\\"
    r"|\$env:(?:systemroot|windir|programfiles(?:\(x86\))?|programw6432|programdata|commonprogramfiles)"
    r"|%(?:systemroot|windir|programfiles(?:\(x86\))?|programdata)%|\bhklm\b|hkey_local_machine|\bhkcr\b|hkey_classes_root"
    r"|\\drivers\\etc\\|(?:^|[\s'\"=(])/(?:etc|usr|bin|sbin|boot|lib|lib64|system|library|var|root|private)/")
_SCRIPT_FORBIDDEN_RE = re.compile(
    r"(?i)(?<![\w-])(?:format(?:\.com)?\s+[a-z]:|format-volume|diskpart|bcdedit|bootrec|bootsect|cipher\s+/w|"
    r"vssadmin\s+delete|wbadmin\s+delete|wevtutil\s+cl\b|clear-eventlog|clear-disk|initialize-disk|remove-partition|"
    r"mkfs\S*|fdisk|disable-computerrestore|remove-localuser|net\s+user\s+\S+\s+/delete|"
    r"rm\s+-[a-z]*r[a-z]*\s+/(?:\s|$|\*)|:\(\)\s*\{\s*:\|:&\s*\};:)")
_SCRIPT_TEMP_OK_RE = re.compile(r"(?i)/appdata/local/temp(?:/|$)|^/tmp(?:/|$)|^/var/tmp(?:/|$)|^/private/tmp(?:/|$)|^/dev(?:/|$)|^/proc(?:/|$)|^/sys(?:/|$)")
# a drive-letter path, or a POSIX path of at least two segments (so `/f` and `/flushdns` switches are not paths)
# (a URL's `//host:port/path` is not a path: the POSIX form may not follow `/`, `:` or a word character)
_SCRIPT_ABS_PATH_RE = re.compile(r"(?<!\w)[A-Za-z]:\\[^\s'\"`;|<>()\[\]{}*?,]+|(?<![\w:.\-/])/[^\s'\"`;|<>()\[\]{}*?,/]+/[^\s'\"`;|<>()\[\]{}*?,]*")


# 11gm (2026-12-31), the owner: "It must never deny something as simple as this." A script that kept a file from his
# own VM here -- cmd /c "ssh ... ubuntu@vm sudo cat /etc/notes/admin.key > E:\source\...\admin.key"
# -- was refused as a write to a protected system location: the guard read the script as one, found a write (the
# redirect into E:\source, a writable root) and a protected place (/etc/, on the OTHER computer) and joined them. What
# ssh hands another machine is that machine's script: it is lifted out and judged on its own, so a write and a protected
# place still meet only where they run together, and it is never held against this machine's roots, which are not its
# roots; nor is the key or config file ssh reads (-i, -F). Not lifted, so this machine's rules hold: ssh to this machine (localhost, 127.*, ::1, its own name), a host held
# in a variable, and anything this side runs first ($( ), a backtick, a parenthesis, a separator or a redirect end it).
def _split_elsewhere(text) -> "Tuple[str, List[str]]":
    """(this machine's part of a script, [each command it hands ssh for another machine])."""
    import socket as _socket
    stops = set("|;&<>()`\r\n")
    with_value = set("BbcDEeFIiJLlmOopQRSWw")
    try:
        name = _socket.gethostname().lower()
        own = {name, name.split(".")[0]}
    except Exception:
        own = set()
    spans, blanks = [], []
    for m in re.finditer(r"(?i)(?<![\w.$-])ssh(?:\.exe)?(?=[ \t])", text):
        line_start = text.rfind("\n", 0, m.start()) + 1
        outer = None                                   # the quote this call sits inside (cmd /c "ssh ..."): it ends the call
        for ch in text[line_start:m.start()]:
            if outer:
                if ch == outer:
                    outer = None
            elif ch in "\"'":
                outer = ch
        tokens, i, n, done = [], m.end(), len(text), False
        while i < n and not done:
            while i < n and text[i] in " \t":
                i += 1
            if i >= n or text[i] in stops or text[i] == outer:
                break
            start, value, quote = i, [], None
            while i < n:
                ch = text[i]
                if quote:
                    if quote == '"' and (ch == "`" or text.startswith("$(", i)):
                        done = True                    # PowerShell and bash run these HERE, inside double quotes too
                        break
                    if ch == quote:
                        quote = None
                    else:
                        value.append(ch)
                elif ch == outer:
                    done = True
                    break
                elif ch in "\"'":
                    quote = ch
                elif ch in " \t" or ch in stops:
                    break
                else:
                    value.append(ch)
                i += 1
            if done and i > start and quote:
                break                                  # a token cut short by this side's own code is not handed over
            tokens.append((start, i, "".join(value)))
        k, read_by_ssh = 0, []
        while k < len(tokens) and tokens[k][2].startswith("-") and len(tokens[k][2]) > 1:
            flag = tokens[k][2]
            if len(flag) == 2 and flag[1] in with_value:
                if flag[1] in "iF" and k + 1 < len(tokens):
                    read_by_ssh.append(tokens[k + 1][:2])   # the key and the config file ssh reads (never -E: ssh writes that)
                k += 2
            else:
                k += 1
        if k >= len(tokens):
            continue
        host = tokens[k][2]
        if host.lower().startswith("ssh://"):
            host = host[6:]
        host = host.rsplit("@", 1)[-1]
        if host.startswith("["):
            host = host[1:].split("]", 1)[0]
        elif host.count(":") == 1:
            host = host.split(":", 1)[0]
        host = host.strip().lower()
        if not host or host[0] in "$%" or host in ("localhost", "::1", "0.0.0.0") or host.startswith("127.") or host in own:
            continue
        blanks.extend(read_by_ssh)
        if k + 1 < len(tokens):                        # else an interactive login: nothing handed over
            spans.append((tokens[k + 1][0], tokens[-1][1]))
    if not spans and not blanks:
        return text, []
    chars = list(text)
    for a, b in spans + blanks:
        chars[a:b] = " " * (b - a)
    return "".join(chars), [text[a:b] for a, b in spans]


def _norm_script_path(raw: str) -> str:
    text = str(raw or "").replace("\\", "/")
    while "//" in text:
        text = text.replace("//", "/")
    return text.rstrip("/").lower()


# 11cg (2026-09-28), the owner: "Do what the user requests in the system and do it at the level of access that user has.
# Don't turn into an overly safe system." The roots and the write guard exist to stop the AI's UNREQUESTED
# improvisation (the hosts-file incident was the planner routing around a refusal on its own). They are not there
# to second-guess the owner: a path, location or command the owner NAMED in the request is honoured at the owner's
# own privilege. The service stamps the owner's request text onto every effectful call (`_owner_request`, taken
# from the run itself, never from the model); this agent lifts it into a per-request context and every root or
# guard check consults it. Nothing the model invents can be in that text.
OWNER_REQUEST: contextvars.ContextVar[str] = contextvars.ContextVar("openfist_owner_request", default="")
# 11cp: who sent this request -- "runner" when it came from the service's tool runner (the AI's path); "" for a direct
# caller (the UI, an operator's deploy script). Only the AI's scripts are de-elevated.
REQUEST_VIA: contextvars.ContextVar[str] = contextvars.ContextVar("openfist_request_via", default="")
_ELEVATION_WORDS_RE = re.compile(r"\b(?:as|with|using|needs?|require[sd]?)\s+(?:an?\s+)?(?:admin(?:istrator)?(?:\s+rights|\s+privileges)?|elevat(?:ed|ion)|sudo|root)\b|\brun\s+(?:it\s+)?elevated\b|\badmin\s+(?:mode|prompt|shell|powershell)\b", re.I)


def script_wants_elevation(script: str) -> bool:
    """The owner's word again: his request says admin, or the script names a protected location / a path outside
    the roots -- which the guard only lets through because the owner named it (11cg). Everything else is a
    standard user's job."""
    owner = str(OWNER_REQUEST.get() or "")
    if _ELEVATION_WORDS_RE.search(owner):
        return True
    text = str(script or "")
    if _SCRIPT_PROTECTED_RE.search(text):
        return True
    roots = script_write_roots()
    for raw in _SCRIPT_ABS_PATH_RE.findall(text):
        cand = _norm_script_path(raw)
        if _SCRIPT_TEMP_OK_RE.search(cand):
            continue
        if not any(cand == root or cand.startswith(root + "/") for root in roots):
            return True
    return False


# W2.5: the calling key. A scoped key with elevate:false runs every script as a standard user -- whatever headers or words
# came with the request -- and its paths must stay inside its roots.
CURRENT_KEY: contextvars.ContextVar[Any] = contextvars.ContextVar("openfist_current_key", default=key_store.MASTER)


def run_as_standard_user(script: str) -> bool:
    """11cp: a script from the AI's path, with nothing the owner named in it, on an elevated agent.
    W2.5: or ANY script sent with a scoped key that may not elevate."""
    if not CURRENT_KEY.get().elevate:
        return restricted_runner.available()
    return REQUEST_VIA.get() == "runner" and restricted_runner.available() and not script_wants_elevation(script)


def require_key_root(path: Any, what: str = "path") -> None:
    """W2.5: a scoped key's resolved path must be inside one of its roots (the master key passes)."""
    ident = CURRENT_KEY.get()
    if not key_store.path_allowed(ident, path):
        raise HTTPException(status_code=403, detail=f"key {ident.id} ({ident.name}) may not use {what} {path}: outside its roots {ident.roots}")


OWNER_REQUEST_ARG = "_owner_request"


def owner_named(target: str, owner_request: Optional[str] = None) -> bool:
    """Did the owner's own words name this path (or a parent of it), or this command?"""
    text = owner_request if owner_request is not None else OWNER_REQUEST.get()
    text = str(text or "")
    if not text.strip():
        return False
    want = _norm_script_path(target)
    if not want:
        return False
    whole = re.escape(want).replace("/", r"[\\/]") + r"[\\/]*(?![\w\\/.\-])"   # the whole name, either slash, not a prefix of a longer one
    if re.search(whole, text.lower()):
        return True
    for raw in _SCRIPT_ABS_PATH_RE.findall(text):
        named = _norm_script_path(raw)
        if named and (want == named or want.startswith(named + "/")):
            return True
    return False


def script_write_roots() -> List[str]:
    roots = [HOST_FILE_ROOT, _INSTALL_ROOT] + list(HOST_ALLOWED_ABSOLUTE_PATHS)
    return [_norm_script_path(str(root)) for root in roots if str(root)]


def script_write_guard(script: str) -> str:
    """'' when the script may run; otherwise the reason it may not. Reads are never refused: only a verb that writes,
    moves or deletes next to a protected location or an absolute path outside the writable roots, or a command that
    damages the machine whatever the path. 11gm: a command handed to ssh for another machine is judged on its own."""
    text = str(script or "")
    owner = str(OWNER_REQUEST.get() or "")
    m = _SCRIPT_FORBIDDEN_RE.search(text)
    if m and not re.search(r"(?<!\w)" + re.escape(m.group(0).split()[0]) + r"(?!\w)", owner, re.I):
        return f"refused: '{m.group(0).strip()[:60]}' can damage this machine; run_script will not run it unless you ask for it by name"
    # 11gm: what the script hands ssh for another machine is judged on its own; the rest is this machine's script
    text, elsewhere = _split_elsewhere(text)
    for part in [*elsewhere, text]:
        if not _SCRIPT_MUTATING_RE.search(part):
            continue
        m = _SCRIPT_PROTECTED_RE.search(part)
        if m and m.group(0).strip().lower().strip("\\/") not in owner.lower():
            return ("refused: a script that writes, moves or deletes may not touch a protected system location "
                    f"({m.group(0).strip()[:60]}) unless you name it in the request; the file tools and their roots are the way to change files")
    if not _SCRIPT_MUTATING_RE.search(text):
        return ""
    roots = script_write_roots()
    for raw in _SCRIPT_ABS_PATH_RE.findall(text):
        cand = _norm_script_path(raw)
        if _SCRIPT_TEMP_OK_RE.search(cand) or owner_named(raw, owner):
            continue
        if ".." in cand.split("/") or not any(cand == root or cand.startswith(root + "/") for root in roots):
            return ("refused: a script that writes, moves or deletes may not name a path outside the writable roots "
                    f"({raw[:80]}) unless you name it in the request; the file tools and their roots are the way to change files")
    return ""


def _record_pages() -> List[Tuple[str, Any]]:
    with BROWSER_SESSION_LOCK:
        items = list(BROWSER_SESSIONS.items())
    return [(sid, sess.get("pw_page")) for sid, sess in items if isinstance(sess, dict) and sess.get("pw_page") is not None]


def _record_attach_browser_pages() -> int:
    """11ci.2: the page script on every OpenFist-managed page (its own profile or the owner's Chrome over CDP)."""
    n = 0
    for sid, page in _record_pages():
        if not action_recorder.attach_page(page):
            n += 1
    session = action_recorder.RECORDER.session
    if session is not None:
        session.browser_pages = n
    return n


def _record_drain_browser_pages() -> None:
    session = action_recorder.RECORDER.session
    if session is None:
        return
    for sid, page in _record_pages():
        session.browser(sid, action_recorder.page_url(page), action_recorder.drain_page(page))


def _record_pump_browser_pages() -> None:
    """Called from the recorder's worker thread about once a second: the drain runs where Playwright lives."""
    if not _record_pages():
        return
    run_on_playwright_thread(_record_drain_browser_pages)


def _claude_code_job_state(job_id: str) -> Dict[str, Any]:
    """11fs D3: a Claude Code job as the result reader needs it -- running, exit, and its (masked) log."""
    rec = host_jobs.get(JOBS_DIR, str(job_id or ""), boot=agent_log.BOOT_ID) if job_id else None
    if rec is None:
        return {"running": False, "exit_code": None, "log_text": ""}
    try:
        text = host_jobs.log_path(JOBS_DIR, str(job_id)).read_text(encoding="utf-8", errors="replace")[-200_000:]
    except OSError:
        text = ""
    return {"running": bool(rec.get("running")), "exit_code": rec.get("exit_code"), "log_text": secret_vault.mask(text)}


def handle_claude_code(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    try:
        if tool == "claude_code_run":       # 11fs: what leaves is masked first (the vault's, the cloud keys', the .env's secrets)
            args = {**args, "prompt": secret_vault.mask(str(args.get("prompt") or ""))}
        return claude_code.handle(tool, args, _claude_code_job_state)
    except claude_code.ClaudeCodeError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None


def handle_cloud(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """11cx: the cloud lane's four tools. A key arrives as `secret`, goes to the OS credential store, and is never
    echoed -- a CloudError's text is sanitised by the module before it becomes the HTTP reply."""
    try:
        return cloud_keys.handle(tool, args)
    except cloud_keys.CloudError as exc:
        raise HTTPException(status_code=int(exc.status), detail=str(exc)) from None


def handle_discord(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """11fm: the community bot's seven tools. The token arrives as `secret`, goes to the OS credential store, and is
    never echoed -- a DiscordError's text is scrubbed of anything token-shaped by the module."""
    try:
        return discord_bot.handle(tool, args)
    except discord_bot.DiscordError as exc:
        raise HTTPException(status_code=int(exc.status), detail=str(exc)) from None


def handle_record(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """11ci: record_start / record_status / record_stop -- the owner's own actions, as facts. One recording at a time;
    a machine without low-level hooks (not Windows) answers 501 so the service can say so instead of pretending."""
    if not action_recorder.RECORDER.available():
        raise HTTPException(status_code=501, detail="recording needs a Windows desktop (low-level input hooks)")
    if tool == "record_start":
        try:
            out = action_recorder.RECORDER.start(str(args.get("label") or ""), pump=_record_pump_browser_pages)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=f"record_start failed: {exc}") from exc
        if not out.get("already"):
            try:
                out["browser_pages"] = run_on_playwright_thread(_record_attach_browser_pages)
            except Exception as exc:  # noqa: BLE001 - no browser open, or a page that will not answer: the desktop half still records
                out["browser_pages"] = 0
                out["browser_error"] = f"{type(exc).__name__}: {exc}"[:120]
        return out
    if tool == "record_status":
        return action_recorder.RECORDER.status()
    out = action_recorder.RECORDER.stop()
    if not out.get("ok"):
        raise HTTPException(status_code=409, detail=str(out.get("error") or "nothing is being recorded"))
    return out


def handle_run_script(args: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a script in the platform-appropriate shell or a specified language."""
    script = str(args.get("script", "")).strip()
    if not script:
        raise HTTPException(status_code=400, detail="run_script requires non-empty args.script")
    guard = script_write_guard(script)
    if guard:
        raise HTTPException(status_code=403, detail=guard)
    language = str(args.get("language", "auto")).strip().lower() or "auto"
    timeout = max(1.0, min(float(args.get("timeout", 30)), 300))
    # §11q: a script that names no working directory runs at the install root, wherever that is.
    # Callers (the service in its container, the UI) must never spell the path themselves.
    cwd = str(args.get("cwd", "")).strip() or str(_repo_root())
    if not CURRENT_KEY.get().master:                  # W2.5: a scoped key's scripts run inside its roots
        cwd = str(args.get("cwd", "")).strip() or (CURRENT_KEY.get().roots[:1] or [""])[0]
        require_key_root(caller_path(cwd) if cwd else "", "cwd")
    save_as = str(args.get("save_as", "")).strip() or None

    # Optionally save the script as a file first
    if save_as:
        target_path = resolve_host_file_path(save_as)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(script, encoding="utf-8")

    # 11r: a long job must not be launched with Start-Process -- that spawns OUTSIDE quiet_spawn and
    # flashes a console on his desktop (he saw it again 2026-09-07). Detached jobs go through the same
    # one door as everything else: windowless, own process group, output to a log the caller reads.
    if bool(args.get("detached", False)):
        return _start_detached_job(script, language, cwd, args)

    # W1 (F6/F7/F8): one way to run a script. A FILE (no command-line quoting, no 32,767-character cap), in its own
    # process TREE (a timeout ends everything it started), output to FILES (nothing left behind can hold the call
    # open; a timeout still returns what was printed), returned as head + tail (a build's answer is at the end).
    try:
        lang = script_exec.normalize_language(language, PLATFORM_BACKEND.get_native_shell())
        script, _secret_env, _secret_names = secret_vault.resolve(script, lang)   # 11fj.6 (S7): {{secret:NAME}} -> this process's env
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except job_tools.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None
    _ident = CURRENT_KEY.get()
    _env_token = _qs.CHILD_ENV.set({**os_roots_env(_ident), **(_secret_env or {})} or None)
    _il_token = restricted_runner.INTEGRITY.set("low" if getattr(_ident, "os_roots", False) else "medium")   # S10
    stamp = "run-" + host_jobs.new_stamp() + f"-{uuid.uuid4().hex[:4]}"
    script_path = script_exec.write_script(lang, script, SYNC_DIR, stamp)
    argv = script_exec.command_for(lang, script_path)
    out_path, err_path = SYNC_DIR / f"{stamp}.out", SYNC_DIR / f"{stamp}.err"
    standard = run_as_standard_user(script)
    want_warm = bool(args.get("warm"))               # A9: opt-in; anything that cannot run warm runs cold and says why
    warm_note = (warm_ps.eligible(script, lang, standard=standard) or ("a script with secrets runs cold" if _secret_env else "")) if want_warm else ""
    began = time.perf_counter()
    res = None
    if want_warm and not warm_note:
        script_path = warm_ps.write_warm_script(script, SYNC_DIR, stamp)
        res = WARM_POOL.run(script_path, cwd, timeout, out_path, err_path)
        if res is None:
            last = WARM_POOL.status().get("last_error")
            warm_note = "no warm host was free" + (f" (the last start failed: {last})" if last else "")
    try:
        if res is not None:
            pass
        elif standard:                               # 11cp: the OS, not a deny-list, keeps the AI's script out of system places
            r = restricted_runner.run_to_files(argv, cwd, timeout, str(out_path), str(err_path))
            res = script_exec.Outcome()
            res.returncode, res.timed_out, res.killed = r["returncode"], r["timed_out"], r["killed"]
            res.tree, res.accounting = r["tree"], r["accounting"]
            res.out_path, res.err_path = out_path, err_path
            res.stdout, res.stderr = script_exec._read(out_path), script_exec._read(err_path)
            res.duration = round(time.perf_counter() - began, 3)
        else:
            res = script_exec.run(argv, cwd=cwd, timeout_seconds=timeout, out_path=out_path, err_path=err_path)
    except OSError as exc:
        script_exec.discard(script_exec.Outcome(), script_path, out_path, err_path)
        if standard:
            raise HTTPException(status_code=500, detail=f"run_script could not run as a standard user ({exc}); not run elevated") from exc
        raise HTTPException(status_code=500, detail=f"run_script failed: {exc}") from exc
    except RuntimeError as exc:
        script_exec.discard(script_exec.Outcome(), script_path, out_path, err_path)
        raise HTTPException(status_code=500, detail=f"run_script failed: {exc}") from exc
    finally:
        _qs.CHILD_ENV.reset(_env_token)
        restricted_runner.INTEGRITY.reset(_il_token)
    if _secret_names:                                 # S16: the kept output files never hold the value
        for _p in (out_path, err_path):
            secret_vault.mask_file(_p)
    if res.timed_out:
        detail = script_exec.timeout_detail(res, timeout)
        try:
            script_path.unlink()
        except OSError:
            pass
        raise HTTPException(status_code=504, detail=detail)      # the output files stay: the detail names them
    out: Dict[str, Any] = {
        "ok": res.returncode == 0,
        "language": language if language != "auto" else PLATFORM_BACKEND.get_native_shell(),
        "exit_code": res.returncode,
        "duration_seconds": res.duration,
        "platform": PLATFORM_BACKEND.platform_name,
        "saved_as": save_as or None,
    }
    out.update(script_exec.shape(res))
    script_exec.discard(res, script_path)
    if want_warm:
        out["warm"] = not warm_note
        if warm_note:
            out["warm_note"] = warm_note
    if standard:
        out["as"] = "standard user"
        if res.returncode != 0 and restricted_runner.looks_like_access_denied((res.stdout or "") + (res.stderr or "")):
            out["hint"] = restricted_runner.ACCESS_DENIED_HINT
    running = host_jobs.running_summary(JOBS_DIR, boot=agent_log.BOOT_ID)   # 11du
    if running:
        out["running_jobs"] = running
    return out


BELOW_NORMAL_PRIORITY_CLASS = 0x00004000


def _record_job_key(base: Path, stamp: str, args: Dict[str, Any]) -> None:
    """W2.5: a job started with a scoped key belongs to that key; only it (and the owner) can see or stop it."""
    kid = str(args.get("key") or "") or ("" if CURRENT_KEY.get().master else CURRENT_KEY.get().id)
    if kid and kid != "master":
        host_jobs.annotate(base, stamp, key=kid)
    if REQUEST_VIA.get() == "runner":
        host_jobs.annotate(base, stamp, via="runner")      # 11fd (S13): OpenFist's own job -- the one "stop everything" kills


def _start_detached_job(script: str, language: str, cwd: str, args: Dict[str, Any], *, stamp: Optional[str] = None,
                        below_normal: bool = False, standard: Optional[bool] = None) -> Dict[str, Any]:
    """11r: a long job must not be launched with Start-Process -- that spawns OUTSIDE quiet_spawn and flashes a console
    on his desktop. Detached jobs go through the same one door as everything else: windowless, own process group,
    output to a log the caller reads.

    W1 (F1/F8): the agent starts job_wrapper.py, which puts the script in a Job Object named after the job before it
    runs a line, waits, and writes job-<id>.exit -- so the exit code survives an agent restart, and stopping the
    wrapper's pid stops the whole tree. The record keeps the process's creation time against pid reuse."""
    lang = language if language != "auto" else ("powershell" if running_on_windows() else "bash")
    try:
        lang = script_exec.normalize_language(lang)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"unsupported detached script language: {lang}") from None
    stamp = stamp or host_jobs.new_stamp()
    base = JOBS_DIR
    base.mkdir(parents=True, exist_ok=True)
    try:
        script, _secret_env, _secret_names = secret_vault.resolve(script, lang)   # 11fj.6 (S7)
        if args.get("cloud_env"):     # 11fs D3: a key by NAME; its value joins this process's environment as it starts
            _secret_env = {**(_secret_env or {}), **claude_code.key_env(str(args.get("cloud_env")))}
            _secret_names = list(_secret_names or []) + [f"cloud-{args.get('cloud_env')}"]
    except job_tools.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None
    except claude_code.ClaudeCodeError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None
    # the key's own setting, or the one job_start recorded with the key (the pump has no caller): a caller can only add it
    low = bool(getattr(CURRENT_KEY.get(), "os_roots", False)) or bool(args.get("os_roots"))
    extra = {**dict(args.get("os_roots_env") or {}), **os_roots_env(CURRENT_KEY.get())} if low else {}
    _env_token = _qs.CHILD_ENV.set({**extra, **(_secret_env or {})} or None)
    _il_token = restricted_runner.INTEGRITY.set("low" if low else "medium")   # S10 (11fj.10)
    try:
        return _start_detached_spawn(script, lang, cwd, args, stamp, base, below_normal, True if low else standard, _secret_names)
    finally:
        _qs.CHILD_ENV.reset(_env_token)
        restricted_runner.INTEGRITY.reset(_il_token)


def _start_detached_spawn(script: str, lang: str, cwd: str, args: Dict[str, Any], stamp: str, base: Path, below_normal: bool,
                          standard: Optional[bool], secret_names: List[str]) -> Dict[str, Any]:
    # run_script detached saves the script byte-for-byte (as it always has); job_start asks for the exit rule, so a job
    # whose last command failed is a failed job (W2.7 review: a failed git push had reported exit 0)
    job_script = script_exec.write_script(lang, script, base, f"job-{stamp}", exit_rule=bool(args.get("exit_rule")))
    job_log = base / f"job-{stamp}.log"
    inner = _detached_script_command(lang, job_script)
    wrapped = JOB_WRAPPER.exists()
    command = ([sys.executable, str(JOB_WRAPPER), "--exit", str(host_jobs.exit_path(base, stamp)),
                "--name", proc_tree.job_name(stamp), "--"] + inner) if wrapped else inner
    running = host_jobs.running_summary(base, boot=agent_log.BOOT_ID)     # 11du: what else this PC is busy with, for the caller
    label, holds = host_jobs.label_of(script, cwd, str(args.get("label") or "")), host_jobs.holds_of(args.get("holds"))
    common = {"ok": True, "detached": True, "language": lang, "job": stamp, "running_jobs": running,
              "log": str(job_log), "script_path": str(job_script), "exit_file": str(host_jobs.exit_path(base, stamp)) if wrapped else None,
              "agent_boot": agent_log.boot_info()}
    priority_flag = BELOW_NORMAL_PRIORITY_CLASS if (below_normal and running_on_windows()) else 0
    as_standard = run_as_standard_user(script) if standard is None else bool(standard)
    if as_standard:                              # 11cp: the AI's detached job runs as a standard user too
        try:
            pid = restricted_runner.start_detached(command, cwd, str(job_log), extra_flags=priority_flag)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"run_script could not start as a standard user ({exc}); not run elevated") from exc
        host_jobs.record_start(base, stamp, pid=pid, label=label, holds=holds, cwd=cwd, language=lang, as_user="standard user",
                               created=proc_tree.creation_time(pid), boot=agent_log.BOOT_ID, wrapped=wrapped)
        _record_job_key(base, stamp, args)
        if secret_names:
            host_jobs.annotate(base, stamp, secrets=secret_names)
        return {**common, "pid": pid, "as": "standard user",
                "note": "running windowless as a standard user; it outlives this request -- read 'log' for output"}
    with open(job_log, "wb") as log_handle:
        proc = quiet_popen(                      # quiet_spawn adds CREATE_NO_WINDOW
            command, cwd=cwd, stdout=log_handle, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | priority_flag, close_fds=True,
        )
    host_jobs.record_start(base, stamp, pid=proc.pid, label=label, holds=holds, cwd=cwd, language=lang, proc=proc,
                           created=proc_tree.creation_time(proc.pid), boot=agent_log.BOOT_ID, wrapped=wrapped)
    _record_job_key(base, stamp, args)
    if secret_names:
        host_jobs.annotate(base, stamp, secrets=secret_names)      # S16: masked on disk once it has ended
    return {**common, "pid": proc.pid,
            "note": "running windowless; it outlives this request -- read 'log' for output; its exit code lands in 'exit_file'"}


# --------------------------------------------------------------------------- W2.2/W2.3: the job tools' hands
def _job_prepare(spec: Dict[str, Any]) -> Dict[str, Any]:
    """job_start, in the caller's own context: the same guard as run_script (403), and the standard-user decision made
    NOW -- a queued job is started later by the pump thread, where no owner words or X-Openfist-Via are in context."""
    script = str(spec.get("script") or "")
    guard = script_write_guard(script)
    if guard:
        raise job_tools.ToolError(403, guard)
    ident = CURRENT_KEY.get()
    cwd = str(spec.get("cwd") or "").strip()
    if not ident.master:                              # W2.5: a scoped key's job runs in its roots (its first root by default)
        cwd = cwd or (ident.roots[0] if ident.roots else "")
        try:
            require_key_root(caller_path(cwd) if cwd else "", "cwd")
        except HTTPException as exc:
            raise job_tools.ToolError(403, str(exc.detail)) from None
    return {**spec, "cwd": cwd, "standard_user": run_as_standard_user(script), "key": ident.id,
            "os_roots": bool(getattr(ident, "os_roots", False)), "os_roots_env": os_roots_env(ident)}   # S10: decided now, with the key


def _job_start_from_spec(spec: Dict[str, Any], stamp: str, below_normal: bool) -> Dict[str, Any]:
    cwd = str(spec.get("cwd") or "").strip() or str(_repo_root())
    return _start_detached_job(str(spec.get("script") or ""), str(spec.get("language") or "auto"), cwd,
                               {"label": spec.get("label") or "", "holds": spec.get("holds") or [], "key": spec.get("key") or "",
                                "exit_rule": spec.get("exit_rule", True), "os_roots": bool(spec.get("os_roots")),
                                "os_roots_env": spec.get("os_roots_env") or {}, "cloud_env": spec.get("cloud_env") or ""},
                               stamp=stamp, below_normal=below_normal, standard=spec.get("standard_user"))


def _job_tree_pids() -> set:
    """Every process inside a running OpenFist job: the owner's game started by a job's look is work, not play."""
    pids: set = set()
    procs = proc_tree.process_list()
    for j in host_jobs.jobs(JOBS_DIR, limit=200, running_only=True, with_tail=False):
        info = host_jobs.start_info(JOBS_DIR, str(j.get("id"))) or {}
        inside = proc_tree.named_pids(str(info.get("job_name") or proc_tree.job_name(str(j.get("id")))))
        pids.update(inside)
        for root in [info.get("child_pid"), j.get("pid")]:
            if root:
                pids.update(proc_tree.descendants(int(root), procs))
    return pids


def owner_presence_now() -> Dict[str, Any]:
    cfg = _INSTALL_ROOT / "data" / "owner-presence.json"
    try:
        fullscreen = owner_presence.fullscreen_window()
    except Exception:  # noqa: BLE001 - a probe that fails says "unknown", never "playing"
        fullscreen = None
    return owner_presence.judge(idle_seconds=input_idle_seconds(), fullscreen=fullscreen, processes=proc_tree.process_list(),
                                job_pids=_job_tree_pids(), playing=owner_presence.playing_list(config_path=cfg),
                                idle_limit=owner_presence.idle_threshold(cfg))


agent_session.bind(owner_presence_now)   # 10bh LU2: start knows whether he is at the PC
claude_code.bind(lambda spec: _job_start_from_spec(spec, host_jobs.new_stamp(), False), JOBS_DIR,     # 11fs D3
                 Path(os.getenv("OPENFIST_CLAUDE_WORKTREES", "") or (JOBS_DIR.parent / "claude-worktrees")),
                 cloud_keys.read_secret, run_quiet=lambda argv, timeout: quiet_run(argv, capture_output=True, text=True, timeout=timeout),
                 open_sessions=lambda root: claude_context.open_sessions(root),   # 11fz NG2: the context manager's hooks
                 running_jobs=lambda: host_jobs.jobs(JOBS_DIR, limit=200, running_only=True, with_tail=False))
digest_tools.bind(fleet_read=digest_tools.service_fleet_read, this_machine=fleet_beacon.machine_name)   # 11fq CC1
claude_context.bind(state_dir=JOBS_DIR.parent / "claude-context", keys=KEY_STORE, mask=secret_vault.mask,   # 11fq CC2-CC5
                    cred_store=lambda t, v: cloud_keys.store_at(t, v, "OpenFist: Claude Code key for one repo (11fq)"),
                    cred_read=cloud_keys.read_at, cred_forget=cloud_keys.forget_at, python=sys.executable,
                    running_jobs=lambda: host_jobs.jobs(JOBS_DIR, limit=200, running_only=True, with_tail=False, boot=agent_log.BOOT_ID),
                    agent_dir=Path(__file__).resolve().parent, agent_url=f"http://127.0.0.1:{DEFAULT_PORT}",
                    key_roots=lambda: None if CURRENT_KEY.get().master else list(CURRENT_KEY.get().roots))
job_tools.bind(job_tools.Context(JOBS_DIR, agent_log.BOOT_ID, start_job=_job_start_from_spec, presence=owner_presence_now,
                                 prepare=_job_prepare, queue_run=lambda: REQUEST_VIA.get() == "queue",
                                 caller=lambda: "owner" if CURRENT_KEY.get().master else CURRENT_KEY.get().id))
_PUMP_STOP = threading.Event()


def _ft_read(path: str) -> Path:
    """W2.4: the file plane reads where file_fetch reads (the readable roots, or a path the owner named)."""
    try:
        resolved = resolve_readable_path(path)
        require_key_root(resolved)                    # W2.5: a scoped key reads only inside its roots
        return resolved
    except HTTPException as exc:
        raise job_tools.ToolError(exc.status_code if exc.status_code in (400, 403) else 403, str(exc.detail)) from None


def _ft_write(path: str) -> Path:
    """W2.4: and writes where file_update writes (the writable roots, or a path the owner named)."""
    try:
        resolved = resolve_host_file_path(path)
        require_key_root(resolved)                    # W2.5: and writes only inside them
        return resolved
    except HTTPException as exc:
        raise job_tools.ToolError(400 if exc.status_code == 400 else 403, str(exc.detail)) from None


def _ft_start_job(spec: Dict[str, Any]) -> Dict[str, Any]:
    """A git push is a job like any other: the script guard, the standard-user decision, holds that queue."""
    return job_tools.job_start(job_tools.JobStartArgs(script=spec["script"], language=spec.get("language") or "auto",
                                                      cwd=spec.get("cwd") or "", label=spec.get("label") or "",
                                                      holds=spec.get("holds") or []))


def _ft_scoped_standard() -> bool:
    return (not CURRENT_KEY.get().elevate) and restricted_runner.available()


def _ft_run(argv: List[str], cwd: Path, timeout: float, env: Dict[str, str]) -> Tuple[int, str, str]:
    """How the file plane starts git: at the agent's level for the owner, as a standard user for a scoped key that may
    not elevate -- so a hook a scoped key planted in .git/hooks runs with that key's privilege, not the agent's."""
    if _ft_scoped_standard():
        SYNC_DIR.mkdir(parents=True, exist_ok=True)
        stamp = "git-" + host_jobs.new_stamp() + f"-{uuid.uuid4().hex[:4]}"
        out_p, err_p = SYNC_DIR / f"{stamp}.out", SYNC_DIR / f"{stamp}.err"
        try:
            r = restricted_runner.run_to_files(argv, str(cwd), timeout, str(out_p), str(err_p))
            out, err = script_exec._read(out_p), script_exec._read(err_p)
        finally:
            for p in (out_p, err_p):
                try:
                    p.unlink()
                except OSError:
                    pass
        if r["timed_out"]:
            raise job_tools.ToolError(504, f"git took longer than {timeout:g}s")
        return int(r["returncode"]), out, err
    merged = dict(os.environ)
    merged.update(env)
    proc = quiet_run(argv, cwd=str(cwd), capture_output=True, timeout=timeout, env=merged, text=True, encoding="utf-8", errors="replace")
    return proc.returncode, proc.stdout, proc.stderr


file_tools.bind(file_tools.Context(resolve_read=_ft_read, resolve_write=_ft_write, start_job=_ft_start_job,
                                   log=lambda line: print(line, flush=True), run=_ft_run, standard_user=_ft_scoped_standard,
                                   state_dir=JOBS_DIR.parent,
                                   caller=lambda: "owner" if CURRENT_KEY.get().master else CURRENT_KEY.get().id))


def _shell_cwd(path: str) -> Path:
    """W3.5: a shell starts inside the readable roots (a scoped key's own roots); no folder named = the install root
    (a scoped key's first root)."""
    if not path:
        ident = CURRENT_KEY.get()
        path = str(_repo_root()) if ident.master else (ident.roots[:1] or [""])[0]
    return _ft_read(path)


# W3.5: a shell runs with the agent's own rights -- so never for a key that may not elevate, and never on the AI's own
# path, whose scripts run as a standard user (11cp); a shell must not be the way around that.
shells.bind(shells.Context(caller=lambda: "owner" if CURRENT_KEY.get().master else CURRENT_KEY.get().id,
                           may_open=lambda: bool(CURRENT_KEY.get().elevate) and REQUEST_VIA.get() != "runner",
                           resolve_cwd=_shell_cwd, log=lambda line: print(line, flush=True)))


def _job_pump_loop() -> None:
    while not _PUMP_STOP.wait(1.0):
        try:
            started = job_tools.pump_once()
            if started:
                print("JOBS started from the queue: " + ", ".join(started), flush=True)
        except Exception as exc:  # noqa: BLE001 - the pump must never take the agent down; it says so instead
            print(f"JOBS pump failed: {type(exc).__name__}: {exc}", flush=True)
        try:
            services.expire_once()                       # W3.2: leases and ready deadlines nobody is waiting on
        except Exception as exc:  # noqa: BLE001
            print(f"SERVICE check failed: {type(exc).__name__}: {exc}", flush=True)
        try:
            shells.expire_idle()                         # W3.5: a shell nobody used for 30 minutes is closed
        except Exception as exc:  # noqa: BLE001
            print(f"SHELL check failed: {type(exc).__name__}: {exc}", flush=True)
        try:
            reach_tools.sample_once()                    # S8: each running job's connections; C5: awake while jobs run
            _mask_ended_jobs()                           # S16: a job that used a secret is masked on disk once it ended
        except Exception as exc:  # noqa: BLE001
            print(f"W6 check failed: {type(exc).__name__}: {exc}", flush=True)


_MASK_STATE: Dict[str, float] = {"last": 0.0}


def _mask_ended_jobs() -> None:
    if time.time() - _MASK_STATE["last"] < 30:
        return
    _MASK_STATE["last"] = time.time()
    for j in host_jobs.jobs(JOBS_DIR, limit=100, running_only=False, with_tail=False, boot=agent_log.BOOT_ID):
        if j.get("secrets") and not j.get("running") and not j.get("masked"):
            secret_vault.mask_file(host_jobs.log_path(JOBS_DIR, j["id"]))
            host_jobs.annotate(JOBS_DIR, j["id"], masked=True)


def call_typed_tool(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """W2.1: a registered tool -- its arguments validated against its model first (422 names the field)."""
    try:
        return tool_specs.call(tool, args)
    except tool_specs.ToolArgsError as exc:
        raise HTTPException(status_code=422, detail={"tool": tool, "errors": exc.errors}) from None
    except job_tools.ToolError as exc:
        detail: Any = exc.detail if not exc.extra else {"message": exc.detail, **exc.extra}
        raise HTTPException(status_code=exc.status, detail=detail) from None


# --------------------------------------------------------------------------- stack control
# Restarting the stack has to happen from OUTSIDE Docker. The service cannot recreate the container
# it is running in — the moment `docker compose up` replaces it, the process serving that request is
# gone and the caller gets a dropped connection instead of an answer. This agent runs natively on
# Windows, survives the restart, and already gates dangerous tools behind the API key, so it is the
# right place for it. The alternative — mounting the Docker socket into the service — would hand
# root on the host to anything that can reach the web UI.
STACK_SERVICES = ("openfist", "llm", "openfist-runner", "openfist-voice")
STACK_ACTIONS = ("status", "restart", "recreate", "rebuild", "up", "logs", "job_status",
                 "restart_all", "shutdown", "native_status")
# The native Windows services, as Task Scheduler jobs registered by scripts\install-services.ps1.
# Since 2026-09-06 these are supervised: restart_all / shutdown drive the TASKS, not the processes,
# so a stopped service stays stopped instead of being resurrected a minute later by its own
# supervisor -- and a restarted one comes back under supervision rather than as our child.
NATIVE_TASK_PATH = "\\OpenFist\\"
NATIVE_TASKS = ("OpenFist Host Control", "OpenFist Image Backend", "OpenFist Music Backend", "OpenFist TLS Front")
# Never available at any privilege: these destroy the model volume and the workspace. Recreating a
# container is recoverable in a minute; `down -v` means re-pulling 8 GB of weights.
STACK_FORBIDDEN = ("down", "rm", "prune", "kill", "volume", "system")
STACK_JOBS: Dict[str, Dict[str, Any]] = {}
STACK_JOBS_LOCK = threading.Lock()
STACK_SELF_SERVICE = "openfist"


def _repo_root() -> Path:
    return Path(os.getenv("OPENFIST_REPO_ROOT", "") or Path(__file__).resolve().parent.parent)


def _queue_game_check() -> str:
    """10bf QR1: the game check the night and the queue's guard run (`loop.py playing`): '' = clear, else why not."""
    try:
        cp = quiet_run([sys.executable, "-B", str(_repo_root() / "scripts" / "selfimprove" / "loop.py"), "playing"],
                       capture_output=True, text=True, timeout=90, cwd=str(_repo_root()))
    except Exception as exc:  # noqa: BLE001 - could not tell counts as not clear
        return f"could not tell ({str(exc)[:100]})"
    return "" if cp.returncode == 0 else ((cp.stdout or "").strip()[-200:] or f"the check said exit {cp.returncode}")


def _compose_file_args() -> List[str]:
    """Mirror start-stack.ps1: base compose file, plus the GPU overlay when nvidia-smi answers."""
    root = _repo_root()
    args = ["-f", str(root / "docker-compose.yml")]
    try:
        probe = quiet_run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                               capture_output=True, timeout=10)
        has_gpu = probe.returncode == 0
    except Exception:  # pylint: disable=broad-except
        has_gpu = False
    if has_gpu:
        for overlay in ("docker-compose.wsl2-gpu.yml", "docker-compose.gpu.yml"):
            if (root / overlay).is_file():
                args += ["-f", str(root / overlay)]
                break
    return args


def _compose_env_args() -> List[str]:
    """.env plus, when the self-improvement loop has a kept cycle, its candidate overrides."""
    root = _repo_root()
    args: List[str] = []
    for name in (".env", ".env.selfimprove"):
        if (root / name).is_file():
            args += ["--env-file", str(root / name)]
    return args


def _compose_command(action: str, service: str, tail: int = 200) -> List[str]:
    base = ["docker", "compose"] + _compose_file_args() + _compose_env_args()
    if action == "status":
        return base + ["ps", "--format", "json"]
    if action == "logs":
        return base + ["logs", "--tail", str(tail), service] if service else base + ["logs", "--tail", str(tail)]
    if action == "restart":
        return base + ["restart", service]
    if action == "recreate":
        # picks up changed environment / .env without rebuilding the image
        return base + ["up", "-d", "--no-deps", "--force-recreate", service]
    if action == "rebuild":
        return base + ["up", "-d", "--no-deps", "--build", "--force-recreate", service]
    if action == "up":
        return base + ["up", "-d"]
    raise HTTPException(status_code=400, detail=f"unsupported stack action: {action}")


def _run_stack_job(job_id: str, command: List[str], timeout: float) -> None:
    started = time.time()
    try:
        result = quiet_run(command, capture_output=True, text=True, timeout=timeout,
                                cwd=str(_repo_root()), check=False)
        payload = {
            "state": "finished" if result.returncode == 0 else "failed",
            "exit_code": result.returncode,
            "stdout": (result.stdout or "")[-8000:],
            "stderr": (result.stderr or "")[-8000:],
        }
    except subprocess.TimeoutExpired:
        payload = {"state": "failed", "exit_code": None, "stdout": "",
                   "stderr": f"timed out after {timeout:.0f}s"}
    except Exception as exc:  # pylint: disable=broad-except
        payload = {"state": "failed", "exit_code": None, "stdout": "", "stderr": str(exc)}
    payload["duration_seconds"] = round(time.time() - started, 1)
    with STACK_JOBS_LOCK:
        STACK_JOBS.setdefault(job_id, {}).update(payload)


def handle_gpu_status(args: Dict[str, Any]) -> Dict[str, Any]:
    """Ground truth for the VRAM broker: what the card actually has free, right now.

    This has to run natively. The service is in a container with no nvidia-smi, and the
    number it needs is not "what have my models loaded" but "what is left after the
    desktop" -- on the 3090 box the compositor, a browser, Discord and an editor were
    holding more than the models were. A broker scheduling against a cached or
    model-only figure schedules against fiction.
    """
    binary = shutil.which("nvidia-smi")
    if not binary:                                   # 11fh (11fj.13): AMD, Intel and Apple cards answer too
        found = gpu_any.read(lambda argv, timeout: quiet_run(argv, capture_output=True, text=True, errors="replace", timeout=timeout).stdout)
        if not found.get("ok"):
            return {"ok": False, "available": False, "error": found.get("error") or "no GPU reader answered"}
        g = found["gpus"]
        return {"ok": True, "available": True, "gpus": g, "free_mb": g[0]["free_mb"], "total_mb": g[0]["total_mb"],
                "used_mb": g[0]["used_mb"], "vendor": g[0].get("vendor"), "source": g[0].get("source")}
    try:
        done = quiet_run(
            [binary, "--query-gpu=name,memory.total,memory.used,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=20,
        )
    except Exception as exc:  # pylint: disable=broad-except
        return {"ok": False, "available": False, "error": f"nvidia-smi failed: {exc}"}
    if done.returncode != 0:
        return {"ok": False, "available": False,
                "error": (done.stderr or done.stdout or "nvidia-smi returned non-zero").strip()[:300]}

    gpus = []
    for line in (done.stdout or "").strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            gpus.append({
                "name": parts[0],
                "total_mb": int(parts[1]),
                "used_mb": int(parts[2]),
                "free_mb": int(parts[3]),
            })
        except ValueError:
            continue
    if not gpus:
        return {"ok": False, "available": False, "error": "nvidia-smi returned no parsable rows"}

    return {
        "ok": True,
        "available": True,
        "gpus": gpus,
        # The broker only ever schedules one card; index 0 is the one OpenFist uses.
        "free_mb": gpus[0]["free_mb"],
        "total_mb": gpus[0]["total_mb"],
        "used_mb": gpus[0]["used_mb"],
    }


def _native_task_status() -> List[Dict[str, Any]]:
    """State of each supervised native service, from Task Scheduler itself."""
    out: List[Dict[str, Any]] = []
    for name in NATIVE_TASKS:
        try:
            r = quiet_run(
                ["powershell", "-NoProfile", "-Command",
                 f"(Get-ScheduledTask -TaskPath '{NATIVE_TASK_PATH}' -TaskName '{name}' -ErrorAction Stop).State"],
                capture_output=True, text=True, timeout=20, check=False)
            state = (r.stdout or "").strip() or "unknown"
            registered = r.returncode == 0
        except Exception:  # pylint: disable=broad-except
            state, registered = "unknown", False
        out.append({"task": name, "registered": registered, "state": state if registered else "NOT REGISTERED"})
    return out


def handle_stack_control(args: Dict[str, Any]) -> Dict[str, Any]:
    """Start, restart, recreate or rebuild a compose service — no free-form docker arguments."""
    action = str(args.get("action", "status")).strip().lower()
    service = str(args.get("service", "")).strip().lower()

    if action in STACK_FORBIDDEN or any(word in action.split() for word in STACK_FORBIDDEN):
        raise HTTPException(
            status_code=400,
            detail=(f"'{action}' is never available: it would destroy the model volume or the "
                    f"workspace. Recreating a container is recoverable; re-pulling the weights is not "
                    f"a self-heal. Run it by hand if you really mean it."),
        )
    if action not in STACK_ACTIONS:
        raise HTTPException(status_code=400, detail=f"stack_control action must be one of {list(STACK_ACTIONS)}")

    if action == "job_status":
        job_id = str(args.get("job_id", "")).strip()
        with STACK_JOBS_LOCK:
            job = dict(STACK_JOBS.get(job_id) or {})
        if not job:
            raise HTTPException(status_code=404, detail=f"no such stack job: {job_id}")
        return {"ok": job.get("state") != "failed", "job_id": job_id, **job}

    if action == "native_status":
        return {"ok": True, "action": action, "tasks": _native_task_status()}

    if action in {"restart_all", "shutdown"}:
        # Whole-stack operations. Both end this agent's own process (it is one of the native
        # services), so they run from a DETACHED script that outlives the request: the answer
        # goes back first, then the work happens. shutdown stops containers and native tasks and
        # leaves them stopped; restart_all brings everything back under the supervisor.
        job_id = uuid.uuid4().hex[:12]
        script_path = _repo_root() / "evaluation" / f"_stack_{action}_{job_id}.ps1"
        script_path.parent.mkdir(parents=True, exist_ok=True)
        compose = " ".join(f'"{c}"' if " " in c else c for c in _compose_file_args() + _compose_env_args())
        lines = [
            "Start-Sleep -Seconds 2",
            f"Set-Location '{_repo_root()}'",
            f"docker compose {compose} stop 2>&1 | Out-Null",
        ]
        # Stop the other native tasks first, this agent's own task last.
        others = [t for t in NATIVE_TASKS if t != "OpenFist Host Control"]
        for t in others + ["OpenFist Host Control"]:
            lines.append(f"Stop-ScheduledTask -TaskPath '{NATIVE_TASK_PATH}' -TaskName '{t}' -ErrorAction SilentlyContinue")
        if action == "restart_all":
            lines += [
                "Start-Sleep -Seconds 3",
                f"docker compose {compose} up -d 2>&1 | Out-Null",
            ]
            for t in ["OpenFist Host Control"] + others:
                lines.append(f"Start-ScheduledTask -TaskPath '{NATIVE_TASK_PATH}' -TaskName '{t}' -ErrorAction SilentlyContinue")
        lines.append(f"'done' | Out-File -Append '{script_path}.log'")
        script_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        quiet_popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
             "-File", str(script_path)],
            cwd=str(_repo_root()),
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            close_fds=True,
        )
        return {
            "ok": True, "action": action, "job_id": job_id, "detached": True,
            "note": ("The stack is going down now, including this agent. "
                     + ("Everything restarts under the supervisor; the app is back in about a minute."
                        if action == "restart_all" else
                        "Nothing will restart on its own. Run scripts\\start-stack.ps1 to bring it back.")),
        }

    if action in {"restart", "recreate", "rebuild", "logs"} and service not in STACK_SERVICES:
        raise HTTPException(
            status_code=400,
            detail=f"service must be one of {list(STACK_SERVICES)} (got {service!r})",
        )

    command = _compose_command(action, service, tail=int(args.get("tail", 200) or 200))
    timeout = max(30.0, min(float(args.get("timeout", 900)), 1800))

    if action in {"status", "logs"}:
        result = quiet_run(command, capture_output=True, text=True, timeout=60,
                                cwd=str(_repo_root()), check=False)
        return {"ok": result.returncode == 0, "action": action, "service": service or None,
                "exit_code": result.returncode, "stdout": (result.stdout or "")[-8000:],
                "stderr": (result.stderr or "")[-4000:]}

    # Everything else runs detached with a job id. A rebuild takes minutes, and recreating the
    # service container kills whoever asked for it — so the answer has to come back before the work.
    job_id = f"stack-{int(time.time() * 1000)}"
    with STACK_JOBS_LOCK:
        STACK_JOBS[job_id] = {"state": "running", "action": action, "service": service or "all",
                              "command": " ".join(command[-4:]), "started_at": utc_now_iso()}
        for stale in sorted(STACK_JOBS)[:-40]:
            STACK_JOBS.pop(stale, None)
    threading.Thread(target=_run_stack_job, args=(job_id, command, timeout), daemon=True).start()

    self_restart = service == STACK_SELF_SERVICE or action == "up"
    return {
        "ok": True,
        "action": action,
        "service": service or "all",
        "job_id": job_id,
        "detached": True,
        "self_restart": self_restart,
        "note": ("The service that received this request is being replaced, so it will stop "
                 "answering for a moment. Poll GET /health on it, or ask this agent for "
                 "stack_control job_status, to know when it is back."
                 if self_restart else
                 "Running in the background; ask for stack_control job_status with this job_id."),
        "reconnect_after_seconds": 25 if action == "rebuild" else 12,
    }


# Every tool that drives the live Playwright page. Playwright is single-threaded per page, so two of
# these at once do not interleave -- they block each other. Hand-picking three call sites was not
# enough: a browser_extract of an 87k-message Gmail inbox starved the owner's remote view into a 504
# (2026-09-07). One gate at dispatch, so call site N+1 cannot reintroduce the starvation.
# browser_wait and the owner handlers take the lock themselves in finer slices and are excluded here.
_PAGE_TOOLS = {
    "browser_navigate", "browser_extract", "browser_click", "browser_type", "browser_find_element",
    "browser_screenshot", "browser_select_option", "browser_upload", "browser_accessibility",
}


# Never wait forever for the page. Serialising these was right -- Playwright is single-threaded per
# page -- but an unbounded wait turned one slow step into a total stall, and the service's own read
# timeout then killed the run with no answer (2026-09-07). A caller that cannot get the page is told
# so, quickly, instead of hanging.
PAGE_LOCK_WAIT_SECONDS = float(os.getenv("OPENFIST_PAGE_LOCK_WAIT_SECONDS", "45") or 45)


def _session_has_no_playwright_page(args: Dict[str, Any]) -> bool:
    """Is this call against an http-fetch session, which owns no Playwright page?

    11be. BROWSER_PAGE_LOCK exists for one reason: Playwright is single-threaded per page, so two
    page tools at once do not interleave, they corrupt. An http-fetch session has no page -- it is
    the lightweight httpx client, `pw_page` is None, and two of them share nothing at all. Gating
    those behind the Playwright lock serialised calls that had no reason to be serialised, and did
    it on the WORST possible path: research reads up to four pages, one after another, each one
    holding the lock the owner's own browser view needs. That is the same starvation that gave the
    owner a 504 on 2026-09-07, just slower and self-inflicted.

    Fails SAFE in every ambiguous case -- no session id, an unknown id, anything unexpected -- by
    answering False, which takes the lock. The only way to skip it is to positively identify a
    live session that has no page.
    """
    try:
        session_id = str(args.get("session_id") or "").strip()
        if not session_id:
            return False
        session = BROWSER_SESSIONS.get(session_id)
        if not isinstance(session, dict):
            return False
        return session.get("pw_page") is None
    except Exception:  # noqa: BLE001 - a lock decision must never raise
        return False


def dispatch_tool(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(args, dict) and OWNER_REQUEST_ARG in args:            # 11cg: the owner's words, for every check below
        OWNER_REQUEST.set(str(args.pop(OWNER_REQUEST_ARG) or "")[:4000])
    else:
        OWNER_REQUEST.set("")
    _other = named_process.refusal(tool, args, OWNER_REQUEST.get(), list_processes, LAUNCH_PROCESS_ALIASES, app_windows.launched)
    if _other:
        raise HTTPException(status_code=403, detail=_other)
    # The page lock belongs to the REQUESTING thread, and the Playwright thread must never wait on it.
    # _dispatch_tool_unlocked hands browser work to the single Playwright thread and blocks on the
    # result WHILE STILL HOLDING this lock; that thread then re-entered dispatch_tool and tried to take
    # the same lock. An RLock is reentrant per THREAD and this is a different one, so both sides waited
    # out PAGE_LOCK_WAIT_SECONDS and the service's own read timeout killed the run first -- every page
    # tool (navigate/type/click/extract/screenshot) failed as "Runner unavailable:" with no reason,
    # while browser_session_open, which is not a page tool, kept working (2026-09-10, run 135).
    # Mutual exclusion is unchanged: the requesting thread holds the lock for the whole nested call.
    if tool not in _PAGE_TOOLS or _on_playwright_thread():
        return _dispatch_tool_unlocked(tool, args)
    # 11be: no page, nothing to serialise. See _session_has_no_playwright_page -- it fails safe.
    if _session_has_no_playwright_page(args):
        return _dispatch_tool_unlocked(tool, args)
    if not BROWSER_PAGE_LOCK.acquire(timeout=PAGE_LOCK_WAIT_SECONDS):
        raise HTTPException(
            status_code=503,
            detail=(f"the browser is busy with another step and did not free up within "
                    f"{int(PAGE_LOCK_WAIT_SECONDS)}s; nothing was changed -- retry"),
        )
    try:
        return _dispatch_tool_unlocked(tool, args)
    finally:
        BROWSER_PAGE_LOCK.release()


def _dispatch_tool_unlocked(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    # Anything that can touch a Playwright object must run on the one Playwright thread (see the comment
    # on _PW_EXECUTOR). Re-dispatching there lands in the same chain below, one thread later.
    if (tool.startswith("browser_") and not _on_playwright_thread()
            and not _session_has_no_playwright_page(args)):
        # 11be: the single Playwright thread is the other serialisation point. An http-fetch call
        # has no Playwright object to touch, so sending it there only queues it behind real page
        # work -- and behind the other three http fetches of the same research run.
        return run_on_playwright_thread(dispatch_tool, tool, args)
    if tool == "browser_open":
        return handle_browser_open(args)
    if tool == "keyboard_type":
        return handle_keyboard_type(args)
    if tool == "keyboard_hotkey":
        return handle_keyboard_hotkey(args)
    if tool == "mouse_move":
        return handle_mouse_move(args)
    if tool == "mouse_click":
        return handle_mouse_click(args)
    if tool == "screenshot":
        return handle_screenshot(args)
    if tool == "screen_capture":
        return handle_screen_capture(args)
    if tool == "desktop_workflow":
        return handle_desktop_workflow(args)
    if tool == "app_launch":
        return handle_app_launch(args)
    if tool == "app_close":
        return handle_app_close(args)
    if tool == "window_list":
        return handle_window_list(args)
    if tool == "window_focus":
        return handle_window_focus(args)
    if tool == "window_wait":
        return handle_window_wait(args)
    if tool == "window_bounds":
        return handle_window_bounds(args)
    if tool == "window_arrange":
        try:
            return window_layout.handle_window_arrange(args, window_layout.arrange_side_by_side)
        except window_layout.ArrangeError as exc:
            raise HTTPException(status_code=409, detail=f"window_arrange: {exc}") from exc
    if tool == "process_list":
        return handle_process_list(args)
    if tool == "process_kill":
        return handle_process_kill(args)
    if tool == "remote_restart":
        return handle_remote_restart(args)
    if tool == "clipboard_read":
        return handle_clipboard_read(args)
    if tool == "clipboard_write":
        return handle_clipboard_write(args)
    if tool == "notification_send":
        return handle_notification_send(args)
    if tool == "text_insert":
        return handle_text_insert(args)
    if tool == "active_window_read":
        return handle_active_window_read(args)
    if tool == "ocr_read":
        return handle_ocr_read(args)
    if tool == "file_create":
        return handle_file_create(args)
    if tool == "file_read":
        return handle_file_read(args)
    if tool == "file_search":
        return handle_file_search(args)
    if tool == "file_fetch":
        return handle_file_fetch(args)
    if tool == "folder_scan":
        return handle_folder_scan(args)
    if tool in ("record_start", "record_status", "record_stop"):
        return handle_record(tool, args)
    if tool in cloud_keys.TOOLS:
        return handle_cloud(tool, args)
    if tool in claude_code.TOOLS:
        return handle_claude_code(tool, args)
    if tool in discord_bot.TOOLS:
        return handle_discord(tool, args)
    if tool in fleet_beacon.TOOLS:
        return fleet_beacon.handle(tool, args)
    if tool == "net_probe":
        return net_probe.probe(args)
    if tool == "lan_neighbors":
        return net_probe.neighbors(args)
    if tool == "file_tail":
        return handle_file_tail(args)
    if tool == "event_log_read":
        return log_reads.event_log(str(args.get("log") or "System"), str(args.get("since") or ""), str(args.get("until") or ""),
                                   int(args.get("max") or 200))
    if tool == "gpu_users":                                          # 10bd GW1: only the master key's beat counts
        return gpu_users.users(args, backstop=gpu_backstop.BACKSTOP if CURRENT_KEY.get().master else None)
    if tool_specs.has(tool):                                          # W2.1: typed tools are validated first
        return call_typed_tool(tool, args)
    if tool == "jobs_list":
        return {"ok": True, "jobs": host_jobs.jobs(JOBS_DIR, max(1, min(int(args.get("limit") or 20), 100)),
                                                   bool(args.get("running_only", False)), boot=agent_log.BOOT_ID),
                "agent_boot": agent_log.boot_info()}
    if tool == "file_move":
        return handle_file_move(args)
    if tool == "file_update":
        return handle_file_update(args)
    if tool == "file_delete":
        return handle_file_delete(args)
    if tool == "folder_list":
        return handle_folder_list(args)
    if tool == "folder_create":
        return handle_folder_create(args)
    if tool == "folder_delete":
        return handle_folder_delete(args)
    if tool == "browser_session_open":
        return handle_browser_session_open(args)
    if tool == "browser_navigate":
        return handle_browser_navigate(args)
    if tool == "browser_wait":
        return handle_browser_wait(args)
    if tool == "browser_extract":
        return handle_browser_extract(args)
    if tool == "target_discover":
        return handle_target_discover(args)
    if tool == "observe_state":
        return handle_observe_state(args)
    if tool == "ui_tree":
        return ui_automation.handle_ui_tree(args)
    if tool == "ui_find":
        return ui_automation.handle_ui_find(args)
    if tool == "ui_click":
        return ui_automation.handle_ui_click(args)
    if tool == "ui_set_value":
        return ui_automation.handle_ui_set_value(args)
    if tool == "ui_wait_change":
        return ui_automation.handle_ui_wait_change(args)
    if tool == "screenshot_marks":
        return ui_automation.handle_screenshot_marks(args, capture_screenshot_image, text_nodes=screen_reader.nodes_for_marks)
    if tool == "browser_accessibility":
        return handle_browser_accessibility(args)
    if tool == "browser_attach":
        return handle_browser_attach(args)
    if tool == "browser_tabs":
        return handle_browser_tabs(args)
    if tool == "editor_new_document":
        _win = enforce_typing_guard("editor_new_document", args)
        _res = ui_automation.handle_editor_new_document(dict(args, **_document_args(_win), _document_wait_s=document_wait_seconds(_win)))
        if isinstance(_res, dict):
            _res.setdefault("window", _win)
        return _res
    if tool == "focused_document":
        return ui_automation.handle_focused_document(args)
    if tool == "browser_download":
        return handle_browser_download(args)
    if tool == "browser_click":
        return handle_browser_click(args)
    if tool == "browser_type":
        return handle_browser_type(args)
    if tool == "browser_find_element":
        return handle_browser_find_element(args)
    if tool == "browser_screenshot":
        return handle_browser_screenshot(args)
    if tool == "browser_upload":
        return handle_browser_upload(args)
    if tool == "browser_select_option":
        return handle_browser_select_option(args)
    if tool == "browser_close":
        return handle_browser_close(args)
    if tool == "browser_session_tabs":
        return handle_browser_session_tabs(args)
    if tool == "browser_owner_view":
        return handle_browser_owner_view(args)
    if tool == "browser_owner_input":
        return handle_browser_owner_input(args)
    if tool == "run_script":
        return handle_run_script(args)

    if tool == "gpu_status":
        return handle_gpu_status(args)
    if tool == "stack_control":
        return handle_stack_control(args)

    raise HTTPException(status_code=400, detail=f"Unsupported tool: {tool}")


def on_startup() -> None:
    if pyautogui is not None:
        # PyAutoGUI's fail-safe aborts any call while the mouse sits in a screen corner. That is
        # a human's panic button; on an unattended desktop the mouse is parked in a corner most
        # of the time, and on 2026-09-07 it turned observe_state into HTTP 500 mid-run. Off by
        # default (11k: capabilities work by default); OPENFIST_PYAUTOGUI_FAILSAFE=true restores it.
        pyautogui.FAILSAFE = parse_bool(os.getenv("OPENFIST_PYAUTOGUI_FAILSAFE", "false"))
        pyautogui.PAUSE = float(os.getenv("OPENFIST_PYAUTOGUI_PAUSE", "0.05"))
    # 11da: say who we are on this LAN segment (and, on the stack's machine, where the stack is) for as long as we run
    fleet_beacon.BEACON.start_in_background(DEFAULT_PORT, CURRENT_TRUST_PROFILE)
    # 11fm: a stored bot token means the owner connected the community Discord; bring the bot back
    discord_bot.start_if_stored()
    # 11ea: write down where we can be reached, now and whenever it changes (a Wi-Fi switch moved the Mac)
    if address_note_enabled():
        address_note.NOTE.start_in_background(DEFAULT_PORT, _repo_root())
    # W1 (F5): index the job records, then keep the jobs folder bounded -- now and once a day
    threading.Thread(target=_job_upkeep_loop, name="openfist-job-upkeep", daemon=True).start()
    # W2.3: start queued jobs as their holds free up (and the owner allows), about once a second
    threading.Thread(target=_job_pump_loop, name="openfist-job-pump", daemon=True).start()
    # 10bd GW1: the game check's backstop; its state beside this agent's jobs (a staging agent's is its own, and gets no beats)
    gpu_backstop.BACKSTOP.bind(JOBS_DIR.parent / "gpu-backstop.json", env=digest_tools.env_value, users=gpu_users.users)
    gpu_backstop.BACKSTOP.cache.env = digest_tools.env_value    # 10bd GW5 part 2: the VM cache's settings, from .env
    gpu_backstop.BACKSTOP.start_in_background(_GPU_BACKSTOP_STOP)
    # 10bc PU2b part 2: the restart door's record beside this agent's jobs; the agent follows OpenFist's Python by itself
    agent_restart.RESTARTER.bind(_repo_root(), JOBS_DIR.parent / "agent-restart.json", boot=agent_log.boot_info, setting=digest_tools.env_value,
                                 running_jobs=lambda: host_jobs.jobs(JOBS_DIR, limit=200, running_only=True, with_tail=False, boot=agent_log.BOOT_ID))
    agent_restart.RESTARTER.note_boot()
    agent_restart.RESTARTER.start_in_background(_AGENT_RESTART_STOP)
    # 10bf QR1: the queue run's hands (its typed tools are master key only)
    queue_runs.bind(root=_repo_root(), jobs_dir=JOBS_DIR, start_job=lambda spec: _job_start_from_spec(spec, host_jobs.new_stamp(), False),
                    job_state=_claude_code_job_state, read_key=cloud_keys.read_secret, find_claude=claude_code.find_claude,
                    running_jobs=lambda: host_jobs.jobs(JOBS_DIR, limit=200, running_only=True, with_tail=False),
                    open_sessions=lambda root: claude_context.open_sessions(root), game_check=_queue_game_check,
                    setting=digest_tools.env_value)
    # 10bf QR1 part 3: the clock that starts queue runs through queue_runs.start; production only (staging has its own jobs dir)
    if JOBS_DIR == DEFAULT_JOBS_DIR:
        queue_schedule.SCHEDULE.start_in_background(_QUEUE_SCHEDULE_STOP)


_UPKEEP_STOP = threading.Event()
_GPU_BACKSTOP_STOP = threading.Event()
_AGENT_RESTART_STOP = threading.Event()
_QUEUE_SCHEDULE_STOP = threading.Event()


def _job_upkeep_once() -> Dict[str, Any]:
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    added = host_jobs.ensure_index(JOBS_DIR)
    try:
        delete_days = float(os.getenv("OPENFIST_JOB_ARCHIVE_DAYS", "0") or 0)
    except ValueError:
        delete_days = 0.0
    stats = host_jobs.sweep(JOBS_DIR, archive_delete_days=delete_days)
    stats["indexed"] = added
    stats["sync_scratch_removed"] = script_exec.sweep(SYNC_DIR)
    return stats


def _job_upkeep_loop() -> None:
    while not _UPKEEP_STOP.is_set():
        try:
            stats = _job_upkeep_once()
            print("JOBS upkeep " + " ".join(f"{k}={v}" for k, v in sorted(stats.items())), flush=True)
        except Exception as exc:  # noqa: BLE001 - upkeep must never take the agent down; say so instead
            print(f"JOBS upkeep failed: {type(exc).__name__}: {exc}", flush=True)
        _UPKEEP_STOP.wait(24 * 3600)


def on_shutdown() -> None:
    _UPKEEP_STOP.set()
    _GPU_BACKSTOP_STOP.set()
    _PUMP_STOP.set()
    WARM_POOL.close()
    shells.close_all()
    fleet_beacon.BEACON.stop_in_background()
    address_note.NOTE.stop_in_background()


def public_health() -> Dict[str, Any]:
    """S4: what anyone may know -- that it is alive, which version, which boot. Nothing to plan an attack with."""
    out: Dict[str, Any] = {"service": "openfist-host-control-agent", "status": "ok", "version": fleet_beacon.agent_version(),
                           "agent_boot": agent_log.boot_info(), "api_key_required": bool(API_KEY),
                           "detail": "send X-Openfist-Api-Key for the full report (or GET /health/detail)"}
    if not API_KEY:
        out["locked"] = "no key: this agent answers only this machine (S2)"
    return out


_HEALTH_CACHE: Dict[str, Any] = {"at": 0.0, "body": None}
HEALTH_CACHE_SECONDS = 5.0


@app.get("/health")
def health(x_openfist_api_key: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Public: alive/version/boot. With the key: the full report, cached 5 s (the stack polls this every few seconds)."""
    if API_KEY and not front_door.keys_match(x_openfist_api_key, API_KEY):
        return public_health()
    return health_detail_cached()


def require_master(request: Request, header_value: Optional[str]) -> None:
    """The owner's master key, sent plain or signed (W2.6); a scoped key is not enough here."""
    ident = getattr(request.state, "identity", None)
    if ident is not None and ident.master:
        return
    require_api_key(header_value)
    if not (API_KEY and front_door.keys_match(header_value, API_KEY)) and API_KEY:
        raise HTTPException(status_code=403, detail="this needs the owner's master key")


@app.get("/health/detail")
def health_detail_endpoint(request: Request, x_openfist_api_key: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    require_master(request, x_openfist_api_key)
    return health_detail_cached()


def health_detail_cached() -> Dict[str, Any]:
    now = time.time()
    body = _HEALTH_CACHE.get("body")
    if body is None or now - float(_HEALTH_CACHE.get("at") or 0) > HEALTH_CACHE_SECONDS:
        body = health_detail()
        _HEALTH_CACHE.update(at=now, body=body)
    return body


def health_detail() -> Dict[str, Any]:
    ocr_ready = shutil.which("tesseract") is not None
    implemented_features = [
        "desktop_window_management",
        "clipboard_roundtrip",
        "text_insert_modes",
        "active_window_readback",
        "browser_http_sessions",
        "generic_target_discovery",
        "world_state_observation",
        "host_file_crud",
        "trust_profile_gating",
        "optional_ocr_via_tesseract",
    ]
    released_features = sorted(RELEASED_HOST_CONTROL_TOOLS)
    return {
        "service": "openfist-host-control-agent",
        "status": "ok",
        "version": fleet_beacon.agent_version(),
        "agent_boot": agent_log.boot_info(),
        "api_key_required": bool(API_KEY),
        "locked": "" if API_KEY else "no key: this agent answers only this machine (S2)",
        "source_freshness": source_freshness(),
        "game_check": gpu_backstop.BACKSTOP.status(),     # 10bd GW2: the courtesy's beats as this agent hears them
        "browser": {"engine": OPENFIST_BROWSER_ENGINE,
                    "choice": _browser_choice_from_env(),
                    "target": resolve_browser_target()["id"],
                    "label": resolve_browser_profile().get("label"),
                    "installed": detected_browsers(),
                    "profile_kind": resolve_browser_profile().get("kind"),
                    "profile_source": resolve_browser_profile().get("source"),
                    "fallback_reason": BROWSER_PROFILE_FALLBACK_REASON},
        "allowed_tools": sorted(ALLOWED_TOOLS),
        "released_tools": sorted(RELEASED_HOST_CONTROL_TOOLS),
        "implemented_tools": sorted(IMPLEMENTED_HOST_CONTROL_TOOLS),
        "implemented_not_released_tools": sorted(IMPLEMENTED_HOST_CONTROL_TOOLS - RELEASED_HOST_CONTROL_TOOLS),
        "screenshot_dir": str(SCREENSHOT_DIR),
        "host_file_root": str(HOST_FILE_ROOT),
        "repo_root": str(_repo_root()),   # §11q: the install location, reported, never assumed
        "pyautogui_failsafe": bool(getattr(pyautogui, "FAILSAFE", False)) if pyautogui is not None else None,
        "host_allowed_absolute_paths": [str(p) for p in HOST_ALLOWED_ABSOLUTE_PATHS],
        "pyautogui_ready": pyautogui is not None,
        "pyautogui_error": PYAUTOGUI_IMPORT_ERROR,
        "platform": platform.system(),
        "platform_backend": PLATFORM_BACKEND.platform_name,
        "native_shell": PLATFORM_BACKEND.get_native_shell(),
        "trust_profile": CURRENT_TRUST_PROFILE,
        "fleet": {"name": fleet_beacon.machine_name(), "stack": fleet_beacon.joined_stack(), "advertising": fleet_beacon.BEACON.started,
                  "beacon": fleet_beacon.BEACON.reason, "version": fleet_beacon.agent_version()},   # 11da
        "trust_profile_allowed_tools": sorted(TRUST_PROFILE_TOOLSETS.get(CURRENT_TRUST_PROFILE, set())),
        "browser_session_count": len(BROWSER_SESSIONS),
        "browser_engine": OPENFIST_BROWSER_ENGINE,
        "browser_profile": {
            "persistent": _use_persistent_profile(),
            "profile_dir": BROWSER_PROFILE_DIR or None,
        },
        "scope_policy": {
            "allowed_apps": sorted(ALLOWED_APP_SCOPE),
            "allowed_sites": sorted(ALLOWED_SITE_SCOPE),
            "allowed_windows": sorted(ALLOWED_WINDOW_SCOPE),
        },
        "ocr_ready": ocr_ready,
        "implemented_features": implemented_features,
        "released_features": released_features,
        "capability_status": {
            "window_management": running_on_windows(),
            "clipboard": running_on_windows() or running_on_macos() or running_on_linux(),
            "browser_sessions": True,
            "target_discovery": True,
            "world_state_observation": True,
            "file_crud": True,
            "ocr": ocr_ready,
            "trust_profiles": True,
            "ui_automation": ui_automation.UIA_AVAILABLE,
            "ui_automation_error": ui_automation.UIA_IMPORT_ERROR or None,
            "typing_guard": TYPING_GUARD_MODE,
            "document_guard": True,
            "browser_attach": cdp_endpoint_info() is not None,
            "playwright_thread": "dedicated",
            "cdp_url": OPENFIST_CDP_URL,
            "typing_guard_trusted_processes": launched_process_names(),
        },
    }


def enforce_key_scope(ident: Any, tool: str, args: Any) -> None:
    """W2.5 (S6): what a scoped key may do. The master key passes untouched."""
    if ident.master:
        return
    spec = tool_specs.REGISTRY.get(tool)
    if spec is not None and spec.owner_only:
        raise HTTPException(status_code=403, detail=f"{tool} needs the owner's master key; key {ident.id} ({ident.name}) is scoped")
    if not key_store.tool_allowed(ident, tool):
        raise HTTPException(status_code=403, detail=f"key {ident.id} ({ident.name}) may not call {tool}; it may call {ident.tools}")
    if isinstance(args, dict) and not ident.owner_words:
        args.pop(OWNER_REQUEST_ARG, None)             # it cannot borrow the owner's word for a protected path
    if spec is None and isinstance(args, dict):        # an untyped tool: every path-like argument stays in the roots
        for raw in key_store.path_args(args):
            target = _caller_abs_path(raw) or caller_path(str(HOST_FILE_ROOT / raw))     # 10aw LR4: a bad path is a 400
            require_key_root(target, "path")


class KeyCreateArgs(tool_specs.ToolArgs):
    name: str = Field(..., min_length=1, max_length=120)
    tools: List[str] = Field(..., min_length=1, description='globs, e.g. ["job_*", "file_*", "patch_apply", "git", "image_fetch"]')
    roots: List[str] = Field(default_factory=list, description="the folders its paths must stay inside")
    elevate: bool = False
    owner_words: bool = False
    days: float = Field(30, gt=0, le=3650)
    rate_per_minute: int = Field(600, ge=1, le=100000)
    machines: List[str] = Field(default_factory=list)
    os_roots: bool = Field(False, description="S10: its jobs run at Low integrity -- Windows lets them write only inside its roots")


class KeyIdArgs(tool_specs.ToolArgs):
    id: str = Field(..., pattern=r"^[0-9a-f]{6}$")


@tool_specs.register("key_create", KeyCreateArgs, "Mint a scoped key (master key only); the key is shown once.", group="keys", owner_only=True)
def _key_create(a: KeyCreateArgs) -> Dict[str, Any]:
    roots = [str(caller_path(r)) for r in a.roots]
    labelled: List[str] = []
    if a.os_roots:                                    # S10 (11fj.10): Windows, not the agent, keeps its jobs in its roots
        if not roots or a.elevate:
            raise job_tools.ToolError(400, "os_roots needs roots and elevate: false (a Low-integrity job cannot be elevated)")
        if not restricted_runner.available():
            raise job_tools.ToolError(501, "os_roots needs Windows and an elevated agent (the restricted token)")
        for r in roots:
            Path(r).mkdir(parents=True, exist_ok=True)
            labelled.append(os_roots_label(r, "low"))
    key, rec = KEY_STORE.create(name=a.name, tools=a.tools, roots=roots, elevate=a.elevate, owner_words=a.owner_words,
                                days=a.days, rate=a.rate_per_minute, machines=a.machines, os_roots=a.os_roots)
    if labelled:
        rec["os_roots_labels"] = labelled
    print(f"KEYS created {rec['id']} ({a.name}) tools={a.tools} roots={roots} elevate={a.elevate}", flush=True)
    return {"ok": True, "key": key, "record": rec, "note": "this is the only time the key is shown; give it to the client now"}


def os_roots_label(root: str, level: str) -> str:
    """S10: label a key's root (and everything under it, inherited) with an integrity level; low lets a Low job write."""
    cp = quiet_run(["icacls", root, "/setintegritylevel", f"(OI)(CI){'L' if level == 'low' else 'M'}"], capture_output=True,
                   text=True, encoding="utf-8", errors="replace", timeout=120)
    if cp.returncode != 0:
        raise job_tools.ToolError(500, f"could not label {root} {level} integrity: {(cp.stderr or cp.stdout).strip()[:300]}")
    return f"{root}: {level}"


def os_roots_env(ident: Any) -> Dict[str, str]:
    """S10: a Low job's temp folder is inside its first root (its own %TEMP% is Medium and refuses the writes)."""
    if not getattr(ident, "os_roots", False) or not ident.roots:
        return {}
    tmp = Path(ident.roots[0]) / ".openfist-tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return {"TEMP": str(tmp), "TMP": str(tmp)}


@tool_specs.register("key_list", tool_specs.ToolArgs, "The scoped keys (never the keys themselves).", group="keys", read_only=True, owner_only=True)
def _key_list(_a: Any) -> Dict[str, Any]:
    return {"ok": True, "keys": KEY_STORE.list()}


@tool_specs.register("key_revoke", KeyIdArgs, "Revoke a scoped key at once.", group="keys", owner_only=True)
def _key_revoke(a: KeyIdArgs) -> Dict[str, Any]:
    hit = KEY_STORE.revoke(a.id)
    print(f"KEYS revoked {a.id}" if hit else f"KEYS revoke {a.id}: no live key", flush=True)
    return {"ok": hit, "id": a.id, "revoked": hit}


def escaped_error(tool: str, exc: BaseException) -> Tuple[int, str]:
    """10aw (LR4, LR5 and the class behind them): an exception that escapes a tool handler is answered with its cause.

    The host log of 2026-12-06/07 had seven HTTP 500s whose reply to the planner was "Internal Server Error" and nothing
    else (a malformed path, COM not initialised); the planner could not tell what was wrong and tried the same call
    again. Now the reply names the tool, the exception and its message; what the caller handed in that the OS refused
    is a 4xx; and the traceback still goes to the agent's log (uvicorn no longer prints it once this is an
    HTTPException)."""
    import traceback
    print(secret_vault.mask(f"TOOL ERROR tool={tool} {type(exc).__name__}: {str(exc)[:300]}"), flush=True)
    print(secret_vault.mask("".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-6000:]), flush=True)
    if isinstance(exc, host_paths.BadPath):
        return 400, str(exc)
    if isinstance(exc, FileNotFoundError):
        status = 404
    elif isinstance(exc, PermissionError):
        status = 403
    elif isinstance(exc, (IsADirectoryError, NotADirectoryError, ValueError)):
        status = 400
    else:
        status = 500
    return status, f"{tool} failed inside the host agent: {type(exc).__name__}: {str(exc)[:600]}"


@app.post("/control")
def control(
    payload: ControlRequest,
    request: Request,
    x_openfist_api_key: Optional[str] = Header(default=None),
    x_openfist_via: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    ident = getattr(request.state, "identity", None) or identify_key(x_openfist_api_key)
    if ident is None:
        require_api_key(x_openfist_api_key)
        ident = key_store.MASTER
    REQUEST_VIA.set(str(x_openfist_via or "").strip().lower())     # 11cp: "runner" = the AI's path
    CURRENT_KEY.set(ident)                                           # W2.5: what this key may do, for every check below
    request.state.tool = str(payload.tool or "")[:40]                # W1 (F2): for this request's CALL line

    try:
        tool = validate_tool_name(payload.tool)
        enforce_key_scope(ident, tool, payload.args)
        if not isinstance(payload.args, dict):
            raise HTTPException(status_code=400, detail="args must be an object")
        enforce_scope_policy(tool, payload.args)
        result = read_provenance.stamp(tool, dispatch_tool(tool, payload.args), _INSTALL_ROOT)   # 10bj GA1: OpenFist's own files say so
    except HTTPException as exc:                      # 11fj.6 (S7): an error never carries a secret either
        exc.detail = secret_vault.mask_obj(exc.detail)
        request.state.why = exc.detail                # 10bj GA1: a refusal's reason goes into its CALL line, so it can be audited
        raise
    except Exception as exc:  # pylint: disable=broad-except
        if pyautogui is not None and exc.__class__.__name__ == "FailSafeException":
            raise HTTPException(status_code=409, detail=(
                f"{tool}: PyAutoGUI fail-safe fired because the mouse is parked in a screen corner. "
                "Move the mouse or set OPENFIST_PYAUTOGUI_FAILSAFE=false (the default) and restart the host agent."))
        status, detail = escaped_error(tool, exc)     # 10aw: never a bare "Internal Server Error"
        raise HTTPException(status_code=status, detail=secret_vault.mask_obj(detail)) from exc
    if isinstance(result, dict) and result.get("job"):
        request.state.job = str(result.get("job"))
    return {
        "ok": bool(result.get("ok", True)) if isinstance(result, dict) else True,
        "tool": tool,
        "result": result if tool in secret_vault.UNMASKED_TOOLS else secret_vault.mask_obj(result),   # 11fj.6 (S7): every reply masked
        "agent_boot": agent_log.boot_info(),    # W1 (F15): a caller can see the agent restarted under it
    }


@app.get("/tools")
def tools_listing(request: Request) -> Dict[str, Any]:
    """W2.1 (F14): every typed tool this agent will run for this key, with its JSON Schema (the key is checked by the
    front door; tools this agent does not allow, or this key may not call, are left out)."""
    ident = getattr(request.state, "identity", None) or key_store.MASTER
    profile = TRUST_PROFILE_TOOLSETS.get(CURRENT_TRUST_PROFILE, set())
    allowed = [n for n in tool_specs.names() if n in ALLOWED_TOOLS and n in profile
               and key_store.tool_allowed(ident, n) and (ident.master or not tool_specs.REGISTRY[n].owner_only)]
    legacy = [n for n in tool_specs.LEGACY if n in ALLOWED_TOOLS and n in profile and key_store.tool_allowed(ident, n)]   # F14
    return {"ok": True, "tools": tool_specs.listing(allowed) + tool_specs.legacy_listing(legacy), "agent_boot": agent_log.boot_info(),
            "control": {"endpoint": "POST /control", "body": {"tool": "<name>", "args": "<the tool's input_schema>"}}}


def _typed_route(spec: Any) -> None:
    """POST /tools/<name>: the same call as /control, with the tool's model as the body, so OpenAPI shows its schema."""
    def endpoint(body: spec.model, request: Request, x_openfist_via: Optional[str] = Header(default=None)) -> Dict[str, Any]:  # type: ignore[name-defined]
        payload = ControlRequest(tool=spec.name, args=body.model_dump())
        return control(payload, request, x_openfist_api_key=request.headers.get("x-openfist-api-key"), x_openfist_via=x_openfist_via)
    endpoint.__name__ = f"tool_{spec.name}"
    app.post(f"/tools/{spec.name}", summary=spec.summary, tags=[spec.group or "tools"], name=f"tool_{spec.name}")(endpoint)


for _spec in list(tool_specs.REGISTRY.values()):
    _typed_route(_spec)

# F14 (11ey): the older tools, with the arguments their own code reads -- listed in /tools, OpenAPI and MCP; dispatched
# exactly as before (POST /tools/<name> takes any object and goes through control()).
for _name, (_handler, _params, _summary) in legacy_specs.derive(Path(__file__)).items():
    tool_specs.register_legacy(_name, _params, _summary or f"{_name} (an older tool; its arguments are listed, others accepted)",
                               read_only=_name in TRUST_PROFILE_TOOLSETS["observe_only"])


def _legacy_route(name: str, summary: str) -> None:
    """POST /tools/<name> for an older tool: any JSON object, straight to control(); OpenAPI shows the derived schema."""
    def endpoint(request: Request, body: Any = Body(default=None), x_openfist_via: Optional[str] = Header(default=None)) -> Dict[str, Any]:
        return control(ControlRequest(tool=name, args=body if isinstance(body, dict) else {}), request,
                       x_openfist_api_key=request.headers.get("x-openfist-api-key"), x_openfist_via=x_openfist_via)
    endpoint.__name__ = f"tool_{name}"
    extra = {"requestBody": {"content": {"application/json": {"schema": tool_specs.legacy_schema(name)}}}}
    app.post(f"/tools/{name}", summary=summary, tags=["legacy"], name=f"tool_{name}", openapi_extra=extra)(endpoint)


for _lspec in list(tool_specs.LEGACY.values()):
    _legacy_route(_lspec.name, _lspec.summary)


@app.post("/mcp")
def mcp_endpoint(request: Request, message: Any = Body(default=None), x_openfist_via: Optional[str] = Header(default=None)) -> Any:
    """W2.7 (B8): MCP over JSON-RPC. tools/list is the registry, filtered by this key; tools/call goes through
    control() -- the same front door, scope checks and CALL line as /control -- and a refusal is isError in the result."""
    def call(name: str, args: Dict[str, Any]) -> Tuple[bool, Any]:
        try:
            out = control(ControlRequest(tool=name, args=dict(args)), request,
                          x_openfist_api_key=request.headers.get("x-openfist-api-key"), x_openfist_via=x_openfist_via)
            return True, out
        except HTTPException as exc:
            return False, (exc.status_code, exc.detail)
    face = mcp_face.McpFace(list_tools=lambda: tools_listing(request)["tools"], call=call, version=fleet_beacon.agent_version())
    request.state.tool = mcp_face.handshake_tag(message)            # 10bf QR1 part 3: the handshake asked, on the CALL line
    reply = face.handle_payload(message)
    if reply is None:
        return JSONResponse(status_code=202, content=None)
    return JSONResponse(content=reply)


@app.get("/jobs/{job_id}/stream")
async def job_stream(job_id: str, request: Request, since: int = Query(default=0, ge=0)) -> Any:
    """W2.2 (F3): a job's log as server-sent events -- `log` events as it grows, one `exit` event when it ends."""
    from fastapi.responses import StreamingResponse
    import asyncio
    ident = getattr(request.state, "identity", None) or key_store.MASTER
    first = host_jobs.get(JOBS_DIR, job_id) if re.match(job_tools.JOB_ID, job_id) else None
    if first is None or not (ident.master or str(first.get("key") or "") == ident.id):     # W2.5: only its own key's jobs
        raise HTTPException(status_code=404, detail=f"no job {job_id}")

    async def events():
        offset = since
        while True:
            rec = host_jobs.get(JOBS_DIR, job_id, boot=agent_log.BOOT_ID) or {}
            chunk = job_tools.read_from(host_jobs.log_path(JOBS_DIR, job_id), offset)
            if chunk["text"]:
                offset = chunk["next_offset"]
                yield "event: log\ndata: " + json.dumps({"text": chunk["text"], "next_offset": offset}) + "\n\n"
            if not rec.get("running") and not chunk["more"]:
                yield "event: exit\ndata: " + json.dumps({"exit_code": rec.get("exit_code"), "minutes": rec.get("minutes"),
                                                          "next_offset": offset}) + "\n\n"
                return
            if not chunk["more"]:
                await asyncio.sleep(0.5)
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


@app.get("/frame")
def frame(
    request: Request,
    x_openfist_api_key: Optional[str] = Header(default=None),
    image_format: str = Query(default="png"),
) -> Dict[str, Any]:
    require_master(request, x_openfist_api_key)
    image = capture_screenshot_image()
    encoded = encode_image_base64(image=image, image_format=image_format)

    return {
        "ok": True,
        "mime_type": encoded["mime_type"],
        "image_base64": encoded["image_base64"],
        "bytes": encoded["bytes"],
        "captured_at": int(time.time() * 1000),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Open Fist host control agent")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    bind, why = front_door.bind_host(args.host, bool(API_KEY))     # S2: no key, no LAN
    if why:
        print(f"[host-control] LOCKED: {why}", flush=True)
    print(agent_log.boot_line(version=fleet_beacon.agent_version(), host=bind, port=args.port, key=API_KEY), flush=True)
    uvicorn.run(app, host=bind, port=args.port, log_config=agent_log.uvicorn_log_config(), access_log=False)