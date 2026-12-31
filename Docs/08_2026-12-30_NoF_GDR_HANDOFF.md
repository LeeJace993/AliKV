# AliKV NoF 冒烟 · 完整现场交接（2026-12-30）

> 面向：接手的 agent / 工程师。
> 只读复核：2026-12-30 10:27–11:40 CST，node1 = 141.61.84.245。
> 【实测】= 本次 SSH 直接看到；【历史】= 日志/文档/对话推断。
> **配套源码已拷回本地**：`reference/node1_files/`（脚本）、`reference/connector_src/`（connector 5 个 py）。

---

## 0. 一句话现状

单机 NoF 链路（master → nvmf target → vLLM）**控制面与读路径全通**，KV 写 NoF（`save_put`）仍失败。

### ✅ 最新进展（2026-12-30 14:27 实测，**GDR 已打通**）

**`nvidia_p2p_get_pages` 首次返回 success（历史第一次）。**

```
完整演进：
  09:44  无 hook            →  ret=-22 (EINVAL)     GeForce 不发 REGISTER_VIDMEM
  13:40  三件套注入          →  REGISTER_VIDMEM status=0x0 × 62  ✅ hook 生效
                             但最后 1.26GiB 整段 ret=-12 (ENOMEM)  BAR1 256MB
  14:23  BAR1 → 32G（免重启） →  ★ get_pages success, entries=73800
                                 Registered KV caches: num_blocks=2050
                                 推理 200 OK
```

| 环节 | 状态 | 证据（14:27） |
|---|---|---|
| `libgdr_geforce_hook.so` LD_PRELOAD | ✅ | `hook=4` |
| `--enable-cumem-allocator` + `expandable_segments` | ✅ | `smoke_nof_0.6B.sh` 自动注入 |
| KV cache 注册 | ✅ **152 次 `REGISTER_VIDMEM status=0x0`** | 无 `register_buffer failed` |
| **`nvidia_p2p_get_pages`** | ✅ **success** | `[17267] entries=73800` |
| **BAR1** | ✅ **32G** | `Region 1: size=32G` |
| HBM | ✅ 10251 MHz / P2 | 已锁频 |
| 推理 | ✅ 200 OK | Qwen3-8B |

**时间线决定性对比**：3 次 failed 全在 BAR1 扩容前（12638/13615/14632），
1 次 success 在扩容后（17267）。

### 🔲 唯一待确认（不阻塞 GDR）

`master_nof_allocated_bytes` 仍为 0，`KV Transfer metrics` 行未打印。
GDR 本身已通（注册成功），需查：
- 该指标是否 lazy（首次 PutStart 后才出现）
- `bdev=null` 后端是否统计分配
- `cache_prefix` 是否短路了 save_put

排查见 `node1/GDR_现状与缺口.md` §4.3。

### 📌 历史修正记录（务必读，避免重踩）

1. **11:57**："驱动是官方原版"只对了一半 → 真正缺的是 hook 没注入。
2. **14:13**：hook 注入后 `-22` 消失，阻塞变为 **BAR1 空间**（`-12`）。
3. **14:27**：BAR1 扩到 32G → **p2p success**，GDR 打通。
4. 关键教训：**只加 hook 不够**，必须同时 `--enable-cumem-allocator` +
   `expandable_segments:True`，否则 KV cache 走传统 cudaMalloc，hook 拦不到。

> 详见 `D:\0_Projects\5_Mooncake\doc\9.Ali_Test\node1\GDR_现状与缺口.md`、
> `09_2026-12-30_GDR_HOOK_FIX_REPORT.md`、`10_2026-12-30_GDR_SMOKE_STATUS.md`。

---

## 1. 任务目标

复现 Ali 集群「vLLM 经 Mooncake 走 **NoF（NVMe-over-URMA）** 做 KV Cache 持久化 → SWE 回放 → Prometheus/Grafana 观测」。

- **最终目标**：两节点 `nof-2node`（node1 vLLM + 回放 + 监控；node3 etcd + Master + 7 块裸盘 target），或四节点 `nof-vsegment-4node`。
- **当前阶段**：node1 单机 `bdev=null` 功能冒烟，先打通控制链路 + KV 读写，再上真盘。

### 1.1 拓扑

```
┌───────────────────────── node1 141.61.84.245 ─────────────────────────┐
│  alikv-nof-master   mooncake_master  rpc=17701 metrics=17702 cvm=17703  │
│                     (NOF_HA=0) 内置 HTTP metadata server :8080          │
│  alikv-nof-target   nvmf_tgt(SPDK/URMA) :4420 + nof_register            │
│                     BDEV_MODE=null → 1 TiB 空后端, nsid=1               │
│                     URMA raw dev = udmac1d1e2                           │
│  alikv-nof-vllm     vLLM Qwen3-8B :8000                                 │
│                     MooncakeStoreConnector (kv_both)                    │
│                     KV 在 RTX 4090D 显存 → 需 GPU 注册才能写 NoF        │
└────────────────────────────────────────────────────────────────────────┘
        │ 全部 --network host, 同一节点, 走本机 URMA
        ▼
   NoF 写路径: vLLM KV(显存) ──peer-memory(nvidia_p2p_get_pages)──> URMA seg
```

---

## 2. 当前进度总览

| 子链路 | 状态 | 证据 |
|---|---|---|
| master（非 HA + HTTP metadata 8080） | ✅ | 【实测】`master_total_nof_capacity_bytes=1099511627776` |
| nvmf target（null bdev, `udmac1d1e2`, nsid=1） | ✅ | 【实测】`nof_segment_allocated_bytes{...ns:1} 0` |
| vLLM `/v1/models` + 推理 | ✅ | 【实测】Qwen3-8B, `max_model_len=28000` |
| KV `lookup_exists` / `save_exists` | ✅ | 【实测】10:11 `failed_keys=0` |
| **KV `save_put`** | ❌ | 【实测】10:11 `save_put_failed_keys=1` + TRANSFER_FAIL |
| **GPU Direct（gdr-peermem）** | ❌ | 【实测】`nvidia_p2p_get_pages ret=-22` |
| 官方两节点 `nof-2node` | ❌ | 【历史】两次 precheck 失败 |

