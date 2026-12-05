"""11cf -- Arma Reforger mod updates watched from the servers' own folders: the first non-job campaign kind.

The shape is the job engine's (watch → items → change → outcome → taste → schedule → tell) with no egress at
all: the module reads the mapped server drives through folder_scan and file_fetch and never acts. Pinned here:
the path mapping, the boot classifier (with Alex's rule that a property alarm outranks everything), version
changes becoming events, the first boot after an update carrying the blame, the taste table, the phrases, the
scheduler action, and the structural fact that only three host tools are ever named.
"""
import ast
import asyncio
import base64
import io
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import ledger as L  # noqa: E402
import mod_watch as M  # noqa: E402
import scheduler as sc  # noqa: E402

SRC = io.open(REPO / "openfist-service" / "mod_watch.py", encoding="utf-8").read()
MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()

ROOT = "M:\\A_ArmaReforger_Server"
ADDONS = "M:\\Users\\alex\\Documents\\My Games\\demo_TBG\\addons"
LOGS = "M:\\Users\\alex\\Documents\\My Games\\demo_TBG\\logs"
LAST_RUN = """=== replace-mods-gproj.cmd  Sun 09/27/2026 20:21:38.43
  this script : C:\\A_ArmaReforger_Server\\replace-mods-gproj.cmd
  config      : C:\\A_ArmaReforger_Server\\live\\demo_TBG.json
  addons      : C:\\Users\\alex\\Documents\\My Games\\demo_TBG\\addons
Mods written: 3
"""
CONFIG = {"game": {"name": "Demo", "mods": [
    {"modId": "6BB74A11E5F0C001", "name": "Terd Fergasen's Battle Royale"},
    {"modId": "595F2BF2F44836FB", "name": "RHS: Status Quo"},
    {"modId": "610C8532D3756F2D", "name": "Motorboat"},
]}}


def _log(started_local, started_utc, body):
    return (f"---------------------------------------------\nLog C:\\x\\console.log started at {started_local} ({started_utc} UTC)\n\n"
            "20:21:39.267 ENGINE       : Initializing engine, version 192142\n"
            "20:21:39.267 ENGINE       : CLI Params: -flushGarbageInterval 900 -maxFPS 60 -config .\\demo_TBG.json -profile demo_TBG \n" + body)


CLEAN = _log("2026-09-27 20:21:39", "2026-09-28 03:21:39", "20:21:50.000 RPL          : Starting RPL server\n20:22:10.000 BACKEND      : Server registered\n20:22:12.000 DEFAULT      : Entered online game state\n")
ERRORS = _log("2026-09-27 21:00:00", "2026-09-28 04:00:00", "21:00:10.000 SCRIPT       (E): Missing variable 'x' in MOO_Loot.c\n21:00:11.000 SCRIPT       (E): Compile failed\n21:00:20.000 DEFAULT      : Entered online game state\n")
BIND = _log("2026-09-27 22:00:00", "2026-09-28 05:00:00", "22:00:01.000 RPL          : Starting RPL server\n22:00:01.200 ENGINE      (E): Unable to initialize the game\n")
ALARM = _log("2026-09-27 23:00:00", "2026-09-28 06:00:00", "23:00:20.000 DEFAULT      : Entered online game state\n23:05:00.000 SCRIPT       : [MOO_LockerProtection] Locker deleted at <1200, 40, 900> owner=Steve\n")


