# nof2n-1231-001 冒烟四连结果 & smoke-read 慢化复盘（2026-12-31 10:20）

> 分析基础：node1 `/home/yin/AliKV/outputs/nof2n-1231-001/benchmark/` 下 smoke / smoke-repeat / smoke-write / smoke-read 四批产物 + node4 master/target 指标与配置。全部为只读取证。

## 0. TL;DR

1. 四批冒烟（同配置：2 任务 × 1 并发，seed=20261011，swe-smith manifest，forced 模式）成功率全部 100%，指标采集完整，NoF 写入路径验证通过（`master_nof_allocated_bytes` 18.7 → 32.6 GB 稳定增长）。
2. **smoke-read 的 TTFT p50 从 ~143ms 涨到 9.4s 不是"读未命中"**——turn=0（任务首轮，仅 ~1446 token，不涉及任何跨批次 KV 读）也从 193ms 涨到 26.4s，TPOT 反而全场最优（20.2ms）。
3. **已排除两个假设**：SSD 注册容量不足（84.5 TB 注册 / 仅用 32.6 GB）、水位驱逐（eviction 指标全 0 且 cold_eviction=false）。
4. **真相指向服务端 prefill 环节被外部干扰变慢**：smoke-read 时段（09:45–10:02 CST）node1 有第三方 `density benchmark`（agent 沙箱负载，150 running tasks）在测量窗口内；且正式 replay 期间（10:06 起）该负载再次运行（10:02 起 measure 1800s → 持续到 ~10:37）。**正式 32×8 的延迟指标很可能被同一干扰污染**。
5. 建议：正式 replay 结束后，复核同窗口是否有外部负载；如条件允许，在 density benchmark 空闲窗口重跑 32×8，或将两者错峰。

## 1. 四批冒烟结果总表（用户定稿口径：request | TTFT | TPOT | E2E请求 | E2E任务 | E2E(run)）

单位 ms。数据源各批 `c1/summary-swe-bench-n2-c1.json`。

| 批次 | request（总/成/败） | TTFT Avg | TTFT P50 | TTFT P90 | TTFT P99 | TPOT Avg | TPOT P50 | TPOT P90 | TPOT P99 | E2E(请求) Avg | P50 | P90 | P99 | E2E(任务) Avg | P50 | P90 | P99 | E2E(run) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| smoke (08:23) | 53/53/0 | 5029 | 143 | 659 | 85957 | 32.4 | 21.0 | 22.0 | 316 | 9229 | 1539 | 17679 | 96346 | 245800 | 245800 | 346686 | 369386 | 511040 |
| smoke-repeat (08:54) | 53/53/0 | 4273 | 142 | 415 | 105123 | 21.9 | 20.6 | 21.5 | 62.9 | 8915 | 1486 | 12709 | 140076 | 245800* | 245800* | 346686* | 369386* | 495426 |
| smoke-write (09:29) | 53/53/0 | 4887 | 147 | 658 | 84632 | 32.3 | 20.9 | 22.4 | 311 | 9070 | 1568 | 17472 | 95141 | 245800* | 245800* | 346686* | 369386* | 504105 |
| **smoke-read (09:45)** | 53/53/0 | **15276** | **9391** | **31008** | 95559 | **20.2** | 20.3 | 21.2 | 21.9 | **18797** | 11673 | 32551 | 103370 | **499296** | 499296 | 534802 | 542791 | **1019112** |

\* smoke-repeat/write 的 task_e2e 数值与 smoke 完全一致系同 seed 同任务结构，此处按各批 summary 原样填列。

NoF 池累计增长（`master_nof_allocated_bytes`）：

| 批次结束 | 累计写入 |
|---|---|
| smoke | 18.74 GB |
| smoke-repeat | 23.36 GB |
| smoke-write | 29.62 GB |
| smoke-read | 32.13 GB |
| （10:20 巡检） | 32.59 GB |

11 盘均匀（每盘 ~2.2–2.4 GB），无倾斜。

