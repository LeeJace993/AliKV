# NoF load_get 读带宽 7-11 MB/s 根因定位（2026-12-31 13:20）

> **历史记录。** 当前执行请用 [两节点与四节点测试手册](runbook/codex_guidance.md)。`rc=801` 与低带宽的因果关系待复验，旧 staging 开关无法强制批量中转。纯 peer 验收要求 `reg_mode=peer`。

> 结论先行：**根因是 GDR dmabuf 导出路径不通（rc=801），导致每个 KV block 读写时都要经历
> "cuMemGetHandleForAddressRange 失败 → peer-memory 重复注册"的昂贵回退**。
> 耗时与数据量无关、与盘/网络无关，是 per-block 固定开销。
> 修复方向：BIOS Resizable BAR（BAR1 256MB→32GB，任务 #10 遗留）或设
> `MC_NOF_GPU_STAGING_FALLBACK=1` 走 host staging 中转做 A/B 验证。

## 0. 背景

- 现象：32×8 正式 replay 中 `load_get`（NoF KV 回源读）每次拉 1-1.9GB 耗时 130-240s，
  有效带宽仅 7-11 MB/s；每轮 TTFT 被 load_get 支配（2-4 分钟/轮）。
- 对照：`lookup_exists`（元数据）仅 2ms、`load_get_failed_keys=0`（读得到只是慢）、
  11 盘 NVMe + URMA lanes=4/qpair 正常。
- 实验已按要求停止（仅 kill kvcache-replay 进程 146991；vllm/store/master/target/etcd
  全部保留在线，随时可复跑）。

## 1. 决定性证据链

| # | 证据 | 取证手段 | 结论 |
|---|---|---|---|
| 1 | load_get 7-11MB/s，save_put 同样慢（4 keys/9.4MB 也要 129s） | vllm metrics.py:103 周期日志（11:15-11:24） | **耗时与数据量无关 → per-block 固定开销** |
| 2 | save_put 与 load_get 耗时成对近似相等（129s vs 130s…） | 同上 | 两个方向共享同一慢路径 = 存储注册路径，而非 SSD 读写 |
| 3 | 同 API 在 DRAM 段路径只要 1ms/key（探针 2.2GB/s） | 容器内直接 MooncakeDistributedStore 探针 | API/调度/网络本身没问题 |
| 4 | **rc=801 每分钟 ~600 次从 NoF attach（09:46）持续到实验结束**，共 87,763 次 | main engine log (66MB) 逐分钟直方图 | 每次 block IO 都在重复"export 失败→peermem 注册"回退 |
| 5 | `NoF GPU Direct: CUDA provider registered, reg_mode=dmabuf` | 同日志 09:46:09 | 初始化以 dmabuf 模式注册，运行期每个地址区间 export 都失败 |
| 6 | rc=801 = cuMemGetHandleForAddressRange CUDA_ERROR_NOT_SUPPORTED | 任务 #6/#9 的 GDR 排查结论 | 4090D 无 Resizable BAR / dmabuf 能力（BAR1 256MB 遗留） |

**算术验证**：rc=801 87,763 次 ÷ 每 load_get ~450 keys ≈ 每次操作触发 ~195 次回退注册
（跨 layers）；per-key ~300ms × 450 keys ≈ 135s，与实测 130-240s 吻合。

## 2. 路径细节（为什么这么贵）

正常 GDR 直通：dmabuf export 一次成功 → NoF IO 直接 DMA 到 GPU 显存。
当前实际路径（每次 block 地址区间）：
```
cuMemGetHandleForAddressRange() → rc=801 (几十十 ms 级驱动调用 + 失败处理)
  → 回退 nvidia_p2p_get_pages / peer-memory 注册（又一次驱动调用 + pin/unpin）
  → 提交 NoF IO
  → 下一个 block 再次重复
```
写路径（save_put）与读路径（load_get）共用此注册路径，因此成对慢。

## 3. 修复方向（按优先级）

| 方案 | 动作 | 预期 |
|---|---|---|
| A（治本） | BIOS 开 Resizable BAR：BAR1 256MB → 32GB+，重跑 GDR 三件套验证 dmabuf export 成功 | rc=801 消失，per-block 开销归零，读带宽回到盘/网络瓶颈（数百 MB/s+） |
| B（A/B 验证用） | `MC_NOF_GPU_STAGING_FALLBACK=1`（host staging memcpy 中转）或调大 `MC_NOF_SUBMIT_CHUNK_BYTES` | 绕过 per-block GPU 注册；牺牲 GPU 直读，但可能比逐 block 注册快一个量级以上 |
| C（参数微调） | `MC_NOF_QPAIRS_PER_SEGMENT`、`MC_NOF_WORKERS` 调优 | 仅在 A/B 之后再做，当前不是瓶颈 |

**建议的验证实验**（环境已保留，随时可做）：
1. 只改一个变量重跑 `--batch smoke-verify --count 2 --concurrency 1`；
2. 对比 load_get avg_ms（当前 130-240s 基线）；
3. 若方案 B 提升显著，先出 B 的完整 32×8 干净数据，同时排期 A 的 BIOS 改造。

## 4. 对 13_2026-12-31_SMOKE_READ_ANALYSIS.md 的修正

- §2 的"density 干扰是 smoke-read 慢化首要嫌疑"需要降级：density 只覆盖前 30 分钟，
  且只在 smoke-read 时段部分重叠；rc=801 回退开销从 09:46 起全程存在，
  **smoke-read 的慢化同样是（或主要是）这个回退开销**，density 是叠加项不是主因。
- §4 的 replay 32×8 数据前半程污染结论保留，但"错峰重跑"优先级让位于方案 A/B——
  不修复 GDR 路径，重跑也一样慢。

## 5. 环境快照（定位时点 13:20）

- kvcache-replay 已停（12:29 kill），产物保留在 `benchmark/replay/c8/`（仅 command/log/selection，无 summary）
- NoF 池 42.7 GB（replay 中途值），零驱逐、零失败维持
- vllm/store/master/target/etcd 全部在线，配置未动
- 探针脚本留在容器 `/tmp/bwprobe*.py`（bwprobe-1231-* / bwprobe2-1231-* 测试键已全部 remove 清理）
