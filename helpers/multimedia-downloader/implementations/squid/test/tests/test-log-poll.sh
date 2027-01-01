#!/usr/bin/env bash
# Runs deploy-and-test-squid.sh --mode http against a stub kubectl whose squid
# access log entries appear with varying delays, and checks the script's verdict.

set -euo pipefail

TEST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="${TEST_DIR}/../deploy-and-test-squid.sh"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/llm-d-squid-log-poll-test.XXXXXX")"
WORK_DIR="$(cd "$WORK_DIR" && pwd)"
trap 'rm -rf "$WORK_DIR"' EXIT

STUB_DIR="${WORK_DIR}/bin"
mkdir -p "$STUB_DIR"
# The script runs under env -i with PATH set to this directory only: the stub
# kubectl plus links to the tools it needs. It cannot reach a real kubectl,
# kubeconfig or an exported kubectl function.
for tool in bash env cat dirname grep awk sed tail sleep seq wc; do
  tool_path="$(type -P "$tool")"
  if [[ "$tool_path" != /* ]]; then
    tool_path="$PWD/$tool_path"
  fi
  ln -s "$tool_path" "${STUB_DIR}/${tool}"
done
"${STUB_DIR}/cat" > "${STUB_DIR}/kubectl" <<'STUB'
#!/usr/bin/env bash
# Stub kubectl. STUB_STATE holds the request count and the number of logs
# calls since the last request; STUB_SCENARIO decides when entries show up.
set -euo pipefail
url="http://images.cocodataset.org/val2017/000000039769.jpg"
miss="1734490000.123 5 10.0.0.1 TCP_MISS/200 1234 GET ${url} - HIER_DIRECT/1.2.3.4 image/jpeg"
hit="1734490001.456 1 10.0.0.1 TCP_MEM_HIT/200 1234 GET ${url} - HIER_NONE/- image/jpeg"
other_hit="1734490001.789 1 10.0.0.1 TCP_MEM_HIT/200 1234 GET ${url}.bak - HIER_NONE/- image/jpeg"
requests_file="${STUB_STATE}/requests"
polls_file="${STUB_STATE}/polls"
case "$1" in
  config)
    [[ "${2:-}" == current-context ]] && echo stub-context
    exit 0
    ;;
  get)
    # After the first lookup, pod-replaced returns a pod with entries of its own.
    if [[ "$STUB_SCENARIO" == pod-replaced && -e "${STUB_STATE}/looked-up" ]]; then
      printf 'multimedia-downloader-def '
      exit 0
    fi
    : > "${STUB_STATE}/looked-up"
    printf 'multimedia-downloader-abc '
    # Without the Running filter, a pod that is not running is returned too.
    if [[ "$STUB_SCENARIO" == two-running-pods || " $* " != *" --field-selector=status.phase=Running "* ]]; then
      printf 'multimedia-downloader-def '
    fi
    exit 0
    ;;
  exec)
    echo $(( $(cat "$requests_file" 2>/dev/null || echo 0) + 1 )) > "$requests_file"
    echo 0 > "$polls_file"
    exit 0
    ;;
  logs)
    # Requests go to -abc, so a read of another Running pod is empty and is not a poll.
    [[ "$STUB_SCENARIO" != pod-replaced && "$2" == multimedia-downloader-def ]] && exit 0
    requests=$(cat "$requests_file" 2>/dev/null || echo 0)
    poll=$(( $(cat "$polls_file" 2>/dev/null || echo 0) + 1 ))
    echo "$poll" > "$polls_file"
    echo "1734489999.000 0 10.0.0.9 TCP_MISS/200 10 GET http://example.com/other - HIER_DIRECT/5.6.7.8 text/plain"
    case "${STUB_SCENARIO}:${requests}" in
      logs-read-fails:*) exit 1 ;;
      pod-replaced:*) [[ "$2" == multimedia-downloader-abc ]] || { echo "$miss"; echo "$hit"; } ;;
      logs-fail-after-request:0) ;;
      logs-fail-after-request:*) exit 1 ;;
      logs-fail-once-after-request:2) (( poll == 1 )) && exit 1; echo "$miss"; echo "$hit" ;;
      other-url-hit-only:2) echo "$miss"; echo "$other_hit" ;;
      miss-twice:2) echo "$miss"; echo "$miss" ;;
      stale-miss-never-relogged:*) echo "$miss" ;;
      *:0) ;;
      miss-logged-late:1) (( poll > 2 )) && echo "$miss" ;;
      *:1) echo "$miss" ;;
      hit-logged-one-poll-late:*) echo "$miss"; (( poll > 1 )) && echo "$hit" ;;
      hit-never-logged:*) echo "$miss" ;;
      *) echo "$miss"; echo "$hit" ;;
    esac
    exit 0
    ;;
  apply|delete|rollout|run|wait) exit 0 ;;
  *) echo "stub kubectl: unexpected command: $*" >&2; exit 99 ;;
esac
STUB
chmod +x "${STUB_DIR}/kubectl"
if [[ "$(env -i PATH="$STUB_DIR" bash -c 'command -v kubectl')" != "${STUB_DIR}/kubectl" ]]; then
  echo "refusing to run: the stub is not the kubectl the script would use" >&2
  exit 1
fi

# scenario|expected_rc (0 or nonzero)|expected output substring|curl requests sent
cases=(
  "hit-logged-immediately|0|TCP_.*HIT confirmed|2"
  "hit-logged-one-poll-late|0|TCP_.*HIT confirmed|2"
  "miss-logged-late|0|TCP_.*HIT confirmed|2"
  "logs-fail-once-after-request|0|TCP_.*HIT confirmed|2"
  "hit-never-logged|nonzero|No new squid log entry|2"
  "other-url-hit-only|nonzero|No new squid log entry|2"
  "miss-twice|nonzero|Expected 'TCP_.*HIT' in squid log but got|2"
  "stale-miss-never-relogged|nonzero|No new squid log entry|1"
  "pod-replaced|nonzero|No new squid log entry|1"
  "two-running-pods|nonzero|Could not read the squid log before requesting|0"
  "logs-read-fails|nonzero|Could not read the squid log before requesting|0"
  "logs-fail-after-request|nonzero|Could not read the squid log after requesting|1"
)

failed=0
for case_line in "${cases[@]}"; do
  IFS='|' read -r scenario expected_rc expected_output expected_requests <<< "$case_line"
  name="$scenario"
  state="${WORK_DIR}/${name}"
  mkdir -p "$state"
  set +e
  output=$(env -i PATH="$STUB_DIR" STUB_STATE="$state" STUB_SCENARIO="$scenario" \
    bash "$SCRIPT" --mode http 2>&1)
  rc=$?
  set -e
  reason=""
  if [[ "$expected_rc" == 0 && "$rc" -ne 0 ]]; then
    reason="expected rc 0, got ${rc}"
  elif [[ "$expected_rc" == nonzero && "$rc" -eq 0 ]]; then
    reason="expected non-zero rc, got 0"
  elif ! grep -qF -- "$expected_output" <<< "$output"; then
    reason="output missing [${expected_output}]"
  elif [[ "$expected_rc" == 0 ]] && ! grep -qF -- "TCP_MISS confirmed" <<< "$output"; then
    reason="output missing [TCP_MISS confirmed]"
  elif [[ "$("${STUB_DIR}/cat" "${state}/requests" 2>/dev/null || echo 0)" != "$expected_requests" ]]; then
    reason="expected ${expected_requests} curl requests, got $("${STUB_DIR}/cat" "${state}/requests" 2>/dev/null || echo 0)"
  fi
  if [[ -z "$reason" ]]; then
    printf 'PASS: %s\n' "$name"
  else
    failed=1
    printf 'FAIL: %s: %s\n%s\n' "$name" "$reason" "$output"
  fi
done

exit "$failed"
