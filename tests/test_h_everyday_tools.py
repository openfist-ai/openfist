"""11fc -- wishlist H1, H2, H3, H5, H6: the PC's administration, packages, containers, media and office files as tools.

Alex, 2026-11-29: "anything the user can do, openfist does it or asks for permission ... I want openfist to operate
as a person." Pinned here, host side: values reach PowerShell through the environment and every other program
through an argv list (a hostile name is a name), the schedule words, the package and container argv, ffmpeg's argv
and a real run where ffmpeg exists, Word/Excel/PowerPoint files written and read back (and read when another program
made them), the registry and the trust profiles; service side: the planner sees them, the door asks about a stop or
a removal always and about a start or an install only when the owner's words did not name it, and his everyday
words compile to one call with a plain answer.
"""
import asyncio
import io
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))
import everyday as E  # noqa: E402
import file_tools as FT  # noqa: E402
import media_tools as M  # noqa: E402
import office_files as O  # noqa: E402
import office_live  # noqa: E402,F401
import office_edit  # noqa: E402,F401
import pc_admin as A  # noqa: E402
import pc_devices  # noqa: E402,F401
import reach_tools  # noqa: E402,F401 -- 11fj: ssh_run, wake_on_lan, job_connections register here
import secret_vault  # noqa: E402,F401 -- 11fj: vault_list registers here
import screen_reader  # noqa: E402,F401 -- 11fj.18: screen_text
import watch_run  # noqa: E402,F401 -- 11fj.19: contact_sheet
import tool_forge  # noqa: E402,F401 -- 11fj.20: the forge tools
import content_search  # noqa: E402,F401 -- 11fk.2: file_contains, file_open
import permissions as P  # noqa: E402
import tool_specs  # noqa: E402

HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


@pytest.fixture
def plane(tmp_path):
    saved = FT.CTX
    FT.bind(FT.Context(resolve_read=lambda p: Path(p), resolve_write=lambda p: Path(p), start_job=lambda spec: {}))
    yield tmp_path
    FT.CTX = saved


# ============================================================================================ the registry and the gates
def test_every_tool_is_typed_registered_and_in_the_profiles():
    for name in E.EVERYDAY_HOST_TOOLS:
        assert tool_specs.has(name), name
        assert f'"{name}"' in HOST, name
    assert {"installed_apps", "drivers", "disk_health", "pc_devices", "office_read", "office_open", "job_connections", "vault_list", "screen_text", "contact_sheet", "forge_list", "file_contains"} == \
        {n for n in E.EVERYDAY_HOST_TOOLS if tool_specs.REGISTRY[n].read_only}      # 11fj: W6's two readers ride along
    assert 'TRUST_PROFILE_TOOLSETS["desktop_assist"] |= EVERYDAY_READ_TOOLS | EVERYDAY_ACT_TOOLS' in HOST
    assert HOST.index("EVERYDAY_ACT_TOOLS = ") < HOST.index('TRUST_PROFILE_TOOLSETS["admin_destructive"] = ')
    blocked = HOST.split("UNAUTHENTICATED_BLOCKED_TOOLS = ", 1)[1].split("}", 1)[0]
    for name in ("win_service", "scheduled_task", "firewall_rule", "package", "container"):
        assert f'"{name}"' in blocked, f"{name} changes the machine: never without the agent's key"
    assert "| EVERYDAY_HOST_TOOLS" in RUNNER and all(f'"{n}"' in RUNNER for n in E.EVERYDAY_HOST_TOOLS)
    assert "ALWAYS_AVAILABLE_HOST_TOOLS + everyday.EVERYDAY_HOST_TOOLS" in MAIN and "everyday.EVERYDAY_TOOL_GUIDE" in MAIN


