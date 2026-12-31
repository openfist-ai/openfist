# 11ga PU4: an exact patch, like a lock pins a package; the night moves it only after the images rebuilt from it
# pass the bench (scripts/pybase.py)
FROM python:3.13.18-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# 11ga PU3: exact versions from the lock (scripts/pylocks.py), never "whatever is newest on the day of the build"
COPY requirements.lock.txt /app/requirements.lock.txt
RUN pip install --no-cache-dir -r /app/requirements.lock.txt

COPY openfist_main.py /app/openfist_main.py
# 11bh: extracted out of openfist_main.py. A module that is imported but never COPYed kills
# the container on startup with ModuleNotFoundError, and the only symptom is a stack that will
# not come back after a rebuild -- tests/test_learned_routes.py catches it before it ships.
COPY answer_formatting.py /app/answer_formatting.py
COPY research_routing.py /app/research_routing.py
COPY env_settings.py /app/env_settings.py
COPY llm_endpoints.py /app/llm_endpoints.py
COPY workflow_registry.py /app/workflow_registry.py
COPY conversation_context.py /app/conversation_context.py
COPY local_files.py /app/local_files.py
COPY workflow_context.py /app/workflow_context.py
COPY document_knowledge.py /app/document_knowledge.py
COPY response_gates.py /app/response_gates.py
COPY credential_gate.py /app/credential_gate.py
COPY job_apply.py /app/job_apply.py
COPY job_discovery.py /app/job_discovery.py
COPY job_assist.py /app/job_assist.py
COPY job_outcomes.py /app/job_outcomes.py
COPY job_mail.py /app/job_mail.py
COPY scheduler.py /app/scheduler.py
COPY queue_notes.py /app/queue_notes.py
COPY ledger.py /app/ledger.py
COPY brief.py /app/brief.py
COPY janitor.py /app/janitor.py
COPY triggers.py /app/triggers.py
COPY netdiag.py /app/netdiag.py
COPY gpu_courtesy.py /app/gpu_courtesy.py
COPY flightlog.py /app/flightlog.py
COPY gpu_fit.py /app/gpu_fit.py
COPY selfperf.py /app/selfperf.py
COPY self_improve.py /app/self_improve.py
COPY self_loop.py /app/self_loop.py
COPY busy_guard.py /app/busy_guard.py
COPY image_requests.py /app/image_requests.py
COPY reliability.py /app/reliability.py
COPY mod_watch.py /app/mod_watch.py
COPY campaigns.py /app/campaigns.py
COPY recorder.py /app/recorder.py
COPY injection_boundary.py /app/injection_boundary.py
COPY semantic_index.py /app/semantic_index.py
COPY channel.py /app/channel.py
COPY channel_matrix.py /app/channel_matrix.py
COPY cloud_lane.py /app/cloud_lane.py
COPY claude_offer.py /app/claude_offer.py
COPY claude_code_lane.py /app/claude_code_lane.py
COPY run_marker.py /app/run_marker.py
COPY community_discord.py /app/community_discord.py
COPY deliverable.py /app/deliverable.py
COPY feeds.py /app/feeds.py
COPY fleet.py /app/fleet.py
COPY static_assets.py /app/static_assets.py
COPY catalog_refresh.py /app/catalog_refresh.py
COPY task_engine.py /app/task_engine.py
COPY task_tools.py /app/task_tools.py
COPY tasks.py /app/tasks.py
COPY projects.py /app/projects.py
COPY code_worker.py /app/code_worker.py
COPY task_wait.py /app/task_wait.py
COPY fresh_facts.py /app/fresh_facts.py
COPY query_frame.py /app/query_frame.py
COPY research_read.py /app/research_read.py
COPY own_machine.py /app/own_machine.py
COPY prompt_reuse.py /app/prompt_reuse.py
COPY verdict_logprob.py /app/verdict_logprob.py
COPY model_pins.py /app/model_pins.py
COPY lessons.py /app/lessons.py
COPY night_presence.py /app/night_presence.py
COPY screen_reading.py /app/screen_reading.py
COPY desktop_clauses.py /app/desktop_clauses.py
COPY plan_step_tools.py /app/plan_step_tools.py
COPY tool_schema.py /app/tool_schema.py
COPY browser_page.py /app/browser_page.py
COPY browser_clauses.py /app/browser_clauses.py
COPY json_facts.py /app/json_facts.py
COPY watching.py /app/watching.py
COPY forge_worker.py /app/forge_worker.py
COPY content_find.py /app/content_find.py
COPY doc_memory.py /app/doc_memory.py
COPY distill.py /app/distill.py
COPY trainer_setup.py /app/trainer_setup.py
COPY model_bench.py /app/model_bench.py
COPY model_residency.py /app/model_residency.py
COPY activity.py /app/activity.py
COPY confirm_gate.py /app/confirm_gate.py
COPY permissions.py /app/permissions.py
COPY everyday.py /app/everyday.py
COPY office_docs.py /app/office_docs.py
COPY own_files.py /app/own_files.py
COPY own_docs.py /app/own_docs.py
COPY file_work.py /app/file_work.py
COPY own_media.py /app/own_media.py
COPY own_sound.py /app/own_sound.py
COPY own_sheets.py /app/own_sheets.py
COPY own_sheets_worker.py /app/own_sheets_worker.py
COPY sheet_amounts.py /app/sheet_amounts.py
COPY date_sums.py /app/date_sums.py
COPY named_files.py /app/named_files.py
COPY dictation.py /app/dictation.py
COPY own_lists.py /app/own_lists.py
COPY reminders.py /app/reminders.py
COPY table_ask.py /app/table_ask.py
COPY kill_switch.py /app/kill_switch.py
COPY corrections.py /app/corrections.py
COPY run_render.py /app/run_render.py
COPY goal_parser.py /app/goal_parser.py
COPY file_requests.py /app/file_requests.py
COPY llm_client.py /app/llm_client.py
COPY tool_dispatch.py /app/tool_dispatch.py
COPY memory_manager.py /app/memory_manager.py
COPY learned_skills.py /app/learned_skills.py
COPY learned_routes.py /app/learned_routes.py
COPY vram_broker.py /app/vram_broker.py
COPY capability_registry.py /app/capability_registry.py
COPY capability_offer.py /app/capability_offer.py
COPY skill_packs.py /app/skill_packs.py
COPY skill_gate.py /app/skill_gate.py
COPY prompt_versions.py /app/prompt_versions.py
COPY self_change.py /app/self_change.py
COPY model_trial.py /app/model_trial.py
COPY fast_path_stage.py /app/fast_path_stage.py
COPY intent_alignment.py /app/intent_alignment.py
COPY auth_security.py /app/auth_security.py
COPY model_management.py /app/model_management.py
COPY mcp_server.py /app/mcp_server.py
COPY mcp_client.py /app/mcp_client.py
COPY mcp_trust.py /app/mcp_trust.py
COPY sqlite_conn.py /app/sqlite_conn.py
COPY evaluation /app/evaluation
COPY static /app/static
COPY logo.jpg /app/logo.jpg

EXPOSE 8080

CMD ["python", "openfist_main.py"]
