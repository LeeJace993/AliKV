# AliKV NoF 问题与瓶颈记录

> 更新：2026-12-31。每个问题：现象 → 根因 → 状态 → 修复/文档。已解决的归 §1（经验沉淀），未解决的按优先级列 §2。

## 1. 已复盘问题

### I-6 · load_get 读带宽仅 7–11 MB/s，原因待验证
- 历史 32×8 中单批读约 1–1.9 GB，用时 130–240 秒。同轮 DMA-BUF 导出报 `rc=801` 共 87,763 次。全程错误数与单批 key 数口径不同，无法推出每块 300 ms 或 BAR1 是根因。
- [14 号历史分析](14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md) 提出的重复注册开销需要计时验证。按[当前手册](runbook/codex_guidance.md)第 5–6 步，在同一 wheel 上对比纯 peer 的逐 I/O 注册和严格整池，核对实际回读、注册次数、排队与完成耗时。
- `MC_NOF_GPU_STAGING_FALLBACK=1` 无法强制 vLLM 批量读写使用主机缓冲区。POSIX 对照另见手册第 8 步。

### I-5 · smoke-read 冒烟慢化（12-31）已复盘，需隔离干扰
- **现象**：冒烟四连中 smoke-read 的 TTFT p50 从 ~143ms 涨到 9.4s。
- **原初判**：第三方 density benchmark（node1 agent 沙箱 150 tasks）干扰为首要嫌疑。
- density 退出后仍有慢请求。复验需隔离其他负载并同时采集注册及排队数据。
- **文档**：[13_2026-12-31_SMOKE_READ_ANALYSIS.md](13_2026-12-31_SMOKE_READ_ANALYSIS.md)（其 §2/§4 结论按本条修正）

### I-4 · 4090D 历史 BAR1 256MB（12-30），运行时扩容方法已验证
- **现象**：4090D BAR1 空间 256MB，限制 GDR 直通映射窗口，对 I-6 的影响待验证。
- **解决**：运行时扩容 procedure 已验证（无需 BIOS）：`systemctl stop llmsim-nvidia-idle.service` → 卸 nvidia → `echo 15 > resource1_resize`（PCI `0000:a5:00.0`）→ 重载。实测坑见文档。
- **遗留**：BIOS 层 Resizable BAR（256MB→32GB）仍未做，纯 peer 首轮不要求改 BIOS。
- **文档**：[11_2026-12-30_BAR1_32G_RUNBOOK.md](11_2026-12-30_BAR1_32G_RUNBOOK.md)

### I-3 · `nvidia_p2p_get_pages` 返回 -22 (EINVAL)（12-30）✅ 已解决
- **现象**：GDR 注册 GPU 显存时内核返回 -22，GeForce 4090D 原生路径拒绝。
- **解决**：**GDR 三件套**（现场版曾自动注入，需核对最终渲染）：
  1. `LD_PRELOAD=/opt/alikv/libgdr_geforce_hook.so`——hook cuMemAlloc→VMM、cuMemCreate 去 RDMA 标志重试、ioctl 走 NV50_THIRD_PARTY_P2P，完全绕过 nvidia_p2p_get_pages；
  2. vllm `--enable-cumem-allocator`（KV cache 走 VMM 分配才可被 hook）；
  3. `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`。
- **验证**：`REGISTER_VIDMEM status=0x0`；dmesg 无新 -22。
- **文档**：[09_2026-12-30_GDR_HOOK_FIX_REPORT.md](09_2026-12-30_GDR_HOOK_FIX_REPORT.md)、[10_2026-12-30_GDR_SMOKE_STATUS.md](10_2026-12-30_GDR_SMOKE_STATUS.md)；探针演进脚本在 `probes/gdr/`

### I-2 · NoF KV 写路径 save_put 失败（12-30 凌晨前）✅ 已解决
- **现象**：12-30 早期单机 NoF 冒烟中 save_put（KV 写 NoF）失败，读路径正常。
- **解决**：GPU 注册打通后，003 仍遇到 VMM 指针在工作线程缺失 CUDA context。`dd4e7909` 补齐 primary context 后写入成功。后续批量读的 `-600` 另涉及 NOF_SSD 副本分支。
- **文档**：[08_2026-12-30_NoF_GDR_HANDOFF.md](08_2026-12-30_NoF_GDR_HANDOFF.md)