def test_a_typo_in_the_arguments_is_refused_not_guessed():
    with pytest.raises(tool_specs.ToolArgsError):
        tool_specs.validate("win_service", {"action": "stop", "nmae": "Spooler"})
    with pytest.raises(tool_specs.ToolArgsError):
        tool_specs.validate("package", {"action": "install", "name": "vlc; rm -rf /"})
    with pytest.raises(tool_specs.ToolArgsError):
        tool_specs.validate("firewall_rule", {"action": "add", "name": "x", "port": "80; netsh"})


# ============================================================================================ H1
def test_values_reach_powershell_through_the_environment(monkeypatch):
    seen = {}

    def fake_run(argv, timeout=120.0, env_extra=None, cwd=None):
        seen["argv"], seen["env"] = argv, env_extra
        return 0, '{"Name":"Spooler","DisplayName":"Print Spooler","State":"Stopped","StartMode":"Manual"}', ""
    monkeypatch.setattr(A, "_run", fake_run)
    monkeypatch.setattr(A, "_windows", lambda: True)
    hostile = 'Spooler"; Remove-Item C:\\ -Recurse; "'
    out = A.win_service(A.WinServiceArgs(action="stop", name=hostile))
    script = seen["argv"][-1]
    assert hostile not in script and "$env:OF_NAME" in script and seen["env"]["OF_NAME"] == hostile
    assert "Stop-Service -Name $s.Name -Force" in script and out["service"]["State"] == "Stopped"


@pytest.mark.parametrize("words,env", [
    ("daily 07:30", {"OF_TRIG": "daily", "OF_AT": "07:30"}),
    ("every day at 7:05", {"OF_TRIG": "daily", "OF_AT": "7:05"}),
    ("weekly mon,thu 18:00", {"OF_TRIG": "weekly", "OF_DAYS": "Monday,Thursday", "OF_AT": "18:00"}),
    ("once 2026-12-01 09:00", {"OF_TRIG": "once", "OF_AT": "2026-12-01 09:00"}),
    ("every 30 minutes", {"OF_TRIG": "repeat", "OF_EVERY": "30"}),
    ("at logon", {"OF_TRIG": "logon"}),
    ("at startup", {"OF_TRIG": "startup"}),
])
def test_the_schedule_words(words, env):
    assert A.parse_schedule(words) == env


def test_a_schedule_it_cannot_read_is_a_clear_refusal():
    with pytest.raises(ValueError, match="schedule must be like"):
        A.parse_schedule("sometimes")
    with pytest.raises(tool_specs.ToolArgsError):
        tool_specs.validate("scheduled_task", {"action": "create", "name": "x", "command": "a.exe", "schedule": "whenever"})


# ============================================================================================ H2
def test_package_argv_is_an_argv_never_a_shell_line():
    assert A.package_argv("winget", "install", "VideoLAN.VLC") == ["winget", "install", "--id", "VideoLAN.VLC", "-e", "--silent",
                                                                   "--accept-package-agreements", "--accept-source-agreements"]
    assert A.package_argv("winget", "install", "vlc")[:3] == ["winget", "install", "vlc"], "a name is resolved by winget, not taken as an exact id"
    assert A.package_argv("winget", "upgrade_all")[:3] == ["winget", "upgrade", "--all"]
    assert A.package_argv("choco", "uninstall", "7zip") == ["choco", "uninstall", "7zip", "-y"]
    assert A.package_argv("pip", "install", "requests", "2.32.3")[-1] == "requests==2.32.3"
    assert A.package_argv("npm", "install", "typescript")[-2:] == ["-g", "typescript"]
    assert A.package_argv("dotnet", "install", "dotnet-ef")[:4] == ["dotnet", "tool", "install", "-g"]
    assert A.package_argv("brew", "outdated") == ["brew", "outdated"]
    for manager in A.MANAGERS:
        for action in ("search", "list", "show", "install", "uninstall", "upgrade", "upgrade_all", "outdated"):
            assert isinstance(A.package_argv(manager, action, "x"), list)


