"""Run guides/scripts/wait-for-pods-ready.sh against a fake kubectl executable."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "guides/scripts/wait-for-pods-ready.sh"

# PODS holds one "<name> <phase> <Ready condition>" line per pod. Like the API
# server, the fake drops the phases that a status.phase!= selector excludes.
# FAIL names the calls that fail, counted from 1, or "all".
FAKE_KUBECTL = """#!/usr/bin/env bash
echo >>"$CALLS"
if [[ $FAIL == all || " $FAIL " == *" $(($(wc -l <"$CALLS"))) "* ]]; then
  echo "Unable to connect to the server" >&2
  # A failing call may already have printed part of its result.
  [[ "$*" != *jsonpath* ]] || echo True
  exit 1
fi
pods="$PODS"
for arg in "$@"; do
  case "$arg" in
    --field-selector=*)
      for term in $(tr ',' ' ' <<<"${arg#--field-selector=}"); do
        pods=$(grep -v " ${term#status.phase!=} " <<<"$pods")
      done ;;
  esac
done
case "$*" in
  *jsonpath*) awk 'NF {print $3}' <<<"$pods" ;;
  *"-o name"*) awk 'NF {print "pod/" $1}' <<<"$pods" ;;
  *)
    # Like kubectl, the human-readable output reports an empty list on stderr.
    [[ -n $pods ]] || echo "No resources found in ns namespace." >&2
    awk 'NF {print $1, $2}' <<<"$pods" ;;
esac
"""


def run_script(tmp_path, pods, timeout, fail=""):
    # The fake sleep lets the script poll again without waiting.
    for name, body in (("kubectl", FAKE_KUBECTL), ("sleep", "#!/usr/bin/env bash\n")):
        fake = tmp_path / name
        fake.write_text(body)
        fake.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "PODS": "\n".join(pods),
        "FAIL": fail,
        "CALLS": str(tmp_path / "calls"),
    }
    return subprocess.run(
        ["bash", str(SCRIPT), "-l", "app=web", "-n", "ns", "-t", str(timeout)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.mark.parametrize(
    ("pods", "code", "count"),
    [
        (["web-1 Running True", "web-2 Running True"], 0, "2/2"),
        (["web-0 Failed False", "web-1 Running True", "web-2 Running True"], 0, "2/2"),
        (["job-0 Succeeded False", "web-1 Running True"], 0, "1/1"),
        (["web-0 Failed False", "web-1 Running False"], 1, "0/1"),
        (["web-1 Pending False", "web-2 Running True"], 1, "1/2"),
        (["web-0 Failed False"], 1, "0/0"),
    ],
)
def test_only_unfinished_pods_have_to_be_ready(tmp_path, pods, code, count):
    # With -t 0 the script looks once and does not sleep.
    result = run_script(tmp_path, pods, 0)

    assert f"Ready: {count}\n" in result.stdout
    assert result.returncode == code, result.stdout + result.stderr


@pytest.mark.parametrize("fail", ["1", "2", "3"], ids=["table_call", "total_call", "ready_call"])
def test_one_failed_kubectl_call_does_not_end_the_wait(tmp_path, fail):
    result = run_script(tmp_path, ["web-1 Running True"], 10, fail)

    assert "All pods are ready!\n" in result.stdout, result.stdout + result.stderr
    assert result.returncode == 0


@pytest.mark.parametrize("fail", ["all", "2", "3"], ids=["every_call", "count_call", "ready_call_after_output"])
def test_failing_kubectl_ends_at_the_timeout_with_its_message(tmp_path, fail):
    result = run_script(tmp_path, ["web-1 Running True"], 0, fail)

    assert "ERROR: Timed out waiting for pods to be ready.\n" in result.stdout, result.stdout + result.stderr
    assert "Unable to connect to the server\n" in result.stderr
    assert "Ready:" not in result.stdout
    assert result.returncode == 1


def test_failures_until_the_timeout_keep_polling(tmp_path):
    result = run_script(tmp_path, ["web-1 Running True"], 10, "all")

    assert "elapsed: 10s" in result.stdout, result.stdout + result.stderr
    assert "ERROR: Timed out waiting for pods to be ready.\n" in result.stdout
    assert result.returncode == 1


@pytest.mark.parametrize("number", [0, 1, 3], ids=["no_pods", "one_pod", "many_pods"])
def test_each_poll_counts_pods_and_reports_an_empty_list_once(tmp_path, number):
    result = run_script(tmp_path, [f"web-{i} Running True" for i in range(number)], 0)

    assert f"Ready: {number}/{number}\n" in result.stdout, result.stdout + result.stderr
    assert result.stderr.count("No resources found") == (0 if number else 1)
