#!/usr/bin/env bash
# legend-check.sh <dashboard.json> <prom-port>: runs every target of panels 137-140 through Grafana 12.3's
# /api/ds/query (with its legendFormat) on synthetic counters for pod vllm-0 in clusters east and west and
# with no cluster label. PASS if, per target, the 3 legend names are distinct and none has a literal "cluster".
set -euo pipefail
DASH=$(realpath "$1"); PORT=$2
W=$(mktemp -d "${TMPDIR:-/tmp}/legend-check.XXXX"); GRAF=legend-check-$$
cleanup() { docker rm -f "$GRAF" >/dev/null 2>&1 || true; [ -n "${PID:-}" ] && { kill "$PID" 2>/dev/null; wait "$PID" 2>/dev/null; }; true; }
trap cleanup EXIT
T0=$(( $(date +%s) / 60 * 60 - 1800 ))
python3 -I - "$T0" > "$W/s.om" <<'PY'
import sys
t0 = int(sys.argv[1]); M = "vllm:kv_offload_"
names = {"allocation_failure_total": None, "tiering_read_bytes_total": 1, "tiering_write_bytes_total": 1,
         "tiering_chunk_queries_total": 2, "tiering_chunk_hits_total": 1, "tiering_promotion_job_failures_total": 1,
         "tiering_cascade_job_failures_total": 1, "tiering_promotion_allocation_failures_total": None,
         "tiering_backpressure_stores_dropped_total": 1}
rows = []
for n, step in names.items():
    for c in ("", "east", "west"):
        lab = (f'cluster="{c}",' if c else "") + 'namespace="ns-a",pod="vllm-0"' + (',tier="1:fs"' if step else "")
        for i in range(121):
            rows.append((M + n, lab, t0 + 15 * i, i * (step or 1)))
rows.sort()
for n, lab, ts, v in rows:
    print(f"{n}{{{lab}}} {v} {ts}")
print("# EOF")
PY
promtool tsdb create-blocks-from openmetrics "$W/s.om" "$W/data" > "$W/promtool.log"
printf 'global: {scrape_interval: 1h}\nscrape_configs: []\n' > "$W/prometheus.yml"
prometheus --config.file="$W/prometheus.yml" --storage.tsdb.path="$W/data" --storage.tsdb.retention.time=100y \
  --web.listen-address=127.0.0.1:"$PORT" > "$W/prom.log" 2>&1 &
PID=$!
mkdir -p "$W/prov/datasources"
printf 'apiVersion: 1\ndatasources: [{name: Prometheus, uid: prom, type: prometheus, access: proxy, url: "http://127.0.0.1:%s", isDefault: true}]\n' "$PORT" > "$W/prov/datasources/ds.yaml"
GP=$((PORT + 1))
docker run -d --name "$GRAF" --network host -e GF_SERVER_HTTP_PORT="$GP" -e GF_SERVER_HTTP_ADDR=127.0.0.1 \
  -e GF_AUTH_ANONYMOUS_ENABLED=true -e GF_AUTH_ANONYMOUS_ORG_ROLE=Admin \
  -v "$W/prov:/etc/grafana/provisioning:ro" grafana/grafana:12.3.0 >/dev/null
G=http://127.0.0.1:$GP
timeout 120 bash -c "until curl -sf $G/api/health >/dev/null; do sleep 2; done"
timeout 60 bash -c "until curl -sf '$G/api/datasources/proxy/uid/prom/api/v1/query?query=up' >/dev/null; do sleep 2; done"
grafana=$(curl -s "$G/api/health" | jq -r .version)
echo "grafana $grafana, prometheus $(prometheus --version | head -1 | awk '{print $3}'), dashboard $(sha256sum "$DASH" | cut -c1-12)"
jq -c '.. | objects | select(.id == 137 or .id == 138 or .id == 139 or .id == 140) | select(.targets) | .id as $i | .targets[]
  | {id: $i, ref: .refId, legend: .legendFormat, expr: (.expr | gsub("\\$cluster"; ".*") | gsub("\\$namespace"; ".*") | gsub("\\$pod"; ".*") | gsub("\\$__rate_interval"; "1m"))}' "$DASH" > "$W/q.jsonl"
fail=0
while IFS= read -r q; do
  body=$(jq -n --argjson q "$q" --arg f "$(( (T0 + 600) * 1000 ))" --arg t "$(( (T0 + 1800) * 1000 ))" \
    '{from: $f, to: $t, queries: [{refId: "A", datasource: {uid: "prom", type: "prometheus"}, expr: $q.expr, legendFormat: $q.legend, range: true, intervalMs: 15000, maxDataPoints: 100}]}')
  names=$(curl -s -H 'Content-Type: application/json' -d "$body" "$G/api/ds/query" | jq -c '[.results.A.frames[]?.schema.fields[1].config.displayNameFromDS] | sort')
  r=ok
  { [ "$(jq length <<<"$names")" = 3 ] && [ "$(jq 'unique | length' <<<"$names")" = 3 ] && ! grep -q cluster <<<"$names"; } || { r=FAIL; fail=1; }
  echo "$r $(jq -r '"\(.id)/\(.ref) legend=\(.legend)"' <<<"$q") names=$names"
done < "$W/q.jsonl"
rm -rf -- "$W"  # our own mktemp dir
[ $fail = 0 ] && echo "RESULT: PASS" || { echo "RESULT: FAIL"; exit 1; }
