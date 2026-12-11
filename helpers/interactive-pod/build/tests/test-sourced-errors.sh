#!/usr/bin/env bash
set -Eeuo pipefail

# README tells users to `source prepare-inference.sh`, so failures must
# return to the caller's shell instead of exiting it, and -v must not leak.

command -v jq >/dev/null || { echo "jq is required" >&2; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export SCRIPT_DIR NAMESPACE=test-ns

# Stubs are driven by STUB_GW / STUB_SVC (1 or 0) and STUB_CURL (ok|fail|empty).
kubectl() {
  case "${1-} ${2-}" in
    'get gateway') [[ "${STUB_GW}" == 1 ]] && printf '%s\n' 'inference-gateway ClusterIP 10.0.0.1' ;;
    'get services') [[ "${STUB_SVC}" == 1 ]] && printf '%s\n' 'inference-gateway ClusterIP 10.0.0.2' ;;
  esac
  return 0
}
export -f kubectl

curl() {
  case "${STUB_CURL}" in
    ok) printf '%s\n' '{"data":[{"id":"served-model"}]}' ;;
    empty) printf '%s\n' '{"data":[]}' ;;
    fail) return 22 ;;
  esac
}
export -f curl

# name | stub env | how the script is run | what to check (with expected rc)
cases=(
  "sourced, no Gateway|STUB_GW=0 STUB_SVC=0 STUB_CURL=ok|source|rc:1"
  "sourced, no Gateway service|STUB_GW=1 STUB_SVC=0 STUB_CURL=ok|source|rc:1"
  "sourced, curl fails|STUB_GW=1 STUB_SVC=1 STUB_CURL=fail|source|rc:1"
  "sourced, no model|STUB_GW=1 STUB_SVC=1 STUB_CURL=empty|source|rc:1"
  "sourced -h|STUB_GW=0 STUB_SVC=0 STUB_CURL=ok|source -h|rc:0"
  "sourced --help|STUB_GW=0 STUB_SVC=0 STUB_CURL=ok|source --help|rc:0"
  "sourced -z|STUB_GW=1 STUB_SVC=1 STUB_CURL=ok|source -z|rc:2"
  "sourced --bogus|STUB_GW=1 STUB_SVC=1 STUB_CURL=ok|source --bogus|rc:2"
  "executed, no Gateway|STUB_GW=0 STUB_SVC=0 STUB_CURL=ok|exec|exit:1"
  "executed, no Gateway service|STUB_GW=1 STUB_SVC=0 STUB_CURL=ok|exec|exit:1"
  "executed, curl fails|STUB_GW=1 STUB_SVC=1 STUB_CURL=fail|exec|exit:1"
  "executed, no model|STUB_GW=1 STUB_SVC=1 STUB_CURL=empty|exec|exit:1"
  "executed -h|STUB_GW=0 STUB_SVC=0 STUB_CURL=ok|exec -h|exit:0"
  "executed --help|STUB_GW=0 STUB_SVC=0 STUB_CURL=ok|exec --help|exit:0"
  "executed -z|STUB_GW=1 STUB_SVC=1 STUB_CURL=ok|exec -z|exit:2"
  "executed --bogus|STUB_GW=1 STUB_SVC=1 STUB_CURL=ok|exec --bogus|exit:2"
  "sourced -v twice, happy path|STUB_GW=1 STUB_SVC=1 STUB_CURL=ok|source-v-twice|verbose-twice"
  "sourced -v, happy path|STUB_GW=1 STUB_SVC=1 STUB_CURL=ok|source -v|no-xtrace:0"
  "sourced -v, no Gateway|STUB_GW=0 STUB_SVC=0 STUB_CURL=ok|source -v|no-xtrace:1"
  "caller has xtrace, sourced -v|STUB_GW=1 STUB_SVC=1 STUB_CURL=ok|xtrace-source -v|keeps-xtrace"
  "caller has a RETURN trap, sourced -v|STUB_GW=0 STUB_SVC=0 STUB_CURL=ok|trap-source -v|trap-fires-once"
  "second sourced run fails|STUB_GW=1 STUB_SVC=1 STUB_CURL=ok|source-ok-then-fail|no-stale-exports"
  "set -e caller, happy path|STUB_GW=1 STUB_SVC=1 STUB_CURL=ok|errexit-source|rc:0"
  "set -e caller, no Gateway|STUB_GW=0 STUB_SVC=0 STUB_CURL=ok|errexit-source|says:Error, could not find the Gateway"
  "set -e caller, curl fails|STUB_GW=1 STUB_SVC=1 STUB_CURL=fail|errexit-source|says:vLLM server is not up!"
  "set -euo pipefail caller, no Gateway service|STUB_GW=1 STUB_SVC=0 STUB_CURL=ok|strict-source|says:Error, could not find the Gateway service"
)

