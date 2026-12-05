"""11fi -- the address start-stack prints is checked the way a browser opens it.

Alex, 2026-11-29, on the Mac (Rancher Desktop): the stack came up, which-build said MATCH through 127.0.0.1, and the
browser could not open the http://localhost:8080 the script printed. A browser tries every address "localhost" has,
::1 first on a Mac, and moves on only when one refuses or does not connect; Rancher Desktop publishes container
ports on IPv4 only. browser-address.py walks the addresses the same way and names the one that opens OpenFist, and
both start scripts print that one.

Every server here is a throwaway on 127.0.0.1; nothing on the machine is touched.
"""
import functools
import http.server
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("browser_address_11fi", REPO / "scripts" / "browser-address.py")
BA = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(BA)
START_SH = io.open(REPO / "scripts" / "start-stack.sh", encoding="utf-8").read()
START_PS1 = io.open(REPO / "scripts" / "start-stack.ps1", encoding="utf-8").read()
V4, V6 = socket.AF_INET, socket.AF_INET6


class _Handler(http.server.BaseHTTPRequestHandler):
    body, ctype = b"", "text/plain"

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", self.ctype)
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *_a):
        pass


def _http(body, ctype):
    handler = type("H", (_Handler,), {"body": body, "ctype": ctype})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def servers():
    made = {}
    fist = _http(json.dumps({"status": "ok", "build": {"openfist_main.py": "cf7c4d69f301"}}).encode(), "application/json")
    other = _http(b"<html>somebody else</html>", "text/html")
    drop = socket.socket()
    drop.bind(("127.0.0.1", 0))
    drop.listen(8)
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(8)
    held = []

    def dropper():
        while True:
            try:
                conn, _ = drop.accept()
            except OSError:
                return
            conn.close()

    def holder():
        while True:
            try:
                conn, _ = silent.accept()
            except OSError:
                return
            held.append(conn)
    threading.Thread(target=dropper, daemon=True).start()
    threading.Thread(target=holder, daemon=True).start()
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    refused_port = free.getsockname()[1]
    free.close()
    made.update(fist=fist.server_address[1], other=other.server_address[1], drop=drop.getsockname()[1],
                silent=silent.getsockname()[1], refused=refused_port)
    yield made
    fist.shutdown()
    other.shutdown()
    for s in [drop, silent] + held:
        s.close()


def _at(port):
    return (V4, ("127.0.0.1", port))


QUICK = functools.partial(BA.probe, read_timeout=1.0)


def test_each_address_is_told_apart(servers):
    assert QUICK(*_at(servers["fist"]), "localhost:8080")["result"] == "openfist"
    assert QUICK(*_at(servers["other"]), "localhost:8080")["result"] == "other"
    assert QUICK(*_at(servers["drop"]), "localhost:8080")["result"] == "dropped"
    assert QUICK(*_at(servers["silent"]), "localhost:8080")["result"] == "silent"
    assert QUICK(*_at(servers["refused"]), "localhost:8080")["result"] in BA.BROWSER_MOVES_ON   # Windows may time out instead


def test_one_address_that_answers_is_ok(servers):
    rc, use, lines = BA.verdict("http://localhost:8080", [_at(servers["fist"])], QUICK, lambda p: [])
    assert rc == 0 and use == "http://localhost:8080" and lines[0].startswith("OK      http://localhost:8080 opens OpenFist")


def test_a_refusing_first_address_is_fine_because_the_browser_moves_on(servers):
    rc, use, lines = BA.verdict("http://localhost:8080", [_at(servers["refused"]), _at(servers["fist"])], QUICK, lambda p: [])
    assert rc == 0 and use == "http://localhost:8080" and "the browser moves on to 127.0.0.1" in lines[0]


@pytest.mark.parametrize("first,words", [("drop", "accepts the connection and drops it"), ("silent", "accepts the connection and never answers"),
                                         ("other", "is another program (HTTP 200")])
def test_a_first_address_that_takes_the_connection_and_fails_sends_him_elsewhere(servers, first, words):
    rc, use, lines = BA.verdict("http://localhost:8080", [_at(servers[first]), _at(servers["fist"])], QUICK, lambda p: ["com.docker (pid 7) on [::1]:8080"])
    assert rc == 3 and use == "http://127.0.0.1:%d" % servers["fist"]
    assert lines[0].startswith("NOT OK  http://localhost:8080 does not open OpenFist in a browser: localhost goes to 127.0.0.1 first") and words in lines[0]
    assert "listening on port 8080: com.docker (pid 7) on [::1]:8080" in lines[1] and lines[-1].endswith("opens OpenFist; use that address.")


def test_nothing_answering_is_down(servers):
    rc, use, lines = BA.verdict("http://localhost:8080", [_at(servers["refused"]), _at(servers["drop"])], QUICK, lambda p: [])
    assert rc == 2 and use is None and lines[0].startswith("DOWN    nothing at http://localhost:8080 answers as OpenFist (127.0.0.1: ")
    assert lines[0].endswith("; 127.0.0.1: dropped)")


