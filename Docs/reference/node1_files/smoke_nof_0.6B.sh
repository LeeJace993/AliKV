#!/bin/bash
# =============================================================================
# NoF 低显存冒烟（node1，Qwen3-0.6B，与同事共卡不打架）
#
# 与 smoke_nof.sh 的差异（其余链路 master/target/vllm 完全一致）：
#   - MODEL = /home/w00921547/share/Qwen3-0.6B（权重 ~1.2GB）
#   - GPU_MEM_UTIL 默认 0.15（约 3.7GiB 上限，实测总占用 ~2GB）
#   - MAX_MODEL_LEN 默认 8192
#   - vllm 容器额外挂载 /home/w00921547/share（Qwen3-0.6B 所在目录）
#   - served-model-name = Qwen3-0.6B
#
# 场景：4090D 24GB 被同事的 vllm（Qwen3-8B, ~22GB）占用时，本脚本仍可冒烟
#       NoF 链路（master/target/vllm + GDR save_put），互不干扰。
#
# 用法（在 node1 宿主上）：
#   bash smoke_nof_0.6B.sh vllm     # 只起 vllm（复用已在跑的 master/target）
#   bash smoke_nof_0.6B.sh up       # 起 master/target/vllm 全栈
#   bash smoke_nof_0.6B.sh status   # 状态
#   bash smoke_nof_0.6B.sh smoke    # 起 + 发一次推理 + 查指标
#   bash smoke_nof_0.6B.sh down     # 删 master/target/vllm（不含同事容器）
#
# 环境变量（均可覆盖）：
#   GPU_MEM_UTIL   默认 0.15
#   MAX_MODEL_LEN  默认 8192
#   MC_UB_GPU_MODE 默认 gdr-peermem（不支持时可设 staging）
# =============================================================================
set -euo pipefail

export GPU_MEM_UTIL=${GPU_MEM_UTIL:-0.15}
export MAX_MODEL_LEN=${MAX_MODEL_LEN:-8192}
export MODEL_PATH_OVERRIDE=${MODEL_PATH_OVERRIDE:-/workspace/share/Qwen3-0.6B}
export SERVED_MODEL_NAME=${SERVED_MODEL_NAME:-Qwen3-0.6B}
# Qwen3-0.6B 所在宿主目录（w00921547 的 share，非 smoke_nof.sh 用的 w50061600）
export SMALL_SHARE=${SMALL_SHARE:-/home/w00921547/share}

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# 复用原 smoke_nof.sh（已打过 GPU_MEM_UTIL/MAX_MODEL_LEN 透传补丁）
BASE="$HERE/smoke_nof.sh"

# 临时覆盖 start_vllm_mooncake_nof.sh 的 MODEL/served-model-name：
# 原脚本读取 MODEL_PATH/served-model-name 硬编码 Qwen3-8B/28000，
# 这里生成一份 0.6B 版启动脚本，放同目录供容器内挂载复用。
make_vllm_start_06b(){
  local src="$HERE/start_vllm_mooncake_nof.sh"
  local dst="$HERE/start_vllm_mooncake_nof_0.6B.sh"
  sed -e "s|MODEL_PATH=\${MODEL_PATH:-/workspace/share/Qwen3-8B}|MODEL_PATH=\${MODEL_PATH:-$MODEL_PATH_OVERRIDE}|" \
      -e "s|--served-model-name Qwen3-8B|--served-model-name $SERVED_MODEL_NAME|" \
      "$src" > "$dst"
  echo "$dst"
}

# 包装 up_vllm：先造 0.6B 启动脚本 + 让 smoke_nof.sh up_vllm 使用它
# smoke_nof.sh 的 up_vllm 挂载 NOF_SCRIPTS 整目录,容器内路径固定
# /workspace/nof_scripts/start_vllm_mooncake_nof.sh —— 用 0.6B 版覆盖该文件名,
# 再调用原 up_vllm 流程。为不动原文件,采用 NOF_SCRIPTS 指向临时目录方案。
run_with_06b_scripts(){
  local tmp=$(mktemp -d /tmp/nof_scripts_06b.XXXX)
  cp "$HERE"/*.sh "$tmp/" 2>/dev/null || true
  make_vllm_start_06b > /dev/null
  cp "$HERE/start_vllm_mooncake_nof_0.6B.sh" "$tmp/start_vllm_mooncake_nof.sh"
  cp "$HERE/../nof_scripts/nof_env.sh" "$tmp/nof_env.sh" 2>/dev/null || cp /home/yin/nof_scripts/nof_env.sh "$tmp/nof_env.sh"
  NOF_SCRIPTS="$tmp" SHARE="$SMALL_SHARE" bash "$BASE" "$@"
  rm -rf "$tmp"
}

case "${1:-}" in
  vllm)   run_with_06b_scripts vllm;;
  up)     run_with_06b_scripts up;;
  smoke)  run_with_06b_scripts smoke;;
  status) bash "$BASE" status;;
  down)   bash "$BASE" down;;
  *) echo "用法: $0 {vllm|up|status|smoke|down}"; exit 2;;
esac