**`master_nof_allocated_bytes=0` → NoF 上一个字节都没落盘。**

---

## 3. 容器运行环境（真实参数）【实测】

### 3.1 镜像

| 用途 | 镜像 | 说明 |
|---|---|---|
| runtime | `mooncake-runtime-nof-vsegment:202612221419.a09e1bd0c` | 含 `/home/Mooncake/outputs/bin/{mooncake_master,nof_register}`、`/home/mooncake/spdk`、etcd |
| vllm | `codeagent-vllm:latest`（= v1.2, `d652fad06e4a`） | 带 `kvcache_trace`；**v1.1 没有** |
| GDR wheel | `/home/yin/Mooncake_Embeddings/builds/wheel-out-cudaon/mooncake_transfer_engine-0.3.12.post1-cp311-cp311-manylinux_2_38_aarch64.whl` | 每次起 vllm 时 pip 装进去 |

### 3.2 容器创建命令（`smoke_nof.sh` 实际执行）

```bash
# ---- master ----
docker run -d --name alikv-nof-master --network host --privileged --ulimit memlock=-1:-1 \
  -v /dev:/dev -v "$RUN/master-log:/var/log/mooncake" \
  -v "$NOF_LIB:/opt/alikv:ro" -v "$NOF_SCRIPTS:/workspace/nof_scripts:ro" \
  -e NODE_IP=... -e NOF_MASTER_HOST=... -e urma_dev=raw -e URMA_DEVICE=udmac1d1e2 \
  -e BDEV_MODE=null -e SSD_COUNT=1 -e CLUSTER_TAG=smoke -e NOF_HA=0 -e NOF_HTTP_META=8080 \
  --entrypoint bash "$RUNTIME_IMAGE" -lc "bash /workspace/nof_scripts/run_master_nof.sh"

# ---- target ----
docker run -d --name alikv-nof-target --network host --privileged --ulimit memlock=-1:-1 \
  -v /dev:/dev --mount type=bind,src=/mnt/hugepages,dst=/dev/hugepages \
  -v "$RUN/target-log:/var/log/mooncake" \
  -v "$NOF_LIB:/opt/alikv:ro" -v "$NOF_SCRIPTS:/workspace/nof_scripts:ro" \
  $(common_env) \
  --entrypoint bash "$RUNTIME_IMAGE" -lc "bash /workspace/nof_scripts/run_target_nof.sh"

# ---- vllm（关键）----
docker run -d --name alikv-nof-vllm --network host --privileged --ulimit memlock=-1:-1 \
  --gpus all --shm-size=8g \
  -v /dev:/dev -v /usr/local/cuda-12.9:/usr/local/cuda:ro \
  -v /home/w50061600/share:/workspace/share:ro \
  -v /home/yin/docker-share/umdk-urma-gdr-prefix:/opt/umdk-gdr:ro \
  -v "$RUN/vllm-log:/var/log/mooncake" \
  -v "$RUN/vllm/ali-template.json:/opt/ali-template.json:ro" \
  -v "$NOF_LIB:/opt/alikv:ro" -v "$NOF_SCRIPTS:/workspace/nof_scripts:ro" \
  -e VLLM_API_KEY=local-token -e GPU_MEM_UTIL=0.9 -e MAX_MODEL_LEN=28000 \
  -e MC_UB_GPU_MODE=gdr-peermem \
  -e ALI_LIB_PREFIX=/opt/umdk-gdr/lib64:/opt/umdk-gdr/lib64/urma \
  $(common_env) \
  --entrypoint bash "$VLLM_IMAGE" -lc "sleep infinity"
# 然后：pip install GDR wheel → inject_gdr_libs() → 后台起 start_vllm_mooncake_nof.sh
```

**环境变量清单**（vllm 容器实测）：

```
URMA_DEVICE=udmac1d1e2  urma_dev=raw  SSD_COUNT=1  CLUSTER_TAG=smoke
MC_UB_GPU_MODE=gdr-peermem
ALI_LIB_PREFIX=/opt/umdk-gdr/lib64:/opt/umdk-gdr/lib64/urma
NOF_MASTER_HOST=141.61.84.245  BDEV_MODE=null  NOF_HA=0  NOF_HTTP_META=8080
VLLM_API_KEY=local-token  NODE_IP=141.61.84.245
```

### 3.3 端口表

| 端口 | 用途 |
|---|---|
| 17701 | master RPC |
| 17702 | master metrics |
| 17703 | master CVM http |
| 17779 / 17780 | etcd client / peer（仅 `NOF_HA=1`） |
| 8080 | master 内置 HTTP metadata（`NOF_HA=0` 必需） |
| 4420 | nvmf target (URMA) |
| 8000 | vLLM |

---

## 4. 编译代码与构建记录【实测】

### 4.1 Mooncake GDR 版编译（`RUNBOOK.md` §2，已执行过）

```bash
cd /home/yin/Mooncake_Embeddings/src/mooncake-vesegment
nohup env \
  WORK_ROOT=/home/yin \
  SRC_ROOT=/home/yin/Mooncake_Embeddings/src/mooncake-vesegment \
  BUILD_DIR=/home/yin/Mooncake_Embeddings/builds/mooncake-904ac319-cudaon \
  INSTALL_PREFIX=/home/yin/mooncake-cudaon-install \
  UMDK_PREFIX=/home/yin/docker-share/umdk-urma-gdr-prefix \
  URMA_ROOT=/home/yin/docker-share/umdk-urma-gdr-prefix/include/ub/umdk/urma \
  NOF_GPU_DIRECT=ON USE_CUDA_FLAG=ON PROXY_MODE=off JOBS=96 \
  bash docs/build_mooncake_930.sh > /home/yin/Mooncake_Embeddings/builds/build-cudaon.log 2>&1 &
```

**实际 CMake 参数**（从 build log 提取，确认 GDR 编译开关正确）：