### I-1 · 首轮正式测试 nof2n-1228-001 中途叫停（12-28→12-30）✅ 已复盘
- **现象**：两节点正式测试多次阻塞（盘接管、镜像、GDR 全链路不通等），用户 12-30 17:40 叫停。
- **解决**：全链路问题逐一解决（见 I-2/I-3/I-4）；完整命令/报错/修复时间线已归档。
- **文档**：[03_2026-12-28_NOF2N_1228_001_PROGRESS.md](03_2026-12-28_NOF2N_1228_001_PROGRESS.md)

## 2. 未解决 / 进行中

### I-7 · VLLM_API_KEY 阻塞（12-31 16:00 修正：已解除）✅
- **现象**：重建 vllm 容器时 `entry.sh` 报 `VLLM_API_KEY: unbound variable` 退出（`set -u` + `-e VLLM_API_KEY` 从 shell 继承）。
- **事实**：**VLLM_API_KEY = `local-token`**——写在 [reference/容器部署.txt](reference/容器部署.txt)（Harbor yaml `VLLM_API_KEY: local-token`）与 [01_2026-12-28_HANDOFF_初始交接.md](01_2026-12-28_HANDOFF_初始交接.md)（vLLM `--api-key local-token`）；12-30 各轮也实际使用 `VLLM_API_KEY=local-token`。此前“不可恢复”的判断有误。
- **解法**：重建前 `export VLLM_API_KEY=local-token`（若当初交互设置过别的值，只需与 replay `--api-key` 保持一致）。
- **注意**：原 staging 方案（`MC_NOF_GPU_STAGING_FALLBACK=1`）已被 [18_2026-12-31_NoF_peer.md](18_2026-12-31_NoF_peer.md) 的纯 peer-memory + 严格整池注册方案取代（staging fallback 对批量读写无强制中转作用）。
- **连带**：node1 有一个 Exited(1) 的失败 alikv-vllm 容器，先核实归属并留证再按原配置停止和重建。

### I-9 · 严格整池注册 wheel 尚未构建 ⏳ 当前主要待办
- **需求**：`18_2026-12-31_NoF_peer.md` 要求 wheel 含 Mooncake `08af3931`、SPDK `44fca8a72`，并验证 `mooncake.store._nof_strict_pool_supported`；旧 wheel（`b9b6512f`）不支持 strict。
- **流程**：[显式配置 CMake](runbook/codex_guidance.md) → `build_wheel_nof.sh` → `images/prepare.py --build` → 新镜像 tag → node4 分发 → node1 以 `MC_NOF_GPU_REG_MODE=peer` / `WHOLE_POOL_REGISTER=1` / `WHOLE_POOL_STRICT=1` / `STAGING_FALLBACK=0` 重建 vllm。
- **文档**：[18_2026-12-31_NoF_peer.md](18_2026-12-31_NoF_peer.md)、[16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md](16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md)

### I-8 · BIOS Resizable BAR 影响待测
- 优先验收 I-9。仅凭 CUDA 801 无法判断 BAR1 的影响，不能承诺扩容后 DMA-BUF 可用。

## 3. 经验教训（跨问题沉淀）

| # | 教训 | 出处 |
|---|---|---|
| 1 | `docker restart` 不更新容器 env（env 在 create 时固化）；改 env 必须重建容器 | I-7 |
| 2 | 交互输入的凭据（`read -rsp`）不落盘，容器删除即丢失；重建前先确认凭据可提供 | I-7 |
| 3 | 探针测出的"快"可能是假象——先用 master 计数器（如 `master_batch_put_end_items_total` 增量）对账验证流量真的走了目标路径，再下结论（bwprobe2/3 曾用 2GB DRAM buffer 出 2.2GB/s 假数据） | I-6 |
| 4 | 小批也慢时，分开测量队列等待、内存注册、网络与存储完成耗时 | I-6 |
| 5 | 密度类外部干扰（density benchmark）先记录后降级：时间窗不完全覆盖时它是叠加项不是主因 | I-5 |
| 6 | 修复要回写渲染源码（cluster.json / 渲染脚本），只在运行态（docker exec export、临时容器）修会静默复发 | I-3/I-7 |
| 7 | GeForce GDR 必须 hook 三件套齐上，缺一（尤其 --enable-cumem-allocator）hook 拿不到显存 | I-3 |
| 8 | 旧 liburma（/usr/lib64）缺 `urma_register_seg_dmabuf`——链接/加载失败先查 liburma 版本，补丁版路径必须前置 LD_LIBRARY_PATH/-L | 编译期 |
