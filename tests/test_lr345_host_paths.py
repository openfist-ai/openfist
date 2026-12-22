"""PLAN 10aw LR3, LR4, LR5 (REQUIREMENTS 11fu): the host agent's HTTP 500s from his runs, squashed by class.

From the rotated host log (host-control.log.1 .. .7, 2026-12-01 to 2026-12-08) and the run records:
  LR4  file_create / file_read of `D:\\openfist:` (runs 566, 567) -> Path.resolve() -> OSError [WinError 123], uncaught.
       Every caller's path goes through host_paths; a path that cannot name a file is a 400 naming it.
  LR3  the planner asked the host for the service's view (`/app/.env`, `d:/openfist/app/.env`; runs 570, 571): mapped
       onto the install folder through compose's bind-mount table; the baked code is `openfist-service`.
  LR5  ui_tree -> "CoInitialize has not been called" (run 570): every UI Automation entry point initialises COM on its
       own thread through one wrapper.
  and  the class behind all three: an exception escaping a tool was "Internal Server Error" with no cause; a text child
       decoded with the console code page died in subprocess's reader thread (log.2, 2026-12-05 20:11, the Windows
       OCR); app_launch of a program that is not installed was a 500 (run 558); a PowerShell JSON parse failure kept
       only the first 240 characters, so its cause was lost (run 558, observe_state).
"""
from __future__ import annotations

import ast
import io
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
AGENT = REPO / "host-control-agent"
sys.path.insert(0, str(AGENT))
import host_paths as HP  # noqa: E402
import quiet_spawn  # noqa: E402
import ui_automation as UIA  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("host-control-agent/*.py",)

AGENT_FILES = sorted(list(AGENT.glob("*.py")) + list((AGENT / "platform_backends").glob("*.py")))
HOST = io.open(AGENT / "host_control_main.py", encoding="utf-8").read()


def _fn(src: str, name: str) -> str:
    i = src.index(f"def {name}(")
    j = src.find("\ndef ", i + 10)
    k = src.find("\n@app.", i + 10)
    ends = [x for x in (j, k) if x != -1]
    return src[i:min(ends) if ends else len(src)]


# ------------------------------------------------------------------------------------------- LR4: one resolver
@pytest.mark.parametrize("text, fragment", [
    ("D:\\openfist:", "':' may only follow the drive letter"),          # runs 566, 567
    ("D:\\openfist\\a:b.txt", "':' may only follow the drive letter"),
    ("D:\\notes\\what?.txt", "Windows does not allow '?'"),
    ("D:\\x\\a|b<c", "Windows does not allow"),
    ("D:\\x\\a\x00b", "control character (NUL)"),
    ("D:\\x\\tab\there", "control character"),
])
def test_a_path_windows_cannot_name_is_refused_before_the_os_sees_it(text, fragment):
    assert fragment in HP.invalid_reason(text, windows=True)


@pytest.mark.parametrize("text", ["D:\\openfist\\PLAN.md", "C:/Users/x/file.txt", "\\\\?\\D:\\long\\path", "notes/a.txt",
                                  "\\\\server\\share\\x.txt"])
def test_a_good_path_passes(text):
    assert HP.invalid_reason(text, windows=True) == ""


def test_off_windows_a_colon_is_a_name():
    assert HP.invalid_reason("/home/x/a:b", windows=False) == ""
    assert HP.invalid_reason("/home/x/a\x00b", windows=False) != ""


def _oserror(winerror=None, cls=OSError, *a):
    exc = cls(*(a or (22, "refused")))
    if winerror is not None:
        exc.winerror = winerror
    return exc


@pytest.mark.parametrize("exc, words", [
    (_oserror(123), "not valid on Windows (WinError 123)"),               # the shape in host-control.log.1
    (_oserror(21), "drive is not ready"),
    (_oserror(53), "network location cannot be reached"),
    (_oserror(1920), "cannot open that file"),
    (_oserror(None, PermissionError, 13, "Access is denied"), "access to it was refused"),
    (ValueError("_getfinalpathname: embedded null character in path"), "cannot be used as a path"),
    (RuntimeError("Symlink loop from 'x'"), "loops back on itself"),
    (_oserror(None, OSError, 5, "I/O error"), "OSError"),
])
def test_every_oserror_shape_from_resolve_is_a_bad_path_naming_the_path(monkeypatch, exc, words):
    def boom(self, strict=False):
        raise exc
    monkeypatch.setattr(Path, "resolve", boom)
    with pytest.raises(HP.BadPath) as info:
        HP.safe_resolve(Path("D:/somewhere"), "D:\\somewhere")
    assert words in str(info.value) and "'D:\\somewhere'" in str(info.value) and "Nothing was read or written" in str(info.value)
    assert isinstance(info.value, ValueError)


