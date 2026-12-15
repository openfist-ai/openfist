"""11fb -- the shell scripts run on the bash a Mac ships (3.2), under `set -u`.

Alex, 2026-11-29, on the Mac after a pull: `./scripts/start-stack.sh` stopped with
`line 745: SEARCH_PROFILE_ARGS[@]: unbound variable`. macOS ships bash 3.2, where expanding an EMPTY array under
`set -u` is an error (fixed only in bash 4.4); the search switch's array is empty unless SearXNG is on, so every Mac
start without it stopped there. The fix is the `${a[@]+"${a[@]}"}` idiom the script already used in start_hidden.

Two nets:
  * everywhere: no tracked .sh script expands an array it ever sets empty without the idiom (the class, not the line);
  * where a bash 3.2 exists (a Mac's /bin/bash, or OPENFIST_BASH32 pointing at one): start-stack.sh and stop-stack.sh
    run start to finish in a throwaway copy with every outside command stubbed (docker, curl, rdctl, python, lsof,
    launchctl) -- nothing on the machine is touched.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("scripts/*.sh", "install.sh", "docker-compose*.yml")

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = sorted(p for p in (REPO / "scripts").glob("*.sh")) + [p for p in (REPO / "install.sh",) if p.exists()]
_EMPTY_ASSIGN_RE = re.compile(r"(?:^|[\s;(])(?:local\s+-a\s+|declare\s+-a\s+)?([A-Za-z_][A-Za-z0-9_]*)=\(\s*\)", re.M)


def _bare_expansions(text: str, name: str):
    """Lines expanding "${name[@]}" without the ${name[@]+...} guard in front of it."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        for m in re.finditer(r"\$\{" + re.escape(name) + r"\[@\]\}", line):
            guard = line[:m.start()].rstrip('"')
            if not guard.endswith("${" + name + "[@]+"):
                out.append((n, line.strip()))
    return out


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_an_array_that_can_be_empty_is_expanded_with_the_bash32_idiom(script):
    text = script.read_text(encoding="utf-8")
    problems = {}
    for name in set(_EMPTY_ASSIGN_RE.findall(text)):
        bare = _bare_expansions(text, name)
        if bare:
            problems[name] = bare
    assert not problems, f"{script.name}: an empty array under set -u stops bash 3.2 (macOS): {problems}"


def test_the_line_that_stopped_the_mac_is_guarded():
    text = (REPO / "scripts" / "start-stack.sh").read_text(encoding="utf-8")
    assert 'COMPOSE_FILE_ARGS+=(${SEARCH_PROFILE_ARGS[@]+"${SEARCH_PROFILE_ARGS[@]}"})' in text
    assert 'run_compose_up -f docker-compose.yml ${SEARCH_PROFILE_ARGS[@]+"${SEARCH_PROFILE_ARGS[@]}"}' in text


# ------------------------------------------------------------------------------------- run it on a real bash 3.2
def _bash32():
    for cand in (os.environ.get("OPENFIST_BASH32", ""), "/bin/bash"):
        if cand and Path(cand).is_file():
            try:
                ver = subprocess.run([cand, "-c", "echo $BASH_VERSION"], capture_output=True, text=True, timeout=10).stdout
            except (OSError, subprocess.SubprocessError):
                continue
            if ver.startswith("3."):
                return cand
    return ""


_STUB = """#!/bin/sh
echo "$(basename "$0") $*" >> "$STUBLOG"
case "$(basename "$0") $1" in
  "docker info") echo "Runtimes: runc";;
  "docker exec") echo ok;;
  "curl "*) echo '{"status":"ok"}';;
esac
exit 0
"""


def _sandbox(tmp_path: Path, env_extra: str = "") -> dict:
    root = tmp_path / "repo"
    shutil.copytree(REPO / "scripts", root / "scripts")
    for f in REPO.glob("docker-compose*.yml"):
        shutil.copy(f, root / f.name)
    shutil.copy(REPO / ".env.example", root / ".env")
    if env_extra:
        with open(root / ".env", "a", encoding="utf-8") as fh:
            fh.write("\n" + env_extra + "\n")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name in ("docker", "docker-compose", "curl", "rdctl", "python", "python3", "lsof", "launchctl", "open", "osascript", "nvidia-smi", "ollama"):
        (stubs / name).write_text(_STUB, encoding="utf-8")
        (stubs / name).chmod(0o755)
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(tmp_path), "STUBLOG": str(tmp_path / "stub.log"), "LANG": "C"}
    return {"root": root, "env": env, "log": tmp_path / "stub.log"}


@pytest.mark.parametrize("search", ["", "OPENFIST_SEARCH_BACKEND=searxng"], ids=["search-off", "search-on"])
def test_start_stack_runs_to_the_end_on_bash32(tmp_path, search):
    bash = _bash32()
    if not bash:
        pytest.skip("no bash 3.2 here (a Mac's /bin/bash is one; or set OPENFIST_BASH32)")
    box = _sandbox(tmp_path, search)
    run = subprocess.run([bash, "scripts/start-stack.sh"], cwd=box["root"], env=box["env"], capture_output=True, text=True, timeout=240)
    out = run.stdout + run.stderr
    assert "unbound variable" not in out, out[-2000:]
    assert "[done] Stack started." in out, out[-2000:]
    assert out.rstrip().endswith("[info] Open Fist: http://localhost:8080"), out[-2000:]   # 11fi: the checked address, last
    ups = [line for line in box["log"].read_text().splitlines() if line.startswith("docker compose -f docker-compose.yml") and " up " in line]
    assert ups and (("--profile search" in ups[0]) == bool(search)), ups


def test_stop_stack_runs_to_the_end_on_bash32(tmp_path):
    bash = _bash32()
    if not bash:
        pytest.skip("no bash 3.2 here (a Mac's /bin/bash is one; or set OPENFIST_BASH32)")
    box = _sandbox(tmp_path)
    run = subprocess.run([bash, "scripts/stop-stack.sh"], cwd=box["root"], env=box["env"], capture_output=True, text=True, timeout=120)
    out = run.stdout + run.stderr
    assert run.returncode == 0 and "unbound variable" not in out and "[done] Stack stopped." in out, out[-2000:]
