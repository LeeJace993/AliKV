# Node1 UMDK / liburma 现状交接（2026-12-30 22:20 CST）

> 用途：把 node1 上的 UMDK / liburma / GDR 现状、两次正式测试的失败证据链、当前遗留现场交给下一个 agent 继续排查。
> 本次只读核查（未改任何文件、未重启、未停容器）；本文由只读命令实测得出。
> 旧记录：`/home/yin/ali_analysis/NOF2N_1228_001_PROGRESS.md`（12-28/12-30 的 node1+node3 测试，17:40 已叫停）。本文件是同一目录下的新文件，聚焦 node1+node4 的 1230 两轮 + UMDK/liburma。
> node1 `/home/yin/AliKV` 是权威 git 仓库；本地 Windows 副本过时，**严禁反向覆盖**。

---

## 0. 一句话结论

正式测试 **node1 (vllm/driver) + node4 (master/target)** 的 `nof2n-1230-001` / `nof2n-1230-002` 两次都在 **NoF 数据通路** 失败，推理层正常。直接根因在 **node1 内核 UMDK/URMA 段注册**：

> SPDK NVMe-oF/URMA initiator 注册 **SPDK 自己的 hugetlbfs 缓冲区**（`/dev/hugepages/spdk_pid418map_0`）时，该段被打成 `is_gpu_seg=1` → 内核 `udma_nv_p2p_bridge` 按 GPU P2P 调 `nvidia_p2p_get_pages` → GeForce 4090D 对非 GPU 地址返回 **-22 (EINVAL)** → `ubcore_register_seg` 失败（userspace `errno=2048`）→ SPDK `nvme_urma_qpair_submit_request` `stage=memory_register rc=-2048` → mooncake `Failed to attach NoF controller rc=-19` → master（node4）`reported invalid replica endpoints` → `BatchPutStart ... insufficient space` → 验收 `nof_allocated_bytes=0`。

对照：002 里 **GPU KV cache 的注册（5.09 GiB，`is_gpu_seg=1`，VA `0x1ab0a00000`）是成功的**（20:09:24 `register_buffer ... success=1`，dmesg `nvidia_p2p_get_pages success`）；同一进程 `is_gpu_seg=0` 的 2 GiB host 段也成功。**失败的是 SPDK 的 host 大页缓冲被误当成 GPU 段**。

---

## 1. 节点与登录

| 节点 | IP | 角色 | 备注 |
|---|---|---|---|
| node1 | 141.61.84.245 | vllm / driver / NoF initiator | GDR 问题所在；RTX 4090D 24 GiB |
| node4 | 141.61.84.151 | etcd + master + target | 11 块 7T NVMe，NoF 服务端 |
| node2 | 141.61.84.247 | 本轮未用 | 无 GPU |
| node3 | 141.61.84.149 | 本轮未用（仅 1228-001 残留） | 无 GPU |

```bash
# 需先连 SSL VPN；VPN 不通时先查 VPN 再怀疑密钥
ssh -i ~/.ssh/urma_diag_key -o LogLevel=ERROR root@141.61.84.245
```

---

## 2. 当前现场（2026-12-30 22:10 只读快照）

### node1
- 容器：`alikv-vllm`（Up 2h，镜像 `alikv-vllm-nof:202612301945.52a3e1e8`，20:08 起，GPU 占用约 22 GiB）、`alikv-prometheus`（Up）。
- **没有** `kvcache-replay` 进程；node1 上无 `alikv-master`/`alikv-target`（本轮 master/target 在 node4）。
- 同事的 `codeagent-*` / `mooncake-*` / `start-*` 等容器都在，**严禁触碰**（尤其 `codeagent-vllm-w00921547`）。
- 002 的 vllm 日志目录：`/home/yin/AliKV/outputs/nof2n-1230-002/node1/vllm/`；**没有 stdout.log**（vllm stdout 只在 `docker logs alikv-vllm` 里），只有 `mooncake/` 下的日志。其中
  `/home/yin/AliKV/outputs/nof2n-1230-002/node1/vllm/mooncake/mooncake-transfer-engine.node1.root.log.INFO.20261230-200923.418` 已 **851 MB**（22:11 仍在涨，绝大部分是 `TryLoadRoutingOnce: routing loaded` 刷屏）。
