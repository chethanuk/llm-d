#!/usr/bin/env bash
# hitrate-first-sample.sh <backfill-workdir-with-data> <old.json> <new.json> <port>
# Instant-evaluates panel 139 (old vs new expr, 1m rate window) at every scrape of the first minute after
# the fs hits series appears. FAIL if any point reads 0 while fs hits already exist in the window.
set -euo pipefail
W=$1; OLD=$2; NEW=$3; PORT=$4; P=http://127.0.0.1:$PORT
prometheus --config.file="$W/prometheus.yml" --storage.tsdb.path="$W/data" --storage.tsdb.retention.time=100y \
  --web.listen-address=127.0.0.1:$PORT > "$W/prom-hr.log" 2>&1 &
PID=$!; trap 'kill $PID 2>/dev/null; wait $PID 2>/dev/null' EXIT
timeout 60 bash -c "until curl -sf $P/-/ready >/dev/null; do sleep 1; done"
T0=$(awk '/chunk_hits_total{/ && /tier="1:fs"/ {print $NF; exit}' "$W/backfill.om")
ex() { jq -r '.. | objects | select(.id==139) | .targets[0].expr' "$1" | sed -e 's/\$cluster/.*/g; s/\$namespace/kv-offload-demo/g; s/\$pod/.*/g; s/\$__rate_interval/1m/g'; }
fail=0
for tag in old new; do f=$OLD; [ $tag = new ] && f=$NEW; e=$(ex "$f")
  for t in $(seq "$T0" 5 $((T0+60))); do
    v=$(curl -s --get "$P/api/v1/query" --data-urlencode "query=$e" --data-urlencode time=$t | jq -r '[.data.result[].value[1]] | join(",")')
    n=$(curl -s --get "$P/api/v1/query" --data-urlencode 'query=count_over_time(vllm:kv_offload_tiering_chunk_hits_total{tier="1:fs"}[1m])' --data-urlencode time=$t | jq -r '.data.result[0].value[1] // 0')
    r=ok; [ "$v" = 0 ] && [ "$n" -ge 1 ] && { r=FALSE-ZERO; [ $tag = new ] && fail=1; }
    echo "$tag t=$t fs_hits_samples_in_1m=$n hitrate=${v:-<none>} $r"
  done
done
# Before the first hits sample the fs tier has lookups but no hits series: the new expr must read 0 there.
e=$(ex "$NEW")
for t in $((T0-5)) $((T0-2)); do
  v=$(curl -s --get "$P/api/v1/query" --data-urlencode "query=$e" --data-urlencode time=$t | jq -c '[.data.result[] | [.metric.tier, .value[1]]]')
  r=ok; [ "$v" = '[["1:fs","0"]]' ] || { r=NOT-ZERO; fail=1; }
  echo "misses-only t=$t new hitrate=$v $r"
done
[ $fail = 0 ] && echo "RESULT: PASS (new expr has no false 0, misses-only tier reads 0)" || { echo "RESULT: FAIL"; exit 1; }
