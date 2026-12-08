"""fleet_beacon.py -- 11da: the fleet's eyes and voice on this machine (PLAN 10ag, built on the owner's go of 2026-10-02).

Zero-config, LAN only, nothing leaves the building. Two DNS-SD service types over mDNS:

  _openfist._tcp.local.        advertised by the machine that RUNS A STACK (no OPENFIST_FLEET_STACK in its env):
                               TXT name=<stack name>, front=<the HTTPS front a member joins through>,
                               ca_sha256=<fingerprint of the stack's own CA>, version=<agent build>
  _openfist-agent._tcp.local.  advertised by EVERY agent: TXT name, port, profile, version, stack=<joined stack or ''>

Multicast reaches only this LAN segment; nothing resolves on the internet; nothing is sent to any registry; there
is never a port scan -- a machine that is not advertising is simply not there. Where multicast is blocked, the
owner names the address (`install.py --join https://...`), the same word that is the access level everywhere else.

`fleet_browse` (host tool) listens for a few seconds and reports what it heard, as facts. The `zeroconf` package
(pure Python) is optional: without it the beacon says so once and the tool answers "no ears", never an error.
"""
import base64
import hashlib
import logging
import os
import platform
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

LOGGER = logging.getLogger("openfist.fleet")
STACK_TYPE = "_openfist._tcp.local."
AGENT_TYPE = "_openfist-agent._tcp.local."
BROWSE_SECONDS = 2.5
TOOLS = ("fleet_browse",)

try:  # optional: pure-Python mDNS/DNS-SD
    from zeroconf import ServiceBrowser, ServiceInfo, Zeroconf  # type: ignore
    HAVE_ZEROCONF = True
except Exception:  # pylint: disable=broad-except
    ServiceBrowser = ServiceInfo = Zeroconf = None  # type: ignore
    HAVE_ZEROCONF = False


def machine_name() -> str:
    return (os.getenv("OPENFIST_FLEET_NAME", "").strip() or socket.gethostname().split(".")[0] or "openfist")[:63]


def joined_stack() -> str:
    """The front URL of the stack this agent joined (a member), '' on the stack's own machine."""
    return os.getenv("OPENFIST_FLEET_STACK", "").strip()


def is_stack_machine() -> bool:
    return not joined_stack()


def lan_address() -> str:
    """The address this machine uses to reach the LAN (no packet is sent: UDP connect only picks the route)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return str(s.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


_MAC_RE = __import__("re").compile(r"\b([0-9a-f]{2}(?:[:-][0-9a-f]{2}){5})\b", __import__("re").I)


def mac_addresses(run: Any = None) -> List[str]:
    """C5 (11fj.28): this machine's wired/wireless MACs, the one carrying the LAN address first -- what the stack keeps at
    pairing so "wake <name>" can send the magic packet later. No packet is sent; nothing leaves the machine but the join."""
    from quiet_spawn import quiet_run   # 10aw: getmac through the one door (no console window, text read as UTF-8)
    run = run or (lambda argv: quiet_run(argv, capture_output=True, text=True, timeout=15).stdout)
    found: List[str] = []
    try:
        if os.name == "nt":
            text = run(["getmac", "/fo", "csv", "/nh", "/v"])
            lines = [ln for ln in text.splitlines() if "disconnected" not in ln.lower() and "media disconnected" not in ln.lower()]
        elif platform.system() == "Darwin":
            lines = run(["ifconfig"]).splitlines()
        else:
            lines = []
            for p in sorted(Path("/sys/class/net").glob("*/address")) if Path("/sys/class/net").is_dir() else []:
                if p.parent.name != "lo" and not p.parent.name.startswith(("docker", "veth", "br-", "virbr")):
                    lines.append(p.read_text().strip())
        for ln in lines:
            for m in _MAC_RE.finditer(ln):
                mac = m.group(1).lower().replace("-", ":")
                if mac not in found and mac != "00:00:00:00:00:00" and not mac.startswith("ff:ff"):
                    found.append(mac)
    except Exception:  # noqa: BLE001 -- no MAC is not a failed join
        pass
    return found[:4]


def front_url() -> str:
    """The HTTPS front a member joins through: the public name when there is one, else this machine's LAN address."""
    domain = os.getenv("OPENFIST_TLS_DOMAIN", "").strip().lower()
    port = os.getenv("OPENFIST_TLS_PORT", "8443").strip() or "8443"
    return f"https://{domain or lan_address()}:{port}/"


