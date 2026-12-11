"""DigitalOcean monitoring setup must only act on its own Helm release.

docs/infrastructure/providers/digitalocean/monitoring/setup-monitoring.sh manages the
release `prometheus` in namespace `llm-d-monitoring`. The observability recipe installs a
different release (`llmd`, chart `kube-prometheus-stack-<ver>`) into the same namespace, so
the CHART column of `helm list` also contains "prometheus". A substring match on that table
makes install run `helm upgrade prometheus` (no such release) and uninstall run
`helm uninstall prometheus` and then delete the shared ServiceMonitors and namespace.

These tests run the script against fake `helm` and `kubectl` executables. The fake helm
keeps release name, chart and status, filters `helm list` by status flags (defaulting to
deployed and failed as helm 3 does; the script always passes explicit flags), and reports "release: not found" for a missing
release. Setting HELM_STATUS_ERROR makes `helm status` fail the way it does when the
cluster is unreachable.
"""

import os
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (
    ROOT / "docs/infrastructure/providers/digitalocean/monitoring/setup-monitoring.sh"
)
NAMESPACE = "llm-d-monitoring"
CHART = "kube-prometheus-stack-80.4.1"

FAKE_HELM = r"""#!/bin/bash
{ printf 'helm\t'; printf '%q ' "$@"; printf '\n'; } >> "$CALLS_LOG"
verb="${1:-}"; shift || true
args=("$@")
has() { local f; for f in "${args[@]}"; do [[ "$f" == "$1" || "$f" == "${2:-$1}" ]] && return 0; done; return 1; }
first_positional() {
  local i a
  for ((i = 0; i < ${#args[@]}; i++)); do
    a="${args[$i]}"
    case "$a" in
      -n|--namespace|-f|--filter|--timeout|--values) i=$((i + 1)) ;;
      -*) ;;
      *) echo "$a"; return ;;
    esac
  done
}
exists() { cut -f1 "$STATE" | grep -qxF "$1"; }
add() { printf '%s\t%s\tdeployed\n' "$1" "$CHART" >> "$STATE"; }
case "$verb" in
  list)
    quiet=0; filter=""; mask=""
    for ((i = 0; i < ${#args[@]}; i++)); do
      case "${args[$i]}" in
        -q|--short) quiet=1 ;;
        -f|--filter) filter="${args[$((i + 1))]}"; i=$((i + 1)) ;;
        --filter=*) filter="${args[$i]#--filter=}" ;;
        -n|--namespace) i=$((i + 1)) ;;
        --pending) mask+=" pending-install pending-upgrade pending-rollback" ;;
        --deployed|--failed|--uninstalling|--superseded|--uninstalled) mask+=" ${args[$i]#--}" ;;
        -*) echo "Error: unknown flag: ${args[$i]}" >&2; exit 1 ;;
      esac
    done
    [[ $quiet -eq 0 ]] && printf 'NAME\tNAMESPACE\tREVISION\tUPDATED\tSTATUS\tCHART\tAPP VERSION\n'
    [[ -z "$mask" ]] && mask=" deployed failed"
    while IFS=$'\t' read -r name chart st; do
      [[ -z "$name" ]] && continue
      [[ "$mask " != *" $st "* ]] && continue
      [[ -n "$filter" ]] && ! echo "$name" | grep -qE -- "$filter" && continue
      if [[ $quiet -eq 1 ]]; then echo "$name"
      else printf '%s\t%s\t1\t2026-01-01\t%s\t%s\t1.0\n' "$name" "$NS" "$st" "$chart"; fi
    done < "$STATE"
    ;;
  status)
    if [[ -n "${HELM_STATUS_ERROR:-}" ]]; then echo "Error: Kubernetes cluster unreachable" >&2; exit 1; fi
    name="$(first_positional)"
    if exists "$name"; then exit 0; fi
    echo "Error: release: not found" >&2; exit 1 ;;
  install)
    name="$(first_positional)"
    if exists "$name"; then echo "Error: INSTALLATION FAILED: cannot re-use a name that is still in use" >&2; exit 1; fi
    add "$name" ;;
  upgrade)
    name="$(first_positional)"
    if ! exists "$name"; then
      if has --install -i; then add "$name"
      else echo "Error: UPGRADE FAILED: \"$name\" has no deployed releases" >&2; exit 1; fi
    fi ;;
  uninstall)
    name="$(first_positional)"
    if ! exists "$name"; then echo "Error: uninstall: Release not loaded: $name: release: not found" >&2; exit 1; fi
    awk -F'\t' -v n="$name" '$1 != n' "$STATE" > "$STATE.tmp"; mv "$STATE.tmp" "$STATE" ;;
esac
exit 0
"""

