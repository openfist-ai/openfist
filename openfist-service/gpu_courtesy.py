"""gpu_courtesy.py -- 11dv: OpenFist is a guest on the owner's graphics card (PLAN 10ak, pilot P4).

The owner, 2026-10-30: "running openfist pegs my GPU. Running a modern high performance video game + openfist = ~14-15 fps"
(the game was ArmaReforgerWorkbenchSteamDiag.exe). Measured that minute: OpenFist's compute was under 1 % -- it wasn't
working -- but its pinned model held 18.5 GB of the card's 24 GB, so the game got 2.8 GB and Windows moved its textures
over the bus. On a home PC the model is a guest on the owner's card, and a guest leaves the room when it's needed.

So, every OPENFIST_GPU_COURTESY_POLL_SECONDS (20) while a model is on the card:
  * a quick look (the card's load, and whether any program the owner named is running: under a second);
  * when the card stays busy for two looks, a full look at which programs use it (Windows' own per-process counters,
    what Task Manager shows) -- at most once a minute;
  * a program of the owner's using the 3D engine hard (OPENFIST_GPU_COURTESY_3D_PERCENT, 25 %), or holding memory while
    drawing, or one he named ("free the GPU while Godot runs") -> the card is LENT: every model is unloaded, nothing
    is pinned (model_residency), long tasks wait (task_engine), the embedding backfill waits (scheduler);
  * a question asked meanwhile is still answered: the model loads, answers, and lets go two minutes later;
  * once that program has closed for three looks, the card is taken back and the main model warmed again.
The owner can also say "free the GPU" (until he says "take the GPU back"), "what's using my GPU", and "keep your model
loaded" (courtesy off). Every lend and take-back is in the ledger; there is no pop-up over a game.

PLAN 10bd GW1 (REQUIREMENTS 11gb): on 2026-12-10 this loop stopped calling the host for three hours during his games and
nobody knew. Every round now carries a beat to the host agent (on the round's look, else on a quick look of its own); the
host agent unloads the models itself when the beats stop while one of his programs is using the card
(host-control-agent/gpu_backstop.py), and its note comes back on the next beat: a `gpu.backstop` ledger line, and the
card is lent so the model waits until the program closes.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

import busy_guard
import ledger
import model_residency
import run_marker   # 10be NA1: each round in a context of its own

LOGGER = logging.getLogger("openfist.gpu_courtesy")
WORKFLOW = "gpu.courtesy"
BUSY_UTIL = busy_guard.BUSY_UTIL   # 10bd GW3: the rule is busy_guard's, one copy for the courtesy, the night, the bench, the queue
BUSY_POLLS = 2
CLEAR_POLLS = 3
FULL_EVERY_SECONDS = 60.0
APP_VRAM_GB, APP_VRAM_3D = busy_guard.APP_VRAM_GB, busy_guard.APP_VRAM_3D   # holding memory while drawing is a program in use
IGNORE = busy_guard.IGNORE   # never the owner's program: Windows' own, the model's holders, browsers he didn't name
LLM_HOLDERS = ("vmwp", "vmmem", "vmmemwsl", "ollama", "ollama_llama_server", "llama-server")
_SCHEMA = "CREATE TABLE IF NOT EXISTS gpu_courtesy (key TEXT PRIMARY KEY, value TEXT)"
STATE: Dict[str, Any] = {"busy": 0, "clear": 0, "last_full": 0.0, "apps": [], "manual": False, "last": "", "lent_at": 0.0, "first": True,
                         "rewarm_at": 0.0, "rewarm_wait": 0.0, "lends": [], "started_at": 0.0, "beat_at": 0.0, "round_at": 0.0}
_CFG: Dict[str, Any] = {"get_client": None, "api": None, "rewarm": None}
# 10bd GW1: the beat this round of the loop sends (a context variable, so a look the owner asked for never carries it)
_BEAT: "contextvars.ContextVar[Optional[Dict[str, Any]]]" = contextvars.ContextVar("gpu_courtesy_beat", default=None)
_NOTES: List[Dict[str, Any]] = []     # the host agent's backstop notes, written to the ledger after the round


def _num(name: str, default: float, low: float) -> float:
    try:
        return max(low, float(os.getenv(name, str(default)) or default))
    except ValueError:
        return default


def poll_seconds() -> float:
    return _num("OPENFIST_GPU_COURTESY_POLL_SECONDS", 20.0, 5.0)


def app_3d_percent() -> float:
    return _num("OPENFIST_GPU_COURTESY_3D_PERCENT", 25.0, 1.0)


def rewarm_quiet_seconds() -> float:
    """How long the card must stay free after a lend before the main model is loaded again on its own. A game-dev session
    runs short captures back to back (Godot for a minute, again five minutes later): reloading 18 GB after each one would
    cost more than it saves, so the model waits -- the next question loads it anyway."""
    return 60.0 * _num("OPENFIST_GPU_COURTESY_REWARM_MINUTES", 5.0, 0.0)


def keep_alive() -> str:
    raw = os.getenv("OPENFIST_GPU_COURTESY_KEEP_ALIVE", "2m").strip()
    return raw if re.fullmatch(r"\d+(?:\.\d+)?[smh]", raw) else "2m"


def configure(get_client: Callable[[], Awaitable[Any]], api: Callable[[], str], rewarm: Callable[[], Awaitable[Any]]) -> None:
    """At start-up: how to reach the model runtime, and how to warm the main model again."""
    _CFG.update(get_client=get_client, api=api, rewarm=rewarm)


# ============================================================================================ settings
def _conn(db: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db), timeout=10)
    conn.execute(_SCHEMA)
    return conn


def _get(db: Any, key: str) -> Optional[str]:
    if not db:
        return None
    with _conn(db) as conn:
        row = conn.execute("SELECT value FROM gpu_courtesy WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _set(db: Any, key: str, value: str) -> None:
    with _conn(db) as conn:
        conn.execute("INSERT INTO gpu_courtesy(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def enabled(db: Any) -> bool:
    mode = _get(db, "mode")
    if mode in ("on", "off"):
        return mode == "on"
    return os.getenv("OPENFIST_GPU_COURTESY", "on").strip().lower() not in ("0", "off", "false", "no")


def named_apps(db: Any) -> List[str]:
    try:
        return [str(x) for x in json.loads(_get(db, "apps") or "[]") if str(x).strip()]
    except ValueError:
        return []


def _bare(name: str) -> str:
    return re.sub(r"\.exe$", "", str(name or "").strip(), flags=re.I)


# ============================================================================================ GW5: programs seen before
LEARNED_MAX = 8
REWARM_GROWTH_MAX = 6          # the rewarm's quiet window grows with the hour's lends, at most 6 x (30 minutes at 5)
# GW5 part 2: tools that run under anything, OpenFist's own work included, are never "a program of his seen before":
# a learned name running is lent at once without the full look, so one of these would lend the card all day.
GENERIC = frozenset({"ffmpeg", "ffprobe", "node", "powershell", "pwsh", "cmd", "conhost", "python", "pythonw", "py",
                     "wsl", "wslhost", "java", "javaw", "dotnet", "git", "bash", "sh"})


def learned_apps(db: Any) -> List[str]:
    """PLAN 10bd GW5: the programs the card was lent to on the counters' word, newest first. The quick look (a process
    list, about a second) asks for them, so a game seen once is recognised again when the full look (Windows' per-process
    counters, up to 45 s) cannot finish on a loaded PC -- 2026-12-18 16:40-16:46 every full look timed out mid-game."""
    try:
        return [str(x) for x in json.loads(_get(db, "learned") or "[]")
                if str(x).strip() and _bare(str(x)).lower() not in GENERIC][:LEARNED_MAX]
    except (ValueError, TypeError):
        return []


def _learn(db: Any, apps: List[Dict[str, Any]]) -> None:
    if not db:
        return
    new = [_bare(str(a.get("name") or "")) for a in apps]
    new = [n for n in new if n and n.lower() not in IGNORE and n.lower() not in LLM_HOLDERS and n.lower() not in GENERIC]
    if not new:
        return
    seen, out = set(), []
    for n in [*new, *learned_apps(db)]:
        if n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    try:
        _set(db, "learned", json.dumps(out[:LEARNED_MAX]))
    except sqlite3.Error as exc:
        LOGGER.debug("gpu courtesy: could not remember %s: %s", new, exc)


def looked_for(db: Any) -> List[str]:
    """The names a quick look asks for: the ones he named, then the ones seen before (the host reads at most 20)."""
    out: List[str] = []
    for n in [*named_apps(db), *learned_apps(db)]:
        if n and _bare(n).lower() not in {_bare(o).lower() for o in out}:
            out.append(n)
    return out[:20]


def rewarm_wait(now: Optional[float] = None) -> float:
    """GW5: the quiet window before a rewarm, times the lends of the last hour (one lend = the plain window). A session
    that runs Godot every few minutes gets a longer wait instead of a 17 GB reload after every run."""
    now = time.time() if now is None else now
    lends = [t for t in (STATE.get("lends") or []) if now - float(t) < 3600.0]
    return rewarm_quiet_seconds() * min(REWARM_GROWTH_MAX, max(1, len(lends)))


# ============================================================================================ who is using the card
def owner_apps(processes: List[Dict[str, Any]], named: List[str]) -> List[Dict[str, Any]]:
    """The owner's programs that should have the card: busy on the 3D or compute engine, holding memory while drawing,
    or named by him. Never Windows' own, the model's own holders, or a browser he didn't name (busy_guard.owner_apps,
    the one rule, at this service's threshold)."""
    return busy_guard.owner_apps(processes, named, app_3d_percent())


