#!/bin/bash
# =============================================================================
# NoF 单机功能冒烟（node1，bdev=null，raw 设备）
#   etcd(17779/17780) -> master(HA,17701/17702/17703) -> target(nvmf_tgt 4420)
#   -> vllm(8000, MooncakeStoreConnector) -> /v1/models + 推理 + KV 指标
#
# 说明：bdev=null 不落真实盘，只验证 NoF 挂载/注册/推理控制链路。
#       真实盘持久化需要独占 NVMe + VFIO，见 README.md「真实盘」一节。
#
# 用法（在 node1 宿主上）：
#   bash smoke_nof.sh precheck
#   bash smoke_nof.sh up        # 起 etcd/master/target/vllm
#   bash smoke_nof.sh status    # 状态/健康检查
#   bash smoke_nof.sh smoke     # 起 + 发一次推理 + 查指标
#   bash smoke_nof.sh down      # 只删本脚本创建的几个容器
# =============================================================================
set -euo pipefail

NODE_IP=${NODE_IP:-141.61.84.245}
RUNTIME_IMAGE=${RUNTIME_IMAGE:-mooncake-runtime-nof-vsegment:202612221419.a09e1bd0c}
VLLM_IMAGE=${VLLM_IMAGE:-codeagent-vllm:latest}   # latest 带 kvcache_trace（v1.1 没有）
WHEEL=${WHEEL:-/home/yin/Mooncake_Embeddings/builds/wheel-out-cudaon/mooncake_transfer_engine-0.3.12.post1-cp311-cp311-manylinux_2_38_aarch64.whl}
NOF_SCRIPTS=${NOF_SCRIPTS:-/home/yin/nof_scripts}
NOF_LIB=${NOF_LIB:-/home/yin/AliKV/Services-Deployment-ali/nof}
SHARE=${SHARE:-/home/w50061600/share}
CUDA=${CUDA:-/usr/local/cuda-12.9}
RUN=${RUN:-/home/yin/nof_scripts/run}
MODEL=${MODEL:-/workspace/share/Qwen3-8B}

# 端口（与 cluster.json nof.ports 对齐）
NOF_RPC=17701 NOF_METRICS=17702 NOF_CVM=17703 NOF_ETCD=17779 NOF_PEER=17780 NOF_TARGET=4420 VLLM_PORT=8000
NOF_HTTP_META=${NOF_HTTP_META:-8080}   # 非 HA 时 master 内置 HTTP metadata server
# HA：1=etcd（需客户端 build 带 USE_ETCD）；0=纯 TCP 直连 master（我们的 GDR wheel 是 USE_ETCD=OFF）
NOF_HA=${NOF_HA:-0}
# 设备：udmac0d1e2 被他人 nvmf_tgt 占用，冒烟用 udmac1d1e2
URMA_DEVICE=${URMA_DEVICE:-udmac1d1e2}
urma_dev=${urma_dev:-raw}

C_ETCD=alikv-nof-etcd C_MASTER=alikv-nof-master C_TARGET=alikv-nof-target C_VLLM=alikv-nof-vllm

log(){ echo -e "\e[1;36m[$(date +%H:%M:%S)] $*\e[0m"; }
die(){ echo -e "\e[1;31m[ERROR] $*\e[0m" >&2; exit 1; }

nof_run_common_env(){  # 传给容器的 nof env
  echo -e "-e NODE_IP=$NODE_IP -e NOF_MASTER_HOST=$NODE_IP -e urma_dev=$urma_dev -e URMA_DEVICE=$URMA_DEVICE"
  echo -e "-e BDEV_MODE=${BDEV_MODE:-null} -e SSD_COUNT=${SSD_COUNT:-1} -e CLUSTER_TAG=${CLUSTER_TAG:-smoke}"
  echo -e "-e NOF_HA=${NOF_HA} -e NOF_HTTP_META=${NOF_HTTP_META}"
}

precheck(){
  log "precheck"
  local plist="$NOF_RPC $NOF_METRICS $NOF_CVM $NOF_ETCD $NOF_PEER $NOF_TARGET $VLLM_PORT"
  [[ "$NOF_HA" == "1" ]] || plist="$plist $NOF_HTTP_META"
  for p in $plist; do
    if ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$p$"; then die "端口 $p 已被占用"; fi
  done
  log "端口 $plist 空闲"
  command -v nvidia-smi >/dev/null && nvidia-smi --query-gpu=memory.free --format=csv,noheader
  local dev=/dev/uburma/$URMA_DEVICE
  [[ -e "$dev" ]] || die "设备不存在: $dev"
  if fuser "$dev" >/dev/null 2>&1; then die "$dev 被占用(fuser)"; fi
  log "$dev 空闲"
  local free=$(cat /sys/kernel/mm/hugepages/hugepages-2048kB/free_hugepages)
  log "2MiB hugepages 空闲 $free（target 约需 3GiB=1536 页）"
  (( free >= 1536 )) || die "hugepages 不足"
  docker image inspect "$RUNTIME_IMAGE" >/dev/null 2>&1 || die "缺镜像 $RUNTIME_IMAGE"
  docker image inspect "$VLLM_IMAGE" >/dev/null 2>&1 || die "缺镜像 $VLLM_IMAGE"
  [[ -f "$WHEEL" ]] || die "缺 GDR wheel: $WHEEL"
  [[ -d "$NOF_LIB" ]] || die "缺 nof 库脚本: $NOF_LIB"
  log "precheck 通过"
}

