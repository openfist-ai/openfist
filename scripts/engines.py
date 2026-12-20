r"""Local inference engines and the models they load, pinned (REQUIREMENTS 11gf, PLAN 10bh LU3).

A bigger brain on the same card: an engine that keeps a mixture-of-experts model's experts in RAM (llama.cpp's
`--n-cpu-moe`, later Magnitude and KTransformers) and a model too large for the card alone. Everything this script may
download is named in `locks/engines.json` by version, URL, size and sha256 (a model at a fixed Hugging Face revision,
ungated only); nothing outside that list comes down. Everything it keeps lives in one git-ignored folder:

    .openfist-engines/
        downloads/           an engine's archives, checked, kept until it is unpacked
        <engine>-<version>/  an engine, unpacked
        models/<name>/       a model's files, checked
        egress.jsonl         one line per download host, written before anything comes down (no credentials go anywhere)
        status.json          what is installed and fetched, written after each step

Commands (one result line, RESULT_MARK + JSON):

    python scripts/engines.py status
    python scripts/engines.py install <engine>     # e.g. llama.cpp
    python scripts/engines.py fetch <model>        # resumes a partial file; a long one runs as a detached host job
    python scripts/engines.py measure <model> [--n-cpu-moe N] [--ctx N] [--card-free] [--load-mode M] [--moe-cache-fit]
                                                   # LU3 (b): llama-server on loopback; cold load, first answer,
                                                   # prefill and decode at OpenFist's median and p90 call, a
                                                   # schema-constrained answer, how fast the card comes back

`measure` never runs in the night window (01:30-06:30 local), while his game has the card (`loop.py playing`) or while
he is at the PC (the bench's away rule), each asked before it starts and between calls: the server stops at once. Its record goes to
`.openfist-engines/measure/`. `--card-free` takes the models Ollama keeps on the card off it first (keep_alive 0, the
same loopback address as the night's model swap) and loads each back afterwards with the time it had left; the other
flags are passed to llama-server as they are.

A file whose hash differs is deleted and the step fails; a fetch that would take the models past the manifest's budget
(300 GB) is refused before anything comes down.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from install import quiet_popen, quiet_run  # noqa: E402  (no console window flashes on his screen)
MANIFEST = REPO / "locks" / "engines.json"
HOME = REPO / ".openfist-engines"
RESULT_MARK = "=== openfist engines: "
OPT_IN = "engines:lu3"
REASON = ("the owner's words 2026-12-18: download stuff, install it, test as you go (REQUIREMENTS 11gf.7, "
          "PLAN 10bh LU3)")
CHUNK = 8 * 1024 * 1024
USER_AGENT = "openfist-engines"


class EngineError(Exception):
    pass


def say(line: str) -> None:
    """A progress line, flushed (a host job's log is a pipe, which buffers)."""
    print(line, flush=True)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def load_manifest(path: Path = MANIFEST) -> Dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    for kind in ("engines", "models"):
        for name, item in data.get(kind, {}).items():
            for f in item.get("files", []):
                sha = str(f.get("sha256", ""))
                if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha) or int(f.get("size", 0)) <= 0:
                    raise EngineError(f"{kind} {name}: every file needs a size and a lowercase sha256")
            if kind == "models" and len(str(item.get("revision", ""))) != 40:
                raise EngineError(f"model {name}: a fixed 40-character revision, never a branch")
    return data


def model_url(model: Dict[str, Any], f: Dict[str, Any]) -> str:
    return "https://huggingface.co/{}/resolve/{}/{}".format(
        model["repo"], model["revision"], urllib.parse.quote(f["path"]))


def inside(base: Path, rel: str) -> Path:
    """`rel` under `base`, or EngineError (a manifest path or an archive entry never escapes its folder)."""
    target = (base / rel).resolve()
    if target != base.resolve() and base.resolve() not in target.parents:
        raise EngineError(f"refused a path outside {base.name}: {rel}")
    return target


