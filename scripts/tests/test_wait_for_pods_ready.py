"""A transient kubectl failure must not abort wait-for-pods-ready.sh before its timeout."""

import os
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "guides/scripts/wait-for-pods-ready.sh"

# Fails the calls listed in FAIL_CALLS (1-based, comma-separated, or "all") after
# printing the first pod line, as kubectl can when a list fails partway.
# PODS=ready lists one Ready pod; PODS=mixed adds a second pod that is not Ready.
FAKE_KUBECTL = """#!/usr/bin/env bash
n=$(( $(cat "$KUBECTL_STATE" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$KUBECTL_STATE"
case "$*" in
  *--no-headers*) out="pod-0   1/1   Running   0   1m" ;;
  *jsonpath*) out="True" ;;
  *) out="NAME    READY   STATUS    RESTARTS   AGE" ;;
esac
if [[ "$FAIL_CALLS" == all || ",$FAIL_CALLS," == *",$n,"* ]]; then
  echo "$out"
  echo "Unable to connect to the server: net/http: TLS handshake timeout" >&2
  exit 1
fi
case "$*" in
  *--no-headers*) echo "$out"; [[ "$PODS" == mixed ]] && echo "pod-1   0/1   Running   0   1m" ;;
  *jsonpath*) echo "$out"; [[ "$PODS" == mixed ]] && echo "False" ;;
  *) echo "$out"; echo "pod-0   1/1     Running   0          1m" ;;
esac
exit 0
"""


@pytest.mark.parametrize(
    ("fail_calls", "pods", "timeout", "returncode", "message", "polls"),
    [
        pytest.param("1", "ready", "60", 0, "All pods are ready!", 1, id="table-call-fails-then-pods-ready"),
        pytest.param("2", "ready", "60", 0, "All pods are ready!", 2, id="count-call-fails-then-pods-ready"),
        pytest.param(
            "3", "ready", "0", 1, "ERROR: Timed out waiting for pods to be ready.", 1,
            id="partial-ready-from-failed-call-is-not-ready",
        ),
        pytest.param(
            "2", "mixed", "0", 1, "ERROR: Timed out waiting for pods to be ready.", 1,
            id="partial-count-from-failed-call-is-not-ready",
        ),
        pytest.param(
            "all", "ready", "5", 1, "ERROR: Timed out waiting for pods to be ready.", 2,
            id="apiserver-down-until-timeout",
        ),
    ],
)
def test_wait_survives_transient_kubectl_errors(tmp_path, fail_calls, pods, timeout, returncode, message, polls):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(FAKE_KUBECTL)
    kubectl.chmod(0o755)
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAIL_CALLS": fail_calls,
        "PODS": pods,
        "KUBECTL_STATE": str(tmp_path / "calls"),
    }

    result = subprocess.run(
        ["bash", str(SCRIPT), "-l", "app=x", "-n", "ns", "-t", timeout],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == returncode, result.stdout + result.stderr
    assert message in result.stdout, result.stdout + result.stderr
    assert result.stdout.count("--- Checking pods") == polls, result.stdout
    assert "Ready: 1/0" not in result.stdout, result.stdout