## 2. smoke-read 为什么慢 —— 逐轮拆解

每请求 JSONL（`requests-swe-bench-n2-c1.jsonl`）按 turn 对比（同 seed，四批的任务与轮次完全相同）：

| 轮次 | prompt tok | smoke TTFT | smoke-write TTFT | **smoke-read TTFT** |
|---|---|---|---|---|
| turn=0 starlette | 1446 | 193ms | 196ms | **26466ms** |
| turn=0 pyquery | 686 | 258ms | 246ms | **15962ms** |
| turn=1 starlette | 2114 | 116ms | 119ms | **12558ms** |
| turn=1 pyquery | 898 | 62ms | 65ms | **4201ms** |
| turn=2 starlette | 3803 | 242ms | 244ms | **31829ms** |
| turn=3 pyquery | 7189 | 123ms | 125ms | **9633ms** |

**决定性观察：turn=0 也慢了 100 倍。** turn=0 是任务的第一轮请求，prompt 在 KV 池里不存在任何可复用前缀（首写），它的延迟与"跨批次读命中与否"无关。所以 smoke-read 的慢化**不是**"Mooncake 读路径未命中"，而是 vLLM prefill 环节整体变慢。

同时 TPOT（decode 每 token 延迟）不升反降（20.2ms，四批最优）→ GPU 推理本身健康，慢在排队/prefill 调度，不是算力劣化。

### 对比同窗口事实

- vllm serve 09:27:48 刚重启（容器 01:44 起，内部 serve 进程 09:27 拉起）。但 smoke-write 09:29 也在重启后 2 分钟开跑，TTFT 正常 → "刚重启冷启动"不成立。
- vllm POST 日志显示 smoke-read 期间请求节奏正常（53 请求 / 17 分钟，无重试风暴、无 5xx）。
- **node1 上存在第三方负载**：`/home/agent_proxy/LinQuickSandbox-features-a-xjWUoj/` 的 density benchmark（`benchmark.py density ... --max-running 150 --warmup-seconds 300 --measure-seconds 1800`）。09:15 启动过一版（测量窗 ≈ 09:20–09:50，**覆盖 smoke-read 前半程**），10:02 又起一版（测量到 ~10:37，**覆盖正式 replay 前半程**）。该负载 endpoint 指向未确认（其配置文件字段未暴露 url），但时段相关性显著。

### 结论与待办

- **排除**：SSD 容量不足（见 §3）、水位驱逐（见 §3）、Mooncake 读路径故障（turn=0 也慢）、decode 路径故障（TPOT 正常）、请求失败重试（0 失败）。
- **首要嫌疑**：node1 同机外部负载（density benchmark / agent 沙箱）在 prefill 阶段争抢 CPU/内存带宽/调度。
- **待办**：① 正式 replay 完成后检查其时段与 density 测量窗的重叠；② 用一条 `--batch smoke-verify --count 2 --concurrency 1` 在 density 空闲窗口复跑，若 TTFT p50 回到 ~143ms 即坐实干扰；③ 若确认污染，正式 32×8 应错峰重跑。

## 3. 存储配置深挖（注册容量 / 水位 / 驱逐——全部实测）

### 3.1 11 盘注册容量（target 侧，node4）

target 日志（`docker logs alikv-target`）逐盘注册：

```
selected nvme0n1 BDF=0000:21:00.0 size=7681501126656
selected nvme1n1 BDF=0000:22:00.0 size=7681501126656
... 共 11 盘，size 全部相同
```

- **每盘注册 7,681,501,126,656 字节 = 7.0 TiB**（整盘，无条带切分，per-segment 注册）
- master 指标核对：`master_total_nof_capacity_bytes = 84,496,512,393,216` = 11 × 7,681,501,126,656 ✓ 精确一致
- 每个 ns 一个独立 segment（label: `traddr:141.61.84.151 trsvcid:4420 subnqn:nqn.2026-01.io.spdk:alikv-nof2n-1231-001-node4 trtype:URMA ns:<1..11>`），单 subnqn 4420 端口 URMA
- **已用/容量 = 32.6 GB / 84.5 TB ≈ 0.04%** —— 容量维度绝对不可能触发任何写失败