def ca_fingerprint(repo_root: Optional[Path] = None) -> str:
    """sha256 (hex) of the stack's own CA certificate in DER form, '' when there is none (a public certificate)."""
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parent.parent
    path = root / "tls" / "data" / "caddy" / "pki" / "authorities" / "local" / "root.crt"
    try:
        pem = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    return fingerprint_of_pem(pem)


def fingerprint_of_pem(pem: str) -> str:
    body = "".join(ln.strip() for ln in str(pem or "").splitlines() if ln and not ln.startswith("-----"))
    try:
        der = base64.b64decode(body)
    except Exception:  # pylint: disable=broad-except
        return ""
    return hashlib.sha256(der).hexdigest() if der else ""


def agent_version(source: Optional[Path] = None) -> str:
    """A short digest of the agent's own source: "behind" or "ahead" is a comparison of these, nothing else."""
    path = Path(source) if source else Path(__file__).resolve().parent / "host_control_main.py"
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except OSError:
        return "unknown"


def stack_properties() -> Dict[str, str]:
    return {"name": machine_name(), "front": front_url(), "ca_sha256": ca_fingerprint(), "version": agent_version(), "os": platform.system().lower()}


def agent_properties(port: int, profile: str) -> Dict[str, str]:
    return {"name": machine_name(), "port": str(int(port)), "profile": str(profile or ""), "version": agent_version(),
            "stack": joined_stack(), "os": platform.system().lower()}


def _txt(props: Dict[str, str]) -> Dict[bytes, bytes]:
    return {str(k).encode("utf-8"): str(v).encode("utf-8")[:250] for k, v in props.items()}