def _spelled(running: List[str], named: List[str]) -> List[Dict[str, Any]]:
    """The host answers with the lowercase names it matched; the owner's own spelling reads better."""
    return [{"name": next((_bare(a) for a in named if _bare(a).lower() == str(r).lower()), str(r))} for r in running]


def _label(apps: List[Dict[str, Any]]) -> str:
    names = list(dict.fromkeys(str(a.get("name") or "") for a in apps if a.get("name")))
    return ", ".join(names[:3]) or "your program"


def _notes_in(obj: Any, depth: int = 0) -> List[Dict[str, Any]]:
    """The backstop's notes wherever the answer's wrapping put them (`backstop` beside `gpu`, under one or two `result`s)."""
    if not isinstance(obj, dict) or depth > 3:
        return []
    found = obj.get("backstop")
    if isinstance(found, list):
        return [n for n in found if isinstance(n, dict)]
    return _notes_in(obj.get("result"), depth + 1)


async def _tool(ports: Any, args: Dict[str, Any], timeout: int) -> Dict[str, Any]:
    holder = _BEAT.get()
    if holder is not None:              # 10bd GW1: the round's beat rides its look
        args = {**args, "beat": holder["beat"]}
    raw = await ports.execute_tool(tool="gpu_users", args=args, timeout_seconds=timeout)
    if holder is not None:              # GW2: the heartbeat is stamped when the host has heard it
        holder["sent"] = True
        STATE["beat_at"] = time.time()
    _NOTES.extend(_notes_in(raw))
    inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
    inner = inner if isinstance(inner, dict) else {}
    if isinstance(inner.get("result"), dict) and ("gpu" in inner["result"] or "processes" in inner["result"]):
        inner = inner["result"]
    if "ok" not in inner:
        inner = {**inner, "ok": bool((raw or {}).get("ok", False)) and ("gpu" in inner or "processes" in inner)}
    return inner