- 001 的 vllm 日志：`/home/yin/AliKV/outputs/nof2n-1230-001/node1/vllm/stdout.log`（2.9 MB）+ mooncake INFO 1.89 GB。

### node4
- `alikv-etcd` / `alikv-master` / `alikv-target` 均 Up（002 轮，镜像 `alikv-nof-runtime:202612301945.52a3e1e8`）。
- master 指标（002 现场）：`master_total_nof_capacity_bytes 84.5 TB`、`master_nof_allocated_bytes 0`、`key_count 0`、`batch_put_start 316 / failures 315`、`put_start_alloc_failures 48448`、`attempted_evictions_nof 311 / successful_evictions_total 0`。

### node3
- 1228-001 残留：`alikv-etcd` Up、`alikv-master` Exited(137)；与本次 node1+node4 无关，先别动。

---

## 3. UMDK / liburma 清单（node1 实测）

| 项 | 值（实测） |
|---|---|
| kernel | `6.6.0-gdr_e3cf` aarch64（custom GDR kernel；uptime 12h35 @22:11 → 约 09:36 启动） |
| UMDK rpm | `umdk-urma-bin/devel/example/lib/tools` 均为 **26.06.0-B028.oe2403sp5** |
| 内核模块（已加载） | `ubcore`, `uburma`, `udma`, `ubase`, `ummu_core`, `ubagg`, `ipourma`, `ub_fwctl`, `udma_nv_p2p_bridge`, `mami_*`, `drv_*`, `nvidia`, `nvidia_uvm`, `nvidia_modeset` |
| `udma_nv_p2p_bridge` | `/lib/modules/6.6.0-gdr_e3cf/kernel/drivers/ub/urma/hw/udma/udma_nv_p2p_bridge.ko`，desc: “UDMA <-> NVIDIA GPUDirect P2P bridge (registers callback ops with udma.ko, mirrors ib_core/nvidia-peermem pattern)” |
| URMA 设备文件 | `/dev/uburma/{bonding_dev_0, udmac0d1e2, udmac1d1e2}`、`/dev/ubcore/ubcore`、`/dev/ubagg`、`/dev/ubdevm`、`/dev/ubfabric0` |
| `urma_admin show` | `0  bonding_dev_0  UB  eid0 4245:4944:0000:0000:0000:0000:0100:0000  ACTIVE` |
| NVIDIA | RTX 4090D 24 GiB；`/proc/driver/nvidia/params`: `DmaRemapPeerMmio: 1`、`RegistryDwords: "PeerMappingOverride=1"`；**BAR1 Total 32768 MiB / Used 4858 MiB**（旧文档的 256 MB 限制现在不在，注意复核） |
| 容器内 liburma | **不是 rpm 的 26.06.0**：vllm 容器挂载 `/home/yin/docker-share/umdk-urma-gdr-prefix`（→ `/opt/umdk-gdr`，并用其 `lib64/liburma.so.0.0.3` 覆盖容器 `/usr/lib64/liburma.so.0.0.3` 与 `/usr/lib64/urma`）；该 prefix 为 l00955908 11-12 构建。另存在 `/home/yin/docker-share/umdk-urma-prefix` |
| GDR hook 库 | `/home/yin/nof_scripts/gdr-hook/libgdr_geforce_hook.so`（仓库副本 `Services-Deployment-ali/nof/libgdr_geforce_hook.so`） |
| GDR 注入配置 | `cluster.json` → `nof.gdr_hook = true`；`alikv/nof.py`（约 150–192 行）注入 `LD_PRELOAD=/opt/alikv/libgdr_geforce_hook.so`、`GDR_GEFORCE_VERBOSE=1`、`PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`、`MC_UB_GPU_MODE=gdr-peermem`、`MC_UB_TRANSPORT_CPU_STAGING=0`、`--enable-cumem-allocator`、`enable_cross_layers_blocks=true`，并挂 GDR prefix 的 liburma |
| SPDK 源码（参考） | `/home/yin/nof/spdk_shared/lib/nvme/nvme_urma_common.c`、`nvme_urma.c`（见 §5.3） |
| 诊断脚本 | `/home/l00955908/urma_check.sh`（他人目录；只读参考） |

---

## 4. 两次正式 run（node1+node4）的结果