class _Box:
    """Two mapped server drives as folder_scan/file_fetch see them."""
    def __init__(self, db):
        self.db_path = str(db)
        self.versions = {"TerdFergasensBattlegrounds_6BB74A11E5F0C001": ("Terd Fergasen's Battle Royale", "1.0.44", "2026-09-27T20:21:00Z"),
                         "RHS-StatusQuo_595F2BF2F44836FB": ("RHS: Status Quo", "0.16.5208", "2026-09-23T19:29:00Z"),
                         "Motorboat_610C8532D3756F2D": ("Motorboat", "0.0.12", "2026-08-18T09:18:00Z")}
        self.logs = {"logs_2026-09-27_20-21-39": (CLEAN, "2026-09-28T03:21:39Z")}
        self.calls, self.notes = [], []

    def _entries_addons(self):
        return [{"name": n, "path": ADDONS + "\\" + n, "is_dir": True, "size": 0, "mtime": v[2], "ext": ""} for n, v in self.versions.items()] + \
               [{"name": "saves", "path": ADDONS + "\\saves", "is_dir": True, "size": 0, "mtime": "2026-07-19T22:45:00Z", "ext": ""}]

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        if tool == "notification_send":
            self.notes.append(args["body"])
            return {"ok": True}
        if tool == "folder_scan":
            f = args["folder"]
            if f == ADDONS:
                return {"ok": True, "folder": f, "entries": self._entries_addons()}
            if f == LOGS:
                return {"ok": True, "folder": f, "entries": [{"name": n, "path": LOGS + "\\" + n, "is_dir": True, "size": 0, "mtime": v[1], "ext": ""} for n, v in self.logs.items()]}
            return {"ok": False, "error": "HTTP 403", "result": {"detail": "refused: not a readable folder"}}
        if tool == "file_fetch":
            p = args["path"]
            text = None
            if p == ROOT + "\\mods-gproj-last-run.log":
                text = LAST_RUN
            elif p == ROOT + "\\live\\demo_TBG.json":
                text = json.dumps(CONFIG)
            elif p.startswith(ADDONS + "\\") and p.endswith("\\ServerData.json"):
                name = p[len(ADDONS) + 1:-len("\\ServerData.json")]
                if name in self.versions:
                    title, ver, _ = self.versions[name]
                    text = json.dumps({"id": name.split("_")[-1], "name": title, "revision": {"version": ver}})
            elif p.startswith(LOGS + "\\") and p.endswith("\\console.log"):
                name = p[len(LOGS) + 1:-len("\\console.log")]
                if name in self.logs:
                    text = self.logs[name][0]
            if text is None:
                return {"ok": False, "error": "HTTP 404", "result": {"detail": "file_fetch target does not exist"}}
            raw = text.encode("utf-8")
            return {"ok": True, "tool": tool, "result": {"ok": True, "path": p, "bytes": len(raw), "content_base64": base64.b64encode(raw).decode("ascii")}}
        return {"ok": False, "error": f"unexpected {tool}"}


def _run(coro):
    return asyncio.run(coro)


# ----------------------------------------------------------------------------- pure pieces
def test_server_paths_are_mapped_onto_the_drive_the_root_lives_on():
    assert M.map_server_path(ROOT, "C:\\Users\\alex\\Documents\\My Games\\demo_TBG\\addons") == ADDONS
    assert M.map_server_path("N:\\A_ArmaReforger_Server2", "C:/A_ArmaReforger_Server/live/x.json") == "N:\\A_ArmaReforger_Server\\live\\x.json"
    assert M.map_server_path("/srv/arma", "/home/alex/x") == "/home/alex/x"
    assert M.parse_last_run(LAST_RUN) == {"config": "C:\\A_ArmaReforger_Server\\live\\demo_TBG.json", "addons": "C:\\Users\\alex\\Documents\\My Games\\demo_TBG\\addons"}
    assert M.parse_addon_dir("RHS-StatusQuo_595F2BF2F44836FB") == ("RHS-StatusQuo", "595F2BF2F44836FB") and M.parse_addon_dir("saves") == ("", "")
    assert M.boot_stamp("logs_2026-09-27_20-21-39") == "2026-09-27T20:21:39" and M.boot_stamp("profile") == ""
    assert [m["id"] for m in M.mods_from_config(CONFIG)] == ["6BB74A11E5F0C001", "595F2BF2F44836FB", "610C8532D3756F2D"]
    assert M.boot_started_utc(CLEAN, "x") == "2026-09-28T03:21:39Z" and M.boot_started_utc("no header", "fallback") == "fallback"