FAKE_KUBECTL = """#!/bin/bash
{ printf 'kubectl\t'; printf '%q ' "$@"; printf '\n'; } >> "$CALLS_LOG"
if [[ "${1:-}" == apply ]]; then cat > /dev/null; fi
exit 0
"""

LLMD = ("llmd", "deployed")
PROMETHEUS = ("prometheus", "deployed")


def _run(
    tmp_path: Path,
    releases: list[tuple[str, str]],
    args: list[str],
    status_error: bool = False,
):
    """Run the script; return (result, {"helm": argvs, "kubectl": argvs}, final release names)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("helm", FAKE_HELM), ("kubectl", FAKE_KUBECTL)):
        exe = bin_dir / name
        exe.write_text(body)
        exe.chmod(0o755)
    state = tmp_path / "releases.tsv"
    state.write_text("".join(f"{n}\t{CHART}\t{st}\n" for n, st in releases))
    calls_log = tmp_path / "calls.log"
    calls_log.touch()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STATE": str(state),
        "CALLS_LOG": str(calls_log),
        "CHART": CHART,
        "NS": NAMESPACE,
    }
    if status_error:
        env["HELM_STATUS_ERROR"] = "1"
    else:
        env.pop("HELM_STATUS_ERROR", None)
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls: dict[str, list[list[str]]] = {"helm": [], "kubectl": []}
    for line in calls_log.read_text().splitlines():
        tool, _, rest = line.partition("\t")
        calls[tool].append(shlex.split(rest))
    final = {line.split("\t")[0] for line in state.read_text().splitlines()}
    return result, calls, final


def _ran(calls: list[list[str]], verb: str, name: str) -> bool:
    return any(c[:2] == [verb, name] for c in calls)


def _deleted_namespace(kubectl: list[list[str]]) -> bool:
    return any(
        c[:1] == ["delete"]
        and c[1] in ("namespace", "namespaces", "ns")
        and NAMESPACE in c
        for c in kubectl
    )


def _deleted_all(kubectl: list[list[str]]) -> bool:
    return any(c[:1] == ["delete"] and "--all" in c for c in kubectl)


def _in_namespace(c: list[str]) -> bool:
    return "-n" in c and c[c.index("-n") + 1] == NAMESPACE


def _deleted_own_objects(kubectl: list[list[str]]) -> bool:
    # --ignore-not-found keeps a repeat uninstall from failing under set -e
    deletes = [
        c
        for c in kubectl
        if c[:1] == ["delete"] and _in_namespace(c) and "--ignore-not-found=true" in c
    ]
    monitors = {
        "llm-d-pd-epp-metrics",
        "llm-d-pd-prefill-metrics",
        "llm-d-pd-decode-metrics",
    }
    return any(
        c[1] == "servicemonitors" and monitors <= set(c) for c in deletes
    ) and any(c[1:3] == ["configmap", "inference-gateway-dashboard"] for c in deletes)


def _deleted_own_pvcs(kubectl: list[list[str]]) -> bool:
    selector = (
        "app.kubernetes.io/instance in (prometheus-kube-prometheus-prometheus,"
        "prometheus-kube-prometheus-alertmanager)"
    )
    return any(
        c[:2] == ["delete", "pvc"]
        and _in_namespace(c)
        and "-l" in c
        and c[c.index("-l") + 1] == selector
        for c in kubectl
    )


def _helm_scoped_to_namespace(helm: list[list[str]]) -> bool:
    return all(
        "-n" in c and c[c.index("-n") + 1] == NAMESPACE
        for c in helm
        if c[:1] in (["list"], ["status"], ["install"], ["upgrade"], ["uninstall"])
    )


@pytest.mark.parametrize(
    ("releases", "installs", "upgrades"),
    [
        pytest.param(
            [LLMD],
            True,
            False,
            id="installs_when_only_another_release_shares_namespace",
        ),
        pytest.param([PROMETHEUS], False, True, id="upgrades_when_own_release_exists"),
        pytest.param([], True, False, id="installs_when_namespace_has_no_release"),
    ],
)
def test_install_chooses_install_or_upgrade_by_own_release(
    tmp_path, releases, installs, upgrades
):
    result, calls, state = _run(tmp_path, releases, [])
    msg = f"\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert result.returncode == 0, msg
    assert _ran(calls["helm"], "install", "prometheus") is installs, msg
    assert _ran(calls["helm"], "upgrade", "prometheus") is upgrades, msg
    assert state == {n for n, _ in releases} | {"prometheus"}, msg
    assert _helm_scoped_to_namespace(calls["helm"]), msg


@pytest.mark.parametrize(
    ("releases", "uninstalls", "final", "ns_deleted"),
    [
        pytest.param(
            [LLMD],
            False,
            {"llmd"},
            False,
            id="leaves_other_release_and_namespace_alone",
        ),
        pytest.param(
            [PROMETHEUS, LLMD],
            True,
            {"llmd"},
            False,
            id="removes_own_release_and_keeps_shared_namespace",
        ),
        pytest.param(
            [PROMETHEUS],
            True,
            set(),
            True,
            id="removes_namespace_when_own_release_was_the_only_one",
        ),
        pytest.param(
            [], False, set(), True, id="removes_namespace_when_no_release_exists"
        ),
        pytest.param(
            [PROMETHEUS, ("llmd", "failed")],
            True,
            {"llmd"},
            False,
            id="keeps_namespace_when_other_release_failed",
        ),
        pytest.param(
            [PROMETHEUS, ("llmd", "pending-upgrade")],
            True,
            {"llmd"},
            False,
            id="keeps_namespace_when_other_release_pending",
        ),
        pytest.param(
            [PROMETHEUS, ("llmd", "uninstalling")],
            True,
            {"llmd"},
            False,
            id="keeps_namespace_while_other_release_uninstalling",
        ),
    ],
)
def test_uninstall_only_touches_own_release(
    tmp_path, releases, uninstalls, final, ns_deleted
):
    result, calls, state = _run(tmp_path, releases, ["--uninstall"])
    msg = f"\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert result.returncode == 0, msg
    assert _ran(calls["helm"], "uninstall", "prometheus") is uninstalls, msg
    assert state == final, msg
    assert _deleted_namespace(calls["kubectl"]) is ns_deleted, msg
    assert _deleted_own_objects(calls["kubectl"]), msg
    assert _deleted_own_pvcs(calls["kubectl"]), msg
    assert _helm_scoped_to_namespace(calls["helm"]), msg
    assert not _deleted_all(calls["kubectl"]), msg


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([], id="install"),
        pytest.param(["--uninstall"], id="uninstall"),
    ],
)
def test_stops_without_changes_when_helm_cannot_read_releases(tmp_path, args):
    result, calls, state = _run(tmp_path, [PROMETHEUS, LLMD], args, status_error=True)
    msg = f"\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert result.returncode != 0, msg
    assert "cluster unreachable" in result.stdout + result.stderr, msg
    assert state == {"prometheus", "llmd"}, msg
    changes = (["install"], ["upgrade"], ["uninstall"])
    assert not [c for c in calls["helm"] if c[:1] in changes], msg
    assert not [c for c in calls["kubectl"] if c[:1] == ["delete"]], msg
