"""Regression coverage for Qwen3 tool calling on the Intel XPU P/D vLLM overlays.

The XPU ``pd-disaggregation`` vLLM overlays serve Qwen3-0.6B through a
``DisaggregatedSet`` with prefill and decode roles. Without
``--enable-auto-tool-choice`` and a tool parser, vLLM 0.34 rejects requests that
carry ``tools`` with HTTP 400, and without the qwen3 reasoning parser thinking
text comes back in ``content``. The rdma overlay replaces both roles' args, so it
is checked too.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
OVERLAY_ROOT = ROOT / "guides/pd-disaggregation/modelserver/xpu/vllm"
OVERLAYS = ["", "base", "rdma"]
MODEL = "Qwen/Qwen3-0.6B"


def render(overlay: str) -> str:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render regression")
    result = subprocess.run(
        [kubectl, "kustomize", str(OVERLAY_ROOT / overlay)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def modelserver_containers(rendered: str) -> dict[str, dict]:
    disaggregated_set = next(
        doc
        for doc in yaml.safe_load_all(rendered)
        if doc and doc.get("kind") == "DisaggregatedSet"
    )
    containers = {}
    for role in disaggregated_set["spec"]["roles"]:
        pod_spec = role["spec"]["leaderWorkerTemplate"]["workerTemplate"]["spec"]
        for container in pod_spec["containers"]:
            if container["name"] == "modelserver":
                containers[role["name"]] = container
    return containers


def serve_tokens(argv: list[str]) -> list[str]:
    """Split "--flag=value" so it reads the same as "--flag value"."""
    tokens = []
    for arg in argv:
        tokens += arg.split("=", 1) if arg.startswith("--") else [arg]
    return tokens


def flag_values(tokens: list[str], flag: str) -> list[str]:
    return [tokens[i + 1] for i, t in enumerate(tokens[:-1]) if t == flag]


@pytest.mark.parametrize("overlay", OVERLAYS, ids=["root", "base", "rdma"])
def test_qwen3_pd_xpu_vllm_overlay_enables_tool_and_reasoning_parsers(
    overlay: str,
) -> None:
    containers = modelserver_containers(render(overlay))

    assert sorted(containers) == ["decode", "prefill"]
    for role, container in containers.items():
        argv = [str(a) for a in container["command"] + container["args"]]
        tokens = serve_tokens(argv)

        assert argv[:3] == ["vllm", "serve", MODEL], role
        assert argv.count("--enable-auto-tool-choice") == 1, role
        assert flag_values(tokens, "--tool-call-parser") == ["hermes"], role
        assert flag_values(tokens, "--reasoning-parser") == ["qwen3"], role