```
-DUSE_UB=ON -DUSE_NOF=ON -DUSE_NOF_URMA=ON -DUSE_NOF_GPU_DIRECT=ON -DUSE_CUDA=ON
-DUSE_URING=ON -DUSE_HTTP=ON
-DUSE_ETCD=OFF -DSTORE_USE_ETCD=OFF          ← 关键！导致只能走 NOF_HA=0
-DWITH_TE=ON -DWITH_STORE=ON -DMOONCAKE_ENABLE_SPDIAG=ON
-DURMA_ROOT=/home/yin/docker-share/umdk-urma-gdr-prefix/include/ub/umdk/urma
```

构建日志关键行：
```
-- USE_NOF_GPU_DIRECT=ON, NoF GPU Direct enabled
-- Performing Test HAVE_URMA_SEG_CFG_IS_GPU_SEG - Success
-- URMA headers expose urma_seg_cfg_t::is_gpu_seg; gdr-peermem enabled
-- Found CUDAToolkit: /usr/local/cuda-12.9/include
```

### 4.2 打 wheel（`RUNBOOK.md` §3）

```bash
cd /home/yin/Mooncake_Embeddings/src/mooncake-vesegment
nohup env \
  PYTHON_VERSION=3.11 \
  OUTPUT_DIR=/home/yin/Mooncake_Embeddings/builds/wheel-out-cudaon \
  BUILD_DIR=/home/yin/Mooncake_Embeddings/builds/mooncake-904ac319-cudaon \
  LD_LIBRARY_PATH=/home/yin/docker-share/umdk-urma-gdr-prefix/lib64:/home/yin/docker-share/umdk-urma-gdr-prefix/lib64/urma:/usr/local/lib:/usr/local/cuda-12.9/lib64 \
  http_proxy=http://141.1.148.52:3128 https_proxy=http://141.1.148.52:3128 \
  bash scripts/build_wheel_nof.sh > /home/yin/Mooncake_Embeddings/builds/wheel-cudaon.log 2>&1 &
```
> 必须带代理，否则 `python -m build` 隔离环境装不上 setuptools。
> 产物：`wheel-out-cudaon/mooncake_transfer_engine-0.3.12.post1-cp311-cp311-manylinux_2_38_aarch64.whl`（313 MB）

### 4.3 GDR liburma 注入（`smoke_nof.sh: inject_gdr_libs`）

```bash
gdr=/home/yin/docker-share/umdk-urma-gdr-prefix
docker cp $gdr/lib64/liburma.so.0.0.3 $C_VLLM:/usr/lib64/liburma.so.0.0.3
docker exec $C_VLLM bash -lc "ln -sf liburma.so.0.0.3 /usr/lib64/liburma.so.0; \
                              ln -sf liburma.so.0 /usr/lib64/liburma.so; mkdir -p /usr/lib64/urma"
docker cp $gdr/lib64/urma/. $C_VLLM:/usr/lib64/urma/
# 再补 libaio.so.1 / libbsd.so.0 / libfuse3.so.3
```

---

## 5. 执行脚本全文（`/home/yin/nof_scripts/`，已拷到 `reference/node1_files/`）

| 文件 | 行数 | 作用 |
|---|---|---|
| `nof_env.sh` | ~80 | 公共端口/env，被其余脚本 source |
| `run_etcd_nof.sh` | ~18 | etcd（仅 `NOF_HA=1`） |
| `run_master_nof.sh` | ~50 | master；非 HA 时自动开 HTTP metadata |
| `run_target_nof.sh` | ~55 | nvmf_tgt + nof_register |
| `start_vllm_mooncake_nof.sh` | ~75 | vLLM + MooncakeStoreConnector |
| `smoke_nof.sh` | ~212 | 宿主编排 `precheck/up/status/vllm/smoke/down` |
| `/opt/alikv/entry.sh` | 34 | 容器统一入口：选 URMA 设备 → 生成 config → exec |
| `/opt/alikv/urma.sh` | ~90 | `export_urma_device` / `export_nof_urma_env` |
| `/opt/alikv/target.sh` | ~470 | SPDK target 详细编排（含 bdev=null/nvme、VFIO） |

### 5.1 `nof_env.sh`（核心片段）

```bash
export NOF_RPC=17701 NOF_METRICS=17702 NOF_CVM=17703
export NOF_ETCD=17779 NOF_PEER=17780 NOF_TARGET=4420 NOF_HTTP_META=8080
export NOF_MASTER_HOST=141.61.84.245
export urma_dev=raw            # raw=udmacXXX, bond=bonding_dev_0
export URMA_DEVICE=auto        # auto = 自动选 ACTIVE 且带 EID
export BDEV_MODE=null          # null=冒烟, nvme=真盘
export NOF_VSEGMENT=0
export MC_LOG_ENABLE=on MC_LOG_DIR=/var/log/mooncake
export SPDK_URMA_CAPSULE_TRANSPORT=urma SPDK_URMA_MAX_IO_SIZE=8388608

export NOF_HA=0                # ★ 我们的 wheel 是 USE_ETCD=OFF
if [[ "$NOF_HA" == "1" ]]; then
  export NOF_STORE_ENDPOINT="etcd://${NOF_MASTER_HOST}:${NOF_ETCD}"
  export NOF_METADATA_SERVER="$NOF_STORE_ENDPOINT"
else
  export NOF_STORE_ENDPOINT="${NOF_MASTER_HOST}:${NOF_RPC}"
  export NOF_METADATA_SERVER="http://${NOF_MASTER_HOST}:${NOF_HTTP_META}/metadata"
fi
```

### 5.2 `run_master_nof.sh`（master 参数）