# ============================================================================================ lending and taking back
async def unload_all(timeout_seconds: float = 20.0) -> List[str]:
    """Every model off the card (keep_alive 0), confirmed by polling /api/ps. Returns the names asked to leave."""
    get_client, api = _CFG.get("get_client"), _CFG.get("api")
    if get_client is None or api is None:
        return []
    client = await get_client()
    base = api()
    names: List[str] = []
    try:
        r = await client.get(f"{base}/api/ps", timeout=5.0)
        names = [str(m.get("model") or m.get("name") or "") for m in (r.json().get("models") or []) if isinstance(m, dict)]
        for n in names:
            await client.post(f"{base}/api/generate", json={"model": n, "keep_alive": 0}, timeout=30.0)
        deadline = time.monotonic() + timeout_seconds
        while names and time.monotonic() < deadline:
            r = await client.get(f"{base}/api/ps", timeout=5.0)
            if not (r.json().get("models") or []):
                break
            await asyncio.sleep(0.5)
    except Exception as exc:  # noqa: BLE001 -- a runtime that can't be reached holds nothing we can free
        LOGGER.warning("gpu courtesy: unload failed: %s", exc)
    model_residency._PS["at"] = 0.0
    return [n for n in names if n]


async def lend(db: Any, apps: List[Dict[str, Any]], *, manual: bool = False, why: str = "") -> Dict[str, Any]:
    label = _label(apps) if apps else "you"
    model_residency.COURTESY.update(lent_to=label, since=time.time(), keep_alive=keep_alive())
    STATE.update(apps=[str(a.get("name") or "") for a in apps], manual=manual, clear=0, busy=0, lent_at=time.time(), rewarm_at=0.0)
    STATE["lends"] = [t for t in (STATE.get("lends") or []) if time.time() - float(t) < 3600.0][-20:] + [time.time()]
    if not manual:
        _learn(db, apps)
    names = await unload_all()
    summary = f"Gave the GPU to {label}{' (' + why + ')' if why else ''}: " + (f"unloaded {', '.join(names)}." if names else "nothing of mine was on it.")
    if db:
        ledger.record(str(db), source="gpu_courtesy", action="gpu.lend", target=label, ok=True, summary=summary[:300])
    LOGGER.info("gpu courtesy: %s", summary)
    return {"lent_to": label, "unloaded": names, "summary": summary}


