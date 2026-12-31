#!/bin/bash
# NoF master（HA over etcd）。对应同事的 run_master_dram.sh，端口/参数换成 nof 版。
# 运行环境：mooncake-runtime-nof-vsegment 镜像内，需挂载 /opt/alikv（Services-Deployment-ali/nof）。
# 依赖：etcd 已先行启动（run_etcd_nof.sh）。
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/nof_env.sh"

BIN=/home/Mooncake/outputs/bin
[[ -x "$BIN/mooncake_master" ]] || { echo "缺少 $BIN/mooncake_master" >&2; exit 1; }

# v8 service 档（cluster.json -> v8.service）
export MC_RPC_TIMEOUT_MS=1000
export MC_RPC_CONNECT_TIMEOUT_MS=1000
export MC_YLT_RPC_POOL_MAX_CONNECTION=16
export MC_YLT_RPC_POOL_WARMUP_CONNECTIONS=16
export MC_YLT_RPC_POOL_SHORT_IDLE_TIMEOUT_MS=100000
# vsegment 指标/oplog（不启用 vsegment 时也无害）
export MC_VSEGMENT_OPLOG_MODE=aligned
export MC_HIFREQ_LOG_SAMPLE_RATE=0
export MOONCAKE_VSEGMENT_METRICS_REFRESH_INTERVAL_MS=1000

MASTER_ARGS=(
  --default_kv_lease_ttl=300000 --default_kv_soft_pin_ttl=300000
  --metrics_port="${NOF_METRICS}" --rpc_port="${NOF_RPC}" --rpc_address="${NOF_MASTER_HOST}"
  --enable_offload=false --enable_snapshot=false --enable_snapshot_restore=false
  --cluster_id="alikv_${CLUSTER_TAG}" --submaster_count=1 --cvm_http_port="${NOF_CVM}"
  --cvm_segments_vsegment_exclusive=false --vsegment_auto_plan=false
  --io_pattern_cold_eviction=false --io_pattern_tier_down_bytes_per_cycle=0
  --io_pattern_admission_frequency_threshold=1
)
if [[ "$NOF_HA" == "1" ]]; then
  MASTER_ARGS+=(
    --ha_backend_type=etcd --etcd_endpoints="${NOF_MASTER_HOST}:${NOF_ETCD}"
    --enable_ha=true --enable_oplog=true --enable_metrics_report_to_backend=true
  )
else
  # Use_ETCD=OFF 的客户端无法用 etcd 做 metadata，改由 master 内置 HTTP metadata server 承担
  MASTER_ARGS+=(
    --enable_ha=false --enable_oplog=false
    --enable_http_metadata_server=true
    --http_metadata_server_port="${NOF_HTTP_META}"
    --http_metadata_server_host="${NOF_MASTER_HOST}"
  )
fi
if [[ "${NOF_VSEGMENT}" == "1" ]]; then
  MASTER_ARGS+=(--vsegment_required_medium=nof --vsegment_reserved_ratio=0)
fi

# entry.sh master：source urma.sh -> export_urma_device -> exec
exec bash /opt/alikv/entry.sh master "$BIN/mooncake_master" "${MASTER_ARGS[@]}"
