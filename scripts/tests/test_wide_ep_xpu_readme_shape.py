"""The wide-ep README must describe the Intel XPU base overlay as it ships.

The overlay is one aggregated LeaderWorkerSet with only a decode role; its pods
each run one TP engine and together form several DP ranks.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "guides" / "wide-ep"
LWS = GUIDE / "modelserver" / "xpu" / "vllm" / "base" / "lws.yaml"
WORDS = {"one": 1, "two": 2, "three": 3, "four": 4}


def xpu_facts() -> dict:
    docs = [d for d in yaml.safe_load_all(LWS.read_text()) if d and d.get("kind") == "LeaderWorkerSet"]
    roles = {d["spec"]["leaderWorkerTemplate"]["workerTemplate"]["metadata"]["labels"]["llm-d.ai/role"] for d in docs}
    # The README verification script selects decode pods only; any other role set breaks it.
    assert roles == {"decode"}, roles
    spec = docs[0]["spec"]
    group = spec["leaderWorkerTemplate"]
    vllm = next(c for c in group["workerTemplate"]["spec"]["containers"] if c["name"] == "vllm")
    env = {e["name"]: e.get("value") for e in vllm["env"]}
    launch = "\n".join(vllm.get("command", []) + vllm.get("args", []))
    assert "--tensor-parallel-size ${TP_SIZE}" in launch
    assert "--data-parallel-size $((LWS_GROUP_SIZE * DP_SIZE_LOCAL))" in launch
    return {
        "lws_count": len(docs),
        "pods": spec.get("replicas", 1) * group["size"],
        "tp": int(env["TP_SIZE"]),
        "dp": group["size"] * int(env["DP_SIZE_LOCAL"]),
    }


def readme_match(pattern: str) -> re.Match:
    match = re.search(pattern, (GUIDE / "README.md").read_text())
    assert match, f"README has no sentence matching {pattern!r}"
    return match


def test_support_row_matches_xpu_overlay() -> None:
    facts = xpu_facts()
    shape = readme_match(r"\| Intel XPU \|.*?(\d+) pods × TP(\d+), DP(\d+)")
    assert tuple(map(int, shape.groups())) == (facts["pods"], facts["tp"], facts["dp"])


def test_overview_counts_xpu_leaderworkersets() -> None:
    count = readme_match(r"the Intel XPU configuration uses (\w+) aggregated `LeaderWorkerSet`").group(1)
    assert WORDS.get(count) == xpu_facts()["lws_count"], count


def test_verification_note_counts_xpu_ranks() -> None:
    facts = xpu_facts()
    note = readme_match(r"On Intel XPU with `INFRA_PROVIDER=base`, [^.]*?(\w+) DP ranks, one TP(\d+) engine per pod, so it reports up to (\w+) ranks")
    ranks = (WORDS.get(note.group(1)), WORDS.get(note.group(3)))
    assert (ranks, int(note.group(2))) == ((facts["dp"], facts["dp"]), facts["tp"]), note.group(0)
