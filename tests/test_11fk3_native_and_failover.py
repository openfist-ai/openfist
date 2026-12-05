"""11fk.3 -- two open items from PLAN §10s (the native path), closed.

* In native mode (start-stack's --native: no container) the runner's /run would run a command straight on the owner's
  machine, past the host agent's gates; it now refuses and names run_script.
* After the LLM failed over to a fallback endpoint, the VRAM broker unloaded the manifest's endpoint and never freed the
  card; it unloads the endpoint in use (tests/test_ollama_unload.py pins that half).
"""
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-runner"))


def test_native_mode_has_no_sandboxless_commands(monkeypatch, tmp_path):
    import runner_main  # noqa: PLC0415
    from fastapi import HTTPException  # noqa: PLC0415
    monkeypatch.setenv("OPENFIST_RUNTIME_MODE", "native")
    with pytest.raises(HTTPException) as err:
        runner_main.run_command(runner_main.RunRequest(command="echo hi"))
    assert err.value.status_code == 409 and "run_script" in err.value.detail
    monkeypatch.setenv("OPENFIST_RUNTIME_MODE", "container")
    assert not runner_main.native_mode()
