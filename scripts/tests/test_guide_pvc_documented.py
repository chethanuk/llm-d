"""Every PVC a wide-ep model server mounts must be created by the guide.

The AMD overlay mounts ``model-pvc`` for HF_HOME. A user who runs the guide's
prerequisites and deploy steps must end up with that claim, or the model server
pods stay Pending because model-pvc does not exist. The test runs the script the
guide emits (README.md's bash blocks render from the same guide.yaml) against a
stub kubectl whose ``get`` reports the claim as absent, present or failing, and
which records each non-dry-run ``apply``/``create`` call: its arguments and every
manifest passed with ``-f``, whether a repo file or a heredoc on stdin.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import guide  # noqa: E402

GUIDE_DIR = REPO_ROOT / "guides/wide-ep"
NAMESPACE = "pvc-test-ns"

# `get` of an absent claim exits 0 only with --ignore-not-found, as kubectl does;
# STUB_PVC=exists|error overrides it. Each non-dry-run apply|create call claims the next free
# $CAPTURE/NNNN dir with an atomic mkdir, then writes its argv (NUL-separated) to
# args and its -f manifests to yaml. Dry runs only feed pipelines, so skip them.
KUBECTL_STUB = """#!/usr/bin/env bash
case "$1" in
  get)
    [[ " $* " == *" pvc model-pvc "* && " $* " == *" -n pvc-test-ns "* ]] || exit 0
    case "${STUB_PVC:-}" in
      exists) echo persistentvolumeclaim/model-pvc ;;
      error) echo "error: the server is currently unable to handle the request" >&2; exit 1 ;;
      *) [[ " $* " == *" --ignore-not-found "* ]] || { echo "Error from server (NotFound)" >&2; exit 1; } ;;
    esac
    exit 0 ;;
  apply|create) ;;
  *) exit 0 ;;
