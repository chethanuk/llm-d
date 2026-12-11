# No-Kubernetes Deployment

Step-by-step deployment of the llm-d routing stack — the EPP (Endpoint
Picker), Envoy, and one or more vLLM workers — **without a Kubernetes
cluster**. The EPP gets its endpoint inventory from a YAML file on disk
via the [file-discovery plugin][filediscovery-plugin] instead of watching
an `InferencePool`.

For motivation, architecture, and parity caveats vs. the Kubernetes-based
optimized-baseline, see the
[No-Kubernetes Deployment well-lit path](../../docs/infrastructure/no-kubernetes-deployment.md).

The configs in this directory are plain YAML — there is no Helm chart and
no Kustomize overlay. Drop them on a host, point your services at them,
and run.

> [!NOTE]
> This guide targets **vLLM on NVIDIA GPUs** — the model-server image,
> CLI flags, and `--gpus` invocation are NVIDIA + vLLM specific. The EPP
> and Envoy configs are accelerator-agnostic; for AMD, Intel XPU,
> TPU, or CPU substitute the model-server step with the corresponding
> backend from the
> [optimized-baseline modelserver overlays](../optimized-baseline/modelserver/).

## What's in this directory

| Path                                                       | Purpose                                                            |
| ---------------------------------------------------------- | ------------------------------------------------------------------ |
| [`router/epp/config.yaml`](./router/epp/config.yaml)       | EPP plugin config (optimized-baseline plugin set + file-discovery) |
| [`router/epp/endpoints.yaml`](./router/epp/endpoints.yaml) | The endpoints file the EPP watches                                 |
| [`router/envoy/envoy.yaml`](./router/envoy/envoy.yaml)     | Envoy config: ext_proc to EPP, ORIGINAL_DST to vLLM                |
| [`router/epp/config-precise.yaml`][config-precise]         | EPP plugin config for precise prefix cache routing                 |
| [`router/epp/endpoints-precise.yaml`][endpoints-precise]   | Endpoints file: two replicas, one KV-events port each              |

## Default configuration

Same as the [optimized-baseline guide](../optimized-baseline/README.md):

