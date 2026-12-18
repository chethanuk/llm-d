"""Regression coverage for the kv-transfer-config of the P/D TPU vLLM overlays.

vLLM parses ``--kv-transfer-config`` into ``KVTransferConfig``, a pydantic dataclass
with ``extra="forbid"``. Any key it does not define, such as ``kv_ip``, makes
``vllm serve`` exit during argument parsing, so both model servers exit before
loading the model. Top-level keys and ``MultiConnector`` child entries under
``kv_connector_extra_config.connectors`` are checked, since vLLM parses both into
``KVTransferConfig``; other ``kv_connector_extra_config`` keys belong to the connector.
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
VARIANTS = ["v5p", "v6", "v7", "v7-dynamic-slice"]
FLAG = "--kv-transfer-config"
SHELLS = {"bash", "/bin/bash", "sh", "/bin/sh"}
OPERATORS = "();<>|&\n"
MULTI_CONNECTORS = {"MultiConnector", "TPUMultiConnector"}
EXPECTED_ROLES = {"prefill": "kv_producer", "decode": "kv_consumer"}
# Fields of KVTransferConfig in vLLM v0.33.0 (vllm/config/kv_transfer.py:56-88, used by the
# vllm-torchtpu image of v6 and v7). The vllm-tpu v0.34.0 image of v5p and v7-dynamic-slice
# has the same nine fields. Recheck on image bumps.
KV_TRANSFER_CONFIG_FIELDS = {
    "kv_connector",
    "engine_id",
    "kv_buffer_device",
    "kv_role",
    "kv_port",
    "kv_connector_extra_config",
    "kv_connector_module_path",
    "enable_permute_local_kv",
    "kv_load_failure_policy",
}


def render(overlay: str) -> str:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render regression")
    result = subprocess.run(
        [kubectl, "kustomize", str(ROOT / overlay)],
        capture_output=True,
        text=True,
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


def serve_argv(container: dict) -> list[str]:
    """argv that reaches vLLM, taken from the ``exec vllm serve`` command of a shell script."""
    argv = [str(a) for a in (container.get("command") or []) + (container.get("args") or [])]
    if not argv or argv[0] not in SHELLS:
        # No shell: the image entrypoint runs vllm serve with these args.
        assert not container.get("command") or argv[:2] == ["vllm", "serve"], argv
        return argv
    assert "-c" in argv and argv.index("-c") + 1 < len(argv), f"unsupported shell layout: {argv}"
    script = argv[argv.index("-c") + 1].replace("\\\n", " ")
    # Newlines and ();<>|& end a shell command; inside quotes they stay part of the word.
    # Comments are dropped here, not by shlex, which would also swallow the ending newline.
    lexer = shlex.shlex(script, posix=True, punctuation_chars=OPERATORS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens, comment = [], False
    for token in lexer:
        comment = (comment or token.startswith("#")) and token != "\n"
        if not comment:
            tokens.append(token)
    start = next((i for i in range(len(tokens)) if tokens[i : i + 3] == ["exec", "vllm", "serve"]), None)
    assert start is not None, f"no exec vllm serve command in: {script}"
    end = next((i for i in range(start, len(tokens)) if tokens[i] and set(tokens[i]) <= set(OPERATORS)), len(tokens))
    # exec replaces the shell, so only blank lines may follow; anything else is unsupported here.
    assert all(token == "\n" for token in tokens[end:]), f"unsupported shell after vllm serve: {tokens[end:]}"
    return tokens[start + 1 : end]


def kv_transfer_configs(argv: list[str]) -> list[dict]:
    configs = []
    for i, token in enumerate(argv):
        name, _, value = token.partition("=")
        name = name.replace("_", "-")  # vLLM accepts --kv_transfer_config too
        base = name.split(".", 1)[0]
        # argparse also accepts unique prefixes such as --kv-transfer-conf.
        assert not (len(base) > 2 and FLAG.startswith(base) and base != name), f"dotted {FLAG} argument: {token}"
        assert not (len(base) > 2 and FLAG.startswith(base) and base != FLAG), f"abbreviated {FLAG}: {token}"
        if name == FLAG:
            configs.append(json.loads(value if _ else argv[i + 1]))
    return configs


@pytest.mark.parametrize("variant", VARIANTS)
def test_pd_tpu_kv_transfer_config_only_uses_vllm_fields(variant: str) -> None:
    overlay = f"guides/pd-disaggregation/modelserver/tpu/{variant}/vllm/gke"
    containers = modelserver_containers(render(overlay))

    assert sorted(containers) == sorted(EXPECTED_ROLES)
    for role, container in containers.items():
        configs = kv_transfer_configs(serve_argv(container))
        assert len(configs) == 1, f"{role}: expected one {FLAG}, got {configs}"
        cfg = configs[0]
        assert cfg.get("kv_role") == EXPECTED_ROLES[role], role
        assert cfg.get("kv_connector"), f"{role}: kv_connector is not set"
        children = []
        if cfg["kv_connector"] in MULTI_CONNECTORS:
            children = cfg.get("kv_connector_extra_config", {}).get("connectors")
            assert children and all(isinstance(c, dict) for c in children), f"{role}: {children}"
        for entry in [cfg, *children]:
            unexpected = sorted(set(entry) - KV_TRANSFER_CONFIG_FIELDS)
            assert not unexpected, f"{role} passes keys vLLM rejects: {unexpected}"
