"""10bn PS3: how OpenFist does on this graphics card, as a report a tester can post.

`run_bench.py --gpu-report` times the model, runs ten harmless tasks (files in the bench's own folder and questions; no
window, no web page) and writes one Markdown file. Nothing is sent anywhere: the tester reads it and posts it.
Nothing personal is in it: a field is listed in FIELDS or it is left out, and every value passes `clean`.
"""
from __future__ import annotations

import ctypes
import getpass
import json
import os
import platform
import re
import shutil
import socket
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FILE_IT = "https://github.com/openfist-ai/openfist/issues/new?template=gpu-compat.yml"
SUBSET = ("info.conversational", "info.arithmetic_no_tools", "files.create_with_content", "files.read_back_number", "files.own_sum_where",
          "files.doc_summary", "sheets.sort", "artifact.python_script", "fresh.json_value", "fresh.markdown_table")
FIELDS = (("gpu", "Graphics card"), ("vendor", "Maker"), ("vram_gb", "Graphics memory (GB)"), ("vram_used_gb", "In use after the tasks (GB, everything on the card)"),
          ("read_by", "Read by"), ("driver", "Driver"), ("os", "System"), ("ram_gb", "Memory (GB)"), ("cpu_cores", "Processor threads"),
          ("model", "Model"), ("on_card_percent", "Model on the card (%)"), ("context", "Context size"), ("load_s", "Loading the model (s)"),
          ("read_tps", "Reads (tokens/s)"), ("write_tps", "Writes (tokens/s)"), ("speed_error", "Speed not measured"), ("openfist", "OpenFist version"))
ROW = ("task", "passed", "timed_out", "wall_s", "llm_calls", "completion_tokens")
GONE = "(removed)"
SHAPES = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b|\b[a-z]:[\\/][^\s|]*|\\\\[^\s|]+|(?<![\w.])/(?:home|users|root|mnt|var|opt|srv)/[^\s|]*"
                    r"|(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\w.])", re.I)
Run = Callable[[List[str], float], str]


def quiet(argv: List[str], timeout: float) -> str:
    return subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def names_here() -> List[str]:
    """What this PC and its user are called, longest first, so a name inside a longer one leaves nothing behind."""
    found = {Path.home().name, platform.node(), socket.gethostname(), os.getenv("COMPUTERNAME") or "", os.getenv("USERDOMAIN") or ""}
    try:
        found.add(getpass.getuser())
    except Exception:  # noqa: BLE001 - a user without a name has none to leave out
        pass
    found |= {n.split(".")[0] for n in found}
    return sorted((n for n in found if len(n) > 1), key=len, reverse=True)


def clean(value: Any, names: List[str]) -> Any:
    """The one way a value gets into the report: numbers as they are, text without paths, addresses or this PC's names."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = SHAPES.sub(GONE, " ".join(str(value).split()).replace("|", "/").replace("`", "'"))
    for name in names:
        text = re.sub(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", GONE, text, flags=re.I)
    return text[:200]


def ram_gb() -> Optional[float]:
    try:
        if os.name == "nt":
            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(f"n{i}", ctypes.c_ulonglong) for i in range(7)]
            s = Status()
            s.length = ctypes.sizeof(s)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))
            total = s.n0
        else:
            total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        return round(total / 1024 ** 3, 1)
    except Exception:  # noqa: BLE001
        return None


def system() -> str:
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]} ({platform.machine()})"
    if os.name == "nt":
        build = platform.version()
        return f"Windows {'11' if int((build.split('.') + ['0'] * 3)[2] or 0) >= 22000 else platform.release()} ({build}, {platform.machine()})"
    try:
        pretty = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except (OSError, AttributeError):
        pretty = "Linux"
    return f"{pretty}, kernel {platform.release()} ({platform.machine()})"


def driver(card: Dict[str, Any], run: Run = quiet) -> str:
    source = card.get("source")
    try:
        if source == "nvidia-smi":
            return (run(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"], 20).strip().splitlines() or [""])[0]
        if source == "rocm-smi":
            found = re.search(r'"Driver version":\s*"([^"]+)"', run(["rocm-smi", "--showdriverversion", "--json"], 20), re.I)
            return found.group(1) if found else ""
        if source == "windows counters":
            return run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "(Get-CimInstance Win32_VideoController | Sort-Object { $_.Name -ne $env:OPENFIST_CARD } | Select-Object -First 1).DriverVersion"], 30).strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def card(run: Run = quiet) -> Dict[str, Any]:
    """The biggest card, as the host agent's own reader sees it (gpu_any: NVIDIA, AMD, Intel, Apple)."""
    sys.path.insert(0, str(REPO / "host-control-agent"))
    import gpu_any
    found = gpu_any.read(run).get("gpus") or []
    if not found:
        return {"gpu": "none found"}
    best = max(found, key=lambda g: g.get("total_mb") or 0)
    os.environ["OPENFIST_CARD"] = str(best.get("name") or "")       # for driver's PowerShell: a name is data, never script text
    name = best.get("name")
    if best.get("source") == "rocm-smi" and shutil.which("rocm-smi"):       # the memory reader only says "card0"
        try:
            series = re.search(r'"Card series":\s*"([^"]+)"', run(["rocm-smi", "--showproductname", "--json"], 20), re.I)
            name = series.group(1) if series else name
        except Exception:  # noqa: BLE001
            pass
    return {"gpu": name + (f" (one of {len(found)})" if len(found) > 1 else ""), "vendor": best.get("vendor"), "driver": driver(best, run),
            "vram_gb": round((best.get("total_mb") or 0) / 1024, 1), "vram_used_gb": round((best.get("used_mb") or 0) / 1024, 1), "read_by": best.get("source")}