def test_the_agent_answers_a_malformed_path_with_a_400_naming_it(monkeypatch):
    import host_control_main as H
    from fastapi import HTTPException
    monkeypatch.setattr(H, "running_on_windows", lambda: True)
    for bad in ("D:\\openfist:", "D:\\openfist\\PLAN.md:"):
        with pytest.raises(HTTPException) as info:
            H.resolve_host_file_path(bad)
        assert info.value.status_code == 400 and bad in str(info.value.detail)
        with pytest.raises(HTTPException) as info:
            H.caller_path(bad)
        assert info.value.status_code == 400


def _resolve_calls(path: Path):
    """(function, line, receiver) for every zero-argument `.resolve()` in a module."""
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    enclosing = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            enclosing[child] = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else enclosing.get(node, "<module>")
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "resolve" and not node.args:
            out.append((enclosing.get(node, "<module>"), node.lineno, ast.get_source_segment(src, node.func.value) or ""))
    return out


# Resolving something that is not a caller's path: the agent's own files, a git lock it found itself.
_OWN_PATHS = {("host_paths.py", "safe_resolve"), ("file_tools.py", "lock_in_use")}


def offending_resolves(path: Path):
    return [(fn, line, recv) for fn, line, recv in _resolve_calls(path)
            if fn != "<module>" and "__file__" not in recv and (path.name, fn) not in _OWN_PATHS]


@pytest.mark.parametrize("path", AGENT_FILES, ids=lambda p: p.name)
def test_no_agent_code_resolves_a_callers_path_outside_host_paths(path):
    hits = offending_resolves(path)
    assert not hits, (f"{path.name} calls .resolve() at {hits}: route the path through host_paths (caller_path / "
                      "safe_resolve) so a malformed one is a 400 naming it, not an uncaught OSError (10aw LR4)")


def test_the_resolve_guard_would_catch_a_new_offender(tmp_path):
    offender = tmp_path / "offender.py"
    offender.write_text("from pathlib import Path\ndef go(p):\n    return Path(p).resolve()\n", encoding="utf-8")
    assert offending_resolves(offender) == [("go", 3, "Path(p)")]


# ------------------------------------------------------------------------------- LR3: the service's view
COMPOSE = io.open(REPO / "docker-compose.yml", encoding="utf-8").read()


def test_the_mount_table_is_read_from_compose_for_the_service():
    rows = dict(HP.compose_mounts(COMPOSE))
    assert rows["/app/.env"] == "./.env"
    assert rows["/app/skill-packs"] == "./skill-packs" and rows["/app/skill-packs/drafts"] == "./skill-packs/drafts"
    assert rows["/app/scripts"] == "./scripts" and rows["/app/security"] == "./security"
    assert rows["/data"] is None                                        # a named volume: not a folder on the host


@pytest.fixture()
def install(tmp_path, monkeypatch):
    (tmp_path / "docker-compose.yml").write_text(COMPOSE, encoding="utf-8")
    monkeypatch.setattr(HP, "_host_has", lambda p: False)
    return tmp_path


@pytest.mark.parametrize("asked, expected", [
    ("/app/.env", ".env"),                                              # run 570
    ("/app/skill-packs/drafts/x.json", "skill-packs/drafts/x.json"),    # the longer mount wins
    ("/app/skill-packs/browser.json", "skill-packs/browser.json"),
    ("/app/scripts/install.py", "scripts/install.py"),
    ("/app/security/banned-addresses.txt", "security/banned-addresses.txt"),
    ("/app/tls-data/ca.crt", "tls/data/ca.crt"),
    ("/app/openfist_main.py", "openfist-service/openfist_main.py"),     # the baked code
    ("/app", "openfist-service"),
])
def test_a_container_path_maps_onto_the_install(install, asked, expected):
    assert HP.from_container(asked, install) == install / expected


