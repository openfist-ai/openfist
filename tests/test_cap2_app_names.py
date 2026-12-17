"""10bg CAP2 C4 (2026-12-17): an app is launched by the name the shell knows it by.

Read in the service's records: every "no program" 404 from `app_launch` was `winword` (8 runs) or Calculator's
AppUserModelID (8 runs), both installed on the PC: CreateProcess reads PATH only, the shell also App Paths and Store
apps. All on fakes: nothing here launches anything or reads the real registry."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "host-control-agent"))

import app_names  # noqa: E402

ALIASES = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "excel": ["cmd", "/c", "start", "", "excel"],
}
WORD = r"C:\Program Files\Microsoft Office\Root\Office16\WINWORD.EXE"
EXCEL = r"C:\Program Files\Microsoft Office\Root\Office16\EXCEL.EXE"
APP_PATHS = {"winword.exe": WORD, "excel.exe": '"' + EXCEL + '"', "powerpnt.exe": r"C:\gone\POWERPNT.EXE"}


def resolve(name, which=None, installed=()):
    return app_names.resolve_windows(
        name, ALIASES,
        which=which or (lambda _n: None),
        app_path=APP_PATHS.get,
        exists=lambda p: p in (WORD, EXCEL),
        package_installed=lambda fam: fam in installed,
    )


def test_an_office_program_not_on_path_launches_by_its_app_paths_entry():
    assert resolve("winword") == ([WORD], "winword", False)
    assert resolve("WINWORD.EXE") == ([WORD], "winword", False)


def test_friendly_names_reach_the_program():
    assert resolve("Word") == ([WORD], "winword", False)
    assert resolve("microsoft word") == ([WORD], "winword", False)


def test_excel_launches_its_own_program_so_the_pid_is_excels_and_quotes_are_stripped():
    assert resolve("excel") == ([EXCEL], "excel", False)


def test_excel_without_app_paths_keeps_the_alias():
    argv, rid, shell = app_names.resolve_windows("excel", ALIASES, which=lambda _n: None, app_path=lambda _n: None)
    assert argv == ALIASES["excel"] and rid == "excel" and not shell


def test_an_app_paths_entry_whose_file_is_gone_is_not_launched():
    argv, rid, _ = resolve("powerpoint")
    assert argv == ["powerpnt"] and rid == "powerpnt"       # CreateProcess then answers 404, as before


def test_aliases_and_path_come_before_the_registry():
    assert resolve("notepad") == (["notepad.exe"], "notepad", False)
    assert resolve("python", which=lambda n: "C:/py/python.exe" if n == "python" else None) == (["python"], "python", False)


def test_an_unknown_name_stays_itself_for_the_404():
    assert resolve("discord") == (["discord"], "discord", False)


def test_a_known_store_app_id_uses_its_alias():
    assert resolve("Microsoft.WindowsCalculator_8wekyb3d8bbwe!App") == (["calc.exe"], "calculator", False)


def test_an_installed_store_app_goes_through_the_shell_and_is_named_by_its_package():
    aumid = "microsoft.zunemusic_8wekyb3d8bbwe!microsoft.zunemusic"
    argv, rid, shell = resolve(aumid, installed=("microsoft.zunemusic_8wekyb3d8bbwe",))
    assert argv == ["explorer.exe", "shell:AppsFolder\\" + aumid] and rid == "zunemusic" and shell


def test_a_store_app_not_installed_is_not_handed_to_the_shell():
    aumid = "contoso.app_abc123!app"
    assert resolve(aumid) == ([aumid], aumid, False)


def test_only_well_formed_store_ids_reach_the_shell():
    for bad in ("x!y", "a_b!c d", "a_b!c&calc", "..\\a_b!c", "a_b!"):
        assert not app_names.is_aumid(bad), bad
    assert app_names.is_aumid("Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")


def test_a_shell_launch_trusts_the_app_never_explorer(monkeypatch):
    import host_control_main as h

    started = []

    class Proc:
        pid = 4321

    monkeypatch.setattr(h, "running_on_windows", lambda: True)
    monkeypatch.setattr(h.app_names, "store_package_installed", lambda fam: True)
    monkeypatch.setattr(h, "quiet_popen", lambda cmd, **kw: started.append(cmd) or Proc())
    monkeypatch.setattr(h.PLATFORM_BACKEND, "app_launch_popen_kwargs", lambda: {})
    out = h.handle_app_launch({"app_id": "microsoft.zunemusic_8wekyb3d8bbwe!microsoft.zunemusic"})
    assert started[0][0] == "explorer.exe"
    assert out["app_id"] == "zunemusic"
    assert "explorer" not in out["trusted_processes"] and "zunemusic" in out["trusted_processes"]


def test_the_host_launch_goes_through_the_resolver_on_windows():
    host = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    body = host.split("def resolve_app_launch_command", 1)[1].split("\ndef ", 1)[0]
    assert "app_names.resolve_windows(" in body
    assert "windows_aliases.get(normalized" not in body
