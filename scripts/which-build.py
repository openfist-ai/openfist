"""Is the build that is running the build that is on disk?

11az. The service runs from a container image, so the usual freshness check --
compare the mtime a process loaded against the mtime on disk -- is meaningless
inside it: the file it loaded IS the file on disk, however stale the image.

So the service digests what it loaded at import and publishes it on /health
(auth-public, no token needed), and this script digests the repo and compares.

    python scripts/which-build.py
    python scripts/which-build.py --url http://127.0.0.1:8080

Exit code 0 when the running build matches the repo, 1 when it does not, 2 when
the service could not be reached. Nothing here is maintained by hand: change a
file and the digest changes with it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import http.client
import socket
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVICE_DIR = REPO_ROOT / "openfist-service"


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def local_module_paths(source: Path) -> list:
    """Every sibling .py that openfist_main imports — derived exactly as the service derives it.

    11bh. Before the split there was one file and digesting it was digesting the service. Now a
    deploy that copies openfist_main.py and forgets its siblings would move the fingerprint while
    running half the old code, which is the very thing 11az exists to make impossible.

    11ev: transitively -- what openfist_main's own imports import counts too (projects, code_worker, task_wait come in
    only through tasks).
    """
    import re
    seen, todo, found = {source}, [source], []
    while todo:
        try:
            text = todo.pop().read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name in re.findall(r"^(?:import|from)\s+([a-z_][a-z0-9_]*)", text, re.M):
            candidate = source.parent / f"{name}.py"
            if candidate not in seen and candidate.is_file():
                seen.add(candidate)
                todo.append(candidate)
                found.append(candidate)
    return sorted(found, key=lambda path: path.name)


def repo_fingerprint() -> dict:
    source = SERVICE_DIR / "openfist_main.py"
    data = source.read_bytes()
    modules = [p.name + ":" + sha256_of(p) for p in local_module_paths(source)]
    entries = []
    static_dir = SERVICE_DIR / "static"
    for child in sorted(static_dir.rglob("*")):
        if child.is_file():
            entries.append(child.relative_to(static_dir).as_posix() + ":" + sha256_of(child))
    return {
        "source": {"name": source.name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)},
        "modules": {
            "count": len(modules),
            "sha256": hashlib.sha256("\n".join(modules).encode("utf-8")).hexdigest() if modules else "",
        },
        "static": {
            "file_count": len(entries),
            "sha256": hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest() if entries else "",
        },
    }


def running_health(url: str) -> dict:
    with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    build = payload.get("build")
    if not isinstance(build, dict):
        raise RuntimeError(
            "the service answered /health but reported no build fingerprint, which means it "
            "predates 11az -- it is definitely older than this checkout"
        )
    return payload


def running_fingerprint(url: str) -> dict:
    return running_health(url)["build"]


def redeploy_advice(runtime_mode: str, platform: str = sys.platform) -> list:
    """The command that puts this checkout in front of the port, for the shape that is running.

    11bq. There is ONE command either way -- start-stack rebuilds the containers, or restarts a
    stale native service when that is the shape running -- but what it will do differs, and
    saying which is what stops "docker cp + restart" being offered to a native process nobody
    could reach that way. The command is spelled for the OS that is asking.
    """
    command = ".\\scripts\\start-stack.ps1" if platform.startswith("win") else "bash scripts/start-stack.sh"
    if runtime_mode == "native":
        return [
            f"  {command}   (native shape is running: restarts the native service + runner"
            " on this code; returns to containers if Docker is back)",
        ]
    return [
        f"  {command}   (rebuilds the images and re-creates the containers)",
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="service base URL")
    args = parser.parse_args()

    disk = repo_fingerprint()
    try:
        health = running_health(args.url)
    except urllib.error.URLError as exc:
        print(f"UNREACHABLE  {args.url}  ({exc})")
        return 2
    except (TimeoutError, socket.timeout, ConnectionError, http.client.HTTPException, OSError) as exc:
        # 11fe: on the owner's Mac the service had been up 15 s and did not answer in time -- that is "not answering
        # yet", exit 2 like a refused connection, never a traceback.
        print(f"UNREACHABLE  {args.url}  (no answer: {type(exc).__name__}: {exc}; it may still be starting)")
        return 2
    except RuntimeError as exc:
        print(f"STALE        {exc}")
        return 1

    live = health["build"]
    runtime_mode = str(health.get("runtime_mode") or "container")
    rows = [
        ("openfist_main.py", live.get("source", {}).get("sha256", ""), disk["source"]["sha256"]),
        ("modules (%d files)" % disk["modules"]["count"],
         live.get("modules", {}).get("sha256", ""), disk["modules"]["sha256"]),
        ("static/ (%d files)" % disk["static"]["file_count"], live.get("static", {}).get("sha256", ""), disk["static"]["sha256"]),
    ]
    ok = True
    for name, running, on_disk in rows:
        match = bool(running) and running == on_disk
        ok = ok and match
        print("%-22s %s  running %s  disk %s" % (
            name, "MATCH" if match else "STALE", (running or "?")[:12], on_disk[:12]))

    print("loaded_at            %s" % live.get("loaded_at", "?"))
    print("runtime_mode         %s" % runtime_mode)
    if ok:
        print("\nThe running build is the code in this checkout.")
        return 0
    print("\nThe running build is NOT this checkout. Deploy before trusting any result:")
    for line in redeploy_advice(runtime_mode):
        print(line)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