```bash
MASTER_ARGS=(
  --default_kv_lease_ttl=300000 --default_kv_soft_pin_ttl=300000
  --metrics_port=17702 --rpc_port=17701 --rpc_address=141.61.84.245
  --enable_offload=false --enable_snapshot=false --enable_snapshot_restore=false
  --cluster_id=alikv_smoke --submaster_count=1 --cvm_http_port=17703
  --cvm_segments_vsegment_exclusive=false --vsegment_auto_plan=false
  --io_pattern_cold_eviction=false --io_pattern_tier_down_bytes_per_cycle=0
  --io_pattern_admission_frequency_threshold=1
)
# NOF_HA=0 分支：
MASTER_ARGS+=(--enable_ha=false --enable_oplog=false
              --enable_http_metadata_server=true
              --http_metadata_server_port=8080
              --http_metadata_server_host=141.61.84.245)
exec bash /opt/alikv/entry.sh master /home/Mooncake/outputs/bin/mooncake_master "${MASTER_ARGS[@]}"
```

### 5.3 `run_target_nof.sh`（target 关键 env）

```bash
export MASTER_ENDPOINT="141.61.84.245:17701"
export NOF_TARGET_PORT=4420
export NOF_TARGET_NQN="nqn.2026-01.io.spdk:alikv-smoke-<hostname>"
export NOF_SKIP_VFIO_RESTORE=1
export NOF_REACTOR_COUNT=6
export NOF_IOBUF_LARGE_BUFSIZE=1048576  NOF_IOBUF_LARGE_COUNT=2048
export NOF_WRITE_ACK_POLICY=backend_complete
export NOF_MAX_PENDING_WRITES=1024  NOF_MAX_DIRTY_AGE_US=1000000
export NOF_READ_CACHE_ENABLED=0  NOF_READ_CACHE_MIB=0
exec bash /opt/alikv/target.sh
```

### 5.4 `start_vllm_mooncake_nof.sh`（最关键的 vLLM 启动）

```bash
# NoF initiator env（cluster.json -> nof.initiator_env）
export MC_NOF_SUBMIT_CHUNK_BYTES=8388608
export MC_NOF_INFLIGHT_BYTES_LIMIT=104857600
export MC_NOF_WORKERS=8
export MC_NOF_QPAIRS_PER_SEGMENT=4
export MC_NOF_WHOLE_POOL_REGISTER=1      # ★ 整池注册 → 一次性 4.3GB 显存注册
export MC_STORE_WARMUP=1

# ★ GPU Direct 三条件
export MC_UB_GPU_MODE=${MC_UB_GPU_MODE:-gdr-peermem}
[[ "$MC_UB_GPU_MODE" == "gdr-peermem" ]] \
  && export MC_UB_TRANSPORT_CPU_STAGING=0 \
  || export MC_UB_TRANSPORT_CPU_STAGING=1
export MC_UB_STAGING_POOL_SIZE=8589934592

# 非 VSegment 时：
export MC_MEM_REPLICA_NUM=0 MC_NOF_REPLICA_NUM=1

MODEL_PATH=/workspace/share/Qwen3-8B  PORT=8000
GPU_MEM_UTIL=0.9  MAX_MODEL_LEN=28000   # 30000 在 24GB 卡上 KV cache 不够（需 4.12GiB，仅 4.01 可用）

exec bash /opt/alikv/entry.sh initiator \
  vllm serve "$MODEL_PATH" \
    --host 0.0.0.0 --port $PORT --served-model-name Qwen3-8B --dtype auto \
    --tensor-parallel-size 1 --enable-prefix-caching \
    --gpu-memory-utilization 0.9 --max-model-len 28000 \
    --enable-auto-tool-choice --tool-call-parser hermes --trust-remote-code \
    --logits-processors kvcache_trace.force_tokens:ForcedSequenceLogitsProcessor \
    --kv-transfer-config '{"kv_connector":"MooncakeStoreConnector","kv_role":"kv_both",
      "kv_connector_extra_config":{
        "mooncake_config_path":"/tmp/mooncake_config.json",
        "save_decode_cache":true,
        "cache_prefix":"swe-smith-forced-v1",
        "enable_cross_layers_blocks":true}}'
```

> ⚠️ `enable_cross_layers_blocks:true` 是必须的。缺了会报 `INVALID_PARAMS (NoF transfer requires contiguous slices)`。

### 5.5 `entry.sh`（容器统一入口）

```bash
role=$1; shift
export LD_LIBRARY_PATH="/home/Mooncake/outputs/lib:/usr/lib64/urma:${ALI_LIB_PREFIX:-}:${LD_LIBRARY_PATH:-}"
source /opt/alikv/urma.sh
export_urma_device        # 从 urma_admin 选 ACTIVE+EID 设备
export_nof_urma_env       # 导出 SPDK/URMA 参数
if [[ "$role" == master ]]; then exec "$@"; fi
# initiator：用模板生成 /tmp/mooncake_config.json，覆写 device_name
python3 - <<'PY'
cfg = json.loads(Path("/opt/ali-template.json").read_text())
cfg["device_name"] = os.environ["URMA_DEVICE"]
Path(os.environ["MOONCAKE_CONFIG_PATH"]).write_text(json.dumps(cfg, indent=2))
Path("/var/log/mooncake/mooncake-effective.json").write_text(json.dumps(cfg, indent=2))
PY
exec "$@" --api-key "$VLLM_API_KEY"
```

### 5.6 `urma.sh` 的设备选择逻辑

```bash
export_urma_device() {
  case "${urma_dev:-bond}" in
    bond) pattern='^bonding_dev_[0-9]+$' ;;
    raw)  pattern='^udma[A-Za-z0-9_.-]+$' ;;
  esac
  devices="$(urma_admin show --all)"
  # 只接受 ACTIVE 且带 EID 的 6 字段行；空 EID 的 4 字段行即使 ACTIVE 也不能用
  candidates="$(awk -v pattern="$pattern" '
    NF==6 && $1~/^[0-9]+$/ && $2~pattern && $4~/^eid[0-9]+$/ &&
    $6=="ACTIVE" && $5~/:/ {print $2, substr($4,4)+0}' <<< "$devices" | sort -u)"
  ...
  export URMA_DEVICE="$selected" MC_EID_INDEX="$eid_index"
}
export_nof_urma_env() {
  case "${urma_dev:-bond}" in
    bond) enabled=on; balance=1; export MC_URMA_SET_BONDING_MODE=on MC_UB_NUMA_NODES=0 ;;
    raw)  unset MC_UB_NUMA_NODES ;;
  esac
  export MC_URMA_BONDING_MULTIPATH_ENABLE="$enabled"
  export MC_URMA_TRANS_MODE=RM SPDK_URMA_TRANS_MODE=RM
  export SPDK_URMA_DEV_NAME="$URMA_DEVICE" SPDK_URMA_EID_INDEX="$MC_EID_INDEX"
  export SPDK_URMA_BONDING_BALANCE="$balance" SPDK_URMA_ACTIVE_PORT=-1
}
```

