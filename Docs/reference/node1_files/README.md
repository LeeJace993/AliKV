# NoF 冒烟脚本（node1 单机 / bdev=null）

## 1) 这套脚本是什么
把同事的 DRAM 脚本改成 NoF 版（`_nof.sh`），端口/环境变量换成 `cluster.json -> nof`：

| 同事 DRAM 脚本 | NoF 版 | 角色 |
|---|---|---|
| `run_master_dram.sh` | `run_master_nof.sh` | master（HA over etcd，17701/17702/17703） |
| `run_dram_client.sh` | `run_target_nof.sh` | NoF 里“提供 segment 的一端”是 **target(nvmf_tgt)**，不是 mooncake_client |
| `start_vllm_mooncake_ub_force.sh` | `start_vllm_mooncake_nof.sh` | vllm initiator（MooncakeStoreConnector） |
| — | `run_etcd_nof.sh` | etcd（NoF 必需） |

外加 `nof_env.sh`（公共 env/端口）与 `smoke_nof.sh`（宿主侧编排）。

## 2) etcd / metadata_server
`alikv/cluster.py:125 store_endpoints()`：NoF 场景下 `master_server_address` 与
`metadata_server` **都返回 `etcd://<master>:17779`**，即官方是
`etcd + HA master + target + initiator`。

但本机 GDR wheel 是 **`USE_ETCD=OFF`** 编的（etcd_wrapper 需联网 go build），
客户端 `MetadataStoragePlugin::Create()` 没有 scheme 时默认当 etcd，会直接 FATAL。
因此脚本提供两种模式：
- `NOF_HA=1`：etcd HA（需 `USE_ETCD=ON` 的客户端 + `run_etcd_nof.sh`）。
- `NOF_HA=0`（默认）：纯 TCP 直连 master，`metadata_server` 走 **master 内置
  HTTP metadata server**（`--enable_http_metadata_server`，8080，
  `http://<master>:8080/metadata`）。注意：`metadata_server` 不能留空，否则
  `setup_internal` 直接报 `Missing required config`。

## 3) NoF 端口 / 关键 env（来自 cluster.json）
端口：`rpc=17701 metrics=17702 cvm=17703 etcd=17779 peer=17780 target=4420`（vllm 8000；非 HA 模式另有 master HTTP metadata `8080`）
- target：`NOF_IOBUF_LARGE_BUFSIZE=1048576`、`NOF_IOBUF_LARGE_COUNT=2048`、`SPDK_URMA_*_JFC_COUNT=6`、`NOF_WRITE_ACK_POLICY=backend_complete` …
- initiator：`MC_NOF_SUBMIT_CHUNK_BYTES=8388608`、`MC_NOF_INFLIGHT_BYTES_LIMIT=104857600`、`MC_NOF_WORKERS=8`、`MC_NOF_QPAIRS_PER_SEGMENT=4`、`MC_NOF_WHOLE_POOL_REGISTER=1` …
- URMA：`urma_dev=raw`（udmacXXX）或 `bond`（bonding_dev_0），由 `urma.sh` 自动选 ACTIVE+EID 设备。

## 4) 当前可行性（2026-12-29 只读核查）
**可以做「功能冒烟」**：node1 单机，`bdev=null`，raw 设备 `udmac1d1e2`
- GPU 空闲 24GB；nof 端口全空；`udmac1d1e2` 空闲（`udmac0d1e2` 被他人 `nvmf_tgt` 占用）；2MiB 大页空闲 ~6583。

**暂时做不了「真实盘冒烟」**：
- node1 的 NVMe 都在 LVM/md0(e2b-cache)/md1，没有可独占的盘做 VFIO takeover；
- node3 有 12 块盘但**没有 runtime 镜像、没有 GPU、VFIO 未验证**，且是共享节点。
  → 真实盘需要：把 `mooncake-runtime-nof-vsegment` 镜像 load 到 node3、确认独占盘 + VFIO no-iommu、走两节点拓扑（master/target 在 node3，vllm 在 node1）。

