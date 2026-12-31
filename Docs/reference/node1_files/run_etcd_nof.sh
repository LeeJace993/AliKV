#!/bin/bash
# NoF etcd（master 发现 + metadata 都走它：alikv/cluster.py store_endpoints -> etcd://host:17779）
# 运行环境：mooncake-runtime-nof-vsegment 镜像内
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/nof_env.sh"

exec etcd \
  --name=solo --data-dir=/data \
  --listen-client-urls="http://${NODE_IP}:${NOF_ETCD}" \
  --advertise-client-urls="http://${NODE_IP}:${NOF_ETCD}" \
  --listen-peer-urls="http://${NODE_IP}:${NOF_PEER}" \
  --initial-advertise-peer-urls="http://${NODE_IP}:${NOF_PEER}" \
  --initial-cluster="solo=http://${NODE_IP}:${NOF_PEER}" \
  --initial-cluster-state=new \
  --auto-compaction-mode=periodic --auto-compaction-retention=5m \
  --max-request-bytes=33554432
