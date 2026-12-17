#!/usr/bin/env python3
"""Check the single model overview's KV Offload row for the allocation-failure and tiering panels.

Usage: python3 -I check_overview_row.py <llm-d-single-model-overview.json>
Exit 0 if every check passes, 1 otherwise.
"""
import itertools
import json
import sys

REQUIRED = [
    "vllm:kv_offload_allocation_failure_total",
    "vllm:kv_offload_tiering_read_bytes_total",
    "vllm:kv_offload_tiering_write_bytes_total",
    "vllm:kv_offload_tiering_chunk_hits_total",
    "vllm:kv_offload_tiering_chunk_queries_total",
    "vllm:kv_offload_tiering_promotion_job_failures_total",
    "vllm:kv_offload_tiering_cascade_job_failures_total",
    "vllm:kv_offload_tiering_promotion_allocation_failures_total",
    "vllm:kv_offload_tiering_backpressure_stores_dropped_total",
]
FILTER = '{cluster=~"$cluster", namespace=~"$namespace", pod=~"$pod"}'


def all_panels(panels):
    for p in panels:
        yield p
        yield from all_panels(p.get("panels", []))


def overlaps(a, b):
    return (a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
            and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"])


def main(path):
    d = json.load(open(path, encoding="utf-8"))
    rows = [p for p in d["panels"] if p.get("type") == "row" and "kv offload" in p.get("title", "").lower()]
    row = rows[0]["panels"] if len(rows) == 1 else []
    exprs = [t["expr"] for p in row for t in p.get("targets", [])]
    ids = [p["id"] for p in all_panels(d["panels"]) if "id" in p]
    checks = [
        ("one KV Offload row", len(rows) == 1, f"{len(rows)} rows"),
        ("required series in row", not (m := [r for r in REQUIRED if not any(r in e for e in exprs)]), f"missing {m}"),
        # every occurrence of a new metric, not just one per expr, must carry the row filters
        ("row filter on every new series", not (b := [r for r in REQUIRED for e in exprs if e.count(r) != e.count(r + FILTER[:-1])]), f"unfiltered {b}"),
        ("unique panel ids", len(ids) == len(set(ids)), f"{len(ids)} ids"),
        ("no gridPos overlap in row", not (o := [(a["id"], c["id"]) for a, c in itertools.combinations(row, 2) if overlaps(a["gridPos"], c["gridPos"])]), f"overlaps {o}"),
        ("no other row uses the new series", not (x := [p.get("title") for r in d["panels"] if r not in rows for p in all_panels([r]) for t in p.get("targets", []) if any(q in t.get("expr", "") for q in REQUIRED)]), f"elsewhere {x}"),
    ]
    for name, ok, msg in checks:
        print(f"{'PASS' if ok else 'FAIL'}: {name}: {msg}")
    ok = all(c[1] for c in checks)
    print(f"RESULT: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
