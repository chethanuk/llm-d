"""The precise-prefix tokenizer pool must run the vLLM release of its model server.

The router tokenizes every prompt on the pool and matches the token IDs against
the KV-cache events the model server publishes. When the pool's vLLM release
differs from the server's, the two can tokenize the same prompt differently and
prefix-cache hits are lost. Overlays whose server image is not a vllm-openai
image pin the pool to the CPU build of the server's vLLM release by hand. This
test covers the XPU vLLM overlay.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
POOL_IMAGE = "docker.io/vllm/vllm-openai-cpu"

# vLLM release each server image is built on. A server image missing here fails
# the test: add it with its vLLM release and move the pool to match.
SERVER_VLLM = {
    # Its amd64 layers include every layer of vllm/vllm-openai-xpu:v0.34.0.
    "ghcr.io/llm-d/llm-d-xpu:v1.1.0": "v0.34.0",
}

# (model server overlay, its tokenizer pool overlay), both under guides/
PAIRS = [
    pytest.param(
        "precise-prefix-cache-routing/modelserver/xpu/vllm/base",
        "precise-prefix-cache-routing/modelserver/xpu/vllm/tokenizer",
        id="precise-prefix-cache-routing-xpu",
    ),
]


def render(path: str) -> str:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render regression")
    result = subprocess.run(
        [kubectl, "kustomize", str(ROOT / "guides" / path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def images(rendered: str) -> list[str]:
    return [
        container["image"]
        for doc in yaml.safe_load_all(rendered)
        if doc and doc.get("kind") == "Deployment"
        for container in doc["spec"]["template"]["spec"]["containers"]
    ]


@pytest.mark.parametrize(("server", "pool"), PAIRS)
def test_tokenizer_pool_runs_the_model_server_vllm_release(server: str, pool: str) -> None:
    rendered_server, rendered_pool = images(render(server)), images(render(pool))
    server_images = [image for image in rendered_server if image in SERVER_VLLM]
    assert len(server_images) == 1, (
        f'add "<server image>": "<vLLM tag>" to SERVER_VLLM, server images: {rendered_server}'
    )
    pool_images = [image for image in rendered_pool if image.startswith(POOL_IMAGE + ":")]
    assert len(pool_images) == 1, f"expected one {POOL_IMAGE} container, got {rendered_pool}"

    assert pool_images[0].rsplit(":", 1)[1] == SERVER_VLLM[server_images[0]]