| | `nof2n-1230-001` | `nof2n-1230-002` |
|---|---|---|
| 时间 | 18:12–19:04 | 20:08–20:32:51（中断） |
| 镜像 | `alikv-nof-runtime:202612301500.a09e1bd0c` / `alikv-vllm-nof:202612301500.a09e1bd0c`（vllm sha `984eeada0b49…`） | `alikv-nof-runtime:202612301945.52a3e1e8` / `alikv-vllm-nof:202612301945.52a3e1e8`（vllm sha `0db7d6e18c25…`） |
| 拓扑 | master=node4，targets=[node4]，driver=node1，`gdr_hook=true` | 同左 |
| 推理/回放 | **跑完**：32/32 任务、675 请求 0 失败；TTFT p50 25.3s / p99 77.4s；e2e p50 31.2s；tpot p50 33.6ms；task e2e mean 715.5s | 20:13 启动，到 **20:32:51 停在 306 条 `[ok]`、覆盖 17/32 个任务**（`replay.log` 末尾有 `mozillazg__python-pinyin…turn=10`）；无 requests.jsonl / summary / counters，`.lock` 与 0 字节 `summary.csv` 残留，`kvcache-replay` 进程已不在 |
| 验收（`benchmark/replay/c8/summary.json`） | **失败**：`errors=["回放结束后未观察到 NoF 分配", "mooncake-master down"]`，`nof_allocated_bytes=0.0`（窗口内 allocated 峰值 ~99 MB/42 keys 后归零，capacity 88.5 TB）；counters 只有 `batch_put_start` 增加 685；vllm 侧 `save_put_failed_keys == save_put_total_keys`（129/129 …） | 无验收产物 |

被叫停的 `nof2n-1228-001`（node1+node3）只有 render 产物，无 benchmark；不属本次。

---

## 5. 根因证据链

### 5.1 002（证据最全）

**20:09:24（启动，正常）** — mooncake 初始化注册两块内存都成功：
```
urma_endpoint.cpp:482] Register memory region va=0xffee88000000 length 2147483648 is_gpu_seg=0
urma_endpoint.cpp:482] Register memory region va=0x1ab0a00000 length 5089001472 is_gpu_seg=1
real_client.cpp:4009] [register_buffer] ... success=1 base_addr=0x1ab0a00000 size=5089001472
```
（GPU KV cache 5.09 GB；`docker logs alikv-vllm` 里 `[gdr-geforce] REGISTER_VIDMEM ... status=0x0` 共 152 次，`size=0x12f600000` at `va=0x1ab0a00000`。）

内核 dmesg 同一秒（20:09:24）证明 GPU 路径成功：
```
udma_nv_p2p_bridge: UDMA NV P2P get_pages enter: gpu_va=0x0000001ab0a00000 len=0x12f540000 ... pid=2702455 tgid=2702455 comm=VLLM::EngineCor
udma_nv_p2p_bridge: UDMA NV P2P: calling NVIDIA API range=[0x1ab0a00000, 0x1bdff40000)
udma_nv_p2p_bridge: UDMA NV P2P get_pages success: pt=... page_size_id=1 entries=77652 ...
```
而 host 2 GiB 段（`is_gpu_seg=0`）没有进入 p2p bridge（`dmesg | grep -c ffee88000000` = 0）。

**20:13:10（首个 NoF put 触发 SPDK NVMe-oF/URMA attach，失败）**

vllm stdout（`docker logs alikv-vllm`）：
```
20:13:10.763  urma_cmd_tlv.c:urma_tlv_ioctl:54  ioctl failed, ret=-1, errno=2048, cmd=4, kdrv_err=1
20:13:10.763  urma_cmd.c:urma_cmd_register_seg:264  ioctl failed in urma_cmd_register_seg, ret=-1, errno=2048
20:13:10.768  nvme_urma.c:1325 nvme_urma_qpair_submit_request: URMA_DIAG role=initiator stage=memory_register owner=0xffef0c01e8b0 endpoint=141.61.84.151:4420 device=udmac0d1e2 qid=0 cid=16 opcode=6 fctype=0 data_len=4096 addr=0x2000003f6000 rc=-2048 capsule_mode=urma
（随后 40 次）... opcode=127 fctype=1 data_len=1024 addr=0x2000003fa000 rc=-2048
```

