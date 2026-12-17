# Evidence for the KV offload row panels

`dashboard/llm-d-single-model-overview.json` is the dashboard at PR head 7e5445fd. The logs below were made from it. "The previous revision" is 83ed210a.

## `run/`: vLLM v0.34.0 on a Tesla T4

- `serve-cmd.txt`, `kv-transfer-config.json` and `runner.sh` are the server command, the `TieringOffloadingSpec` config (2 GiB CPU, fs secondary tier) and the load script. `runner.sh` was changed after the run so that it makes a new directory with `mktemp` and deletes nothing. The recorded run used `/kaggle/working/kvt` and `/kaggle/working/kvfs`.
- `nvidia-smi.txt` is the GPU inventory taken at the start of the run. The server used GPU 0 only.
- `scrapes/` has the 90 raw `/metrics` scrapes, one every 5s. The file name is `<pod>-<unix seconds>.prom`.
- `timing.txt` has the benchmark timestamps.

## `replay/`: the queries on those scrapes

`evalrow.sh <scrapes> <dashboard.json> <workdir> <port>` backfills the scrapes into Prometheus 3.16 with `namespace="kv-offload-demo"` and `pod="vllm-0"` added. `<workdir>` must not exist; the script stops if it does. It then runs every query in the row from one minute after the first scrape to the last scrape, at a 15s step with a 1m rate window, and prints the last value and the maximum.

- `promql.log`: 18 of 21 queries return data.
- `uncapped-139.log`: the hit rate query with `clamp_max` and the `unless` gate removed.
- `numbers.py` / `numbers.log`: the counter totals and first samples, read straight from the scrapes.
- `hitrate-first-sample.sh <evalrow workdir> <old.json> <new.json> <port>` runs the hit rate query at each recorded scrape from two scrapes before the fs hits series appears to one minute after. For the current revision it checks: no value with one queries sample, 0 with lookups and no hits, no value with one hits sample, and 0.948 at the second hits sample. `hitrate-first-sample.log` compares the previous revision with this one. The run has one engine, so the old and new values are the same here. The two-engine case is in the fixture.

## `fixture/`: promtool test of panels 137-140

`panel-fixture.py <dashboard.json> > test.yml && promtool test rules test.yml` reads each panel's query from the dashboard JSON and replaces `$cluster`, `$namespace` and `$pod` with `.*` and `$__rate_interval` with `1m`. It then checks the result on synthetic counters at 15s spacing. The hit rate cases include two engines with unequal traffic (0.7), a counter reset (0.2), one engine whose hits series is new while the other's is flat (no value), the same pod in two clusters with a new hits series in one only (that cluster shows no value, the other 0.5), and recovery once the hits series has three samples.

- `promtool-pass.log` is the run on this revision.
- `promtool-before-fix.log` is the run on the previous revision. There, the two-engine case reads 0 and the same pod in two clusters merges into one series.

## `legend/`: series names in Grafana

`legend-check.sh <dashboard.json> <port>` loads synthetic counters for pod `vllm-0` in clusters `east` and `west` and with no `cluster` label, and runs each target of panels 137-140 through Grafana 12.3's query API with its legend format. It needs Docker. `legend-check.log` (this revision) shows three distinct names per target. With no `cluster` label the name has an empty slot, not the word `cluster`. `legend-check-before-fix.log` (f11b77a0, before cluster and namespace were added to the legends) shows three identical names.

## `check_overview_row.py`

A structural check that the row is present, each new metric appears in it, and every occurrence of a new metric carries the row filters. It does not evaluate any query.
