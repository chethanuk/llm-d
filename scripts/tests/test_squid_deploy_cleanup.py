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

# Logs each call and fails the one starting with $FAIL. The squid log has one
# line per request, in Squid's field order: a miss, then hits.
FAKE_KUBECTL = """#!/usr/bin/env bash
echo "$*" >> "$CALLS"
if [[ -n "$FAIL" && "$*" == "$FAIL"* ]]; then exit 1; fi
case "$1" in
  get) echo squid-pod ;;
  logs)
    for result in $(grep '^exec' "$CALLS" | sed '1s/.*/TCP_MISS/; 2,$s/.*/TCP_HIT/'); do
      echo "0 1 10.0.0.1 $result/200 1 GET http://images.cocodataset.org/val2017/000000039769.jpg"
    done ;;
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
    assert [c for c in calls if "delete" in c.split()] == []


@pytest.mark.parametrize(("fail", "returncode"), [("", 0), ("apply", 1)], ids=["finished", "failed-apply"])
def test_a_run_past_context_setup_deletes_its_resources(tmp_path, fail, returncode):
    result, calls = run(tmp_path, ["--context", "dev"], fail)

    assert result.returncode == returncode, result.stdout + result.stderr
    assert calls[-3:] == [
        "delete pod/curl-test-pod --ignore-not-found --wait=false",
        f"delete -f {SQUID}/test/../../../service.yaml --ignore-not-found",
        f"delete -k {SQUID}/test/../http/overlays/k8s --ignore-not-found",
    ]
