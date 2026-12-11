"""The Torch TPU overlays pass the startup checks of the vllm-torchtpu image they run.

The TPU precise-prefix tokenizer pools inherit the tag of the torch-tpu-vllm
release component and only swap the image name to the CPU build of vLLM. The
router matches the pool's token IDs against the KV-cache events of the model
server, so the pool must run the vLLM release the server image is built on.

vllm-torchtpu v0.34.0 validates every Raiden P/D connector at startup
(src/vllm_torchtpu/distributed/kv_transfer/raiden_pd_validation.py): it raises
on any env of the removed ZMQ/SHM backend and requires
TPU_USE_RAIDEN_KV_CACHE_MANAGER plus exactly one admission flag.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
GUIDES = ROOT / "guides"
SERVER_IMAGE = "docker.io/vllm/vllm-torchtpu"
POOL_IMAGE = "docker.io/vllm/vllm-openai-cpu"

# vLLM release each server image is built on, from VLLM_COMMIT_HASH in the image
# config history. A server image missing here fails the test: add it with its
# vLLM release.
SERVER_VLLM = {
    f"{SERVER_IMAGE}:v0.33.0": "v0.33.0",
    f"{SERVER_IMAGE}:v0.34.0": "v0.34.0",
}

# (model server overlay, its tokenizer pool overlay), both under guides/
PAIRS = [
    pytest.param(
        f"precise-prefix-cache-routing/modelserver/tpu/{tpu}/vllm/base",
        f"precise-prefix-cache-routing/modelserver/tpu/{tpu}/vllm/tokenizer",
        id=f"precise-prefix-cache-routing-tpu-{tpu}",
    )
    for tpu in ("v6", "v7")
]

# Images whose startup rejects the settings below.
RAIDEN_PD_CHECKED = {f"{SERVER_IMAGE}:v0.34.0"}
RAIDEN_PD_CONNECTORS = {"TPUConnector", "TPURaidenConnector"}
RAIDEN_PD_ADMISSION_FLAGS = {
    "TPU_RAIDEN_QWEN35_ADMISSION",
    "TPU_RAIDEN_KIMIK3_ADMISSION",
    "TPU_RAIDEN_GLM_ADMISSION",
    "TPU_RAIDEN_DSV4_ADMISSION",
}
# vllm_torchtpu.envs.env_bool spellings; any other value fails startup.
ENV_TRUE = {"true", "1", "yes", "on"}
ENV_FALSE = {"false", "0", "no", "off"}
REMOVED_KV_TRANSFER_ENVS = {
    "TPU_USE_RAIDEN_CONNECTOR",
    "TPU_SIDE_CHANNEL_PORT",
    "TPU_KV_TRANSFER_CHANNEL_NUMBER",
    "TPU_KV_TRANSFER_NAMESPACE",
    "TPU_KV_SHM_POOL_GB",
    "TPU_KV_COORD_EXECUTOR_MAX_WORKERS",
    "TPU_KV_CHANNEL_EXECUTOR_MAX_WORKERS",
    "TPU_KV_STAGE_WAITER_POOL_SIZE",
    "TPU_KV_STAGE_WAIT_TIMEOUT_SECS",
    "TPU_IPC_SOCKET_DIR",
    "TPU_KV_WARMUP_ENABLED",
    "TPU_KV_LATENCY_LOG_INTERVAL",
    "TPU_KV_PIN_SHM",
    "TPU_RAIDEN_TRANSFER_NUM_SLOTS",
    "TPU_KV_D2H_CONCURRENCY",
    "TPU_KV_H2D_CONCURRENCY",
    "TPU_KV_PULL_CONCURRENCY",
    "TPU_KV_ZMQ_RCVHWM",
    "TPU_KV_ZMQ_SNDHWM",
    "TPU_KV_PULL_LINGER_MS",
    "TPU_KV_ENABLE_SHM_SNAPSHOT",
    "TPU_KV_SNAPSHOT_DIR",
    "TPU_KV_PULL_WAIT_LOG_INTERVAL_S",
    "VLLM_TORCHTPU_IPC_KEY",
    "TPU_NODE_ID",
}

TORCH_TPU_OVERLAYS = sorted(
    str(path.parent.relative_to(GUIDES))
    for path in GUIDES.rglob("kustomization.yaml")
    if "images/torch-tpu-vllm/release" in path.read_text()
)


def render(path: str) -> str:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render regression")
    result = subprocess.run(
        [kubectl, "kustomize", str(GUIDES / path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def containers(node: object) -> list[dict]:
    """Every container spec (a mapping with image and name) anywhere in node."""
    if isinstance(node, list):
        return [c for item in node for c in containers(item)]
    if not isinstance(node, dict):
        return []
    found = [node] if isinstance(node.get("image"), str) and "name" in node else []
    return found + [c for value in node.values() for c in containers(value)]


def images(rendered: str) -> list[str]:
    return [
        container["image"]
        for doc in yaml.safe_load_all(rendered)
        if doc and doc.get("kind") == "Deployment"
        for container in doc["spec"]["template"]["spec"]["containers"]
    ]


def kv_connectors(container: dict) -> set[str]:
    """Connector names in --kv-transfer-config, including multi-connector children."""
    args = [str(a) for a in container.get("command", []) + container.get("args", [])]
    names: set[str] = set()
    for i, arg in enumerate(args):
        value = arg.split("=", 1)[1] if arg.startswith("--kv-transfer-config=") else None
        if arg == "--kv-transfer-config" and i + 1 < len(args):
            value = args[i + 1]
        if value is None:
            # shell-wrapped commands carry the flag inside one string
            names |= set(re.findall(r'"kv_connector"\s*:\s*"(\w+)"', arg))
            continue
        config = json.loads(value)
        names.add(config.get("kv_connector", ""))
        for child in config.get("kv_connector_extra_config", {}).get("connectors", []):
            names.add(child.get("kv_connector", ""))
    return names


def env_on(where: str, env: dict[str, str], name: str) -> bool:
    value = env.get(name, "").strip().lower()
    assert value in ENV_TRUE | ENV_FALSE | {""}, f"{where} {name}={env[name]!r} is not a boolean"
    return value in ENV_TRUE


@pytest.mark.parametrize(("server", "pool"), PAIRS)
def test_tpu_tokenizer_pool_runs_the_server_vllm_release(server: str, pool: str) -> None:
    rendered_server, rendered_pool = images(render(server)), images(render(pool))
    server_images = [image for image in rendered_server if image in SERVER_VLLM]
    assert len(server_images) == 1, (
        f'add "<server image>": "<vLLM tag>" to SERVER_VLLM, server images: {rendered_server}'
    )
    pool_images = [image for image in rendered_pool if image.startswith(POOL_IMAGE + ":")]
    assert len(pool_images) == 1, f"expected one {POOL_IMAGE} container, got {rendered_pool}"

    assert pool_images[0].rsplit(":", 1)[1] == SERVER_VLLM[server_images[0]]


@pytest.mark.parametrize("overlay", TORCH_TPU_OVERLAYS)
def test_torch_tpu_pd_overlay_passes_raiden_startup_checks(overlay: str) -> None:
    for doc in yaml.safe_load_all(render(overlay)):
        for container in containers(doc):
            if container["image"] not in RAIDEN_PD_CHECKED:
                continue
            if not kv_connectors(container) & RAIDEN_PD_CONNECTORS:
                continue
            env = {e["name"]: str(e.get("value", "")) for e in container.get("env", [])}
            where = f'{doc["kind"]}/{doc["metadata"]["name"]} container {container["name"]}'
            assert not env.keys() & REMOVED_KV_TRANSFER_ENVS, (
                f"{where} sets removed envs {sorted(env.keys() & REMOVED_KV_TRANSFER_ENVS)}"
            )
            assert env_on(where, env, "TPU_USE_RAIDEN_KV_CACHE_MANAGER"), (
                f"{where} needs TPU_USE_RAIDEN_KV_CACHE_MANAGER=1"
            )
            flags = [f for f in sorted(RAIDEN_PD_ADMISSION_FLAGS) if env_on(where, env, f)]
            assert len(flags) == 1, f"{where} needs exactly one admission flag, has {flags}"
