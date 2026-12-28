"""10bm NL1 (REQUIREMENTS 11gk): while the host agent answers, OpenFist never says it cannot reach the owner's PC."""
import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in ("openfist-service", "host-control-agent"):
    sys.path.insert(0, str(ROOT / p))

import everyday  # noqa: E402
import fast_path_stage as F  # noqa: E402
import own_machine as M  # noqa: E402
import pc_devices as D  # noqa: E402

RUN_3188 = ("I cannot list the devices on your computer because I do not have direct access to your local hardware or operating system. "
            "To see this information yourself, you can use the following methods")
RUN_3191 = "As an AI language model, I do not have direct access to your computer's hardware or operating system to see a real-time list"
BENCH_1223 = "I cannot provide the total amount for the North region because I do not have access to your local file system or the specific contents"


def preflight(reachable=True):
    return {"action": "capability_preflight", "result": {"capability_status": {"host_control_enabled": True, "host_control_reachable": reachable}}}


@pytest.mark.parametrize("text", [RUN_3188, RUN_3191, BENCH_1223, "I\u2019m unable to see your screen.", "I can't directly control your computer.",
                                  "Sorry, I don't have access to your files.", "I am not able to check this PC."])
def test_a_false_limit_is_known_only_while_the_host_answers(text):
    assert M.false_limit(text, "list the devices", [preflight()])
    assert not M.false_limit(text, "list the devices", [preflight(False)]), "with the host agent down it is the truth"
    assert not M.false_limit(text, "list the devices", [])


@pytest.mark.parametrize("goal,text", [
    ("what does it say", "The lease ends on 30 June 2028."), ("find it", "I cannot find a file called budget.xlsx in Documents."),
    ("how are you", "I'm doing well! What can I do for you on this computer?"), ("who won", "I do not have the final score yet."),
    ("write a reply saying I can't see your screen", "I cannot see your screen, so please send a picture."),
    ("why", "You do not have access to that system folder without administrator rights.")])
def test_honest_answers_and_his_own_text_stand(goal, text):
    assert not M.false_limit(text, goal, [preflight()])


def test_a_tool_that_really_failed_may_be_reported_but_no_access_never():
    tried = [preflight(), {"action": "run_tool", "tool": "file_open", "tool_result": {"ok": True, "result": {"ok": False, "error": "locked"}}}]
    assert not M.false_limit("I cannot open your files: Word has them locked.", "open them", tried)
    assert M.false_limit(RUN_3191, "open them", tried)


def _stage(workflow, answer, trace):
    async def yes(*_a):
        return True

    async def run(_wf):
        return {"ok": True, "steps": [], "context": {}, "trace": []}

    async def verify(_d):
        return {"accepted": True}
    ports = F.StagePorts(execute=run, wait_for_confirmation=yes, wait_for_sign_in=yes, summarize=lambda _r: answer, verify=verify)
    return asyncio.run(F.run_stage(workflow, ports, trace, task_class="general"))


def test_run_3188_goes_on_to_the_planner_instead_of_being_sent():
    wf = {"workflow": "llm.knowledge_synthesis", "evidence": "captured", "inputs": {"question": "List out the devices on this computer", "documents": True},
          "steps": [{"tool": "__llm_generate__", "args": {}}]}
    trace = [preflight()]
    out = _stage(wf, RUN_3188, trace)
    assert out.kind == "failed" and "pc_devices" in out.failure_note and any(t["action"] == "false_limit" for t in trace)
    assert _stage(wf, RUN_3188, [preflight(False)]).kind == "completed"
    assert _stage(wf, "Recursion is a function that calls itself.", [preflight()]).kind == "completed"


def test_a_file_that_says_it_is_shown_as_it_is():
    wf = {"workflow": "filesystem.read_file", "evidence": "captured", "steps": [{"tool": "file_read", "args": {}}]}
    assert _stage(wf, RUN_3188, [preflight()]).kind == "completed"


def test_the_last_word_never_sends_it_and_takes_back_the_verdict():
    verdict = {"accepted": True}
    said = M.last_word(RUN_3191, "x", [preflight(), {"action": "run_tool", "tool": "run_script", "tool_result": {"ok": True}}], verdict)
    assert "run_script" in said and "do not have" not in said and verdict["accepted"] is False
    assert not M.false_limit(said, "x", [preflight()])
    assert M.last_word("The GPU is an RTX.", "x", [preflight()], verdict) == "The GPU is an RTX."


