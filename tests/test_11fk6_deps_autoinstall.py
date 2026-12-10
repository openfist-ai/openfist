"""11fk.6 -- the owner, 2026-11-30: "I think we should make the Python pdf reader an auto install versus something I do
manually." pypdf is in the host agent's requirements, and every requirement this Python lacks installs itself the next
time the agent starts (deps_check.py names them; the start scripts install exactly those, never re-pinning the rest).
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import deps_check as D  # noqa: E402

REQ = """fastapi==0.116.1
# a comment
uiautomation>=2.0.20
zeroconf==0.148.0   # the fleet beacon
pypdf>=4.0
tomli >= 2.0 ; python_version < "3.11"
-r other.txt
"""


def test_requirements_as_written_per_platform():
    assert D.requirements(REQ, windows=True) == [("fastapi", "fastapi==0.116.1"), ("uiautomation", "uiautomation>=2.0.20"),
                                                 ("zeroconf", "zeroconf==0.148.0"), ("pypdf", "pypdf>=4.0"), ("tomli", "tomli>=2.0")]
    assert "uiautomation" not in [n for n, _ in D.requirements(REQ, windows=False)], "Windows-only, as install.py has it"


def test_only_what_this_python_lacks():
    have = {"fastapi", "uiautomation", "zeroconf", "tomli"}
    assert D.missing(REQ, windows=True, installed=lambda n: n in have) == ["pypdf>=4.0"]
    assert D.missing(REQ, windows=True, installed=lambda n: True) == []


def test_the_command_line_exit_codes(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text("pytest\nsurely-not-installed-openfist-xyz==1.0\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(REPO / "host-control-agent" / "deps_check.py"), str(req)], stdout=subprocess.PIPE, text=True)
    assert r.returncode == 1 and r.stdout.split() == ["surely-not-installed-openfist-xyz==1.0"]
    req.write_text("pytest\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(REPO / "host-control-agent" / "deps_check.py"), str(req)], stdout=subprocess.PIPE, text=True)
    assert r.returncode == 0 and r.stdout == ""


def test_pypdf_is_a_host_agent_requirement():
    assert re.search(r"^pypdf>=", (REPO / "host-control-agent" / "requirements.txt").read_text(encoding="utf-8"), re.M)


def test_both_start_scripts_install_exactly_the_missing_ones():
    ps1 = (REPO / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8-sig")
    sh = (REPO / "scripts" / "start-host-control.sh").read_text(encoding="utf-8")
    block = ps1.split("11fk.6", 1)[1].split("Ensuring Playwright", 1)[0]
    # 11ga PU1: $py / ${PY} is the interpreter the agent runs on (OpenFist's own Python, else the PC's python)
    assert "& $py deps_check.py requirements.txt" in block and "& $py -m pip install -q @missingDeps" in block
    assert "-r requirements.txt 2>&1" not in block, "never the whole file: pinned packages stay where the agent runs them"
    sh_block = sh.split("11fk.6", 1)[1].split("Playwright", 1)[0]
    assert '"${PY}" -m pip install -q ${missing_deps}' in sh_block and "-r requirements.txt" not in sh_block.split("deps_check.py", 1)[1]


@pytest.mark.skipif(os.name == "nt" or not Path("/bin/bash").exists(), reason="runs the shell script's block with a fake python")
def test_the_shell_block_runs_pip_for_what_is_missing(tmp_path):
    sh = (REPO / "scripts" / "start-host-control.sh").read_text(encoding="utf-8")
    start = sh.index("# 11da / 11fk.6")
    end = sh.index("\nfi\n", start) + 4
    calls = tmp_path / "calls.txt"
    fake = tmp_path / "bin" / "python"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\necho "$*" >> "%s"\nif [ "$1" = "deps_check.py" ]; then printf "pypdf>=4.0\\nzeroconf==0.148.0\\n"; exit 1; fi\nexit 0\n' % calls,
                    encoding="utf-8")
    fake.chmod(0o755)
    script = tmp_path / "block.sh"
    script.write_text("set -euo pipefail\nPY=python\n" + sh[start:end], encoding="utf-8")
    r = subprocess.run(["/bin/bash", str(script)], cwd=str(tmp_path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                       env=dict(os.environ, PATH=str(fake.parent) + os.pathsep + os.environ.get("PATH", "")))
    assert r.returncode == 0, r.stdout
    assert calls.read_text().splitlines() == ["deps_check.py requirements.txt", "-m pip install -q pypdf>=4.0 zeroconf==0.148.0"]
    assert "Installing new host-control-agent dependencies: pypdf>=4.0 zeroconf==0.148.0" in r.stdout
