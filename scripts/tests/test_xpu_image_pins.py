"""docker/common-versions and the XPU image components must pin the same vLLM.

build-image.yaml builds the llm-d XPU images from docker/common-versions. The
xpu-vllm/release component deploys the upstream image of VLLM_XPU_BASE_IMAGE, and
xpu-vllm-omni/llm-d deploys the omni image built from VLLM_OMNI_REF. Bumping one file
without the other leaves those guides on a different vLLM than the one CI builds on.
The llm-d release components (xpu-vllm/llm-d, xpu-sglang) are not derived from these
pins and are not checked.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMMON_VERSIONS = "docker/common-versions"
IMAGES = "guides/recipes/modelserver/components/images"


def read_common_versions(path: Path) -> dict[str, str]:
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if "=" in line:
            key, value = line.split("=", 1)
            pins[key.strip()] = value.strip()
    return pins


def component_image(path: Path) -> str:
    (image,) = yaml.safe_load(path.read_text(encoding="utf-8"))["images"]
    return f"{image['newName']}:{image['newTag']}"


def base_image(pins: dict[str, str]) -> str:
    return f"docker.io/{pins['VLLM_XPU_BASE_IMAGE']}"


def omni_image(pins: dict[str, str]) -> str:
    # build-image.yaml tags the omni build sha-${VLLM_OMNI_REF:0:8}.
    return f"ghcr.io/llm-d/llm-d-xpu-omni:sha-{pins['VLLM_OMNI_REF'][:8]}"


PAIRS = [
    pytest.param(f"{IMAGES}/xpu-vllm/release/kustomization.yaml", "VLLM_XPU_BASE_IMAGE", base_image,
                 id="xpu-vllm-release"),
    pytest.param(f"{IMAGES}/xpu-vllm-omni/llm-d/kustomization.yaml", "VLLM_OMNI_REF", omni_image,
                 id="xpu-vllm-omni-llm-d"),
]


@pytest.mark.parametrize("component, key, expected_image", PAIRS)
def test_xpu_image_components_match_common_versions(component, key, expected_image):
    expected = expected_image(read_common_versions(ROOT / COMMON_VERSIONS))
    actual = component_image(ROOT / component)
    assert actual == expected, (
        f"{component} deploys {actual}, but {COMMON_VERSIONS} {key} implies {expected}; "
        "update both in the same change"
    )
