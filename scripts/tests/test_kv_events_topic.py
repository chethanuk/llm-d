"""Regression coverage for the KV-events topic published by model servers.

The router subscribes per pod and takes the pod identity from the endpoint it dialed,
so the topic only needs the model: "kv@<model>". Embedding the pod address (POD_IP,
POD_PORT) makes model-server args differ per replica, which breaks checkpoint/restore
flows such as GKE Pod snapshots that require identical args across pods.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
# Matches "topic":"..." and the shell-escaped \"topic\":\"...\" form.
TOPIC_RE = re.compile(r'\\?"topic\\?"\s*:\s*\\?"(kv@[^"\\]*)')


def collect_topics() -> list[tuple[str, str]]:
    topics = []
    for path in sorted((ROOT / "guides").rglob("*.yaml")):
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            for match in TOPIC_RE.finditer(line):
                topics.append((f"{path.relative_to(ROOT)}:{lineno}", match.group(1)))
    return topics


TOPICS = collect_topics()


def test_every_kv_events_config_has_a_parsed_topic():
    configs = Counter(
        {
            str(path.relative_to(ROOT)): path.read_text().count("kv-events-config")
            for path in (ROOT / "guides").rglob("*.yaml")
        }
    )
    parsed = Counter(where.rsplit(":", 1)[0] for where, _ in TOPICS)
    assert +configs, "no --kv-events-config found under guides/"
    assert +configs == parsed, f"configs per file {dict(+configs)} != parsed topics per file {dict(parsed)}"


@pytest.mark.parametrize(("where", "topic"), TOPICS, ids=[where for where, _ in TOPICS])
def test_kv_events_topic_is_model_only(where: str, topic: str):
    model = topic.removeprefix("kv@")
    assert topic.count("@") == 1, f"{where}: {topic} must be kv@<model>"
    assert "$" not in topic and "POD_IP" not in topic, f"{where}: {topic} must not embed the pod address"
    assert model, f"{where}: {topic} has an empty model"


# Routers before v1.1.0 need the pod address in the topic, so every guide that
# publishes kv@<model> must run a router at v1.1.0 or later (or a development build).
# Matches NAME=v1.0.0, NAME:-v1.0.0, NAME-v1.0.0, NAME: "v1.0" and similar, quoted or not.
PIN_RE = re.compile(r"ROUTER_(?:CHART|EPP)_VERSION\s*(?::-|=|:|-)\s*[\"']?v?(\d+)\.(\d+)")
VERSION_RE = re.compile(r"v?(\d+)\.(\d+)")
ENV_DEFAULT_RE = re.compile(r"ROUTER_(CHART|EPP)_VERSION:-[\"']?([\w.]+)")
# Development defaults in guides/env.sh that render a router with model-only topic support.
DEV_DEFAULTS = {"CHART": "v0", "EPP": "main"}


def kv_guide_dirs() -> list[Path]:
    dirs = set()
    for where, _ in TOPICS:
        parts = Path(where.rsplit(":", 1)[0]).parts
        dirs.add(ROOT.joinpath(*parts[: 3 if parts[1] == "models" else 2]))
    # Shared router values that every guide layers in with -f.
    return sorted(dirs | {ROOT / "guides/recipes/router"})


def epp_image_tags(path: Path) -> list[str]:
    # Only the EPP image reads topics; other images in router values have their own versions.
    tags = []
    for doc in yaml.safe_load_all(path.read_text()):
        node = doc
        for key in ("router", "epp", "image", "tag"):
            node = node.get(key) if isinstance(node, dict) else None
        if node is not None:
            tags.append(str(node))
    return tags


def test_env_sh_router_default_reads_model_only_topics():
    defaults = ENV_DEFAULT_RE.findall((ROOT / "guides/env.sh").read_text())
    assert {name for name, _ in defaults} == {"CHART", "EPP"}, f"guides/env.sh router defaults {defaults}"
    for name, value in defaults:
        released = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.\d+)?", value)
        ok = value == DEV_DEFAULTS[name] or (released and tuple(map(int, released.groups())) >= (1, 1))
        assert ok, f"guides/env.sh defaults ROUTER_{name}_VERSION to {value}, which cannot read kv@<model> topics"


@pytest.mark.parametrize("guide", kv_guide_dirs(), ids=lambda p: str(p.relative_to(ROOT)))
def test_kv_events_guide_does_not_pin_router_below_v1_1(guide: Path):
    for path in guide.rglob("*"):
        if path.suffix not in {".md", ".yaml", ".sh"}:
            continue
        text = path.read_text()
        pins = PIN_RE.findall(text)
        if path.suffix == ".yaml" and "router" in path.parent.parts:
            pins += [m.groups() for tag in epp_image_tags(path) if (m := VERSION_RE.match(tag))]
        for major, minor in pins:
            assert (int(major), int(minor)) >= (1, 1), (
                f"{path.relative_to(ROOT)} pins the router to v{major}.{minor}, which cannot read kv@<model> topics"
            )
