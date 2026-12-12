"""Run calibrate.sh against a fake kubectl to check how it reads Job pod logs."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "guides/recipes/router/calibration/calibrate.sh"
FAILED_POD = "Traceback (most recent call last):\nRuntimeError: HTTP 503 Service Unavailable\n"
GOOD_POD = "warmup done\nPEAK_PREFILL_THROUGHPUT=12345\n"
RESULT = "Measured peakPrefillThroughput = 12345 tokens/sec"
NO_RESULT = "ERROR: Job completed but didn't emit a PEAK_PREFILL_THROUGHPUT= line"

# Pods are calibrate-peak-throughput-<index into FAKE_POD_LOGS>, oldest first.
# `logs job/<name>` reads the oldest pod, as real kubectl does once every pod has
# finished. `get pods` answers only the Job's controller-uid plus phase=Succeeded
# query. A pod whose log file is missing fails to read, like a pod on a lost node.
FAKE_KUBECTL = """#!/bin/bash
IFS=: read -ra pods <<< "$FAKE_POD_LOGS"
case "$1 $2" in
  "get job") echo uid-1 ;;
  "get pods")
    [[ "$*" == *"-l batch.kubernetes.io/controller-uid=uid-1 --field-selector=status.phase=Succeeded"* ]] || exit 3
    if [[ -n "$FAKE_SUCCEEDED" ]]; then echo "pod/calibrate-peak-throughput-$FAKE_SUCCEEDED"; fi ;;
  logs*)
    target="${@: -1}"
    case "$target" in
      pod/calibrate-peak-throughput-*) cat "${pods[${target##*-}]}" ;;
      job/calibrate-peak-throughput) cat "${pods[0]}" ;;
      *) exit 3 ;;
    esac ;;
esac
"""


@pytest.mark.parametrize(
    "pod_logs, succeeded, returncode, expected",
    [
        ([FAILED_POD, GOOD_POD], "1", 0, RESULT),
        ([None, GOOD_POD], "1", 0, RESULT),
        ([GOOD_POD], "0", 0, RESULT),
        ([GOOD_POD], "", 0, RESULT),
        ([FAILED_POD], "0", 1, NO_RESULT),
    ],
    ids=[
        "retry-after-failed-pod",
        "failed-pod-logs-unreadable",
        "single-successful-pod",
        "no-succeeded-pod-falls-back-to-job",
        "succeeded-pod-without-result",
    ],
)
def test_calibrate_reads_result_from_succeeded_pod(
    tmp_path: Path, pod_logs: list[str | None], succeeded: str, returncode: int, expected: str
) -> None:
    if shutil.which("envsubst") is None:
        pytest.skip("envsubst not installed")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(FAKE_KUBECTL)
    kubectl.chmod(0o755)
    paths = []
    for i, log in enumerate(pod_logs):
        path = tmp_path / f"pod-{i}.log"
        if log is not None:
            path.write_text(log)
        paths.append(str(path))

    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_POD_LOGS": ":".join(paths),
        "FAKE_SUCCEEDED": succeeded,
        "VLLM_ENDPOINT": "http://127.0.0.1:1",
        "NAMESPACE": "test-ns",
        "GUIDE_NAME": "test",
    }
    result = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30
    )

    assert result.returncode == returncode, result.stdout + result.stderr
    assert expected in result.stdout, result.stdout + result.stderr
