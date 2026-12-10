"""busy_guard.py -- 11fz (PLAN 10ba NG1): the self-improvement night waits for other work on the host;
11gb (PLAN 10bd GW3): heavy work waits for his games.

The owner, 2026-12-08: "Will this interfere with long running Claude code instances already running on Claude code
overnight?" The answer is no, by rule: the night does not start, and the cycle does not restart the service, while
any host job that is not the night's own is running or queued -- his other sessions' long ship and capture jobs, and
the `$t = 0` chains that wait on them, are host jobs like any other. The night takes its own named hold
(`name:self-improve`) so the others can see it. Read by the service's start gate (self_loop) and by the cycle on the
host before each restart (scripts/selfimprove/loop.py); pure, no I/O.

The owner, 2026-12-10: "A game I was running tonight slowed to a crawl until I ran the stop stack script." The queue's
builds and full test runs had run through his evening with nothing asking whether he was playing. So the one game check
lives here too (`why_playing`): the card lent by the GPU courtesy, a program he named running, or one of his programs
using the card (the courtesy's own rule, `owner_apps`, held equal to the host agent's backstop by a test). Read by the
night's start gate, the self change's guards and the scheduled bench in the service (gpu_courtesy.why_playing_now), by
the cycle before a trial and the ship gate on the host, and by `loop.py playing`, the small check the scheduled queue
runs at its guard (exit 0 = clear, 1 = his game, 2 = could not tell). A push he starts himself is never asked.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Iterable, List, Tuple

NIGHT_HOLD = "name:self-improve"
NIGHT_LABEL = "self-improve night"
_OWN_RE = re.compile(r"selfimprove[\\/]+loop\.py|^self-improve\b", re.IGNORECASE)


def is_own(job: Dict[str, Any]) -> bool:
    """The night's own job: its label, or its hold."""
    holds = [str(h).lower() for h in (job.get("holds") or [])]
    return bool(_OWN_RE.search(str(job.get("label") or ""))) or NIGHT_HOLD in holds


def other_work(listing: Any) -> List[str]:
    """Labels of host jobs that are running or queued and are not the night's own."""
    node = listing if isinstance(listing, dict) else {}
    out: List[str] = []
    for job in list(node.get("jobs") or []) + list(node.get("queue") or []):
        if not isinstance(job, dict) or is_own(job):
            continue
        queued = str(job.get("state") or "").lower() in ("queued", "waiting") or "position" in job
        if job.get("running") or queued:
            out.append((str(job.get("label") or job.get("id") or "a job").strip() or "a job")[:80])
    return out


def why_busy(listing: Any) -> str:
    """'' when nothing else is going on; else why the night waits, in his words."""
    others = other_work(listing)
    if not others:
        return ""
    more = f" (and {len(others) - 1} more)" if len(others) > 1 else ""
    return f"another job is running on the host: {others[0]}{more}"


# ============================================================================ 10bd GW3: heavy work waits for his games
BUSY_UTIL = 15.0          # the card's load (%) below which it is quiet: no full look (the courtesy's rule)
APP_VRAM_GB = 1.5         # holding this much while drawing at least APP_VRAM_3D % is a program in use
APP_VRAM_3D = 5.0
DEFAULT_3D_PERCENT = 25.0  # OPENFIST_GPU_COURTESY_3D_PERCENT's default
# Never the owner's program: Windows' own compositor and shell, the VM and the runtimes that hold OpenFist's model,
# GPU vendor helpers, and browsers (a video in a tab is not a reason to unload; name the browser to make it one).
IGNORE = frozenset({
    "system", "idle", "csrss", "dwm", "explorer", "searchhost", "searchapp", "startmenuexperiencehost", "shellexperiencehost",
    "textinputhost", "applicationframehost", "lockapp", "widgets", "taskmgr", "systemsettings", "rundll32",
    "vmwp", "vmmem", "vmmemwsl", "wslhost", "wslservice", "com.docker.backend", "docker desktop", "ollama", "ollama app",
    "ollama_llama_server", "llama-server", "python", "pythonw",
    "nvcontainer", "nvidia share", "nvidia overlay", "nvsphelper64", "nvidia app", "radeonsoftware", "amdrsserv",
    "chrome", "msedge", "msedgewebview2", "firefox", "brave", "opera", "duckduckgo", "duckduckgo.webview", "chromium",
    "headless_shell",
})
LOOK_FAILED = "the graphics card could not be looked at"
BEAT_STALE_S = 120.0      # the host agent's backstop window: an older beat says nothing about the lent state


def _bare(name: Any) -> str:
    return re.sub(r"\.exe$", "", str(name or "").strip(), flags=re.I)