# ============================================================================================ H3
def test_container_argv():
    C = A.ContainerArgs
    assert A.container_argv(C(action="ps", all=False)) == ["docker", "ps", "--format", "{{json .}}"]
    assert A.container_argv(C(action="logs", name="openfist", tail=50)) == ["docker", "logs", "--tail", "50", "--timestamps", "openfist"]
    assert A.container_argv(C(action="run", name="web", image="nginx:1.27", args=["-p", "8081:80"])) == ["docker", "run", "-d", "--name", "web", "-p", "8081:80", "nginx:1.27"]
    assert A.container_argv(C(action="compose_up", project_dir="D:/proj", name="db")) == ["docker", "compose", "up", "-d", "db"]
    with pytest.raises(ValueError):
        C(action="logs")
    with pytest.raises(ValueError):
        C(action="run", image="x", args=["-p\n1:1"])
    assert A._json_lines('{"Names":"a"}\n{"Names":"b"}\nnoise') == [{"Names": "a"}, {"Names": "b"}]
    assert A._json_lines('[{"Name":"svc"}]') == [{"Name": "svc"}]


# ============================================================================================ H5
def test_media_argv_for_each_preset(tmp_path):
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    cut = M.media_argv(M.MediaArgs(preset="cut", input=str(src), start="0:10", end="0:15"), src, out)
    assert cut[:5] == ["ffmpeg", "-hide_banner", "-loglevel", "error", "-n"] and ["-ss", "0:10", "-i", str(src), "-t", "5.000"] == cut[5:11]
    assert "libx264" in cut, "re-encoded: the cut lands where he said, not at a keyframe"
    assert M.seconds("1:05") == 65 and M.seconds("01:02:03.5") == 3723.5 and M.seconds("65.5") == 65.5
    with pytest.raises(Exception, match="not after the start"):
        M.media_argv(M.MediaArgs(preset="cut", input=str(src), start="0:20", end="0:15"), src, out)
    gif = M.media_argv(M.MediaArgs(preset="gif", input=str(src)), src, tmp_path / "x.gif")
    assert "-filter_complex" in gif and gif[gif.index("-t") + 1] == "10", "a GIF with no span is ten seconds, not the whole film"
    assert M.media_argv(M.MediaArgs(preset="extract_audio", input=str(src), audio_format="flac"), src, tmp_path / "a.flac")[-4:] == ["-vn", "-c:a", "flac", str(tmp_path / "a.flac")]
    assert "-y" in M.media_argv(M.MediaArgs(preset="mute", input=str(src), overwrite=True), src, out)
    speed = M.media_argv(M.MediaArgs(preset="speed", input=str(src), factor=3.0), src, out)
    assert "atempo=2.0,atempo=1.5000" in speed[speed.index("-filter_complex") + 1]
    assert M.default_output(src, "gif") == tmp_path / "in_gif.gif" and M.default_output(src, "extract_audio", "wav") == tmp_path / "in_extract_audio.wav"
    with pytest.raises(ValueError):
        M.MediaArgs(preset="cut", input=str(src))
    with pytest.raises(ValueError):
        M.MediaArgs(preset="cut", input=str(src), start="ten seconds")


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg is not installed here")
def test_media_really_cuts_shrinks_gifs_and_probes(plane):
    src = plane / "clip.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=4",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=4", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(src)], check=True, timeout=120)
    info = M.media(M.MediaArgs(preset="info", input=str(src)))
    assert 3.5 < info["duration_seconds"] < 4.5 and {"video", "audio"} <= {s["codec_type"] for s in info["streams"]}
    cut = M.media(M.MediaArgs(preset="cut", input=str(src), start="1", end="2.5"))
    assert Path(cut["output"]).is_file() and 1.3 < cut["duration_seconds"] < 1.8, cut
    gif = M.media(M.MediaArgs(preset="gif", input=str(src), width=120, fps=5, duration="1"))
    assert Path(gif["output"]).read_bytes()[:3] == b"GIF"
    audio = M.media(M.MediaArgs(preset="extract_audio", input=str(src), audio_format="wav"))
    assert Path(audio["output"]).read_bytes()[:4] == b"RIFF"
    with pytest.raises(Exception, match="already exists"):
        M.media(M.MediaArgs(preset="extract_audio", input=str(src), audio_format="wav"))


