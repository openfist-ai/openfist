"""gpu_backstop.py -- PLAN 10bd GW1 (REQUIREMENTS 11gb): the host agent is the game check's backstop.

On 2026-12-10 the service's game check (its GPU courtesy loop, `gpu_courtesy.py`) stopped calling this agent two minutes
after it had lent the card to a game, and stayed silent for almost three hours -- through a service rebuild and an agent
restart -- while the owner played; the model went back on the card and the game slowed to a crawl until he stopped the
stack. Why the loop stopped went with the containers' logs. This agent sees the checks arrive, so it is the backstop:

  * every call the courtesy loop makes carries a beat (`gpu_users` with `beat`: the courtesy on or off, lent by itself or
    by the owner's hand, its poll interval, the programs he named, the 3D threshold); only the master key's beats count;
  * when none has come for two minutes (or three of the loop's intervals, whichever is longer) and a model is on the
    card (Ollama's /api/ps on this PC's own address) while one of his programs is using it (a program he named, or the
    service's own rule on Windows' counters: `owner_apps`, the same rule as `gpu_courtesy.owner_apps`), it unloads every
    model itself (keep_alive 0, the same address: no new outbound path) and logs a line;
  * the next beat that arrives takes the note back to the service, which writes the ledger line and lends the card.

Inert when OPENFIST_GPU_BACKSTOP is off (read fresh at each look), when no beat has ever arrived (this agent serves no
stack: a staging agent keeps its own state file and gets none), when the last beat said the courtesy is off ("keep your
model loaded") or that the owner lent the card by hand ("free the GPU"), and when nothing is loaded.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import vm_cache

WINDOW_SECONDS = 120.0          # silence that counts as "the game check stopped" (at least three of its intervals)
TICK_SECONDS = 20.0
FULL_EVERY_SECONDS = 60.0       # Windows' per-process counters cost a 5-7 s PowerShell: at most once a minute
BUSY_UTIL = 15.0                # gpu_courtesy.BUSY_UTIL: below this the card is quiet, no full look
APP_VRAM_GB = 1.5               # gpu_courtesy.APP_VRAM_GB / APP_VRAM_3D: holding memory while drawing is a program in use
APP_VRAM_3D = 5.0
SAVE_EVERY_SECONDS = 300.0      # a beat every 20 s is kept in memory; the file is written on a change, a note, or this often
MAX_NOTES = 20
OFF = {"0", "off", "false", "no"}
# Never the owner's program: the service's list (gpu_courtesy.IGNORE). tests/test_gw1_gpu_backstop.py holds the two equal.
IGNORE = frozenset({
    "system", "idle", "csrss", "dwm", "explorer", "searchhost", "searchapp", "startmenuexperiencehost", "shellexperiencehost",
    "textinputhost", "applicationframehost", "lockapp", "widgets", "taskmgr", "systemsettings", "rundll32",
    "vmwp", "vmmem", "vmmemwsl", "wslhost", "wslservice", "com.docker.backend", "docker desktop", "ollama", "ollama app",
    "ollama_llama_server", "llama-server", "python", "pythonw",
    "nvcontainer", "nvidia share", "nvidia overlay", "nvsphelper64", "nvidia app", "radeonsoftware", "amdrsserv",
    "chrome", "msedge", "msedgewebview2", "firefox", "brave", "opera", "duckduckgo", "duckduckgo.webview", "chromium",
    "headless_shell",
})


def _bare(name: Any) -> str:
    return re.sub(r"\.exe$", "", str(name or "").strip(), flags=re.I)


def _num(value: Any, default: float, low: float, high: float) -> float:
    try:
        return min(high, max(low, float(value)))
    except (TypeError, ValueError):
        return default


def owner_apps(processes: List[Dict[str, Any]], named: List[str], pct: float) -> List[Dict[str, Any]]:
    """The owner's programs that should have the card (gpu_courtesy.owner_apps, the same rule): busy on the 3D or compute
    engine, holding memory while drawing, or named by him. Never Windows' own, the model's holders, or an unnamed browser."""
    wanted = [_bare(n).lower() for n in named]
    out = []
    for p in processes or []:
        name = _bare(p.get("name") or "")
        low = name.lower()
        if not name:
            continue
        is_named = any(low == w or low.startswith(w) for w in wanted if w)
        if low in IGNORE and not is_named:
            continue
        d, c, gb = float(p.get("three_d") or 0), float(p.get("compute") or 0), float(p.get("vram_gb") or 0)
        if is_named or d >= pct or c >= pct or (gb >= APP_VRAM_GB and d >= APP_VRAM_3D):
            out.append({**p, "name": name})
    return out


def _utc(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Backstop:
    def __init__(self) -> None:
        self.path: Optional[Path] = None
        self.env: Callable[..., str] = lambda name, default="": os.getenv(name, default)
        self.users: Callable[[Dict[str, Any]], Dict[str, Any]] = lambda args: {"ok": False, "error": "not bound"}
        self.ps: Callable[[], Optional[List[str]]] = self._ps
        self.unload: Callable[[List[str]], Tuple[List[str], List[str]]] = self._unload
        self.log: Callable[[str], None] = lambda line: print(f"[gpu-backstop] {line}", flush=True)
        self.clock: Callable[[], float] = time.time
        self.boot = time.time()
        self.lock = threading.Lock()
        self.state: Dict[str, Any] = {}
        self.saved_at = 0.0
        self.last_full = 0.0
        self.last = ""
        self._thread: Optional[threading.Thread] = None
        self._error_at = 0.0
        self.cache: Any = vm_cache.VM_CACHE     # 10bd GW5 part 2: the VM's file cache, given back while the card is lent
        self.cache_last = ""

    def bind(self, state_path: Optional[Path], *, env: Optional[Callable[..., str]] = None,
             users: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None, ps: Optional[Callable[[], Optional[List[str]]]] = None,
             unload: Optional[Callable[[List[str]], Tuple[List[str], List[str]]]] = None, log: Optional[Callable[[str], None]] = None,
             clock: Optional[Callable[[], float]] = None) -> "Backstop":
        """At start-up (and in tests, with fakes): where the state file lives and how to look, list and unload."""
        self.path = Path(state_path) if state_path else None
        for name, value in (("env", env), ("users", users), ("ps", ps), ("unload", unload), ("log", log), ("clock", clock)):
            if value is not None:
                setattr(self, name, value)
        self.boot = self.clock()
        self.state = self._load()
        self.saved_at, self.last_full = 0.0, 0.0
        return self

    # ------------------------------------------------------------------ the state file (survives an agent restart)
    def _load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8")) if self.path and self.path.is_file() else {}
        except (OSError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.state), encoding="utf-8")
            os.replace(str(tmp), str(self.path))
            self.saved_at = self.clock()
        except OSError:
            pass

    # ------------------------------------------------------------------ the beat
    def beat(self, beat: Any) -> Optional[List[Dict[str, Any]]]:
        """The courtesy loop's beat: noted, and the backstop's undelivered notes handed back (None = not a beat)."""
        if not isinstance(beat, dict):
            return None
        now = self.clock()
        new = {"courtesy": "off" if str(beat.get("courtesy") or "").lower() == "off" else "on",
               "lent": str(beat.get("lent") or "") if str(beat.get("lent") or "") in ("auto", "manual") else "",
               "every": _num(beat.get("every"), 20.0, 5.0, 3600.0),
               "names": [str(n)[:80] for n in (beat.get("names") or []) if str(n).strip()][:20] if isinstance(beat.get("names"), list) else [],
               "pct": _num(beat.get("pct"), 25.0, 1.0, 100.0)}
        with self.lock:
            notes = list(self.state.get("notes") or [])
            changed = any(self.state.get(k) != v for k, v in new.items())
            self.state = {**new, "at": now, "notes": []}
            if notes or changed or now - self.saved_at >= SAVE_EVERY_SECONDS:
                self._save()
        return notes

    def give_back(self, notes: List[Dict[str, Any]]) -> None:
        """A look that failed after its beat took the notes: they wait for the next beat."""
        if notes:
            with self.lock:
                self.state["notes"] = (list(notes) + list(self.state.get("notes") or []))[-MAX_NOTES:]
                self._save()

    def status(self) -> Dict[str, Any]:
        """PLAN 10bd GW2: what this agent last heard from the game check, for /health and `openfist_client check`.
        none = no stack has ever beaten here; waiting = the agent restarted and the loop has not beaten yet (a window)."""
        now = self.clock()
        with self.lock:
            st = dict(self.state)
        backstop = "on" if self.enabled() else "off"
        if not st.get("at"):
            return {"state": "none", "backstop": backstop}
        at = float(st.get("at") or 0.0)
        window = max(WINDOW_SECONDS, 3.0 * _num(st.get("every"), 20.0, 5.0, 3600.0))
        if st.get("courtesy") != "on":
            state = "off"
        elif now - at < window:
            state = "ok"
        elif at < self.boot and now - self.boot < window:
            state = "waiting"
        else:
            state = "stale"
        return {"state": state, "beat_s": int(now - at), "window_s": int(window), "courtesy": st.get("courtesy"),
                "lent": st.get("lent") or "", "backstop": backstop, "last": self.last,
                "notes_waiting": len(st.get("notes") or []), "vm_cache": self.cache_last}

    # ------------------------------------------------------------------ the look
    def enabled(self) -> bool:
        return str(self.env("OPENFIST_GPU_BACKSTOP", "on") or "on").strip().lower() not in OFF

    def _give_back_cache(self) -> None:
        """GW5 part 2: while the last FRESH beat says the card is lent (by the check or by his hand), the Docker VM's file
        cache goes back to Windows (vm_cache: at most every 5 minutes, a log line). A stale beat proves nothing."""
        with self.lock:
            st = dict(self.state)
        window = max(WINDOW_SECONDS, 3.0 * _num(st.get("every"), 20.0, 5.0, 3600.0))
        lent = (st.get("courtesy") == "on" and st.get("lent") in ("auto", "manual")
                and self.clock() - float(st.get("at") or 0.0) < window)
        try:
            self.cache_last = self.cache.maybe_drop(lent)
        except Exception as exc:  # noqa: BLE001 -- the cache never stops the backstop's own look
            self.cache_last = f"failed: {exc}"[:200]

    def tick(self) -> str:
        """One look. Returns what it decided, in a word or two (for the tests and the log)."""
        self._give_back_cache()
        now = self.clock()
        if not self.enabled():
            return "off"
        with self.lock:
            st = dict(self.state)
        if not st.get("at"):
            return "no beat yet"
        if st.get("courtesy") != "on":
            return "courtesy off"
        if st.get("lent") == "manual":
            return "lent by hand"
        window = max(WINDOW_SECONDS, 3.0 * _num(st.get("every"), 20.0, 5.0, 3600.0))
        silent = now - max(float(st.get("at") or 0.0), self.boot)     # after a restart the loop gets a full window first
        if silent < window:
            return "fresh"
        models = self.ps()
        if models is None:
            return "no model runtime"
        if not models:
            return "nothing loaded"
        apps = self._his_programs(st, now)
        if apps is None:
            return "could not look"
        if not apps:
            return "card free"
        asked, left = self.unload(models)
        names = list(dict.fromkeys(str(a.get("name") or "") for a in apps if a.get("name")))[:3]
        summary = (f"No game check from the service for {int(silent)} s while {', '.join(names)} used the card: unloaded "
                   + (", ".join(asked) or "nothing") + (f"; still loaded: {', '.join(left)}" if left else "") + ".")
        note = {"at": _utc(now), "apps": names, "unloaded": asked, "left": left, "silent_s": int(silent), "summary": summary[:300]}
        with self.lock:
            self.state["notes"] = (list(self.state.get("notes") or []) + [note])[-MAX_NOTES:]
            self._save()
        self.log(summary)
        return "unloaded"

    def _his_programs(self, st: Dict[str, Any], now: float) -> Optional[List[Dict[str, Any]]]:
        names = list(st.get("names") or [])
        q = self.users({"quick": True, "names": names})
        if not isinstance(q, dict) or not q.get("ok"):
            return None
        if q.get("running"):
            return [{"name": str(n)} for n in q["running"]]
        util = (q.get("gpu") or {}).get("util") if isinstance(q.get("gpu"), dict) else None
        if isinstance(util, (int, float)) and util < BUSY_UTIL:
            return []
        if now - self.last_full < FULL_EVERY_SECONDS:
            return []
        self.last_full = now
        full = self.users({})
        if not isinstance(full, dict) or not full.get("ok"):
            return None
        return owner_apps(list(full.get("processes") or []), names, _num(st.get("pct"), 25.0, 1.0, 100.0))

    # ------------------------------------------------------------------ Ollama, on this PC's own address
    def _base(self) -> str:
        return f"http://127.0.0.1:{self.env('OLLAMA_PORT', '11434') or '11434'}"

    def _ps(self) -> Optional[List[str]]:
        try:
            with urllib.request.urlopen(self._base() + "/api/ps", timeout=5) as r:
                data = json.loads(r.read().decode("utf-8", "replace") or "{}")
        except Exception:  # noqa: BLE001 -- no runtime answering holds nothing this agent can free
            return None
        return [str(m.get("model") or m.get("name") or "") for m in (data.get("models") or []) if isinstance(m, dict) and (m.get("model") or m.get("name"))]

    def _unload(self, names: List[str]) -> Tuple[List[str], List[str]]:
        """Every model off the card (keep_alive 0, as gpu_courtesy.unload_all does), confirmed by /api/ps for up to 20 s."""
        for n in names:
            body = json.dumps({"model": n, "keep_alive": 0}).encode("utf-8")
            req = urllib.request.Request(self._base() + "/api/generate", data=body, headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    r.read()
            except Exception:  # noqa: BLE001 -- what stays loaded is reported below
                pass
        left = list(names)
        deadline = time.monotonic() + 20.0
        while left and time.monotonic() < deadline:
            now = self._ps()
            left = [] if now is None else now
            if left:
                time.sleep(0.5)
        return list(names), left

    # ------------------------------------------------------------------ the loop
    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.last = self.tick()
            except Exception as exc:  # noqa: BLE001 -- the backstop never takes the agent down; one line per 10 minutes
                if self.clock() - self._error_at > 600:
                    self._error_at = self.clock()
                    self.log(f"look failed: {exc}"[:300])
            stop.wait(TICK_SECONDS)

    def start_in_background(self, stop: threading.Event) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self.run_forever, args=(stop,), name="openfist-gpu-backstop", daemon=True)
            self._thread.start()


BACKSTOP = Backstop()
