r"""An Ollama-shaped front for a model llama-server serves (PLAN 10bh LU3 (d2), REQUIREMENTS 11gf).

The service talks to its model only through Ollama's API, at the one address `get_llm_api()` gives (OPENFIST_LLM_API,
with OPENFIST_LLM_API_FALLBACKS behind it). A model too large for the `llm` container's VM and disk (LU3 (d1)) runs on
the PC instead, in llama-server from `.openfist-engines`; this front makes it look like one more Ollama model, so the
swap is a setting and no service code changes:

    the model's tag (lu3-<model>:latest)   ->  llama-server on 127.0.0.1, started on first use, the request
                                               translated to /v1/chat/completions and the answer back into Ollama's shape
    every other model and path              ->  the PC's own Ollama (loopback), passed through unchanged

One card: before llama-server starts, Ollama's loaded models go off the card; before a passed-through call loads
another model, llama-server stops; keep_alive 0 for the tag (the game courtesy's unload) stops it, and so do 30 idle
minutes. It never starts while the card is his (`loop.py playing`): the call gets a 503 and the service's fallback
endpoint answers. Everything listens on 127.0.0.1 only (the container reaches it at host.docker.internal through the
container runtime's own tunnel); nothing here leaves the PC.

Run through engines.py: `python scripts/engines.py serve <model> [--port 11435] [--ctx 16384]`.
"""
from __future__ import annotations

import datetime
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

IDLE_SECONDS = 30 * 60
LOOPBACK = ("127.0.0.1", "localhost", "::1")
# Ollama sampling options with a llama-server (OpenAI-shaped) twin; num_ctx is the server's own -c, so it is not sent.
_OPTIONS = {"temperature": "temperature", "top_p": "top_p", "top_k": "top_k", "min_p": "min_p", "seed": "seed",
            "stop": "stop", "repeat_penalty": "repeat_penalty", "presence_penalty": "presence_penalty",
            "frequency_penalty": "frequency_penalty"}

Reply = Tuple[int, str, bytes]   # status, content type, body


def same_tag(a: Any, b: Any) -> bool:
    """Ollama names: `x` and `x:latest` are one model."""
    def norm(s: Any) -> str:
        s = str(s or "").strip().lower()
        return s if ":" in s else s + ":latest"
    return bool(str(a or "").strip()) and norm(a) == norm(b)


def is_unload(body: Dict[str, Any]) -> bool:
    """Ollama's unload: keep_alive 0 and nothing to answer."""
    keep = body.get("keep_alive")
    zero = keep in (0, "0", "0s", "0m") or (isinstance(keep, (int, float)) and keep == 0)
    return zero and not body.get("prompt") and not body.get("messages")


def wants_answer(body: Dict[str, Any]) -> bool:
    return bool(body.get("prompt") or body.get("messages"))


def to_openai(path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """An Ollama /api/chat or /api/generate body -> a llama-server /v1/chat/completions body."""
    if path == "/api/chat":
        messages = [{"role": str(m.get("role") or "user"), "content": str(m.get("content") or "")}
                    for m in body.get("messages") or [] if isinstance(m, dict)]
    else:
        messages = ([{"role": "system", "content": str(body["system"])}] if body.get("system") else [])
        messages.append({"role": "user", "content": str(body.get("prompt") or "")})
    out: Dict[str, Any] = {"messages": messages, "stream": False}
    opts = body.get("options") or {}
    for src, dst in _OPTIONS.items():
        if opts.get(src) is not None:
            out[dst] = opts[src]
    n = opts.get("num_predict")
    if isinstance(n, int) and n > 0:
        out["max_tokens"] = n
    fmt = body.get("format")
    if fmt == "json":
        out["response_format"] = {"type": "json_object"}
    elif isinstance(fmt, dict):
        out["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": fmt}}
    if body.get("logprobs"):
        out["logprobs"] = True
        if body.get("top_logprobs"):
            out["top_logprobs"] = int(body["top_logprobs"])
    if body.get("think") is not True:
        # Only an explicit think: true thinks. The service sends think: false only to the families it knows (its
        # no-think list); a new family left to think spent the whole num_predict out of sight and answered "" (the
        # bench 2026-12-20: info.conversational, 256 answer tokens, no text).
        out["chat_template_kwargs"] = {"enable_thinking": False}
    return out


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def from_openai(path: str, tag: str, resp: Dict[str, Any], wall_ns: int) -> Dict[str, Any]:
    """A llama-server answer -> Ollama's: the text, the done reason, the token counts and durations (nanoseconds)."""
    choice = (resp.get("choices") or [{}])[0] or {}
    text = str(((choice.get("message") or {}).get("content")) or "")
    usage = resp.get("usage") or {}
    timings = resp.get("timings") or {}
    out: Dict[str, Any] = {
        "model": tag, "created_at": _now_iso(), "done": True,
        "done_reason": "length" if choice.get("finish_reason") == "length" else "stop",
        "total_duration": wall_ns, "load_duration": 0,
        "prompt_eval_count": int(usage.get("prompt_tokens") or timings.get("prompt_n") or 0),
        "prompt_eval_duration": int(float(timings.get("prompt_ms") or 0) * 1e6),
        "eval_count": int(usage.get("completion_tokens") or timings.get("predicted_n") or 0),
        "eval_duration": int(float(timings.get("predicted_ms") or 0) * 1e6),
    }
    if path == "/api/chat":
        out["message"] = {"role": "assistant", "content": text}
    else:
        out["response"] = text
    lp = (choice.get("logprobs") or {}).get("content")
    if isinstance(lp, list):
        out["logprobs"] = [{"token": e.get("token"), "logprob": e.get("logprob"),
                            "top_logprobs": [{"token": a.get("token"), "logprob": a.get("logprob")}
                                             for a in e.get("top_logprobs") or []]}
                           for e in lp if isinstance(e, dict)]
    return out


