"""gpu_users.py -- 11dv: which programs are using the graphics card right now (PLAN 10ak, pilot P4).

The owner, 2026-10-30: "running openfist pegs my GPU. Running a modern high performance video game + openfist = ~14-15 fps"
(the game: ArmaReforgerWorkbenchSteamDiag.exe). Measured the same minute: OpenFist's compute on the card was under 1 %
and the game had 94 % of the 3D engine, but the Docker VM holding OpenFist's pinned model had 18.5 GB of the card's
24 GB, so the game got 2.8 GB and Windows moved its textures over the bus. The service can't see any of that from
inside its container: this tool reads it here, from Windows' own per-process GPU counters (the numbers Task Manager
shows), so the service can give the card back while the owner plays.

Read-only, one PowerShell call (no window). On Linux/macOS: nvidia-smi's per-process memory where it exists.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, List, Optional

from quiet_spawn import quiet_run

MIN_VRAM_BYTES = 100 * 1024 * 1024
MIN_PERCENT = 1.0

_PS_SCRIPT = r"""
$ErrorActionPreference='SilentlyContinue'
$u=@{}; $c=@{}; $v=@{}
$s=(Get-Counter '\GPU Engine(*)\Utilization Percentage' -SampleInterval 1 -MaxSamples 1).CounterSamples
foreach ($x in $s) { if ($x.InstanceName -match 'pid_(\d+)_.*engtype_(.+)$') { $p=[int]$matches[1]; $t=$matches[2]; $val=[double]$x.CookedValue
  if ($t -eq '3D') { if ($val -gt [double]$u[$p]) { $u[$p]=$val } } elseif ($t -match '^(Compute|Cuda)') { if ($val -gt [double]$c[$p]) { $c[$p]=$val } } } }
$m=(Get-Counter '\GPU Process Memory(*)\Dedicated Usage').CounterSamples
foreach ($x in $m) { if ($x.InstanceName -match 'pid_(\d+)_') { $p=[int]$matches[1]; $v[$p]=[double]$v[$p]+[double]$x.CookedValue } }
$ids=@($u.Keys)+@($c.Keys)+@($v.Keys) | Sort-Object -Unique
$rows=foreach ($p in $ids) { $d=[double]$u[$p]; $k=[double]$c[$p]; $b=[double]$v[$p]
  if ($d -ge 1 -or $k -ge 1 -or $b -ge 104857600) { $pr=Get-Process -Id $p
    [pscustomobject]@{pid=$p; name=[string]$pr.ProcessName; title=[string]$pr.MainWindowTitle; three_d=[math]::Round($d,1); compute=[math]::Round($k,1); vram=[int64]$b} } }
