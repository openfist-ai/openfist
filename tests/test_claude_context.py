"""11fq CC2-CC5 (PLAN 10at part 2): OpenFist as Claude Code's context manager.

Done means (REQUIREMENTS 11fq): recorded hook payloads from a fake session get the brief at start, the right section
for a prompt about X, nothing for "ok", a checkpoint before compaction and the brief after it; with OpenFist down
every hook returns within its budget and adds nothing; one egress line per add; "connect claude code" writes the hooks
and the MCP entry with a key scoped to the repo that is in no file, and "disconnect" takes exactly that back out.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))
import claude_context as C  # noqa: E402
import key_store  # noqa: E402
import mcp_face  # noqa: E402
import openfist_client as OC  # noqa: E402

REQS = """# Requirements of Record

## 0. How work is done here
Logs first. Read the real log before any hypothesis.

### 11fp -- something unrelated
Discord channels and the community bot.

### 11fq -- OpenFist as Claude Code's context manager
Logs are read here and returned verbatim with line numbers. The per-prompt add is capped at about 2,000 tokens.
The api key SECRET_HERE must never leave.

### 11fr -- OpenFist improves itself
The loop runs every night when the card is free.
""".replace("SECRET_HERE", "sk-" + "ant-" + "REALLOOKING" + "7" * 24)   # built at run time: no key shape in this file
PLAN = """# Plan

## 10at -- the context manager
**Part 2.** Next agent starts here, at CC1.

