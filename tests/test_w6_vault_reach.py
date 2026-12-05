"""11fj.6-11fj.10 -- wishlist S7, S16, S8, C5, H4, S10: secrets by handle, masked everywhere; where jobs connect; waking
machines and keeping this one awake while jobs run; SSH with the owner's own keys; Low-integrity roots for scoped keys.

Every attack shown failing (the wishlist's rule, "no security that a test cannot prove"): a secret is never in the
script file, never in a reply, never in a kept log; the AI's path cannot set one; a caller cannot lower a key's
integrity. Nothing here touches the machine's credential store: the store is replaced by a dict.
"""
import io
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import key_store  # noqa: E402
import quiet_spawn  # noqa: E402
import reach_tools as R  # noqa: E402
import secret_vault as V  # noqa: E402
from job_tools import ToolError  # noqa: E402

HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
TOKEN = "ghp_" + "Zx9" * 12


@pytest.fixture
def vault(tmp_path, monkeypatch):
    store = {}
    monkeypatch.setattr(V, "_store", lambda n, s: store.__setitem__(n, s))
    monkeypatch.setattr(V, "_read", lambda n: store.get(n))
    monkeypatch.setattr(V, "_forget", lambda n: store.pop(n, None) is not None)
    monkeypatch.setattr(V.cloud_keys, "read_secret", lambda p: None)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env").write_text("OPENFIST_HOST_CONTROL_API_KEY=" + "k" * 40 + "\nOPENFIST_PORT=8080\nSHORT_TOKEN=abc\n", encoding="utf-8")
    V.configure(tmp_path / "agent", repo, via=lambda: "")
    V.vault_set(V.VaultSetArgs(name="github.token", secret=TOKEN))
    yield store, repo
    V.configure(tmp_path / "agent", repo, via=None)


def test_a_placeholder_becomes_the_languages_own_reference_and_the_value_goes_to_the_environment_only(vault):
    script, env, names = V.resolve('git push https://x:{{secret:github.token}}@host/repo\n$t = "{{secret:github.token}}"', "powershell")
    assert TOKEN not in script and names == ["github.token"] and env == {"OF_SECRET_GITHUB_TOKEN": TOKEN}
    assert "$env:OF_SECRET_GITHUB_TOKEN" in script and '$t = "$env:OF_SECRET_GITHUB_TOKEN"' in script
    assert V.resolve("echo {{secret:github.token}}", "cmd")[0] == "echo %OF_SECRET_GITHUB_TOKEN%"
    assert V.resolve('curl -H "x: {{secret:github.token}}"', "bash")[0] == 'curl -H "x: ${OF_SECRET_GITHUB_TOKEN}"'
    py = V.resolve('t = "{{secret:github.token}}"\nprint(len(t))', "python")[0]
    assert py.startswith("import os\n") and "t = os.environ['OF_SECRET_GITHUB_TOKEN']" in py
    assert V.resolve("no secrets here", "bash") == ("no secrets here", {}, [])


def test_a_name_not_in_the_vault_is_a_clear_refusal(vault):
    with pytest.raises(ToolError) as e:
        V.resolve("echo {{secret:nope}}", "bash")
    assert e.value.status == 404 and "vault_list" in e.value.detail


def test_every_reply_and_every_kept_log_is_masked(vault, tmp_path):
    _store, repo = vault
    reply = {"stdout": f"token={TOKEN}\nkey={'k' * 40}", "nested": [f"x {TOKEN} y"], "n": 3}
    masked = V.mask_obj(reply)
    assert TOKEN not in json.dumps(masked) and "k" * 40 not in json.dumps(masked)
    assert "«secret:github.token»" in masked["stdout"] and "«secret:env:OPENFIST_HOST_CONTROL_API_KEY»" in masked["stdout"]
    assert "abc" not in str(V.known_values()), "short values are not masked (they would hit ordinary words)"
    logs = tmp_path / "jobs"
    logs.mkdir()
    old, new = logs / "job-1.log", logs / "job-2.log"
    old.write_text(f"pushed with {TOKEN}\n", encoding="utf-8")
    new.write_text(f"still running {TOKEN}\n", encoding="utf-8")
    os.utime(old, (time.time() - 600, time.time() - 600))
    out = V.mask_kept_logs([logs], older_than_s=120)
    assert out["masked"] == 1 and TOKEN not in old.read_text(encoding="utf-8") and TOKEN in new.read_text(encoding="utf-8")
    assert V.UNMASKED_TOOLS == frozenset({"key_create"})


