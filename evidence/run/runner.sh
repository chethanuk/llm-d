#!/usr/bin/env bash
# Kaggle T4 port of gpu-tiering/20261212T072248Z/runner/remote.sh. Same TieringOffloadingSpec (CPU 2 GiB + fs),
# fs root under the run directory; T4 needs --dtype half; --enforce-eager and a 1500 s readiness wait avoid the Vast failure.
set -u
# Each run gets a new directory and deletes nothing. The recorded run used W=/kaggle/working/kvt and FS=/kaggle/working/kvfs.
W=$(mktemp -d /kaggle/working/kvt.XXXX) || exit 1; cd "$W" || exit 1; echo "run dir: $W"
M=Qwen/Qwen3-0.6B REV=c1899de289a04d12100db370d81485cdf75e47ca PORT=8060 FS=$W/kvfs
mkdir scrapes "$FS"
ts() { echo "$1 $(date -u +%FT%TZ) $(date +%s)" >> timing.txt; }
ts start
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null; done; sleep 3; for p in "${pids[@]}"; do kill -9 "$p" 2>/dev/null; done; }
trap cleanup EXIT
fsc() { awk -v n="$1" 'index($0, n) == 1 && /tier="1:fs"/ { s += $NF } END { printf "%.0f", s }' "$2"; }
python3 -c 'import vllm, torch, sys; print("vllm", vllm.__version__, "torch", torch.__version__, "cuda", torch.version.cuda, "python", sys.version.split()[0])' > version.txt 2>&1
nvidia-smi > nvidia-smi.txt 2>&1
pip freeze > pip-freeze.txt 2>&1
{ df -h "$FS"; free -g; nproc; } > host.txt 2>&1
KV=$(printf '{"kv_connector":"OffloadingConnector","kv_role":"kv_both","kv_connector_extra_config":{"spec_name":"TieringOffloadingSpec","cpu_bytes_to_use":2147483648,"secondary_tiers":[{"type":"fs","root_dir":"%s","n_read_threads":16,"n_write_threads":16}]}}' "$FS")
echo "$KV" > kv-transfer-config.json
ARGS=(--revision "$REV" --port "$PORT" --dtype half --enforce-eager --max-model-len 4096 --block-size 16 --num-gpu-blocks-override 512 --gpu-memory-utilization 0.5 --max-num-seqs 16)
printf 'CUDA_VISIBLE_DEVICES=0 vllm serve %s %s --kv-transfer-config %q\n' "$M" "${ARGS[*]}" "$KV" > serve-cmd.txt
CUDA_VISIBLE_DEVICES=0 timeout 3000 vllm serve "$M" "${ARGS[@]}" --kv-transfer-config "$KV" > vllm.log 2>&1 &
vp=$!; pids+=("$vp")
for _ in $(seq 1 300); do
  curl -sf "localhost:$PORT/health" >/dev/null && break
  kill -0 "$vp" 2>/dev/null || { ts vllm-died; echo FAIL vllm-died > result.txt; exit 0; }
  sleep 5
done
curl -sf "localhost:$PORT/health" >/dev/null || { ts not-ready; echo FAIL not-ready > result.txt; exit 0; }
ts ready
timeout 1500 bash -c "while :; do t=\$(date +%s); curl -sf localhost:$PORT/metrics -o scrapes/.tmp && mv scrapes/.tmp scrapes/vllm-0-\$t.prom; sleep 5; done" &
pids+=($!)
start=$(date +%s); i=0
while :; do
  i=$((i + 1)); ts "bench-$i"
  timeout 300 vllm bench serve --model "$M" --tokenizer "$M" --port "$PORT" --dataset-name prefix_repetition \
    --prefix-repetition-prefix-len 2048 --prefix-repetition-suffix-len 64 --prefix-repetition-num-prefixes 16 \
    --prefix-repetition-output-len 16 --num-prompts 160 --request-rate 4 --seed 0 \
    --save-result --result-filename "bench-$i.json" >> bench.log 2>&1
  curl -sf "localhost:$PORT/metrics" -o last.tmp && mv last.tmp last.prom
  nvidia-smi >> nvidia-smi-run.txt 2>&1
  el=$(( $(date +%s) - start ))
  rb=$(fsc vllm:kv_offload_tiering_read_bytes_total last.prom)
  echo "bench-$i el=$el fs_read=$rb" >> timing.txt
  [ "$el" -ge 420 ] && [ "${rb:-0}" -gt 0 ] && break
  [ "$el" -ge 900 ] && break
done
sleep 10
curl -sf "localhost:$PORT/metrics" -o last.tmp && mv last.tmp last.prom
{ du -sh "$FS"; find "$FS" -type f | wc -l; } > fs-usage.txt 2>&1
ts done
echo DONE > result.txt
