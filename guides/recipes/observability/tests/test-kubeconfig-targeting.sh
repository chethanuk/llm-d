#!/usr/bin/env bash

set -euo pipefail

TEST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPOSITORY="$(cd "${TEST_DIR}/../../../.." && pwd)"
INSTALLER="${REPOSITORY}/guides/recipes/observability/install-prometheus-grafana.sh"
TLS_HELPER="${REPOSITORY}/guides/recipes/observability/generate-prometheus-tls-certs.sh"
STUB_DIR="${TEST_DIR}/bin"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/llm-d-kubeconfig-test.XXXXXX")"
WORK_DIR="$(cd "$WORK_DIR" && pwd)"
trap 'rm -rf "$WORK_DIR"' EXIT

SELECTED_KUBECONFIG="${WORK_DIR}/selected kubeconfig"
AMBIENT_KUBECONFIG="${WORK_DIR}/ambient kubeconfig"
touch "$SELECTED_KUBECONFIG" "$AMBIENT_KUBECONFIG"

assert_contains() {
  local file="$1"
  local expected="$2"
  grep -F -- "$expected" "$file" >/dev/null || {
    printf 'FAIL: expected [%s] in %s\n' "$expected" "$file" >&2
    exit 1
  }
}

assert_all_selected() {
  local file="$1"
  local expected="${2:-$SELECTED_KUBECONFIG}"
  local line
  local count=0
  while IFS= read -r line; do
    [[ "$line" == command=* ]] || continue
    count=$((count + 1))
    [[ "$line" == *"kubeconfig=[${expected}]"* ]] || {
      printf 'FAIL: wrong selected kubeconfig: %s\n' "$line" >&2
      exit 1
    }
  done < "$file"
  [[ "$count" -gt 0 ]] || { printf 'FAIL: no client command recorded\n' >&2; exit 1; }
}

run_installer() {
  local mode="$1"
  local log_file="$2"
  local mutation_file="$3"
  shift 3
  env \
    PATH="${STUB_DIR}:/usr/bin:/bin" \
    STUB_COMMAND=unused \
    STUB_MODE="$mode" \
    STUB_LOG="$log_file" \
    STUB_MUTATIONS="$mutation_file" \
    SELECTED_KUBECONFIG="$SELECTED_KUBECONFIG" \
    KUBECONFIG="$AMBIENT_KUBECONFIG" \
    bash "$INSTALLER" "$@"
}

# A selected target that fails reachability must stop before any mutation.
selected_failure_log="${WORK_DIR}/selected-failure.log"
selected_failure_mutations="${WORK_DIR}/selected-failure.mutations"
: > "$selected_failure_log"
: > "$selected_failure_mutations"
set +e
run_installer selected-fails "$selected_failure_log" "$selected_failure_mutations" \
  -g "$SELECTED_KUBECONFIG" -c >/dev/null 2>&1
status=$?
set -e
[[ "$status" -ne 0 ]] || { printf 'FAIL: selected reachability unexpectedly succeeded\n' >&2; exit 1; }
assert_contains "$selected_failure_log" "command=kubectl kubeconfig=[${SELECTED_KUBECONFIG}] args=[cluster-info]"
[[ ! -s "$selected_failure_mutations" ]] || { printf 'FAIL: mutation after reachability failure\n' >&2; exit 1; }
printf '%s\n' 'PASS selected target controls validation and prevents mutation.'

# CRD-only uses the selected file for both clients, including a path with spaces.
selected_log="${WORK_DIR}/selected.log"
selected_mutations="${WORK_DIR}/selected.mutations"
: > "$selected_log"
: > "$selected_mutations"
run_installer success "$selected_log" "$selected_mutations" -g "$SELECTED_KUBECONFIG" -c >/dev/null 2>&1
assert_all_selected "$selected_log"
assert_contains "$selected_log" "command=helm kubeconfig=[${SELECTED_KUBECONFIG}] args=[show][crds][prometheus-community/kube-prometheus-stack]"
assert_contains "$selected_log" "command=kubectl kubeconfig=[${SELECTED_KUBECONFIG}] args=[apply][--server-side][--validate=false][-f][-]"
printf '%s\n' 'PASS selected kubeconfig is inherited by helm and kubectl.'

# Without -g, an ambient KUBECONFIG remains effective.
ambient_log="${WORK_DIR}/ambient.log"
ambient_mutations="${WORK_DIR}/ambient.mutations"
: > "$ambient_log"
: > "$ambient_mutations"
run_installer success "$ambient_log" "$ambient_mutations" -c >/dev/null 2>&1
assert_contains "$ambient_log" "command=kubectl kubeconfig=[${AMBIENT_KUBECONFIG}] args=[cluster-info]"
assert_contains "$ambient_log" "command=helm kubeconfig=[${AMBIENT_KUBECONFIG}] args=[repo][list]"
printf '%s\n' 'PASS ambient kubeconfig is preserved without -g.'