def version(run: Run = quiet) -> str:
    try:
        return run(["git", "-C", str(REPO), "log", "-1", "--format=%h of %cs"], 20).strip() or "not a git checkout"
    except Exception:  # noqa: BLE001
        return "not a git checkout"


def speed(model: str, options: Dict[str, Any], post: Callable[[str, Dict[str, Any], float], Dict[str, Any]], url: str,
          get: Callable[[str], Dict[str, Any]]) -> Dict[str, Any]:
    """Two short calls on the model OpenFist uses, with its settings: the first loads it, the second is timed."""
    out: Dict[str, Any] = {"model": model, "context": options.get("num_ctx")}
    try:
        ask = lambda text, n: post(f"{url}/api/chat", {"model": model, "stream": False, "options": {**options, "num_predict": n},
                                                       "messages": [{"role": "user", "content": text}]}, 900.0)
        first = ask("Say hello.", 8)
        out["load_s"] = round((first.get("load_duration") or 0) / 1e9, 1)
        words = " ".join(f"Shelf {i} holds {i * 7 % 50} jars." for i in range(200))
        timed = ask(f"Stock list {uuid.uuid4().hex}. {words} Write a story of about 200 words about the shop that owns these shelves.", 256)
        for key, n, d in (("read_tps", "prompt_eval_count", "prompt_eval_duration"), ("write_tps", "eval_count", "eval_duration")):
            if timed.get(n) and timed.get(d):
                out[key] = round(timed[n] / (timed[d] / 1e9), 1)
        for m in get(f"{url}/api/ps").get("models") or []:
            if m.get("name") == model or m.get("model") == model:
                out["on_card_percent"] = round(100 * (m.get("size_vram") or 0) / max(1, m.get("size") or 1))
    except Exception as exc:  # noqa: BLE001 - a model served elsewhere: the tasks still run
        out["speed_error"] = f"{type(exc).__name__}: the model server did not answer the timing call"
    return out


def tasks(bench: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    fresh = json.loads((HERE / "tasks.fresh.json").read_text(encoding="utf-8"))["tasks"]
    by_id = {t["id"]: t for t in bench + fresh}
    return [by_id[i] for i in SUBSET]


def build(facts: Dict[str, Any], rows: List[Dict[str, Any]], names: List[str], date: str) -> Dict[str, Any]:
    return {"date": date, **{k: clean(facts[k], names) for k, _ in FIELDS if facts.get(k) not in (None, "")},
            "tasks": [{k: clean(r.get(k), []) for k in ROW} for r in rows]}     # a task's id is the repo's own word


def page(report: Dict[str, Any]) -> str:
    rows = report["tasks"]
    lines = [f"# OpenFist GPU report, {report['date']}", "", "| | |", "|---|---|"]
    lines += [f"| {label} | {report[k]} |" for k, label in FIELDS if k in report]
    lines += ["", f"**{sum(bool(r['passed']) for r in rows)} of {len(rows)} tasks completed**, median "
              f"{statistics.median([r['wall_s'] or 0 for r in rows] or [0]):.1f} s. Code checked each result.", "",
              "| Task | Completed | Seconds | Model calls |", "|---|---|---|---|"]
    lines += [f"| `{r['task']}` | {'yes' if r['passed'] else 'timed out' if r['timed_out'] else 'no'} | {r['wall_s']} | {r['llm_calls'] or 0} |" for r in rows]
    return "\n".join(lines + ["", "<details><summary>The same as JSON</summary>", "", "```json", json.dumps(report, indent=1), "```", "", "</details>", ""])


def main(bench: Any, chosen: List[Dict[str, Any]], agent_timeout: float) -> Path:
    import urllib.request

    def get(url: str) -> Dict[str, Any]:
        with urllib.request.urlopen(url, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))

    plain = bench.plain_agent
    model, options = plain.service_model(bench.OPENFIST_URL)
    print(f"Timing {model} (loading it can take minutes the first time) ...", flush=True)
    facts = speed(model, options, plain._post, plain.LLM_URL, get)
    ran = bench.run_suite(chosen, 1, agent_timeout, "gpu-report", outcome_only=True)
    facts.update(card(), os=system(), ram_gb=ram_gb(), cpu_cores=os.cpu_count(), openfist=version())
    report = build(facts, ran["results"], names_here(), datetime.now(timezone.utc).date().isoformat())
    path = HERE / "results" / f"{time.strftime('%Y%m%d-%H%M%S')}-gpu-report.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(page(report), encoding="utf-8", newline="\n")
    print(f"\n{page(report)}\nSaved {path}\nNothing was sent. To share it, read it, then paste it into a new issue: {FILE_IT}")
    return path
