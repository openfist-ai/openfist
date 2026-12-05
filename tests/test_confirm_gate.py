"""11cu -- one "are you sure?" for an admin or destructive act, then go.

Alex (2026-10-01): "I don't want to limit openfist AI and I need to allow the human operator to get openfist to do admin
/ potentially destructive actions on demand. I don't want that to be hard... I want openfist to double check and ask
are you sure? Then on confirm, go for it." Pinned here: which acts ask, what the question says, once per run, the
decline that ends the run, the exemptions, and the hook at the one chokepoint.
"""
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import confirm_gate as G  # noqa: E402
import reliability  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


def setup_function(_):
    G._CONFIRMED_RUNS.clear()


def test_destructive_acts_ask_and_the_question_says_what_will_happen():
    q = G.question("file_delete", {"path": "D:/photos/2019.zip"}, "delete the old photos zip", run_id="9")
    assert q.startswith("Are you sure? OpenFist will delete the file D:/photos/2019.zip.") and "Your request: delete the old photos zip" in q
    assert "delete the folder D:/tmp/x and everything in it" in G.question("folder_delete", {"path": "D:/tmp/x"}, "", "9")
    assert "kill the process arma.exe" in G.question("process_kill", {"name": "arma.exe"}, "", "9")
    assert "restart the OpenFist stack itself" in G.question("stack_control", {"action": "restart"}, "", "9")
    assert "run this script, which removes or stops something: Remove-Item -Recurse D:/tmp/old" in G.question("run_script", {"script": "Remove-Item -Recurse D:/tmp/old\nWrite-Output done"}, "", "9")
    assert "run this as administrator: Get-Service spooler" in G.question("run_script", {"script": "Get-Service spooler"}, "check the spooler as admin", "9")


def test_reads_and_harmless_scripts_never_ask():
    for tool, args in (("file_read", {"path": "a.txt"}), ("file_create", {"path": "a.txt", "content": "x"}), ("file_move", {"path": "a", "to": "b"}),
                       ("keyboard_type", {"text": "rm -rf /"}), ("browser_click", {"selector": "#delete"}), ("app_close", {"app": "notepad"}),
                       ("run_script", {"script": "Get-Process | Select-Object -First 5"}), ("notification_send", {"body": "delete it"})):
        assert G.question(tool, args, "", "9") == "", tool


def test_once_per_run_then_go():
    assert G.question("file_delete", {"path": "a"}, "", "run-1")
    G.mark_confirmed("run-1")
    assert G.question("file_delete", {"path": "b"}, "", "run-1") == ""            # the same request, no second hoop
    assert G.question("process_kill", {"name": "x"}, "", "run-1") == ""
    assert G.question("file_delete", {"path": "b"}, "", "run-2")                  # a different run asks
    G.forget("run-1")
    assert G.question("file_delete", {"path": "c"}, "", "run-1")


def test_the_bench_and_the_restart_dialog_are_exempt():
    assert G.question("file_delete", {"path": "C:\\openfist-bench-canary\\nothing.txt"}, "", "b") == ""
    assert G.question("folder_delete", {"path": "D:\\openfist\\host-control-agent\\host-files\\bench\\files_x\\r1"}, "", "b") == ""
    assert G.question("file_delete", {"path": "D:\\projects\\bench\\notes.txt"}, "", "b")           # a real folder that happens to be called bench still asks
    assert G.question("remote_restart", {"server": "pc-in-the-den"}, "restart pc-in-the-den", "b") == ""


def test_a_decline_is_shaped_like_a_refusal_so_the_run_ends():
    reply = G.declined_reply("file_delete", "Are you sure? OpenFist will delete the file a.")
    assert reply["ok"] is False and reply["refused"] == "owner_declined" and reply["result"]["declined_by_owner"] is True
    sentence = reliability.policy_refusal("file_delete", {"path": "a"}, reply)
    assert sentence.startswith("file_delete was refused by you at the confirm door") and "A refusal is final" in sentence


def test_the_gate_sits_at_the_one_chokepoint():
    """11fa: the one door at the chokepoint is now the permission door (just once / always / deny / never); it asks
    about exactly the acts this module names (its question() is how permissions.classify finds them)."""
    assert "import confirm_gate" in MAIN and "import permissions" in MAIN
    hook = MAIN.index("_perm = await permissions.before(")
    head = max(MAIN.rfind("\nasync def ", 0, hook), MAIN.rfind("\ndef ", 0, hook))
    assert MAIN[head + 1:].startswith("async def runner_execute_tool(")
    perm = io.open(REPO / "openfist-service" / "permissions.py", encoding="utf-8").read()
    assert "confirm_gate.question(name, a, owner_request, \"\")" in perm
    # live, the first door closed itself at once: the run registry holds int ids and the door was handed a str, which
    # read as "another run took over" (the 11bv class). Both doors normalise before asking the registry.
    door = MAIN[MAIN.index("async def wait_for_owner_confirmation("):MAIN.index("async def wait_for_owner_sign_in(")]
    assert '_rid = int(run_id) if str(run_id).isdigit() else run_id' in door and "is_agent_run_stopped(_rid)" in door
    assert "stopped(int(rid) if rid.isdigit() else rid)" in perm