def test_the_verifier_rejects_it():
    import openfist_main as m  # noqa: PLC0415
    out = asyncio.run(m.verify_agent_completion(goal="list the devices", completion_criteria="", final_response=RUN_3188, trace=[preflight()], verifier_model="x"))
    assert out["accepted"] is False and out["source"] == "false_limit"


def test_every_return_of_run_agent_passes_the_last_door():
    """The bypass check: a new early return that builds its own envelope would skip `last_word`."""
    import ast  # noqa: PLC0415
    tree = ast.parse((ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8"))
    funcs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
    run = next(f for f in ast.walk(tree) if isinstance(f, funcs[:2]) and any(isinstance(c, ast.FunctionDef) and c.name == "build_response" for c in f.body))
    door = next(c for c in run.body if isinstance(c, ast.FunctionDef) and c.name == "build_response")
    assert "own_machine.last_word(" in ast.unparse(door.body[1]), "the first thing build_response does"
    returns, todo = [], list(run.body)
    while todo:
        node = todo.pop()
        if isinstance(node, funcs):
            continue
        returns += [node] if isinstance(node, ast.Return) else []
        todo += list(ast.iter_child_nodes(node))
    after = [r for r in returns if r.lineno > door.lineno]
    assert len(after) >= 20
    assert [r.lineno for r in after if ast.unparse(r) != "return build_response()"] == []


@pytest.mark.parametrize("goal", ["List out the devices on this computer", "what is on this computer", "does this pc have bluetooth", "why is my computer slow",
                                  "My gpu do I have?", "what's running right now", "what devices are connected", "what hardware do I have", "which programs are installed"])
def test_a_question_about_this_pc_never_reaches_a_model_only_lane(goal):
    import openfist_main as m  # noqa: PLC0415
    assert M.asks_about_this_pc(goal)
    assert not m.goal_is_document_question(goal) and not m.is_llm_answerable_knowledge_question(goal)


@pytest.mark.parametrize("goal", ["what's the best antivirus for my computer", "what documents on this computer mention the lease", "how do I add a printer to my computer",
                                  "what is a device driver", "explain hardware interrupts"])
def test_advice_files_and_concepts_stay_where_they_were(goal):
    assert not M.asks_about_this_pc(goal)


@pytest.mark.parametrize("goal,kind", [
    ("List out the devices on this computer", "all"), ("list the devices", "all"), ("what hardware do I have?", "all"), ("What devices are connected to my PC?", "all"),
    ("show me all the hardware in this machine", "all"), ("what are my computer's specs", "all"), ("which monitors do I have", "monitor"),
    ("what bluetooth devices are connected", "bluetooth"), ("list my audio devices", "audio"), ("what webcam do I have", "camera"),
    ("what network cards are in this machine", "network"), ("which wifi adapter is in my laptop", "network"), ("who made the motherboard in this thing", "computer"),
    ("what motherboard do I have", "computer")])
def test_his_words_become_one_call(goal, kind):
    assert everyday.parse_request(goal) == {"tool": "pc_devices", "args": {"kind": kind}}


@pytest.mark.parametrize("goal", ["what devices are on my network", "list usb devices", "what is hardware", "which devices support miracast", "is my mouse connected",
                                  "what printers do I have", "what gpu do I have", "turn off my monitor", "list my smart home devices"])
def test_what_is_not_the_list_is_left_alone(goal):
    assert (everyday.parse_request(goal) or {}).get("tool") != "pc_devices"


RAW = {"maker": "Acme", "model": "Tower", "memory": 64 * 2 ** 30, "cpu": "Fast CPU",
       "disks": [{"name": "Disk One", "size": 1000202273280}], "net": [{"name": "Wired Card", "on": True}], "printers": ["Office Printer"],
       "pnp": [{"name": "Good GPU", "cls": "Display", "id": "PCI\\1", "err": 0}, {"name": "Wide Screen", "cls": "Monitor", "id": "DISPLAY\\1", "err": 0},
               {"name": "Wide Screen", "cls": "Monitor", "id": "DISPLAY\\2", "err": 0}, {"name": "USB Root Hub (USB 3.0)", "cls": "USB", "id": "USB\\ROOT", "err": 0},
               {"name": "Webcam X", "cls": "Camera", "id": "USB\\VID_1", "err": 0}, {"name": "Webcam X", "cls": "USB", "id": "USB\\VID_1&0", "err": 0},
               {"name": "Dongle", "cls": "USB", "id": "USB\\VID_2", "err": 0}, {"name": "Pad", "cls": "Bluetooth", "id": "BTHENUM\\DEV_1", "err": 0},
               {"name": "Generic Access Profile", "cls": "Bluetooth", "id": "BTHLE\\X", "err": 0}, {"name": "Wired Card", "cls": "Net", "id": "PCI\\2", "err": 22}]}


def test_windows_plumbing_is_counted_and_real_devices_are_named_once():
    groups, problems, plumbing = D.from_windows(RAW)
    assert groups["computer"] == ["Acme Tower", "Fast CPU", "64 GB memory"] and groups["graphics"] == ["Good GPU"]
    assert groups["monitor"] == ["Wide Screen (x2)"] and groups["disk"] == ["Disk One (1 TB)"] and groups["network"] == ["Wired Card (connected)"]
    assert groups["camera"] == ["Webcam X"] and groups["usb"] == ["Dongle"] and groups["bluetooth"] == ["Pad"]
    assert problems == ["Wired Card"] and plumbing == 3


def test_the_other_systems_are_read_too():
    mac = D.from_mac({"SPHardwareDataType": [{"machine_name": "Mac mini", "chip_type": "M4", "physical_memory": "16 GB"}],
                      "SPDisplaysDataType": [{"_name": "x", "sppci_model": "M4 GPU", "spdisplays_ndrvs": [{"_name": "Studio"}]}],
                      "SPUSBDataType": [{"_name": "USB31Bus", "_items": [{"_name": "Keyboard K"}]}]})
    assert mac["graphics"] == ["M4 GPU"] and mac["monitor"] == ["Studio"] and mac["usb"] == ["Keyboard K"] and mac["computer"][0] == "Mac mini"
    linux = D.from_linux("00:02.0 VGA compatible controller: Good GPU\n00:1f.6 Ethernet controller: Wired", "Bus 001 Device 002: ID 046d:c08b Mouse M\n",
                         '{"blockdevices":[{"name":"sda","model":"Disk One","size":"1T","type":"disk"}]}', "model name\t: Fast CPU\n", "MemTotal: 16777216 kB\n")
    assert linux["graphics"] == ["Good GPU"] and linux["usb"] == ["Mouse M"] and linux["disk"] == ["Disk One (1T)"] and linux["computer"] == ["Fast CPU", "16 GB memory"]


def test_the_answer_reads_like_a_person_wrote_it(monkeypatch):
    monkeypatch.setattr(D, "look", lambda: D.from_windows(RAW))
    ok, said = everyday.render({"tool": "pc_devices", "args": {"kind": "all"}}, {"ok": True, "result": D.pc_devices(D.PcDevicesArgs())})
    assert ok and "**Graphics**\n- Good GPU" in said and "{" not in said and "Wired Card" in said
    one = D.pc_devices(D.PcDevicesArgs(kind="monitor"))
    assert [g["kind"] for g in one["groups"]] == ["monitor"]


# ------------------------------------------------------------------------------ NL2: "is <program> running"
@pytest.mark.parametrize("goal,name", [
    ("is Blender running?", "blender"), ("is blender running right now", "blender"), ("is the Steam app running", "steam"),
    ("Is Marvel Rivals still running on this PC?", "marvel rivals"), ("is openfist running", "openfist")])
def test_a_program_is_not_asked_of_windows_services(goal, name):
    got = everyday.parse_request(goal)
    assert got and (got["tool"], got["name"], got["say"]) == ("process_list", name, "running")


@pytest.mark.parametrize("goal", ["is the backup running", "is my game running", "is it running", "are my servers running", "is the train running late",
                                  "is my computer running", "is everything running", "is the build still running", "is chrome and steam running"])
def test_a_name_that_is_no_program_is_left_to_the_planner(goal):
    assert everyday.parse_request(goal) is None


@pytest.mark.parametrize("goal", ["is the print spooler running", "is the foo service running", "is windows update still running", "is bluetooth running"])
def test_a_service_still_is(goal):
    assert everyday.parse_request(goal)["tool"] == "win_service"


class _Host:
    def __init__(self, programs=None, services=(), containers=()):
        self.programs, self.services, self.containers, self.asked = programs, services, containers, []

    async def execute_tool(self, tool, args, timeout_seconds=60):
        self.asked.append(tool)
        if tool == "process_list":
            if self.programs is None:
                raise RuntimeError("the agent timed out")
            return {"ok": True, "result": {"ok": True, "processes": [{"pid": i, "name": n, "title": t} for i, (n, t) in enumerate(self.programs, 4)]}}
        if tool == "win_service":
            if args["name"] not in self.services:
                raise RuntimeError(f"Cannot find any service with name {args['name']}")
            return {"ok": True, "result": {"ok": True, "service": {"Name": args["name"], "DisplayName": args["name"], "State": "Stopped"}}}
        assert tool == "container" and args == {"action": "ps", "all": False}, "it only looks"
        return {"ok": True, "result": {"ok": True, "items": [{"Names": n, "Image": f"x/{n}:1", "Status": "Up 2 hours"} for n in self.containers]}}


def _running(goal, host):
    wf = everyday.compile_everyday(goal, {"process_list", "win_service", "container"})
    out = asyncio.run(everyday.run_step(wf["steps"][0], wf, run_id="1", ports=host))
    return out["ok"], out["summary"]


@pytest.mark.parametrize("goal,programs,said", [
    ("is steam running", [("steam", ""), ("steamwebhelper", "Steam")], "Yes"),
    ("is word running", [("wordpad", "")], "No"),
    ("is word running", [("WINWORD", "a.docx - Word")], "Yes"),
    ("is vs code running", [("Code", "x.py - Visual Studio Code")], "Yes"),
    ("is blender running", [("chrome", "Blender tutorial - Google Chrome")], "No"),
    ("is marvel rivals running", [("Marvel-Win64-Shipping", "Marvel Rivals")], "Yes")])
def test_the_programs_are_read(goal, programs, said):
    ok, summary = _running(goal, _Host(programs))
    assert ok and summary.startswith(said), summary


def test_no_is_said_only_after_looking_in_all_three():
    host = _Host([("chrome", "")])
    ok, summary = _running("is blender running", host)
    assert ok and host.asked == ["process_list", "win_service", "container"]
    assert summary == "No, blender is not running (I looked through the running programs, Windows services and containers)."


def test_a_service_or_a_container_by_its_bare_name():
    assert "**Stopped**" in _running("is mysql80 running", _Host([("chrome", "")], services=("mysql80",)))[1]
    assert _running("is openfist running", _Host([("chrome", "")], containers=("openfist", "openfist-runner")))[1] == "Yes, openfist is running, as a container: openfist (Up 2 hours)."


@pytest.mark.parametrize("name,service,display,same", [
    ("chrome", "chromoting", "Chrome Remote Desktop Service", False), ("steam", "Steam Client Service", "Steam Client Service", False),
    ("mysql", "MySQL80", "MySQL80", True), ("docker", "com.docker.service", "Docker Desktop Service", False),
    ("ssh-agent", "ssh-agent", "OpenSSH Authentication Agent", True), ("the print spooler", "Spooler", "Print Spooler", True),
    ("windows search", "WSearch", "Windows Search", True), ("postgresql", "postgresql-x64-16", "postgresql-x64-16 - PostgreSQL Server 16", True)])
def test_a_service_answers_only_for_its_whole_name(name, service, display, same):
    # 10bm, found 12-27: "is chrome running" with Chrome closed was answered with the service "Chrome Remote Desktop"
    class Near(_Host):
        async def execute_tool(self, tool, args, timeout_seconds=60):
            if tool != "win_service":
                return await super().execute_tool(tool, args, timeout_seconds)
            return {"ok": True, "result": {"ok": True, "service": {"Name": service, "DisplayName": display, "State": "Running"}}}
    ok, said = asyncio.run(_ask_running(name, Near([("explorer", "")])))
    assert ok and said.startswith("No, ") != same, said
    assert same or "Windows services" in said


async def _ask_running(name, host):
    async def ask(tool, args):
        return await host.execute_tool(tool=tool, args=args)
    return await everyday._whether_running(name, ask)


def test_a_list_it_could_not_read_is_never_a_no():
    ok, summary = _running("is blender running", _Host(None))
    assert not ok and "could not read" in summary and "timed out" in summary