node1 dmesg（20:13:10–20:13:32，共 **41 次**，全为同一 VA）：
```
udma_nv_p2p_bridge: UDMA NV P2P get_pages enter: gpu_va=0x00002000003f0000 len=0x10000 ... pid=2705396 tgid=2702455 comm=VLLM::EngineCor
udma_nv_p2p_bridge: UDMA NV P2P: calling NVIDIA API range=[0x2000003f0000, 0x200000400000)
udma_nv_p2p_bridge: UDMA NV P2P: nvidia_p2p_get_pages failed: va=0x2000003f0000 len=0x10000 ret=-22 (EINVAL)
ubase 00007: UDMA: WTF? GPU P2P get_pages failed gpu_va=0x2000003f0000 len=0x10000 ret=-22
ubase 00007: UDMA: IOMMU map failed, ret = -22.
URMA|ubcore|2705396|1582|ubcore_register_seg[215]|[DRV]failed to register segment,dev name is udmac0d1e2.
```
（pid/tid 是宿主机 PID，对应容器 `alikv-vllm`；进程已不在，容器内是 `EngineCore pid=418`。）

**这个失败地址是什么**（容器内 `/proc/418/maps` 实测）：
```
200000200000-200000400000 rw-s 00:2d 170532246 /dev/hugepages/spdk_pid418map_0 (deleted)
```
`0x2000003f6000` / `0x2000003fa000` 落在 SPDK 自己的 **2 MB 大页映射** 内（host 内存），**不是** GPU KV cache（GPU KV 在 `0x1ab0a00000`）。也就是说这段注册被标成了 `is_gpu_seg=1`（否则不会进 `udma_nv_p2p_bridge`），内核就把它当 GPU 内存去调 `nvidia_p2p_get_pages`，GeForce 驱动拒绝（-22）。

**下游后果**（mooncake ERROR 日志 `/home/yin/AliKV/outputs/nof2n-1230-002/node1/vllm/mooncake/mooncake-transfer-engine.node1.root.log.ERROR.20261230-201310.418`）：
```
E20261230 20:13:10.790846 spdk_wrapper.cpp:649] Failed to attach NoF controller endpoint=traddr:141.61.84.151 trsvcid:4420 subnqn:nqn.2026-01.io.spdk:alikv-nof2n-1230-002-node4 trtype:URMA adrfam:IPv4 ns:10 rc=-19 ctrlr=0
E20261230 20:13:10.791015 transfer_task.cpp:3084] Failed to open NoF segment ... ns:10
...（11 个 ns 反复重试，共 42 条 TRANSFER_FAIL）
```
node4 master：20:13:26/27 `nof_heartbeat_failure ns:6/ns:3` → 20:13:32 `reported invalid replica endpoints: count=11, resolved=0` → 20:13:32 起持续 `BatchPutStart failed ... insufficient space`（315 次）。此后指标见 §2。

### 5.2 001（18:10–19:04）

001 用的旧镜像（`202612301500`）在启动时就注册失败（当时 liburma 日志没有 `is_gpu_seg=` 字段）：
```
18:10:14.835 urma_endpoint.cpp:485] Register memory region va=0x1ab0a00000 length 5089001472
18:10:14.909 ioctl failed, ret=-1, errno=2048, cmd=4, kdrv_err=1  → urma_cmd_register_seg 失败
18:10:14.913 urma_endpoint.cpp:509] Failed to register segment 114632425472: Unknown error 2048 [2048]
18:10:14.913 ub_transport.cpp:518] UbTransport: cannot register LocalMemory
18:10:14.913 worker.py:1240] register_buffer failed for addr 0x1ab0a00000 len 5089001472: -600
```
（`114632425472` = `0x1AB0A00000`，即该 KV cache 的起始 VA 十进制。）

之后 18:13:07 起出现与 002 同类的 `URMA_DIAG role=initiator stage=memory_register ... rc=-2048`（地址 `0x1ab0c40000 / 0x1ab0e80000 …` 在 KV cache 段内，属 SPDK qpair 提交）→ `Failed to attach NoF controller rc=-19` → 42 条 TRANSFER_FAIL；node4 master 18:13:11/15 `nof_heartbeat_failure` / `invalid replica endpoints` / `insufficient space` 同构。