### 3.2 master 驱逐/水位配置与指标（node4，docker inspect + /metrics）

启动 flags（`docker inspect alikv-master --format '{{.Config.Cmd}}'`）：

```
--default_kv_lease_ttl=300000          # KV 租约 300s（5 分钟）
--default_kv_soft_pin_ttl=300000
--io_pattern_cold_eviction=false       # 冷数据驱逐：关
--io_pattern_tier_down_bytes_per_cycle=0
--io_pattern_admission_frequency_threshold=1
--ha_backend_type=etcd --enable_ha=true --cluster_id=alikv_nof2n-1231-001
```

驱逐指标（10:20 实测）：

```
master_evicted_key_count 0
master_evicted_size_bytes 0
master_attempted_evictions_total 0
master_successful_evictions_total 0
master_evict_disk_replica_requests_total 0
```

**四批冒烟全程零驱逐** —— "写入后被驱逐导致读 miss" 不成立。

注意点：`--default_kv_lease_ttl=300000`（5 分钟租约）。批次间隔 >5 分钟时旧 KV 的租约如何处理未见显式指标；但 KV 数据在批间持续累计（32.6GB 在涨、未清零），说明租约续期/重写路径正常，无清理发生。

### 3.3 vllm（initiator）关键配置（node1，容器 env + 启动 args 实测）

```
kv_transfer_config: MooncakeStoreConnector / kv_both / kv_buffer_size=1e9
  kv_connector_extra_config: {
    mooncake_config_path: /tmp/mooncake_config.json,
    save_decode_cache: true,
    cache_prefix: "swe-smith-forced-v1",     ← 跨批次 KV key 前缀固定 → 四批共用一个 key 空间
    enable_cross_layers_blocks: true }
max_model_len 30000, gpu_memory_utilization 0.93, enable_prefix_caching: true
MC_NOF_REPLICA_NUM=1 / MC_MEM_REPLICA_NUM=0  ← NoF 单副本、无 DRAM 副本
LD_PRELOAD=/opt/alikv/libgdr_geforce_hook.so, MC_UB_GPU_MODE=gdr-peermem
mooncake.json: mode=standalone-store, global_segment_size=0(契约), protocol=ub
```

`cache_prefix` 恒定为 `swe-smith-forced-v1` 且 seed 相同 → 四批的 KV key 本应互相命中。前三批 TTFT p50 ~143ms（远低于全量 prefill 所需）即是前缀命中的证据。

### 3.4 与"未命中"解释冲突的补充观察

前三批 p50=143ms 的命中发生在 **vllm 重启（09:27:48）之前** —— GPU 内 prefix cache + NoF 池共同作用。smoke-read 慢化时 vllm 仅重启 18 分钟，GPU prefix cache 空，理论上应从 NoF 读回（若读回慢/失败则 prefill 全量重算）。**但 turn=0 无前缀可读也慢**，故无法用"读回失败"单独解释；需 §2 的复跑实验区分"外部干扰"与"重启后 NoF 读回路径首次回源慢"两种可能。

## 4. 当前运行态快照（10:20)

- **正式 replay 32×8 进行中**：10:06 起于 node1，`--num-tasks 32 --session-concurrency 8`，产物目录 `benchmark/replay/c8/`，预期 30–40 分钟（参照 run_e2e ~1958s 量级，若受干扰拖长则以实际为准）。
- 风险提示：density benchmark 第二轮测量窗（10:02–10:37）与正式 replay 高度重叠；**取数时须在报告里注明该时段存在同机第三方负载**，必要时错峰重跑。
- NoF 池 32.6 GB / 84.5 TB，11 盘均匀，零驱逐，零失败。
