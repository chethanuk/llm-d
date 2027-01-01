"""Cleanup of the squid test script (deploy-and-test-squid.sh).

On exit the script deletes by name from the current context, so it must delete
only what this run started to apply. kubectl and openssl are stubs: these tests
need no cluster.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


SQUID = Path(__file__).resolve().parents[2] / "helpers/multimedia-downloader/implementations/squid"
SSL_BUMP = ["--mode", "ssl-bump", "--registry", "registry.example"]

# What cleanup deletes, as prefixes of the calls. The script also deletes the test
# client before creating it, with --wait=true.
OVERLAY = "kubectl delete -k"
SERVICE = "kubectl delete -f"
PROXY = [OVERLAY, SERVICE]
CA_SECRET = "kubectl delete secret squid-ssl-certs --ignore-not-found"
SECRETS = "kubectl delete secret squid-ssl-certs squid-ca-public-cert --ignore-not-found"
HTTP_CLIENT = "kubectl delete pod/curl-test-pod --ignore-not-found --wait=false"
SSL_CLIENT = "kubectl delete deployment/curl-ssl-test --ignore-not-found --wait=false"
HTTP_ALL = [*PROXY, HTTP_CLIENT]
SSL_ALL = [*PROXY, SECRETS, SSL_CLIENT]

# Logs each call. The call starting with $STOP_AT fails, or with $STOP_HOW=TERM
# terminates the whole run the way a cancelled job does.
STUB = """#!/bin/bash
call="${0##*/} $*"
echo "$call" >> "$CALLS"
if [[ -n "$STOP_AT" && "$call" == "$STOP_AT"* ]]; then
    [[ "$STOP_HOW" == TERM ]] && kill -TERM 0
    exit 1
fi
case "$call" in
    "kubectl apply -f -") cat > /dev/null ;;  # an unread pipe fails the writer
    "kubectl get pod"*) echo squid-pod ;;
    "kubectl exec"*)  # one squid log entry per request: a miss, then hits
        url="${call##* }"
        grep -qF " $url " "$SQUID_LOG" && result=TCP_HIT || result=TCP_MISS
        echo "0 0 - $result/200 0 GET $url -" >> "$SQUID_LOG" ;;
    "kubectl logs"*) cat "$SQUID_LOG" ;;
    "openssl "*" -out "*) out="${call#* -out }"; touch "${out%% *}" ;;