wait_port(){ local p=$1 n=${2:-60}; for i in $(seq $n); do ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$p$" && return 0; sleep 2; done; return 1; }

up_etcd(){
  docker rm -f $C_ETCD >/dev/null 2>&1 || true
  mkdir -p "$RUN/etcd-data"
  log "start etcd"
  docker run -d --name $C_ETCD --network host \
    -v "$RUN/etcd-data:/data" --entrypoint /usr/bin/etcd "$RUNTIME_IMAGE" \
    --name=solo --data-dir=/data \
    --listen-client-urls=http://$NODE_IP:$NOF_ETCD --advertise-client-urls=http://$NODE_IP:$NOF_ETCD \
    --listen-peer-urls=http://$NODE_IP:$NOF_PEER --initial-advertise-peer-urls=http://$NODE_IP:$NOF_PEER \
    --initial-cluster=solo=http://$NODE_IP:$NOF_PEER --initial-cluster-state=new \
    --auto-compaction-mode=periodic --auto-compaction-retention=5m --max-request-bytes=33554432 >/dev/null
  wait_port $NOF_ETCD 30 || die "etcd 未监听 $NOF_ETCD"
  log "etcd up"
}

up_master(){
  docker rm -f $C_MASTER >/dev/null 2>&1 || true
  mkdir -p "$RUN/master-log"
  log "start master"
  docker run -d --name $C_MASTER --network host --privileged --ulimit memlock=-1:-1 \
    -v /dev:/dev -v "$RUN/master-log:/var/log/mooncake" \
    -v "$NOF_LIB:/opt/alikv:ro" -v "$NOF_SCRIPTS:/workspace/nof_scripts:ro" \
    $(nof_run_common_env) \
    --entrypoint bash "$RUNTIME_IMAGE" -lc "bash /workspace/nof_scripts/run_master_nof.sh" >/dev/null
  wait_port $NOF_RPC 60 || { docker logs --tail 40 $C_MASTER; die "master rpc 未监听"; }
  log "master up (rpc $NOF_RPC)"
}

up_target(){
  docker rm -f $C_TARGET >/dev/null 2>&1 || true
  mkdir -p "$RUN/target-log"
  log "start target (bdev=${BDEV_MODE:-null}, dev=$URMA_DEVICE)"
  docker run -d --name $C_TARGET --network host --privileged --ulimit memlock=-1:-1 \
    -v /dev:/dev --mount type=bind,src=/mnt/hugepages,dst=/dev/hugepages \
    -v "$RUN/target-log:/var/log/mooncake" \
    -v "$NOF_LIB:/opt/alikv:ro" -v "$NOF_SCRIPTS:/workspace/nof_scripts:ro" \
    $(nof_run_common_env) \
    --entrypoint bash "$RUNTIME_IMAGE" -lc "bash /workspace/nof_scripts/run_target_nof.sh" >/dev/null
  log "target started (等待 nof_register)"
}

make_template(){  # /opt/ali-template.json 内容（store_config for nof）
  mkdir -p "$RUN/vllm"
  local master_ep="$NODE_IP:$NOF_RPC" meta_ep
  if [[ "$NOF_HA" == "1" ]]; then
    meta_ep="etcd://$NODE_IP:$NOF_ETCD"
  else
    meta_ep="http://$NODE_IP:$NOF_HTTP_META/metadata"
  fi
  cat > "$RUN/vllm/ali-template.json" <<EOF
{
  "mode": "standalone-store",
  "local_hostname": "$NODE_IP",
  "metadata_server": "$meta_ep",
  "master_server_address": "$master_ep",
  "global_segment_size": "0",
  "local_buffer_size": "2147483648",
  "protocol": "ub",
  "device_name": "$URMA_DEVICE",
  "enable_offload": false
}
EOF
}

inject_gdr_libs(){  # 把 GDR liburma 与缺失运行库注入 vllm 容器
  local gdr=/home/yin/docker-share/umdk-urma-gdr-prefix
  docker cp "$gdr/lib64/liburma.so.0.0.3" $C_VLLM:/usr/lib64/liburma.so.0.0.3
  docker exec $C_VLLM bash -lc "ln -sf liburma.so.0.0.3 /usr/lib64/liburma.so.0; ln -sf liburma.so.0 /usr/lib64/liburma.so; mkdir -p /usr/lib64/urma"
  docker cp "$gdr/lib64/urma/." $C_VLLM:/usr/lib64/urma/ >/dev/null 2>&1 || true
  for son in libaio.so.1 libbsd.so.0 libfuse3.so.3; do
    if ! docker exec $C_VLLM test -e /usr/lib64/$son; then
      docker cp "$(readlink -f /usr/lib64/$son)" $C_VLLM:/usr/lib64/$son
    fi
  done
}

up_vllm(){
  docker rm -f $C_VLLM >/dev/null 2>&1 || true
  mkdir -p "$RUN/vllm-log"
  make_template
  log "start vllm (install GDR wheel + inject GDR liburma)"
  docker run -d --name $C_VLLM --network host --privileged --ulimit memlock=-1:-1 --gpus all --shm-size=8g \
    -v /dev:/dev -v "$CUDA:/usr/local/cuda:ro" -v "$SHARE:/workspace/share:ro" \
    -v /home/yin/docker-share/umdk-urma-gdr-prefix:/opt/umdk-gdr:ro \
    -v "$RUN/vllm-log:/var/log/mooncake" \
    -v "$RUN/vllm/ali-template.json:/opt/ali-template.json:ro" \
    -v "$NOF_LIB:/opt/alikv:ro" -v "$NOF_SCRIPTS:/workspace/nof_scripts:ro" \
    -e VLLM_API_KEY=${VLLM_API_KEY:-local-token} \
    -e GPU_MEM_UTIL=${GPU_MEM_UTIL:-0.9} -e MAX_MODEL_LEN=${MAX_MODEL_LEN:-28000} \
    -e MC_UB_GPU_MODE=${MC_UB_GPU_MODE:-gdr-peermem} \
    -e ALI_LIB_PREFIX=/opt/umdk-gdr/lib64:/opt/umdk-gdr/lib64/urma \
    $(nof_run_common_env) \
    --entrypoint bash "$VLLM_IMAGE" -lc "sleep infinity" >/dev/null
  local name=$(basename "$WHEEL")
  docker cp "$WHEEL" "$C_VLLM:/tmp/$name"
  docker exec $C_VLLM pip3 install --force-reinstall --no-deps --no-index "/tmp/$name" >/dev/null
  docker exec $C_VLLM rm -f "/tmp/$name"
  inject_gdr_libs
  docker exec -d $C_VLLM bash -lc "bash /workspace/nof_scripts/start_vllm_mooncake_nof.sh > /var/log/mooncake/vllm_stdout.log 2>&1"
  log "vllm 启动中（容器内 /var/log/mooncake/vllm_stdout.log）"
}

status(){
  log "containers"; docker ps --format '{{.Names}}\t{{.Status}}' | grep -E 'alikv-nof' || true
  log "ports"; ss -ltn 2>/dev/null | grep -E ":(17701|17702|17703|17779|17780|4420|8000)\b" || echo none
  log "nof procs"; ps -eo pid,args | grep -E 'nvmf_tgt|nof_register|mooncake_master|vllm serve' | grep -v grep | cut -c1-120 || true
  log "vllm /v1/models"; curl -s --max-time 5 -H "Authorization: Bearer ${VLLM_API_KEY:-local-token}" http://127.0.0.1:$VLLM_PORT/v1/models || echo "(未就绪)"
}

smoke_req(){
  log "推理请求"
  curl -s --max-time 60 http://127.0.0.1:$VLLM_PORT/v1/chat/completions \
    -H 'Content-Type: application/json' -H 'Authorization: Bearer local-token' \
    -d '{"model":"Qwen3-8B","messages":[{"role":"user","content":"say hi in one word"}],"max_tokens":8}' \
    | head -c 400; echo
  log "master nof 容量/占用指标"
  curl -s --max-time 5 "http://127.0.0.1:$NOF_METRICS/metrics" | grep -iE "master_nof_allocated_bytes|nof_segment_allocated_bytes|master_total_nof_capacity_bytes|master_mount_nof_segment_requests_total" | grep -v '^#' || true
  log "vllm store 操作指标（lookup/save）"
  curl -s --max-time 5 "http://127.0.0.1:$VLLM_PORT/metrics" | grep -E "mooncake_store_operation_time_seconds_count" || true
}

down(){
  for c in $C_VLLM $C_TARGET $C_MASTER $C_ETCD; do
    if docker ps -a --format '{{.Names}}' | grep -qx "$c"; then log "rm $c"; docker rm -f "$c" >/dev/null; fi
  done
}

case "${1:-}" in
  precheck) precheck;;
  up) precheck; [[ "$NOF_HA" == "1" ]] && up_etcd; up_master; up_target; up_vllm; status;;
  status) status;;
  vllm) up_vllm; status;;
  smoke) precheck; [[ "$NOF_HA" == "1" ]] && up_etcd; up_master; up_target; up_vllm; sleep 5; status; smoke_req;;
  down) down;;
  *) echo "用法: $0 {precheck|up|status|smoke|down}"; exit 2;;
esac
