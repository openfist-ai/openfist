"""trainer_setup.py -- 11fr SI5: the trainer, downloaded on the owner's word and checked on this PC's card.

"install the trainer" / "download the trainer" starts `scripts/train/trainer.py install` as a host job (windowless,
holding `name:trainer`): CUDA PyTorch from PyTorch's index and the Hugging Face training libraries from the Python
package index, into the git-ignored .venv-trainer with a Python of its own. It is a new outbound path, so it starts only
on his words (the night, a schedule or a task never starts it), every host it downloads from is written in the egress
log before it starts (opt_in "trainer:install"), and the size that came down after. No credentials go anywhere.

"trainer status" reads the job's result line once it is done and keeps what was installed (distill_meta "trainer"),
which "distillation status" and scripts/train/distill.py's train step read. Deleting .venv-trainer removes it.
"""
import base64
import calendar
import json
import re
import time
from typing import Any, Dict, List, Optional

import distill
import self_improve

RESULT_MARK = "=== openfist trainer: "
COMMAND = self_improve.host_python("scripts/train/trainer.py install")   # 11ga PU1b: on OpenFist's own Python
LABEL = "trainer install"
HOLD = "name:trainer"
# 10bc PU2: uv's Python builds come through releases.astral.sh (the URLs in uv's own list), not only GitHub
HOSTS = ("releases.astral.sh", "github.com", "download.pytorch.org", "pypi.org", "files.pythonhosted.org")
OPT_IN = "trainer:install"
KEY = "trainer"
INSTALL_MAX_MINUTES = 180
ABOUT = "about 6 GB"

_INSTALL_RE = re.compile(r"^\s*(?:please\s+)?(?:install|download|set\s+up|get|reinstall|repair)\s+(?:the\s+|a\s+)?"
                         r"(?:specialist\s+|distillation\s+|model\s+)?trainer(?:\s+(?:now|please|for\s+me))?\s*[.!]*\s*$", re.I)
_STATUS_RE = re.compile(r"^\s*(?:(?:what(?:'s|\s+is)\s+the\s+)?trainer(?:'s)?\s+status|is\s+the\s+trainer\s+(?:installed|ready|done|"
                        r"downloaded)(?:\s+yet)?|how(?:'s|\s+is)\s+the\s+trainer(?:\s+(?:install|download)(?:\s+going)?)?|"
                        r"(?:did|has)\s+the\s+trainer\s+(?:finish|install|download)(?:ed)?(?:\s+yet)?)\s*[?.!]*\s*$", re.I)


def parse(goal: str) -> Optional[str]:
    """'install', 'status', or None (not about the trainer)."""
    text = str(goal or "")
    if _INSTALL_RE.match(text):
        return "install"
    if _STATUS_RE.match(text):
        return "status"
    return None