@pytest.mark.parametrize("text,outcome,severity", [
    (CLEAN, "clean", 0), (ERRORS, "errors", 2), (BIND, "failed", 3), (ALARM, "alarms", 4),
    (_log("a", "b", "x CrashReporter launched\n"), "crash", 3),
    (_log("a", "b", "20:00:00.000 RPL          : Starting RPL server\n"), "failed", 3),
])
def test_a_boot_is_classified_from_its_own_log(text, outcome, severity):
    v = M.classify_boot(text)
    assert (v["outcome"], v["severity"]) == (outcome, severity), v
    assert v["config"] == ".\\demo_TBG.json" and v["profile"] == "demo_TBG"


def test_the_usual_handful_of_script_errors_is_not_news_but_a_jump_is():
    """His servers boot with 3-19 SCRIPT (E) lines every time (read 2026-09-28). Only a jump against the previous boot counts."""
    def _errs(n):
        return _log("a", "b", "".join("21:00:10.000 SCRIPT       (E): x\n" for _ in range(n)) + "21:00:20.000 DEFAULT      : Entered online game state\n")
    three, seven, eight = _errs(3), _errs(7), _errs(8)
    assert M.classify_boot(three, baseline_errors=None)["outcome"] == "errors"        # nothing to compare with: say so
    assert M.classify_boot(three, baseline_errors=3)["outcome"] == "clean"            # the usual
    assert M.classify_boot(eight, baseline_errors=7)["outcome"] == "clean"            # 7 -> 8 is noise
    assert M.classify_boot(seven, baseline_errors=3)["outcome"] == "errors"           # 3 -> 7 is a jump
    assert M.classify_boot(three, baseline_errors=0)["outcome"] == "errors"           # a clean server starting to error is news


def test_a_server_still_starting_is_not_called_failed_and_an_alarm_outranks_everything():
    assert M.classify_boot(_log("a", "b", "20:00:00.000 RPL          : Starting RPL server\n"), still_writing=True)["outcome"] == "starting"
    v = M.classify_boot(ALARM + "23:06:00.000 SCRIPT       (E): also broken\n")
    assert v["outcome"] == "alarms" and v["script_errors"] == 1 and v["alarms"][0].startswith("23:05:00.000 SCRIPT       : [MOO_LockerProtection] Locker deleted")
    assert M.classify_boot(CLEAN + "x [MOO_LootCanary] 0 destroyed this pass\n")["outcome"] == "clean"      # a canary REPORTING is not an alarm
    assert M.classify_boot(CLEAN + "x [MOO_LootCanary] 3 lockers destroyed by recycler\n")["outcome"] == "alarms"


