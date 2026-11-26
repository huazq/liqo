#!/usr/bin/env bash
set -euo pipefail
: "${K201:?set K201 to the client kubeconfig}"
: "${K202:?set K202 to the first server kubeconfig}"
: "${K203:?set K203 to the second server kubeconfig}"
for config in "$K202" "$K203"; do
  address=$(kubectl --kubeconfig "$config" -n liqo-udp-adapter-test get pod udp-echo -o jsonpath='{.status.podIP}')
  [[ -n "$address" ]] || { echo 'udp-echo Pod has no IP' >&2; exit 1; }
  for size in 64 1400 60000; do
    payload=$(python3 -c 'import sys; print("x" * int(sys.argv[1]))' "$size")
    echo "Checking $address:9999, payload=$size bytes"
    passed=false
    for attempt in 1 2 3; do
      if kubectl --kubeconfig "$K201" -n liqo-udp-adapter-test exec udp-client -- \
        /udp-probe --address "$address:9999" --payload "$payload" --timeout 5s --allow-fragmentation; then
        passed=true
        break
      fi
      echo "UDP check failed, attempt $attempt/3" >&2
    done
    [[ "$passed" == true ]] || exit 1
  done
done