def _untxt(props: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for k, v in (props or {}).items():
        key = k.decode("utf-8", "replace") if isinstance(k, bytes) else str(k)
        val = v.decode("utf-8", "replace") if isinstance(v, bytes) else ("" if v is None else str(v))
        out[key] = val
    return out


class Beacon:
    """Advertises this agent (and the stack, on the stack's machine) for as long as the process lives."""

    def __init__(self) -> None:
        self._zc: Any = None
        self._infos: List[Any] = []
        self.started = False
        self.reason = ""

    def start_in_background(self, port: int, profile: str) -> threading.Thread:
        """From the agent's start-up hook: zeroconf's synchronous API refuses to run inside a live asyncio loop
        (EventLoopBlocked, seen live 2026-10-02), so the beacon starts and stops on its own thread."""
        t = threading.Thread(target=self.start, args=(int(port), str(profile)), name="openfist-fleet-beacon", daemon=True)
        t.start()
        return t

    def stop_in_background(self, wait_seconds: float = 3.0) -> None:
        t = threading.Thread(target=self.stop, name="openfist-fleet-beacon-stop", daemon=True)
        t.start()
        t.join(max(0.0, float(wait_seconds)))

    def start(self, port: int, profile: str) -> bool:
        if os.getenv("OPENFIST_FLEET_ADVERTISE", "true").strip().lower() in {"0", "false", "no", "off"}:
            self.reason = "OPENFIST_FLEET_ADVERTISE is off"
            return False
        if not HAVE_ZEROCONF:
            self.reason = "the zeroconf package is not installed (pip install zeroconf); this machine is invisible to the fleet"
            LOGGER.warning("fleet beacon off: %s", self.reason)
            return False
        try:
            addr = socket.inet_aton(lan_address())
            name = machine_name()
            self._zc = Zeroconf()
            self._infos = [ServiceInfo(AGENT_TYPE, f"{name}.{AGENT_TYPE}", addresses=[addr], port=int(port), properties=_txt(agent_properties(port, profile)), server=f"{name}.local.")]
            if is_stack_machine():
                self._infos.append(ServiceInfo(STACK_TYPE, f"{name}.{STACK_TYPE}", addresses=[addr], port=int(os.getenv("OPENFIST_TLS_PORT", "8443") or 8443),
                                               properties=_txt(stack_properties()), server=f"{name}.local."))
            for info in self._infos:
                self._zc.register_service(info, allow_name_change=True)
            self.started = True
            LOGGER.info("fleet beacon: advertising %s as %s%s", name, AGENT_TYPE, " and " + STACK_TYPE if is_stack_machine() else "")
            return True
        except Exception as exc:  # pylint: disable=broad-except
            self.reason = f"{exc.__class__.__name__}: {exc}"
            LOGGER.warning("fleet beacon failed to start: %s", self.reason)
            return False

    def stop(self) -> None:
        if self._zc is not None:
            try:
                for info in self._infos:
                    self._zc.unregister_service(info)
                self._zc.close()
            except Exception:  # pylint: disable=broad-except
                pass
        self._zc, self._infos, self.started = None, [], False


BEACON = Beacon()


class _Collector:
    """A zeroconf listener that resolves every service it hears into a plain dict."""

    def __init__(self, zc: Any) -> None:
        self.zc = zc
        self.found: Dict[str, Dict[str, Any]] = {}
        self.lock = threading.Lock()

    def add_service(self, zc: Any, type_: str, name: str) -> None:
        try:
            info = zc.get_service_info(type_, name, timeout=1500)
        except Exception:  # pylint: disable=broad-except
            info = None
        if info is None:
            return
        try:
            addrs = [socket.inet_ntoa(a) for a in (info.addresses or [])]
        except Exception:  # pylint: disable=broad-except
            addrs = []
        with self.lock:
            self.found[f"{type_}|{name}"] = {**_untxt(getattr(info, "properties", {}) or {}), "type": "stack" if type_ == STACK_TYPE else "agent",
                                              "service": name, "addresses": addrs, "port": int(info.port or 0)}

    def update_service(self, zc: Any, type_: str, name: str) -> None:
        self.add_service(zc, type_, name)

    def remove_service(self, zc: Any, type_: str, name: str) -> None:
        with self.lock:
            self.found.pop(f"{type_}|{name}", None)


def browse(seconds: float = BROWSE_SECONDS) -> Dict[str, Any]:
    """What this LAN segment advertises right now: {"ok", "stacks": [...], "agents": [...], "listened_seconds"}."""
    if not HAVE_ZEROCONF:
        return {"ok": False, "stacks": [], "agents": [], "detail": "the zeroconf package is not installed on this host; no ears for the fleet"}
    zc = Zeroconf()
    coll = _Collector(zc)
    try:
        browsers = [ServiceBrowser(zc, STACK_TYPE, coll), ServiceBrowser(zc, AGENT_TYPE, coll)]
        time.sleep(max(0.5, float(seconds)))
        for b in browsers:
            try:
                b.cancel()
            except Exception:  # pylint: disable=broad-except
                pass
    finally:
        zc.close()
    with coll.lock:
        rows = sorted(coll.found.values(), key=_by_name)
    return {"ok": True, "stacks": [r for r in rows if r["type"] == "stack"], "agents": [r for r in rows if r["type"] == "agent"], "listened_seconds": float(seconds)}


def _by_name(row: Dict[str, Any]) -> str:
    return str(row.get("name") or row.get("service") or "")


def handle(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool == "fleet_browse":
        secs = float((args or {}).get("seconds") or BROWSE_SECONDS)
        out = browse(min(10.0, max(0.5, secs)))
        out["this_machine"] = {"name": machine_name(), "address": lan_address(), "stack": joined_stack(), "advertising": BEACON.started, "beacon": BEACON.reason}
        return out
    raise ValueError(f"unknown fleet tool {tool}")
