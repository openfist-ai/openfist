"""What this build can do, as data: phases, the workflow registry, the companion and the gate.

Extracted on 2026-09-17 (11bn), the fifth seam. Four dictionaries and nothing else -- no logic,
a handful of os.getenv reads for the tunable thresholds. /health publishes these as the answer to "what can this build do", and
tests/test_build_fingerprint.py fails on any workflow the executor can run that is not listed
here, so the registry cannot quietly fall behind the code.

Skill packs are merged into HOST_WORKFLOW_REGISTRY at startup by openfist_main (it owns the skill
loader); this module holds the entries that are code, not files.

Nothing here may import openfist_main; tests/test_module_split.py enforces that.
"""
import os
from typing import Any, Dict


HOST_MANIPULATION_IMPLEMENTED_PHASES: Dict[str, Dict[str, Any]] = {
    "phase_1": {
        "name": "Deterministic fast paths for common desktop tasks",
        "implemented": True,
        "released": True,
        "notes": [
            "Unique fast-path compiler for desktop open/type and app launch flows",
            "App alias catalog and deterministic workflow compilation added in openfist_main.py",
        ],
    },
    "phase_2": {
        "name": "Native read-back and verification",
        "implemented": True,
        "released": True,
        "notes": [
            "Active-window readback and evidence bundle mapping wired into host workflows",
            "OCR path implemented as optional opt-in capability when Tesseract is installed",
        ],
    },
    "phase_3": {
        "name": "First-class browser traversal",
        "implemented": True,
        "released": True,
        "notes": [
            "HTTP-session browser workflows added for deterministic navigate/wait/extract flows",
            "Current release is selector-lite HTTP extraction, not a full DOM automation runtime",
            "Playwright-backed interactive browser sessions added for goals requiring clicks, form fills, and page interaction",
        ],
    },
    "phase_4": {
        "name": "CRUD skill pack",
        "implemented": True,
        "released": True,
        "notes": [
            "Host file CRUD workflow compilation and evidence-backed return path added",
            "Host folder deletion exists but remains opt-in instead of default release",
        ],
    },
    "phase_5": {
        "name": "Workflow shell / skill registry",
        "implemented": True,
        "released": True,
        "notes": [
            "Lightweight workflow registry and release-channel metadata added in service/runtime",
            "Workflows are original Open Fist JSON contracts, not copied from external projects",
        ],
    },
    "phase_6": {
        "name": "Native Windows node + packaging",
        "implemented": True,
        "released": False,
        "notes": [
            "A packaged Windows desktop companion is now implemented inside the Tauri shell with native window and clipboard commands",
            "Current service release still defaults to the enhanced Python host-control agent unless operators explicitly opt into the Tauri companion channel",
        ],
    },
    "phase_7": {
        "name": "Benchmarks and release gate",
        "implemented": True,
        "released": False,
        "notes": [
            "Host-manipulation benchmark and release-gate logic now exists in the regression harness and CI workflow",
            "Current release gate measures Open Fist control-plane latency and workflow-hit quality, not full end-to-end UI action completion latency",
        ],
    },
}

WINDOWS_COMPANION_RELEASE_STATE: Dict[str, Any] = {
    "implemented": True,
    "released_by_default": False,
    "release_channel": "implemented_not_released",
    "service_default_adapter": "python_host_control_agent",
    "opt_in_adapter": "tauri_windows_companion",
    "trust_profile": (
        os.getenv("OPENFIST_WINDOWS_COMPANION_TRUST_PROFILE", "desktop_assist").strip().lower()
        or "desktop_assist"
    ),
    "implemented_commands": [
        "desktop_companion_status",
        "desktop_companion_capabilities",
        "desktop_companion_launch_app",
        "desktop_companion_list_windows",
        "desktop_companion_focus_window",
        "desktop_companion_window_bounds",
        "desktop_companion_read_clipboard",
        "desktop_companion_write_clipboard",
        "send_native_notification",
    ],
    "released_commands": [],
    "notes": [
        "The Windows companion lives in the Tauri desktop shell and ships with desktop installers.",
        "It is implemented, but it is not the default released host-control adapter in service orchestration yet.",
        "This code path is original Open Fist code, not a 1:1 copy of any external Windows node.",
    ],
}

