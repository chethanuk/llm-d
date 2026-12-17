# Evidence for the KV offload row panels

## `run/`: vLLM v0.34.0 on a Tesla T4

- `serve-cmd.txt`, `kv-transfer-config.json` and `runner.sh` are the server command, the `TieringOffloadingSpec` config (2 GiB CPU, fs secondary tier) and the load script.
- `scrapes/` has the 90 raw `/metrics` scrapes, one every 5s. The file name is `<pod>-<unix seconds>.prom`.
- `timing.txt` has the benchmark timestamps.

## `replay/`: the queries on those scrapes

`evalrow.sh <scrapes> <dashboard.json> <workdir> <port>` backfills the scrapes into Prometheus 3.16 with `namespace="kv-offload-demo"` and `pod="vllm-0"` added. It then runs every query in the row from one minute after the first scrape to the last scrape, at a 15s step with a 1m rate window, and prints the last value and the maximum.

- `promql.log`: 18 of 21 queries return data.
- `uncapped-139.log`: the hit rate query with `clamp_max` and the `unless` gate removed.
- `numbers.py` / `numbers.log`: the counter totals and first samples, read straight from the scrapes.
- `hitrate-first-sample.sh <evalrow workdir> <old.json> <new.json> <port>` runs the hit rate query at every scrape in the minute after the fs hits series appears, on the previous and the current revision. `hitrate-first-sample.log` is its output.

## `fixture/`: promtool test of panels 137-140

`panel-fixture.py <dashboard.json> > test.yml && promtool test rules test.yml` reads each panel's query from the dashboard JSON and replaces `$cluster`, `$namespace` and `$pod` with `.*` and `$__rate_interval` with `1m`. It then checks the result on synthetic counters at 15s spacing.

- `promtool-pass.log` is the run on this commit.
- `promtool-before-fix.log` is the run on the previous revision. There, the two-engine case `dp-first` reads 0, and two clusters with the same pod name merge into one series.

## `check_overview_row.py`

A structural check that the row is present, each new metric appears in it, and each new selector carries the row filters. It does not evaluate any query.
