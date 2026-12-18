"""Regression coverage for DeepSeek-V3 tool calling on the wide-EP AMD vLLM overlays.

The prefill and decode roles serve DeepSeek-V3 through ``exec vllm serve``.
Without ``--enable-auto-tool-choice`` and ``--tool-call-parser deepseek_v3``,
vLLM v0.34.0 rejects requests that carry tools with ``tool_choice: "auto"``.
``--chat-template`` uses vLLM's ``tool_chat_template_deepseekr1.jinja``, as the
GPU overlay does. For alternating user/assistant chats without tools it renders
the same prompt as the checkpoint's own template when a generation prompt is
added; v0.34.0's ``tool_chat_template_deepseekv3.jinja`` adds whitespace in
every case tried.
The ROCm image (docker.io/vllm/vllm-openai-rocm) copies vLLM's examples to
``/app/vllm/examples`` (Dockerfile.rocm); the CUDA image path
``/vllm-workspace/examples`` does not exist there.
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHAT_TEMPLATE = "/app/vllm/examples/tool_chat_template_deepseekr1.jinja"
KV_ROLE = {"prefill": "kv_producer", "decode": "kv_consumer"}
# argparse accepts unambiguous prefixes, so an abbreviation can override these.
GUARDED = (
    "--enable-auto-tool-choice",
    "--disable-auto-tool-choice",
    "--no-enable-auto-tool-choice",
    "--tool-call-parser",
    "--chat-template",
    "--kv-transfer-config",
)
CASES = [
    (f"wide-ep/modelserver/amd/vllm/{overlay}", role)
    for overlay in ("base", "amd-ci")
    for role in ("prefill", "decode")
]


def render(overlay: str) -> str:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render regression")
    result = subprocess.run(
        [kubectl, "kustomize", str(ROOT / "guides" / overlay)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def vllm_argv(script: str) -> list[str]:
    lines = [line.strip() for line in script.splitlines()]
    # exec must start its own line (not commented, not behind && or echo), and
    # benchmark CI reads the model off the one bare continuation line.
    assert lines.count("exec vllm serve \\") == 1
    assert sum("exec vllm serve" in line for line in lines) == 1
    i = lines.index("exec vllm serve \\")
    setup = [line for line in lines[:i] if line and not line.startswith("#")]
    assert not setup[-1].endswith(("\\", "&&", "||", "|", "&")), setup[-1]
    # The only bare continuation lines are the model and the kv-transfer-config JSON tail.
    bare = [line for line in lines[i + 1 :] if line.endswith("\\") and not line.startswith("--")]
    assert bare[0] == "deepseek-ai/DeepSeek-V3 \\"
    assert all(line.startswith('"') for line in bare[1:]), bare
    # bash drops backslash-newline without inserting a space.
    joined = script.replace("\\\n", "")
    tail = joined[joined.index("exec vllm serve") :].strip()
    # Newline stays a separator token so a second command after exec is caught;
    # newlines inside the quoted JSON are kept.
    lexer = shlex.shlex(tail, posix=True, punctuation_chars=";&|<>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    argv = list(lexer)
    bad = [t for t in argv if t.startswith("#") or (t and set(t) <= set(";&|<>\n"))]
    assert not bad, f"unexpected shell tokens after exec: {bad}"
    assert argv[0] == "exec"
    return argv[1:]


def values(argv: list[str], name: str) -> list[str]:
    out = []
    for i, tok in enumerate(argv):
        opt, eq, val = tok.partition("=")
        if opt.replace("_", "-") == name:
            out.append(val if eq else argv[i + 1])
    return out


@pytest.mark.parametrize(("overlay", "role"), CASES, ids=[f"{o}:{r}" for o, r in CASES])
def test_wide_ep_amd_vllm_role_enables_deepseek_v3_tool_calling(overlay: str, role: str) -> None:
    dset = next(
        d for d in yaml.safe_load_all(render(overlay)) if d and d.get("kind") == "DisaggregatedSet"
    )
    spec = next(r for r in dset["spec"]["roles"] if r["name"] == role)["spec"]
    containers = spec["leaderWorkerTemplate"]["workerTemplate"]["spec"]["containers"]
    container = next(c for c in containers if c["name"] == "vllm")
    assert container["command"] == ["/bin/bash", "-c"]
    (script,) = container["args"]

    check = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True, timeout=30)
    assert check.returncode == 0, check.stderr

    argv = vllm_argv(script)
    assert argv[:3] == ["vllm", "serve", "deepseek-ai/DeepSeek-V3"]
    assert argv[-2:] == ["--shutdown-timeout", "45"]
    (kv,) = values(argv, "--kv-transfer-config")
    kv = json.loads(kv)
    assert (kv["kv_connector"], kv["kv_role"]) == ("MoRIIOConnector", KV_ROLE[role])

    assert "--" not in argv
    names = [t.split("=", 1)[0].replace("_", "-") for t in argv]
    # vLLM turns --opt.key=value into another --opt JSON value.
    dotted = [n for n in names if n.startswith("--") and "." in n]
    assert not dotted, f"dotted options: {dotted}"
    abbreviated = [n for n in names if any(g != n and g.startswith(n) for g in GUARDED)]
    assert not abbreviated, f"abbreviated options: {abbreviated}"
    assert "--disable-auto-tool-choice" not in names
    assert "--no-enable-auto-tool-choice" not in names
    assert names.count("--enable-auto-tool-choice") == 1, "--enable-auto-tool-choice missing"
    assert argv.count("--enable-auto-tool-choice") == 1, "store_true flag takes no value"
    assert values(argv, "--tool-call-parser") == ["deepseek_v3"]
    assert values(argv, "--chat-template") == [CHAT_TEMPLATE]
