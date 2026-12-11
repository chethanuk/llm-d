"""The precise-prefix-cache-routing router must tokenize for the model its pool serves.

The token-producer sends `modelName` to the tokenizer pool, and the pool answers
404 to a render for any model it does not serve. For every tokenizer overlay,
the router values the guide layers for that accelerator and engine (guide.yaml
`router_values` and `accelerator_values`) must name the overlay's model.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "guides/precise-prefix-cache-routing"
PLUGINS_FILE = "precise-prefix-cache-routing-plugins.yaml"
OVERLAYS = sorted(
    p.parent.relative_to(GUIDE / "modelserver").as_posix()
    for p in GUIDE.glob("modelserver/**/tokenizer/kustomization.yaml")
)


def values_files(accelerator: str, engine: str) -> list[Path]:
    """Router values files in the order the guide passes them to helm."""
    deploy = yaml.safe_load((GUIDE / "guide.yaml").read_text())["deploy"]
    env = {"ACCELERATOR_TYPE": accelerator, "MODEL_SERVER": engine}
    files: list[Path] = []
    for section in ("router_values", "accelerator_values"):
        for step in deploy[section]:
            if all(env[k] in v for k, v in (step.get("when") or {}).items()):
                # Only the guide's own router values; recipes/router/base.values.yaml
                # carries no plugin config for this guide.
                run = step["run"].replace("${GUIDE_NAME}", GUIDE.name)
                for name in re.findall(rf"{GUIDE.name}/router/([\w.-]+\.yaml)", run):
                    files.append(GUIDE / "router" / name)
    return files


def router_model(files: list[Path]) -> str:
    config = None
    for f in files:
        custom = yaml.safe_load(f.read_text())["router"]["epp"].get("pluginsCustomConfig") or {}
        config = custom.get(PLUGINS_FILE, config)
    plugins = yaml.safe_load(config)["plugins"]
    return next(p for p in plugins if p["type"] == "token-producer")["parameters"]["modelName"]


def pool_model(overlay: str) -> str:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is required to render the tokenizer overlays")
    result = subprocess.run(
        [kubectl, "kustomize", str(GUIDE / "modelserver" / overlay)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    for doc in yaml.safe_load_all(result.stdout):
        if doc and doc.get("kind") == "Deployment":
            for c in doc["spec"]["template"]["spec"]["containers"]:
                if c.get("command", [])[:3] == ["vllm", "launch", "render"]:
                    return c["args"][0]
    raise AssertionError(f"{overlay}: no `vllm launch render` container")


def test_every_tokenizer_overlay_is_covered() -> None:
    assert len(OVERLAYS) >= 10, OVERLAYS


@pytest.mark.parametrize("overlay", OVERLAYS)
def test_router_model_name_matches_tokenizer_pool(overlay: str) -> None:
    accelerator, engine = overlay.removesuffix("/tokenizer").rsplit("/", 1)
    files = values_files(accelerator, engine)
    assert router_model(files) == pool_model(overlay), [f.name for f in files]
