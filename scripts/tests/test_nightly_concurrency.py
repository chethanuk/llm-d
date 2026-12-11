"""Nightly lanes that deploy into the same namespace must queue behind each other.

Lanes in one namespace reuse the same helm release, so a run in a different
concurrency group can tear down or overwrite another lane's deployment while it
is still standing up, and cancel-in-progress: true would let a later lane cancel
one in flight. Sharing a group with cancel-in-progress: false queues them instead.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
DEFAULT = re.compile(r"\|\|\s*'([^']+)'")


def test_lanes_sharing_a_namespace_queue_in_one_concurrency_group():
    lanes: dict[str, list[tuple[str, str, bool]]] = defaultdict(list)
    for path in sorted(WORKFLOWS.glob("nightly-e2e-*.yaml")):
        wf = yaml.safe_load(path.read_text())
        ns = wf.get("jobs", {}).get("nightly", {}).get("with", {}).get("cluster_namespace")
        if not ns:
            continue
        match = DEFAULT.search(ns)
        concurrency = wf["concurrency"]
        lanes[match.group(1) if match else ns].append(
            (path.name, concurrency["group"], concurrency.get("cancel-in-progress", False))
        )
    assert lanes, "no nightly lanes with a cluster_namespace were found"
    shared = {ns: entries for ns, entries in lanes.items() if len(entries) > 1}
    split = {ns: sorted({g for _, g, _ in e}) for ns, e in shared.items() if len({g for _, g, _ in e}) > 1}
    assert not split, f"namespaces used by more than one concurrency group: {split}"
    cancelling = sorted(name for e in shared.values() for name, _, cancel in e if cancel)
    assert not cancelling, f"lanes sharing a namespace must not cancel in progress: {cancelling}"