### 5.7 `smoke_nof.sh` 关键函数

```bash
# precheck：查端口空闲 / URMA 设备 / hugepages≥1536 / 镜像 / wheel
# up：master → target → vllm（etcd 仅 NOF_HA=1）
# down：只删 alikv-nof-{etcd,master,target,vllm}，不碰他人容器

up_vllm() {
  docker run -d ... --gpus all ... -e MC_UB_GPU_MODE=${MC_UB_GPU_MODE:-gdr-peermem} ...
  docker cp "$WHEEL" "$C_VLLM:/tmp/$(basename $WHEEL)"
  docker exec $C_VLLM pip3 install --force-reinstall --no-deps --no-index /tmp/xxx.whl
  inject_gdr_libs
  docker exec -d $C_VLLM bash -lc "bash /workspace/nof_scripts/start_vllm_mooncake_nof.sh \
                                    > /var/log/mooncake/vllm_stdout.log 2>&1"
}
```

---

## 6. Connector 源码（vLLM 内置 `MooncakeStoreConnector`）【实测】

**位置**（镜像内，不在宿主机）：
```
/usr/local/lib64/python3.11/site-packages/vllm/distributed/kv_transfer/kv_connector/v1/mooncake/store/
```

| 文件 | 行数 | 职责 |
|---|---|---|
| `connector.py` | 346 | `MooncakeStoreConnector` 门面，转发 scheduler / worker |
| `scheduler.py` | 402 | `MooncakeStoreScheduler`：lookup 命中判断、块分配 |
| **`worker.py`** | **1736** | **`MooncakeStoreWorker` + 收发线程，GPU 注册与 save_put 都在这里** |
| `data.py` | 406 | key 构造（`PoolKey`/`ChunkedTokenDatabase`）、块地址计算 |
| `coordinator.py` | 367 | `coord`：chunk/lcm 边界、`store_mask` |
| `metrics.py` | 189 | `KV Transfer metrics` 打点 |
| `protocol.py` | 39 | 控制消息协议 |

> 已全部拷回 `reference/connector_src/`。注意：`mooncake/mooncake_connector_v1.py` 是**另一套 PD 分离 connector**，我们没用它。

### 6.1 `connector.py`：入口与 `prefer_cross_layer_blocks`

```python
class MooncakeStoreConnector(KVConnectorBase_V1, SupportsHMA):
    @property
    def prefer_cross_layer_blocks(self) -> bool:
        extra_config = self._kv_transfer_config.kv_connector_extra_config
        return str(extra_config.get("enable_cross_layers_blocks", "False")).lower() == "true"

    def __init__(self, vllm_config, role, kv_cache_config=None):
        super().__init__(...)
        self._validate_kv_cache_config(vllm_config, kv_cache_config)
        if role == KVConnectorRole.SCHEDULER:
            self.connector_scheduler = MooncakeStoreScheduler(vllm_config, kv_cache_config)
        else:
            self.connector_worker = MooncakeStoreWorker(vllm_config, kv_cache_config)
```

### 6.2 `worker.py::register_kv_caches` —— **-600 就出在这一行**

```python
def register_cross_layers_kv_caches(self, kv_cache: torch.Tensor) -> None:
    # 把跨层 unified tensor 包成单条 dict，让下面的 stride 逻辑算出单段
    self.register_kv_caches({"__cross_layer__": kv_cache})

def register_kv_caches(self, kv_caches):
    self.num_blocks = self.cache_config.num_gpu_blocks
    for value in kv_caches.values():
        cache = _repr_tensor(value)
        base_addr  = cache.untyped_storage().data_ptr()
        region_len = cache.untyped_storage().nbytes()

        ret = self.store.register_buffer(base_addr, region_len)   # ★ -600 从这返回
        if ret != 0:
            logger.error("register_buffer failed for addr %#x len %d: %d",
                         base_addr, region_len, ret)
        # 按 stride 判断 FlashAttn(2,blocks,...) 还是 FlashInfer(blocks 最外层)
        ...
    logger.info("Registered KV caches: num_groups=%d, num_segments=%d, num_blocks=%d", ...)
```

实测参数：`base_addr=0xffeb4ba00000`、`region_len=4300996608`（≈4.006 GiB，即 vLLM 整池 KV cache）。
`MC_NOF_WHOLE_POOL_REGISTER=1` 让它**一次性整池注册**，所以只要 GDR 不通就直接 -600。

### 6.3 `worker.py::KVCacheStoreSendingThread._handle_request` —— save_put 路径

```python
# 1) 去重：查已存在的 key
exists_states = self.store.batch_is_exist(keys)

# 2) 真正写盘：把 GPU 显存里的 KV 段直接提交给 store
res = self.store.batch_put_from_multi_buffers(keys, addrs, sizes, self.replicate_config)
failed = [i for i, v in enumerate(res) if v < 0]

self._record_operation(
    "save_put", put_start, len(keys),
    num_bytes=batch_bytes,
    status="partial_failure" if failed else "ok",
    num_failed_keys=len(failed),
)
if failed:
    logger.warning("batch_put failed: %d/%d keys failed (codes=%s, ...)", ...)
```

> `addrs` 就是 `6.2` 里注册的显存地址。注册失败 → `batch_put` 提交 I/O 时 `submit io fail ret=-2048` → `TRANSFER_FAIL`。
> 这就是 `KV Transfer metrics` 里 `save_put_failed_keys` 的来源（`metrics.py:103` 每周期打印）。

