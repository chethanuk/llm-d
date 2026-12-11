"""Encode, prefill and decode of a guide must run the same model server image.

vLLM's NixlConnector checks a compatibility hash on every P/D handshake. The
hash covers the vLLM version and ``NIXL_CONNECTOR_VERSION`` (16 on v0.34.0, 17
on v0.35.0), and ``enforce_handshake_compat`` defaults to true, so a guide
whose prefill and decode roles render different vLLM builds fails every KV
transfer. Bumping one role's image without the other is the easy mistake.

The second test pins the floor for P/D guides on the upstream CUDA release
image: v0.35.0, the first release with NIXL connector version 17.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLES = ("encode", "prefill", "decode")
UPSTREAM_CUDA = re.compile(r"^(?:docker\.io/)?vllm/vllm-openai(?::(?P<tag>[^@]+))?(?:@sha256:[0-9a-f]{64})?$")
RELEASE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
NIXL_V17_RELEASE = (0, 35, 0)
# Non-release tags a guide pins on purpose: glm-5-2 tracks nightly, kimi-k3-1 runs a model build.
HELD_TAGS = {"nightly", "kimi-k31"}


def overlay_dirs() -> list[Path]:
    dirs = []
    for kustomization in sorted(ROOT.glob("guides/**/modelserver/**/kustomization.yaml")):
        if yaml.safe_load(kustomization.read_text(encoding="utf-8")).get("kind") != "Component":
            dirs.append(kustomization.parent)
    return dirs


def role_of(name: str) -> str | None:
    return next((role for role in ROLES if role in name.lower()), None)


def pod_specs(doc: dict):
    """Yield (name, pod spec) for every pod template in a workload."""
    kind, spec = doc.get("kind"), doc.get("spec") or {}
    if kind in ("Deployment", "StatefulSet"):
        yield doc["metadata"]["name"], spec["template"]["spec"]
    elif kind == "LeaderWorkerSet":
        for template in spec["leaderWorkerTemplate"].values():
            if isinstance(template, dict) and "spec" in template:
                yield doc["metadata"]["name"], template["spec"]
    elif kind == "DisaggregatedSet":
        for role in spec.get("roles", []):
            for template in role["spec"]["leaderWorkerTemplate"].values():
                if isinstance(template, dict) and "spec" in template:
                    yield role["name"], template["spec"]


def pd_images(overlay: Path) -> dict[str, set[str]] | None:
    """Model server image per P/D role; containers[0] is the model server by convention."""
    result = subprocess.run(
        ["kubectl", "kustomize", str(overlay)], capture_output=True, text=True, timeout=120
    )
    # Some recipe bases are excluded from the kustomize dry-run job, so fail here too.
    assert result.returncode == 0, f"kustomize build {overlay} failed: {result.stderr}"
    images: dict[str, set[str]] = {}
    for doc in yaml.safe_load_all(result.stdout):
        for name, spec in pod_specs(doc or {}):
            role = role_of(name)
            if role and spec.get("containers"):
                images.setdefault(role, set()).add(spec["containers"][0]["image"])
    return images if {"prefill", "decode"} <= set(images) else None


@pytest.fixture(scope="module")
def pd_overlays() -> dict[str, dict[str, set[str]]]:
    if not shutil.which("kubectl"):
        pytest.skip("kubectl is required for the kustomize render check")
    dirs = overlay_dirs()
    with ThreadPoolExecutor(max_workers=8) as pool:
        rendered = dict(zip(dirs, pool.map(pd_images, dirs)))
    overlays = {
        str(d.relative_to(ROOT)): images for d, images in rendered.items() if images
    }
    assert overlays, "no P/D overlays rendered; the discovery glob is broken"
    return overlays


def test_prefill_and_decode_run_the_same_image(pd_overlays) -> None:
    mismatched = {
        overlay: {role: sorted(found) for role, found in images.items()}
        for overlay, images in pd_overlays.items()
        if len(set().union(*images.values())) > 1
    }
    assert not mismatched, f"Roles of one overlay render different images: {mismatched}"


def test_pd_overlays_on_upstream_cuda_release_speak_nixl_v17(pd_overlays) -> None:
    stale, checked = {}, 0
    for overlay, images in pd_overlays.items():
        for image in sorted(set().union(*images.values())):
            match = UPSTREAM_CUDA.match(image)
            if not match or match["tag"] in HELD_TAGS:
                continue
            checked += 1
            release = RELEASE_TAG.match(match["tag"] or "")
            if not release or tuple(map(int, release.groups())) < NIXL_V17_RELEASE:
                stale.setdefault(overlay, []).append(image)
    assert checked, "no P/D overlay renders an upstream vllm-openai release tag; check UPSTREAM_CUDA"
    assert not stale, f"P/D overlays on vllm-openai below v0.35.0 or off a release tag: {stale}"