def test_his_mac_the_ipv6_first_shape():
    """::1 first (a Mac's /etc/hosts), Rancher Desktop forwarding IPv4 only: the address printed is 127.0.0.1."""
    fake = {"::1": {"result": "dropped"}, "127.0.0.1": {"result": "openfist", "status": 200}}
    cands = [(V6, ("::1", 8080, 0, 0)), (V4, ("127.0.0.1", 8080))]
    rc, use, lines = BA.verdict("http://localhost:8080", cands, lambda f, sa, h: fake[sa[0]], lambda p: [])
    assert rc == 3 and use == "http://127.0.0.1:8080"
    assert "localhost goes to ::1 first, and ::1 port 8080 accepts the connection and drops it." in lines[0]
    fake["127.0.0.1"], fake["::1"] = {"result": "refused"}, {"result": "openfist"}
    assert BA.verdict("http://localhost:8080", cands[::-1], lambda f, sa, h: fake[sa[0]], lambda p: [])[1] == "http://localhost:8080"
    only6 = BA.verdict("http://127.0.0.1:8080", [(V6, ("::1", 8080, 0, 0))], lambda f, sa, h: {"result": "openfist"}, lambda p: [])
    assert only6[0] == 0
    rc, use, _ = BA.verdict("http://localhost:8080", cands[::-1], lambda f, sa, h: {"::1": {"result": "openfist"}, "127.0.0.1": {"result": "other", "status": 404}}[sa[0]], lambda p: [])
    assert rc == 3 and use == "http://[::1]:8080"


def test_the_host_header_is_the_one_the_browser_sends():
    seen = []
    BA.verdict("http://localhost:8080", [(V4, ("127.0.0.1", 8080))], lambda f, sa, h: seen.append(h) or {"result": "openfist"}, lambda p: [])
    assert seen == ["localhost:8080"]


def test_main_prints_the_address_to_use_last(monkeypatch, capsys):
    monkeypatch.setattr(BA, "candidates", lambda h, p: [(V6, ("::1", p, 0, 0)), (V4, ("127.0.0.1", p))])
    monkeypatch.setattr(BA, "probe", lambda f, sa, h, **_k: {"result": "dropped"} if f == V6 else {"result": "openfist"})
    monkeypatch.setattr(BA, "listeners", lambda p: [])
    assert BA.main(["--url", "http://localhost:8080"]) == 3
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("NOT OK") and out[-1] == "USE http://127.0.0.1:8080"


def test_a_name_that_does_not_resolve_is_down():
    assert BA.candidates("no-such-host.invalid", 8080) == []
    assert BA.verdict("http://no-such-host.invalid:8080", [], QUICK, lambda p: [])[0] == 2


def test_chunked_and_non_http_answers():
    body = json.dumps({"build": {}}).encode()
    chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + (b"%x\r\n" % len(body)) + body + b"\r\n0\r\n\r\n"
    assert BA.classify(chunked)["result"] == "openfist"
    assert BA.classify(b"SSH-2.0-OpenSSH_9.6\r\n")["result"] == "other"


def test_both_start_scripts_print_the_checked_address():
    assert 'echo "[info] Open Fist: http://localhost:${OPENFIST_PORT:-8080}"' not in START_SH, "the unchecked banner is gone"
    assert 'report_build_verdict\nreport_open_address "${OPENFIST_PORT:-8080}"' in START_SH
    assert '  report_build_verdict\n  report_open_address "${NATIVE_SERVICE_PORT}"' in START_SH
    assert '"${SCRIPT_DIR}/browser-address.py" --url "${url}"' in START_SH and 'echo "[info] Open Fist: ${url}"' in START_SH
    ps1 = START_PS1.replace("\r\n", "\n")
    assert 'Write-Host "[info] Open Fist: http://localhost:8080"' not in ps1
    assert "Report-BuildVerdict\nReport-OpenAddress -Port 8080" in ps1 and "    Report-BuildVerdict\n    Report-OpenAddress -Port $ServicePort" in ps1
    assert '(Join-Path $scriptDir "browser-address.py") --url $url' in ps1 and 'Write-Host "[info] Open Fist: $url"' in ps1


# --------------------------------------------------------------------- the shell function itself, under set -euo pipefail
def _function_body():
    start = START_SH.index("report_open_address() {")
    return START_SH[start:START_SH.index("\n}\n", start) + 3]


@pytest.mark.parametrize("rc,printed,expect", [
    (3, "NOT OK  http://localhost:8080 does not open OpenFist in a browser: localhost goes to ::1 first\nUSE http://127.0.0.1:8080",
     ["[warn] NOT OK  http://localhost:8080", "[info] Open Fist: http://127.0.0.1:8080"]),
    (0, "OK      http://localhost:8080 opens OpenFist\nUSE http://localhost:8080", ["[info] Open Fist: http://localhost:8080"]),
    (2, "DOWN    nothing at http://localhost:8080 answers as OpenFist", ["[info] Open Fist: http://localhost:8080"]),
    (3, "", ["[info] Open Fist: http://localhost:8080"]),
])
def test_the_shell_function_prints_the_right_address_and_never_stops_the_script(tmp_path, rc, printed, expect):
    bash = os.environ.get("OPENFIST_BASH32") or shutil.which("bash")
    if not bash or os.name == "nt":
        pytest.skip("no POSIX bash here (on Windows, bash.exe may be WSL's, which cannot see this temp folder)")
    stub = tmp_path / "py"
    stub.write_text("#!/bin/sh\ncat <<'EOF'\n%s\nEOF\nexit %d\n" % (printed, rc), encoding="utf-8")
    stub.chmod(0o755)
    script = "set -euo pipefail\nSCRIPT_DIR=/nowhere\nSERVICE_VENV_PY=%s\n%s\nreport_open_address 8080\necho END\n" % (stub, _function_body())
    run = subprocess.run([bash, "-c", script], capture_output=True, text=True, timeout=30)
    out = run.stdout
    assert run.returncode == 0 and out.rstrip().endswith("END"), run.stdout + run.stderr
    for want in expect:
        assert want in out, out
    assert "USE " not in out
    if rc != 3 or not printed:
        assert "[warn]" not in out