> 001→002 的镜像变动（`202612301500` → `202612301945.52a3e1e8`）让 **GPU KV cache 注册** 修通了（002 20:09:24 `is_gpu_seg=1` 成功）；但 SPDK 段的注册问题两次都存在，是 002 卡住的点。
> 001 的 dmesg 已被 ring buffer 覆盖（当前 dmesg 最早 18:41:30），内核侧证据只剩 002。

### 5.3 SPDK 侧的 is_gpu_seg 判定（代码证据）

node1 上 `/home/yin/nof/spdk_shared/lib/nvme/nvme_urma_common.c`：
```c
/* line ~398 */
cfg.is_gpu_seg = type == SPDK_NVME_URMA_MEM_HOST ? 0 : 1;
/* line ~370: type != HOST 时还会先走 provider->pin / pin_handle */
```
`/home/yin/nof/spdk_shared/lib/nvme/nvme_urma.c:727`：
```c
static enum spdk_nvme_urma_memory_type
nvme_urma_req_memory_type(const struct nvme_request *req)
{
    if (req->payload.opts == NULL || req->payload.opts->memory_domain == NULL ||
        req->payload.opts->memory_domain == spdk_memory_domain_get_system_domain())
        return SPDK_NVME_URMA_MEM_HOST;
    id = spdk_memory_domain_get_dma_device_id(req->payload.opts->memory_domain);
    if (id && strcasestr(id, "cuda")) return SPDK_NVME_URMA_MEM_CUDA;
    ...
}
```
注：002 镜像里实际链接的 SPDK 库可能和 `/home/yin/nof/spdk_shared` 不是同一版本（错误字符串 `URMA_DIAG ... stage=memory_register` 只在该树外的 `spdk-cpu/test/urma/admin_submit.c` 出现）。**需核对镜像内实际 SPDK 构建**。

---

## 6. 关键判断 / 待验证假设（给下一个 agent）

**已证实**
1. 002 的失败点是 SPDK NVMe-oF/URMA qpair 的 **`stage=memory_register`**：`addr=0x2000003f6000`(4 KB) / `0x2000003fa000`(1 KB)，落在 hugetlbfs `spdk_pid418map_0` 里；内核 `udma_nv_p2p_bridge` 调 `nvidia_p2p_get_pages` 返回 -22；`ubcore_register_seg` 失败（errno 2048）；`nvme_urma_qpair_submit_request` 返回 `-2048` → SPDK controller attach 失败（rc=-19）。
2. 002 的 GPU KV cache（`0x1ab0a00000`，5.09 GiB，`is_gpu_seg=1`）注册**成功**；`is_gpu_seg=0` 的 host 段也成功，且不进 p2p bridge。→ `udma_nv_p2p_bridge` 只对 `is_gpu_seg=1` 段生效（与预期一致）。
3. 001 的 GPU KV cache 注册失败（旧镜像）；001、002 的 SPDK 段注册都失败。
4. BAR1 已是 32768 MiB（不是旧文档的 256 MB），因此 -22 **不是 BAR1/显存不足**。

**待验证**
- **H1（最可能）**：SPDK 把自身大页缓冲判成了非 HOST（`nvme_urma_req_memory_type` 因 `payload.opts->memory_domain` 是 cuda 域 → `SPDK_NVME_URMA_MEM_CUDA`），或镜像内 SPDK 直接给 qpair 请求设了 cuda memory domain；于是 `is_gpu_seg=1`，内核去 P2P。查镜像里 SPDK 版本与 mooncake `spdk_wrapper` 是否给管理/数据请求挂了 CUDA memory domain（Mooncake SPDK NVMe-oF 客户端可能为 KV GPU buffer 全局设了 memory domain，顺带把 admin capsule buf 也带上）。
- **H2**：内核 `udma_nv_p2p_bridge` 对非 GPU 地址（`nvidia_p2p_get_pages` 返回 -22）没有 fallback 到普通 host pin/IOMMU 路径，而是直接让 `ubcore_register_seg` 失败。看 `ubase`/`udma` 的 `get_pages` 失败处理（日志 `ubase 00007: UDMA: WTF? GPU P2P get_pages failed` / `IOMMU map failed, ret = -22`），确认为什么已标 GPU 的 host 地址走不到普通路径。
- **H3**：对照实验：`gdr_hook=false`（即 `MC_UB_GPU_MODE` 退回 staging / 默认）下 SPDK 段注册是否成功 —— 这能一锤定音（但 GPU KV 又会回到 -22 问题；可只跑 mooncake 客户端单测/只做 attach 的最小复现）。
- **H4**：容器里用 gdr-prefix 的 liburma（l00955908 11-12 构建）覆盖 rpm 26.06.0-B028；版本/ABI 是否匹配未知。`errno=2048` 是 UMDK 自定义错误码（`kdrv_err=1`，日志 `urma_cmd_tlv.c:54 cmd=4`）。
- **H5**：为什么 0.6B 冒烟（15:03）没暴露：`/home/yin/nof_scripts/run/vllm-log/vllm_stdout.log`（48 KB）没有任何 `Failed to attach`/`errno=2048`/`TRANSFER_FAIL`，说明冒烟只验证了 vllm 启动 + `REGISTER_VIDMEM status=0x0`（62 次），**没有走 SPDK NoF initiator attach**（没有真正 put 到 NoF）。`09_2026-12-30_GDR_HOOK_FIX_REPORT.md` / `README_GDR_SMOKE_STATUS.md` 的“-22 已彻底解决”只对 GPU KV cache 路径成立。
- **H6**：002 的 replay 在 20:32:51 后无输出、进程消失，原因未定（dmesg 无 OOM；没有留下异常日志；可能是外部 kill 或异常退出）。重跑前需清理 `.lock` 和 0 字节 `summary.csv`。
- 另外：`/home/yin/ali_analysis/verify-20261229-192039/verify_snapshot.txt` 是 12-29 旧栈快照，与本次无关，不要引用。

