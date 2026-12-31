# NoF + Mooncake + vLLM 单机冒烟 Runbook（node1）

> 目标：在 node1（141.61.84.245）上，用 `bdev=null` 验证
> `master -> nvmf target -> vLLM(MooncakeStoreConnector)` 全链路，
> 包括 NoF 注册、推理、KV lookup/save 指标。
>
> 所有容器名统一 `alikv-nof-*`，只操作自己的容器，不碰 `mooncake-nof-yyd`、
> `mooncake-compile-*` 等他人容器。

---

## 0. 当前结论（先看这里）

| 项 | 状态 | 说明 |
|---|---|---|
| master（非 HA + HTTP metadata） | ✅ | 17701/17702/17703/8080 |
| target（null bdev，udmac1d1e2） | ✅ | 注册 nsid=1，1 TiB |
| vLLM `/v1/models` + 推理 | ✅ | Qwen3-8B，max_model_len=28000 |
| store `lookup_exists` / `save_exists` | ✅ | 连接器已连通 master |
| store `save_put`（KV 写 NoF） | ❌ | 见下 |
| GDR（`MC_UB_GPU_MODE=gdr-peermem`） | ⚠️ | 当前被驱动参数挡住 |

**KV `save_put` 当前失败的直接原因**：
内核日志
```
udma_nv_p2p_bridge: nvidia_p2p_get_pages failed: ... ret=-22 (EINVAL)
→ UDMA: IOMMU map failed → ubcore_register_seg failed
```
`/proc/driver/nvidia/params` 里 `RegistryDwords: ""`，即 **GeForce 卡默认关闭
PeerMappingOverride**。需要在 nvidia 驱动加载时打开（见第 7 节），
不是脚本问题，也不是 4090D 一定不支持。

> `MC_UB_GPU_MODE=staging` 能跑通的是**传输引擎的 host staging**，
> `register_buffer` 0 失败、推理正常；但 **NoF 存储路径**
> （`NofMemoryDomainManager`）仍会对显存做 GPU 注册，所以 staging 模式下
> KV 写 NoF 仍会失败（`batch_put ... TRANSFER_FAIL / codes={-800}`）。

---

## 1. 前置检查（宿主机 node1）

```bash
# 1.1 端口必须空闲（8080 是非 HA 的 HTTP metadata）
ss -ltn | grep -E ':(17701|17702|17703|17779|17780|4420|8080|8000)\b' || echo OK

# 1.2 URMA 设备：udmac0d1e2 常被他人 nvmf_tgt 占用，用 udmac1d1e2
ls -l /dev/uburma/udmac1d1e2
fuser -v /dev/uburma/udmac1d1e2 2>&1 || echo FREE

# 1.3 hugepages（target 约需 1536 页 2MiB）
grep -E 'free_hugepages' /sys/kernel/mm/hugepages/hugepages-2048kB/free_hugepages

# 1.4 GPU / 驱动 / peer 参数
nvidia-smi --query-gpu=name,memory.free --format=csv,noheader
grep -E 'RegistryDwords|DmaRemapPeerMmio' /proc/driver/nvidia/params

# 1.5 镜像与产物
docker image inspect mooncake-runtime-nof-vsegment:202612221419.a09e1bd0c >/dev/null && echo RT_OK
docker image inspect codeagent-vllm:latest >/dev/null && echo VLLM_OK
```

`smoke_nof.sh precheck` 会自动做 1.1~1.3 和镜像检查。

---

## 2. 编译带 GPU Direct 的 Mooncake（一次性）

关键：`USE_NOF_GPU_DIRECT=ON` **必须同时 `USE_CUDA=ON`**，否则
`UbTransport::isDevicePointer()` 恒为 false，GPU KV 会被当 host 内存 pin。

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
  bash docs/build_mooncake_930.sh \
  > /home/yin/Mooncake_Embeddings/builds/build-cudaon.log 2>&1 &