### 6.4 `data.py`：key 是怎么拼的

```python
class ChunkedTokenDatabase:
    def key_for(self, chunk_hash: BlockHash) -> str:
        return PoolKey.build_key_string(self._key_prefix, chunk_hash.hex())

# 实测一条 key：
# swe-smith-forced-v1@Qwen3-8B@tp_rank:0@pcp0@dcp0@pp_rank:0@group:0@<sha256>
```

### 6.5 实测日志（对应上面代码）

```
# worker.py: register_buffer
ERROR 12-30 09:45:42 register_buffer failed for addr 0xffeb4ba00000 len 4300996608: -600
INFO  Registered KV caches: num_groups=1, num_segments=1, num_blocks=1823

# 发送线程: batch_put
WARNING batch_put failed: 1/1 keys failed (codes={-800}, batch_bytes=2359296, num_keys=1),
        first_key=swe-smith-forced-v1@Qwen3-8B@tp_rank:0@...@b58bb6d3...

# metrics.py:103
KV Transfer metrics: lookup_exists_count=1 ... save_exists_count=1 ...
        save_put_count=1, save_put_total_bytes=2359296, save_put_failed_keys=1

# 内核态
udma_nv_p2p_bridge: nvidia_p2p_get_pages failed: va=0xffeb4ba00000 len=0x1005c0000 ret=-22 (EINVAL)
UDMA: IOMMU map failed, ret = -22
URMA|ubcore|ubcore_register_seg: [DRV] failed to register segment, dev name is udmac1d1e2
NoF CUDA provider export: cuMemGetHandleForAddressRange failed rc=801
submit io fail ret=-2048 chunk_blocks=576
```

---

## 7. 冒烟跑过什么、结果如何

### 7.1 昨晚 staging 版【历史】

| 时间 | 现象 | 结论 |
|---|---|---|
| 00:02/00:10 | `Invalid HA backend entry: etcd://` / `Unable to find metadata storage plugin etcd` | wheel `USE_ETCD=OFF` → 改 `NOF_HA=0` + 8080 |
| 00:47/00:53/01:22 | `pin segment failed` / `register seg failed errno=2048` | gdr-peermem 下 `RegistryDwords` 为空 → 显存注册失败 |
| 01:29 | `INVALID_PARAMS (contiguous slices)` | 缺 `enable_cross_layers_blocks:true`，已修 |
| **01:36 最终** | `save_put_count=2, failed_keys=2` | staging 能验推理 + lookup/save_exists，**save_put 必败** |

**为什么 staging 也不行**：`MC_UB_GPU_MODE=staging` 只改传输引擎，**NoF 存储路径仍要求显存 GPU 注册**。

### 7.2 今天 gdr-peermem 版【实测】

```
UbTransport GPU mode: gdr-peermem    ✅
is_gpu_seg=1 count: 1                ✅
register_buffer failed: -600         ❌
nvidia_p2p_get_pages ret=-22         ❌
save_put_failed_keys=1               ❌
```
`PeerMappingOverride=1` 已生效但**没解决问题**。

---

## 8. GDR 卡点根因（最重要）

### 8.1 排除项

| 猜测 | 结论 | 证据 |
|---|---|---|
| 地址/长度没对齐 | ❌ 排除 | `nv-p2p.c:420` 要求 64K；`0xffeb4ba00000/0x1005c0000` 与 `0xffeb4c0c0000/0x100000` **均 64K 对齐** |
| `PeerMappingOverride` 没生效 | ❌ 排除 | `RegistryDwords="PeerMappingOverride=1"`, `DmaRemapPeerMmio=1` |
| wheel 没带 USE_CUDA | ❌ 排除 | build log 有 `-DUSE_NOF_GPU_DIRECT=ON -DUSE_CUDA=ON`，且 `is_gpu_seg=1` 出现 |
| 长度太大 | ❌ 排除 | 1 MiB 区间同样 `-22` |

### 8.2 真因：当前 `nvidia.ko` 是官方原版

驱动是 **Open Kernel Module 575.64.05**，P2P 关键逻辑在预编译 `nv-kernel.o_binary`。GeForce 4090D 需要**源码补丁**，就在本机：

```
/home/tong/project_4090/nv_module_netlab/     ← "NVIDIA driver 575.64.05 with P2P for 4090 and 5090"
```

补丁核心（`git show 0a289520`，仅 3 行）：

```c
// src/nvidia/src/kernel/gpu/bif/kernel_bif.c:784
- pKernelBif->forceP2PType = NV_REG_STR_RM_FORCE_P2P_TYPE_BAR1P2P;
+ pKernelBif->forceP2PType = NV_REG_STR_RM_FORCE_P2P_TYPE_PCIEP2P;
- pKernelBif->pcieP2PType = NV_REG_STR_RM_PCIEP2P_TYPE_DEFAULT;
+ pKernelBif->pcieP2PType = NV_REG_STR_RM_PCIEP2P_TYPE_BAR1;

// src/nvidia/src/kernel/gpu/bus/kern_bus.c:194
- pKernelBus->staticBar1ForceType = NV_REG_STR_RM_FORCE_STATIC_BAR1_DEFAULT;
+ pKernelBus->staticBar1ForceType = NV_REG_STR_RM_FORCE_STATIC_BAR1_ENABLE;
```

**决定性证据**：

```
$ strings /home/tong/project_4090/nv_module_netlab/kernel-open/nvidia.ko | grep -c RmSysmemNoSnoop
2                                    ← netlab 补丁版
$ strings /lib/modules/6.6.0-gdr_e3cf/kernel/drivers/video/nvidia.ko | grep -c RmSysmemNoSnoop
0                                    ← 当前加载的是官方原版
```

md5：当前 `d32be83a…`(15.99MB) vs netlab `b5207ebf…`(30.47MB)。
`dkms status`：`6.6.0-gdr_e3cf … installed`（无 WARNING）；netlab 版只构建在 **另一个内核** `6.6.0-netlab_pcie_ub_compat+` 下。