esac
for a in "$@"; do case "$a" in --dry-run*) exit 0 ;; esac; done
n=0
until mkdir "$CAPTURE/$(printf '%04d' "$n")" 2>/dev/null; do n=$((n + 1)); done
d="$CAPTURE/$(printf '%04d' "$n")"
printf '%s\\0' "$@" > "$d/args"
while [ $# -gt 0 ]; do
  if [ "$1" = -f ]; then
    if [ "$2" = - ]; then cat; elif [ -f "$2" ]; then cat "$2"; fi
    echo "---"
  fi
  shift
done > "$d/yaml"
"""


def _render(overlay: Path) -> list[dict]:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required to render the kustomize overlays")
    result = subprocess.run(
        [kubectl, "kustomize", str(overlay)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _claims(node) -> set[str]:
    """claimName values anywhere in the rendered objects."""
    if isinstance(node, list):
        return set().union(*map(_claims, node)) if node else set()
    if not isinstance(node, dict):
        return set()
    found = set().union(*map(_claims, node.values())) if node else set()
    claim = node.get("persistentVolumeClaim")
    if isinstance(claim, dict) and "claimName" in claim:
        found.add(claim["claimName"])
    return found


def _pvcs(docs) -> set[str]:
    return {
        d["metadata"]["name"]
        for d in docs
        if isinstance(d, dict) and d.get("kind") == "PersistentVolumeClaim"
    }


def _flag(args: list[str], *names: str) -> str | None:
    for i, a in enumerate(args):
        if a in names and i + 1 < len(args):
            return args[i + 1]
        for n in names:
            if n.startswith("--") and a.startswith(n + "="):
                return a.split("=", 1)[1]
    return None


def _run_guide(tmp_path: Path, variables: dict[str, str], contexts: set[str], stub_pvc: str):
    """Run the emitted env+prerequisites+deploy script; return it and the recorded calls in order."""
    script = guide.Guide.load(GUIDE_DIR).emit(
        ["env", "prerequisites", "deploy"],
        variables={**variables, "NAMESPACE": NAMESPACE, "REPO_ROOT": str(REPO_ROOT)},
        contexts=contexts,
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "kubectl").write_text(KUBECTL_STUB)
    (bin_dir / "kubectl").chmod(0o755)
    for tool in ("git", "helm"):  # clone and router install are out of scope
        (bin_dir / tool).write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / tool).chmod(0o755)
    (tmp_path / "llm-d").mkdir()  # the clone step cds into it
    capture = tmp_path / "calls"
    capture.mkdir()
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "CAPTURE": str(capture),
            "HF_TOKEN": tmp_path.name,
            "STUB_PVC": stub_pvc,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    calls = []
    for call_dir in sorted(capture.iterdir()):
        args = (call_dir / "args").read_text().split("\0")[:-1]
        calls.append(
            {
                "args": args,
                "namespace": _flag(args, "-n", "--namespace"),
                "dry_run": any(a.startswith("--dry-run") for a in args),
                "docs": [d for d in yaml.safe_load_all((call_dir / "yaml").read_text()) if d],
            }
        )
    return result, calls


# (accelerator, infra provider, contexts, STUB_PVC, script succeeds, PVCs created)
CASES = [
    ("amd", "base", set(), "", True, ["model-pvc"]),
    ("amd", "amd-ci", set(), "", True, ["model-pvc"]),
    ("amd", "amd-ci", {"ci"}, "", True, []),  # the nightly namespace is pre-provisioned
    ("gpu", "base", set(), "", True, []),
    ("amd", "base", set(), "exists", True, []),  # rerun: keep the existing claim
    ("amd", "base", set(), "error", False, []),  # get fails: stop, do not create
]
if (GUIDE_DIR / "modelserver/xpu/vllm/base").is_dir():
    CASES.append(("xpu", "base", set(), "", True, []))


@pytest.mark.parametrize(
    ("accelerator", "infra_provider", "contexts", "stub_pvc", "succeeds", "expected"),
    CASES,
    ids=[f"{a}-{p}-{'ci' if c else 'user'}{'-' + s if s else ''}" for a, p, c, s, _, _ in CASES],
)
def test_guide_creates_every_pvc_the_model_server_mounts(
    tmp_path, accelerator, infra_provider, contexts, stub_pvc, succeeds, expected
):
    result, calls = _run_guide(
        tmp_path,
        {"ACCELERATOR_TYPE": accelerator, "INFRA_PROVIDER": infra_provider, "MODEL_SERVER": "vllm"},
        contexts,
        stub_pvc,
    )
    assert (result.returncode == 0) == succeeds, (
        f"script exited {result.returncode}, expected {'success' if succeeds else 'failure'}\n{result.stderr}"
    )

    created = [
        (i, call, doc)
        for i, call in enumerate(calls)
        for doc in call["docs"]
        if doc.get("kind") == "PersistentVolumeClaim"
    ]
    names = [doc["metadata"]["name"] for _, _, doc in created]
    assert sorted(names) == expected, (
        f"guide ({accelerator}/{infra_provider}, contexts={sorted(contexts)}, "
        f"STUB_PVC={stub_pvc!r}) creates PVC(s) {names}, expected {expected}"
    )
    overlay = GUIDE_DIR / "modelserver" / accelerator / "vllm" / infra_provider
    modelserver = [
        (i, call)
        for i, call in enumerate(calls)
        if "/modelserver/" in (_flag(call["args"], "-k", "--kustomize") or "")
    ]
    if not succeeds:
        assert not modelserver, f"model server applied after a failed step: {modelserver}"
        return

    assert len(modelserver) == 1, f"expected one model server apply -k, got {modelserver}"
    ms_index, ms_call = modelserver[0]
    ms_path = Path(_flag(ms_call["args"], "-k", "--kustomize")).resolve()
    assert ms_call["args"][0] == "apply", ms_call["args"]
    assert ms_path == overlay.resolve(), f"model server applied from {ms_path}, expected {overlay}"
    assert ms_call["namespace"] == NAMESPACE, f"model server applied in {ms_call['namespace']!r}"
    assert not ms_call["dry_run"], "model server apply is a dry run"

    for i, call, doc in created:
        name = doc["metadata"]["name"]
        assert call["namespace"] == NAMESPACE, f"{name} created in {call['namespace']!r}, not {NAMESPACE!r}"
        assert doc["metadata"].get("namespace") in (None, NAMESPACE), (
            f"{name} manifest namespace {doc['metadata']['namespace']!r} disagrees with -n {NAMESPACE}"
        )
        assert doc.get("apiVersion") == "v1", f"{name} apiVersion is {doc.get('apiVersion')!r}"
        modes = doc["spec"]["accessModes"]
        assert isinstance(modes, list) and "ReadWriteMany" in modes, f"{name} accessModes {modes!r}"
        storage = doc["spec"]["resources"]["requests"]["storage"]
        assert storage == "1Ti", f"{name} requests {storage!r}, expected 1Ti"
        assert i < ms_index, f"{name} is created after the model server overlay is applied"

    if not contexts and not stub_pvc:  # last: _render skips when kubectl is missing
        docs = _render(ms_path)
        needed = _claims(docs) - _pvcs(docs)
        assert set(names) == needed, (
            f"{overlay.relative_to(REPO_ROOT)} needs PVC(s) {sorted(needed)}, "
            f"but the guide creates {sorted(names)}"
        )


@pytest.mark.parametrize(
    ("lookup", "create_exit", "expected_exit", "expected_creates"),
    [
        pytest.param("", 0, 0, 1, id="missing-claim-creates"),
        pytest.param("exists", 0, 0, 0, id="existing-claim-keeps"),
        pytest.param("error", 0, 1, 0, id="failed-lookup-does-not-create"),
        pytest.param("", 2, 2, 1, id="failed-create-returns-error"),
    ],
)
def test_readme_model_cache_step_without_errexit(
    tmp_path, lookup, create_exit, expected_exit, expected_creates
):
    readme = (GUIDE_DIR / "README.md").read_text()
    marker = "<!-- guide:prerequisites.model-cache start -->"
    block = readme.split(marker, 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(KUBECTL_STUB + f"\nexit {create_exit}\n")
    kubectl.chmod(0o755)
    capture = tmp_path / "calls"
    capture.mkdir()

    result = subprocess.run(
        ["bash", "+e", "-c", block],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "CAPTURE": str(capture),
            "NAMESPACE": NAMESPACE,
            "STUB_PVC": lookup,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert len(list(capture.iterdir())) == expected_creates
    assert result.returncode == expected_exit, result.stderr
