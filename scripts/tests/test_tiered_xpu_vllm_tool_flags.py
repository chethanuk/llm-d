"""Regression coverage for Qwen3 tool calling on the Intel XPU tiered-prefix-cache vLLM overlays.

The XPU native overlays serve Qwen3-32B and the LMCache connector overlays serve
Qwen3-8B, both on vLLM v0.34.0. Without ``--enable-auto-tool-choice`` and a tool-call
parser, vLLM rejects requests that carry tools with ``tool_choice: "auto"``; without a
reasoning parser, Qwen3 thinking text stays in the response content. The GPU vLLM
native CPU overlay already sets the same flags.
"""

from __future__ import annotations

import functools
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
XPU_VLLM = "guides/tiered-prefix-cache/modelserver/xpu/vllm"
GPU_SIBLING = "guides/tiered-prefix-cache/modelserver/gpu/vllm/native/cpu/base"
OVERLAYS = [
    (f"{XPU_VLLM}/native/cpu/base", "Qwen/Qwen3-32B"),
    (f"{XPU_VLLM}/native/fs/base", "Qwen/Qwen3-32B"),
    (f"{XPU_VLLM}/lmcache-connector/cpu/base", "Qwen/Qwen3-8B"),
    (f"{XPU_VLLM}/lmcache-connector/fs/base", "Qwen/Qwen3-8B"),
]
FLAGS = (
    "--enable-auto-tool-choice",
    "--tool-call-parser=hermes",
    "--reasoning-parser=qwen3",
)
# vLLM accepts both spellings to turn auto tool choice back off.
DISABLE_FLAGS = ("--disable-auto-tool-choice", "--no-enable-auto-tool-choice")
SHELL_OPERATORS = "\n;&|<>"


@functools.cache
def render(overlay: str) -> str:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render regression")
    result = subprocess.run(
        [kubectl, "kustomize", str(ROOT / overlay)],
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def split_command(script: str) -> list[str]:
    """shlex split that keeps unquoted newlines, separators and redirections as tokens."""
    lexer = shlex.shlex(script, posix=True, punctuation_chars=SHELL_OPERATORS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    # Keep "#" as a token so a comment that ends the exec line cannot hide the flags after it.
    lexer.commenters = ""
    return list(lexer)


def serve_argv(rendered: str) -> list[str]:
    """argv of the modelserver container, with a shell script entrypoint unpacked."""
    containers = [
        container
        for doc in yaml.safe_load_all(rendered)
        if doc and doc.get("kind") == "Deployment"
        for container in doc["spec"]["template"]["spec"]["containers"]
        if container["name"] == "modelserver"
    ]
    assert len(containers) == 1, containers
    container = containers[0]
    command = [str(a) for a in container.get("command") or []]
    args = [str(a) for a in container.get("args") or []]
    if command[-1:] == ["-c"]:
        assert command == ["/bin/bash", "-c"] and len(args) == 1, (command, args)
        script = args[0]
        syntax = subprocess.run(
            ["bash", "-n"],
            input=script,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert syntax.returncode == 0, syntax.stderr
        assert "\\\\\n" not in script, (
            "escaped backslash before a newline is not a continuation"
        )
        # Bash drops a backslash-newline without adding a space, so do the same.
        joined = script.replace("\\\n", "").strip()
        argv = split_command(joined)
        # A dropped line continuation would run the remaining flags as a separate command.
        # Newlines inside the quoted --kv-transfer-config JSON stay part of one token.
        separators = [t for t in argv if t and set(t) <= set(SHELL_OPERATORS)]
        assert not separators, (
            "serve script must be one continued command, no redirections"
        )
        assert not [t for t in argv if t.startswith("#")], (
            "serve script must not hold comments"
        )
        assert argv[:1] == ["exec"]
        return argv[1:]
    return command + args


def option_name(arg: str) -> str:
    """vLLM's argparse accepts underscores in option names, so --tool_call_parser is the same flag."""
    return arg.split("=", 1)[0].replace("_", "-")


def flag_args(argv: list[str]) -> dict[str, list[str]]:
    names = {option_name(arg) for arg in argv if arg.startswith("--")}
    assert "--" not in names, "args after -- are positional to vLLM"
    assert names.isdisjoint(DISABLE_FLAGS), names
    # argparse expands a unique prefix such as --tool-call-parse to the full option.
    known = [option_name(flag) for flag in FLAGS + DISABLE_FLAGS]
    prefixes = [
        n for n in names if n not in known and any(k.startswith(n) for k in known)
    ]
    assert not prefixes, prefixes
    return {
        flag: [arg for arg in argv if option_name(arg) == option_name(flag)]
        for flag in FLAGS
    }


@pytest.mark.parametrize(
    ("overlay", "model"),
    OVERLAYS,
    ids=[o.removeprefix(XPU_VLLM + "/") for o, _ in OVERLAYS],
)
def test_xpu_tiered_vllm_overlay_enables_qwen3_tool_and_reasoning_parsers(
    overlay: str, model: str
) -> None:
    argv = serve_argv(render(overlay))

    assert argv[:3] == ["vllm", "serve", model]
    # vLLM's argparse keeps the last value, so a second parser arg would override ours.
    # Only the "--flag=value" form counts; a bare "--tool-call-parser" fails the match.
    for flag, values in flag_args(argv).items():
        assert values == [flag], (flag, values)
    assert argv[-1] == "--shutdown-timeout=45"

    # Same flags as the GPU sibling, so tool calls parse the same on both.
    assert flag_args(serve_argv(render(GPU_SIBLING))) == {
        flag: [flag] for flag in FLAGS
    }
