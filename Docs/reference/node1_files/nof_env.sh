#!/bin/bash
# =============================================================================
# NoF 公共环境（source 使用）
# 端口/环境变量取自 Services-Deployment-ali/cluster.json 的 nof 段，与
# alikv/nof.py 的 command() 保持一致；只把端口从 DRAM 的 50055/18015/... 换成
# nof 的 17701/17702/17703/17779/17780/4420。
#
# 用法：在容器内 `source /workspace/nof_scripts/nof_env.sh`
# =============================================================================

# ---- NoF 端口（cluster.json -> nof.ports）----
export NOF_RPC=${NOF_RPC:-17701}          # master rpc
export NOF_METRICS=${NOF_METRICS:-17702}  # master metrics
export NOF_CVM=${NOF_CVM:-17703}          # master cvm http
export NOF_ETCD=${NOF_ETCD:-17779}        # etcd client
export NOF_PEER=${NOF_PEER:-17780}        # etcd peer
export NOF_TARGET=${NOF_TARGET:-4420}     # nvmf target (URMA)
export NOF_HTTP_META=${NOF_HTTP_META:-8080}  # master 内置 HTTP metadata server（非 HA）

# ---- 拓扑 ----
# etcd + master 所在节点（单机冒烟默认 node1；两节点场景可设 node3 的 IP）
export NOF_MASTER_HOST=${NOF_MASTER_HOST:-141.61.84.245}
# 本节点 IP（host 网络容器内即宿主 IP）
export NODE_IP=${NODE_IP:-$(ip -4 route get 1.1.1.1 2>/dev/null | grep -oP 'src \K[\d.]+' | head -1)}
export NODE_IP=${NODE_IP:-$(ip -4 addr show scope global | grep -oP '(?<=inet\s)\d+(\.\d+){3}' | head -1)}

# ---- URMA 设备 ----
# raw = udmacXXX（raw device 模式，冒烟用 udmac1d1e2；udmac0d1e2 被他人 nvmf_tgt 占用）
# bond = bonding_dev_0（光组网/VSegment）
export urma_dev=${urma_dev:-raw}
export URMA_DEVICE=${URMA_DEVICE:-auto}   # auto=自动选 ACTIVE 且带 EID 的设备

# ---- target bdev ----
# null = 冒烟（无真实盘持久化，仅验证 NoF 挂载/控制链路）
# nvme = 真实独占 NVMe（需 VFIO + 专用盘，见 README）
export BDEV_MODE=${BDEV_MODE:-null}
export SSD_COUNT=${SSD_COUNT:-1}
export CLUSTER_TAG=${CLUSTER_TAG:-smoke}

# ---- VSegment（冒烟关）----
export NOF_VSEGMENT=${NOF_VSEGMENT:-0}
export MC_NOF_VSEGMENT=$NOF_VSEGMENT

# ---- 运行期通用 ----
export MC_LOG_ENABLE=on
export MC_LOG_DIR=/var/log/mooncake
mkdir -p /var/log/mooncake
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY
export no_proxy="127.0.0.1,localhost,local,.local,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12,141.61.84.0/24"
export MC_RPC_PROTOCOL=tcp
export MC_YLT_URMA_ENABLE=0
export MC_TCP_BIND_ADDRESS=$NODE_IP
export POD_IP=$NODE_IP
export SPDK_URMA_CAPSULE_TRANSPORT=urma
export SPDK_URMA_MAX_IO_SIZE=8388608
export PYTHONDONTWRITEBYTECODE=1

# ---- v8 common（cluster.json -> v8.common）----
export MC_STORE_PARTITION_SLOT_COUNT=32
export MC_RPC_CLIENT_IO_THREADS=16
export MC_YLT_RPC_POOL_WARMUP=true
export MC_YLT_RPC_POOL_IDLE_TIMEOUT_MS=3000000
export MC_YLT_LOG_PATH=/var/log/mooncake/ylt-rpc.log

# ---- store 端 ----
# NOF_HA=1：etcd HA（官方 nof 编排；要求 mooncake 客户端 build 带 USE_ETCD=ON）
# NOF_HA=0：纯 TCP 直连 master，metadata 用 master 内置 HTTP metadata server
#           （transfer engine 的 metadata 插件无 etcd 时必须走 http://.../metadata）
#           我们的 GDR wheel 是 USE_ETCD=OFF 编译的，所以冒烟默认 0。
export NOF_HA=${NOF_HA:-0}
if [[ "$NOF_HA" == "1" ]]; then
  export NOF_STORE_ENDPOINT="etcd://${NOF_MASTER_HOST}:${NOF_ETCD}"
  export NOF_METADATA_SERVER="$NOF_STORE_ENDPOINT"
else
  export NOF_STORE_ENDPOINT="${NOF_MASTER_HOST}:${NOF_RPC}"
  export NOF_METADATA_SERVER="http://${NOF_MASTER_HOST}:${NOF_HTTP_META}/metadata"
fi
