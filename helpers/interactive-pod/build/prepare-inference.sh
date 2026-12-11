#!/bin/bash

# runtime script, requires kubectl, jq

VERBOSE=0

usage() {
  cat <<'EOF'
Usage:
  prepare-inference.sh [OPTIONS] [--] [ARGS...]

Options:
  -v, --verbose   Enable verbose output (prints extra logs to stderr).
  -h, --help      Show this help.

Notes:
  • You can pass -- to stop option parsing and treat the rest as positional args.
  • Verbose mode is off by default. Use -v/--verbose to turn it on.
Examples:
  prepare-inference.sh -v
EOF
}

# Simple logger that respects -v/--verbose
logv() { if (( VERBOSE )); then printf '[verbose] %s\n' "$*" >&2; fi; }

# Parse flags: short (-v, -h) and a few long ones via the '-' catch
# Add new short options to the optstring, and new long options in the inner case.
# README sources this file, so reset OPTIND left over from an earlier run and
# use `return N 2>/dev/null || exit N` so errors don't close the caller's shell.
OPTIND=1
while getopts ':vh-:' opt; do
  case "$opt" in
    v) VERBOSE=1 ;;
    h) usage; return 0 2>/dev/null || exit 0 ;;
    -)
      case "${OPTARG}" in
        verbose) VERBOSE=1 ;;
        help) usage; return 0 2>/dev/null || exit 0 ;;
        *)
          printf 'Unknown option --%s\n' "${OPTARG}" >&2
          usage; return 2 2>/dev/null || exit 2
          ;;
      esac
      ;;
    \?)
      printf 'Unknown option -%s\n' "$OPTARG" >&2
      usage; return 2 2>/dev/null || exit 2
      ;;
  esac
done
shift $((OPTIND - 1))

# A failed run must not leave values from an earlier sourced run behind.
unset GATEWAY_NAME GATEWAY_ADDRESS GATEWAY_SERVICE_ENDPOINT MODEL_NAME

# ---- Your script logic below ----
logv "Verbose mode is ON"

# Example work:
# Every return below turns xtrace off again unless the caller had it on.
TRACING=0
if (( VERBOSE )) && [[ $- != *x* ]]; then
    TRACING=1
    set -x
fi

NAMESPACE="${NAMESPACE:-$(cat /var/run/secrets/kubernetes.io/serviceaccount/namespace 2>/dev/null || echo default)}"
GATEWAY_OBJECT=$(kubectl get gateway -n "${NAMESPACE}" --no-headers | grep "inference-gateway") || true
GATEWAY_SERVICE=$(kubectl get services -n "${NAMESPACE}" --no-headers | grep "inference-gateway" | awk '{print $1}') || true

if [[ -z "${GATEWAY_OBJECT}" ]]; then
    echo "Error, could not find the Gateway"
    if (( TRACING )); then set +x; fi
    return 1 2>/dev/null || exit 1
fi

if [[ -z "${GATEWAY_SERVICE}" ]]; then
    echo "Error, could not find the Gateway service"
    if (( TRACING )); then set +x; fi
    return 1 2>/dev/null || exit 1
fi

GATEWAY_NAME=$(echo "${GATEWAY_OBJECT}" | awk '{print $1}')
GATEWAY_ADDRESS=$(echo "${GATEWAY_OBJECT}" | awk '{print $3}')

GATEWAY_SERVICE_ENDPOINT="http://${GATEWAY_SERVICE}.${NAMESPACE}.svc.cluster.local"

MODELS_ENDPOINT_CURL_STATUS=0
MODELS_ENDPOINT_CURL=$(curl "${GATEWAY_SERVICE_ENDPOINT}/v1/models") || MODELS_ENDPOINT_CURL_STATUS=$?

if [[ "${MODELS_ENDPOINT_CURL_STATUS}" != 0 ]]; then
    echo "vLLM server is not up!"
    if (( TRACING )); then set +x; fi
    return 1 2>/dev/null || exit 1

else
    MODEL_NAME=$(echo "${MODELS_ENDPOINT_CURL}" | jq -r '.data[0].id // empty' ) || true
    if [[ -z "${MODEL_NAME}" || "${MODEL_NAME}" == "null"  ]]; then
        echo "Could not discover model name from vLLM server"
        if (( TRACING )); then set +x; fi
        return 1 2>/dev/null || exit 1
    fi
fi

echo "Successfully curled the gateway! The following values have been discovered:"
export GATEWAY_NAME GATEWAY_ADDRESS GATEWAY_SERVICE_ENDPOINT MODEL_NAME
echo "GATEWAY_NAME: ${GATEWAY_NAME}"
echo "GATEWAY_ADDRESS: ${GATEWAY_ADDRESS}"
echo "GATEWAY_SERVICE_ENDPOINT: ${GATEWAY_SERVICE_ENDPOINT}"
echo "MODEL_NAME: ${MODEL_NAME}"
if (( TRACING )); then set +x; fi
