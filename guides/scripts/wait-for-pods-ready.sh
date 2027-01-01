#!/usr/bin/env bash
# Wait for all pods matching a label selector to be Running and Ready.
# Usage: bash wait-for-pods-ready.sh -l <label-selector> -n <namespace> [-t <timeout-seconds>]

set -euo pipefail

LABEL=""
NAMESPACE=""
TIMEOUT=600
INTERVAL=5
# A finished pod never becomes Ready. An evicted pod stays in the list as Failed next to its replacement.
UNFINISHED='status.phase!=Failed,status.phase!=Succeeded'

while [[ $# -gt 0 ]]; do
  case "$1" in
    -l) LABEL="$2"; shift 2 ;;
    -n) NAMESPACE="$2"; shift 2 ;;
    -t) TIMEOUT="$2"; shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

if [[ -z "${LABEL}" || -z "${NAMESPACE}" ]]; then
  echo "Usage: $0 -l <label-selector> -n <namespace> [-t <timeout-seconds>]"
  exit 1
fi

elapsed=0
while true; do
  echo "--- Checking pods (elapsed: ${elapsed}s, timeout: ${TIMEOUT}s) ---"
  kubectl get pods -l "${LABEL}" -n "${NAMESPACE}" || true

  # A failed query gives no counts to report or to judge.
  if total=$(kubectl get pods -l "${LABEL}" -n "${NAMESPACE}" --field-selector="${UNFINISHED}" -o name | wc -l | tr -d '[:space:]') &&
    states=$(kubectl get pods -l "${LABEL}" -n "${NAMESPACE}" --field-selector="${UNFINISHED}" -o jsonpath='{range .items[*]}{.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}'); then
    ready=$(grep -c "True" <<<"${states}" || true)

    echo "----> Ready: ${ready}/${total}"

    if [[ "${total}" -gt 0 && "${ready}" -eq "${total}" ]]; then
      echo "All pods are ready!"
      exit 0
    fi
  fi

  if [[ "${elapsed}" -ge "${TIMEOUT}" ]]; then
    echo "ERROR: Timed out waiting for pods to be ready."
    exit 1
  fi

  sleep "${INTERVAL}"
  elapsed=$((elapsed + INTERVAL))
done