def _json(status: int, obj: Any) -> Reply:
    return status, "application/json", json.dumps(obj).encode("utf-8")


class Face:
    """The routing and the card's one owner at a time; every side effect is a callable, so the tests need no server.

    backend:   start() / stop() / running() / chat(openai_body) -> dict
    upstream:  (method, path, body bytes) -> Reply, the PC's own Ollama
    card_free: () -> bool (`loop.py playing` exit 0); free_card: () -> what it took (Ollama's loaded models off the
    card); give_back: (what free_card took) -> None, when llama-server stops and no other model is asking for the card
    """

    def __init__(self, tag: str, size: int, backend: Any, upstream: Callable[[str, str, bytes], Reply],
                 card_free: Callable[[], bool], free_card: Callable[[], Any], log: Callable[[str], None] = print,
                 idle_seconds: float = IDLE_SECONDS, clock: Callable[[], float] = time.monotonic,
                 give_back: Optional[Callable[[Any], Any]] = None):
        self.tag, self.size, self.backend, self.upstream = tag, size, backend, upstream
        self.card_free, self.free_card, self.log = card_free, free_card, log
        self.idle_seconds, self.clock = idle_seconds, clock
        self.lock = threading.RLock()
        self.last_used = clock()
        self.give_back, self.taken = give_back, None

    # -- the card ------------------------------------------------------------------------------------------------
    def stop(self, why: str, give_back: bool = True) -> None:
        """llama-server off the card; what it took from Ollama goes back unless another model is asking for it."""
        with self.lock:
            if self.backend.running():
                self.backend.stop()
                self.log(f"llama-server stopped: {why}")
            taken, self.taken = self.taken, None
            if taken and give_back and self.give_back:
                try:
                    self.give_back(taken)
                except Exception as exc:  # noqa: BLE001 -- the service loads its model on its next call anyway
                    self.log(f"could not give the card back: {str(exc)[:160]}")

    def ensure_running(self) -> Optional[Reply]:
        """None when llama-server is up; else the reply that says why it is not (503: the fallback answers)."""
        if self.backend.running():
            return None
        if not self.card_free():
            self.log("not started: the card is the owner's (a game, or lent)")
            return _json(503, {"error": "the card is the owner's right now; OpenFist's own model stays off it"})
        self.taken = self.free_card() or self.taken
        t0 = self.clock()
        self.backend.start()
        self.log(f"llama-server started for {self.tag} in {self.clock() - t0:.1f} s")
        return None

    def tick(self) -> None:
        """The idle rule, called every half minute."""
        with self.lock:
            if self.backend.running() and self.clock() - self.last_used > self.idle_seconds:
                self.stop(f"idle {int(self.idle_seconds // 60)} min")

    # -- requests ------------------------------------------------------------------------------------------------
    def handle(self, method: str, path: str, raw: bytes) -> Reply:
        path = urllib.parse.urlsplit(path).path.rstrip("/") or "/"
        body: Dict[str, Any] = {}
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                body = {}
        if not isinstance(body, dict):
            body = {}
        model = body.get("model") or body.get("name")
        if method == "POST" and path in ("/api/chat", "/api/generate") and same_tag(model, self.tag):
            return self._serve(path, body)
        if method == "POST" and path == "/api/show" and same_tag(model, self.tag):
            return _json(200, {"details": {"format": "gguf", "family": "llama.cpp"}, "model_info": {},
                               "capabilities": ["completion"]})
        if method == "POST" and path in ("/api/chat", "/api/generate") and not is_unload(body):
            self.stop(f"the card goes to Ollama for {model}", give_back=False)
        if method == "GET" and path in ("/api/ps", "/api/tags"):
            return self._listed(path, method, raw)
        return self.upstream(method, path, raw)

    def _serve(self, path: str, body: Dict[str, Any]) -> Reply:
        with self.lock:
            if is_unload(body):
                self.stop("unloaded (keep_alive 0)")
                return _json(200, {"model": self.tag, "created_at": _now_iso(), "response": "", "done": True,
                                   "done_reason": "unload"})
            refused = self.ensure_running()
            if refused:
                return refused
            self.last_used = self.clock()
            if not wants_answer(body):   # Ollama's warm-up: load and say so
                return _json(200, {"model": self.tag, "created_at": _now_iso(), "response": "", "done": True,
                                   "done_reason": "load"})
            t0 = time.perf_counter_ns()
            try:
                resp = self.backend.chat(to_openai(path, body))
            except Exception as exc:  # noqa: BLE001 -- the service reads the error and fails over
                self.log(f"llama-server call failed: {str(exc)[:160]}")
                return _json(502, {"error": f"llama-server: {str(exc)[:300]}"})
            self.last_used = self.clock()
            return _json(200, from_openai(path, self.tag, resp, time.perf_counter_ns() - t0))

    def _listed(self, path: str, method: str, raw: bytes) -> Reply:
        """Ollama's own list, plus the tag: always in /api/tags, in /api/ps while llama-server holds the card."""
        status, ctype, data = self.upstream(method, path, raw)
        try:
            listed = json.loads(data.decode("utf-8") or "{}") if status == 200 else {"models": []}
        except ValueError:
            listed = {"models": []}
        models: List[Dict[str, Any]] = [m for m in listed.get("models") or [] if isinstance(m, dict)]
        if path == "/api/tags" or self.backend.running():
            entry = {"name": self.tag, "model": self.tag, "size": self.size, "digest": "",
                     "details": {"format": "gguf", "family": "llama.cpp"}}
            if path == "/api/ps":
                entry.update(size_vram=self.size, expires_at="2318-01-01T00:00:00Z")
            models = [m for m in models if not same_tag(m.get("name") or m.get("model"), self.tag)] + [entry]
        return _json(200, {**listed, "models": models})


