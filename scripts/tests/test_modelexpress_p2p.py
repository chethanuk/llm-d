"""Regression tests for executable snippets in the ModelExpress guide."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
README = REPO_ROOT / "guides/modelexpress-p2p/README.md"


def _documented_base_image_component() -> Path:
    """Resolve the component path used by the README's Docker build command."""
    readme = README.read_text()
    match = re.search(
        r"yq -r .*?\\\s*\n\s+\$\{REPO_ROOT\}/(?P<path>guides/recipes/"
        r"modelserver/components/images/gpu-vllm/[^\s]+)",
        readme,
        flags=re.DOTALL,
    )
    assert match, "README must document the shared GPU vLLM image lookup"
    return REPO_ROOT / match.group("path")


def test_modelexpress_base_image_lookup_uses_existing_component():
    component_path = _documented_base_image_component()

    assert component_path.is_file(), (
        "README's base image lookup must reference an existing kustomize component: "
        f"{component_path.relative_to(REPO_ROOT)}"
    )

    component = yaml.safe_load(component_path.read_text())
    image = next(
        (
            image
            for image in component.get("images", [])
            if image.get("name") == "REPLACE_MODEL_SERVER_IMAGE"
        ),
        None,
    )
    assert image and image.get("newName") and image.get("newTag"), (
        "the documented GPU vLLM component must provide a complete "
        "REPLACE_MODEL_SERVER_IMAGE entry"
    )


def modelserver_args(overlay: str) -> list[str]:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required for the kustomize render regression")
    result = subprocess.run(
        [kubectl, "kustomize", str(REPO_ROOT / overlay)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    deployment = next(
        doc
        for doc in yaml.safe_load_all(result.stdout)
        if doc and doc.get("kind") == "Deployment"
    )
    containers = deployment["spec"]["template"]["spec"]["containers"]
    return next(c for c in containers if c["name"] == "modelserver")["args"]


@pytest.mark.parametrize(
    "overlay",
    [
        pytest.param(f"guides/modelexpress-p2p/modelserver/gpu/vllm/{name}", id=name)
        for name in ("base", "coreweave", "gke")
    ],
)
def test_modelexpress_gpt_oss_tool_flags(overlay: str) -> None:
    args = modelserver_args(overlay)

    # The parser names below are only right for gpt-oss.
    assert args[0] == "openai/gpt-oss-120b"
    # vLLM treats "_" and "-" alike in option names.
    names = [a.partition("=")[0].replace("_", "-") for a in args]
    assert "--disable-auto-tool-choice" not in names, args
    assert "--no-enable-auto-tool-choice" not in names, args
    # Match on the option name so a duplicate or later override fails too.
    for flag in (
        "--enable-auto-tool-choice",
        "--tool-call-parser=openai",
        "--reasoning-parser=openai_gptoss",
    ):
        name = flag.partition("=")[0]
        assert [a for a, n in zip(args, names) if n == name] == [flag], args