### 8.3 前提：IOMMU

`/proc/cmdline`：`smmu.bypassdev=0x1000:0x17 smmu.bypassdev=0x1000:0x15`；`dmesg`：`iommu: Default domain type: Translated`。
netlab README 要求 **BIOS 关 IOMMU**。换驱动前需确认 GPU PCIe 是否被 bypass。

---

## 9. 官方两节点流程还差什么【实测】

| 阻塞项 | 现状 | 解法 |
|---|---|---|
| node1 缺 `alikv-vllm-nof:202612221419.a09e1bd0c` | ❌ | `python3 images/prepare.py --build`，或改 `cluster.json` 的 `nof.vllm_image` |
| node3 缺 `alikv-nof-runtime:*` | ❌ 只有 `codeagent-vllm:latest` | node1 构建 → `docker save` → node3 `docker load` |
| node1 显存 | ❌ 21515–22117 / 24564 MiB 占用 | `smoke_nof.sh down` 或协调独占 |
| node1 8000 | ❌ 被占 | 同上 |
| node3 `/mnt/hugepages` | ⚠️ precheck 报非 2M，但 **`/dev/hugepages` 实测 pagesize=2M、8192 页** | 预检配置 `nof.hugepages` 指到 `/dev/hugepages` |
| node3 盘 | ✅ 7 块 `nvme0n1..nvme6n1` 各 7681GB | 需确认可覆盖 |

---

## 10. 解决方案

### ✅ 步骤 1（已完成）：注入 GeForce GDR hook —— 已解决 `-22`

> **状态：2026-12-30 13:40 已完成并验证。** 见 `09_2026-12-30_GDR_HOOK_FIX_REPORT.md`。

GeForce 的 `libcuda` 从不发 `REGISTER_VIDMEM` → `nvidia_p2p_get_pages -22`。
hook 走 `NV50_THIRD_PARTY_P2P`（0x503c）替 CUDA 完成，**绕过** `get_pages`。

**实际生效的三件套**（`smoke_nof_0.6B.sh` 自动注入，见脚本 line 63-73）：

```bash
# 1) hook
export LD_PRELOAD=/workspace/nof_scripts/libgdr_geforce_hook.so:${LD_PRELOAD:-}
export GDR_GEFORCE_VERBOSE=1
# 2) KV cache 走 VMM（否则 hook 拦不到 cudaMalloc）
--enable-cumem-allocator
# 3) vLLM 强制要求与 2) 同时开
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
# 4) kv_buffer_size 降到 192MB 适配 256MB BAR1
"kv_buffer_size": 209715200
```

**⚠️ 缺一不可**：只加 hook 不启 `--enable-cumem-allocator` 时，vLLM 的 KV cache 仍走
传统 cudaMalloc（`0xfff...` 段），hook 拦不到，`-22` 不变。

验证结果：**62 次 `REGISTER_VIDMEM status=0x0`**，dmesg `-22` 归零。

---

### ✅ 步骤 2（已完成，14:23）：扩 BAR1 到 32G —— 解决 `-12 ENOMEM`

> **状态：2026-12-30 14:23 已完成，14:27 验证 p2p success。**

扩之前：`-12 ENOMEM  0x50800000 (1.26GiB) BAR1 只有 256MB 装不下`
扩之后：`✅ Region 1: size=32G` → `✅ get_pages success entries=73800`

**操作记录（免重启，`pci_unpreserve` 已生效）**：

```bash
# 0) 确认没有 GPU 进程占用（会 rmmod nvidia）
nvidia-smi --query-compute-apps=pid --format=csv,noheader     # 必须为空
docker rm -f alikv-nof-vllm                                    # 先停自己的 vllm

# 1) 卸 bridge + nvidia（绝不 rmmod udma！会挂死机器、断管理网）
rmmod udma_nv_p2p_bridge
rmmod nvidia_peermem nvidia_uvm nvidia_drm nvidia_modeset nvidia

# 2) resize BAR1 256M -> 32G
echo 0  > /sys/bus/pci/devices/0000:a5:00.0/resource1_resize
echo 15 > /sys/bus/pci/devices/0000:a5:00.0/resource1_resize
lspci -vv -s a5:00.0 | grep -A1 'Region 1'     # ✅ size=32G

# 3) 重载 nvidia + bridge
modprobe nvidia nvidia_uvm nvidia_drm nvidia_modeset nvidia_peermem
modprobe udma_nv_p2p_bridge
dmesg | grep 'GPU P2P ops registered'          # ✅ 有输出

# 4) 重打 HBM 锁频（重启/resize 后必做）
nvidia-smi -pm 1 && nvidia-smi -lmc 10501
nvidia-smi --query-gpu=clocks.mem,pstate --format=csv,noheader   # ✅ 10251, P2
```

失败分支：`echo 15` 报 `-524/ENOTSUPP` → `preserve_config` 被重置，重跑 `insmod pci_unpreserve.ko`；
报 `-ENOSPC/EIO` → 桥窗口扩不动，记 dmesg 后停下回报，**不要重启**。

回退：`echo 0` + `echo 8`（回到 256M）后重载模块。

> BAR1 每次重启失效，需重做本步骤（`pci_unpreserve` 也要重新 insmod）。

---

### 方案 A（不再需要）：换 netlab P2P 修补驱动

> `-22` 已由 hook 解决，**此方案作废**。仅当 hook 方案彻底失败时才考虑。
> hook 的机制是绕过 `get_pages`，对 1/1 单卡直写不依赖 aikitoria 内核。

前提：确认 BIOS 关 IOMMU + 维护窗口 + 协调他人容器。**写操作，需授权。**

