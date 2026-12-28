"""AMD guides that use the amd-vllm/release component run vLLM v0.36.0 or newer on ROCm.

The precise-prefix-cache tokenizer pool reuses that component and swaps only the
image name to the CPU build, so the pool must render the same vLLM tag as the
model server it tokenizes for.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
RELEASE = (0, 36, 0)
SERVER = "guides/precise-prefix-cache-routing/modelserver/amd/vllm/base"
POOL = "guides/precise-prefix-cache-routing/modelserver/amd/vllm/tokenizer"
TAG = re.compile(r":v(\d+)\.(\d+)\.(\d+)$")


def render(overlay: str) -> str:
    if not shutil.which("kubectl"):
        pytest.skip("kubectl is required for the kustomize render check")
    result = subprocess.run(
        ["kubectl", "kustomize", str(ROOT / overlay)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"kustomize build {overlay} failed: {result.stderr}"
    return result.stdout


def images(overlay: str, repo: str) -> set[str]:
    found = set(re.findall(rf"image: ({re.escape(repo)}:\S+)", render(overlay)))
    assert found, f"{overlay} renders no {repo} image"
    return found


def version(image: str) -> tuple[int, ...]:
    match = TAG.search(image)
    assert match, f"{image} is not pinned to a vX.Y.Z release"
    return tuple(int(part) for part in match.groups())


def test_amd_release_component_runs_vllm_0_36() -> None:
    component = ROOT / "guides/recipes/modelserver/components/images/amd-vllm/release/kustomization.yaml"
    (entry,) = yaml.safe_load(component.read_text())["images"]
    assert entry["newName"] == "docker.io/vllm/vllm-openai-rocm"
    assert version(f":{entry['newTag']}") >= RELEASE, entry["newTag"]
    for image in images(SERVER, "docker.io/vllm/vllm-openai-rocm"):
        assert version(image) >= RELEASE, image


def test_amd_tokenizer_pool_follows_the_server_release() -> None:
    (server,) = images(SERVER, "docker.io/vllm/vllm-openai-rocm")
    (pool,) = images(POOL, "docker.io/vllm/vllm-openai-cpu")
    assert version(pool) == version(server), (server, pool)
