#!/usr/bin/env bash
# evalrow.sh <scrape_dir> <dashboard.json> <workdir> <port>: backfill scrapes into a local Prometheus and
# evaluate every expr (fix-v8: also prints the max over the range) in the overview's KV Offload row at the end of the run.
set -euo pipefail
S=$(realpath "$1"); DASH=$(realpath "$2"); W=$3; PORT=$4; NS=kv-offload-demo
mkdir -- "$W"; mkdir -- "$W/data"  # <workdir> must not exist yet; nothing is deleted
python3 -I - "$S" "$NS" > "$W/backfill.om" <<'PY'
import os, re, sys
d, ns = sys.argv[1], sys.argv[2]
rows = []
for f in sorted(os.listdir(d)):
    m = re.fullmatch(r"(.+)-(\d+)\.prom", f)
    if not m:
        continue
    pod, ts = m.group(1), int(m.group(2))
    for line in open(os.path.join(d, f)):
        if line.startswith("#") or not line.strip():
            continue
        nl, value = line.rsplit(" ", 1)
        if nl.split("{")[0].endswith("_created"):
            continue
        extra = f'namespace="{ns}",pod="{pod}"'
        name, labels = (nl.split("{", 1) if "{" in nl else (nl, "}"))
        labels = extra + ("," + labels if labels != "}" else "}")
        rows.append((name, labels, ts, value.strip()))
rows.sort()
for name, labels, ts, value in rows:
    print(f"{name}{{{labels} {value} {ts}")
print("# EOF")
PY
promtool tsdb create-blocks-from openmetrics "$W/backfill.om" "$W/data" > "$W/promtool.log" 2>&1
printf 'global: {scrape_interval: 1h}\nscrape_configs: []\n' > "$W/prometheus.yml"
prometheus --config.file="$W/prometheus.yml" --storage.tsdb.path="$W/data" --storage.tsdb.retention.time=100y \
  --web.listen-address=127.0.0.1:$PORT > "$W/prom.log" 2>&1 &
PID=$!; trap 'kill $PID 2>/dev/null; wait $PID 2>/dev/null' EXIT
P=http://127.0.0.1:$PORT
timeout 60 bash -c "until curl -sf $P/-/ready >/dev/null; do sleep 1; done"
read -r TMIN TMAX < <(ls "$S" | sed -nE 's/.*-([0-9]+)\.prom/\1/p' | sort -n | sed -n '1p;$p' | paste -sd' ')
jq -r '.panels[] | select(.type=="row" and (.title|test("KV Offload";"i"))) | .panels[] | .id as $i | .title as $t | .targets[]
  | [$i, $t, .refId, (.expr|gsub("\\$cluster";".*")|gsub("\\$namespace";"kv-offload-demo")|gsub("\\$pod";".*")|gsub("\\$__rate_interval";"1m"))] | @tsv' "$DASH" > "$W/exprs.tsv"
N=0; OK=0
while IFS=$'\t' read -r id t ref e; do N=$((N+1))
  r=$(curl -s --get "$P/api/v1/query_range" --data-urlencode "query=$e" --data-urlencode start=$((TMIN+60)) --data-urlencode end=$TMAX --data-urlencode step=15)
  st=$(jq -r .status <<<"$r"); last=$(jq -r '[.data.result[]? | "\(.metric|del(.__name__)|to_entries|map(.value)|join("/"))=last \(.values[-1][1]) max \([.values[][1]|tonumber]|max) points \(.values|length)"] | join(",")' <<<"$r")
  [ -n "$last" ] && { OK=$((OK+1)); s=ok; } || s=EMPTY
  echo "$s | $st | $id/$ref | $t | $last"
done < "$W/exprs.tsv"
echo "queries: $OK/$N non-empty"