def _f(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def owner_apps(processes: Iterable[Dict[str, Any]], named: Iterable[str], pct: float) -> List[Dict[str, Any]]:
    """The owner's programs that should have the card: busy on the 3D or compute engine (`pct`), holding memory while
    drawing, or named by him. Never Windows' own, the model's own holders, or a browser he didn't name."""
    wanted = [_bare(n).lower() for n in named or []]
    out = []
    for p in processes or []:
        if not isinstance(p, dict):
            continue
        name = _bare(p.get("name"))
        low = name.lower()
        if not name:
            continue
        is_named = any(low == w or low.startswith(w) for w in wanted)
        if low in IGNORE and not is_named:
            continue
        d, c, gb = _f(p.get("three_d")), _f(p.get("compute")), _f(p.get("vram_gb"))
        if is_named or d >= pct or c >= pct or (gb >= APP_VRAM_GB and d >= APP_VRAM_3D):
            out.append({**p, "name": name})
    return out


def needs_full_look(quick: Any) -> bool:
    """After a quick look (the card's load, and which programs he named are running): is the full look (which programs
    use the card, ~5-7 s) needed? Not when a named one runs, not when the look failed, and not when the card is quiet
    or gives no load at all (the courtesy reads no totals as quiet too)."""
    if not isinstance(quick, dict) or not quick.get("ok") or quick.get("running"):
        return False
    util = (quick.get("gpu") or {}).get("util") if isinstance(quick.get("gpu"), dict) else None
    return isinstance(util, (int, float)) and util >= BUSY_UTIL


def why_playing(lent: str, quick: Any, full: Any, named: Iterable[str] = (), pct: float = DEFAULT_3D_PERCENT) -> str:
    """'' when no program of his has the card; else why heavy work waits, in his words. A look that failed is not
    "clear": it starts with LOOK_FAILED (unknown blocks heavy work, as a job list that cannot be read does)."""
    if lent:
        return f"the card is lent to {lent}"
    if not isinstance(quick, dict) or not quick.get("ok"):
        return LOOK_FAILED
    running = [str(x) for x in (quick.get("running") or []) if str(x).strip()]
    if running:
        return f"{running[0]} is running (you asked me to leave the card to it)"
    if not needs_full_look(quick):
        return ""
    if not isinstance(full, dict) or not full.get("ok"):
        return f"{LOOK_FAILED} (it is busy, and which programs use it could not be read)"
    apps = owner_apps(full.get("processes") or [], named, pct)
    if not apps:
        return ""
    top = max(apps, key=lambda a: _f(a.get("three_d")))
    return f"{top['name']} is using the graphics card ({_f(top.get('three_d')):.0f}% of the 3D engine)"


def unknown(reason: str) -> bool:
    """The game check could not tell (as opposed to: his game has the card)."""
    return str(reason or "").startswith(LOOK_FAILED)


def game_check(call: Callable[[str, Dict[str, Any]], Any], lent: str = "", named: Iterable[str] = (),
               pct: float = DEFAULT_3D_PERCENT) -> str:
    """The game check for code on the host: `call(tool, args)` returns the host agent's `gpu_users` answer (or None when
    it cannot be asked). A quick look first, the full look only when the card is busy -- the courtesy's own order. The
    service's copy of the same steps is gpu_courtesy.why_playing_now; both decide here."""
    names = [str(n) for n in named or [] if str(n).strip()][:20]
    if lent:
        return why_playing(lent, None, None, names, pct)
    quick = call("gpu_users", {"quick": True, "names": names})
    full = call("gpu_users", {}) if needs_full_look(quick) else None
    return why_playing("", quick, full, names, pct)


def beat_view(state: Any, now: float) -> Tuple[str, List[str], float]:
    """On the host: the lent state, the programs he named and the 3D threshold, from the last beat the host agent heard
    from the service's game check (its state file, evaluation/gpu-backstop.json). A beat older than the backstop's
    window says nothing about the lent state (a stopped service must not hold heavy work forever); the look still runs."""
    st = state if isinstance(state, dict) else {}
    pct = _f(st.get("pct")) or DEFAULT_3D_PERCENT
    names = [str(n) for n in (st.get("names") or []) if str(n).strip()][:20]
    every = _f(st.get("every")) or 20.0
    fresh = bool(st.get("at")) and now - _f(st.get("at")) < max(BEAT_STALE_S, 3.0 * every)
    lent = str(st.get("lent") or "") if fresh and st.get("courtesy") == "on" else ""
    word = {"manual": "you (you said \"free the GPU\")", "auto": "one of your programs"}.get(lent, lent)
    return word, names, pct
