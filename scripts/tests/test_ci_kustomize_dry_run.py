"""Tests for the overlay walk in .github/workflows/ci-kustomize-dry-run.yaml.

The "Kustomize build and dry-run all guide overlays" step runs against fake
kustomize and kubectl binaries, so the tests check which overlays it visits
and skips according to guides/.ci-dry-run-guide-exclusions.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ci-kustomize-dry-run.yaml"
STEP = "Kustomize build and dry-run all guide overlays"

# kustomize build prints a manifest; every kubectl call succeeds.
FAKE_BIN = """#!/usr/bin/env bash
echo "kind: ConfigMap"
"""


@pytest.fixture(scope="module")
def passed(tmp_path_factory: pytest.TempPathFactory) -> set[str]:
    tmp = tmp_path_factory.mktemp("dry-run")
    fake_bin = tmp / "bin"
    fake_bin.mkdir()
    for name in ("kustomize", "kubectl"):
        path = fake_bin / name
        path.write_text(FAKE_BIN)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    workflow = yaml.safe_load(WORKFLOW.read_text())
    step = next(s for s in workflow["jobs"]["dry-run"]["steps"] if s.get("name") == STEP)
    script = step["run"].replace("/tmp/", f"{tmp}/")
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "GITHUB_STEP_SUMMARY": str(tmp / "summary.md"),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    return set(re.findall(r"^PASS: (\S+)$", result.stdout, re.MULTILINE))


@pytest.mark.parametrize(
    "overlay, visited",
    [
        # The exclusions file lists recipes/* subpaths but says recipes/gateway is validated.
        ("recipes/gateway/istio", True),
        ("recipes/gateway/agentgateway-openshift", True),
        ("recipes/gateway/envoy-ai-gateway", True),
        ("recipes/gateway/base", False),
        ("recipes/modelserver/common", False),
        ("recipes/observability/tpu", False),
        ("optimized-baseline/modelserver/gpu/vllm/base", True),
    ],
)
def test_dry_run_honours_exclusion_subpaths(passed: set[str], overlay: str, visited: bool) -> None:
    assert (overlay in passed) is visited
