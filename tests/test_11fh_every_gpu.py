"""11fj.13 -- §11fh: every GPU vendor, not only NVIDIA.

The owner, 2026-11-29: "Does openfist support all gpu types, not just nvidia gpus?" It did not: the container's GPU
passthrough was NVIDIA only, and the card's memory (the VRAM broker, "will it fit") was read with nvidia-smi alone.
Now: start-stack uses this machine's own Ollama when the container cannot reach the GPU (Apple's Metal on a Mac, AMD or
Intel on Windows), an AMD card on Linux gets the ROCm overlay, and the card's memory is read from rocm-smi, Windows'
own counters or macOS's unified memory when nvidia-smi is not there.
"""
import io
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import gpu_any as G  # noqa: E402

SH = io.open(REPO / "scripts" / "start-stack.sh", encoding="utf-8").read()
PS1 = io.open(REPO / "scripts" / "start-stack.ps1", encoding="utf-8").read().replace("\r\n", "\n")
HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()


def test_nvidia_amd_windows_and_apple_readers():
    assert G.parse_nvidia("NVIDIA GeForce RTX 3090, 24576, 20371, 4205")[0] == {"name": "NVIDIA GeForce RTX 3090", "total_mb": 24576,
                                                                               "used_mb": 20371, "free_mb": 4205, "vendor": "nvidia", "source": "nvidia-smi"}
    rocm = json.dumps({"card0": {"VRAM Total Memory (B)": str(16 * 1024 ** 3), "VRAM Total Used Memory (B)": str(4 * 1024 ** 3)}})
    assert G.parse_rocm(rocm)[0]["free_mb"] == 12 * 1024 and G.parse_rocm(rocm)[0]["vendor"] == "amd"
    win = json.dumps({"cards": [{"name": "Microsoft Basic Display Adapter", "vendor": "Microsoft", "total": 0},
                                {"name": "AMD Radeon RX 7900 XTX", "vendor": "Advanced Micro Devices, Inc.", "total": 24 * 1024 ** 3}],
                      "used": [512 * 1024 ** 2, 6 * 1024 ** 3]})
    w = G.parse_windows(win)[0]
    assert w["name"] == "AMD Radeon RX 7900 XTX" and w["total_mb"] == 24576 and w["used_mb"] == 6144 and w["vendor"] == "amd"
    vm = "Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 100000.\nPages inactive: 200000.\n"
    a = G.parse_apple(str(64 * 1024 ** 3), vm, "Apple M4 Max")[0]
    assert a["vendor"] == "apple" and a["total_mb"] == 48 * 1024 and a["free_mb"] == (300000 * 16384) // (1024 * 1024)


def test_gpu_status_asks_the_other_readers_when_there_is_no_nvidia_smi():
    assert "found = gpu_any.read(lambda argv, timeout:" in HOST
    assert G.read(lambda argv, timeout: "")["ok"] in (True, False)


def test_start_stack_uses_this_machines_own_ollama_where_the_container_cannot_reach_the_gpu():
    assert 'LLM_RUNTIME="$(get_env_value "OPENFIST_LLM_RUNTIME" "auto"' in SH
    assert '[[ "$(os_kind)" == "Darwin" ]] && return 0' in SH, "a Mac: Docker can't reach its GPU"
    assert 'export OPENFIST_LLM_API="http://host.docker.internal:${NATIVE_OLLAMA_PORT}"' in SH
    assert 'export OPENFIST_LLM_API_FALLBACKS="http://llm:11434"' in SH, "the container's Ollama stays as the fallback"
    assert 'export OLLAMA_PORT="$(get_env_value "OPENFIST_CONTAINER_OLLAMA_PORT" "11435")"' in SH, "never both on 11434"
    assert "ensure_container_mesh\nensure_native_llm\n" in SH
    assert '$env:OPENFIST_LLM_API = "http://host.docker.internal:11434"' in PS1 and "Ensure-ContainerMesh\nEnsure-NativeLlm\n" in PS1
    assert 'return $args + @(Get-SearchProfileArgs)' in PS1.split("function Get-ComposeFileArgs", 1)[1].split("function Get-SearchProfileArgs", 1)[0]
    overlay = io.open(REPO / "docker-compose.native-llm.yml", encoding="utf-8").read()
    assert "host.docker.internal:host-gateway" in overlay


def test_an_amd_card_on_linux_gets_rocm():
    assert 'if [[ "$(os_kind)" == "Linux" && -e /dev/kfd ]]; then' in SH and "COMPOSE_FILE_ARGS+=(-f docker-compose.rocm.yml)" in SH
    rocm = io.open(REPO / "docker-compose.rocm.yml", encoding="utf-8").read()
    assert "/dev/kfd" in rocm and "/dev/dri" in rocm and "BASE_IMAGE: rocm/" in rocm