def test_the_install_root_with_app_glued_on_is_the_container_path(install):
    glued = str(install).replace("\\", "/") + "/app/.env"                # run 571: "d:/openfist/app/.env"
    assert HP.from_container(glued, install) == install / ".env"
    (install / "app").mkdir()
    assert HP.from_container(glued, install) is None                     # an install that has an app folder keeps it


def test_a_named_volume_is_not_a_folder_on_this_pc(install):
    with pytest.raises(HP.BadPath) as info:
        HP.from_container("/data/openfist.db", install)
    assert "Docker volume" in str(info.value)


def test_other_paths_are_not_container_paths(install, monkeypatch):
    for text in ("/home/someone/x.txt", str(install / "apps" / "x"), "notes/a.txt", "D:\\work\\a.txt"):
        assert HP.from_container(text, install) is None, text
    monkeypatch.setattr(HP, "_host_has", lambda p: True)
    if HP.os.name != "nt":
        assert HP.from_container("/app/.env", install) is None           # a host with a real /app keeps it


def test_the_agent_reads_app_env_from_the_install(monkeypatch):
    import host_control_main as H
    monkeypatch.setattr(HP, "_host_has", lambda p: False)
    assert H.resolve_host_file_path("/app/.env") == (H._INSTALL_ROOT / ".env")
    assert H.resolve_readable_path("/app/skill-packs") == (H._INSTALL_ROOT / "skill-packs")


# ----------------------------------------------------------------------------------- LR5: COM per thread
def _reaches_auto(tree: ast.Module):
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    direct = {name for name, fn in funcs.items()
              if any(isinstance(x, ast.Name) and x.id == "auto" for x in ast.walk(fn))}
    calls = {name: {x.func.id for x in ast.walk(fn) if isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id in funcs}
             for name, fn in funcs.items()}
    reach = set(direct)
    changed = True
    while changed:
        changed = False
        for name, callees in calls.items():
            if name not in reach and callees & reach:
                reach.add(name)
                changed = True
    return funcs, reach


def unwrapped_entry_points(src: str):
    tree = ast.parse(src)
    funcs, reach = _reaches_auto(tree)
    plumbing = {"ensure_com", "com_thread", "capability_status"}       # the wrapper itself; status reads a flag
    out = []
    for name in sorted(reach):
        fn = funcs[name]
        if name.startswith("_") or name in plumbing:
            continue
        if not any(isinstance(d, ast.Name) and d.id == "com_thread" for d in fn.decorator_list):
            out.append(name)
    return out


def test_every_ui_automation_entry_point_initialises_com_on_its_thread():
    src = io.open(AGENT / "ui_automation.py", encoding="utf-8").read()
    assert unwrapped_entry_points(src) == [], "wrap it in @com_thread (10aw LR5: CoInitialize has not been called)"


def test_the_com_guard_would_catch_a_new_direct_caller():
    src = "auto = None\ndef _helper():\n    return auto.GetRootControl()\n\ndef handle_new_tool(args):\n    return _helper()\n"
    assert unwrapped_entry_points(src) == ["handle_new_tool"]


def test_what_the_agent_calls_in_ui_automation_is_wrapped():
    called = set()
    for path in AGENT_FILES:
        if path.name == "ui_automation.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        called |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                   and isinstance(n.value, ast.Name) and n.value.id == "ui_automation"}
    for name in sorted(called):
        obj = getattr(UIA, name)
        if callable(obj) and name not in {"capability_status", "ensure_com", "com_thread"}:
            assert getattr(obj, "com_thread", False), f"ui_automation.{name} is called from outside but not @com_thread"


_COM_IMPORTS = ("uiautomation", "comtypes", "pythoncom", "win32com", "wmi")


def test_no_other_module_talks_to_com_without_an_initialiser():
    for path in AGENT_FILES:
        if path.name in {"ui_automation.py"}:
            continue
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module.split(".")[0])
        if names & set(_COM_IMPORTS):
            assert "UIAutomationInitializerInThread" in src or "ensure_com" in src or "CoInitializeEx(" in src, (
                f"{path.name} imports {sorted(names & set(_COM_IMPORTS))} with no COM initialiser on its thread (10aw LR5)")