# Prints "after rc=<source status> flags=<$->" if the caller shell survives.
after='rc=$?; printf "after rc=%s flags=%s\n" "${rc}" "$-"'

run_case() {
  local mode="$1"; shift
  case "${mode}" in
    source) bash -c 'source "${SCRIPT_DIR}/prepare-inference.sh" "$@" >/dev/null 2>&1; '"${after}" _ "$@" 2>/dev/null ;;
    xtrace-source) bash -c 'set -x; source "${SCRIPT_DIR}/prepare-inference.sh" "$@" >/dev/null 2>&1; '"${after}" _ "$@" 2>/dev/null ;;
    trap-source)
      bash -c 'fired=0; trap "fired=\$((fired + 1))" RETURN; source "${SCRIPT_DIR}/prepare-inference.sh" "$@" >/dev/null 2>&1; '"${after}"'; echo "fired=${fired}"' _ "$@" 2>/dev/null ;;
    source-ok-then-fail)
      bash -c 'source "${SCRIPT_DIR}/prepare-inference.sh" >/dev/null 2>&1; STUB_CURL=fail; source "${SCRIPT_DIR}/prepare-inference.sh" >/dev/null 2>&1; '"${after}"'; echo "model=${MODEL_NAME-unset}"' 2>/dev/null ;;
    errexit-source) bash -c 'set -e; source "${SCRIPT_DIR}/prepare-inference.sh" "$@" 2>/dev/null; '"${after}" _ "$@" 2>/dev/null ;;
    strict-source) bash -c 'set -euo pipefail; source "${SCRIPT_DIR}/prepare-inference.sh" "$@" 2>/dev/null; '"${after}" _ "$@" 2>/dev/null ;;
    source-v-twice)
      bash -c '{ source "${SCRIPT_DIR}/prepare-inference.sh" -v; source "${SCRIPT_DIR}/prepare-inference.sh" -v; } 2>&1 >/dev/null; '"${after}" ;;
    exec) bash "${SCRIPT_DIR}/prepare-inference.sh" "$@" >/dev/null 2>&1 ;;
  esac
}

failures=0
for c in "${cases[@]}"; do
  IFS='|' read -r name stubs run check <<<"${c}"
  read -ra stub_env <<<"${stubs}"
  read -ra run_args <<<"${run}"

  rc=0
  out="$(export "${stub_env[@]}"; run_case "${run_args[@]}")" || rc=$?

  why=""
  case "${check}" in
    rc:*)
      if [[ "${out}" != *"after rc="* ]]; then why="caller shell exited during source"
      elif [[ "${out}" != *"after rc=${check#rc:} "* ]]; then why="want source rc=${check#rc:}, got ${out}"
      fi ;;
    exit:*)
      [[ "${rc}" == "${check#exit:}" ]] || why="want exit ${check#exit:}, got ${rc}" ;;
    verbose-twice)
      [[ "${out}" == *"after rc=0 "* ]] || why="second source did not return 0 (${out}) "
      [[ ! "${out}" =~ flags=[^[:space:]]*x ]] || why+="xtrace still on in caller "
      n="$(grep -cx '\[verbose\] Verbose mode is ON' <<<"${out}" || true)"
      [[ "${n}" == 2 ]] || why+="expected 2 [verbose] lines, got ${n}" ;;
    no-xtrace:*)
      if [[ "${out}" != *"after rc="* ]]; then why="caller shell exited during source"
      elif [[ "${out}" != *"after rc=${check#no-xtrace:} "* ]]; then why="want source rc=${check#no-xtrace:}, got ${out}"
      elif [[ "${out}" =~ flags=[^[:space:]]*x ]]; then why="xtrace still on in caller (${out})"
      fi ;;
    trap-fires-once)
      if [[ "${out}" != *"after rc=1 "* ]]; then why="want source rc=1 (${out})"
      elif [[ "${out}" =~ flags=[^[:space:]]*x ]]; then why="xtrace still on in caller (${out})"
      elif [[ "${out}" != *"fired=1"* ]]; then why="caller RETURN trap should fire once (${out})"
      fi ;;
    no-stale-exports)
      [[ "${out}" == *"after rc=1 "*"model=unset"* ]] || why="want rc=1 and MODEL_NAME unset (${out})" ;;
    says:*)
      [[ "${out}" == *"${check#says:}"* ]] || why="message missing (${out})" ;;
    keeps-xtrace)
      [[ "${out}" =~ after\ rc=0\ flags=[^[:space:]]*x ]] || why="want rc=0 and caller xtrace kept (${out})" ;;
  esac

  if [[ -n "${why}" ]]; then
    printf 'FAIL: %s: %s\n' "${name}" "${why}"
    failures=$((failures + 1))
  else
    printf 'ok: %s\n' "${name}"
  fi
done

(( failures == 0 ))
