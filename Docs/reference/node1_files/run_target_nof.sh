#!/bin/bash
# NoF target（nvmf_tgt over URMA + nof_register）。
# 对应同事的 run_dram_client.sh —— 在 nof 里“提供 segment 的一端”是 target，而不是 mooncake_client。
# 运行环境：mooncake-runtime-nof-vsegment 镜像内，需挂载 /opt/alikv（Services-Deployment-ali/nof）。
# 依赖：etcd + master 已启动。
#
# BDEV_MODE=null : 冒烟，无真实盘持久化（不需要 VFIO/专用盘）
# BDEV_MODE=nvme : 真实独占 NVMe，需要 SSD_COUNT 块未挂载专用盘 + VFIO no-iommu
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/nof_env.sh"

export BIN_DIR=/home/Mooncake/outputs/bin
[[ -x "$BIN_DIR/nof_register" ]] || { echo "缺少 $BIN_DIR/nof_register" >&2; exit 1; }
[[ -x /home/mooncake/spdk/bin/nvmf_tgt ]] || { echo "镜像内缺少 nvmf_tgt" >&2; exit 1; }

# target.sh 需要的入口参数
export MASTER_ENDPOINT="${NOF_MASTER_HOST}:${NOF_RPC}"
export NOF_TARGET_PORT="${NOF_TARGET}"
export NOF_TARGET_NQN="${NOF_TARGET_NQN:-nqn.2026-01.io.spdk:alikv-${CLUSTER_TAG}-${HOSTNAME}}"
export NOF_TARGET_SUBSYS_SN="${NOF_TARGET_SUBSYS_SN:-ALI$(hostname | tr -cd 'A-Za-z0-9' | head -c 12)}"
export NOF_NVME_OWNER_UID="${NOF_NVME_OWNER_UID:-alikv-${CLUSTER_TAG}-$(hostname)}"
export POD_UID="${POD_UID:-${NOF_NVME_OWNER_UID}}"
export NOF_TARGET_LOGFILE=/var/log/mooncake/nvmf_tgt.log
export NOF_SKIP_VFIO_RESTORE=1
export ALI_BDFS="${ALI_BDFS:-}"          # nvme 时可显式指定 BDF，逗号分隔；留空自动选盘

# cluster.json -> nof.target_env
export NOF_REACTOR_COUNT=6
export NOF_IOBUF_LARGE_BUFSIZE=1048576
export NOF_IOBUF_LARGE_COUNT=2048
export NOF_NVME_DELAY_CMD_SUBMIT=0
export SPDK_URMA_RECV_JFC_COUNT=6
export SPDK_URMA_SEND_JFC_COUNT=6
export NOF_WRITE_ACK_POLICY=backend_complete
export NOF_DIRTY_MIB=0
export NOF_READ_CACHE_MAX_IO_KIB=0
export NOF_READ_CACHE_POPULATE_ON_WRITE=0
export NOF_READ_CACHE_POLICY=lru
export NOF_READ_CACHE_PROTECTED_PCT=50
export NOF_MAX_PENDING_WRITES=1024
export NOF_MAX_DIRTY_AGE_US=1000000
export SPDK_URMA_TAIL_PROBE=0
export SPDK_URMA_TARGET_PUSH_PROFILE=0
export SPDK_URMA_TARGET_DUMP_SEC=0
export SPDK_READCACHE_FILL_TRACE=0
export SPDK_READCACHE_INLINE_WAITERS=1
export NOF_READ_CACHE_ENABLED=0
export NOF_READ_CACHE_MIB=0

echo "[INFO] target: MASTER_ENDPOINT=$MASTER_ENDPOINT BDEV=$BDEV_MODE urma_dev=$urma_dev URMA_DEVICE=$URMA_DEVICE port=$NOF_TARGET_PORT"
# target.sh 自身会 source /opt/alikv/urma.sh 并 export_urma_device/export_nof_urma_env
exec bash /opt/alikv/target.sh