```

确认日志里有：
```
-- USE_NOF_GPU_DIRECT=ON, NoF GPU Direct enabled
-- URMA headers expose urma_seg_cfg_t::is_gpu_seg; gdr-peermem enabled
-- Found CUDAToolkit: /usr/local/cuda-12.9/include ...
```
> 末尾“验收 store.so 导入失败 undefined symbol urma_register_seg_dmabuf”
> 只是验收步骤没带 `LD_LIBRARY_PATH`，不是构建失败。

---

## 3. 打 wheel（一次性）

```bash
cd /home/yin/Mooncake_Embeddings/src/mooncake-vesegment
nohup env \
  PYTHON_VERSION=3.11 \
  OUTPUT_DIR=/home/yin/Mooncake_Embeddings/builds/wheel-out-cudaon \
  BUILD_DIR=/home/yin/Mooncake_Embeddings/builds/mooncake-904ac319-cudaon \
  LD_LIBRARY_PATH=/home/yin/docker-share/umdk-urma-gdr-prefix/lib64:/home/yin/docker-share/umdk-urma-gdr-prefix/lib64/urma:/usr/local/lib:/usr/local/cuda-12.9/lib64:/usr/local/cuda/lib64 \
  http_proxy=http://141.1.148.52:3128 https_proxy=http://141.1.148.52:3128 \
  bash scripts/build_wheel_nof.sh \
  > /home/yin/Mooncake_Embeddings/builds/wheel-cudaon.log 2>&1 &
```
产物：
```
/home/yin/Mooncake_Embeddings/builds/wheel-out-cudaon/mooncake_transfer_engine-0.3.12.post1-cp311-cp311-manylinux_2_38_aarch64.whl
```
> 必须带代理，否则 `python -m build` 的隔离环境装不上 `setuptools`。

---

## 4. 上传脚本

```bash
# 在本机（Windows 侧脚本目录）执行
scp -i ~/.ssh/urma_diag_key \
  nof_env.sh run_etcd_nof.sh run_master_nof.sh run_target_nof.sh \
  start_vllm_mooncake_nof.sh smoke_nof.sh README.md RUNBOOK.md \
  root@141.61.84.245:/home/yin/nof_scripts/
ssh -i ~/.ssh/urma_diag_key root@141.61.84.245 \
  'chmod +x /home/yin/nof_scripts/*.sh'
```

脚本分工：

| 脚本 | 作用 |
|---|---|
| `nof_env.sh` | 公共端口/env（17701/17702/17703/17779/17780/4420/8080） |
| `run_etcd_nof.sh` | etcd（仅 `NOF_HA=1` 需要） |
| `run_master_nof.sh` | master；非 HA 时自动开 HTTP metadata server |
| `run_target_nof.sh` | nvmf_tgt + nof_register |
| `start_vllm_mooncake_nof.sh` | vLLM initiator（MooncakeStoreConnector） |
| `smoke_nof.sh` | 宿主机编排：precheck/up/status/vllm/smoke/down |

---

## 5. 启动（宿主机 node1）

```bash
cd /home/yin/ali_nof

# 5.1 预检
bash smoke_nof.sh precheck

# 5.2 全量起（etcd 仅在 NOF_HA=1 时起）
bash smoke_nof.sh up

# 5.3 看状态
bash smoke_nof.sh status
```

`up` 依次做：
1. `up_master`：`alikv-nof-master`，`--network host --privileged --ulimit memlock=-1`，
   非 HA 参数：
   `--enable_ha=false --enable_oplog=false --enable_http_metadata_server=true
    --http_metadata_server_port=8080 --http_metadata_server_host=141.61.84.245`
2. `up_target`：`alikv-nof-target`，`BDEV_MODE=null`，`udmac1d1e2`，4420
3. `up_vllm`：`alikv-nof-vllm`
   - 装 GDR wheel
   - 注入 GDR `liburma` 到 `/usr/lib64` + `/usr/lib64/urma`
   - 生成 `/opt/ali-template.json`
   - 后台执行 `start_vllm_mooncake_nof.sh`，日志落
     `/var/log/mooncake/vllm_stdout.log`

---

## 6. 验证

```bash
# 6.1 模型列表（必须带 API key）
curl -s -H 'Authorization: Bearer local-token' http://127.0.0.1:8000/v1/models

# 6.2 推理
curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer local-token' \
  -d '{"model":"Qwen3-8B","messages":[{"role":"user","content":"say hi"}],"max_tokens":16}'

# 6.3 target 注册 / master 容量
curl -s http://127.0.0.1:17702/metrics \
  | grep -E 'master_total_nof_capacity_bytes|master_mount_nof_segment_requests_total|master_nof_allocated_bytes'

# 6.4 store 操作
curl -s http://127.0.0.1:8000/metrics \
  | grep 'mooncake_store_operation_time_seconds_count'