esac
"""


def _run(tmp_path: Path, args: list[str], stop_at: str = "", how: str = "fail"):
    """Run a copy of the script; return (exit code, calls, whether the CA key is left)."""
    ignore = shutil.ignore_patterns("squid-ssl-certs")
    test_dir = shutil.copytree(SQUID / "test", tmp_path / "test", ignore=ignore, dirs_exist_ok=True)
    other_run = test_dir / "squid-ssl-certs"
    other_run.mkdir(exist_ok=True)
    for secret in ("squid-ssl-certs", "squid-ca-public-cert"):
        (other_run / f".apply-started-{secret}").touch()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name in ("kubectl", "openssl"):
        (bin_dir / name).write_text(STUB)
        (bin_dir / name).chmod(0o755)
    calls = tmp_path / "calls"
    squid_log = tmp_path / "squid.log"
    calls.write_text("")
    squid_log.write_text("")
    result = subprocess.run(
        ["/bin/bash", str(test_dir / "deploy-and-test-squid.sh"), *args],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "CALLS": str(calls),
            "STOP_AT": stop_at,
            "STOP_HOW": how,
            "SQUID_LOG": str(squid_log),
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        start_new_session=True,  # keeps TERM away from pytest
    )
    assert "Deleted what this run applied." not in result.stdout
    key_left = any(tmp_path.rglob("squid-ca-key.pem"))
    return result.returncode, calls.read_text().splitlines(), key_left


def _made(calls: list[str], prefixes: list[str]) -> list[str]:
    """The prefixes that at least one call starts with."""
    return [p for p in prefixes if any(c.startswith(p) for c in calls)]


def _assert_cleanup(calls: list[str], deletes: list[str]) -> None:
    """Cleanup made these delete calls and no others."""
    made = [c for c in calls if c.startswith("kubectl delete") and "--wait=true" not in c]
    assert _made(made, deletes) == deletes, made
    assert len(made) == len(deletes), made


@pytest.mark.parametrize("how", ["fail", "TERM"])
@pytest.mark.parametrize(
    ("args", "stop_at"),
    [
        (["--context", "typo"], "kubectl config use-context typo"),
        ([*SSL_BUMP, "--context", "typo"], "kubectl config use-context typo"),
        ([], "kubectl config view"),
        (SSL_BUMP, "openssl genrsa"),
        (SSL_BUMP, "openssl req"),
        (SSL_BUMP, "openssl x509"),
        (SSL_BUMP, "kubectl create secret generic squid-ssl-certs"),
    ],
    ids=[
        "http-context",
        "ssl-context",
        "no-current-context",
        "ssl-key",
        "ssl-cert",
        "ssl-verify",
        "ssl-manifest",
    ],
)
def test_nothing_deleted_when_stopped_before_first_apply(
    tmp_path: Path, args: list[str], stop_at: str, how: str
) -> None:
    code, calls, key_left = _run(tmp_path, args, stop_at, how)

    assert code != 0
    assert _made(calls, ["kubectl delete"]) == []
    assert _made(calls, [stop_at])
    assert not key_left


@pytest.mark.parametrize("how", ["fail", "TERM"])
@pytest.mark.parametrize(
    ("args", "stop_at", "deletes"),
    [
        ([], "kubectl apply -k", [OVERLAY]),
        ([], "kubectl apply -f", PROXY),
        ([], "kubectl rollout status", PROXY),
        ([], "kubectl run", HTTP_ALL),
        (SSL_BUMP, "kubectl apply -f -", [CA_SECRET]),
        (SSL_BUMP, "kubectl create secret generic squid-ca-public-cert", [CA_SECRET]),
        (SSL_BUMP, "kubectl apply -k", [OVERLAY, SECRETS]),
        (SSL_BUMP, "kubectl rollout status", [*PROXY, SECRETS]),
        (SSL_BUMP, "kubectl exec", SSL_ALL),
    ],
    ids=[
        "http-apply",
        "http-service",
        "http-rollout",
        "http-client",
        "ssl-first-secret",
        "ssl-second-secret",
        "ssl-apply",
        "ssl-rollout",
        "ssl-request",
    ],
)
def test_partial_deploy_is_deleted(
    tmp_path: Path, args: list[str], stop_at: str, deletes: list[str], how: str
) -> None:
    code, calls, key_left = _run(tmp_path, args, stop_at, how)

    assert code != 0
    assert _made(calls, [stop_at])
    _assert_cleanup(calls, deletes)
    assert not key_left


@pytest.mark.parametrize(
    ("args", "deletes"), [([], HTTP_ALL), (SSL_BUMP, SSL_ALL)], ids=["http", "ssl-bump"]
)
@pytest.mark.parametrize("skip_cleanup", [False, True])
def test_successful_run_cleans_up_unless_told_not_to(
    tmp_path: Path, args: list[str], deletes: list[str], skip_cleanup: bool
) -> None:
    code, calls, key_left = _run(tmp_path, args + ["--skip-cleanup"] * skip_cleanup)

    assert code == 0
    _assert_cleanup(calls, [] if skip_cleanup else deletes)
    assert key_left is (skip_cleanup and args == SSL_BUMP)


def test_ssl_runs_keep_separate_certificate_directories(tmp_path: Path) -> None:
    code, _, _ = _run(tmp_path, [*SSL_BUMP, "--skip-cleanup"])
    assert code == 0
    (first_key,) = tmp_path.rglob("squid-ca-key.pem")

    code, _, _ = _run(tmp_path, [*SSL_BUMP, "--skip-cleanup"])
    assert code == 0
    keys = list(tmp_path.rglob("squid-ca-key.pem"))
    assert first_key in keys
    assert len({key.parent for key in keys}) == 2
