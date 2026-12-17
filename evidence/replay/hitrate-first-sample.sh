#!/usr/bin/env bash
# hitrate-first-sample.sh <evalrow-workdir> <old.json> <new.json> <port>
# Instant-evaluates panel 139 (1m rate window) at every recorded scrape from the two scrapes before the fs hits
# series appears to one minute after. The old revision is printed for comparison; the new one must show:
# one queries sample and no hits -> no value, misses only (2+ queries samples, no hits sample) -> 0, exactly one hits sample -> no value, from the second hits sample on -> a value,
# and at the second hits sample 0.948: in the scrapes hits go 128 -> 512 and queries 3 -> 540, which rate()
# extrapolates (back to zero) to increases of 512 and 540.
set -euo pipefail
W=$1; OLD=$2; NEW=$3; PORT=$4; P=http://127.0.0.1:$PORT
prometheus --config.file="$W/prometheus.yml" --storage.tsdb.path="$W/data" --storage.tsdb.retention.time=100y \
  --web.listen-address=127.0.0.1:"$PORT" > "$W/prom-hr.log" 2>&1 &
PID=$!; trap 'kill $PID 2>/dev/null; wait $PID 2>/dev/null' EXIT
timeout 60 bash -c "until curl -sf $P/-/ready >/dev/null; do sleep 1; done"
T0=$(awk '/chunk_hits_total{/ && /tier="1:fs"/ {print $NF; exit}' "$W/backfill.om")
mapfile -t ALL < <(awk '$1 != "#" {print $NF}' "$W/backfill.om" | sort -nu)
mapfile -t TS < <(printf '%s\n' "${ALL[@]}" | awk -v t="$T0" '$1 < t' | tail -2; printf '%s\n' "${ALL[@]}" | awk -v t="$T0" '$1 >= t && $1 <= t + 60')
ex() { jq -r '.. | objects | select(.id==139) | .targets[0].expr' "$1" | sed -e 's/\$cluster/.*/g; s/\$namespace/kv-offload-demo/g; s/\$pod/.*/g; s/\$__rate_interval/1m/g'; }
q() { curl -s --get "$P/api/v1/query" --data-urlencode "query=$1" --data-urlencode time="$2"; }
fail=0
for tag in old new; do f=$OLD; [ $tag = new ] && f=$NEW; e=$(ex "$f"); second=
  for t in "${TS[@]}"; do
    v=$(q "$e" "$t" | jq -r '[.data.result[].value[1]] | join(",")')
    n=$(q 'count_over_time(vllm:kv_offload_tiering_chunk_hits_total{tier="1:fs"}[1m])' "$t" | jq -r '.data.result[0].value[1] // 0')
    nq=$(q 'count_over_time(vllm:kv_offload_tiering_chunk_queries_total{tier="1:fs"}[1m])' "$t" | jq -r '.data.result[0].value[1] // 0')
    r=ok
    if [ $tag = new ]; then
      if [ "$n" = 0 ] && [ "$nq" -lt 2 ]; then [ -z "$v" ] || r=FAIL-want-no-value
      elif [ "$n" = 0 ]; then [ "$v" = 0 ] || r=FAIL-want-0
      elif [ "$n" = 1 ]; then [ -z "$v" ] || r=FAIL-want-no-value
      elif [ -z "$v" ]; then r=FAIL-want-value
      elif [ -z "$second" ]; then second=$t; [ "$(printf '%.3f' "$v")" = 0.948 ] || r=FAIL-want-0.948
      fi
      [ $r = ok ] || fail=1
    else r=-; fi
    echo "$tag t=$t fs_queries_samples_in_1m=$nq fs_hits_samples_in_1m=$n hitrate=${v:-<none>} $r"
  done
done
[ $fail = 0 ] && echo "RESULT: PASS" || { echo "RESULT: FAIL"; exit 1; }