def test_the_ai_never_sets_a_secret(vault, tmp_path):
    _store, repo = vault
    V.configure(tmp_path / "agent", repo, via=lambda: "runner")
    with pytest.raises(ToolError) as e:
        V.vault_set(V.VaultSetArgs(name="x.y", secret="hunter22"))
    assert e.value.status == 403 and "never by the AI" in e.value.detail
    listed = V.vault_list(V.VaultListArgs())
    assert listed["secrets"][0]["name"] == "github.token" and TOKEN not in json.dumps(listed)
    with pytest.raises(ToolError):
        V._check_name("Bad Name!")


def test_the_secret_reaches_one_child_through_the_spawn_door_and_no_other(vault):
    _s, env, _n = V.resolve("echo {{secret:github.token}}", "bash")
    tok = quiet_spawn.CHILD_ENV.set(env)
    try:
        inside = quiet_spawn.quiet_run([sys.executable, "-c", "import os; print(os.environ.get('OF_SECRET_GITHUB_TOKEN', ''))"],
                                       capture_output=True, text=True).stdout.strip()
    finally:
        quiet_spawn.CHILD_ENV.reset(tok)
    outside = quiet_spawn.quiet_run([sys.executable, "-c", "import os; print(os.environ.get('OF_SECRET_GITHUB_TOKEN', ''))"],
                                    capture_output=True, text=True).stdout.strip()
    assert inside == TOKEN and outside == "" and "OF_SECRET_GITHUB_TOKEN" not in os.environ


def test_env_copies_at_the_repo_root_move_into_the_protected_folder_and_nothing_is_deleted(vault, monkeypatch):
    _s, repo = vault
    for name in (".env.bak-20260903", ".env.bak-before-editor", ".env.example"):
        (repo / name).write_text("X=1\n", encoding="utf-8")
    monkeypatch.setattr(V, "_protect", lambda folder: "protected")
    monkeypatch.delenv("OPENFIST_ENV_BACKUP_DAYS", raising=False)
    assert V.env_backups(V.EnvBackupsArgs(action="status"))["at_repo_root"] == [".env.bak-20260903", ".env.bak-before-editor"]
    out = V.env_backups(V.EnvBackupsArgs(action="tidy"))
    assert sorted(out["moved"]) == [".env.bak-20260903", ".env.bak-before-editor"] and out["removed"] == []
    assert (repo / ".env.example").exists() and (repo / ".env").exists()
    assert sorted(p.name for p in (repo / "security" / "env-backups").iterdir()) == [".env.bak-20260903", ".env.bak-before-editor"]


def test_the_agent_masks_every_reply_and_routes_scripts_through_the_vault():
    assert '"result": result if tool in secret_vault.UNMASKED_TOOLS else secret_vault.mask_obj(result)' in HOST
    assert "script, _secret_env, _secret_names = secret_vault.resolve(script, lang)" in HOST
    assert HOST.count("secret_vault.resolve(script, lang)") == 2, "the sync and the detached path"
    assert "exc.detail = secret_vault.mask_obj(exc.detail)" in HOST


# --------------------------------------------------------------------------- S8: where jobs connect
def test_a_jobs_connections_are_logged_by_its_process_tree(tmp_path, monkeypatch):
    R.configure(tmp_path / "c.sqlite", lambda: [{"id": "20261130-010101-111", "pid": 100}])
    R._STATE["last_sample"] = 0.0
    monkeypatch.setattr(R.proc_tree, "process_list", lambda: [{"pid": 100, "ppid": 1, "name": "powershell.exe"},
                                                              {"pid": 101, "ppid": 100, "name": "git.exe"},
                                                              {"pid": 200, "ppid": 1, "name": "chrome.exe"}])
    monkeypatch.setattr(R, "tcp_connections", lambda: [(101, "140.82.112.3", 443), (200, "142.250.1.1", 443), (101, "127.0.0.1", 8091)])
    monkeypatch.setattr(R, "keep_awake", lambda on: False)
    assert R.sample_once(now=1000.0) == 1
    R._STATE["last_sample"] = 0.0
    R.sample_once(now=1010.0)
    rows = R.job_connections(R.JobConnectionsArgs(id="20261130-010101-111"))["connections"]
    assert rows == [{"address": "140.82.112.3", "port": 443, "process": "git.exe", "first_seen": rows[0]["first_seen"],
                     "last_seen": rows[0]["last_seen"], "samples": 2}], "chrome is not the job's; loopback is not egress"