---

## 7. 只读诊断命令（可直接跑）

```bash
SSH="ssh -i ~/.ssh/urma_diag_key -o LogLevel=ERROR root@141.61.84.245"
# 1) 内核 p2p / register_seg 错误（本次 20:13 窗口）
$SSH 'dmesg -T | grep -E "nvidia_p2p_get_pages|IOMMU map failed|ubcore_register_seg|NV P2P get_pages enter" | tail -30'
$SSH 'dmesg -T | grep "20:13:1" | grep -E "p2p|ubase|ubcore" | head -20'
# 2) URMA 设备与状态
$SSH 'urma_admin show; ls -la /dev/uburma /dev/ubcore; cat /proc/driver/nvidia/params | grep -i peer'
# 3) vllm 容器的 URMA_DIAG / 2048 / attach 错误
$SSH 'docker logs alikv-vllm 2>&1 | grep -nE "URMA_DIAG|errno=2048|Failed to attach NoF controller|register_buffer failed" | tail -20'
# 4) 失败地址的映射（容器内 EngineCore 还活着时）
$SSH 'docker exec alikv-vllm bash -lc "grep -E \"^200000\" /proc/418/maps"'
# 5) SPDK is_gpu_seg 判定源码（参考树，需核对镜像版本）
$SSH 'sed -n "345,435p" /home/yin/nof/spdk_shared/lib/nvme/nvme_urma_common.c; sed -n "727,746p" /home/yin/nof/spdk_shared/lib/nvme/nvme_urma.c'
# 6) mooncake 日志与 master 指标
$SSH 'tail -40 /home/yin/AliKV/outputs/nof2n-1230-002/node1/vllm/mooncake/mooncake-transfer-engine.ERROR'
$SSH 'grep -c "TRANSFER_FAIL" /home/yin/AliKV/outputs/nof2n-1230-002/node1/vllm/mooncake/mooncake-transfer-engine.ERROR'
# master 指标（node4 141.61.84.151，metrics 端口 19005）
```

---

## 8. 关键文件位置

