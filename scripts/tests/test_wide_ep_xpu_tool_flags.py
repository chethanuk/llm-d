"""Regression coverage for Qwen3 tool calling on the Intel XPU wide-EP overlay.

The XPU wide-EP LeaderWorkerSet serves Qwen/Qwen3-235B-A22B from a bash script
that ends in ``exec vllm serve``. Without vLLM's ``--enable-auto-tool-choice``,
``--tool-call-parser=hermes`` and ``--reasoning-parser=qwen3``, tool_choice=auto
requests are rejected and reasoning text leaks into the content field. The
p2p-kv-cache-sharing XPU vLLM overlay passes the same flags for Qwen3-0.6B.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
OVERLAY = "wide-ep/modelserver/xpu/vllm/base"
VLLM_ARGS = ("--enable-auto-tool-choice", "--tool-call-parser=hermes", "--reasoning-parser=qwen3")
# vLLM accepts both spellings to turn auto tool choice back off.
DISABLE_ARGS = ("--disable-auto-tool-choice", "--no-enable-auto-tool-choice")
PROTECTED = {arg.split("=", 1)[0] for arg in VLLM_ARGS + DISABLE_ARGS}
# The launch block may only use these expansions; anything else in it (another variable,
# operators, redirections, quotes, comments, brace expansion) could change the argv vLLM gets.
EXPANSION = re.compile(
    r"\$\{(?:GPU_MEMORY_UTILIZATION|MAX_MODEL_LEN|TP_SIZE|DP_SIZE_LOCAL|LWS_LEADER_ADDRESS|START_RANK)\}"
    r"|\$\(\(LWS_GROUP_SIZE \* DP_SIZE_LOCAL\)\)"
)
PLAIN = re.compile(r"[\w ./:=,-]*")


def render(overlay: str) -> str:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render regression")
    result = subprocess.run(
        [kubectl, "kustomize", str(ROOT / "guides" / overlay)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def vllm_container() -> dict:
    lws = [doc for doc in yaml.safe_load_all(render(OVERLAY)) if doc and doc.get("kind") == "LeaderWorkerSet"]
    assert len(lws) == 1, [doc["metadata"]["name"] for doc in lws]
    template = lws[0]["spec"]["leaderWorkerTemplate"]
    # Leader pods inherit workerTemplate only while no leaderTemplate is set.
    assert "leaderTemplate" not in template, template.keys()
    containers = [c for c in template["workerTemplate"]["spec"]["containers"] if c["name"] == "vllm"]
    assert len(containers) == 1, containers
    return containers[0]


def launch_argv(container: dict) -> list[str]:
    assert container["command"] == ["/bin/bash", "-euo", "pipefail", "-c"], container["command"]
    assert len(container["args"]) == 1, container["args"]
    script = container["args"][0]
    syntax = subprocess.run(
        ["bash", "-n"], input=script, capture_output=True, text=True, check=False, timeout=60
    )
    assert syntax.returncode == 0, syntax.stderr
    # Physical lines, untrimmed: a blank line or a space after a backslash ends the command.
    lines = script.rstrip("\n").splitlines()
    starts = [i for i, line in enumerate(lines) if line.lstrip().startswith("exec ")]
    assert len(starts) == 1, starts
    block = lines[starts[0]:]
    for line in block[:-1]:
        assert line.endswith(" \\") and not line.endswith("\\\\"), repr(line)
    assert not block[-1].endswith("\\"), repr(block[-1])
    # Literal container env values reach vLLM, so a flag inside one counts. The rest stand as X.
    env = {e["name"]: e["value"] for e in container.get("env", []) if "value" in e}
    command = EXPANSION.sub(lambda m: env.get(m[0][2:-1], "X"), "".join(line.removesuffix("\\") for line in block))
    assert PLAIN.fullmatch(command), command
    argv = command.split()
    assert argv[0] == "exec", argv
    return argv[1:]


def option_name(arg: str) -> str:
    """vLLM's argparse accepts underscores in option names, so --tool_call_parser is the same flag."""
    return arg.split("=", 1)[0].replace("_", "-")


def test_wide_ep_xpu_vllm_enables_qwen3_tool_and_reasoning_parsers() -> None:
    argv = launch_argv(vllm_container())

    assert argv[:3] == ["vllm", "serve", "Qwen/Qwen3-235B-A22B"], argv
    names = {option_name(arg) for arg in argv if arg.startswith("--")}
    assert names.isdisjoint(DISABLE_ARGS), names
    # argparse expands unambiguous prefixes, so --tool-call-parse=x is --tool-call-parser=x.
    abbreviations = {n for n in names for p in PROTECTED if n != p and p.startswith(n)}
    assert not abbreviations, abbreviations
    # argparse keeps the last value, so a second parser arg would override ours.
    for expected in VLLM_ARGS:
        values = [arg for arg in argv if option_name(arg) == option_name(expected)]
        assert values == [expected], (expected, values)