# ----------------------------------------------------------------------------- the loop
def test_first_look_is_a_baseline_then_a_version_change_is_an_update_and_the_next_boot_carries_the_blame(tmp_path):
    db = tmp_path / "m.db"
    box = _Box(db)
    M.add_server(db, ROOT)
    out = _run(M.poll_server(db, box, M.list_servers(db)[0]))
    assert out["ok"] and out["mods"] == 3 and out["updates"] == [] and [b["outcome"] for b in out["boots"]] == ["clean"]
    s = M.list_servers(db)[0]
    assert s["live_config"] == ROOT + "\\live\\demo_TBG.json" and s["addons_dir"] == ADDONS and s["logs_dir"] == LOGS
    assert {c[0] for c in box.calls} == {"file_fetch", "folder_scan"}
    # RHS updates; the server reboots into script errors
    box.versions["RHS-StatusQuo_595F2BF2F44836FB"] = ("RHS: Status Quo", "0.16.5300", "2026-09-28T03:50:00Z")
    box.logs["logs_2026-09-27_21-00-00"] = (ERRORS, "2026-09-28T04:00:00Z")
    out = _run(M.poll_all(db, box))
    r = out["results"][0]
    assert r["updates"] == [{"mod_id": "595F2BF2F44836FB", "name": "RHS: Status Quo", "old": "0.16.5208", "new": "0.16.5300", "at": "2026-09-28T03:50:00Z"}]
    assert [b["outcome"] for b in r["boots"]] == ["errors"] and r["boots"][0]["updates_before"] == [{"key": "M:\\A_ArmaReforger_Server|595F2BF2F44836FB", "old": "0.16.5208", "new": "0.16.5300", "name": "RHS: Status Quo"}]
    assert "RHS: Status Quo 0.16.5208→0.16.5300" in out["notify"] and box.notes == []          # poll_all reports; the scheduler notifies
    items = L.tray_items(db)
    assert len(items) == 1 and items[0]["title"] == "Arma M:\\A_ArmaReforger_Server: errors boot" and items[0]["say"] == "what changed on my arma servers"
    assert [(a["action"], a["ok"]) for a in L.recent(db, source="mod_watch")] == [("mod.update", 1)]
    # the same look again changes nothing
    again = _run(M.poll_all(db, box))
    assert again["results"][0]["updates"] == [] and again["results"][0]["boots"] == [] and again["notify"] == ""
    # a clean boot later with nothing updated in between is filed and blames no one
    box.logs["logs_2026-09-27_22-30-00"] = (CLEAN.replace("2026-09-28 03:21:39", "2026-09-28 05:30:00"), "2026-09-28T05:30:00Z")
    out3 = _run(M.poll_all(db, box))
    assert out3["results"][0]["boots"][0]["outcome"] == "clean" and out3["results"][0]["boots"][0]["updates_before"] == []
    risk = M.risk_table(db)
    assert risk == [{"key": "M:\\A_ArmaReforger_Server|595F2BF2F44836FB", "name": "RHS: Status Quo", "updates": 1, "bad": 1, "clean": 0, "worst": "errors"}]
    text = M.render_changes(M.recent_changes(db, hours=24.0 * 365 * 20))   # fixed 2026-09 dates: a window that never slides past them
    assert "RHS: Status Quo 0.16.5208 → 0.16.5300" in text and "21-00-00: errors (2 script error(s)) — after RHS: Status Quo 0.16.5208→0.16.5300" in text
    assert "RHS: Status Quo: 1 update(s) → 1 bad boot(s), 0 clean (worst: errors)" in M.render_risk(risk)


def test_an_alarm_boot_puts_the_line_itself_in_the_tray(tmp_path):
    db = tmp_path / "m.db"
    box = _Box(db)
    M.add_server(db, ROOT)
    _run(M.poll_all(db, box))
    box.logs["logs_2026-09-27_23-00-00"] = (ALARM, "2026-09-28T06:00:00Z")
    out = _run(M.poll_all(db, box))
    b = out["results"][0]["boots"][0]
    assert b["outcome"] == "alarms" and b["severity"] == 4 and "Locker deleted" in b["alarms"][0]
    item = L.tray_items(db)[0]
    assert item["title"] == "Arma M:\\A_ArmaReforger_Server: alarms boot" and "Locker deleted" in item["detail"]
    assert "alarms" in out["notify"] and "no mod updates since the previous boot" in out["notify"]


def test_a_server_whose_folders_cannot_be_read_says_so_and_nothing_raises(tmp_path):
    db = tmp_path / "m.db"

    class _Dark(_Box):
        async def execute_tool(self, tool, args, timeout_seconds):
            return {"ok": False, "error": "HTTP 403", "result": {"detail": "refused: not a readable folder"}}
    M.add_server(db, "N:\\A_ArmaReforger_Server2")
    out = _run(M.poll_all(db, _Dark(db)))
    assert out["ok"] is False and "could not find the live config" in out["summary"] and "mods-gproj-last-run.log" in out["summary"]
    assert M.list_servers(db)[0]["last_summary"].startswith("N:\\A_ArmaReforger_Server2: could not find")


def test_the_owner_adds_alarm_patterns_and_a_bad_regex_is_taken_literally(tmp_path):
    db = tmp_path / "m.db"
    assert M.add_alarm_pattern(db, "Base destroyed by") and M.add_alarm_pattern(db, "[unclosed")
    pats = M.alarm_patterns(db)
    assert "Base destroyed by" in pats and "\\[unclosed" in pats and len(pats) == len(M.DEFAULT_ALARM_PATTERNS) + 2
    v = M.classify_boot(CLEAN + "x Base destroyed by raiders at <1,2,3>\n", pats)
    assert v["outcome"] == "alarms"