node1（141.61.84.245）：
| 路径 | 内容 |
|---|---|
| `/home/yin/AliKV/` | 权威 git 仓库（`ali_bench.py`、`alikv/`、`Services-Deployment-ali/`、`outputs/`） |
| `/home/yin/AliKV/outputs/nof2n-1230-001/` | 001 run：`node1/vllm/stdout.log`、`node1/vllm/mooncake/`、`benchmark/replay/c8/{summary.json,summary-swe-bench-n32-c8.json,counters.json,metrics.csv}` |
| `/home/yin/AliKV/outputs/nof2n-1230-002/` | 002 run：`node1/cluster.json`（`gdr_hook:true`）、`node1/commands.json`、`node1/vllm/mooncake/`（ERROR/INFO 851MB）、`benchmark/replay/c8/{replay.log,.lock}` |
| `/home/yin/ali_analysis/` | 旧记录 `03_2026-12-28_NOF2N_1228_001_PROGRESS.md`；本文 `12_2026-12-30_UMDK_LIBURMA_STATUS.md` |
| `/home/yin/ali_nof/`、`/home/yin/nof_scripts/` | `RUNBOOK.md`、`09_2026-12-30_GDR_HOOK_FIX_REPORT.md`、`README_GDR_SMOKE_STATUS.md`、`07_2026-12-29_NOF_SMOKE_0.6B.md`、`smoke_nof*.sh`、`gdr-hook/libgdr_geforce_hook.so` |
| `/home/yin/docker-share/umdk-urma-gdr-prefix/` | 容器用的 GDR 版 liburma（`lib64/liburma.so.0.0.3`） |
| `/home/yin/nof/spdk_shared/lib/nvme/` | SPDK `nvme_urma.c` / `nvme_urma_common.c`（参考源码） |
| `/home/yin/node1_snapshot/` | 12-30 14:21 的快照目录 |
| node1 仓库未提交改动（`git status --short`） | `M Services-Deployment-ali/cluster.json`、`M Services-Deployment-ali/nof/{entry.sh,urma.sh}`、`M alikv/{cluster,deploy,nof,services}.py`；未跟踪：`Services-Deployment-ali/nof/libgdr_geforce_hook.so`、`images/`、若干 `.bak.*` |

本地 Windows repo（只读参考，勿覆盖 node1 的仓库）：`D:\0_Projects\AliKV-main\`（含 `HANDOFF.md`、`nof_scripts/`）。

---

## 9. 遗留现场与动手前注意事项（写操作需用户授权）

- node1 `alikv-vllm` 仍在跑（占 GPU ~22 GB，同事的 `codeagent-vllm-w00921547` 也在）；要重跑先确认是否停、怎么停，别误杀同事容器。
- node1 `alikv-prometheus` Up；002 的 `kvcache-replay` 已不在。
- node4 `alikv-etcd/master/target` 仍在跑（002 轮）。
- node3 旧 `alikv-etcd` Up + `alikv-master` Exited(137)。
- 002 目录有 `.lock` 与 0 字节 `summary.csv`；重跑前需确认/清理。
- 002 的 851 MB mooncake INFO 日志在持续增长（`TryLoadRoutingOnce` 刷屏），注意 `/home` 磁盘（之前 77%）。
- 严禁触碰 `codeagent-*` / `mooncake-*` / `start-*` 等非 `alikv-*` 容器及 `/home/y00909761/...`、`/home/l00955908`、`/home/z00926396` 等他人目录。

---

## 10. 下一步建议顺序（给下一个 agent）

1. 读 §5、§6；先确认 `alikv-vllm` 是否还在（在的话，`docker exec` 看它是否仍能复现，注意 pid 可能已变）。
2. 查 SPDK 镜像内真实源码/版本：确认 `nvme_urma_qpair_submit_request` 的 `stage=memory_register` 是哪个 build（`strings`/查容器内 libspdk，或 `kv-build/`），以及 `nvme_urma_common.c` 的 `cfg.is_gpu_seg` 取值来源；重点看 SPDK/mooncake 是否对 qpair admin buffer 也传了 CUDA memory domain。
3. 用最小复现验证 H1/H3：`gdr_hook=false` + `MC_UB_GPU_MODE=staging`（或只启 SPDK attach 的小测试）看是否还触发 `udma_nv_p2p_bridge`；若不再触发，则确认是 `is_gpu_seg` 误标。
4. 若确认是 SPDK 误标 → 改 SPDK（`is_gpu_seg = (type != HOST && is_gpu_addr)` 或在 mooncake spdk_wrapper 不给 admin capsule 设 CUDA memory domain），重建 vllm 镜像（注意 node3 的 11 盘与 node1 的 GDR 三件套别回退）。
5. 若确认是内核 bridge 无 fallback → 需要改内核（`udma_nv_p2p_bridge` / `ubase`），并评估对 `PeerMappingOverride=1` 的依赖。
6. 修好后重跑 `nof2n-1230-003`，验收看 `master_nof_allocated_bytes > 0`、`save_put` success、且 dmesg 无新 `nvidia_p2p_get_pages failed`、`urma_cmd_register_seg errno 2048`。