## 5) 运行（node1）
```bash
# 0) 脚本放到 /home/yin/nof_scripts（smoke_nof.sh 默认路径）
bash /home/yin/nof_scripts/smoke_nof.sh precheck
bash /home/yin/nof_scripts/smoke_nof.sh up       # etcd(HA)/master/target/vllm
bash /home/yin/nof_scripts/smoke_nof.sh status
bash /home/yin/nof_scripts/smoke_nof.sh vllm     # 只重建 vllm（改 vllm 参数时用）
bash /home/yin/nof_scripts/smoke_nof.sh smoke    # 起 + 一次推理 + 查 nof 指标
bash /home/yin/nof_scripts/smoke_nof.sh down
```
`smoke_nof.sh` 只创建/删除 `alikv-nof-{etcd,master,target,vllm}`，不碰他人容器/进程。

## 6) 依赖与注意
- 运行时镜像 `mooncake-runtime-nof-vsegment:202612221419.a09e1bd0c`（含 `/home/mooncake/spdk`、`/home/Mooncake/outputs/bin`、`/opt/alikv` 用仓库 `Services-Deployment-ali/nof` 挂入）。
- vllm 镜像 `codeagent-vllm:latest`（带 `kvcache_trace`；v1.1 没有），启动时把**GDR 版 wheel** pip 装进去（`smoke_nof.sh` 已处理）。
- **GPU Direct 的三个必要条件**（缺一就会退化成 host pin，日志报
  `urma_cmd_register_seg ... pin segment failed` / `is_gpu_seg=0`）：
  1. wheel 必须 `USE_NOF_GPU_DIRECT=ON` **且 `USE_CUDA=ON`**（`isDevicePointer`
     在无 `USE_CUDA` 时恒为 false，GPU KV 会被当 host 内存 pin）；
  2. 运行期 `MC_UB_GPU_MODE=gdr-peermem`（默认是 `staging`）；
  3. `MC_UB_TRANSPORT_CPU_STAGING=0`；容器需 `--ulimit memlock=-1`。
- **4090D 的 GDR 被驱动参数挡住，不是卡不支持**：当前
  `/proc/driver/nvidia/params` 里 `RegistryDwords: ""`，即 GeForce 默认没有
  打开 `PeerMappingOverride`，导致内核 `nvidia_p2p_get_pages` 返回 `-22 (EINVAL)`。
  打开方式（需重载驱动/重启，见 `RUNBOOK.md` 第 7 节）：
  ```
  /etc/modprobe.d/nvidia-peer.conf:
  options nvidia NVreg_RegistryDwords="PeerMappingOverride=1"
  ```
  打开前只能用 `MC_UB_GPU_MODE=staging`（传输引擎 host staging）。
- `max_model_len` 默认 28000：24GB 卡 + `gpu_memory_utilization=0.9` 下 30000 的
  KV cache（4.12GiB）超过可用值（4.01GiB），会启动失败。
- `bdev=null` 只验证挂载/注册/推理控制链路，**不落盘、KV 不持久**。
- **KV 写 NoF 依赖 GDR**：vLLM 的 KV 在显存里，NoF 写路径会对显存做 GPU 注册；
  `PeerMappingOverride` 未开时 `cuMemGetHandleForAddressRange` 返回 801、
  回退 peer-memory 后 `nvidia_p2p_get_pages` 返回 `-22`，最终
  `batch_put` 报 `TRANSFER_FAIL`（`codes={-800}`）。
  **注意 `MC_UB_GPU_MODE=staging` 只影响传输引擎，不影响 NoF 存储路径**；
  staging 下能验证的是推理、`lookup_exists`、`save_exists`，
  `save_put` 仍会失败。打开 PeerMappingOverride 后应用默认 `gdr-peermem` 重跑。
- raw 设备默认 `udmac1d1e2`，避免与他人 `udmac0d1e2` 冲突。
- 所有特权/设备操作只作用于本脚本新建的 `alikv-nof-*` 容器。