$g=$null; $q=& nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits 2>$null
if ($q) { $f=($q | Select-Object -First 1).Split(','); $g=[pscustomobject]@{util=[double]$f[0]; mem_used_mb=[double]$f[1]; mem_total_mb=[double]$f[2]} }
[pscustomobject]@{gpu=$g; processes=@($rows)} | ConvertTo-Json -Compress -Depth 4
"""


def parse_windows(text: str) -> Dict[str, Any]:
    """The PowerShell answer -> {gpu, processes}, processes sorted busiest first."""
    try:
        data = json.loads(str(text or "").strip() or "{}")
    except ValueError:
        return {"ok": False, "error": "the GPU counters could not be read"}
    procs = data.get("processes") or []
    if isinstance(procs, dict):
        procs = [procs]
    out = []
    for p in procs:
        if not isinstance(p, dict):
            continue
        try:
            out.append({"pid": int(p.get("pid") or 0), "name": str(p.get("name") or ""), "title": str(p.get("title") or "")[:120],
                        "three_d": float(p.get("three_d") or 0.0), "compute": float(p.get("compute") or 0.0),
                        "vram_gb": round(float(p.get("vram") or 0) / (1024 ** 3), 2)})
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda r: (max(r["three_d"], r["compute"]), r["vram_gb"]), reverse=True)
    gpu = data.get("gpu") if isinstance(data.get("gpu"), dict) else None
    return {"ok": True, "source": "windows counters", "gpu": gpu, "processes": out}


def parse_nvidia_apps(text: str) -> List[Dict[str, Any]]:
    """`nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader,nounits`."""
    out = []
    for line in str(text or "").splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        try:
            mb = float(parts[2])
        except ValueError:
            mb = 0.0
        name = re.split(r"[\\/]", parts[1])[-1]
        out.append({"pid": int(parts[0]), "name": re.sub(r"\.exe$", "", name, flags=re.I), "title": "", "three_d": 0.0,
                    "compute": 0.0, "vram_gb": round(mb / 1024.0, 2)})
    return sorted(out, key=lambda r: r["vram_gb"], reverse=True)


def parse_totals(text: str) -> Optional[Dict[str, float]]:
    """`nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits` (first card)."""
    for line in str(text or "").splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 3:
            try:
                return {"util": float(parts[0]), "mem_used_mb": float(parts[1]), "mem_total_mb": float(parts[2])}
            except ValueError:
                continue
    return None


def parse_running(text: str, names: List[str]) -> List[str]:
    """Which of `names` are running, from `tasklist /FO CSV /NH` (Windows) or `ps -A -o comm=` (elsewhere).
    Matched without ".exe" and case-insensitively; a name matches a process that starts with it ("godot" ->
    Godot_v4.3-stable_win64)."""
    want = [re.sub(r"\.exe$", "", str(n or "").strip(), flags=re.I).lower() for n in names if str(n or "").strip()]
    seen = set()
    for line in str(text or "").splitlines():
        first = line.split('","')[0].strip().strip('"') if line.startswith('"') else line.strip()
        first = re.split(r"[\\/]", first)[-1]
        seen.add(re.sub(r"\.exe$", "", first, flags=re.I).lower())
    return [n for n in dict.fromkeys(want) if any(p == n or p.startswith(n) for p in seen)]


def users(args: Optional[Dict[str, Any]] = None, run: Optional[Callable[..., str]] = None, backstop: Any = None) -> Dict[str, Any]:
    """Full: every program using the card (Windows counters, ~5-7 s). quick=true: the card's totals and which of
    `names` are running (well under a second) -- what a watcher polls between full looks. A `beat` (PLAN 10bd GW1: the
    service's courtesy loop saying it is alive) goes to the backstop (gpu_backstop.py), whose undelivered notes come
    back as `backstop`."""
    args = dict(args or {})
    notes = backstop.beat(args.pop("beat", None)) if backstop is not None else None
    try:
        out = _look(args, run)
    except BaseException:
        if notes:
            backstop.give_back(notes)
        raise
    if notes is not None and isinstance(out, dict):
        out = {**out, "beat": True}
        if notes:
            out["backstop"] = notes
    return out


def _look(args: Dict[str, Any], run: Optional[Callable[..., str]]) -> Dict[str, Any]:
    runner = run or (lambda argv, timeout: quiet_run(argv, capture_output=True, text=True, timeout=timeout, errors="replace").stdout)
    if args.get("quick"):
        names = [str(n) for n in (args.get("names") or [])][:20]
        out: Dict[str, Any] = {"ok": True, "quick": True, "gpu": None, "running": []}
        try:
            out["gpu"] = parse_totals(runner(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"], 15))
        except Exception:  # noqa: BLE001 -- no nvidia-smi is an answer: no totals
            pass
        if names:
            try:
                listing = runner(["tasklist", "/FO", "CSV", "/NH"], 15) if os.name == "nt" else runner(["ps", "-A", "-o", "comm="], 15)
                out["running"] = parse_running(listing, names)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"the process list could not be read: {exc}"[:200]}
        return out
    try:
        if os.name == "nt":
            return parse_windows(runner(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_SCRIPT], 30))
        text = runner(["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits"], 15)
        return {"ok": True, "source": "nvidia-smi", "gpu": None, "processes": parse_nvidia_apps(text)}
    except FileNotFoundError:
        return {"ok": False, "error": "no GPU tools on this machine (nvidia-smi not found)"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}