def _rewarm() -> bool:
    rewarm = _CFG.get("rewarm")
    if rewarm is None or not model_residency.pin_enabled():
        return False
    asyncio.ensure_future(rewarm())
    return True


async def take_back(db: Any, why: str, *, at_once: bool = False, now: Optional[float] = None) -> Dict[str, Any]:
    """The card is OpenFist's again. The main model is warmed at once when the owner asked; otherwise once the card has
    stayed free for rewarm_quiet_seconds() (check() does it), and a question before then loads it as usual."""
    now = time.time() if now is None else now
    label = model_residency.lent_to()
    minutes = round((now - float(STATE.get("lent_at") or now)) / 60.0)
    model_residency.COURTESY.update(lent_to="", since=0.0)
    STATE.update(apps=[], manual=False, clear=0, busy=0, lent_at=0.0, rewarm_at=0.0)
    warming = _rewarm() if at_once else False
    wait = rewarm_wait()
    STATE["rewarm_wait"] = wait
    if not at_once and model_residency.pin_enabled():
        STATE["rewarm_at"] = now + wait
    tail = ("; warming the main model again." if warming else
            f"; my model loads again once the card has been free for {wait / 60:.0f} minutes, or with your next question."
            if STATE["rewarm_at"] else ".")
    summary = f"Took the GPU back from {label or 'you'} after {minutes} min ({why})" + tail
    if db:
        ledger.record(str(db), source="gpu_courtesy", action="gpu.take_back", target=label, ok=True, summary=summary[:300])
    LOGGER.info("gpu courtesy: %s", summary)
    return {"summary": summary, "warming": warming}


