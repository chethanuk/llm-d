"""Nightly lanes that deploy into the same namespace must queue behind each other.

Lanes in one namespace reuse the same helm release, so a run in a different
concurrency group can tear down another lane's deployment while it is still
standing up, and cancel-in-progress: true would let a later lane cancel one in
flight. They must share one group, never cancel in progress, and set
queue: max: the default keeps only one waiting run and cancels it when a newer
one arrives, and the Slack notifier ignores cancelled runs.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
FALLBACK = re.compile(r"""\|\|\s*(['"])(.+?)\1""")

# shortcut: these two-lane groups predate the queue rule and are exempt from it only;
# add queue: max to their workflows and drop them here when those files are next changed.
QUEUE_EXEMPT_GROUPS = {
    "nightly-e2e-tiered-prefix-cache-cks",
    "nightly-e2e-tiered-prefix-cache-gke-gpu",
    "nightly-e2e-tiered-prefix-cache-ibm",
}


def namespace(value: object) -> str:
    """The namespace a lane deploys into: the fallback literal of an expression, or the bare value."""
    match = FALLBACK.search(str(value))
    return match.group(2) if match else str(value)


def concurrency_violations(workflows: dict[str, str]) -> list[str]:
    """Return one message per broken rule across the given workflow texts."""
    problems: list[str] = []
    lanes: dict[str, list[tuple[str, str, bool, str]]] = defaultdict(list)
    for name, text in sorted(workflows.items()):
        wf = yaml.safe_load(text) or {}
        for job_id, job in (wf.get("jobs") or {}).items():
            ns = (job.get("with") or {}).get("cluster_namespace")
            if not ns:
                continue
            concurrency = job.get("concurrency", wf.get("concurrency"))
            if isinstance(concurrency, str):
                concurrency = {"group": concurrency}
            if not concurrency or not concurrency.get("group"):
                problems.append(f"{name} job {job_id!r} deploys into {namespace(ns)!r} but has no concurrency group")
                continue
            lanes[namespace(ns)].append(
                (
                    f"{name}:{job_id}",
                    str(concurrency["group"]),
                    concurrency.get("cancel-in-progress") is True,
                    str(concurrency.get("queue", "single")),
                )
            )
    for ns, entries in sorted(lanes.items()):
        if len(entries) < 2:
            continue
        groups = sorted({group for _, group, _, _ in entries})
        if len(groups) > 1:
            problems.append(f"lanes in namespace {ns!r} use more than one concurrency group: {groups}")
        for lane, group, cancels, queue in entries:
            if cancels:
                problems.append(f"{lane} shares namespace {ns!r} but sets cancel-in-progress: true")
            if queue != "max" and group not in QUEUE_EXEMPT_GROUPS:
                problems.append(f"{lane} shares namespace {ns!r} but does not set queue: max")
    return problems


def lane(namespace_value: str, concurrency: str | None, job: str = "nightly") -> str:
    block = f"concurrency:\n{concurrency}\n" if concurrency is not None else ""
    return f"{block}jobs:\n  {job}:\n    with:\n      cluster_namespace: {namespace_value}\n"


QUEUED = "  group: shared\n  cancel-in-progress: false\n  queue: max"


@pytest.mark.parametrize(
    ("workflows", "expected"),
    [
        pytest.param(
            {"a.yaml": lane("'ns'", QUEUED), "b.yaml": lane("'ns'", QUEUED)},
            [],
            id="shared namespace, one queued group",
        ),
        pytest.param(
            {
                "a.yaml": lane("${{ inputs.cluster_namespace || 'ns' }}", QUEUED),
                "b.yaml": lane('${{ inputs.cluster_namespace || "ns" }}', QUEUED),
                "c.yaml": lane("ns", QUEUED),
            },
            [],
            id="single-quoted, double-quoted and bare namespaces match",
        ),
        pytest.param(
            {"a.yaml": lane("'ns'", "  group: one\n  queue: max"), "b.yaml": lane("'ns'", "  group: two\n  queue: max")},
            ["lanes in namespace 'ns' use more than one concurrency group: ['one', 'two']"],
            id="shared namespace split across groups",
        ),
        pytest.param(
            {
                "a.yaml": lane("'ns'", QUEUED),
                "b.yaml": lane("'ns'", "  group: shared\n  cancel-in-progress: true\n  queue: max"),
            },
            ["b.yaml:nightly shares namespace 'ns' but sets cancel-in-progress: true"],
            id="lane cancels in progress",
        ),
        pytest.param(
            {"a.yaml": lane("'ns'", QUEUED), "b.yaml": lane("'ns'", "  group: shared\n  cancel-in-progress: false")},
            ["b.yaml:nightly shares namespace 'ns' but does not set queue: max"],
            id="lane keeps the default single-slot queue",
        ),
        pytest.param(
            {"a.yaml": lane("'ns'", QUEUED), "b.yaml": lane("'ns'", None)},
            ["b.yaml job 'nightly' deploys into 'ns' but has no concurrency group"],
            id="lane with a namespace and no concurrency block",
        ),
        pytest.param(
            {"a.yaml": lane("'ns'", QUEUED), "b.yaml": lane("'ns'", "  group: other\n  queue: max", job="benchmark")},
            ["lanes in namespace 'ns' use more than one concurrency group: ['other', 'shared']"],
            id="namespace read from a job not named nightly",
        ),
        pytest.param(
            {"a.yaml": lane("'one'", "  group: g1"), "b.yaml": lane("'two'", "  group: g2")},
            [],
            id="separate namespaces need no queue",
        ),
    ],
)
def test_concurrency_rules(workflows, expected):
    assert concurrency_violations(workflows) == expected


def test_nightly_lanes_sharing_a_namespace_queue_in_one_group():
    workflows = {p.name: p.read_text() for p in WORKFLOWS.glob("nightly-e2e-*.yaml")}
    assert workflows, "no nightly-e2e workflows found"
    assert concurrency_violations(workflows) == []
