#!/usr/bin/env python3
"""browser-address.py -- 11fi: the address start-stack prints is checked the way a browser opens it.

Alex's Mac, 2026-11-29: start-stack said "Open Fist: http://localhost:8080" and which-build said MATCH -- but it
asked 127.0.0.1 -- and the browser could not open http://localhost:8080. A browser turns "localhost" into every
address the machine lists for it (::1 first on a Mac) and moves on to the next one only when an address refuses
outright or does not connect at all. Rancher Desktop on a Mac publishes container ports on IPv4 only
(rancher-desktop #2062), so when something on ::1 accepts the connection and then drops it, never answers, or is
another program, the browser stops there while every IPv4 check passes.

This tries each address the name resolves to, in the order the system lists them, the way a browser does, and
says which address opens OpenFist:

  exit 0  the URL as given opens OpenFist            (last line: USE <the URL>)
  exit 3  it does not, but another address does      (last line: USE <that address>)
  exit 2  nothing there answers as OpenFist

Standard library only, so it runs on the python3 a Mac ships.
"""
import argparse
import json
import shutil
import socket
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

CONNECT_TIMEOUT = 2.0
READ_TIMEOUT = 15.0          # /health can take a few seconds while the model loads (11fe)
BROWSER_MOVES_ON = ("refused", "unreachable")
REASON = {
    "dropped": "accepts the connection and drops it",
    "silent": "accepts the connection and never answers",
    "other": "is another program",
}

Candidate = Tuple[int, Tuple[Any, ...]]


def candidates(host: str, port: int) -> List[Candidate]:
    """(family, sockaddr) in the order the system lists them -- the order a browser tries them."""
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return []
    seen, out = set(), []
    for family, _type, _proto, _canon, sockaddr in infos:
        key = (family, sockaddr[0], sockaddr[1])
        if key not in seen:
            seen.add(key)
            out.append((family, sockaddr))
    return out


def _dechunk(body: bytes) -> bytes:
    out, rest = b"", body
    while rest:
        size_line, _, rest = rest.partition(b"\r\n")
        try:
            size = int(size_line.split(b";")[0].strip() or b"0", 16)
        except ValueError:
            return body
        if size == 0:
            break
        out, rest = out + rest[:size], rest[size + 2:]
    return out


def classify(data: bytes) -> Dict[str, Any]:
    """An HTTP answer: OpenFist's /health carries its build fingerprint; anything else is another program."""
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1", "replace").split("\r\n")
    parts = lines[0].split(" ", 2)
    if not parts[0].startswith("HTTP/"):
        return {"result": "other", "status": 0, "server": "not HTTP"}
    code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    if "chunked" in headers.get("transfer-encoding", "").lower():
        body = _dechunk(body)
    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    if code == 200 and isinstance(doc, dict) and "build" in doc:
        return {"result": "openfist", "status": code}
    return {"result": "other", "status": code, "server": headers.get("server", "")}


def probe(family: int, sockaddr: Tuple[Any, ...], host_header: str,
          connect_timeout: float = CONNECT_TIMEOUT, read_timeout: float = READ_TIMEOUT) -> Dict[str, Any]:
    """What a browser gets from this one address: refused | unreachable | dropped | silent | other | openfist."""
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(connect_timeout)
    try:
        sock.connect(sockaddr)
    except ConnectionRefusedError:
        sock.close()
        return {"result": "refused"}
    except OSError as exc:                       # includes socket.timeout: the browser moves on here too
        sock.close()
        return {"result": "unreachable", "detail": str(exc)}
    data, error = b"", ""
    try:
        sock.settimeout(read_timeout)
        sock.sendall(("GET /health HTTP/1.1\r\nHost: %s\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
                      % host_header).encode("ascii"))
        while len(data) < 262144:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    except socket.timeout:
        error = "silent"
    except OSError:                              # reset by the other end
        error = "dropped"
    finally:
        sock.close()
    if not data:
        return {"result": error or "dropped"}
    return classify(data)


def _url_for(family: int, sockaddr: Tuple[Any, ...]) -> str:
    ip = sockaddr[0]
    return "http://%s:%d" % (("[%s]" % ip) if family == socket.AF_INET6 else ip, sockaddr[1])


def _name(family: int, sockaddr: Tuple[Any, ...]) -> str:
    return str(sockaddr[0])


def listeners(port: int) -> List[str]:
    """Who listens on the port, where lsof exists (a Mac, most Linux) -- best effort, never fatal."""
    if not shutil.which("lsof"):
        return []
    try:
        out = subprocess.run(["lsof", "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 9:
            rows.append("%s (pid %s) on %s" % (cols[0], cols[1], cols[8]))
    return rows


def verdict(url: str, cands: List[Candidate],
            probe_fn: Callable[..., Dict[str, Any]] = probe,
            listeners_fn: Callable[[int], List[str]] = listeners) -> Tuple[int, Optional[str], List[str]]:
    parts = urlsplit(url)
    host, port = parts.hostname or "localhost", parts.port or 80
    results = [(f, sa, probe_fn(f, sa, parts.netloc)) for f, sa in cands]
    tried = "; ".join("%s: %s" % (_name(f, sa), r["result"]) for f, sa, r in results) or "the name does not resolve"
    first = next(((f, sa, r) for f, sa, r in results if r["result"] not in BROWSER_MOVES_ON), None)
    working = [(f, sa) for f, sa, r in results if r["result"] == "openfist"]
    if first and first[2]["result"] == "openfist":
        skipped = [_name(f, sa) for f, sa, r in results[:results.index(first)]]
        note = (" (%s does not answer; the browser moves on to %s)" % (", ".join(skipped), _name(first[0], first[1]))
                if skipped else "")
        return 0, url, ["OK      %s opens OpenFist%s" % (url, note)]
    if not working:
        return 2, None, ["DOWN    nothing at %s answers as OpenFist (%s)" % (url, tried)]
    f, sa, r = first                           # the browser stops at this address
    why = REASON.get(r["result"], r["result"])
    if r["result"] == "other":
        why += " (HTTP %s%s)" % (r.get("status") or "?", (", " + r["server"]) if r.get("server") else "")
    lines = ["NOT OK  %s does not open OpenFist in a browser: %s goes to %s first, and %s port %d %s."
             % (url, host, _name(f, sa), _name(f, sa), port, why)]
    held = listeners_fn(port)
    if held:
        lines.append("        listening on port %d: %s" % (port, "; ".join(held)))
    use = _url_for(*working[0])
    lines.append("        %s opens OpenFist; use that address." % use)
    return 3, use, lines


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Which address opens OpenFist in a browser on this machine.")
    ap.add_argument("--url", default="http://localhost:8080")
    args = ap.parse_args(argv)
    parts = urlsplit(args.url)
    rc, use, lines = verdict(args.url, candidates(parts.hostname or "localhost", parts.port or 80), probe, listeners)
    for line in lines:
        print(line)
    if use:
        print("USE " + use)
    return rc


if __name__ == "__main__":
    sys.exit(main())