def test_this_machines_tcp_table_reads():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname())
    try:
        rows = R.tcp_connections()
        assert isinstance(rows, list)
        if sys.platform.startswith(("win", "linux")):
            assert any(r[0] == os.getpid() and r[2] == srv.getsockname()[1] for r in rows), rows[:5]
    finally:
        cli.close()
        srv.close()


# --------------------------------------------------------------------------- C5: wake-on-LAN; awake while jobs run
def test_the_magic_packet_reaches_the_address_it_was_sent_to():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(5)
    out = R.wake_on_lan(R.WakeArgs(mac="3c:7c:3f:12:ab:cd", broadcast="127.0.0.1", port=rx.getsockname()[1]))
    data, _ = rx.recvfrom(200)
    rx.close()
    assert out["ok"] and data == b"\xff" * 6 + bytes.fromhex("3c7c3f12abcd") * 16
    with pytest.raises(ToolError):
        R.magic_packet("not-a-mac")


def test_keep_awake_follows_the_running_jobs(monkeypatch):
    R._STATE["awake"] = False
    assert R.keep_awake(True) is True and R.keep_awake(True) is False and R.keep_awake(False) is True


# --------------------------------------------------------------------------- H4: SSH with his own ssh
def test_ssh_runs_batch_mode_with_his_config_and_refuses_what_is_not_a_host():
    argv = R.ssh_argv(R.SshArgs(host="alex@myserver", command="uptime"))
    assert argv[1:3] == ["-o", "BatchMode=yes"] and argv[-3:] == ["--", "alex@myserver", "uptime"]
    assert "-i" in R.ssh_argv(R.SshArgs(host="myserver", command="ls"), identity_file="/tmp/k")
    for bad in ("-oProxyCommand=calc", "a b", "x;rm"):
        with pytest.raises(ToolError):
            R.ssh_argv(R.SshArgs(host=bad, command="ls"))
    with pytest.raises(ToolError) as e:
        R.ssh_run(R.SshArgs(host="myserver", command="ls", identity="my private key text"))
    assert e.value.status == 400


# --------------------------------------------------------------------------- S10: Low-integrity roots
def test_a_key_can_ask_for_os_enforced_roots_and_a_caller_cannot_lower_it(tmp_path):
    store = key_store.Store(tmp_path / "keys.json")
    key, rec = store.create(name="game", tools=["job_*"], roots=[str(tmp_path / "game")], os_roots=True)
    ident = store.identity_by_id(rec["id"])
    assert ident.os_roots is True and ident.public()["os_roots"] is True and rec["os_roots"] is True
    assert 'low = bool(getattr(CURRENT_KEY.get(), "os_roots", False)) or bool(args.get("os_roots"))' in HOST
    assert 'restricted_runner.INTEGRITY.set("low" if getattr(_ident, "os_roots", False) else "medium")' in HOST
    assert '"os_roots": bool(getattr(ident, "os_roots", False))' in HOST, "job_start records it with the key, for the pump"
    src = io.open(REPO / "host-control-agent" / "restricted_runner.py", encoding="utf-8").read()
    assert 'LOW_INTEGRITY_SID = "S-1-16-4096"' in src and "fail closed: never a medium process where low was asked" in src


def test_every_new_tool_is_in_a_profile():
    lit = HOST.split("W6_READ_TOOLS = ", 1)[1].split("}", 1)[0] + HOST.split("W6_ACT_TOOLS = ", 1)[1].split("}", 1)[0]
    for t in ("vault_list", "job_connections", "vault_set", "vault_forget", "env_backups", "ssh_run", "wake_on_lan"):
        assert f'"{t}"' in lit, t
    blocked = HOST.split("UNAUTHENTICATED_BLOCKED_TOOLS = ", 1)[1].split("}", 1)[0]
    assert all(f'"{t}"' in blocked for t in ("vault_set", "vault_forget", "env_backups", "ssh_run", "wake_on_lan"))