async def check(db: Any, ports: Any, now: Optional[float] = None) -> str:
    """One look. Returns what it decided, in a word or two (for the log and the tests)."""
    now = time.time() if now is None else now
    lent = model_residency.lent_to()
    if not enabled(db):
        if lent and not STATE.get("manual"):
            await take_back(db, "courtesy was switched off", at_once=True)
            return "taken back"
        return "off"
    named = named_apps(db)
    looking = looked_for(db)
    if lent:
        if STATE.get("manual"):
            return "lent (until you take it back)"
        watch = list(dict.fromkeys(STATE.get("apps") or []))
        q = await _tool(ports, {"quick": True, "names": watch}, 20)
        if not q.get("ok"):
            return "error"
        running = {str(x).lower() for x in (q.get("running") or [])}
        if any(_bare(a).lower() in running for a in watch):
            STATE["clear"] = 0
            return "lent"
        STATE["clear"] = int(STATE.get("clear") or 0) + 1
        if STATE["clear"] >= CLEAR_POLLS:
            await take_back(db, f"{_label([{'name': a} for a in watch])} closed", now=now)
            return "taken back"
        return "lent (closing)"
    get_client, api = _CFG.get("get_client"), _CFG.get("api")
    first = bool(STATE.get("first"))
    STATE["first"] = False
    if first:                      # the service just started: one look BEFORE the warm-up loads anything onto a busy card
        return await _first_look(db, ports, named, now)
    resident = True
    if get_client is not None and api is not None:
        resident = bool(await model_residency.resident(get_client, api(), force=True))
    due = float(STATE.get("rewarm_at") or 0.0)
    if due and resident:
        STATE["rewarm_at"] = 0.0          # a question loaded it first
    elif due and now >= due:             # GW5: a program seen before still running keeps the model waiting
        q = await _tool(ports, {"quick": True, "names": looking}, 20)
        util = (q.get("gpu") or {}).get("util") if q.get("ok") else None
        if q.get("ok") and not q.get("running") and isinstance(util, (int, float)) and util < BUSY_UTIL:
            STATE["rewarm_at"] = 0.0
            if _rewarm() and db:
                ledger.record(str(db), source="gpu_courtesy", action="gpu.rewarm", target="", ok=True,
                              summary=f"The card has been free for {float(STATE.get('rewarm_wait') or rewarm_quiet_seconds()) / 60:.0f} minutes: warming the main model again.")
            return "warming"
        return "waiting to warm"
    if not resident and not named:
        STATE["busy"] = 0
        return "nothing on the card"
    q = await _tool(ports, {"quick": True, "names": looking}, 20)
    if not q.get("ok"):
        return "error"
    running = [str(r) for r in (q.get("running") or [])]
    his = [r for r in running if r.lower() in {_bare(n).lower() for n in named}]
    if his:                        # a program he named: lent even with nothing loaded, so my background work waits too
        await lend(db, _spelled(his, named), why="you asked me to, while it runs")
        return "lent"
    if not resident:
        STATE["busy"] = 0
        return "nothing on the card"
    util = (q.get("gpu") or {}).get("util")
    if not isinstance(util, (int, float)) or util < BUSY_UTIL:
        STATE["busy"] = 0
        return "quiet"
    if running:                    # GW5: a program the card was lent to before, running while the card is busy: no full look
        await lend(db, _spelled(running, looking), why=f"seen before, the card {util:.0f}% busy")
        return "lent"
    STATE["busy"] = int(STATE.get("busy") or 0) + 1
    if STATE["busy"] < BUSY_POLLS or now - float(STATE.get("last_full") or 0.0) < FULL_EVERY_SECONDS:
        return "busy"
    STATE["last_full"] = now
    full = await _tool(ports, {}, 45)
    if not full.get("ok"):
        return "error"
    apps = owner_apps(list(full.get("processes") or []), named)
    if not apps:
        return "busy (mine)"
    top = max(apps, key=lambda a: float(a.get("three_d") or 0))
    await lend(db, apps, why=f"{float(top.get('three_d') or 0):.0f}% of the 3D engine, {float(top.get('vram_gb') or 0):.1f} GB")
    return "lent"


async def _first_look(db: Any, ports: Any, named: List[str], now: float) -> str:
    model_residency.COURTESY["looking"] = True
    try:
        looking = looked_for(db)
        q = await _tool(ports, {"quick": True, "names": looking}, 20)
        if not q.get("ok"):
            return "error"
        running = [str(r) for r in (q.get("running") or [])]
        his = [r for r in running if r.lower() in {_bare(n).lower() for n in named}]
        if his:
            await lend(db, _spelled(his, named), why="you asked me to, while it runs")
            return "lent"
        util = (q.get("gpu") or {}).get("util")
        if not isinstance(util, (int, float)) or util < BUSY_UTIL:
            return "quiet"
        if running:                # GW5: seen before and the card busy: lent without the full look
            await lend(db, _spelled(running, looking), why="it was using the card when I started")
            return "lent"
        STATE["last_full"] = now
        full = await _tool(ports, {}, 45)
        apps = owner_apps(list(full.get("processes") or []), named) if full.get("ok") else []
        if not apps:
            return "busy (mine)"
        await lend(db, apps, why="it was using the card when I started")
        return "lent"
    finally:
        model_residency.COURTESY["looking"] = False


# ============================================================================================ 10bd GW1: the beat
def beat_args(db: Any) -> Dict[str, Any]:
    """What the host agent's backstop needs to act as this loop would: on or off, lent and how, how often, his rule."""
    lent = model_residency.lent_to()
    on = enabled(db)
    return {"courtesy": "on" if on else "off", "lent": ("manual" if STATE.get("manual") else "auto") if lent else "",
            "every": poll_seconds(), "names": named_apps(db) if on else [], "pct": app_3d_percent()}


async def one_round(db: Any, ports: Any) -> str:
    """One look, carrying the round's beat; a round whose look did not call the host sends the beat on a quick look of
    its own (a quick look is under a tenth of a second, and an agent that predates the beat just answers it). A round
    that fails sends no beat: a check that keeps failing cannot protect his game, so the backstop should."""
    holder: Dict[str, Any] = {"beat": beat_args(db), "sent": False}
    token = _BEAT.set(holder)
    try:
        try:                            # GW2: a look never hangs the loop; a round that runs out of time sends no beat
            word = await asyncio.wait_for(check(db, ports), timeout=round_seconds())
        except asyncio.TimeoutError:
            LOGGER.warning("gpu courtesy: a look took longer than %.0f s; this round sends no beat", round_seconds())
            return "timed out"
        STATE["round_at"] = time.time()
        if not holder["sent"]:
            try:
                await _tool(ports, {"quick": True, "names": []}, 10)
            except Exception as exc:  # noqa: BLE001 -- a host that cannot be reached gets no beat; its backstop decides
                LOGGER.debug("gpu courtesy: the beat did not reach the host: %s", exc)
    finally:
        _BEAT.reset(token)
    await absorb_backstop(db)
    return word