def state(db: Any) -> Dict[str, Any]:
    return distill.meta_get(db, KEY) or {"state": "not_installed"}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _age_minutes(iso: Any) -> float:
    try:
        return (time.time() - calendar.timegm(time.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ"))) / 60.0
    except (TypeError, ValueError):
        return 0.0


def _inner(res: Any) -> Dict[str, Any]:
    import reliability   # lazy: the host-side scripts that import distill never reach this
    return reliability._inner(res)


def _egress(ports: Any, host: str, received: int, reason: str) -> None:
    rec = getattr(ports, "record_egress", None)
    if rec is None:
        return
    try:
        rec(server=host, tool="trainer_install", url=f"https://{host}/", allowed=True, classification="internet", bytes=0,
            received=int(received), reason=reason, opt_in=OPT_IN)
    except Exception:  # noqa: BLE001 -- the log must not break the act it records
        pass


def _ledger(db: Any, ok: bool, summary: str, detail: Optional[Dict[str, Any]] = None) -> None:
    import ledger   # lazy, as above
    ledger.record(db, source="owner", action="trainer.install", target=".venv-trainer", ok=ok, summary=summary[:300], detail=detail)


def parse_result(text: str) -> Optional[Dict[str, Any]]:
    for line in reversed(str(text or "").splitlines()):
        if line.startswith(RESULT_MARK):
            try:
                return json.loads(line[len(RESULT_MARK):])
            except ValueError:
                return None
    return None


def last_step(text: str) -> str:
    steps = [ln[len("[trainer] "):].strip() for ln in str(text or "").splitlines() if ln.startswith("[trainer] ")]
    return steps[-1] if steps else ""


async def install(db: Any, ports: Any) -> Dict[str, Any]:
    """His words start ONE download job; a second ask while it runs reports on the first."""
    st = await refresh(db, ports)
    if st.get("state") == "installing":
        return st
    try:
        res = await ports.execute_tool(tool="job_start", args={"script": COMMAND, "language": "auto", "label": LABEL,
                                                               "holds": [HOLD], "on_busy": "refuse"}, timeout_seconds=60)
    except Exception as exc:  # noqa: BLE001
        res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    r = _inner(res)
    if not bool(r.get("ok", False)) or not r.get("detached"):
        err = str(r.get("error") or r.get("detail") or "the host did not start it")[:200]
        _ledger(db, False, f"could not start: {err}")
        return {"state": "not_started", "why": err}
    for host in HOSTS:   # before anything comes down: where it will come from, and on whose word
        _egress(ports, host, 0, "the owner's words: install the trainer")
    st = {"state": "installing", "log": str(r.get("log") or ""), "job": str(r.get("job") or ""), "started": _now(),
          "previous": st if st.get("state") == "installed" else None}
    distill.meta_set(db, KEY, st)
    _ledger(db, True, f"started: {COMMAND}", {"log": st["log"], "job": st["job"]})
    return {**st, "started_now": True}


async def refresh(db: Any, ports: Any) -> Dict[str, Any]:
    """An install in progress reads its job's log; a finished one is kept. Never raises."""
    st = state(db)
    if st.get("state") != "installing":
        return st
    text = ""
    if st.get("log"):
        try:
            res = await ports.execute_tool(tool="file_fetch", args={"path": st["log"]}, timeout_seconds=30)
            b64 = _inner(res).get("content_base64")
            text = base64.b64decode(b64).decode("utf-8", "replace") if b64 else ""
        except Exception:  # noqa: BLE001 -- unreadable is "still running" until the deadline
            text = ""
    result = parse_result(text)
    if result is None:
        if _age_minutes(st.get("started")) > INSTALL_MAX_MINUTES:
            st = {**st, "state": "lost", "why": f"no result after {INSTALL_MAX_MINUTES} minutes", "finished": _now()}
            distill.meta_set(db, KEY, st)
            _ledger(db, False, st["why"])
        else:
            st = {**st, "step": last_step(text)}
        return st
    done = {**result, "finished": _now(), "log": st.get("log"), "job": st.get("job")}
    if done.get("state") != "installed" and st.get("previous"):
        done["previous"] = st["previous"]
    distill.meta_set(db, KEY, done)
    ok = done.get("state") == "installed"
    if ok:
        _egress(ports, "+".join(HOSTS), int(done.get("size_bytes") or 0), "the trainer's download, as it landed on disk")
    _ledger(db, ok, ("installed: " + ", ".join(f"{k} {v}" for k, v in (done.get("packages") or {}).items())) if ok else
            f"{done.get('state')}: {done.get('why')}", {"card": done.get("card"), "size_bytes": done.get("size_bytes")})
    return done


def line(st: Dict[str, Any]) -> str:
    """One line for "distillation status" and the answer's head."""
    s = str(st.get("state") or "not_installed")
    if s == "installed":
        pk = st.get("packages") or {}
        size = int(st.get("size_bytes") or 0) / 1e9
        return (f"Trainer: ready in .venv-trainer (torch {pk.get('torch', '?')}, CUDA {st.get('cuda') or '?'}, "
                f"transformers {pk.get('transformers', '?')}, peft {pk.get('peft', '?')}, trl {pk.get('trl', '?')}; "
                f"checked on the {st.get('card') or 'card'}; {size:.1f} GB).")
    if s == "installing":
        return ("Trainer: downloading since " + str(st.get("started") or "?") + (f" (now: {st['step']})" if st.get("step") else "")
                + "; say \"trainer status\" to see how it is going.")
    if s in ("failed", "refused", "lost", "not_started"):
        return f"Trainer: the last install {('was refused' if s == 'refused' else 'did not finish')}: {st.get('why') or s}. Say \"install the trainer\" to try again."
    return f"Trainer: not installed. Say \"install the trainer\" to download it ({ABOUT}: CUDA PyTorch and the training libraries)."


def answer(st: Dict[str, Any], started_now: bool = False) -> str:
    s = str(st.get("state") or "")
    if started_now and s == "installing":
        return ("Downloading the trainer now (" + ABOUT + ": a Python of its own, PyTorch with CUDA from PyTorch's index, and "
                "transformers, peft, trl, datasets and accelerate from the Python package index) into .venv-trainer on this PC. "
                "Each of those hosts is in the egress log; no credentials are used, and the host's own Python and the service "
                "are not changed. At the end it checks itself on the card with one training step on a tiny model. "
                "Say \"trainer status\" to see how it is going; deleting .venv-trainer removes it.")
    if s == "installing" and not started_now:
        return "The trainer is already downloading. " + line(st)
    if s == "installed" and st.get("check"):
        chk = st.get("check") or {}
        return line(st) + f" The card check ran one LoRA training step in {chk.get('seconds', '?')} s."
    return line(st)


async def run_step(what: str, db: Any, ports: Any) -> Dict[str, Any]:
    if what == "install":
        st = await install(db, ports)
        text = answer(st, started_now=bool(st.pop("started_now", False))) \
            if st.get("state") != "not_started" else f"I could not start the trainer's download: {st.get('why')}."
    else:
        st = await refresh(db, ports)
        text = answer(st)
    public = {"trainer": st.get("state"), "packages": st.get("packages") or {}}
    return {"key": "distill", "ok": st.get("state") not in ("not_started", "failed", "lost"), "result": public, "public": public,
            "summary": text}


def hosts() -> List[str]:
    return list(HOSTS)