def egress(home: Path, url: str, what: str) -> None:
    home.mkdir(parents=True, exist_ok=True)
    line = {"at": _now(), "host": urllib.parse.urlsplit(url).hostname, "tool": "engines", "what": what,
            "opt_in": OPT_IN, "reason": REASON, "credentials": False}
    with open(home / "egress.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def _open(url: str, start: int):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    if start:
        req.add_header("Range", f"bytes={start}-")
    return urllib.request.urlopen(req, timeout=60)


def download(home: Path, url: str, dest: Path, size: int, sha256: str, what: str,
             opener: Callable[[str, int], Any] = _open, log: Callable[[str], None] = say) -> Path:
    """`url` to `dest`, checked against `size` and `sha256`; resumes `dest`.part. Egress line first."""
    if dest.exists() and dest.stat().st_size == size and sha256_of(dest) == sha256:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    start = part.stat().st_size if part.exists() else 0
    if start > size:
        part.unlink()
        start = 0
    egress(home, url, what)
    if start < size:
        resp = opener(url, start)
        status = getattr(resp, "status", 200)
        if start and status != 206:
            start = 0  # the server ignored the range: start over
        with resp, open(part, "ab" if start else "wb") as out:
            got, shown = start, start
            while True:
                block = resp.read(CHUNK)
                if not block:
                    break
                out.write(block)
                got += len(block)
                if got - shown >= 1024 ** 3:
                    log(f"{dest.name}: {got / 1e9:.1f} of {size / 1e9:.1f} GB")
                    shown = got
    if part.stat().st_size != size or sha256_of(part) != sha256:
        part.unlink()
        raise EngineError(f"{dest.name}: size or sha256 differs from the manifest; deleted")
    part.replace(dest)
    return dest


def models_bytes(home: Path) -> int:
    folder = home / "models"
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()) if folder.exists() else 0


def check_budget(manifest: Dict[str, Any], name: str, home: Path) -> int:
    """Bytes still to come for model `name`; EngineError when they would pass the budget."""
    model = manifest["models"][name]
    folder = home / "models" / name
    todo = 0
    for f in model["files"]:
        have = inside(folder, f["path"])
        part = have.with_name(have.name + ".part")
        done = have.stat().st_size if have.exists() else (part.stat().st_size if part.exists() else 0)
        todo += max(0, int(f["size"]) - done)
    budget = int(float(manifest.get("budget_gb", 300)) * 1e9)
    if models_bytes(home) + todo > budget:
        raise EngineError(f"{name}: {todo / 1e9:.1f} GB more would pass the {budget / 1e9:.0f} GB model budget")
    return todo


def unpack(archive: Path, target: Path) -> None:
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            dest = inside(target, info.filename)
            if info.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(dest, "wb") as out:
                while True:
                    block = src.read(CHUNK)
                    if not block:
                        break
                    out.write(block)


def engine_dir(home: Path, name: str, engine: Dict[str, Any]) -> Path:
    return home / f"{name}-{engine['version']}"


def install(manifest: Dict[str, Any], name: str, home: Path = HOME, opener=_open) -> Dict[str, Any]:
    if name not in manifest.get("engines", {}):
        raise EngineError(f"no engine {name!r} in the manifest")
    engine = manifest["engines"][name]
    target = engine_dir(home, name, engine)
    server = target / engine["server"]
    if not server.exists():
        for f in engine["files"]:
            archive = inside(home / "downloads", Path(urllib.parse.urlsplit(f["url"]).path).name)
            download(home, f["url"], archive, int(f["size"]), f["sha256"], f"engine {name}", opener)
            unpack(archive, target)
        if not server.exists():
            raise EngineError(f"{name}: {engine['server']} not found after unpacking")
        for f in engine["files"]:
            inside(home / "downloads", Path(urllib.parse.urlsplit(f["url"]).path).name).unlink(missing_ok=True)
    return {"engine": name, "version": engine["version"], "server": str(server.relative_to(home))}


def fetch(manifest: Dict[str, Any], name: str, home: Path = HOME, opener=_open) -> Dict[str, Any]:
    if name not in manifest.get("models", {}):
        raise EngineError(f"no model {name!r} in the manifest")
    model = manifest["models"][name]
    todo = check_budget(manifest, name, home)
    folder = home / "models" / name
    for f in model["files"]:
        download(home, model_url(model, f), inside(folder, f["path"]), int(f["size"]), f["sha256"],
                 f"model {name}", opener)
    return {"model": name, "fetched_gb": round(todo / 1e9, 1), "first": str(inside(folder, model["files"][0]["path"])
                                                                             .relative_to(home))}