| Parameter          | Value                                                   |
| ------------------ | ------------------------------------------------------- |
| Model              | [Qwen/Qwen3-32B](https://huggingface.co/Qwen/Qwen3-32B) |
| Tensor parallelism | 2                                                       |
| GPUs per replica   | 2                                                       |

Replica count is whatever you list in `router/epp/endpoints.yaml`. Resource
shapes (cpu/memory/GPU) come from your launcher; the optimized-baseline
references are 16 cpu / 128 GiB / 2 GPUs per replica.

The EPP scheduling profile is the optimized-baseline mix:
`prefix-cache-affinity-filter` followed by `token-load-scorer`, fed by the
`approx-prefix-cache-producer` and `inflight-load-producer` data producers.
The filter's `peakPrefillThroughput` default is tuned for the reference setup
above; on other hardware or models, measure your own value with the
[calibration guide](../recipes/router/calibration/README.md).

## Prerequisites

- A host with the GPUs your model requires (the default config calls for
  two GPUs per vLLM replica).
- Docker (or Podman) for vLLM and Envoy, plus the EPP binary or container
  image.
- A Hugging Face token in `HUGGING_FACE_HUB_TOKEN` so vLLM can pull
  `Qwen/Qwen3-32B` on first start.

The EPP binary is built from [`cmd/epp` of the llm-d-router repo][router-repo]
or pulled from `ghcr.io/llm-d/llm-d-router-endpoint-picker`.

```bash
export REPO_ROOT=$(realpath $(git rev-parse --show-toplevel))
source ${REPO_ROOT}/guides/env.sh
cd "${REPO_ROOT}/guides/no-kubernetes-deployment"
export ENVOY_IMAGE=docker.io/envoyproxy/envoy:distroless-v1.33.2
export VLLM_IMAGE=vllm/vllm-openai:v0.31.0
export MODEL=Qwen/Qwen3-32B
```

## Installation

### 1. Stage the configs

Copy the configs to standard paths so the commands below match the
defaults baked into the YAML files:

```bash
sudo mkdir -p /etc/epp /etc/envoy
sudo cp router/epp/config.yaml      /etc/epp/config.yaml
sudo cp router/epp/endpoints.yaml   /etc/epp/endpoints.yaml
sudo cp router/envoy/envoy.yaml     /etc/envoy/envoy.yaml
```

If you stage them elsewhere, update the `path:` field in
[`router/epp/config.yaml`](./router/epp/config.yaml) (and the `--mount` paths in the
commands below) to match.

### 2. Start the vLLM workers

Run one container per replica. Adjust `--gpus`, the
`--tensor-parallel-size` value, and the host port for each replica.

The image, entrypoint, and argument list mirror the optimized-baseline
modelserver patch
([`guides/optimized-baseline/modelserver/gpu/vllm/base/patch-vllm.yaml`](../optimized-baseline/modelserver/gpu/vllm/base/patch-vllm.yaml));
`--shm-size=20g` reproduces the 20 GiB `/dev/shm` `emptyDir` from the
recipe (required for NCCL when `--tensor-parallel-size > 1`).
`--stop-timeout=60` makes `docker stop` wait for vLLM's `--shutdown-timeout=45`
drain before it sends SIGKILL (Docker's default is 10 seconds): the same
45-second drain plus 15-second teardown buffer that the graceful-shutdown
component budgets, without its preStop sleep, which Docker has no equivalent for.

```bash
docker run -d --name vllm-0 --gpus '"device=0,1"' \
    --shm-size=20g \
    --stop-timeout=60 \
    -p 8000:8000 \
    -e "HUGGING_FACE_HUB_TOKEN=${HUGGING_FACE_HUB_TOKEN}" \
    -v "${HOME}/.cache/huggingface:/root/.cache/huggingface" \
    --entrypoint vllm \
    "${VLLM_IMAGE}" \
    serve "${MODEL}" \
    --disable-access-log-for-endpoints=/health,/metrics,/v1/models \
    --tensor-parallel-size=2 \
    --enable-auto-tool-choice \
    --tool-call-parser=hermes \
    --reasoning-parser=qwen3 \
    --shutdown-timeout=45
```

The optimized-baseline pod also sets resource requests/limits
(8–16 cpu, 96–128 GiB memory, 2 GPUs) and Kubernetes liveness/readiness
probes. Translate those to your runtime as needed (`--cpus`, `--memory`,
`--health-cmd` for Docker; equivalent fields for systemd or nomad).

Wait for `/v1/models` to respond before continuing:

```bash
until curl -sf http://127.0.0.1:8000/v1/models >/dev/null; do sleep 2; done
```

For multiple replicas, repeat with different container names, GPU sets,
and host ports — and add an entry per replica in `endpoints.yaml`.

### 3. Edit the endpoints file

`endpoints.yaml` ships with a single `127.0.0.1:8000` entry. For a
multi-host or multi-replica deployment, edit it now to list each worker:

```yaml
endpoints:
  - name: vllm-0
    address: 10.0.0.10
    port: "8000"
    labels:
      model: Qwen/Qwen3-32B
  - name: vllm-1
    address: 10.0.0.11
    port: "8000"
    labels:
      model: Qwen/Qwen3-32B
```

> [!IMPORTANT]
> `address` must be a literal IPv4 address — the file-discovery plugin
> does not resolve hostnames.

The full schema is documented in [the file-discovery
blog post][blog-endpoints-file].

### 4. Start the EPP

The EPP can run as a container or as a native binary built from source.
Pick one — the flags are identical.

#### Option A — container

```bash
docker run -d --name epp --network host \
    -v /etc/epp:/etc/epp:ro \
    "${ROUTER_EPP_IMAGE}:${ROUTER_EPP_VERSION}" \
    --config-file=/etc/epp/config.yaml \
    --pool-name=file-discovery \
    --pool-namespace=default \
    --grpc-port=9002 \
    --grpc-health-port=9003 \
    --metrics-port=9090 \
    --secure-serving=false \
    --health-checking=true \
    --v=2
```

#### Option B — build from source

```bash
git clone https://github.com/llm-d/llm-d-router.git
cd llm-d-router
make build-epp                # produces bin/epp via the project's builder container

./bin/epp \
    --config-file=/etc/epp/config.yaml \
    --pool-name=file-discovery \
    --pool-namespace=default \
    --grpc-port=9002 \
    --grpc-health-port=9003 \
    --metrics-port=9090 \
    --secure-serving=false \
    --health-checking=true \
    --v=2
```

Wrap in `systemd-run`, `nohup`, or your runtime's process manager for
persistence; the command above runs in the foreground.

`--pool-name` and `--pool-namespace` are not Kubernetes references in
file-discovery mode; they are only used as labels in the EPP's metrics
and log lines.

`--health-checking=true` registers the gRPC health service on the
ext-proc port (`9002`), which is where the
[Envoy config](./router/envoy/envoy.yaml) health-checks the EPP. Without
it, Envoy marks the EPP unhealthy and only reaches it through
[panic routing](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/load_balancing/panic_threshold).
`--grpc-health-port` (`9003`) serves the liveness and readiness checks
for your process manager.

`--network host` (Option A) lets Envoy reach the EPP on `127.0.0.1:9002`
and the EPP scrape vLLM's `/metrics` on the host loopback. Drop it and
use a Docker network if the workers and the EPP are on separate hosts.

### 5. Start Envoy

```bash
docker run -d --name envoy --network host \
    -v /etc/envoy/envoy.yaml:/etc/envoy/envoy.yaml:ro \
    "${ENVOY_IMAGE}" \
    --service-node envoy-proxy \
    --log-level warn \
    --concurrency 8 \
    --drain-strategy immediate \
    --drain-time-s 60 \
    -c /etc/envoy/envoy.yaml
```

The `--concurrency`, `--log-level`, and `--drain-*` flags match the
optimized-baseline guide's Envoy sidecar arguments.

## Verification

```bash
# Envoy admin
curl -s http://127.0.0.1:19000/ready
curl -s http://127.0.0.1:19000/clusters | grep -E '^(ext_proc|original_destination_cluster)'

# Envoy's health check of the EPP: expect "healthy"
curl -s http://127.0.0.1:19000/clusters | grep '^ext_proc.*health_flags'

# EPP
curl -s http://127.0.0.1:9090/metrics | head

# End-to-end completion through Envoy -> EPP -> vLLM
curl -s http://127.0.0.1:8081/v1/completions \
    -H 'Content-Type: application/json' \
    -d '{
        "model": "Qwen/Qwen3-32B",
        "prompt": "How are you today?"
    }'
```

## Troubleshooting

### EPP not detecting endpoint changes

- Verify `watchFile: true` in [`router/epp/config.yaml`](./router/epp/config.yaml).
- Update the file via atomic rename, e.g. `mv endpoints.yaml.tmp endpoints.yaml`.
- Check EPP logs (`docker logs epp`) for `endpoints file changed, reloading`.

### Envoy returns 503

- Verify EPP is healthy: `curl http://127.0.0.1:9090/metrics`.
- Confirm `endpoints.yaml` lists literal IPv4 addresses (hostnames are not resolved).
- Verify the Envoy → EPP cluster: `curl http://127.0.0.1:19000/clusters | grep ext_proc`.
  `health_flags::/failed_active_hc` means the EPP was started without
  `--health-checking=true`.

### vLLM worker unreachable

- Confirm the worker is up: `curl http://<worker-ip>:8000/v1/models`.
- Ensure firewall rules allow Envoy and EPP to reach the worker on its service port.
- Check that the `address` in `endpoints.yaml` matches the worker's actual IP.

## Live reload

`watchFile: true` in [`router/epp/config.yaml`](./router/epp/config.yaml) means edits to
the endpoints file take effect without restarting the EPP. The watcher
reacts cleanly to atomic-rename writes, so update via a temp file:

```bash
# Add or remove workers, then:
sudo mv /etc/epp/endpoints.yaml.tmp /etc/epp/endpoints.yaml
```

The EPP logs `endpoints file changed, reloading` and reconciles the pool.
Plain in-place edits also work for most editors but are less robust — see
the troubleshooting section of the [blog post][blog-troubleshooting].

## Precise prefix cache routing

[`router/epp/config-precise.yaml`](./router/epp/config-precise.yaml) runs the
plugin set of the [precise-prefix-cache-routing guide](../precise-prefix-cache-routing/README.md):
the EPP subscribes to each vLLM worker's KV-cache events over ZMQ and sends a
request to the worker that already holds its prefix blocks. It needs router
v1.1.0 or later: an older EPP ignores `zmqPort` without an error and
subscribes every entry to `address:5556`.

Run two workers as in step 2, `vllm-0` and `vllm-1` (`--gpus '"device=2,3"'`
for `vllm-1`). A container keeps the
arguments it was created with, so remove any running worker first
(`docker rm -f vllm-0 vllm-1 2>/dev/null || true`). Add a trailing `\` to the last line of the
step-2 `docker run` command and append these lines to it:

```bash
    --enable-scale-out \
    --block-size=64 \
    --kv-events-config '{"enable_kv_cache_events":true,"publisher":"zmq","endpoint":"tcp://*:5556","topic":"kv@Qwen/Qwen3-32B"}'
```

`--block-size` must equal `blockSizeTokens` in the config, and
`--enable-scale-out` serves the `/v1/*/render` endpoints the EPP tokenizes
with. It also serves `/v1/*/derender` and `/inference/v1/generate`, which takes
raw token IDs, on the inference port, so publish that port no wider than the
clients need. Step 2's `-p 8000:8000` publishes it on every interface; when
Envoy runs on the same host, `-p 127.0.0.1:8000:8000` is enough. Rendering runs on the workers and takes CPU from inference. The config assumes one engine per container (`--data-parallel-size` 1).
For a model other than `Qwen/Qwen3-32B`, change it in the topic, in
`modelName` in `config-precise.yaml`, and in `labels.model` of every entry in
`endpoints-precise.yaml`.

Publish each worker's HTTP and ZMQ ports on loopback, replacing step 2's
`-p 8000:8000`: `-p 127.0.0.1:8000:8000 -p 127.0.0.1:5556:5556` for `vllm-0`,
`-p 127.0.0.1:8001:8000 -p 127.0.0.1:5557:5556` for `vllm-1`. KV events carry prompt
token IDs on an unauthenticated socket, so keep the publisher ports reachable
from the EPP host only. Other containers and local users on that host can
still reach them, so run only trusted workloads there. Use Docker 28.3.3 or later: before 28.0.0, hosts on the
same network segment can reach ports published on `127.0.0.1`, and in
28.2.0 to 28.3.2 a `firewalld` reload can expose them again (CVE-2025-54388).

Once both workers have loaded the model, check that each answers a render
with token IDs:

```bash
for target in 127.0.0.1:8000 127.0.0.1:8001; do
  curl -sS -X POST "http://${target}/v1/completions/render" \
      -H 'Content-Type: application/json' \
      -d "{\"model\": \"${MODEL}\", \"prompt\": \"render check\"}" \
    | grep -q '"token_ids"' && echo "OK: ${target}" || echo "FAIL: ${target}"
done
```

Then swap in the precise configs. The EPP reads `config.yaml` only at
startup, so stop it while copying. With the Option B binary, stop the
`./bin/epp` process in place of `docker stop epp` and rerun the step-4 command
in place of `docker start epp`:

```bash
docker stop epp
sudo cp router/epp/config-precise.yaml    /etc/epp/config.yaml
sudo cp router/epp/endpoints-precise.yaml /etc/epp/endpoints.yaml
docker start epp
```

Each entry in [`router/epp/endpoints-precise.yaml`](./router/epp/endpoints-precise.yaml)
sets `zmqPort`, the host port of that worker's publisher. Without it, entries
that share an address all subscribe to `address:5556`, and the blocks
published there are credited to every one of them, so every entry that shares
an address must set `zmqPort`. After the swap, the EPP log shows one
`Connected subscriber socket` line per worker, each with its own port. An
endpoint with `zmqPort` gets live events only. Blocks a worker caches while
the EPP is stopped or reconnecting stay unknown, and its evictions go unseen,
so the index can keep crediting blocks the worker has dropped until the worker
restarts and the EPP clears that worker's state. A restarted or recreated
worker usually needs no action: its event sequence starts again from zero, and
the EPP drops that worker's blocks when it sees the sequence go backwards. That
check misses a restart whose first events the EPP does not receive, so to force
a clean state, restart the EPP. This empties the index for every worker, since
there is no replay to rebuild it from.

With one worker per host, the endpoints can omit `zmqPort` and get replay:
the EPP dials port 5556 and replays from port 5559. Docker-published ports
bypass `ufw` and `INPUT` rules, so before publishing them, drop new
connections to the publisher ports from anywhere but the EPP host on each
worker host. The rule assumes Docker's default iptables firewall backend:

```bash
sudo iptables -I DOCKER-USER -p tcp -m conntrack --ctstate NEW --ctorigdst <worker-ip> --ctorigdstport 5556:5559 ! --ctorigsrc <epp-ip> -j DROP
```

Insert it once; `iptables -C` with the same arguments checks whether it is
there. It does not survive a reboot, so add it again once Docker has created
the `DOCKER-USER` chain, for example from a unit that runs after `docker.service`. Saving the whole ruleset with
`netfilter-persistent save` would also restore Docker's own rules, with stale
container addresses, before Docker starts. A worker with a restart policy
publishes its ports as soon as Docker starts, so they stay open until the rule
is back; check it with `iptables -C` before relying on it. The rule matches
new connections only, so a connection opened before it is loaded, for example
in that window, survives it. Restart the workers after adding the rule to
close such connections.

Then recreate each worker with `"replay_endpoint":"tcp://*:5559"` added to
`--kv-events-config` and its ports published on its address
(`-p <worker-ip>:8000:8000 -p <worker-ip>:5556:5556 -p <worker-ip>:5559:5559`).
Write a copy of `/etc/epp/endpoints.yaml` with each `address` set to the
worker's host IPv4 address, `port` set to its published HTTP port and
`zmqPort` deleted, and move it into place as in [Live reload](#live-reload).
The EPP reloads the file and subscribes to the new endpoints. A restarted
worker's blocks are cleared and rebuilt from replay, and a restarted EPP
replays the events the worker still buffers.

On this path, once the workers are recreated, re-run the render check, and in
it and the request loop below loop over `<worker1-ip>:8000 <worker2-ip>:8000`
in place of `127.0.0.1:8000 127.0.0.1:8001`.

Send each worker one request with a prompt longer than 64 tokens directly on
its HTTP port (vLLM publishes full blocks only), then check that the EPP
receives its events; expect one series per endpoint:

```bash
prompt=$(printf 'precise prefix cache check %.0s' $(seq 40))
for target in 127.0.0.1:8000 127.0.0.1:8001; do
  curl -sS -o /dev/null -w "${target}: %{http_code}\n" "http://${target}/v1/completions" \
      -H 'Content-Type: application/json' \
      -d "{\"model\": \"${MODEL}\", \"prompt\": \"${prompt}\", \"max_tokens\": 1}"
done
sleep 2
curl -s http://127.0.0.1:9090/metrics | grep '^llm_d_epp_kv_cache_events_messages_received_total{'
```

A growing `llm_d_epp_token_producer_render_failures_total` means render
attempts are failing; a request whose retry also fails is routed without
cache information.

## Monitoring

Point your existing Prometheus at the EPP's `--metrics-port`, at each vLLM
worker's `/metrics` endpoint, and at Envoy's admin port:

```yaml
scrape_configs:
  - job_name: 'llm-d-epp'
    static_configs:
      - targets: ['localhost:9090']
        labels:
          namespace: 'llm-d'
          pod: 'epp-0'

  - job_name: 'vllm-workers'
    metrics_path: '/metrics'
    static_configs:
      - targets: ['10.0.0.10:8000']
        labels:
          namespace: 'llm-d'
          pod: 'vllm-0'
      - targets: ['10.0.0.11:8000']
        labels:
          namespace: 'llm-d'
          pod: 'vllm-1'

  - job_name: 'envoy'
    metrics_path: '/stats/prometheus'
    static_configs:
      - targets: ['localhost:19000']
        labels:
          namespace: 'llm-d'
          pod: 'envoy-0'
```

### Dashboard labels

Every static target carries `namespace` and `pod` labels. The dashboards in
[guides/recipes/observability/grafana/dashboards](../recipes/observability/grafana/dashboards)
fill a `namespace` variable from `label_values(<metric>, namespace)`, and
`llm-d-kv-cache-index.json` scopes a second `pod` variable by the selected
namespace.

Without those labels the `namespace` variable resolves to an empty list, every
panel that selects on it renders blank, and neither Prometheus nor Grafana
reports an error.

Under Kubernetes a ServiceMonitor derives `namespace` and `pod` from the pod it
scrapes; a static target has none, so the scrape config supplies them. See
[Grafana dashboards](../../docs/operations/observability/dashboards.md).

The job name is load-bearing: the Scheduler Health panel of
`llm-d-failure-saturation-dashboard.json` evaluates
`up{job=~"${epp_job:raw}"}`, and its `epp_job` textbox defaults to
`(.+[-_/])?epp([-_/].+)?`, which `llm-d-epp` satisfies.

`install-prometheus-grafana.sh` and `load-llm-d-dashboards.sh` require `helm`
and `kubectl` and load each dashboard as a ConfigMap, so provision the dashboard
JSON from files.

For prefill/decode disaggregation outside Kubernetes, follow the
[pd-disaggregation guide](../pd-disaggregation/README.md) for the EPP plugin
config and vLLM/sidecar setup, and use the file-discovery plugin in place of
`InferencePool` discovery (set `llm-d.ai/role: prefill` or `decode` on each
endpoint's `labels`).

## Cleanup

```bash
docker rm -f envoy epp vllm-0     # add other vllm-N containers if any
sudo rm -rf /etc/epp /etc/envoy   # if you no longer need the configs
```

[filediscovery-plugin]: https://github.com/llm-d/llm-d-router/blob/main/pkg/epp/framework/plugins/datalayer/discovery/file/plugin.go
[blog-endpoints-file]: https://llm-d.ai/blog/running-llm-d-without-kubernetes#1-the-endpoints-file
[blog-troubleshooting]: https://llm-d.ai/blog/running-llm-d-without-kubernetes#troubleshooting
[router-repo]: https://github.com/llm-d/llm-d-router
[config-precise]: ./router/epp/config-precise.yaml
[endpoints-precise]: ./router/epp/endpoints-precise.yaml