# The TLS helper changes directory before Kubernetes calls; its selected target
# must still be inherited, and certificate paths may contain spaces.
tls_log="${WORK_DIR}/tls.log"
tls_mutations="${WORK_DIR}/tls.mutations"
openssl_log="${WORK_DIR}/openssl.log"
cert_dir="${WORK_DIR}/tls certs"
: > "$tls_log"
: > "$tls_mutations"
: > "$openssl_log"
env \
  PATH="${STUB_DIR}:/usr/bin:/bin" \
  STUB_MODE=tls \
  STUB_LOG="$tls_log" \
  STUB_MUTATIONS="$tls_mutations" \
  STUB_OPENSSL_LOG="$openssl_log" \
  KUBECONFIG="$AMBIENT_KUBECONFIG" \
  bash "$TLS_HELPER" -g "$SELECTED_KUBECONFIG" -d "$cert_dir" >/dev/null 2>&1
assert_all_selected "$tls_log"
assert_contains "$tls_log" "command=kubectl kubeconfig=[${SELECTED_KUBECONFIG}] args=[create][secret][generic][prometheus-web-tls]"
assert_contains "$tls_log" "command=kubectl kubeconfig=[${SELECTED_KUBECONFIG}] args=[create][configmap][prometheus-web-tls-ca]"
printf '%s\n' 'PASS TLS helper retains the selected target after changing directory.'

for directory_case in relative environment cdpath absolute; do
  case_dir="${WORK_DIR}/${directory_case}"
  mkdir -p "$case_dir"
  case_dir="$(cd "$case_dir" && pwd)"
  case_log="${case_dir}/commands.log"
  case_mutations="${case_dir}/mutations.log"
  : > "$case_log"
  : > "$case_mutations"
  (
    cd "$case_dir"
    export PATH="${STUB_DIR}:/usr/bin:/bin"
    export STUB_MODE=tls STUB_LOG="$case_log" STUB_MUTATIONS="$case_mutations"
    export STUB_OPENSSL_LOG="$openssl_log" KUBECONFIG="$AMBIENT_KUBECONFIG"
    export STUB_CERT_DIR="${case_dir}/cert files"
    export STUB_TLS_EXISTING=false
    unset CDPATH
    case "$directory_case" in
      environment)
        CERT_DIR='cert files' bash "$TLS_HELPER" >/dev/null
        ;;
      cdpath)
        CDPATH="$case_dir" bash "$TLS_HELPER" -d 'cert files' >/dev/null
        ;;
      absolute)
        bash "$TLS_HELPER" -d "$STUB_CERT_DIR" >/dev/null
        ;;
      relative)
        STUB_TLS_EXISTING=true bash "$TLS_HELPER" -d 'cert files' >/dev/null
        ;;
    esac
  )
  assert_contains "$case_mutations" 'args=[create][secret][generic][prometheus-web-tls]'
  assert_contains "$case_mutations" 'args=[create][configmap][prometheus-web-tls-ca]'
  assert_contains "$case_log" "[--from-file=tls.crt=${case_dir}/cert files/tls.crt]"
  assert_contains "$case_log" "[--from-file=tls.key=${case_dir}/cert files/tls.key]"
  assert_contains "$case_log" "[--from-file=ca.crt=${case_dir}/cert files/ca.crt]"
  if [[ "$directory_case" == relative ]]; then
    assert_contains "$case_mutations" 'args=[delete][secret][prometheus-web-tls]'
    assert_contains "$case_mutations" 'args=[delete][configmap][prometheus-web-tls-ca]'
  elif grep -F 'args=[delete]' "$case_mutations" >/dev/null; then
    printf 'FAIL: unexpected deletion for %s\n' "$directory_case" >&2
    exit 1
  fi
  printf 'PASS TLS certificate directory: %s\n' "$directory_case"
done

# A relative selection must remain usable after the helper changes directory.
relative_log="${WORK_DIR}/relative.log"
relative_mutations="${WORK_DIR}/relative.mutations"
: > "$relative_log"
: > "$relative_mutations"
(
  cd "$WORK_DIR"
  env \
    PATH="${STUB_DIR}:/usr/bin:/bin" \
    STUB_MODE=tls \
    STUB_LOG="$relative_log" \
    STUB_MUTATIONS="$relative_mutations" \
    STUB_OPENSSL_LOG="$openssl_log" \
    KUBECONFIG="$AMBIENT_KUBECONFIG" \
    bash "$TLS_HELPER" -g 'selected kubeconfig' -d "${WORK_DIR}/relative certs" >/dev/null 2>&1
)
assert_all_selected "$relative_log"
assert_contains "$relative_log" "args=[create][secret][generic][prometheus-web-tls]"
assert_contains "$relative_log" "args=[create][configmap][prometheus-web-tls-ca]"
printf '%s\n' 'PASS relative kubeconfig remains usable after changing directory.'

# OpenCost with --install-prometheus: the selected target must reach every
# client call, including the Prometheus installer it launches. curl reports a
# finished scrape so no port-forward or wait loop runs.
OPENCOST_INSTALLER="${REPOSITORY}/guides/recipes/observability/inferencecost/install-opencost.sh"
OPENCOST_STUB_DIR="${WORK_DIR}/opencost-bin"
mkdir -p "$OPENCOST_STUB_DIR"
printf '%s\n' '#!/usr/bin/env bash' \
  "printf '%s\n' '{\"data\":{\"result\":[{\"value\":[0,\"1\"]}]}}'" > "${OPENCOST_STUB_DIR}/curl"
