#!/usr/bin/env python3
"""numbers.py <scrape_dir>: derive the PR body's raw-counter numbers from the vllm-0-<unix>.prom scrapes."""
import os, re, sys
d = sys.argv[1]
files = sorted(f for f in os.listdir(d) if re.fullmatch(r"vllm-0-\d+\.prom", f))
def val(text, name, tier=None):
    for line in text.splitlines():
        if line.startswith(name + "{") and (tier is None or f'tier="{tier}"' in line):
            return float(line.rsplit(" ", 1)[1])
    return None
first = {}; worst = 0.0
for f in files:
    t = open(os.path.join(d, f)).read(); ts = int(f[7:-5])
    for key, name, tier in [("alloc_fail", "vllm:kv_offload_allocation_failure_total", None),
                            ("fs_hits", "vllm:kv_offload_tiering_chunk_hits_total", "1:fs")]:
        v = val(t, name, tier)
        if v is not None and key not in first: first[key] = (ts, v)
    h, q = val(t, "vllm:kv_offload_tiering_chunk_hits_total", "1:fs"), val(t, "vllm:kv_offload_tiering_chunk_queries_total", "1:fs")
    if h is not None: worst = max(worst, h / q)
last = open(os.path.join(d, files[-1])).read()
print(f"scrapes: {len(files)} ({files[0]} .. {files[-1]})")
r, w = val(last, "vllm:kv_offload_tiering_read_bytes_total", "1:fs"), val(last, "vllm:kv_offload_tiering_write_bytes_total", "1:fs")
print(f"fs read_bytes_total at last scrape: {r:.0f} B = {r/1e9:.1f} GB")
print(f"fs write_bytes_total at last scrape: {w:.0f} B = {w/1e9:.1f} GB")
for k, (ts, v) in first.items(): print(f"first {k} sample: t={ts} value={v:g}")
print(f"max raw fs hits/queries over all scrapes: {worst:.4f} (<= 1 means hits never exceed queries)")
