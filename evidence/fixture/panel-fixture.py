#!/usr/bin/env python3
"""panel-fixture.py <dashboard.json> > test.yml ; promtool test rules test.yml

Behavioral fixture for the four secondary-tier panels (ids 137-140) of
llm-d-single-model-overview.json. It reads each target's expr from the JSON,
substitutes the dashboard variables ($cluster/$namespace/$pod -> .*,
$__rate_interval -> 1m) and evaluates it with promtool against controlled
counters (15s samples at t=0..135s, eval at t=135s, so the 1m window holds
the samples at 90, 105, 120 and 135s). Each case uses its own pod name.
"""
import json, sys

dash = json.load(open(sys.argv[1]))
def panel(i):
    def walk(o):
        if isinstance(o, dict):
            if o.get("id") == i and "targets" in o:
                yield o
            for v in o.values():
                yield from walk(v)
        elif isinstance(o, list):
            for v in o:
                yield from walk(v)
    (p,) = list(walk(dash))
    return {t["refId"]: t["expr"].replace("$cluster", ".*").replace("$namespace", ".*")
            .replace("$pod", ".*").replace("$__rate_interval", "1m") for t in p["targets"]}

M = "vllm:kv_offload_"
series = []
def s(metric, pod, values, engine="0", tier="1:fs", cluster="c1", ns="ns"):
    lab = f'cluster="{cluster}",namespace="{ns}",pod="{pod}",engine="{engine}"'
    if tier is not None:
        lab += f',tier="{tier}"'
    series.append({"series": f"{M}{metric}{{{lab}}}", "values": values})

H, Q = "tiering_chunk_hits_total", "tiering_chunk_queries_total"
# panel 139 cases (pod name = case)
s(Q, "missonly", "0+10x9")                                   # lookups, no hits series -> 0
s(Q, "oneq", "_x9 100")                                       # one queries sample -> absent
s(Q, "onehit", "0+10x9"); s(H, "onehit", "_x8 50")            # one hits sample -> absent
# mixed singleton: engine 0 has flat hits (a correct lookup history), engine 1's first hits sample is at 135s -> absent
s(Q, "dp-first", "100+1x9", engine="0"); s(H, "dp-first", "20x9", engine="0")
s(Q, "dp-first", "0+100x9", engine="1"); s(H, "dp-first", "_x9 100", engine="1")
s(Q, "ratio", "0+10x9"); s(H, "ratio", "0+5x9")              # 0.5
# weighted: summed rates (1+27)/(10+30) = 0.7; a mean of per-engine ratios would give 0.5
s(Q, "dp-ok", "0+10x9", engine="0"); s(H, "dp-ok", "0+1x9", engine="0")
s(Q, "dp-ok", "0+30x9", engine="1"); s(H, "dp-ok", "0+27x9", engine="1")
s(Q, "flatq", "100x9"); s(H, "flatq", "50x9")                 # zero query rate -> absent
s(Q, "cap", "0+10x9"); s(H, "cap", "0+12x9")                  # raw 1.2 -> 1
s(Q, "cpu", "0+10x9", tier="0:primary"); s(H, "cpu", "0+5x9", tier="0:primary")  # CPU tier excluded
# reset at 105s: in-window Q 60,5,15,25 and H 30,1,3,5 -> 5/25 = 0.2; raw endpoint deltas would give 25/35
s(Q, "reset", "0+10x6 5 15 25"); s(H, "reset", "0+5x6 1 3 5")
# recover: hits first sampled at 105s and moving, so 3 samples at 135s -> a value again (extrapolated 25/40)
s(Q, "recover", "0+10x9"); s(H, "recover", "_x7 100 110 120")
# gate isolation: same pod and tier in two clusters, a singleton engine only in east -> east absent, west 0.5
s(Q, "gate", "0+10x9", cluster="east", engine="0"); s(H, "gate", "0+5x9", cluster="east", engine="0")
s(Q, "gate", "0+10x9", cluster="east", engine="1"); s(H, "gate", "_x9 100", cluster="east", engine="1")
s(Q, "gate", "0+10x9", cluster="west"); s(H, "gate", "0+5x9", cluster="west")
s(Q, "vllm-0", "0+10x9", cluster="east"); s(H, "vllm-0", "0+10x9", cluster="east")  # 1
s(Q, "vllm-0", "0+10x9", cluster="west"); s(H, "vllm-0", "0x9", cluster="west")     # 0
# panels 137, 138, 140: known unequal rates per second (15/s step = 1/s)
s("allocation_failure_total", "fail", "0+75x9", tier=None)                 # 5/s
s("allocation_failure_total", "vllm-0", "0+15x9", tier=None, cluster="east")  # 1/s
s("allocation_failure_total", "vllm-0", "0+30x9", tier=None, cluster="west")  # 2/s
s("tiering_read_bytes_total", "bw", "0+1500x9")              # 100/s
s("tiering_write_bytes_total", "bw", "0+300x9")              # 20/s
s("tiering_promotion_job_failures_total", "fail", "0+15x9")  # 1/s
s("tiering_cascade_job_failures_total", "fail", "0+30x9")    # 2/s
s("tiering_promotion_allocation_failures_total", "fail", "0+45x9", tier=None)  # 3/s
s("tiering_backpressure_stores_dropped_total", "fail", "0+60x9")             # 4/s

def L(pod, cluster="c1", tier="1:fs"):
    l = f'cluster="{cluster}", namespace="ns", pod="{pod}"'
    return "{" + l + (f', tier="{tier}"' if tier else "") + "}"

p137, p138, p139, p140 = panel(137), panel(138), panel(139), panel(140)
tests = [
    (p139["A"], [(L("missonly"), 0), (L("ratio"), 0.5), (L("dp-ok"), 0.7), (L("cap"), 1),
                 (L("reset"), 0.2), (L("recover"), 0.625), (L("gate", "west"), 0.5), (L("vllm-0", "east"), 1), (L("vllm-0", "west"), 0)]),
    (p137["A"], [(L("fail", tier=None), 5), (L("vllm-0", "east", None), 1), (L("vllm-0", "west", None), 2)]),
    (p138["A"], [(L("bw"), 100)]),
    (p138["B"], [(L("bw"), 20)]),
    (p140["A"], [(L("fail"), 1)]),
    (p140["B"], [(L("fail"), 2)]),
    (p140["C"], [(L("fail", tier=None), 3)]),
    (p140["D"], [(L("fail"), 4)]),
]
out = {"rule_files": [], "evaluation_interval": "15s", "tests": [{
    "name": "secondary-tier panels 137-140",
    "interval": "15s", "input_series": series,
    # round(): rate() extrapolation over a 45s span gives 4.999999999999999 for 5; the panel expr is otherwise unchanged
    "promql_expr_test": [{"expr": f"round({e}, 0.001)", "eval_time": "135s",
                          "exp_samples": [{"labels": l, "value": v} for l, v in exp]} for e, exp in tests]}]}
print(json.dumps(out, indent=1))