async def why_playing_now(db: Any, ports: Any) -> str:
    """PLAN 10bd GW3: '' when no program of his has the card; else why heavy work (the night, a self change, the
    scheduled bench) waits, in his words. The card lent, a program he named running, or one of his programs using the
    card -- whether or not the courtesy is on. A quick look first, the full look only when the card is busy; a look that
    fails blocks (busy_guard.unknown). Never carries the courtesy's beat: it is not a round of the loop."""
    lent = model_residency.lent_to()
    named = named_apps(db) if db else []
    if lent:
        return busy_guard.why_playing(lent, None, None, named, app_3d_percent())
    token = _BEAT.set(None)
    try:
        try:
            quick = await _tool(ports, {"quick": True, "names": named}, 20)
            full = await _tool(ports, {}, 45) if busy_guard.needs_full_look(quick) else None
        except Exception as exc:  # noqa: BLE001 -- a host that cannot be asked cannot say he is not playing
            LOGGER.debug("game check: the host could not be asked: %s", exc)
            return busy_guard.LOOK_FAILED
    finally:
        _BEAT.reset(token)
    return busy_guard.why_playing("", quick, full, named, app_3d_percent())


def round_seconds() -> float:
    """GW2: the longest one round may take (a full look is 45 s at most, a lend's unload about 50 s)."""
    return max(90.0, 2.0 * poll_seconds())


def stale_seconds() -> float:
    """GW2: no beat heard for this long = the game check is stale (the host agent's backstop window)."""
    return max(120.0, 3.0 * poll_seconds())