# ============================================================================================ H6
def test_word_excel_and_powerpoint_round_trip(plane):
    d = O.office_write(O.OfficeWriteArgs(path=str(plane / "plan.docx"), title="Move plan", paragraphs=["# Week 1", "Pack the **kitchen** & <garage>", "- boxes", "- tape"]))
    x = O.office_write(O.OfficeWriteArgs(path=str(plane / "budget.xlsx"), sheets=[{"name": "Nov", "rows": [["Item", "Cost"], ["Rent", 1500], ["Zip", "02134"]]}]))
    s = O.office_write(O.OfficeWriteArgs(path=str(plane / "talk.pptx"), slides=[{"title": "Hello", "bullets": ["one", "two & three"]}, {"title": "Bye"}]))
    assert O.office_read(O.OfficeReadArgs(path=d["path"]))["text"] == "Move plan\n# Week 1\nPack the kitchen & <garage>\n- boxes\n- tape"
    assert O.office_read(O.OfficeReadArgs(path=x["path"]))["text"] == "## Nov\nItem\tCost\nRent\t1500\nZip\t02134"
    assert O.office_read(O.OfficeReadArgs(path=s["path"]))["text"] == "## Slide 1\nHello\none\ntwo & three\n## Slide 2\nBye"
    with zipfile.ZipFile(x["path"]) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
    assert '<c r="B2"><v>1500</v></c>' in sheet and 't="inlineStr"' in sheet and "02134" in sheet, "numbers stay numbers; a zip code stays text"
    with pytest.raises(Exception, match="already exists"):
        O.office_write(O.OfficeWriteArgs(path=d["path"], paragraphs=["x"]))
    assert O.office_write(O.OfficeWriteArgs(path=d["path"], paragraphs=["replaced"], overwrite=True))["read_back"] == "replaced"
    with pytest.raises(ValueError):
        O.OfficeWriteArgs(path=str(plane / "a.docx"), sheets=[{"rows": []}])


def test_files_other_programs_made_are_read(plane):
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_heading("Lib heading", 1)
    doc.add_paragraph("lib para")
    t = doc.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "c1", "c2"
    doc.save(plane / "lib.docx")
    assert O.office_read(O.OfficeReadArgs(path=str(plane / "lib.docx")))["text"] == "# Lib heading\nlib para\nc1\tc2"


def test_files_open_in_the_libraries_people_use(plane):
    openpyxl = pytest.importorskip("openpyxl")
    pptx = pytest.importorskip("pptx")
    O.office_write(O.OfficeWriteArgs(path=str(plane / "b.xlsx"), sheets=[{"name": "S", "rows": [["a", 2.5]]}]))
    O.office_write(O.OfficeWriteArgs(path=str(plane / "c.pptx"), slides=[{"title": "T", "bullets": ["x"]}]))
    assert [[c.value for c in r] for r in openpyxl.load_workbook(plane / "b.xlsx")["S"].iter_rows()] == [["a", 2.5]]
    assert [[sh.text_frame.text for sh in sl.shapes if sh.has_text_frame] for sl in pptx.Presentation(plane / "c.pptx").slides] == [["T", "x"]]


