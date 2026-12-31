# NoF 正式测试轮次结果汇总（node1 outputs 留档）

> 采集：2026-12-31 15:00 CST，来源 node1 `/home/yin/AliKV/outputs/`（权威）。每轮的完整原始产物在 node1 对应目录，本表是索引与结论。
> 各轮详情文档见文末链接。

## 1. 轮次总表

| 轮次 tag | 日期 | 节点组合 | 批次 | 结果 | 结论/根因 |
|---|---|---|---|---|---|
| nof2n-1228-001 | 12-28→12-30 | node1+node3 | replay 32×8 | ❌ 中途叫停 | 多环节阻塞（盘接管/镜像/GDR）；完整时间线见 PROGRESS 文档 §14 恢复点 |
| nof2n-1230-001 | 12-30 | node1+node4 | replay 32×8 | ❌ errors: `['回放结束后未观察到 NoF 分配', 'mooncake-master down']` | UMDK 段注册问题（见 NODE1_UMDK_LIBURMA_STATUS §0：SPDK host 大页缓冲被误判 is_gpu_seg=1 → nvidia_p2p_get_pages -22 → attach rc=-19） |
| nof2n-1230-002 | 12-30 | node1+node4 | replay 32×8 | ❌（replay c8 无 summary.json，仅 replay.log/selection；进程级失败） | 同上——UMDK_LIBURMA_STATUS 实测 001/002 均断在 NoF 数据通路；对照：GPU KV cache 注册（5.09GiB）成功，失败的是 SPDK host 大页段误判 |
| nof2n-1230-003 | 12-30 | node1+node4 | smoke | ❌ errors: `['回放结束后未观察到 NoF 分配']`（218s） | 后续现场日志确认 attach 成功，VMM 指针在工作线程缺少 CUDA context，pin 返回 -5，见 [I-2](ISSUES.md) |
| **nof2n-1231-001** | **12-31** | **node1+node4** | **冒烟四连 + replay 32×8** | **冒烟 4/4 ✅；replay 中途叫停（kill -15）** | **当前轮**。详见 §2 |

## 2. 当前轮 nof2n-1231-001 明细（12-31）

冒烟四连（同配置 2 任务×1 并发，seed 20261011，forced）全部成功，**NoF 写路径验证通过**：

| 批次 | 耗时 | errors | 备注 |
|---|---|---|---|
| smoke/c1 | 512.4s | 0 | 53 条请求全 success；NoF 分配 18.7GB |
| smoke-repeat/c1 | 495.4s | 0 | 复跑一致性 OK |
| smoke-write/c1 | 504.1s | 0 | |
| smoke-read/c1 | 1019.1s | 0 | **TTFT p50 9.4s（其他批次 ~143ms）**——density 干扰+rc=801 回退叠加，见 SMOKE_READ_ANALYSIS 与 ROOT_CAUSE |
| replay/c8（32×8） | 7559.8s（被 kill） | 1：`回放 exit=-15（kill）` | 12:29 手动 kill（用户叫停，定位带宽根因）。产物保留 `benchmark/replay/c8/`（command/log/selection，无 summary） |

**当时状态**：服务栈（node4 etcd/master/target + node1 prometheus）保留在线；alikv-vllm 为 Exited 失败重建容器（卡 VLLM_API_KEY）。后续已确认测试 token，改按[纯 peer 对照](runbook/codex_guidance.md)复验注册开销。

## 3. 关键产物路径速查（node1）

```
/home/yin/AliKV/outputs/nof2n-1231-001/
├── node1/commands.json          # 每个容器的完整 docker run（手动复现兜底）
├── node1/vllm/mooncake/         # mooncake 主日志（INFO.*, 66MB, rc=801 证据）
├── benchmark/{smoke,smoke-repeat,smoke-write,smoke-read,replay}/
│   └── cN/{summary.json, replay-command.json, replay.log, metrics.csv, counters.json, window.json}
└── benchmark/smoke/c1/summary-swe-bench-n2-c1.json   # 53 requests_measured_success

node4: /home/yin/AliKV/outputs/nof2n-1231-001/node4/commands.json  # etcd/master/target 命令
```

## 4. 各轮详情文档

| 轮次 | 文档 |
|---|---|
| nof2n-1228-001 | [03_2026-12-28_NOF2N_1228_001_PROGRESS.md](03_2026-12-28_NOF2N_1228_001_PROGRESS.md)（289 行补录版 + 本地 353 行增补版） |
| nof2n-1230-001/002 | [12_2026-12-30_UMDK_LIBURMA_STATUS.md](12_2026-12-30_UMDK_LIBURMA_STATUS.md)（265 行，node1 `/home/yin/ali_analysis/` 权威版，12-30 22:20）——UMDK/liburma/GDR 现状与两轮失败证据链 |
| nof2n-1230-003 | 同上 + [09_2026-12-30_GDR_HOOK_FIX_REPORT.md](09_2026-12-30_GDR_HOOK_FIX_REPORT.md)（当晚 GDR 修复） |
| nof2n-1231-001 | [13_2026-12-31_SMOKE_READ_ANALYSIS.md](13_2026-12-31_SMOKE_READ_ANALYSIS.md)（冒烟四连复盘）+ [14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md](14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md)（replay 带宽根因） |
