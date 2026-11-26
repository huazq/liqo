#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 2 ]]; then
  echo "Usage: $0 <docker|k3s|containerd> <images.tar.gz>; import on every eligible node" >&2
  exit 1
fi
case "$1" in
  docker) gzip -dc "$2" | docker load ;;
  k3s) gzip -dc "$2" | k3s ctr images import - ;;
  containerd) gzip -dc "$2" | ctr -n k8s.io images import - ;;
  *) echo "Unsupported runtime: $1" >&2; exit 1 ;;
esac
