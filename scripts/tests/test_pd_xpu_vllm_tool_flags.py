"""Regression coverage for Qwen3 tool calling on the Intel XPU P/D vLLM overlays.

The XPU ``pd-disaggregation`` vLLM overlays serve Qwen3-0.6B through a
``DisaggregatedSet`` with prefill and decode roles. Without
``--enable-auto-tool-choice`` and a tool parser, vLLM 0.34 returns HTTP 400 for automatic tool choice, the default for
requests with ``tools``. Without the qwen3 reasoning parser, thinking text
comes back in ``content``. The rdma overlay replaces both roles' args, so it
is checked too.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from test_pd_disaggregation_sglang_tool_flags import modelserver_containers

ROOT = Path(__file__).resolve().parents[2]
OVERLAY_ROOT = ROOT / "guides/pd-disaggregation/modelserver/xpu/vllm"
OVERLAYS = ["", "base", "rdma"]
MODEL = "Qwen/Qwen3-0.6B"
FLAGS = ["--enable-auto-tool-choice", "--tool-call-parser", "--reasoning-parser"]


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


def serve_tokens(argv: list[str]) -> list[str]:
    """Split "--flag=value" and spell option names the way vLLM's argparse reads them."""
    tokens = []
    for arg in argv:
        if not arg.startswith("--"):
            tokens.append(arg)
            continue
        name, *value = arg.split("=", 1)
        # Underscores and unique prefixes name the same option.
        name = name.replace("_", "-")
        full = [flag for flag in FLAGS if flag.startswith(name)]
        tokens += [full[0] if len(full) == 1 else name, *value]
    return tokens


def flag_values(tokens: list[str], flag: str) -> list[str]:
    # A flag left without a value counts too: vllm serve rejects it.
    return [tokens[i + 1] if i + 1 < len(tokens) else "" for i, t in enumerate(tokens) if t == flag]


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
        assert tokens.count("--enable-auto-tool-choice") == 1, role
        assert flag_values(tokens, "--tool-call-parser") == ["hermes"], role
        assert flag_values(tokens, "--reasoning-parser") == ["qwen3"], role
