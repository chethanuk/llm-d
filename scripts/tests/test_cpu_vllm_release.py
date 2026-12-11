"""Every consumer of the ``cpu-vllm/release`` image component runs one vLLM CPU release.

The CPU model servers and the precise-prefix tokenizer pools take their image
from that component. A tokenizer pool must return its model server's token IDs,
so the CPU pool renders the same image as the CPU model server. The release is
at or above FLOOR.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CPU_RELEASE = re.compile(r"^docker\.io/vllm/vllm-openai-cpu:v(\d+)\.(\d+)\.(\d+)$")
FLOOR = (0, 35, 0)
VLLM_COMMANDS = (["vllm", "serve"], ["vllm", "launch", "render"])
CPU_SERVER = "precise-prefix-cache-routing/modelserver/cpu/vllm/base"
CPU_POOL = "precise-prefix-cache-routing/modelserver/cpu/vllm/tokenizer"
OVERLAYS = (
    "optimized-baseline/modelserver/cpu/vllm/base",
    CPU_SERVER,
    CPU_POOL,
    # SGLang has no render endpoints, so these pools tokenize with the vLLM CPU image.
    "precise-prefix-cache-routing/modelserver/amd/sglang/tokenizer",
    "precise-prefix-cache-routing/modelserver/cpu/sglang/tokenizer",
    "precise-prefix-cache-routing/modelserver/gpu/sglang/tokenizer",
    "precise-prefix-cache-routing/modelserver/xpu/sglang/tokenizer",
)


def vllm_image(path: str) -> str:
    """The one image of the `vllm serve` / `vllm launch render` containers in an overlay."""
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render check")
    result = subprocess.run(
        [kubectl, "kustomize", str(ROOT / "guides" / path)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    found = set()
    for doc in yaml.safe_load_all(result.stdout):
        if isinstance(doc, dict) and doc.get("kind") == "Deployment":
            for container in doc["spec"]["template"]["spec"]["containers"]:
                if container.get("command") in VLLM_COMMANDS:
                    found.add(container["image"])
    assert len(found) == 1, f"{path} renders vLLM images {sorted(found)}"
    return found.pop()


@pytest.mark.parametrize("path", OVERLAYS)
def test_cpu_release_consumer_runs_a_vllm_cpu_release_at_or_above_the_floor(path: str) -> None:
    image = vllm_image(path)
    match = CPU_RELEASE.match(image)
    assert match, f"{path} renders {image}, not an upstream vllm-openai-cpu release tag"
    assert tuple(map(int, match.groups())) >= FLOOR, f"{path} renders {image}, below {FLOOR}"


def test_cpu_tokenizer_pool_runs_the_cpu_model_server_image() -> None:
    assert vllm_image(CPU_POOL) == vllm_image(CPU_SERVER)