HOST_MANIPULATION_RELEASE_GATE_CONFIG: Dict[str, Any] = {
    "implemented": True,
    "released_by_default": False,
    "gate_scope": "intent_alignment_regression_harness",
    "measured_surface": "control_plane_contract_intent_preflight_and_fast_path_compilation",
    "default_thresholds": {
        "p50_ms": float(os.getenv("OPENFIST_HOST_BENCHMARK_P50_MS", "75")),
        "p95_ms": float(os.getenv("OPENFIST_HOST_BENCHMARK_P95_MS", "150")),
        "min_pass_rate": float(os.getenv("OPENFIST_HOST_BENCHMARK_MIN_PASS_RATE", "1.0")),
        "min_workflow_hit_rate": float(os.getenv("OPENFIST_HOST_BENCHMARK_MIN_WORKFLOW_HIT_RATE", "1.0")),
    },
    "notes": [
        "CI can now fail when host-manipulation benchmark or workflow-hit thresholds regress.",
        "The current gate is intentionally explicit about what it measures: control-plane speed and deterministic workflow quality.",
    ],
}

HOST_WORKFLOW_REGISTRY: Dict[str, Dict[str, Any]] = {
    "desktop.open_and_type": {
        "version": "1.0.0",
        "phase": "phase_1",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "Launch or focus a desktop app, insert text, and read back evidence.",
    },
    "desktop.clauses": {   # 10bg CAP2 C2
        "version": "1.0.0",
        "phase": "phase_1",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "A desktop goal of several clauses done clause by clause (open apps, side by side, work out a sum in Calculator, type text or that answer, Save As to a path, a folder in File Explorer), each checked by a read.",
    },
    "browser.clauses": {   # 10bg CAP3 B1
        "version": "1.0.0",
        "phase": "phase_1",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "A page opened, its links clicked by their own words, and its title, address, main heading or a JSON value told by its key, each read back from the browser, with no model call.",
    },
    "browser.search_and_extract": {
        "version": "1.0.0",
        "phase": "phase_3",
        "release_state": "released",
        "trust_label": "browser_operator",
        "description": "Open a deterministic browser session, navigate to a search URL, and extract evidence.",
    },
    "browser.interactive_workflow": {
        "version": "1.0.0",
        "phase": "phase_3",
        "release_state": "released",
        "trust_label": "browser_operator",
        "description": "Open a Playwright browser session for interactive goals (clicking, typing, adding to cart, etc.).",
    },
    "browser.interactive_search_and_act": {
        "version": "1.0.0",
        "phase": "phase_3",
        "release_state": "released",
        "trust_label": "browser_operator",
        "description": "Deterministic Playwright browser workflow: open session, navigate, search, click results, and perform interactive actions (add to cart, etc.).",
    },
    "browser.gmail_compose": {
        "version": "1.0.0",
        "phase": "phase_3",
        "release_state": "released",
        "trust_label": "browser_operator",
        "description": "Deterministic Gmail workflow: open browser, navigate to Gmail, click Compose, fill subject/body with LLM-generated content.",
    },
    "knowledge.learn_folder": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11bt: learn a folder of the owner's documents (PDF, DOCX, text) into the knowledge index; later questions are answered from them.",
    },
    "host.file_search": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11bs: find the owner's files by name under the standard folders (read-only); hand over a copy on request.",
    },
    "files.tidy": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "file_crud",
        "description": "11cd: tidy Downloads or Desktop into category folders -- the plan shown first, one approval, every move journaled ('undo the last tidy'); never deletes, never overwrites, never leaves the folder. 'tidy downloads' / 'put .stl files in 3D Prints'.",
    },
    "triggers.manage": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11cd: watch the machine itself -- new files in a folder, a window title, the GPU going idle -- and run a registered action (tidy plan, notify) on the scheduler's tick. 'watch my Downloads folder and tidy it' / 'tell me when the GPU is idle' / 'what are you watching'.",
    },
    "owner.ledger": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11cc: the ledger of every effectful act ('what have you done today') and the needs-you tray ('what needs me', 'clear the tray'): what OpenFist did and what it is waiting on, durable across runs.",
    },
    "owner.brief": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11cc: the morning brief -- needs-you, what ran on its own, what changed, jobs, inbox, what left the machine -- composed from OpenFist's own records; schedulable ('brief me every morning at 7').",
    },
    "mods.watch": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11cf: the first non-job campaign kind -- the Arma Reforger servers' mod updates and boots, read from their own folders through folder_scan/file_fetch (no egress, no acting): 'watch my arma server at M:\\A_ArmaReforger_Server', 'what changed on my arma servers', 'which mods break my server', 'treat 'Locker deleted' as an alarm'; schedulable ('check my arma servers every hour').",
    },
    "knowledge.semantic": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11cl: the owner's documents searched by meaning as well as by words -- a local embedding model (nomic-embed-text) through the same Ollama, backfilled on the scheduler's tick, fused with FTS. 'turn on semantic search' pulls the model once on the owner's word (the Settings page's logged pull); 'is semantic search on' reports progress.",
    },
    "skills.record": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11ci: teach by showing -- 'watch me <do something>', the owner does it once, 'stop recording'; the host's record_* tools capture his own clicks and typing (never injected input, never a password) and the recording compiles into a learned skill with the typed texts as slots ('<name> with <text>'). 'what did I teach you', 'discard that recording', 'call that skill <name>'.",
    },
    "owner.activity": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11cs: 'where did my day go' -- with 'track my time' on, the scheduler looks at the active window once a tick (title, process, idle seconds; never the text) and keeps spans on this machine; 'where did my day go', 'what did I do yesterday', 'how long was I in chrome today'; 'stop tracking my time', 'forget my activity'. The brief carries yesterday.",
    },
    "feeds.manage": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11cy: the generic feed kind. 'watch the feed <url> [as <name>]' is the opt-in for that one address (RSS, Atom or JSON Feed; fetched through the host's plain-HTTP session, logged); items on the campaign tables; 'prefer/avoid <words> in my feeds' ranks them; 'what's new in my feeds', 'check my feeds', 'open feed item <n>', 'mark my feeds read', 'stop watching the feed <name>'; 'check my feeds every hour' schedules the poll and the new items are the notification.",
    },
    "tasks.manage": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "11dh: long work, out of the chat's way. 'work on X', 'in the background, X', 'deep dive into X', 'spend 2 hours on X', 'work on it' (the last request) start a TASK the stack owns: it survives restarts, yields to the owner's chat, takes one structured step at a time (a thought the owner sees, a checklist, a note, one action: web search and pages through the host's fetch session, his documents, files on his PC, sandboxed Python, a PowerShell script, or one request to the everyday agent), carries the owner's words as the access level into every call and sub-run, and ends with a report on the Tasks panel, the PC and the phone. 'what are you working on', 'show task N', 'pause/resume/stop task N', 'tell task N: ...', 'continue task N'.",
    },
    "models.catalog_refresh": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11de: 'refresh the model list' re-reads every listed model's size and existence from registry.ollama.ai (one manifest per entry, through the host's logged fetch session) into an overlay beside the memory db; the Settings box says the list's date and offers the same re-check; any Ollama tag can be typed regardless.",
    },
    "fleet.manage": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "11da: one stack, many machines. A member runs only the host agent and is paired with `install.py --join <stack name or https address>` on that machine: the stack shows a six-character code (window, tray, phone), the owner types it there, the member hands over its own agent key. 'which machines do you see' listens on the LAN (mDNS, no scan, nothing leaves the building); 'list my machines'; 'forget the machine <name>'; 'make <name> admin|assist|observe only'. Any request addressed 'on <name>: ...' or '... on <name>' runs its tool calls on that member, at that member's profile, with the machine named on the ledger line.",
    },
    "cloud.manage": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "11cx: the opt-in cloud lane. 'add my anthropic key' / 'add my openai key' takes the key once in the OpenFist window's secret dialog and puts it in the host's credential store (never a file); nothing goes to the cloud unless a request says 'use the cloud for this: ...' or 'ask claude ...' / 'ask gpt ...'; every call is a ledger line (provider/model, bytes out, bytes in) and an egress entry; not reachable from the phone. 'is the cloud connected', 'set the cloud model to <name>', 'forget my anthropic key'.",
    },
    "channel.manage": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "11cr/11cw: a channel to the owner's phone through the owner's OWN chat server (a Matrix homeserver inside the stack; federates with nobody). 'connect my phone' registers the bot and tells the owner the address, the registration token and a pairing code; one room pairs by the code; a message from that room runs through the same entry point as the UI with every door; waiting doors and notifications reach the phone. 'disconnect my phone', 'is my phone connected', 'pause the chat'.",
    },
    "owner.reliability": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "11ce: reliability as a number -- every effectful act judged from its reply's own evidence (verified / unverified / contradicted), and the code-checked bench run hands-off on the host ('run the bench', 'how reliable are you'; schedulable: 'bench me every night at 2'). Never edits the bench.",
    },
    "schedule.manage": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11bz/11ca: things OpenFist does on the owner's clock -- 'check for new jobs every morning at 7' / 'check my job email every morning' / 'stop the daily job check' / 'what's scheduled'. Only registered actions (job.discover, job.mail_sync) can be scheduled; results are notified, failures too.",
    },
    "job.mail": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11bz/11ca: a job-alert e-mail becomes queue candidates; an employer reply becomes an outcome (offer / interview / rejected / replied) for the one applied company it names -- never a guess. Pasted (11bz), or read from his webmail in his own signed-in host browser -- no credential anywhere, pages read never driven, every page in the egress log (11ca): 'check my inbox for job mail'.",
    },
    "job.outcomes": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11by: outcome learning -- 'Acme replied' / 'interview at Acme' / 'offer from Acme' / 'no response from Acme' logged against the application; 'how are my applications doing' reports the funnel per resume, board and fit with deterministic recommendations; feeds the resume pick and the queue's taste. Memory-only.",
    },
    "job.assist": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "11bx: LinkedIn/Indeed assist mode -- from a pasted posting, the resume to upload, the fit, and every answer from memory (unknowns asked once); copied to the clipboard; OpenFist never drives, reads or fetches from those sites.",
    },
    "job.queue": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "browser_operator",
        "description": "11bw: the job queue -- watch Greenhouse/Lever/Ashby boards (official public APIs, one opt-in per company), score postings against the indexed resumes and stated preferences, learn from approve/skip, review on the phone, hand approved ones to job.apply.",
    },
    "job.apply": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "browser_operator",
        "description": "11bv: apply to a job on the employer's own form (Greenhouse/Lever/Ashby first) with form fingerprinting, question memory (asked once, remembered), resume choice, a confirm before Submit, and a local application log. Never drives LinkedIn/Indeed/Built In (their terms prohibit it).",
    },
    "host.remote_restart": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "implemented_not_released",
        "trust_label": "admin_destructive",
        "description": "11bu: immediately restart a Windows machine on the owner's LAN; owner confirms, types the name back, and enters an admin login used once and never stored. Opt-in, LAN-only, fail-closed.",
    },
    "filesystem.create_update_read_delete": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "file_crud",
        "description": "Execute host-side file CRUD steps with structured evidence.",
    },
    "desktop.read_active_window": {
        "version": "1.0.0",
        "phase": "phase_2",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "Read active-window metadata or clipboard-roundtrip content.",
    },
    "desktop.capture_with_ocr": {
        "version": "1.0.0",
        "phase": "phase_2",
        "release_state": "implemented_not_released",
        "trust_label": "observe_only",
        "description": "Capture a region and perform OCR when local OCR tooling is available.",
    },
    "llm.knowledge_synthesis": {
        "version": "1.0.0",
        "phase": "phase_5",
        "release_state": "released",
        "trust_label": "semantic_knowledge",
        "description": "Answer conceptual, educational, or best-practice questions directly from LLM knowledge without web search.",
    },
    "artifact.generate_music": {
        "version": "1.0.0", "phase": "phase_5", "release_state": "released",
        "trust_label": "file_crud",
        "description": "Generate a song on the local ACE-Step backend and write it to the workspace.",
    },
    "artifact.generate_diagram": {
        "version": "1.0.0",
        "phase": "phase_5",
        "release_state": "released",
        "trust_label": "file_crud",
        "description": "Generate technical architecture diagrams as Mermaid code and SVG, written to workspace.",
    },
    # 11az: research.web has been compiling and executing since 11ax, but it was never
    # listed here -- so /health, which is what anyone reads to ask "what can this build
    # do", did not mention the workflow that answers questions the model does not know.
    # A registry that omits a released workflow is worse than no registry: it answers.
    "research.web": {
        "version": "1.0.0",
        "phase": "phase_3",
        "release_state": "released",
        "trust_label": "browser_operator",
        "description": "Read the actual sources for a question the model cannot answer from recall, then synthesise a cited answer and a runnable script.",
    },
    "compose.text": {   # 11fo
        "version": "1.0.0",
        "phase": "phase_5",
        "release_state": "released",
        "trust_label": "semantic_knowledge",
        "description": "Write the text the owner asked for (an announcement, a reply, a bio) from his request and the pages it names, and reply with it; a Discord text waits as a draft for \"post it\".",
    },
    "research.run_script": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "file_crud",
        "description": "Run a script that a previous research answer produced, behind the confirmation door.",
    },
    "filesystem.write_script": {
        "version": "1.0.0",
        "phase": "phase_4",
        "release_state": "released",
        "trust_label": "file_crud",
        "description": "Write a generated script to the workspace or an allowed host path and report where it landed.",
    },
    "desktop.open_terminal_and_run": {
        "version": "1.0.0",
        "phase": "phase_1",
        "release_state": "released",
        "trust_label": "desktop_assist",
        "description": "Open a terminal, run a command in it, and read the output back off the window.",
    },
    "math.evaluate": {
        "version": "1.0.0",
        "phase": "phase_5",
        "release_state": "released",
        "trust_label": "semantic_knowledge",
        "description": "Evaluate an arithmetic question deterministically instead of asking a model to do arithmetic.",
    },
    "settings.show_env": {
        "version": "1.0.0",
        "phase": "phase_5",
        "release_state": "released",
        "trust_label": "file_crud",
        "description": "Show OpenFist's own .env whole, exactly as written, read by the service without a model (11fu d).",
    },
    "artifact.generate_image": {
        "version": "1.0.0",
        "phase": "phase_5",
        "release_state": "released",
        "trust_label": "file_crud",
        "description": "Generate an image on the local image backend and write it to the workspace.",
    },
    "artifact.generate_svg": {
        "version": "1.0.0",
        "phase": "phase_5",
        "release_state": "released",
        "trust_label": "file_crud",
        "description": "Draw a requested subject as an SVG and write it to the workspace.",
    },
    "artifact.image_unavailable": {
        "version": "1.0.0",
        "phase": "phase_5",
        "release_state": "released",
        "trust_label": "observe_only",
        "description": "Say plainly that no image backend is configured, and what would fix it, instead of failing silently.",
    },
}
