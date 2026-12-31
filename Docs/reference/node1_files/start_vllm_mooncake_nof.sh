#!/bin/bash
# NoF vLLM（initiator）。对应同事的 start_vllm_mooncake_ub_force.sh，端口/环境换成 nof。
# 运行环境：codeagent-vllm 镜像（或任何带 vllm 的容器），且已安装 GDR 版 mooncake wheel，
#           需挂载 /opt/alikv（Services-Deployment-ali/nof）与 /opt/ali-template.json。
#
# 与 DRAM 版的关键差异：
#   - store 端点不是 50055，而是 etcd://<master>:17779（nof 用 etcd 做 master 发现 + metadata）
#   - 设备是 raw udmacXXX（或 bond bonding_dev），由 entry.sh 依据 urma_dev 自动选择并覆写 config.device_name
#   - 增加 MC_NOF_* initiator 环境
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/nof_env.sh"

export PATH=/usr/local/cuda/bin:$PATH
export LD_LIBRARY_PATH=/usr/local/lib64:/usr/local/lib:/usr/local/cuda/lib64:${LD_LIBRARY_PATH:-}

# 由 entry.sh 依据 /opt/ali-template.json 生成，并覆写 device_name=URMA_DEVICE
export MOONCAKE_CONFIG_PATH=/tmp/mooncake_config.json
[[ -f /opt/ali-template.json ]] || { echo "缺少 /opt/ali-template.json（store 模板），请由宿主挂载" >&2; exit 1; }

# cluster.json -> nof.initiator_env
export MC_NOF_SUBMIT_CHUNK_BYTES=8388608
export MC_NOF_INFLIGHT_BYTES_LIMIT=104857600
export MC_NOF_WORKERS=8
export MC_NOF_QPAIRS_PER_SEGMENT=4
export MC_NOF_WHOLE_POOL_REGISTER=1
export MC_VSEGMENT_CREATE_RETRY_TIMEOUT_MS=5000
# v8 requester 档
export MC_RPC_TIMEOUT_MS=30000
export MC_RPC_CONNECT_TIMEOUT_MS=30000
export MC_YLT_RPC_POOL_MAX_CONNECTION=24
export MC_YLT_RPC_POOL_WARMUP_CONNECTIONS=24
export MC_YLT_RPC_POOL_SHORT_IDLE_TIMEOUT_MS=10000000
export MC_URMA_LOG_REDIRECT=1
export MC_STORE_WARMUP=1
# GPU Direct：默认 gdr-peermem；若机器/卡不支持（如 GeForce 不支持 nvidia_p2p_get_pages），
# 可设 MC_UB_GPU_MODE=staging 退化为 CPU staging（多一次拷贝，但 KV 仍可落 NoF）。
export MC_UB_GPU_MODE=${MC_UB_GPU_MODE:-gdr-peermem}
if [[ "$MC_UB_GPU_MODE" == "gdr-peermem" ]]; then
  export MC_UB_TRANSPORT_CPU_STAGING=${MC_UB_TRANSPORT_CPU_STAGING:-0}
else
  export MC_UB_TRANSPORT_CPU_STAGING=${MC_UB_TRANSPORT_CPU_STAGING:-1}
fi
export MC_UB_STAGING_POOL_SIZE=${MC_UB_STAGING_POOL_SIZE:-8589934592}
export MC_YLT_RPC_POOL_IDLE_TIMEOUT_MS=604800000
export MC_YLT_RPC_POOL_SHORT_IDLE_TIMEOUT_MS=5000
if [[ "${MC_NOF_VSEGMENT}" != "1" ]]; then
  export MC_MEM_REPLICA_NUM=0
  export MC_NOF_REPLICA_NUM=1
fi
export VLLM_API_KEY=${VLLM_API_KEY:-local-token}

MODEL_PATH=${MODEL_PATH:-/workspace/share/Qwen3-8B}
PORT=${PORT:-8000}
GPU_MEM_UTIL=${GPU_MEM_UTIL:-0.9}
MAX_MODEL_LEN=${MAX_MODEL_LEN:-28000}   # 30000 在 24GB 卡 + 0.9 util 下 KV cache 不够（需 4.12GiB）
[[ -d "$MODEL_PATH" ]] || { echo "模型路径不存在: $MODEL_PATH" >&2; exit 1; }

# spdiag 的共享内存 perf manager 仅用于性能统计；连不上只会打 ERROR，不影响 store 初始化。
# 仍尝试启动，保证有性能数据可看。
if command -v spdiag >/dev/null 2>&1; then
  spdiag start >/dev/null 2>&1 || true
fi

# entry.sh initiator 会：source urma.sh -> export_urma_device/export_nof_urma_env
#   -> 由模板重写 MOONCAKE_CONFIG_PATH -> exec vllm ... --api-key $VLLM_API_KEY
exec bash /opt/alikv/entry.sh initiator \
  vllm serve "$MODEL_PATH" \
    --host 0.0.0.0 --port "$PORT" --served-model-name Qwen3-8B --dtype auto \
    --tensor-parallel-size 1 --enable-prefix-caching \
    --gpu-memory-utilization "$GPU_MEM_UTIL" --max-model-len "$MAX_MODEL_LEN" \
    --enable-auto-tool-choice --tool-call-parser hermes --trust-remote-code \
    --logits-processors kvcache_trace.force_tokens:ForcedSequenceLogitsProcessor \
    --kv-transfer-config '{"kv_connector":"MooncakeStoreConnector","kv_role":"kv_both","kv_connector_extra_config":{"mooncake_config_path":"/tmp/mooncake_config.json","save_decode_cache":true,"cache_prefix":"swe-smith-forced-v1","enable_cross_layers_blocks":true}}'