printf '%s\n' '#!/usr/bin/env bash' 'exit 1' > "${OPENCOST_STUB_DIR}/lsof"
chmod +x "${OPENCOST_STUB_DIR}/curl" "${OPENCOST_STUB_DIR}/lsof"
# A noexec TMPDIR would let the real lsof and curl run instead of the stubs.
for stub in curl lsof; do
  [[ "$(PATH="${OPENCOST_STUB_DIR}:${STUB_DIR}:/usr/bin:/bin" type -P "$stub")" == "${OPENCOST_STUB_DIR}/${stub}" ]] || {
    printf 'FAIL: %s stub is not executable from %s\n' "$stub" "$OPENCOST_STUB_DIR" >&2
    exit 1
  }
done

run_opencost() {
  local log_file="$1"
  local mutation_file="$2"
  local ambient="$3"
  shift 3
  local -a kubeconfig_env=()
  [[ -z "$ambient" ]] || kubeconfig_env=(KUBECONFIG="$ambient")
  : > "$log_file"
  : > "$mutation_file"
  # env -i drops exported functions and BASH_ENV that could shadow the stubs.
  env -i "${kubeconfig_env[@]}" \
    HOME="$WORK_DIR" \
    TMPDIR="${TMPDIR:-/tmp}" \
    PATH="${OPENCOST_STUB_DIR}:${STUB_DIR}:/usr/bin:/bin" \
    STUB_MODE=success \
    STUB_LOG="$log_file" \
    STUB_MUTATIONS="$mutation_file" \
    timeout 60 bash "$OPENCOST_INSTALLER" --install-prometheus -y "$@" </dev/null >"${log_file}.out" 2>&1
}

# "selected-only" starts without KUBECONFIG, so the script must export it itself.
for opencost_case in selected selected-only ambient; do
  opencost_log="${WORK_DIR}/opencost-${opencost_case}.log"
  opencost_mutations="${WORK_DIR}/opencost-${opencost_case}.mutations"
  case "$opencost_case" in
    selected)      expected_kubeconfig="$SELECTED_KUBECONFIG"; ambient="$AMBIENT_KUBECONFIG"; set -- -g "$SELECTED_KUBECONFIG" ;;
    selected-only) expected_kubeconfig="$SELECTED_KUBECONFIG"; ambient=""; set -- -g "$SELECTED_KUBECONFIG" ;;
    ambient)       expected_kubeconfig="$AMBIENT_KUBECONFIG"; ambient="$AMBIENT_KUBECONFIG"; set -- ;;
  esac
  set +e
  run_opencost "$opencost_log" "$opencost_mutations" "$ambient" "$@"
  status=$?
  set -e
  [[ "$status" -eq 0 ]] || {
    printf 'FAIL: OpenCost %s install exited %s\n' "$opencost_case" "$status" >&2
    cat "${opencost_log}.out" >&2
    exit 1
  }
  assert_all_selected "$opencost_log" "$expected_kubeconfig"
  # An explicit flag would override the environment the stub records.
  ! grep -F -- '[--kubeconfig' "$opencost_log" >/dev/null || {
    printf 'FAIL: OpenCost %s passed --kubeconfig\n' "$opencost_case" >&2
    exit 1
  }
  assert_contains "$opencost_log" "command=kubectl kubeconfig=[${expected_kubeconfig}] args=[cluster-info]"
  assert_contains "$opencost_mutations" "command=helm kubeconfig=[${expected_kubeconfig}] args=[install][llmd][prometheus-community/kube-prometheus-stack]"
  assert_contains "$opencost_mutations" "command=helm kubeconfig=[${expected_kubeconfig}] args=[install][opencost-llm-d-monitoring][opencost-charts/opencost]"
  printf 'PASS OpenCost with --install-prometheus targets the %s kubeconfig.\n' "$opencost_case"
done

# A ':' in the selected path would be read as a kubeconfig list.
colon_kubeconfig="${WORK_DIR}/selected:kubeconfig"
touch "$colon_kubeconfig"
colon_log="${WORK_DIR}/opencost-colon.log"
set +e
run_opencost "$colon_log" "${WORK_DIR}/opencost-colon.mutations" "$AMBIENT_KUBECONFIG" -g "$colon_kubeconfig"
status=$?
set -e
[[ "$status" -eq 1 ]] || { printf 'FAIL: OpenCost colon path exited %s, expected 1\n' "$status" >&2; exit 1; }
assert_contains "${colon_log}.out" "Context file path must not contain ':'"
[[ ! -s "$colon_log" ]] || { printf 'FAIL: client called with a colon in the selected path\n' >&2; exit 1; }
printf '%s\n' 'PASS OpenCost rejects a selected path containing a colon.'

printf '%s\n' 'All kubeconfig-targeting tests passed.'