def health_state(db: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """GW2: the game check's state for /health -- ok, stale, starting or off -- and how long ago the host last heard it."""
    now = time.time() if now is None else now
    try:
        if not enabled(db):
            return {"state": "off", "last": STATE.get("last") or ""}
    except Exception:  # noqa: BLE001 -- /health never waits on this
        return {"state": "unknown"}
    at, started = float(STATE.get("beat_at") or 0.0), float(STATE.get("started_at") or 0.0)
    if at:
        state = "ok" if now - at < stale_seconds() else "stale"
    else:
        state = "starting" if started and now - started < stale_seconds() else "stale"
    return {"state": state, "last_beat_s": int(now - at) if at else None, "last": STATE.get("last") or "",
            "lent_to": model_residency.lent_to(), "stale_after_s": int(stale_seconds())}


async def absorb_backstop(db: Any) -> int:
    """The host agent unloaded the models while this loop was silent: a ledger line per note, and the card lent to the
    program it saw (unless it is lent already or the courtesy is off), so the model waits until that program closes."""
    notes = list(_NOTES)
    del _NOTES[:]
    for n in notes:
        apps = [str(a) for a in (n.get("apps") or []) if str(a).strip()]
        if db:
            ledger.record(str(db), source="gpu_courtesy", action="gpu.backstop", target=", ".join(apps)[:200], ok=True,
                          summary=("While my game checks were stalled, the host agent stepped in: " + str(n.get("summary") or ""))[:300])
        LOGGER.warning("gpu courtesy: the host agent's backstop acted: %s", n.get("summary"))
    apps = [str(a) for a in ((notes[-1].get("apps") if notes else None) or []) if str(a).strip()]
    if apps and enabled(db) and not model_residency.lent_to():
        await lend(db, [{"name": a} for a in apps], why="the host agent had unloaded my model while my checks were stalled")
    return len(notes)


async def run_forever(db_path: Any, ports_factory: Callable[[], Any], stop: asyncio.Event) -> None:
    """The courtesy loop, started once at service start-up."""
    STATE["started_at"] = time.time()
    while not stop.is_set():
        try:
            STATE["last"] = await run_marker.apart(one_round(db_path, ports_factory()))
        except Exception:  # noqa: BLE001
            LOGGER.exception("gpu courtesy check failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_seconds())
        except asyncio.TimeoutError:
            pass


# ============================================================================================ what the owner sees
def render_users(full: Dict[str, Any], named: List[str]) -> str:
    procs = list(full.get("processes") or [])
    gpu = full.get("gpu") or {}
    lines = []
    if isinstance(gpu.get("util"), (int, float)):
        lines.append(f"Your graphics card: {gpu['util']:.0f}% busy, {gpu.get('mem_used_mb', 0) / 1024:.1f} of {gpu.get('mem_total_mb', 0) / 1024:.1f} GB memory in use.")
    mine = [p for p in procs if _bare(p.get("name") or "").lower() in LLM_HOLDERS]
    apps = owner_apps(procs, named)
    for p in apps[:5]:
        title = f" ({p['title'][:80]})" if p.get("title") else ""
        lines.append(f"- {p['name']}{title}: {p.get('three_d', 0):.0f}% of the 3D engine, {p.get('vram_gb', 0):.1f} GB")
    if mine:
        gb = sum(float(p.get("vram_gb") or 0) for p in mine)
        lines.append(f"- OpenFist's model (held by {', '.join(sorted({_bare(p['name']) for p in mine}))}): {gb:.1f} GB")
    if not apps and not mine:
        lines.append("Nothing is using it much right now.")
    lent = model_residency.lent_to()
    if lent:
        lines.append(f"I've lent the card to {lent}: my model is unloaded and my background work is waiting. Say \"take the GPU back\" to reload now.")
    elif apps:
        lines.append("I give the card back automatically when a program like these keeps it busy; say \"free the GPU\" to do it now.")
    return "\n".join(lines) or "I couldn't read the graphics card."


def render_status(db: Any) -> str:
    on = enabled(db)
    named = named_apps(db)
    parts = [("GPU courtesy is on: when one of your programs keeps the graphics card busy, I unload my model and wait."
              if on else "GPU courtesy is off: my model stays loaded whatever else is running.")]
    if named:
        parts.append("I also give it up whenever these run: " + ", ".join(named) + ".")
    if model_residency.lent_to():
        parts.append(f"Right now the card is lent to {model_residency.lent_to()}.")
    return " ".join(parts)


# ============================================================================================ phrases
_APP = r"(?P<app>[A-Za-z0-9][\w .+-]{1,60}?)(?:\.exe)?"
_WHO_RE = re.compile(r"\b(?:what(?:'s| is)|who(?:'s| is)|which (?:programs?|apps?) (?:are|is)) (?:using|hogging|eating) (?:my|the) (?:gpu|graphics card|video card|vram)\b"
                     r"|\bwhy is my (?:gpu|graphics card|video card) (?:so )?(?:busy|maxed|pegged|full|slow|at 100)\b|\bis openfist using (?:my|the) (?:gpu|graphics card)\b", re.I)
_WHILE_RE = re.compile(r"\b(?:free|give up|release|clear|unload from)\b (?:up )?(?:the |my )?(?:gpu|graphics card|video card|vram)\b.{0,10}\b(?:while|when|whenever|if)\s+" + _APP
                       + r"\s+(?:is )?(?:runs|running|is open|opens|starts|plays)\b|\bgive (?:the |my )?(?:gpu|graphics card|card) to " + _APP.replace("?P<app>", "?P<app2>")
                       + r"(?: when(?:ever)? it runs)?$", re.I)
_FREE_RE = re.compile(r"^(?:please )?(?:free(?: up)?|give (?:me )?back|release|clear) (?:the |my )?(?:gpu|graphics card|video card|vram)(?: back)?(?: (?:now|please))?$"
                      r"|^(?:please )?unload (?:your|the) models?(?: now)?$|^get off (?:my|the) (?:gpu|graphics card)$|^give (?:me )?(?:my|the) (?:gpu|graphics card) back$", re.I)
_BACK_RE = re.compile(r"^(?:take|have) (?:the|my) (?:gpu|graphics card|card) back$|^you can (?:use|have) (?:the|my) (?:gpu|graphics card|card)(?: back| again)?$"
                      r"|^(?:re)?load your models?(?: again)?$", re.I)
_OFF_RE = re.compile(r"\bkeep your models? loaded\b|\b(?:stop|don'?t) (?:freeing|giving up|unloading)(?: the| your)? (?:gpu|graphics card|models?)\b(?! for)"
                     r"|\bturn off (?:gpu )?courtesy\b|\bgpu courtesy off\b", re.I)
_ON_RE = re.compile(r"\bturn on (?:gpu )?courtesy\b|\bgpu courtesy on\b|\bshare the (?:gpu|graphics card)\b"
                    r"|\b(?:free|give back) the (?:gpu|graphics card) when(?:ever)? i(?:'m)? (?:game|gaming|play|playing)\b", re.I)
_FORGET_RE = re.compile(r"\b(?:stop|don'?t) (?:freeing|giving up) (?:the |my )?(?:gpu|graphics card) for " + _APP + r"$", re.I)
_STATUS_RE = re.compile(r"^is (?:gpu )?courtesy on$|^gpu courtesy(?: status)?$", re.I)


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip().rstrip("?!. ")
    if not text or len(text) > 160:
        return None
    m = _FORGET_RE.search(text)
    if m:
        return {"action": "forget", "app": _bare(m.group("app"))}
    m = _WHILE_RE.search(text)
    if m:
        app = next(g for g in m.groups() if g)
        return {"action": "name", "app": _bare(app)}
    if _STATUS_RE.search(text):
        return {"action": "status"}
    if _OFF_RE.search(text):
        return {"action": "off"}
    if _ON_RE.search(text):
        return {"action": "on"}
    if _BACK_RE.search(text):
        return {"action": "back"}
    if _FREE_RE.search(text):
        return {"action": "free"}
    if _WHO_RE.search(text):
        return {"action": "who"}
    return None


def compile_gpu(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__gpu__", "args": parsed}]}


def _out(ok: bool, result: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "gpu", "ok": ok, "result": result, "public": result, "summary": summary}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    what = args.get("action")
    if what == "who":
        full = await _tool(ports, {}, 45)
        if not full.get("ok"):
            return _out(False, {}, f"I couldn't read the graphics card on this PC: {full.get('error') or 'no answer'}")
        return _out(True, {"apps": [a["name"] for a in owner_apps(list(full.get("processes") or []), named_apps(db))]}, render_users(full, named_apps(db)))
    if what == "status":
        return _out(True, {"on": enabled(db)}, render_status(db))
    if what == "off":
        _set(db, "mode", "off")
        if model_residency.lent_to():
            await take_back(db, "you asked me to keep my model loaded", at_once=True)
        return _out(True, {"on": False}, "OK: my model stays loaded whatever else is running. Say \"turn on GPU courtesy\" to share the card again.")
    if what == "on":
        _set(db, "mode", "on")
        return _out(True, {"on": True}, "OK: when one of your programs keeps the graphics card busy, I'll unload my model and wait until it closes.")
    if what == "forget":
        app = str(args.get("app") or "")
        apps = [a for a in named_apps(db) if a.lower() != app.lower()]
        _set(db, "apps", json.dumps(apps))
        return _out(True, {"apps": apps}, f"OK: {app} no longer makes me give up the card on its own (I still notice when it keeps the card busy).")
    if what == "name":
        app = str(args.get("app") or "")
        apps = list(dict.fromkeys(named_apps(db) + [app]))
        _set(db, "apps", json.dumps(apps))
        msg = f"OK: whenever {app} is running, I'll unload my model and leave the graphics card to it, and load again a minute after it closes."
        q = await _tool(ports, {"quick": True, "names": [app]}, 20)
        if q.get("running") and not model_residency.lent_to():
            done = await lend(db, _spelled(q["running"], apps), why="you asked me to, while it runs")
            msg += f" It's running now, so I've done it ({', '.join(done['unloaded']) or 'nothing of mine was loaded'})."
        return _out(True, {"apps": apps}, msg)
    if what == "free":
        done = await lend(db, [], manual=True, why="you asked")
        gone = ", ".join(done["unloaded"]) or "nothing of mine was loaded"
        return _out(True, {"unloaded": done["unloaded"]}, f"Done: the graphics card is yours ({gone}). A question still gets an answer -- I load, answer, and let go two minutes later. "
                                                        "Say \"take the GPU back\" when you're finished.")
    if what == "back":
        if not model_residency.lent_to():
            return _out(True, {}, "The card is already mine; my model loads with the next question if it isn't loaded.")
        done = await take_back(db, "you said so", at_once=True)
        return _out(True, {"warming": done["warming"]}, "OK, the card is mine again" + ("; loading my model now (it takes up to a minute)." if done["warming"] else "."))
    return _out(False, {}, "I didn't understand that GPU request.")