```bash
# 1. 备份
cp -a /lib/modules/6.6.0-gdr_e3cf/kernel/drivers/video/nvidia*.ko /home/yin/nvidia-ko-backup/

# 2. 针对当前内核编译
cd /home/tong/project_4090/nv_module_netlab
make modules -j$(nproc) KERNEL_UNAME=6.6.0-gdr_e3cf

# 3. 安装
make modules_install KERNEL_UNAME=6.6.0-gdr_e3cf && depmod -a 6.6.0-gdr_e3cf

# 4. 重启 node1

# 5. 验证
strings /lib/modules/$(uname -r)/kernel/drivers/video/nvidia.ko | grep -c RmSysmemNoSnoop  # 应 >0
cd /home/yin/nof_scripts && MC_UB_GPU_MODE=gdr-peermem bash smoke_nof.sh up
# 期望: register_buffer failed=0, dmesg 无 nvidia_p2p_get_pages failed, save_put ok
```

> 风险：`install.sh` 会 `rmmod nvidia*`；node1 上还有他人容器在用 GPU/URMA，必须先协调。

### 方案 B（临时）：staging 只验控制面

```bash
cd /home/yin/nof_scripts && MC_UB_GPU_MODE=staging bash smoke_nof.sh up
```
只验推理 + `lookup_exists`/`save_exists` + master/target 注册，**`save_put` 仍失败，不能当持久化结论**。

### 方案 C：先起两节点（不解决 GDR）

补镜像 / 显存 / 大页，跑 `nof-2node` 的 `precheck → start → health`。
**但 vLLM 在 node1、KV 在 4090D 显存，仍会撞同一个 GDR 问题 → 方案 A 绕不开。**

---

## 11. 现场快照（2026-12-30 11:22）【实测】

```
node1 141.61.84.245
容器: alikv-nof-target Up 2h, alikv-nof-master Up 2h
      ★ alikv-nof-vllm 已不存在（被停/删）
GPU : RTX 4090 D, 22117/24564 MiB used（他人 codeagent-vllm 等）
驱动: 575.64.05 Open Kernel Module, RegistryDwords="PeerMappingOverride=1", DmaRemapPeerMmio=1
内核: 6.6.0-gdr_e3cf  (nvidia.ko = 官方原版, 未打 P2P 补丁)
p2p : 共 2 次 nvidia_p2p_get_pages 失败, 0 次成功
NoF : master_nof_allocated_bytes=0, nof_segment_allocated_bytes=0

node3 141.61.84.149  无 GPU; 镜像只有 codeagent-vllm:latest
      /dev/hugepages pagesize=2M 8192 页; 已选 7 块盘
```

---

## 12. 关键路径速查

| 内容 | 路径 |
|---|---|
| 冒烟脚本（当前运行） | `/home/yin/nof_scripts/` |
| 冒烟脚本（含 README/RUNBOOK） | `/home/yin/ali_nof/` |
| 当前 run 日志 | `/home/yin/nof_scripts/run/vllm-log/` |
| 昨晚 staging 归档 | `/home/yin/ali_nof/run/vllm-log/` |
| GDR wheel | `/home/yin/Mooncake_Embeddings/builds/wheel-out-cudaon/*.whl` |
| GDR build log | `/home/yin/Mooncake_Embeddings/builds/build-cudaon.log` |
| Mooncake 源码 | `/home/yin/Mooncake_Embeddings/src/mooncake-vesegment` |
| connector 源码（镜像内） | `vllm/distributed/kv_transfer/kv_connector/v1/mooncake/store/` |
| **P2P 补丁源码** | `/home/tong/project_4090/nv_module_netlab/`（他人目录，只读） |
| nv-p2p 源码 | `/usr/src/nvidia-575.64.05/nvidia/nv-p2p.c` |
| 两节点 precheck 结果 | 本地 `outputs/console/runs/ali-261229082603/state.json` |
| **本地已拷回** | `reference/node1_files/`、`reference/connector_src/` |

---

## 13. 当前状态与下一步

### ✅ GDR 技术障碍已全部清除

- `-22`（GeForce 不发 REGISTER_VIDMEM）→ hook 解决
- `-12`（BAR1 装不下）→ BAR1 扩 32G 解决
- `get_pages success` 已出现（`entries=73800`）

### 🔲 待办（按优先级）

1. **确认 `save_put` 真正落盘**（不阻塞 GDR，但决定冒烟结论）
   - `master_nof_allocated_bytes` 仍 0，`KV Transfer metrics` 未打印
   - 用长 prompt 触发 `save_decode_cache`，再看指标
   - 排查清单见 `node1/GDR_现状与缺口.md` §4.3

2. **两节点 `nof-2node` 真实盘流程**
   - 缺镜像：node1 `alikv-vllm-nof:*`、node3 `alikv-nof-runtime:*`
   - node3 `/dev/hugepages`（2M/8192 页）可用，`nof.hugepages` 需指向它

3. **性能测试前置**（如果要测吞吐/时延）
   - HBM 必须锁 `10251 MHz / P0-P2`（否则差 25 倍）
   - BAR1 32G 每次重启后要重做

4. **复用本结论到其他 4090 节点**
   - 完整 6 步顺序见 `node1/GDR_现状与缺口.md` §8

### 📌 完整更正记录（重要，避免重踩）

| 时间 | 结论 | 证据 |
|---|---|---|
| 11:57 | "驱动没打补丁"**不完全对** → 真正缺 hook 注入 | `grep LD_PRELOAD` 为空 |
| 14:13 | hook 生效，阻塞变为 BAR1 空间 | 62× `REGISTER_VIDMEM status=0x0`，`-12 ENOMEM` |
| 14:27 | **BAR1 32G → p2p success，GDR 打通** | `[17267] entries=73800` |

**三条关键教训**：

1. **只加 hook 不够**：必须 `--enable-cumem-allocator` + `expandable_segments:True`，
   否则 KV cache 走传统 cudaMalloc，hook 拦不到，`-22` 不变。
2. **`PeerMappingOverride=1` 不是解法**：它管 BAR1 P2P，不解决 GeForce 缺 REGISTER_VIDMEM。
3. **BAR1 扩容可免重启**：`pci_unpreserve` 清 `preserve_config` 后直接写
   `resource1_resize`，无需改 BIOS。

---

*本文件由 agent 只读复核生成，未对 node1 做任何写操作（仅在 `/home/yin/connector_src/` 复制了镜像内的只读源码以便取回）。*
