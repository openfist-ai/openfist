"""pc_devices.py -- 10bm NL1 (REQUIREMENTS 11gk): the devices of this PC, as one read-only typed tool.

The owner, 2026-12-25, asked "List out the devices on this computer" and was told to open Device Manager. `pc_devices`
answers it from the PC: the machine itself (maker, processor, memory), then graphics, monitors, disks, network, audio,
cameras, input, Bluetooth, printers and what is plugged in by USB.

A raw Windows listing is about 300 entries, most of them Windows' own plumbing (root hubs, print queues, "HID-compliant
consumer control device"). `from_windows` keeps what a person would call a device, says each name once, and counts the
rest in `plumbing`, so nothing is hidden silently. Windows asks CIM; macOS asks system_profiler; Linux asks lspci, lsusb
and lsblk. Nothing the caller sends reaches a shell: `kind` is one of a fixed list.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from typing import Any, Dict, Iterable, List, Literal, Tuple

import tool_specs
from job_tools import ToolError
from pc_admin import _run, ps_json

LABELS: Dict[str, str] = {
    "computer": "Computer", "graphics": "Graphics", "monitor": "Monitors", "disk": "Disks", "network": "Network",
    "audio": "Audio", "camera": "Cameras and scanners", "input": "Keyboards, mice and controllers", "bluetooth": "Bluetooth",
    "printer": "Printers", "usb": "USB",
}
Kind = Literal["all", "computer", "graphics", "monitor", "disk", "network", "audio", "camera", "input", "bluetooth", "printer", "usb"]
Groups = Dict[str, List[str]]

_CLASS_KIND = {"display": "graphics", "monitor": "monitor", "audioendpoint": "audio", "camera": "camera", "image": "camera",
               "keyboard": "input", "mouse": "input", "xnacomposite": "input", "xboxcomposite": "input"}
# Windows' own names for a part of a device, never the name of the device.
_PLUMBING = re.compile(r"^(?:usb (?:composite|input) device|generic (?:superspeed )?usb hub|.*\broot hub\b.*|.*host controller.*|"
                       r"unknown usb device.*|microsoft .*(?:enumerator|service|proxy).*)$", re.I)

_WINDOWS = (
    "$pc = Get-CimInstance Win32_ComputerSystem; "
    "[pscustomobject]@{ "
    "maker = $pc.Manufacturer; model = $pc.Model; memory = [int64]$pc.TotalPhysicalMemory; "
    "cpu = @(Get-CimInstance Win32_Processor | ForEach-Object { $_.Name }); "
    "disks = @(Get-CimInstance Win32_DiskDrive | ForEach-Object { [pscustomobject]@{ name = $_.Model; size = [int64]$_.Size } }); "
    "net = @(Get-CimInstance Win32_NetworkAdapter -Filter 'PhysicalAdapter=TRUE' | ForEach-Object { [pscustomobject]@{ name = $_.Name; on = ($_.NetConnectionStatus -eq 2) } }); "
    "printers = @(Get-CimInstance Win32_Printer | ForEach-Object { $_.Name }); "
    # 45 = "not connected now": a phone or a drive that was plugged in once is not on this PC today
    "pnp = @(Get-CimInstance Win32_PnPEntity -Filter 'ConfigManagerErrorCode<>45' | ForEach-Object { "
    "[pscustomobject]@{ name = $_.Name; cls = $_.PNPClass; id = $_.PNPDeviceID; err = [int]$_.ConfigManagerErrorCode } }) }"
)


def size_text(n: Any) -> str:
    """1000202273280 -> '1 TB': disks are sold in thousands."""
    try:
        gb = float(n or 0) / 1e9
    except (TypeError, ValueError):
        return ""
    return "" if gb <= 0 else f"{gb / 1000:.1f}".rstrip("0").rstrip(".") + " TB" if gb >= 1000 else f"{gb:.0f} GB"


def _once(names: Iterable[Any]) -> List[str]:
    """Each name once, in order, with how many there are: two equal monitors are two monitors."""
    count: Dict[str, int] = {}
    for raw in names:
        name = re.sub(r"\s+", " ", str(raw or "")).strip()
        if name:
            count[name] = count.get(name, 0) + 1
    return [f"{n} (x{c})" if c > 1 else n for n, c in count.items()]


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else [] if value in (None, "") else [value]


def from_windows(raw: Dict[str, Any]) -> Tuple[Groups, List[str], int]:
    """(the devices by kind, the ones Windows reports a problem with, how many entries were Windows' own plumbing)."""
    named: Dict[str, List[Any]] = {k: [] for k in LABELS}
    named["computer"] = [" ".join(str(raw.get(k) or "").strip() for k in ("maker", "model")), *_list(raw.get("cpu"))]
    if raw.get("memory"):
        named["computer"].append(f"{float(raw['memory']) / 2 ** 30:.0f} GB memory")
    named["disk"] = [f"{d.get('name')} ({size_text(d.get('size'))})" if size_text(d.get("size")) else d.get("name") for d in _list(raw.get("disks"))]
    named["network"] = [f"{n.get('name')} (connected)" if n.get("on") else n.get("name") for n in _list(raw.get("net"))]
    named["printer"] = _list(raw.get("printers"))
    problems: List[str] = []
    plumbing = 0
    known = {str(d.get("name") or "").lower() for d in _list(raw.get("disks")) + _list(raw.get("net"))}
    for e in _list(raw.get("pnp")):
        name, cls, dev = str(e.get("name") or "").strip(), str(e.get("cls") or "").lower(), str(e.get("id") or "").upper()
        if e.get("err"):
            problems.append(name or dev)
        kind = _CLASS_KIND.get(cls, "")
        if not kind and re.match(r"BTH(?:ENUM|LE)\\DEV_", dev):
            kind = "bluetooth"
        if not kind and cls == "hidclass" and re.search(r"game controller|xinput", name, re.I):
            kind = "input"
        if not kind and dev.startswith("USB\\"):
            kind = "usb"
        if not name or not kind or _PLUMBING.match(name) or name.lower() in known:
            plumbing += 1
        else:
            named[kind].append(name)
    elsewhere = {str(n).lower() for k, ns in named.items() if k != "usb" for n in ns}
    named["usb"] = [n for n in named["usb"] if str(n).lower() not in elsewhere]
    return {k: _once(v) for k, v in named.items()}, _once(problems), plumbing


_MAC = {"SPHardwareDataType": "computer", "SPDisplaysDataType": "graphics", "SPNVMeDataType": "disk", "SPSerialATADataType": "disk",
        "SPNetworkDataType": "network", "SPAudioDataType": "audio", "SPCameraDataType": "camera", "SPBluetoothDataType": "bluetooth",
        "SPPrintersDataType": "printer", "SPUSBDataType": "usb"}


def from_mac(raw: Dict[str, Any]) -> Groups:
    """system_profiler -json: a tree of `_name` with `_items` under it; a graphics card lists its monitors."""
    named: Dict[str, List[Any]] = {k: [] for k in LABELS}

    def walk(items: Any, kind: str) -> None:
        for it in _list(items):
            if not isinstance(it, dict):
                continue
            under = _list(it.get("_items"))
            if kind == "computer":
                named[kind] += [it.get("machine_name"), it.get("chip_type") or it.get("cpu_type"), it.get("physical_memory")]
            elif kind == "bluetooth":
                named[kind] += [n for d in _list(it.get("device_connected")) if isinstance(d, dict) for n in d]
            elif not (under and kind in ("usb", "audio", "disk")):      # a bus or a controller holds devices, it is not one
                named[kind].append(it.get("sppci_model") or it.get("_name"))
            walk(under, kind)
            walk(it.get("spdisplays_ndrvs"), "monitor")
    for key, kind in _MAC.items():
        walk(raw.get(key), kind)
    return {k: _once(v) for k, v in named.items()}


def from_linux(lspci: str, lsusb: str, lsblk: str, cpuinfo: str, meminfo: str) -> Groups:
    named: Dict[str, List[Any]] = {k: [] for k in LABELS}
    cpu = re.search(r"^model name\s*:\s*(.+)$", cpuinfo or "", re.M)
    mem = re.search(r"^MemTotal:\s*(\d+)", meminfo or "", re.M)
    named["computer"] = [cpu.group(1) if cpu else "", f"{int(mem.group(1)) / 2 ** 20:.0f} GB memory" if mem else ""]
    for ln in (lspci or "").splitlines():
        m = re.match(r"^\S+\s+([^:]+):\s+(.+)$", ln)
        if not m:
            continue
        for word, kind in (("vga", "graphics"), ("3d", "graphics"), ("display", "graphics"), ("network", "network"), ("ethernet", "network"), ("audio", "audio")):
            if word in m.group(1).lower():
                named[kind].append(m.group(2))
                break
    named["usb"] = [m.group(1) for m in re.finditer(r"\bID [0-9a-f]{4}:[0-9a-f]{4}\s+(.+)$", lsusb or "", re.M) if not _PLUMBING.match(m.group(1).strip())]
    try:
        named["disk"] = [f"{str(d.get('model') or d.get('name')).strip()} ({d.get('size')})" for d in json.loads(lsblk or "{}").get("blockdevices", [])
                         if d.get("type", "disk") == "disk"]
    except ValueError:
        pass
    return {k: _once(v) for k, v in named.items()}


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _out(argv: List[str]) -> str:
    return _run(argv, timeout=60)[1] if shutil.which(argv[0]) else ""


def look() -> Tuple[Groups, List[str], int]:
    if sys.platform.startswith("win"):
        rows = ps_json(_WINDOWS, timeout=60)
        if not rows:
            raise ToolError(502, "Windows returned no device list")
        return from_windows(rows[0])
    if sys.platform == "darwin":
        code, out, err = _run(["system_profiler", "-json", *_MAC], timeout=90)
        if code != 0:
            raise ToolError(502, (err or "system_profiler failed").strip()[:300])
        return from_mac(json.loads(out)), [], 0
    return from_linux(_out(["lspci"]), _out(["lsusb"]), _out(["lsblk", "-J", "-d", "-o", "NAME,MODEL,SIZE,TYPE"]),
                      _read("/proc/cpuinfo"), _read("/proc/meminfo")), [], 0


class PcDevicesArgs(tool_specs.ToolArgs):
    kind: Kind = "all"


@tool_specs.register("pc_devices", PcDevicesArgs, "The devices of this PC by kind: the computer, graphics, monitors, disks, network, audio, "
                     "cameras, input, Bluetooth, printers, USB; and any device reporting a problem.", group="pc", read_only=True)
def pc_devices(a: PcDevicesArgs) -> Dict[str, Any]:
    groups, problems, plumbing = look()
    shown = [{"kind": k, "label": LABELS[k], "devices": v} for k, v in groups.items() if v and a.kind in ("all", k)]
    return {"ok": True, "kind": a.kind, "count": sum(len(g["devices"]) for g in shown), "groups": shown,
            "problems": problems if a.kind == "all" else [], "plumbing": plumbing}