def status(manifest: Dict[str, Any], home: Path = HOME) -> Dict[str, Any]:
    engines = {n: (engine_dir(home, n, e) / e["server"]).exists() for n, e in manifest.get("engines", {}).items()}
    models = {}
    for n, m in manifest.get("models", {}).items():
        folder = home / "models" / n
        models[n] = all(inside(folder, f["path"]).exists() for f in m["files"])
    return {"engines": engines, "models": models, "models_gb": round(models_bytes(home) / 1e9, 1),
            "budget_gb": manifest.get("budget_gb", 300)}


def _write_status(home: Path, result: Dict[str, Any]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "status.json").write_text(json.dumps(dict(result, at=_now()), indent=1), encoding="utf-8")


# LU3 (b): OpenFist's own call sizes (`llm_calls`, 1,732 calls to 2026-12-18): the median and the p90 call.
CALLS = {"median": (1849, 100), "p90": (5605, 487)}
P90_TARGET_S = 10.0
NIGHT = (datetime.time(1, 30), datetime.time(6, 30))
PORT = 8094
PLANNER_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["tool", "args", "why"],
                  "properties": {"tool": {"enum": ["app_launch", "window_focus", "type_text", "file_write", "done"]},
                                 "args": {"type": "object"}, "why": {"type": "string"}}}
FILLER = ("The owner asked OpenFist to open the report, read the totals for each month, copy them into a new "
          "spreadsheet, save it in Documents and say where it went. ")


def in_night(now: Optional[datetime.time] = None) -> bool:
    now = now or datetime.datetime.now().time()
    return NIGHT[0] <= now < NIGHT[1]


def card_free() -> bool:
    """`loop.py playing`: exit 0 = no game of his and the card not lent (1 = his, 2 = could not tell: not free)."""
    loop = REPO / "scripts" / "selfimprove" / "loop.py"
    return quiet_run([sys.executable, "-B", str(loop), "playing"], capture_output=True, timeout=120).returncode == 0


def owner_here() -> str:
    """Why not now ('' = he is away): the bench's own presence rule (`run_bench.owner_back`; unknown is not away).
    A 70 GB model fills the card and most of RAM, so his desktop would page: measure runs only while he is away."""
    sys.path.insert(0, str(REPO / "scripts" / "bench"))
    import run_bench  # noqa: E402  (the bench's presence helpers ask the host agent's owner_presence)
    return run_bench.owner_back(run_bench.owner_presence(), None)


def gpu_used_mib() -> int:
    out = quiet_run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=30)
    return int((out.stdout or "0").split()[0])


