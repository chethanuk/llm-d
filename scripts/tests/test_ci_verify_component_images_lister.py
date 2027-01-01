"""Tests for the image check in .github/workflows/ci-verify-component-images.yaml.

The "Verify each component image resolves" step runs in a copy of the image
components against a fake docker whose manifest lookups all succeed, so the
tests check how the step reacts to what list-component-images.py returns.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ci-verify-component-images.yaml"
STEP = "Verify each component image resolves"
LISTER = ".github/scripts/list-component-images.py"
IMAGES = "guides/recipes/modelserver/components/images"

BROKEN_KUSTOMIZATION = """\
apiVersion: kustomize.config.k8s.io/v1alpha1
kind: Component
images:
  - name: example
    newTag: [unterminated
"""


def _run_step(tmp_path: Path, tree: str) -> subprocess.CompletedProcess[str]:
    shutil.copytree(ROOT / IMAGES, tmp_path / IMAGES)
    (tmp_path / LISTER).parent.mkdir(parents=True)
    shutil.copy(ROOT / LISTER, tmp_path / LISTER)
    if tree == "empty":
        # A lister that exits 0 without printing anything.
        (tmp_path / LISTER).write_text("")
    if tree == "partial":
        (tmp_path / LISTER).write_text(
            "import sys\nprint('example.com/image:v1')\nsys.exit('lister stopped early')\n"
        )
    if tree == "broken":
        bad = tmp_path / IMAGES / "broken" / "kustomization.yaml"
        bad.parent.mkdir()
        bad.write_text(BROKEN_KUSTOMIZATION)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    docker.write_text("#!/usr/bin/env bash\nexit 0\n")
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["verify-component-images"]["steps"]
    script = next(s for s in steps if s.get("name") == STEP)["run"]
    return subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "EVENT_NAME": "pull_request",
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        },
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "tree, passes, error",
    [
        ("valid", True, ""),
        # The lister crashes on the malformed file; the step must not pass on an empty list.
        ("broken", False, "yaml.parser.ParserError"),
        ("empty", False, "::error::No component images listed"),
        # Some output does not hide the failed exit status.
        ("partial", False, "lister stopped early"),
    ],
    ids=["valid-components", "malformed-kustomization", "no-images-listed", "fails-after-output"],
)
def test_verify_step_fails_without_image_list(
    tmp_path: Path, tree: str, passes: bool, error: str
) -> None:
    result = _run_step(tmp_path, tree)
    output = result.stdout + result.stderr
    assert (result.returncode == 0) is passes, output
    assert error in output, output