# ----------------------------------------------------------------------------- phrases, gating, the step, the schedule
@pytest.mark.parametrize("goal,expect", [
    ("watch my arma server at M:\\A_ArmaReforger_Server", {"action": "watch", "root": "M:\\A_ArmaReforger_Server"}),
    ("watch the reforger server in N:\\A_ArmaReforger_Server2\\", {"action": "watch", "root": "N:\\A_ArmaReforger_Server2"}),
    ("watch my arma servers", {"action": "watch", "root": ""}),
    ("what changed on my arma servers", {"action": "changes"}),
    ("arma mod updates", {"action": "changes"}),
    ("how are my reforger servers", {"action": "changes"}),
    ("which mods break my server", {"action": "risk"}),
    ("stop watching my arma server at M:\\A_ArmaReforger_Server", {"action": "unwatch", "root": "M:\\A_ArmaReforger_Server"}),
    ("treat 'Base destroyed' as an alarm in the arma logs", {"action": "alarm", "pattern": "Base destroyed"}),
    ("check my arma servers every hour", None),                    # the scheduler's
    ("watch my downloads folder and tidy it", None),               # the janitor's
    ("what changed in my resume", None),
    ("open notepad", None),
])
def test_mod_phrases(goal, expect):
    assert M.parse_mod_request(goal) == expect


def test_compile_needs_the_two_read_tools_and_is_terminal():
    wf = M.compile_mod_watch("what changed on my arma servers", {"folder_scan", "file_fetch"})
    assert wf["workflow"] == "mods.watch" and wf["terminal"] is True and wf["steps"][0]["tool"] == "__mod_watch__" and wf["inputs"] == {"action": "changes"}
    assert M.compile_mod_watch("what changed on my arma servers", {"folder_scan"})["inputs"] == {"action": "unavailable", "tools": ["file_fetch"]}
    assert M.compile_mod_watch("which mods break my server", set())["inputs"] == {"action": "risk"}       # memory only
    assert M.compile_mod_watch("open notepad", {"folder_scan", "file_fetch"}) is None


def test_run_step_watches_looks_and_reports(tmp_path):
    db = tmp_path / "m.db"
    box = _Box(db)
    out = _run(M.run_step({"tool": "__mod_watch__", "args": {"action": "watch", "root": ""}}, {}, run_id="1", ports=box))
    assert out["ok"] is False and "Which server?" in out["summary"]
    out = _run(M.run_step({"tool": "__mod_watch__", "args": {"action": "watch", "root": ROOT}}, {}, run_id="1", ports=box))
    assert out["ok"] and out["summary"].startswith("Watching M:\\A_ArmaReforger_Server (M:\\A_ArmaReforger_Server). First look: M:\\A_ArmaReforger_Server: 3 mod(s) live")
    import time as _time   # an update an hour ago: inside the 7-day window whatever day the suite runs (a fixed date aged out on 2026-10-05)
    box.versions["Motorboat_610C8532D3756F2D"] = ("Motorboat", "0.0.13", _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime(_time.time() - 3600)))
    rep = _run(M.run_step({"tool": "__mod_watch__", "args": {"action": "changes"}}, {}, run_id="1", ports=box))
    assert rep["ok"] and "Motorboat 0.0.12 → 0.0.13" in rep["summary"] and rep["public"]["updates"] == 1
    risk = _run(M.run_step({"tool": "__mod_watch__", "args": {"action": "risk"}}, {}, run_id="1", ports=box))
    assert "nothing to blame" in risk["summary"]
    un = _run(M.run_step({"tool": "__mod_watch__", "args": {"action": "unwatch", "root": ""}}, {}, run_id="1", ports=box))
    assert un["summary"] == "Stopped watching 1 server(s)." and M.list_servers(db) == []
    assert "No Arma servers are being watched" in _run(M.run_step({"tool": "__mod_watch__", "args": {"action": "changes"}}, {}, run_id="1", ports=box))["summary"]


