#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 1 ]]; then
  echo "Usage: $0 <cluster-values.yaml> (uses the current kubectl context)" >&2
  exit 1
fi
bundle_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
values_file=$(realpath "$1")
namespace=liqo
kubectl get secret zenoh-config -n "$namespace" >/dev/null
chart_files=("$bundle_dir"/charts/*.tgz)
helm template liqo "${chart_files[0]}" -n "$namespace" -f "$values_file" >/dev/null
kubectl apply --server-side --field-manager=liqo-zenoh-installer -f "$bundle_dir/crds/"
mapfile -t crd_names < <(sed -n 's/^  name: \(.*\.liqo\.io\)$/\1/p' "$bundle_dir"/crds/*.yaml)
kubectl wait --for=condition=Established --timeout=120s "${crd_names[@]/#/crd/}"
helm upgrade --install liqo "${chart_files[0]}" --namespace "$namespace" --skip-crds \
  -f "$values_file" --wait --timeout 10m