def loopback_only(url: str) -> str:
    """The upstream Ollama is on this PC or the front refuses to start (it is never a path off the machine)."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host not in LOOPBACK:
        raise ValueError(f"the upstream Ollama must be on this PC (loopback), not {host!r}")
    return url.rstrip("/")


def http_upstream(base: str, timeout: float = 1800.0) -> Callable[[str, str, bytes], Reply]:
    base = loopback_only(base)

    def call(method: str, path: str, raw: bytes) -> Reply:
        req = urllib.request.Request(base + path, data=raw or None, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.headers.get("Content-Type", "application/json"), r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Content-Type", "application/json"), exc.read()
        except OSError as exc:
            return _json(502, {"error": f"the PC's Ollama: {str(exc)[:200]}"})
    return call


def serve_forever(face: Face, port: int, log: Callable[[str], None] = print) -> None:
    """127.0.0.1 only; the idle rule every 30 s; ends on Ctrl+C or the host job's stop (llama-server stopped too)."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _do(self, method: str) -> None:
            n = int(self.headers.get("Content-Length") or 0)
            status, ctype, data = face.handle(method, self.path, self.rfile.read(n) if n else b"")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            self._do("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._do("POST")

        def do_DELETE(self) -> None:  # noqa: N802
            self._do("DELETE")

        def do_HEAD(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    stop = threading.Event()

    def idle() -> None:
        while not stop.wait(30):
            face.tick()
    threading.Thread(target=idle, daemon=True).start()
    log(f"serving {face.tag} on 127.0.0.1:{port}; other models pass through to the PC's Ollama")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        face.stop("the front stopped")
        httpd.server_close()