```
预期：
- `master_total_nof_capacity_bytes 1099511627776`
- `master_mount_nof_segment_requests_total 1`
- `lookup_exists ... ok`、`save_exists ... ok`
- `save_put ... partial_failure`（当前 GDR 未开启，见第 7 节）

一键：`bash smoke_nof.sh smoke`（会重新起全栈并打一次推理+指标）。

---

## 7. 打开 GeForce 的 GPUDirect（PeerMappingOverride）

现状：
```
$ cat /proc/driver/nvidia/params | grep RegistryDwords
RegistryDwords: ""            # ← 需要是 PeerMappingOverride=1
```

### 7.1 写 modprobe 配置（下次驱动加载生效）

```bash
cat >/etc/modprobe.d/nvidia-peer.conf <<'EOF'
options nvidia NVreg_RegistryDwords="PeerMappingOverride=1"
EOF
```

### 7.2 让配置立即生效（需要维护窗口）

`nvidia` 被 `udma_nv_p2p_bridge`/`udma` 引用，而 `udma` 又被同机他人的
`nvmf_tgt` 使用，**不能在线只卸 nvidia**。两种做法：

- **推荐：重启 node1**（最干净）。
- 或在确认无人使用 URMA/GPU 后，按依赖顺序卸载再加载：
  ```bash
  nvidia-smi --query-compute-apps=pid,process_name --format=csv   # 必须为空
  bash /home/yin/nof_scripts/smoke_nof.sh down
  rmmod udma_nv_p2p_bridge udma ubcore ubase ummu_core ummu 2>/dev/null || true
  rmmod nvidia_uvm nvidia_peermem nvidia_modeset nvidia_drm nvidia
  modprobe nvidia
  modprobe nvidia_uvm
  modprobe nvidia_peermem
  modprobe udma_nv_p2p_bridge
  ```

### 7.3 确认生效

```bash
grep RegistryDwords /proc/driver/nvidia/params
# RegistryDwords: "PeerMappingOverride=1"
```

### 7.4 用 GDR 重跑

```bash
cd /home/yin/nof_scripts
bash smoke_nof.sh down
MC_UB_GPU_MODE=gdr-peermem bash smoke_nof.sh up
```

判断是否真的走了 GDR：
```bash
docker exec alikv-nof-vllm bash -lc \
  'L=$(ls -t /var/log/mooncake/mooncake-transfer-engine.node1*.INFO.* | head -1);
   grep -m2 "GPU mode" $L; grep -c "is_gpu_seg=1" $L;
   grep -c "register_buffer failed" /var/log/mooncake/vllm_stdout.log'
```
预期：`UbTransport GPU mode: gdr-peermem`、`is_gpu_seg=1 > 0`、
`register_buffer failed = 0`，并且 dmesg 不再出现
`nvidia_p2p_get_pages failed`。

最后再看 `save_put` 是否变为 `ok`、`master_nof_allocated_bytes > 0`。

---

## 8. 停止 / 清理

```bash
cd /home/yin/nof_scripts
bash smoke_nof.sh down          # 只删 alikv-nof-{etcd,master,target,vllm}
docker ps -a --format '{{.Names}}' | grep alikv-nof || echo CLEAN
```

---

## 9. 常见问题速查

| 现象 | 原因 / 处理 |
|---|---|
| `Unable to find metadata storage plugin etcd with conn string: host:17701` | 客户端 `USE_ETCD=OFF`；非 HA 必须用 `http://<master>:8080/metadata` |
| `Invalid HA backend entry: etcd://...` | 同上，别把 `etcd://` 给非 etcd 客户端 |
| `spdiag ... failed to connect to shared memory` | 非致命，只是没有性能统计；不影响 store 初始化 |
| `register_buffer failed ... -600` + `is_gpu_seg=0` | wheel 没带 `USE_CUDA=ON`（或没设 `MC_UB_GPU_MODE=gdr-peermem`） |
| `pin segment failed` / `is_gpu_seg=1` 仍失败 | 驱动没开 `PeerMappingOverride=1`（第 7 节） |
| `NoF transfer requires contiguous slices` / `codes={-600}` | connector 缺 `"enable_cross_layers_blocks": true` |
| `batch_put ... TRANSFER_FAIL codes={-800}` | GPU 内存注册失败，同上，查 dmesg 的 `nvidia_p2p_get_pages` |
| `KV cache is needed 4.12GiB > available 4.01GiB` | 24GB 卡把 `MAX_MODEL_LEN` 降到 28000 |
| `EngineCore failed` 但 `/v1/models` 401 | 请求要带 `Authorization: Bearer local-token` |
