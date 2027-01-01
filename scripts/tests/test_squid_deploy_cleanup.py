"""Cleanup of the squid test script (deploy-and-test-squid.sh).

On exit the script deletes by name from the current context, so it must delete
only what this run created. kubectl and openssl are stubs: these tests need no
cluster.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest


SQUID = Path(__file__).resolve().parents[2] / "helpers/multimedia-downloader/implementations/squid"
SSL_BUMP = ["--mode", "ssl-bump", "--registry", "registry.example"]

CONFIG = {"configmap/squid-multimedia-downloader-config"}
DEPLOYMENT = {"deployment.apps/multimedia-downloader"}
OVERLAY = CONFIG | DEPLOYMENT
SERVICE = {"service/multimedia-downloader"}
PROXY = OVERLAY | SERVICE
CA_SECRET = {"secret/squid-ssl-certs"}
SECRETS = CA_SECRET | {"secret/squid-ca-public-cert"}
HTTP_ALL = PROXY | {"pod/curl-test-pod"}
SSL_ALL = PROXY | SECRETS | {"deployment.apps/curl-ssl-test"}

# Logs each call, keeps the names of existing resources in $CLUSTER and the
# contents of each Secret in $CERTS. The call starting with $STOP_AT fails; with $STOP_HOW=partial it first creates one of its
# resources, and with TERM it terminates the whole run the way a cancelled job does.
STUB = """#!/bin/bash
call="${0##*/} $*"
echo "$call" >> "$CALLS"
names=()
case "$call" in
    "kubectl apply -k "*/overlays/* | "kubectl delete -k "*)
        names=(configmap/squid-multimedia-downloader-config deployment.apps/multimedia-downloader) ;;
    "kubectl apply -k "*) names=(deployment.apps/curl-ssl-test) ;;
    "kubectl apply -f -") names=("$(cat)") ;;
    "kubectl apply -f "* | "kubectl delete -f "*) names=(service/multimedia-downloader) ;;
    "kubectl run "*) names=("pod/$2") ;;
    "kubectl get secret "* | "kubectl delete secret "*) names=("${@:3}"); names=("${names[@]/#/secret/}") ;;
    "kubectl get "* | "kubectl delete "*) names=("${@:2}"); names=("${names[@]/#deployment\\//deployment.apps/}") ;;
esac
create() { for n in "$@"; do grep -qxF -- "$n" "$CLUSTER" || echo "$n" >> "$CLUSTER"; done; }
if [[ -n "$STOP_AT" && "$call" == "$STOP_AT"* ]]; then
    [[ "$STOP_HOW" == partial ]] && create "${names[0]}"
    [[ "$STOP_HOW" == TERM ]] && kill -TERM 0
    exit 1
fi
case "$call" in
    "kubectl create secret generic "*) echo "secret/$4" ;;
    "kubectl apply "* | "kubectl run "*)
        create "${names[@]}"
        if [[ "${names[0]}" == secret/* ]]; then echo new > "$CERTS/${names[0]#secret/}"; fi ;;
    "kubectl delete "*)
        for n in "${names[@]}"; do
            left="$(grep -vxF -- "$n" "$CLUSTER")"
            echo "$left" > "$CLUSTER"
            # The script also deletes the test client before creating it, with --wait=true.
            [[ "$n" == -* || "$n" == secret/-* || "$call" == *--wait=true* ]] || echo "$n" >> "$DELETES"
        done ;;
    "kubectl get pod"*) echo squid-pod ;;
    "kubectl get "*) for n in "${names[@]}"; do grep -xF -- "$n" "$CLUSTER"; done; exit 0 ;;
    "kubectl exec"*)  # one squid log entry per request: a miss, then hits
        url="${call##* }"
        grep -qF " $url " "$SQUID_LOG" && result=TCP_HIT || result=TCP_MISS
        echo "0 0 - $result/200 0 GET $url -" >> "$SQUID_LOG" ;;
    "kubectl logs"*) cat "$SQUID_LOG" ;;
    "openssl "*" -out "*) out="${call#* -out }"; touch "${out%% *}" ;;
esac
"""


class Result(NamedTuple):
    code: int
    calls: list[str]
    key_left: bool  # whether the CA key is left
    deleted: set[str]  # what cleanup deletes, existing or not
    cluster: set[str]  # what exists after the run
    output: str
    certs: dict[str, str]  # contents of each Secret after the run


def _run(
    tmp_path: Path, args: list[str], stop_at: str = "", how: str = "fail", existing: set[str] = frozenset()
) -> Result:
    """Run a copy of the script against a stub cluster that holds the existing resources."""
    ignore = shutil.ignore_patterns("squid-ssl-certs")
    test_dir = shutil.copytree(SQUID / "test", tmp_path / "test", ignore=ignore, dirs_exist_ok=True)
    other_run = test_dir / "squid-ssl-certs"
    other_run.mkdir(exist_ok=True)
    for secret in ("squid-ssl-certs", "squid-ca-public-cert"):
        (other_run / f".created-{secret}").touch()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name in ("kubectl", "openssl"):
        (bin_dir / name).write_text(STUB)
        (bin_dir / name).chmod(0o755)
    calls = tmp_path / "calls"
    squid_log = tmp_path / "squid.log"
    deletes = tmp_path / "deletes"
    cluster = tmp_path / "cluster"
    calls.write_text("")
    deletes.write_text("")
    cluster.write_text("".join(f"{name}\n" for name in sorted(existing)))
    squid_log.write_text("")
    certs = tmp_path / "certs"
    certs.mkdir(exist_ok=True)
    for name in existing & SECRETS:
        (certs / name.removeprefix("secret/")).write_text("old\n")
    result = subprocess.run(
        ["/bin/bash", str(test_dir / "deploy-and-test-squid.sh"), *args],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "CALLS": str(calls),
            "DELETES": str(deletes),
            "CLUSTER": str(cluster),
            "CERTS": str(certs),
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
    return Result(
        result.returncode,
        calls.read_text().splitlines(),
        key_left,
        set(deletes.read_text().split()),
        set(cluster.read_text().split()),
        result.stdout,
        {f"secret/{f.name}": f.read_text().strip() for f in certs.iterdir()},
    )


def _old(existing: set[str]) -> dict[str, str]:
    return dict.fromkeys(existing & SECRETS, "old")


def _called(calls: list[str], prefix: str) -> bool:
    return any(c.startswith(prefix) for c in calls)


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
        (SSL_BUMP, "kubectl create secret generic squid-ca-public-cert"),
    ],
    ids=[
        "http-context",
        "ssl-context",
        "no-current-context",
        "ssl-key",
        "ssl-cert",
        "ssl-verify",
        "ssl-manifest",
        "ssl-public-manifest",
    ],
)
def test_nothing_deleted_when_stopped_before_first_apply(
    tmp_path: Path, args: list[str], stop_at: str, how: str
) -> None:
    run = _run(tmp_path, args, stop_at, how)

    assert run.code != 0
    assert not _called(run.calls, "kubectl delete")
    assert _called(run.calls, stop_at)
    assert not run.key_left


@pytest.mark.parametrize("how", ["fail", "TERM"])
@pytest.mark.parametrize(
    ("args", "stop_at", "deletes"),
    [
        ([], "kubectl apply -k", OVERLAY),
        ([], "kubectl apply -f", PROXY),
        ([], "kubectl rollout status", PROXY),
        ([], "kubectl run", HTTP_ALL),
        (SSL_BUMP, "kubectl apply -f -", CA_SECRET),
        (SSL_BUMP, "kubectl apply -k", OVERLAY | SECRETS),
        (SSL_BUMP, "kubectl rollout status", PROXY | SECRETS),
        (SSL_BUMP, "kubectl exec", SSL_ALL),
    ],
    ids=[
        "http-apply",
        "http-service",
        "http-rollout",
        "http-client",
        "ssl-first-secret",
        "ssl-apply",
        "ssl-rollout",
        "ssl-request",
    ],
)
def test_partial_deploy_is_deleted(
    tmp_path: Path, args: list[str], stop_at: str, deletes: set[str], how: str
) -> None:
    run = _run(tmp_path, args, stop_at, how)

    assert run.code != 0
    assert _called(run.calls, stop_at)
    assert run.deleted == deletes
    assert run.cluster == set()
    assert not run.key_left


@pytest.mark.parametrize(
    ("args", "existing", "stop_at", "how", "deletes"),
    [
        ([], OVERLAY, "kubectl apply -k", "fail", set()),
        ([], OVERLAY, "kubectl apply -k", "TERM", set()),
        ([], DEPLOYMENT, "kubectl apply -k", "partial", CONFIG),
        ([], CONFIG, "kubectl apply -f", "fail", DEPLOYMENT | SERVICE),
        ([], SERVICE, "kubectl apply -f", "fail", OVERLAY),
        (SSL_BUMP, CA_SECRET, "kubectl apply -f -", "fail", set()),
        (SSL_BUMP, CA_SECRET, "kubectl apply -f -", "TERM", set()),
        (SSL_BUMP, CA_SECRET, "kubectl apply -k", "fail", OVERLAY | (SECRETS - CA_SECRET)),
        (SSL_BUMP, SECRETS - CA_SECRET, "kubectl apply -k", "partial", OVERLAY | CA_SECRET),
    ],
    ids=[
        "overlay-rejected",
        "overlay-cancelled",
        "overlay-partly-applied",
        "config-existed",
        "service-rejected",
        "secret-rejected",
        "secret-cancelled",
        "first-secret-existed",
        "second-secret-existed",
    ],
)
def test_failed_deploy_keeps_what_existed(
    tmp_path: Path, args: list[str], existing: set[str], stop_at: str, how: str, deletes: set[str]
) -> None:
    run = _run(tmp_path, args, stop_at, how, existing)

    assert run.code != 0
    assert _called(run.calls, stop_at)
    assert run.deleted == deletes
    assert run.cluster == existing


@pytest.mark.parametrize("stop_at", ["kubectl apply -k", "kubectl rollout status"])
def test_failed_match_does_not_count_as_absent(tmp_path: Path, stop_at: str) -> None:
    # grep fails for the script's lookups and works for the stub's, which pass "--".
    grep = tmp_path / "bin" / "grep"
    grep.parent.mkdir()
    grep.write_text('#!/bin/bash\n[[ "$1" == -qxF && "$2" != -- ]] && exit 2\nexec /usr/bin/grep "$@"\n')
    grep.chmod(0o755)

    run = _run(tmp_path, [], stop_at, existing=PROXY)

    assert run.code != 0
    assert _called(run.calls, stop_at)
    assert run.deleted == set()
    assert run.cluster == PROXY


@pytest.mark.parametrize(
    "existing",
    [PROXY, DEPLOYMENT | (SECRETS - CA_SECRET)],
    ids=["http-proxy", "public-secret-only"],
)
def test_ssl_run_refuses_a_proxy_without_the_ca_secret(tmp_path: Path, existing: set[str]) -> None:
    run = _run(tmp_path, SSL_BUMP, existing=existing)

    assert run.code != 0
    assert "--skip-cleanup" in run.output
    assert not _called(run.calls, "kubectl apply")
    assert run.deleted == set()
    assert run.cluster == existing
    assert run.certs == _old(existing)
    assert not run.key_left


def test_skip_cleanup_allows_ssl_over_an_http_proxy(tmp_path: Path) -> None:
    run = _run(tmp_path, [*SSL_BUMP, "--skip-cleanup"], existing=PROXY)

    assert run.code == 0
    assert run.deleted == set()
    assert run.cluster == SSL_ALL
    assert run.key_left


@pytest.mark.parametrize(
    ("args", "lookup", "applies_before"),
    [
        ([], "kubectl get configmap/", 0),
        ([], "kubectl get service/", 1),
        (SSL_BUMP, "kubectl get secret squid-ssl-certs", 0),
        (SSL_BUMP, "kubectl get secret squid-ca-public-cert", 0),
        (SSL_BUMP, "kubectl create secret generic squid-ca-public-cert", 0),
    ],
    ids=["overlay", "service", "first-secret", "second-secret", "second-manifest"],
)
def test_failed_lookup_stops_before_the_apply(
    tmp_path: Path, args: list[str], lookup: str, applies_before: int
) -> None:
    existing = PROXY | SECRETS
    run = _run(tmp_path, args, lookup, existing=existing)

    assert run.code != 0
    assert _called(run.calls, lookup)
    assert sum(c.startswith("kubectl apply") for c in run.calls) == applies_before
    assert run.deleted == set()
    assert run.cluster == existing
    assert run.certs == _old(existing)


@pytest.mark.parametrize(
    ("args", "created"), [([], HTTP_ALL), (SSL_BUMP, SSL_ALL)], ids=["http", "ssl-bump"]
)
@pytest.mark.parametrize("skip_cleanup", [False, True])
def test_successful_run_cleans_up_unless_told_not_to(
    tmp_path: Path, args: list[str], created: set[str], skip_cleanup: bool
) -> None:
    run = _run(tmp_path, args + ["--skip-cleanup"] * skip_cleanup)

    assert run.code == 0
    assert run.deleted == (set() if skip_cleanup else created)
    assert run.cluster == (created if skip_cleanup else set())
    assert run.key_left is (skip_cleanup and args == SSL_BUMP)


@pytest.mark.parametrize(
    ("args", "kept", "client"),
    [
        ([], PROXY, {"pod/curl-test-pod"}),
        (SSL_BUMP, PROXY | SECRETS, {"deployment.apps/curl-ssl-test"}),
    ],
    ids=["http", "ssl-bump"],
)
def test_rerun_keeps_the_proxy_of_a_skip_cleanup_run(
    tmp_path: Path, args: list[str], kept: set[str], client: set[str]
) -> None:
    first = _run(tmp_path, [*args, "--skip-cleanup"])
    assert first.cluster == kept | client

    second = _run(tmp_path, args, existing=first.cluster)

    assert second.code == 0
    # The run replaces the test client, so the client is its own to delete.
    assert second.deleted == client
    assert second.cluster == kept


def test_ssl_runs_keep_separate_certificate_directories(tmp_path: Path) -> None:
    assert _run(tmp_path, [*SSL_BUMP, "--skip-cleanup"]).code == 0
    (first_key,) = tmp_path.rglob("squid-ca-key.pem")

    assert _run(tmp_path, [*SSL_BUMP, "--skip-cleanup"]).code == 0
    keys = list(tmp_path.rglob("squid-ca-key.pem"))
    assert first_key in keys
    assert len({key.parent for key in keys}) == 2
