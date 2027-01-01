"""Run the squid deploy-and-test script against a fake kubectl executable.

Cleanup deletes by name from the current context, so it must run only once the
requested context is set up.
"""

import os
import subprocess
from pathlib import Path

import pytest

SQUID = Path(__file__).resolve().parents[2] / "helpers/multimedia-downloader/implementations/squid"
SCRIPT = SQUID / "test/deploy-and-test-squid.sh"

# Logs each call and fails the one starting with $FAIL. The squid log reports a
# miss for the first request and a hit for the second.
FAKE_KUBECTL = """#!/usr/bin/env bash
echo "$*" >> "$CALLS"
if [[ -n "$FAIL" && "$*" == "$FAIL"* ]]; then exit 1; fi
case "$1" in
  get) echo squid-pod ;;
  logs)
    result=TCP_MISS
    (( $(grep -c '^exec' "$CALLS") > 1 )) && result=TCP_HIT
    echo "$result/200 GET http://images.cocodataset.org/val2017/000000039769.jpg" ;;
esac
"""


def run(tmp_path, args, fail=""):
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(FAKE_KUBECTL)
    kubectl.chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "CALLS": str(calls), "FAIL": fail},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return result, calls.read_text().splitlines()


@pytest.mark.parametrize(
    ("args", "fail"),
    [
        (["--context", "typo"], "config use-context typo"),
        ([], "config view"),
    ],
    ids=["unknown-context", "unreadable-config"],
)
def test_nothing_is_deleted_when_context_setup_fails(tmp_path, args, fail):
    result, calls = run(tmp_path, args, fail)

    assert result.returncode != 0
    assert [c for c in calls if c.startswith("delete")] == []


def test_a_finished_run_deletes_its_resources(tmp_path):
    result, calls = run(tmp_path, ["--context", "dev"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[-3:] == [
        "delete pod/curl-test-pod --ignore-not-found --wait=false",
        f"delete -f {SQUID}/test/../../../service.yaml --ignore-not-found",
        f"delete -k {SQUID}/test/../http/overlays/k8s --ignore-not-found",
    ]
