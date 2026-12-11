"""Regression coverage for OffloadingConnector keys that vLLM never reads.

vLLM's OffloadingConnector looks up the keys it knows in
``kv_connector_extra_config`` and silently ignores the rest. A key that only
SimpleCPUOffloadConnector reads (``lazy_offload``, ``num_cpu_blocks``) looks
like it tunes offloading but does nothing, so a reader of the guide is misled.

This checks four overlays that configure OffloadingConnector. Each pins vLLM
v0.34.0, and the allowlist below is valid only for that tag. Drop an overlay from
OVERLAYS if its guide switches to another connector. A kv-transfer-config passed
through an env var or ConfigMap is not visible to this test.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]

# Keys OffloadingConnector reads in vLLM v0.34.0 (tag object 0c57b4195da4, commit 62d4bc3c7e33).
# Spec-independent keys:
#   spec_name, spec_module_path: vllm/v1/kv_offload/factory.py:31,35
#   block_size, blocks_per_chunk: vllm/distributed/kv_transfer/kv_connector/v1/offloading/config.py:122-123
#   canonical_layout: offloading/config.py:206
#   sync_load_budget_bytes: offloading/scheduler.py:323
#   self_describing_kv_events, offload_prompt_only: vllm/v1/kv_offload/base.py:782,791
# CPUOffloadingSpec, the default spec (factory.py:31):
#   cpu_bytes_to_use: vllm/v1/kv_offload/cpu/spec.py:99
#   eviction_policy, cache_policy_module_path: cpu/spec.py:141-143
#   store_threshold: cpu/spec.py:84,159
#   max_tracker_size: cpu/spec.py:162, in CPUOffloadingSpec.get_manager only
# TieringOffloadingSpec (subclass of CPUOffloadingSpec, tiering/spec.py:87) overrides
# get_manager (tiering/spec.py:388), so it drops max_tracker_size and adds:
#   secondary_tiers, tier_poll_interval_s, backpressure: vllm/v1/kv_offload/tiering/spec.py:337,345,358
# enable_telemetry is read from each secondary_tiers entry (tiering/spec.py:299-300,
# kvcr/manager.py:289), not from the top level, so it is not allowed here.
# lazy_offload and num_cpu_blocks are read only by SimpleCPUOffloadConnector
# (simple_cpu_offload_connector.py:130,136), so they are not allowed here.
VLLM_TAG = "v0.34.0"
BASE_KEYS = {
    "spec_name", "spec_module_path", "block_size", "blocks_per_chunk", "canonical_layout",
    "sync_load_budget_bytes", "self_describing_kv_events", "offload_prompt_only",
}  # fmt: skip
CPU_KEYS = {"cpu_bytes_to_use", "eviction_policy", "cache_policy_module_path", "store_threshold", "max_tracker_size"}
TIERING_KEYS = {"secondary_tiers", "tier_poll_interval_s", "backpressure"}
OVERLAYS = [
    pytest.param("models/nemotron-3-ultra/modelserver/gpu/vllm/base", id="nemotron-3-ultra-base"),
    pytest.param("models/nemotron-3-ultra/modelserver/gpu/vllm/gke", id="nemotron-3-ultra-gke"),
    pytest.param("turn-priority-fairness/modelserver/gpu/vllm/base", id="turn-priority-fairness-base"),
    pytest.param("turn-priority-fairness/modelserver/gpu/vllm/gke", id="turn-priority-fairness-gke"),
]


def render(path: str) -> str:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render regression")
    result = subprocess.run(
        [kubectl, "kustomize", str(ROOT / "guides" / path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def containers(node):
    """Yield every container and init container in a doc, including leaderWorkerTemplate pods."""
    if isinstance(node, dict):
        yield from node.get("containers") or []
        yield from node.get("initContainers") or []
        for value in node.values():
            yield from containers(value)
    elif isinstance(node, list):
        for value in node:
            yield from containers(value)


def kv_transfer_configs(text: str):
    """Yield JSON objects with a kv_connector, whether a separate arg, `--flag=`, or inside a script."""
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            obj, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        if isinstance(obj, dict) and "kv_connector" in obj:
            yield obj
        start = text.find("{", end)


def offloading_connectors(node):
    """Yield OffloadingConnector configs, including ones nested in a MultiConnector."""
    if isinstance(node, dict):
        if node.get("kv_connector") == "OffloadingConnector":
            yield node
        for value in node.values():
            yield from offloading_connectors(value)
    elif isinstance(node, list):
        for value in node:
            yield from offloading_connectors(value)


@pytest.mark.parametrize("path", OVERLAYS)
def test_offloading_connector_extra_config_uses_only_keys_vllm_reads(path: str) -> None:
    found = []
    vllm_images = []
    for doc in yaml.safe_load_all(render(path)):
        for container in containers(doc):
            image = container.get("image", "")
            if image.rsplit("/", 1)[-1].startswith("vllm-openai"):
                vllm_images.append(image)
            args = [*(container.get("command") or []), *(container.get("args") or [])]
            # A string command would be iterated per character and hide the flag.
            assert isinstance(container.get("command") or [], list), f"{path}: command is not a list"
            assert isinstance(container.get("args") or [], list), f"{path}: args is not a list"
            for arg in args:
                configs = list(kv_transfer_configs(arg))
                assert configs or '"kv_connector"' not in arg, f"{path}: unparsable kv-transfer-config {arg[:80]}"
                for config in configs:
                    found.extend(offloading_connectors(config))

    assert vllm_images, f"{path} renders no vllm-openai image"
    for image in vllm_images:
        tag = image.rsplit(":", 1)[-1]
        assert tag == VLLM_TAG, f"{path} now runs vLLM {tag}; re-derive the allowed keys from vllm@{tag}"
    assert found, f"{path} renders no OffloadingConnector kv-transfer-config"
    for connector in found:
        extra = connector.get("kv_connector_extra_config") or {}
        allowed = BASE_KEYS | CPU_KEYS
        if extra.get("spec_name") == "TieringOffloadingSpec":
            allowed = (allowed - {"max_tracker_size"}) | TIERING_KEYS
        unread = set(extra) - allowed
        assert not unread, f"OffloadingConnector in vLLM {VLLM_TAG} never reads {sorted(unread)}"
        # offloading/config.py:124-128 raises at startup when both are set.
        assert not {"block_size", "blocks_per_chunk"} <= set(extra), "set only one of block_size, blocks_per_chunk"