## 10au -- self improvement
SI0 the scoreboard.
"""


class Creds:
    def __init__(self):
        self.d = {}

    def store(self, t, v):
        self.d[t] = v

    def read(self, t):
        return self.d.get(t)

    def forget(self, t):
        return self.d.pop(t, None) is not None


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = tmp_path / "proj"
    (repo / ".git" / "info").mkdir(parents=True)
    (repo / "REQUIREMENTS.md").write_text(REQS, encoding="utf-8")
    (repo / "PLAN.md").write_text(PLAN, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    creds = Creds()
    keys = key_store.Store(tmp_path / "keys.json")
    jobs = [{"id": "20261208-1", "label": "pytest suite", "cwd": str(repo), "minutes": 3}]
    roots = {"v": None}
    C.bind(state_dir=tmp_path / "state", keys=keys, cred_store=creds.store, cred_read=creds.read, cred_forget=creds.forget,
           running_jobs=lambda: jobs, mask=lambda t: t, python="C:\\Python39\\python.exe", agent_dir=REPO / "host-control-agent",
           agent_url="http://127.0.0.1:8091", key_roots=lambda: roots["v"], home=home)
    monkeypatch.setattr(C, "git_line", lambda root: "branch master, last commit abc123 the last change")
    return {"repo": repo, "home": home, "creds": creds, "keys": keys, "state": tmp_path / "state", "roots": roots, "tmp": tmp_path}


def hook(event, repo, session="s1", **kw):
    return C.claude_context_hook(C.HookArgs(event=event, session_id=session, cwd=str(repo), **kw))


def egress_lines(env):
    p = env["state"] / "egress.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.is_file() else []


def ctx_text(out):
    return json.loads(out["text"])["hookSpecificOutput"]["additionalContext"] if out["text"] else ""


def test_a_fake_session_gets_the_brief_the_right_section_nothing_for_ok_and_a_checkpoint(env, tmp_path):
    repo = env["repo"]
    C.connect(str(repo))
    start = hook("SessionStart", repo, source="startup")
    brief = ctx_text(start)
    assert "OpenFist brief" in brief and "branch master" in brief
    assert "[PLAN.md:4] **Part 2.** Next agent starts here, at CC1." in brief         # the records' own pointer, with its place
    assert "pytest suite" in brief                                                     # a job running in this repo
    # a prompt about X gets a pointer to X's section (file, lines, heading); not the unrelated ones. TB4: a word match
    # alone costs a pointer, not the section (verbatim for every match cost more than it saved on his real sessions)
    out = hook("UserPromptSubmit", repo, prompt="how should the context manager cap the per-prompt add for claude code?")
    add = ctx_text(out)
    assert "[REQUIREMENTS.md:" in add and "### 11fq -- OpenFist as Claude Code's context manager" in add
    assert "Discord channels" not in add and "card is free" not in add and "about 2,000 tokens" not in add
    # a section named by its id comes verbatim, even without shared words -- and the one only pointed at before too
    named = ctx_text(hook("UserPromptSubmit", repo, prompt="start on PLAN 10au please"))
    assert "## 10au -- self improvement" in named and "SI0 the scoreboard." in named
    full = ctx_text(hook("UserPromptSubmit", repo, prompt="do 11fq"))          # short, but it names a section
    assert "The per-prompt add is capped at about 2,000 tokens." in full
    assert "«secret»" in full and "REALLOOKING" not in full                    # masked before it leaves
    # nothing for a follow-up, nothing for a section already added in this session
    assert hook("UserPromptSubmit", repo, prompt="ok")["text"] == ""
    assert hook("UserPromptSubmit", repo, prompt="go on")["text"] == ""
    assert hook("UserPromptSubmit", repo, prompt="how should the context manager cap the per-prompt add for claude code?")["text"] == ""
    # before compaction: his words verbatim, files in flight, running jobs -- plain text (the summary's instructions)
    tr = tmp_path / "t.jsonl"
    rows = [{"type": "user", "message": {"role": "user", "content": "From now on I want every hook to fail open within its budget."}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "I want nothing from here"}]}},
            {"type": "user", "message": {"role": "user", "content": "<command-name>/compact</command-name>"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Edit",
                                                                                 "input": {"file_path": "D:/proj/claude_context.py"}}]}}]
    tr.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    pre = hook("PreCompact", repo, transcript_path=str(tr), trigger="auto")
    assert pre["text"].startswith("Keep the owner's own words")
    assert '"From now on I want every hook to fail open within its budget."' in pre["text"]
    assert "I want nothing from here" not in pre["text"] and "D:/proj/claude_context.py" in pre["text"]
    # after compaction: the brief again, with his words; the section may be added again
    after = ctx_text(hook("SessionStart", repo, source="compact"))
    assert "From now on I want every hook to fail open" in after and "Where the last session stood" in after
    assert hook("UserPromptSubmit", repo, prompt="how should the context manager cap the per-prompt add for claude code?")["text"]
    # one egress line per add, with bytes and sources; none for the adds that were nothing
    lines = egress_lines(env)
    assert [x["event"] for x in lines] == ["SessionStart", "UserPromptSubmit", "UserPromptSubmit", "UserPromptSubmit", "PreCompact", "SessionStart", "UserPromptSubmit"]
    assert all(x["bytes"] > 0 and x["sources"] and x["session"] == "s1" for x in lines)


def test_the_next_line_is_the_plans_hand_over_line_never_a_blank_one(env):
    repo = env["repo"]
    (repo / "REQUIREMENTS.md").write_text(REQS + "\n### 11zz -- later\n\nNext: ship the thing.\n", encoding="utf-8")
    (repo / "PLAN.md").write_text("# Plan\n\n## 10au\n**Next agent starts at 10au SI0.**\n", encoding="utf-8")
    C.connect(str(repo))
    conn = C._db()
    try:
        assert C.next_line(conn, C.norm_root(repo)) == "[PLAN.md:4] **Next agent starts at 10au SI0.**"
        (repo / "PLAN.md").write_text("# Plan\n", encoding="utf-8")
        C.index_repo(conn, C.norm_root(repo))
        line = C.next_line(conn, C.norm_root(repo))
        assert line.startswith("[REQUIREMENTS.md:") and line.endswith("Next: ship the thing.")
    finally:
        conn.close()


def test_a_repos_own_records_file_indexes_its_docs_by_their_path_and_nothing_outside(env, tmp_path):
    """11fq CC6: a project of the owner's keeps its records under docs/. `.openfist-records` names them; a section is cited by its path
    in the repo so Claude reads the right lines; a pattern out of the repo (absolute, a drive, `..`) is never followed."""
    repo = env["repo"]
    (repo / "docs").mkdir()
    (repo / "docs" / "STATUS.md").write_text("# Status\n\n## V1920 flicker\nThe floating origin moves every 256 m.\n", encoding="utf-8")
    (repo / "docs" / "LOG_REVIEW.md").write_text("# Logs\n\n## Flicker\nORIGIN_FRAMES low_frames above 0.\n", encoding="utf-8")
    outside = tmp_path / "secret_notes"
    outside.mkdir()
    (outside / "PLAN_private.md").write_text("# Private\n\n## keys\nnever indexed\n", encoding="utf-8")
    (repo / C.RECORDS_FILE).write_text(
        "# the project's records\ndocs/STATUS.md\ndocs/LOG_*.md  # the alarms\n\n../secret_notes/*.md\n"
        + str(outside / "PLAN_private.md") + "\nC:/Windows/*.md\ndocs\\STATUS.md\n", encoding="utf-8")
    assert C.repo_record_globs(str(repo)) == ["docs/STATUS.md", "docs/LOG_*.md"]
    got = C.connect(str(repo))
    assert got["records"] == ["REQUIREMENTS.md", "PLAN.md", "docs/STATUS.md", "docs/LOG_REVIEW.md"]
    conn = C._db()
    try:
        root = C.norm_root(repo)
        files = {r[0] for r in conn.execute("SELECT DISTINCT file FROM sections WHERE root=?", (root,))}
        assert files == {"REQUIREMENTS.md", "PLAN.md", "docs/STATUS.md", "docs/LOG_REVIEW.md"}
        hit = C.relevant_sections(conn, root, "why does the floating origin flicker every 256 m")
        assert hit and hit[0]["file"] == "docs/STATUS.md"
        assert C.clip_section(hit[0], 2000).startswith("[docs/STATUS.md:3-4]")
        assert not any("never indexed" in r[0] for r in conn.execute("SELECT body FROM sections WHERE root=?", (root,)))
    finally:
        conn.close()


def test_stop_and_postcompact_store_but_add_nothing(env, tmp_path):
    C.connect(str(env["repo"]))
    out = hook("Stop", env["repo"], last_assistant_message="Done.\n- Decision: the brief stays under 2,000 tokens by default.")
    assert out["text"] == ""
    out = hook("PostCompact", env["repo"], compact_summary="We built CC1 and CC2; CC3 is next.")
    assert out["text"] == "" and egress_lines(env) == []
    brief = ctx_text(hook("SessionStart", env["repo"], session="s2", source="startup"))
    assert "We built CC1 and CC2; CC3 is next." in brief and "the brief stays under 2,000 tokens by default." in brief


def test_an_unconnected_folder_and_a_key_for_another_repo_get_nothing(env, tmp_path):
    C.connect(str(env["repo"]))
    other = tmp_path / "other"
    other.mkdir()
    assert hook("SessionStart", other, source="startup")["text"] == ""
    env["roots"]["v"] = [str(other)]
    assert hook("SessionStart", env["repo"], source="startup")["text"] == ""
    assert egress_lines(env) == []


def test_a_slow_or_failing_hook_returns_within_its_budget_and_adds_nothing(env, monkeypatch):
    C.connect(str(env["repo"]))
    monkeypatch.setitem(C.BUDGET_SECONDS, "UserPromptSubmit", 0.3)
    monkeypatch.setitem(C.HANDLERS, "UserPromptSubmit", lambda conn, root, a: (time.sleep(2) or ("late", ["x"])))
    t0 = time.time()
    out = hook("UserPromptSubmit", env["repo"], prompt="anything about the context manager here")
    assert time.time() - t0 < 1.0 and out["text"] == "" and "TimeoutError" in out["why"]
    monkeypatch.setitem(C.HANDLERS, "UserPromptSubmit", lambda conn, root, a: 1 / 0)
    assert hook("UserPromptSubmit", env["repo"], prompt="anything about the context manager")["text"] == ""
    # no egress line, no add
    monkeypatch.setitem(C.HANDLERS, "UserPromptSubmit", C.on_prompt)
    monkeypatch.setattr(C, "egress", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    assert hook("UserPromptSubmit", env["repo"], prompt="how should the context manager cap the add?")["text"] == ""


def test_with_openfist_down_the_command_hook_prints_nothing_and_exits_0_fast():
    said = []

    class Down:
        def call(self, *a, **k):
            raise ConnectionRefusedError("no agent")
    t0 = time.time()
    rc = OC.claude_hook("http://127.0.0.1:9", json.dumps({"hook_event_name": "SessionStart", "cwd": str(REPO), "source": "startup"}),
                        say=said.append, read=lambda t: "ofk_abc123_x", client=lambda u, k: Down())
    assert rc == 0 and said == [] and time.time() - t0 < 1.0
    assert OC.claude_hook("u", "not json", say=said.append) == 0 and said == []
    # no key for this folder: nothing is called at all
    assert OC.claude_hook("u", json.dumps({"cwd": str(REPO)}), say=said.append, read=lambda t: None,
                          client=lambda u, k: pytest.fail("no key, no call")) == 0 and said == []
    OC.claude_headers(str(REPO), say=said.append, read=lambda t: None)
    assert said == ["{}"]


def test_the_command_hook_forwards_his_fields_and_prints_the_text(env):
    sent = {}

    class Up:
        def call(self, tool, **args):
            sent.update(tool=tool, **args)
            return {"ok": True, "result": {"ok": True, "text": '{"hookSpecificOutput": {}}'}}
    said = []
    target = OC.claude_target(str(env["repo"]))
    payload = {"hook_event_name": "SessionStart", "cwd": str(env["repo"] / "sub"), "session_id": "s9", "source": "resume",
               "custom_instructions": None, "unknown_field": "x"}
    OC.claude_hook("u", json.dumps(payload), say=said.append, read=lambda t: "KEY" if t == target else None, client=lambda u, k: Up())
    assert said == ['{"hookSpecificOutput": {}}'] and sent["tool"] == "claude_context_hook" and sent["event"] == "SessionStart"
    assert sent["custom_instructions"] == "" and "unknown_field" not in sent and sent["source"] == "resume"
    assert OC.CLAUDE_CRED_PREFIX == C.CRED_PREFIX and target == C.cred_target(str(env["repo"]))


def test_connect_writes_hooks_and_mcp_with_a_scoped_key_in_no_file_and_disconnect_takes_only_ours(env):
    repo, home = env["repo"], env["home"]
    sfile = repo / ".claude" / "settings.local.json"
    sfile.parent.mkdir()
    his = {"permissions": {"allow": ["Bash(npm test)"]},
           "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}
    sfile.write_text(json.dumps(his), encoding="utf-8")
    res = C.claude_connect(C.ConnectArgs(action="connect", repos=[str(repo)]))["results"][0]
    key = env["creds"].d[C.cred_target(str(repo))]
    assert key.startswith("ofk_")
    rec = [k for k in env["keys"].list() if k["id"] == res["key_id"]][0]
    assert rec["roots"] == [str(repo.resolve())] and not rec["elevate"] and not rec["owner_words"]
    assert set(rec["tools"]) == set(C.KEY_TOOLS) and "run_script" not in rec["tools"] and "job_start" not in rec["tools"]
    data = json.loads(sfile.read_text(encoding="utf-8"))
    assert data["permissions"] == his["permissions"] and data["enabledMcpjsonServers"] == ["openfist"]
    assert {"type": "command", "command": "say done"} in data["hooks"]["Stop"][0]["hooks"]
    start = data["hooks"]["SessionStart"][-1]["hooks"][0]
    assert start["type"] == "command" and "openfist_client.py" in start["command"] and start["command"].endswith("claude-hook")
    ups = data["hooks"]["UserPromptSubmit"][-1]["hooks"][0]
    assert ups["type"] == "mcp_tool" and ups["server"] == "openfist" and ups["tool"] == "claude_context_hook"
    assert ups["input"]["prompt"] == "${prompt}" and ups["timeout"] <= 10
    mcp = json.loads((repo / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["openfist"]
    assert mcp["type"] == "http" and mcp["url"].endswith("/mcp") and "claude-headers" in mcp["headersHelper"] and "headers" not in mcp
    assert ".mcp.json" in (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    # the key is in the credential store only -- in no file connect wrote or the agent keeps
    for p in [sfile, repo / ".mcp.json", repo / ".git" / "info" / "exclude"] + list(env["state"].glob("*")) + [env["tmp"] / "keys.json"]:
        if p.is_file():
            assert key not in p.read_bytes().decode("utf-8", "replace"), p
    # connecting again replaces (one set of our hooks, the old key revoked)
    res2 = C.connect(str(repo))
    data = json.loads(sfile.read_text(encoding="utf-8"))
    assert len(data["hooks"]["UserPromptSubmit"]) == 1 and len(data["hooks"]["Stop"]) == 2
    assert [k for k in env["keys"].list() if k["id"] == res["key_id"]][0]["revoked"] and res2["key_id"] != res["key_id"]
    out = C.claude_connect(C.ConnectArgs(action="disconnect", repos=[str(repo)]))["results"][0]
    assert out["was_connected"]
    data = json.loads(sfile.read_text(encoding="utf-8"))
    assert data == his and not (repo / ".mcp.json").exists() and C.cred_target(str(repo)) not in env["creds"].d
    assert [k for k in env["keys"].list() if k["id"] == res2["key_id"]][0]["revoked"]
    assert C.claude_connect(C.ConnectArgs(action="status"))["connected"] == []


def test_a_repo_with_its_own_mcp_json_gets_the_entry_in_his_local_scope(env):
    repo, home = env["repo"], env["home"]
    (repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"theirs": {"command": "x"}}}), encoding="utf-8")
    his = {"oauthAccount": {"emailAddress": "owner@example.invalid"}, "projects": {"D:/other": {"allowedTools": ["Read"]}}}
    (home / ".claude.json").write_text(json.dumps(his), encoding="utf-8")   # 11fz NG3: his sign-in and other projects
    C.connect(str(repo))
    assert json.loads((repo / ".mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {"theirs": {"command": "x"}}}
    cfg = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    key = C._project_key(str(repo))
    assert "\\" not in key and cfg["projects"][key]["mcpServers"]["openfist"]["type"] == "http"
    C.disconnect(str(repo))
    cfg = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    assert "openfist" not in cfg["projects"][key]["mcpServers"]
    assert cfg["oauthAccount"] == his["oauthAccount"] and cfg["projects"]["D:/other"] == his["projects"]["D:/other"]
    assert json.loads((repo / ".mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {"theirs": {"command": "x"}}}


def test_the_hook_tools_mcp_answer_is_exactly_the_hook_text():
    out = mcp_face.content_for("claude_context_hook", {"ok": True, "result": {"ok": True, "text": "keep this", "added": 9}})
    assert out == {"content": [{"type": "text", "text": "keep this"}], "isError": False}
    assert mcp_face.content_for("claude_context_hook", {"result": {"text": ""}})["content"][0]["text"] == ""


def test_measurement_splits_sessions_before_and_after_connecting(env):
    repo, home = env["repo"], env["home"]
    folder = home / ".claude" / "projects" / __import__("re").sub(r"[^A-Za-z0-9]", "-", str(repo.resolve()))
    folder.mkdir(parents=True)

    def session(name, start_tokens, read, compactions):
        rows = [{"type": "assistant", "timestamp": "2026-12-08T10:00:00Z", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": start_tokens - 10, "output_tokens": 5},
                 "content": [{"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": "D:/proj/REQUIREMENTS.md"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": "x" * read}]}}]
        rows += [{"type": "system", "subtype": "compact_boundary"}] * compactions
        p = folder / f"{name}.jsonl"
        p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        return p
    old = session("old", 40000, 80000, 2)
    import os
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    C.connect(str(repo))
    session("new", 25000, 4000, 0)
    m = C.claude_connect(C.ConnectArgs(action="measure", repos=[str(repo)]))["results"][0]
    assert m["summary"]["before"] == {"sessions": 1, "tokens_at_start": 40000.0, "record_and_log_read_tokens": 20000.0, "compactions": 2.0}
    assert m["summary"]["after"]["tokens_at_start"] == 25000.0 and m["summary"]["after"]["record_and_log_read_tokens"] == 1000.0


def test_the_chat_phrases_and_the_installer_switch_reach_the_host_tool(env, monkeypatch, tmp_path):
    import cloud_lane
    import claude_code_lane as L
    assert cloud_lane.parse_request("connect claude code") == {"action": "claude_context_connect", "what": ""}
    assert cloud_lane.parse_request("disconnect claude code from kitchenapp")["action"] == "claude_context_disconnect"
    assert cloud_lane.parse_request("connect claude")["action"] == "connect"                 # the API key, as before
    assert cloud_lane.parse_request("install claude code") == {"action": "claude_code_install"}
    assert cloud_lane.parse_request("is openfist saving claude code?") == {"action": "claude_context_measure"}
    assert all(cloud_lane.ACTIONS[a] is L.context_manage for a in ("claude_context_connect", "claude_context_disconnect", "claude_context_measure"))
    monkeypatch.setattr(L.projects, "all_projects", lambda db: [{"name": "game", "folder": "E:\\src\\game"}, {"name": "x", "folder": ""}])
    assert L.repos_for("db", "") == ([], "") and L.repos_for("db", "this repo") == ([], "")
    assert L.repos_for("db", "all my projects") == (["E:\\src\\game"], "")
    assert L.repos_for("db", "nowhere")[0] is None
    calls = []

    async def owner_tool(tool, args, timeout_seconds):
        calls.append((tool, args))
        return {"ok": True, "result": {"ok": True, "results": [{"ok": True, "repo": "D:\\openfist", "written": ["a", "b"], "records": ["PLAN.md"]}]}}

    class Ports:
        execute_owner_tool = staticmethod(owner_tool)
    monkeypatch.setattr(L.ledger, "record", lambda *a, **k: None)
    ok, pub, text = asyncio.run(L.context_manage("claude_context_connect", Ports(), "db", run_id="r1", args={"what": ""}))
    assert ok and calls == [("claude_connect", {"action": "connect", "repos": []})] and "credential store" in text
    sys.path.insert(0, str(REPO / "scripts"))
    import install
    got = []
    assert install.claude_code_switch("status", [], call=lambda t, a: got.append((t, a)) or {"ok": True, "result": {"ok": True}}) == 0
    assert got == [("claude_connect", {"action": "status", "repos": []})]