def _post(url: str, body: Dict[str, Any], timeout: float = 600) -> Dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def prompt_of(tokens: int, count: Callable[[str], int]) -> str:
    """Filler text of about `tokens` tokens (counted by the server's own tokenizer)."""
    per = max(1, count(FILLER))
    text = FILLER * max(1, tokens // per)
    return text + FILLER[: max(0, (tokens - count(text)) * 4)]


def check_schema_answer(text: str) -> bool:
    try:
        obj = json.loads(text)
    except ValueError:
        return False
    props = PLANNER_SCHEMA["properties"]
    return (isinstance(obj, dict) and set(obj) == set(PLANNER_SCHEMA["required"])
            and obj["tool"] in props["tool"]["enum"] and isinstance(obj["args"], dict) and isinstance(obj["why"], str))


def _ollama(path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 15.0) -> Any:
    """The model runtime on this PC (loopback): the night's own helper, so its address is read in one place."""
    sys.path.insert(0, str(REPO / "scripts" / "selfimprove"))
    import loop  # noqa: E402
    return loop._ollama(path, body, timeout)


def keep_for(expires_at: str, now: Optional[datetime.datetime] = None) -> Any:
    """The keep_alive that gives a model back the time it had left: -1 (forever) past a year, else whole seconds."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        stamp = datetime.datetime.fromisoformat(expires_at.split(".")[0].rstrip("Z") + "+00:00")
    except (ValueError, AttributeError):
        return "30m"
    left = (stamp - now).total_seconds()
    return -1 if left > 365 * 86400 else max(60, int(left))


def free_card(log: Callable[[str], None] = say, ollama: Callable[..., Any] = None) -> List[Dict[str, Any]]:
    """Every model Ollama keeps loaded off the card (keep_alive 0); returns what to load back ({model, keep})."""
    ollama = ollama or _ollama
    loaded = [{"model": m["name"], "keep": keep_for(m.get("expires_at", ""))}
              for m in (ollama("/api/ps") or {}).get("models", [])]
    for m in loaded:
        ollama("/api/generate", {"model": m["model"], "keep_alive": 0}, timeout=120)
        log(f"unloaded {m['model']} (keep_alive back to {m['keep']} afterwards)")
    return loaded


def give_back(loaded: List[Dict[str, Any]], log: Callable[[str], None] = say, ollama: Callable[..., Any] = None) -> List[str]:
    """Load back what free_card took off; best effort, each failure named (the service loads on its first call anyway)."""
    ollama = ollama or _ollama
    failed = []
    for m in loaded:
        try:
            ollama("/api/generate", {"model": m["model"], "keep_alive": m["keep"]}, timeout=600)
            log(f"loaded {m['model']} back")
        except Exception as exc:  # noqa: BLE001
            failed.append(m["model"])
            log(f"could not load {m['model']} back: {str(exc)[:120]}")
    return failed


def measure(manifest: Dict[str, Any], name: str, n_cpu_moe: Optional[int] = None, ctx: int = 8192,
            home: Path = HOME, log: Callable[[str], None] = say, card_free_first: bool = False,
            load_mode: Optional[str] = None, moe_cache_fit: bool = False) -> Dict[str, Any]:
    if name not in manifest.get("models", {}):
        raise EngineError(f"no model {name!r} in the manifest")
    model = manifest["models"][name]
    engine = manifest["engines"][model["engine"]]
    server = engine_dir(home, model["engine"], engine) / engine["server"]
    first = inside(home / "models" / name, model["files"][0]["path"])
    if not server.exists() or not status(manifest, home)["models"].get(name):
        raise EngineError(f"{name}: install the engine and fetch the model first")
    if in_night():
        raise EngineError("the night window (01:30-06:30) belongs to the self-improvement night")
    if not card_free():
        raise EngineError("the card is his (a game, or lent): nothing started")
    why = owner_here()
    if why:
        raise EngineError(f"{why}: nothing started")
    base = f"http://127.0.0.1:{PORT}"
    out_dir = home / "measure"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    cmd = [str(server), "-m", str(first), "-c", str(ctx), "--host", "127.0.0.1", "--port", str(PORT),
           "--no-webui", "--jinja", "--fit", "on"]
    if n_cpu_moe is not None:
        cmd += ["--n-cpu-moe", str(n_cpu_moe)]
    if load_mode:
        cmd += ["--load-mode", load_mode]
    if moe_cache_fit:
        cmd += ["--moe-cache-fit"]
    loaded = free_card(log) if card_free_first else []
    rec: Dict[str, Any] = {"model": name, "engine": f"{model['engine']} {engine['version']}", "ctx": ctx,
                           "n_cpu_moe": n_cpu_moe, "load_mode": load_mode, "moe_cache_fit": moe_cache_fit,
                           "card_freed": [m["model"] for m in loaded], "started": _now(),
                           "gpu_before_mib": gpu_used_mib(), "calls": {}}
    server_log = out_dir / f"server-{stamp}.log"
    t0 = time.monotonic()
    try:
        with open(server_log, "wb") as sl:
            proc = quiet_popen(cmd, stdout=sl, stderr=subprocess.STDOUT, cwd=str(server.parent))
    except OSError:
        give_back(loaded, log)
        raise
    try:
        while True:
            if proc.poll() is not None:
                raise EngineError(f"llama-server ended (exit {proc.returncode}) while loading; see {server_log.name}")
            try:
                with urllib.request.urlopen(base + "/health", timeout=5) as r:
                    if r.status == 200:
                        break
            except (OSError, ValueError):
                pass
            if time.monotonic() - t0 > 1800:
                raise EngineError("not ready after 30 minutes")
            time.sleep(2)
        rec["cold_load_s"] = round(time.monotonic() - t0, 1)
        rec["gpu_loaded_mib"] = gpu_used_mib()
        log(f"loaded in {rec['cold_load_s']} s")

        def count(text: str) -> int:
            return len(_post(base + "/tokenize", {"content": text}, 60)["tokens"])

        t = time.monotonic()
        _post(base + "/completion", {"prompt": "Say hello.", "n_predict": 8, "cache_prompt": False})
        rec["first_answer_s"] = round(time.monotonic() - t, 2)
        for label, (p_tokens, a_tokens) in CALLS.items():
            why = "" if card_free() else "the card is his"
            why = why or owner_here()
            if why:
                raise EngineError(f"{why}: stopped")
            t = time.monotonic()
            r = _post(base + "/completion", {"prompt": prompt_of(p_tokens, count), "n_predict": a_tokens,
                                             "ignore_eos": True, "cache_prompt": False})
            tm = r.get("timings", {})
            rec["calls"][label] = {"wall_s": round(time.monotonic() - t, 2), "prompt_n": tm.get("prompt_n"),
                                   "prefill_tps": round(tm.get("prompt_per_second", 0), 1),
                                   "answer_n": tm.get("predicted_n"),
                                   "decode_tps": round(tm.get("predicted_per_second", 0), 1)}
            log(f"{label}: {rec['calls'][label]}")
        t = time.monotonic()
        r = _post(base + "/v1/chat/completions", {
            "messages": [{"role": "user", "content": "Plan the next step: open Notepad and type a shopping list. "
                                                    "Answer with the tool, its arguments and why."}],
            "max_tokens": 200, "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "step", "schema": PLANNER_SCHEMA}}})
        text = r["choices"][0]["message"].get("content") or ""
        rec["schema"] = {"wall_s": round(time.monotonic() - t, 2), "valid": check_schema_answer(text),
                         "answer": text[:300]}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
        t = time.monotonic()
        while time.monotonic() - t < 120 and gpu_used_mib() > rec["gpu_before_mib"] + 512:
            time.sleep(1)
        rec["card_back_s"] = round(time.monotonic() - t, 1)
        if loaded:
            rec["given_back_failed"] = give_back(loaded, log)
        rec["server_log"] = server_log.name
        p90 = rec["calls"].get("p90", {}).get("wall_s")
        rec["p90_call_s"] = p90
        rec["p90_under_target"] = p90 is not None and p90 < P90_TARGET_S
        rec["ended"] = _now()
        (out_dir / f"measure-{name}-{stamp}.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return rec


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["status", "install", "fetch", "measure"])
    ap.add_argument("name", nargs="?")
    ap.add_argument("--n-cpu-moe", type=int, default=None)
    ap.add_argument("--ctx", type=int, default=8192)
    ap.add_argument("--card-free", action="store_true", help="measure: Ollama's models off the card first, back after")
    ap.add_argument("--load-mode", choices=["auto", "none", "mmap", "mlock", "mmap+mlock"], default=None)
    ap.add_argument("--moe-cache-fit", action="store_true")
    args = ap.parse_args(argv)
    try:
        manifest = load_manifest()
        if args.command == "install":
            result = install(manifest, args.name or "")
        elif args.command == "fetch":
            result = fetch(manifest, args.name or "")
        elif args.command == "measure":
            result = {"measure": measure(manifest, args.name or "", args.n_cpu_moe, args.ctx,
                                         card_free_first=args.card_free, load_mode=args.load_mode,
                                         moe_cache_fit=args.moe_cache_fit)}
        else:
            result = {}
        result = dict(result, ok=True, status=status(manifest))
        _write_status(HOME, result)
    except (EngineError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "error": str(exc)}
    print(RESULT_MARK + json.dumps(result), flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