class _FakeAuto:
    def __init__(self, fail=False):
        self.inits = []
        self.fail = fail

    def InitializeUIAutomationInCurrentThread(self):
        self.inits.append(threading.get_ident())
        if self.fail:
            raise OSError("RPC_E_CHANGED_MODE")


def test_com_is_initialised_once_on_each_calling_thread(monkeypatch):
    fake = _FakeAuto()
    monkeypatch.setattr(UIA, "auto", fake)
    monkeypatch.setattr(UIA, "UIA_AVAILABLE", True)
    seen = []

    @UIA.com_thread
    def entry():
        seen.append(threading.get_ident() in fake.inits)
        return "ok"

    results = []
    both = threading.Barrier(2)                                            # alive together: two different threads

    def worker():
        results.extend([entry(), entry()])
        both.wait(timeout=5)
    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == ["ok"] * 4 and all(seen)
    assert len(fake.inits) == 2 and len(set(fake.inits)) == 2               # once per thread, never per call


def test_a_thread_already_in_another_apartment_still_runs(monkeypatch):
    fake = _FakeAuto(fail=True)
    monkeypatch.setattr(UIA, "auto", fake)
    monkeypatch.setattr(UIA, "UIA_AVAILABLE", True)
    out = []
    t = threading.Thread(target=lambda: out.append(UIA.com_thread(lambda: 7)()))
    t.start()
    t.join()
    assert out == [7]


# ------------------------------------------------------------------------- the class: no cause-less 500
def test_an_exception_escaping_a_tool_is_answered_with_its_cause(capsys):
    import host_control_main as H
    assert H.escaped_error("file_read", HP.BadPath("D:\\x:", "bad"))[0] == 400
    assert H.escaped_error("file_read", FileNotFoundError(2, "No such file"))[0] == 404
    assert H.escaped_error("file_read", PermissionError(13, "Access is denied"))[0] == 403
    assert H.escaped_error("ui_find", ValueError("ui_find requires name"))[0] == 400
    status, detail = H.escaped_error("ui_tree", OSError("[WinError -2147221008] CoInitialize has not been called"))
    assert status == 500 and detail.startswith("ui_tree failed inside the host agent: OSError:") and "CoInitialize" in detail
    printed = capsys.readouterr().out
    assert "TOOL ERROR tool=ui_tree OSError" in printed                    # the log keeps the evidence


def test_control_never_reraises_a_bare_exception():
    body = _fn(HOST, "control")
    tail = body[body.index("except Exception as exc"):]
    assert "escaped_error(tool, exc)" in tail and "\n        raise\n" not in tail


def test_a_text_child_is_read_as_utf8_unless_the_caller_says_otherwise():
    assert quiet_spawn.quiet_kwargs({"text": True})["encoding"] == "utf-8"
    assert quiet_spawn.quiet_kwargs({"text": True})["errors"] == "replace"
    assert quiet_spawn.quiet_kwargs({"universal_newlines": True, "encoding": "cp437"})["encoding"] == "cp437"
    assert "encoding" not in quiet_spawn.quiet_kwargs({"capture_output": True})       # bytes stay bytes


def test_the_windows_ocr_writes_utf8():
    import screen_reader
    assert "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding" in screen_reader._WIN_OCR


def test_a_missing_program_is_not_found_not_a_server_error():
    body = _fn(HOST, "handle_app_launch")
    i = body.index("except FileNotFoundError")
    assert "status_code=404" in body[i:i + 300] and i < body.index("except OSError")


def test_a_json_parse_failure_says_where_it_broke():
    import json
    import host_control_main as H
    from fastapi import HTTPException
    text = "[\n" + ",\n".join('{"Id": %d, "ProcessName": "p%d"}' % (i, i) for i in range(40)) + ",\n]"
    with pytest.raises(HTTPException) as info:
        H.parse_json_output(text)
    assert info.value.status_code == 502
    detail = str(info.value.detail)
    try:                                   # the line this Python's json names: 3.9 says 42 (the "]"), 3.13 says 41 (the comma)
        json.loads(text)
    except ValueError as exc:
        where = "line %d" % exc.lineno
    assert where in detail and "p39" in detail                           # where it broke, and what was there