def test_not_an_office_file_is_said_plainly(plane):
    (plane / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0")
    (plane / "fake.docx").write_text("not a zip")
    with pytest.raises(Exception, match="needs converting"):
        O.office_read(O.OfficeReadArgs(path=str(plane / "old.doc")))
    with pytest.raises(Exception, match="not a valid .docx"):
        O.office_read(O.OfficeReadArgs(path=str(plane / "fake.docx")))


# ============================================================================================ the door (service side)
@pytest.mark.parametrize("tool,args,words,asks", [
    ("win_service", {"action": "stop", "name": "Spooler"}, "stop the print spooler service", True),        # a stop always asks
    ("win_service", {"action": "start", "name": "Spooler"}, "start the spooler service", False),          # he named it
    ("win_service", {"action": "start", "name": "WSearch"}, "my search is slow", True),                   # the model chose it
    ("win_service", {"action": "status", "name": "Spooler"}, "", False),
    ("package", {"action": "install", "name": "vlc"}, "install vlc", False),
    ("package", {"action": "install", "name": "VideoLAN.VLC"}, "install vlc", True),                       # not his words
    ("package", {"action": "uninstall", "name": "zoom"}, "uninstall zoom", True),
    ("package", {"action": "upgrade_all"}, "update all my apps", False),
    ("package", {"action": "upgrade_all"}, "is my PC up to date", True),
    ("package", {"action": "search", "name": "vlc"}, "", False),
    ("container", {"action": "rm", "name": "web"}, "remove the web container", True),
    ("container", {"action": "restart", "name": "openfist"}, "restart the openfist container", False),
    ("firewall_rule", {"action": "add", "name": "OpenFist: port 25565 TCP", "port": "25565"}, "open port 25565", False),
    ("firewall_rule", {"action": "add", "name": "x", "port": "3389"}, "make remote work", True),
    ("scheduled_task", {"action": "delete", "name": "Backup"}, "delete the backup task", True),
    ("media", {"preset": "gif", "input": "a.mp4"}, "", False),
    ("office_write", {"path": "a.docx", "paragraphs": []}, "", False),
])
def test_what_the_door_asks_about(tool, args, words, asks):
    act = P.classify(tool, args, words)
    assert bool(act) is asks, (tool, args, words, act)
    if act:
        assert act["category"] == "admin" and act["what"]


# ============================================================================================ his words
@pytest.mark.parametrize("goal,tool,args", [
    ("is the print spooler running?", "win_service", {"action": "status", "name": "Spooler"}),
    ("restart the spooler service", "win_service", {"action": "restart", "name": "Spooler"}),
    ("stop the windows update service", "win_service", {"action": "stop", "name": "wuauserv"}),
    ("set the bluetooth service to manual", "win_service", {"action": "set_startup", "name": "bthserv", "startup": "manual"}),
    ("what services are running", "win_service", {"action": "list", "running_only": True}),
    ("list my scheduled tasks", "scheduled_task", {"action": "list"}),
    ("disable the task GoogleUpdateTaskMachineCore", "scheduled_task", {"action": "disable", "name": "GoogleUpdateTaskMachineCore"}),
    ("open port 25565", "firewall_rule", {"action": "add", "name": "OpenFist: port 25565 TCP", "port": "25565", "protocol": "TCP", "allow": True}),
    ("open port 27015-27030 udp", "firewall_rule", {"action": "add", "port": "27015-27030", "protocol": "UDP"}),
    ("close port 25565", "firewall_rule", {"action": "remove", "name": "OpenFist: port 25565 TCP"}),
    ("is vlc installed", "installed_apps", {"query": "vlc"}),
    ("what programs are installed", "installed_apps", {"query": ""}),
    ("any driver problems?", "drivers", {"problems_only": True}),
    ("how are my disks", "disk_health", {}),
    ("check my ssd health", "disk_health", {}),
    ("install vlc", "package", {"manager": "auto", "action": "install", "name": "vlc"}),
    ("install requests with pip", "package", {"manager": "pip", "action": "install", "name": "requests"}),
    ("uninstall zoom", "package", {"action": "uninstall", "name": "zoom"}),
    ("update all my apps", "package", {"action": "upgrade_all"}),
    ("what apps need updates", "package", {"action": "outdated"}),
    ("what containers are running", "container", {"action": "ps", "all": False}),
    ("list my docker containers", "container", {"action": "ps", "all": False}),          # 11fj.1, run 513
    ("show all my containers", "container", {"action": "ps", "all": True}),
    ("what display drivers do I have", "drivers", {"problems_only": False, "query": "display"}),   # 11fj.1, run 515
    ("list my network drivers", "drivers", {"problems_only": False, "query": "net"}),
    ("what drivers are installed", "drivers", {"problems_only": False, "query": ""}),
    ("show the logs of the openfist container", "container", {"action": "logs", "name": "openfist"}),
    ("restart the openfist-runner container", "container", {"action": "restart", "name": "openfist-runner"}),
    ("make a gif from D:\\clips\\goal.mp4 from 0:10 to 0:15", "media", {"preset": "gif", "input": "D:\\clips\\goal.mp4", "start": "0:10", "end": "0:15"}),
    ("cut D:\\clips\\goal.mp4 from 1:00 to 1:30", "media", {"preset": "cut", "start": "1:00", "end": "1:30"}),
    ("extract the audio from D:\\video\\talk.mkv as flac", "media", {"preset": "extract_audio", "audio_format": "flac"}),
    ("shrink D:\\video\\big.mov", "media", {"preset": "shrink"}),
    ("how long is D:\\video\\big.mov", "media", {"preset": "info"}),
    ("read D:\\notes\\plan.docx", "office_read", {"path": "D:\\notes\\plan.docx"}),
    ("what's in C:\\Users\\alex\\Documents\\budget.xlsx", "office_read", {"path": "C:\\Users\\alex\\Documents\\budget.xlsx"}),
])
def test_his_everyday_words(goal, tool, args):
    got = E.parse_request(goal)
    assert got and got["tool"] == tool and {k: got["args"].get(k) for k in args} == args, (goal, got)


@pytest.mark.parametrize("goal", ["install it", "update me on the news", "what's the cheapest MacBook", "restart den-pc", "is it raining",
                                  "delete the old zip", "how are my servers", "open notepad", "read my email", "tidy my downloads",
                                  "install the update for windows", "what is a service mesh"])
def test_ordinary_requests_are_left_alone(goal):
    assert E.parse_request(goal) is None


def test_a_word_compiles_to_one_terminal_call_and_a_plain_answer():
    wf = E.compile_everyday("is the print spooler running", {"win_service"})
    assert wf["terminal"] and wf["steps"][0]["tool"] == "__everyday__"
    assert E.compile_everyday("is the print spooler running", {"file_read"}) is None, "not without the tool"

    class Ports:
        async def execute_tool(self, tool, args, timeout_seconds=60):
            assert tool == "win_service" and args["action"] == "status"
            return {"ok": True, "tool": tool, "result": {"ok": True, "result": {"ok": True, "service": {"Name": "Spooler", "DisplayName": "Print Spooler", "State": "Running"}}}}
    out = asyncio.run(E.run_step(wf["steps"][0], wf, run_id="1", ports=Ports()))
    assert out["ok"] and out["summary"] == "Print Spooler (Spooler) is **Running**."

    class Refused(Ports):
        async def execute_tool(self, tool, args, timeout_seconds=60):
            return {"ok": False, "error": "declined", "result": {"ok": False, "detail": "not done: you did not allow it"}}
    out = asyncio.run(E.run_step(wf["steps"][0], wf, run_id="1", ports=Refused()))
    assert not out["ok"] and out["summary"] == "That didn't work: not done: you did not allow it"


def test_the_service_wires_the_words_and_the_step():
    assert "or everyday.compile_everyday(_og, host_tools_set)\n" in MAIN
    assert '"__everyday__": everyday.run_step' in MAIN



def test_scheduled_tasks_shows_openfists_schedules_and_windows_task_scheduler(tmp_path):
    """11fj.1 (run 514): "show my scheduled tasks" answered only OpenFist's (empty) schedules."""
    import asyncio  # noqa: PLC0415
    import scheduler  # noqa: PLC0415

    class Ports:
        db_path = str(tmp_path / "m.db")
        calls = []

        async def execute_tool(self, tool, args, timeout_seconds=60):
            self.calls.append(tool)
            return {"ok": True, "result": {"ok": True, "count": 1, "tasks": [{"TaskName": "Backup", "TaskPath": "\\", "State": "Ready"}]}}
    ports = Ports()
    out = asyncio.run(scheduler.run_step({"args": {"action": "list", "windows": True}}, {}, run_id="1", ports=ports))
    assert ports.calls == ["scheduled_task"] and out["summary"].startswith("OpenFist's own schedules: ")
    assert "Windows' Task Scheduler: 1 scheduled tasks:" in out["summary"] and "Backup" in out["summary"]


# ---------------------------------------------------- 11fj.1: a question about this PC is answered by looking at the PC
@pytest.mark.parametrize("goal", ["list my docker containers", "what display drivers do I have", "what graphics card do I have",
                                  "what's my IP address", "how much RAM do I have", "what version of windows am I running",
                                  "is my firewall on", "which programs start when I log in", "what's using my CPU right now",
                                  "which ports are listening", "how much disk space is free", "am I connected"])
def test_questions_about_this_pc_are_never_claimed_by_the_notes_or_the_web(goal):
    """Runs 513 and 515 (2026-11-30): the documents lane claimed them and the knowledge fallback answered with manuals."""
    import document_knowledge  # noqa: PLC0415
    import fresh_facts  # noqa: PLC0415
    import own_machine  # noqa: PLC0415
    assert own_machine.asks_about_this_pc(goal)
    assert not document_knowledge.goal_is_document_question(goal)
    assert not fresh_facts.needs_today(goal)


@pytest.mark.parametrize("goal", ["how do I list docker containers", "what is a device driver", "what did I write about my ram upgrade in my notes",
                                  "what's the cheapest MacBook Pro M4 max 64gb 1tb ssd", "who won the seahawks game", "explain what a container is",
                                  "summarize my resume", "how much does a 4090 cost", "what do my notes say about the move"])
def test_the_method_the_notes_and_the_world_are_left_where_they_were(goal):
    import own_machine  # noqa: PLC0415
    assert not own_machine.asks_about_this_pc(goal)


def test_the_knowledge_lane_steps_aside_too():
    import openfist_main as m  # noqa: PLC0415
    assert not m.is_llm_answerable_knowledge_question("what graphics card do I have")
    assert not m.goal_is_document_question("list my docker containers")


def test_the_drivers_list_and_the_task_states_read_like_a_person_would_say_them():
    """11fj.1 (runs 517, 518): "what display drivers do I have" said only "no device is reporting a problem"; the
    Task Scheduler's states came back as numbers, with Microsoft's own 280 tasks in the list."""
    reply = {"ok": True, "result": {"ok": True, "problems": [], "count": 1,
                                     "drivers": [{"DeviceName": "NVIDIA GeForce RTX 3090", "DeviceClass": "DISPLAY", "DriverVersion": "32.0.15.9144",
                                                  "DriverDate": "2026-10-01", "Manufacturer": "NVIDIA"}]}}
    ok, text = E.render({"tool": "drivers", "args": {"problems_only": False, "query": "display"}}, reply)
    assert ok and text.startswith("1 display driver(s):") and "NVIDIA GeForce RTX 3090" in text and "32.0.15.9144" in text
    tasks = {"ok": True, "result": {"ok": True, "tasks": [{"TaskName": "FanControl", "TaskPath": "\\", "State": 4},
                                                          {"TaskName": "Backup", "TaskPath": "\\", "State": 3},
                                                          {"TaskName": "Scheduled Start", "TaskPath": "\\Microsoft\\Windows\\WindowsUpdate\\", "State": 3}]}}
    ok, text = E.render({"tool": "scheduled_task", "args": {"action": "list"}}, tasks)
    assert text.startswith("2 scheduled tasks (and 1 of Windows' own, under \\Microsoft\\):") and "| FanControl | \\ | Running |" in text
    assert "Scheduled Start" not in text
