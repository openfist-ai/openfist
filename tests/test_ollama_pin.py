"""11dg -- the runtime is pinned, and a model too new for it says so in a sentence.

Alex, 2026-10-21, "make this local AI system feel real": the first step was a bigger brain, and the registry refused
all three candidates (gemma4:12b, gemma4:26b, qwen3.6:27b) with 412 "requires a newer version of Ollama" -- the llm
image installed whatever install.sh served the day it was first built (0.20.2) and never moved.
"""
import io
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import model_management as mm  # noqa: E402

DOCKERFILE = io.open(REPO / "llm" / "Dockerfile", encoding="utf-8").read()


def test_the_ollama_runtime_is_a_pinned_reviewed_version_not_whatever_install_sh_serves():
    pin = re.search(r"^ARG OLLAMA_VERSION=(\d+)\.(\d+)\.(\d+)\s*$", DOCKERFILE, re.M)
    assert pin, "llm/Dockerfile must pin ARG OLLAMA_VERSION=<x.y.z>"
    assert tuple(int(x) for x in pin.groups()) >= (0, 40, 0), "older than the runtime gemma4:12b/26b and qwen3.6 need"
    assert "OLLAMA_VERSION=${OLLAMA_VERSION} bash" in DOCKERFILE and "ollama --version" in DOCKERFILE
    assert "install.sh | bash\n" not in DOCKERFILE.replace("\r\n", "\n")   # the unpinned form is gone


def test_a_model_too_new_for_the_runtime_fails_with_what_to_do():
    raw = ("pull model manifest: 412: \nThe model you are attempting to pull requires a newer version of Ollama.\n\n"
           "Please download the latest version at:\n\n\thttps://ollama.com/download\n")
    said = mm.explain_pull_error(raw)
    assert said.startswith("This model needs a newer Ollama than the one OpenFist runs.")
    assert "llm/Dockerfile" in said and "OLLAMA_VERSION" in said and "\n" not in said
    assert mm.explain_pull_error("pull model manifest: file does not exist") == "pull model manifest: file does not exist"
    jobs = mm.PullJobs(clock=lambda: 1.0)
    jobs.start("gemma4:12b")
    jobs.progress("gemma4:12b", {"error": raw})
    assert jobs.get("gemma4:12b")["state"] == "failed" and jobs.get("gemma4:12b")["error"] == said