def test_the_watch_is_a_registered_scheduler_action(tmp_path):
    assert "mod.watch" in sc.ACTION_PHRASES and sc.ACTION_PHRASES["mod.watch"][2] == "folder_scan"
    p = sc.parse_schedule_request("check my arma servers every hour")
    assert p == {"action": "add", "target": "mod.watch", "cadence": "hourly", "hour": 7, "minute": 0}
    assert sc.parse_schedule_request("check for arma mod updates every morning at 6")["target"] == "mod.watch"
    assert sc.compile_schedule("check my arma servers every hour", {"folder_scan", "file_fetch"})["inputs"]["target"] == "mod.watch"
    assert '"mod.watch": mod_watch.watch_scheduled' in MAIN and '"__mod_watch__": mod_watch.run_step' in MAIN
    assert "mod_watch.compile_mod_watch(_og, host_tools_set)" in MAIN and MAIN.count("\nimport mod_watch") == 1
    db_out = _run(M.watch_scheduled(_Box(tmp_path / "empty.db")))
    assert db_out["ok"] is True and "No Arma servers" in db_out["summary"]


def test_scheduled_watch_notifies_only_on_a_bad_boot(tmp_path):
    db = tmp_path / "m.db"
    box = _Box(db)
    M.add_server(db, ROOT)
    out = _run(M.watch_scheduled(box))
    assert out["ok"] and out["notify"] == ""
    box.logs["logs_2026-09-27_22-00-00"] = (BIND, "2026-09-28T05:00:00Z")
    out = _run(M.watch_scheduled(box))
    assert out["notify"].startswith("M:\\A_ArmaReforger_Server: boot 2026-09-27_22-00-00 failed")


# ----------------------------------------------------------------------------- structural
def test_the_module_only_reads_and_only_through_two_tools():
    tree = ast.parse(SRC)
    tools = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "execute_tool":
            for kw in node.keywords:
                if kw.arg == "tool" and isinstance(kw.value, ast.Constant):
                    tools.add(kw.value.value)
    assert tools == {"folder_scan", "file_fetch", "notification_send"}
    for forbidden in ("run_script", "file_create", "file_update", "file_delete", "file_move", "remote_restart", "browser_", "http", "urllib", "socket", "subprocess"):
        assert forbidden not in SRC, forbidden
    for node in ast.walk(tree):
        assert not (isinstance(node, ast.Lambda) and node.args.args)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for sub in ast.walk(node):
                assert not (isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub is not node)
                assert not isinstance(sub, (ast.Import, ast.ImportFrom))
    assert "openfist_main" not in SRC and "asyncio.Event()" not in SRC


# ----------------------------------------------------------------------------- the roots reach the agent (11bu.1's lesson, both launchers)
def test_both_launchers_carry_the_same_host_keys_including_the_readable_roots():
    import re as _re
    ps1 = (REPO / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8")
    sh = (REPO / "scripts" / "start-host-control.sh").read_text(encoding="utf-8")
    ps_block = ps1[ps1.index("$hostKeys = @("):]
    ps_block = ps_block[:ps_block.index(")")]
    ps_keys = set(_re.findall(r'"(OPENFIST_[A-Z0-9_]+)"', ps_block))
    sh_block = sh[sh.index('HOST_KEYS="'):]
    sh_block = sh_block[len('HOST_KEYS="'):sh_block.index('"', len('HOST_KEYS="'))]
    sh_keys = set(_re.findall(r"OPENFIST_[A-Z0-9_]+", sh_block))
    assert ps_keys == sh_keys, (ps_keys ^ sh_keys)
    assert "OPENFIST_HOST_READABLE_ROOTS" in ps_keys
    agent = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
    assert 'os.getenv("OPENFIST_HOST_READABLE_ROOTS"' in agent
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    assert "OPENFIST_HOST_READABLE_ROOTS=" in example and "Nothing is ever written there" in example
