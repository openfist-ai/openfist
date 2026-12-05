"""gpu_any.py -- 11fh (REQUIREMENTS 11fj.13): the card's memory read without assuming NVIDIA.

`gpu_status` asked nvidia-smi and nothing else, so on an AMD or Intel card, or a Mac, the VRAM broker and "will it fit"
saw no GPU at all. Each reader answers the same shape -- {name, total_mb, used_mb, free_mb, vendor, source} -- and the
first that answers wins, in this order:

  nvidia-smi                      NVIDIA, any OS
  rocm-smi --showmeminfo vram     AMD on Linux (ROCm)
  Windows' own GPU counters       any vendor on Windows: dedicated memory in use per adapter (\\GPU Adapter Memory),
                                  the card's size from the display driver's registry key (HardwareInformation.qwMemorySize,
                                  the 64-bit one; Win32_VideoController.AdapterRAM stops at 4 GB)
  Apple silicon                   unified memory: Metal may use about 75 % of RAM (macOS's own working-set limit for
                                  the GPU); what is free is RAM's free pages
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from typing import Any, Callable, Dict, List, Optional

Run = Callable[[List[str], float], str]

_WIN_PS = r"""
$ErrorActionPreference='SilentlyContinue'
$used=@{}
foreach ($x in (Get-Counter '\GPU Adapter Memory(*)\Dedicated Usage').CounterSamples) { if ($x.InstanceName -match 'luid_(0x[0-9a-f]+_0x[0-9a-f]+)') { $used[$matches[1]] = [double]$used[$matches[1]] + [double]$x.CookedValue } }
$cards=@()
$base='HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}'
foreach ($k in Get-ChildItem $base) { $p=Get-ItemProperty $k.PSPath
  if ($p.DriverDesc) { $size=$p.'HardwareInformation.qwMemorySize'; if (-not $size) { $size=$p.'HardwareInformation.MemorySize' }
    if ($size -is [byte[]]) { $size=[BitConverter]::ToUInt64(($size + (,0 * 8))[0..7], 0) }
    $cards += [pscustomobject]@{name=[string]$p.DriverDesc; vendor=[string]$p.ProviderName; total=[double]$size} } }
[pscustomobject]@{cards=@($cards); used=@($used.Values)} | ConvertTo-Json -Compress -Depth 4
"""


def _vendor(name: str) -> str:
    n = name.lower()
    for v in ("nvidia", "amd", "radeon", "intel", "apple"):
        if v in n:
            return "amd" if v == "radeon" else v
    return "unknown"


def parse_nvidia(text: str) -> List[Dict[str, Any]]:
    out = []
    for line in str(text or "").strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 4:
            try:
                out.append({"name": parts[0], "total_mb": int(parts[1]), "used_mb": int(parts[2]), "free_mb": int(parts[3]),
                            "vendor": "nvidia", "source": "nvidia-smi"})
            except ValueError:
                continue
    return out


def parse_rocm(text: str) -> List[Dict[str, Any]]:
    """`rocm-smi --showmeminfo vram --json`: {"card0": {"VRAM Total Memory (B)": "...", "VRAM Total Used Memory (B)": "..."}}"""
    try:
        data = json.loads(str(text or "") or "{}")
    except ValueError:
        return []
    out = []
    for card, v in sorted(data.items()):
        if not isinstance(v, dict):
            continue
        total = next((int(x) for k, x in v.items() if "total memory" in k.lower() and str(x).isdigit()), 0)
        used = next((int(x) for k, x in v.items() if "used" in k.lower() and str(x).isdigit()), 0)
        if total:
            mb = 1024 * 1024
            out.append({"name": f"AMD GPU ({card})", "total_mb": total // mb, "used_mb": used // mb, "free_mb": (total - used) // mb,
                        "vendor": "amd", "source": "rocm-smi"})
    return out


def parse_windows(text: str) -> List[Dict[str, Any]]:
    """The biggest discrete card the registry names, with the dedicated memory the counters say is in use."""
    try:
        data = json.loads(str(text or "").strip() or "{}")
    except ValueError:
        return []
    cards = data.get("cards") or []
    cards = [cards] if isinstance(cards, dict) else cards
    used = data.get("used") or []
    used = [used] if not isinstance(used, list) else used
    real = [c for c in cards if isinstance(c, dict) and float(c.get("total") or 0) >= 512 * 1024 * 1024
            and "basic" not in str(c.get("name", "")).lower() and "virtual" not in str(c.get("name", "")).lower()]
    if not real:
        return []
    card = max(real, key=lambda c: float(c.get("total") or 0))
    mb = 1024 * 1024
    total = int(float(card["total"]) // mb)
    in_use = int(max([float(u or 0) for u in used] or [0]) // mb)       # the busiest adapter is the discrete card
    return [{"name": str(card.get("name")), "total_mb": total, "used_mb": in_use, "free_mb": max(0, total - in_use),
             "vendor": _vendor(str(card.get("name")) + " " + str(card.get("vendor"))), "source": "windows counters"}]


def parse_apple(memsize: str, vm_stat: str, chip: str = "") -> List[Dict[str, Any]]:
    """Unified memory: Metal's working set is about 75 % of RAM; free = the free + inactive pages (vm_stat)."""
    try:
        ram = int(str(memsize).strip())
    except ValueError:
        return []
    page = 16384
    m = re.search(r"page size of (\d+) bytes", vm_stat or "")
    if m:
        page = int(m.group(1))
    pages = 0
    for label in ("Pages free", "Pages inactive", "Pages speculative"):
        mm = re.search(label + r":\s+(\d+)", vm_stat or "")
        if mm:
            pages += int(mm.group(1))
    mb = 1024 * 1024
    total = int(ram * 0.75) // mb
    free = min(total, (pages * page) // mb)
    return [{"name": chip or "Apple GPU (unified memory)", "total_mb": total, "used_mb": max(0, total - free), "free_mb": free,
             "vendor": "apple", "source": "macOS unified memory"}]


def read(run: Run) -> Dict[str, Any]:
    """The first reader that answers; {"ok": False, ...} when none does."""
    tried = []
    if shutil.which("nvidia-smi"):
        try:
            g = parse_nvidia(run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free", "--format=csv,noheader,nounits"], 20))
            if g:
                return {"ok": True, "gpus": g}
        except Exception as exc:  # noqa: BLE001
            tried.append(f"nvidia-smi: {exc}")
    if shutil.which("rocm-smi"):
        try:
            g = parse_rocm(run(["rocm-smi", "--showmeminfo", "vram", "--json"], 20))
            if g:
                return {"ok": True, "gpus": g}
        except Exception as exc:  # noqa: BLE001
            tried.append(f"rocm-smi: {exc}")
    if os.name == "nt":
        try:
            g = parse_windows(run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _WIN_PS], 30))
            if g:
                return {"ok": True, "gpus": g}
        except Exception as exc:  # noqa: BLE001
            tried.append(f"windows counters: {exc}")
    if sys.platform == "darwin":
        try:
            chip = run(["sysctl", "-n", "machdep.cpu.brand_string"], 10).strip()
            g = parse_apple(run(["sysctl", "-n", "hw.memsize"], 10), run(["vm_stat"], 10), chip)
            if g:
                return {"ok": True, "gpus": g}
        except Exception as exc:  # noqa: BLE001
            tried.append(f"macOS: {exc}")
    return {"ok": False, "error": "no GPU reader answered on this machine" + (f" ({'; '.join(tried)})" if tried else "")}
