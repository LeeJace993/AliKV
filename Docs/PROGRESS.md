# AliKV NoF 项目进展总览

> **入口已迁移**：最新整理的一页纸总览（含最新方向、阻塞点、编译部署流程、关键文件与文档去重）见 [README.md](README.md)。
> 本文件保留时间线细节与专题链接；§3“当前状态”已更新（staging 方案已被 `18_2026-12-31_NoF_peer.md` 的 peer-only + 严格整池注册方案取代）。
>
> 更新：2026-12-31。本文件是所有文档的入口索引。按时间线看进展直接读 §2；找某个问题的细节去 §3 或 ISSUES.md。

## 1. 项目目标

在 Ali 四节点 aarch64 集群上复现：**Mooncake NoF（NVMe-over-Fabrics URMA）远程 KV Cache** 供给 vLLM（Qwen3-8B）——正式口径为 32 任务 × 8 并发 swe-bench forced 回放（32×8 replay），观测读/写带宽与 TTFT。

- node1（141.61.84.245）：vLLM（4090D 24GB）、回放、Prometheus
- node4（141.61.84.151）：etcd、Master、target（11 盘 NVMe）
- node2/node3：本轮不参与（nof-2node 场景）

权威仓库在 node1 `/home/yin/AliKV`（git）；本地 Windows 副本仅为工作区，**严禁反向覆盖 node1**。

## 2. 时间线进展（五轮正式测试全览见 [15_2026-12-31_RUN_RESULTS_SUMMARY.md](15_2026-12-31_RUN_RESULTS_SUMMARY.md)）

| 日期 | 事件 | 详情文档 |
|---|---|---|
| 12-28 | 首次两节点正式测试 **nof2n-1228-001**（node1+node3，后被叫停） | [03_2026-12-28_NOF2N_1228_001_PROGRESS.md](03_2026-12-28_NOF2N_1228_001_PROGRESS.md) |
| 12-29 | 四节点环境只读调查（盘/驱动/端口/容器基线） | [04_2026-12-29_Environment_Probe.md](04_2026-12-29_Environment_Probe.md) |
| 12-30 | **nof2n-1230-001/002**（node1+node4）两次 replay 均失败于 NoF 数据通路：SPDK host 大页缓冲被误判 `is_gpu_seg=1` → `nvidia_p2p_get_pages -22` → attach rc=-19 | [12_2026-12-30_UMDK_LIBURMA_STATUS.md](12_2026-12-30_UMDK_LIBURMA_STATUS.md) |
| 12-30 | **4090D GDR 打通**：`nvidia_p2p_get_pages -22` 用 `libgdr_geforce_hook.so`（LD_PRELOAD）解决，首次返回 success；nof2n-1230-003 smoke 仍失败（attach 已恢复，VMM pin 待修复） | [09_2026-12-30_GDR_HOOK_FIX_REPORT.md](09_2026-12-30_GDR_HOOK_FIX_REPORT.md)、[10_2026-12-30_GDR_SMOKE_STATUS.md](10_2026-12-30_GDR_SMOKE_STATUS.md) |
| 12-30 | BAR1 256MB→32GB 运行时扩容验证（无需 BIOS，`0000:a5:00.0`） | [11_2026-12-30_BAR1_32G_RUNBOOK.md](11_2026-12-30_BAR1_32G_RUNBOOK.md) |
| 12-31 | **nof2n-1231-001**（当前轮）冒烟四连：成功率 100%，NoF 写路径验证通过；smoke-read 慢化复盘 | [13_2026-12-31_SMOKE_READ_ANALYSIS.md](13_2026-12-31_SMOKE_READ_ANALYSIS.md) |
| 12-31 | 正式 32×8 replay 中途叫停；load_get 读带宽仅 7–11 MB/s，观察到大量 rc=801，需复验注册开销 | [14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md](14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md) |
| 12-31 | 全链路手动复现 runbook 编写完成（编译→wheel→镜像→容器→回放），已同步 node1/node4 | [16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md](16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md) |

## 3. 当前状态（2026-12-31 16:00 快照）

[矩阵与复现手册](runbook/codex_guidance.md) 已补充两端 SPDK 核验、纯 peer 复现和 RDMA/POSIX 缺口。现场待补的信息见[附录 A](runbook/codex_guidance.md#agent)。

**待决（12-31 16:00 修正）**：修复方向改为已并入 Docs 的 [18_2026-12-31_NoF_peer.md](18_2026-12-31_NoF_peer.md)（纯 peer-memory + 严格整池注册），需先构建含 Mooncake `08af3931` + SPDK `44fca8a72` 的新 wheel/镜像；VLLM_API_KEY 已知为 `local-token`（见 [reference/容器部署.txt](reference/容器部署.txt)、ISSUES I-7），不再是阻塞。

**服务栈**（node4 etcd/master/target + node1 prometheus 在线；node1 alikv-vllm 是 Exited 的失败重建容器，待处理）。

## 4. 问题与瓶颈清单

见 [ISSUES.md](ISSUES.md)——每个问题的现象/根因/状态/修复文档链接。

## 5. 文档地图

### 操作手册（怎么跑）
| 文件 | 内容 |
|---|---|
| [16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md](16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md) | 历史全链路手动复现：Mooncake 编译（cmake 开关）→ wheel 打包 → 镜像构建与 wheel 注入 → 容器启动（ali_bench.py + 手动 docker run 兜底）→ GDR 三件套 → 回放实验 → 停止。含踩坑表与 [OK] 判据 |
| [17_2026-12-31_NoF_runbook.md](17_2026-12-31_NoF_runbook.md) | NoF 场景操作手册（WebUI 配置、precheck/start/health/run/collect/stop 流程、端口表、留证要求） |
| [11_2026-12-30_BAR1_32G_RUNBOOK.md](11_2026-12-30_BAR1_32G_RUNBOOK.md) | node1 BAR1 256MB→32G 运行时扩容 procedure（无需 BIOS） |
| [07_2026-12-29_NOF_SMOKE_0.6B.md](07_2026-12-29_NOF_SMOKE_0.6B.md) | 低显存冒烟（Qwen3-0.6B，4090D 被占时用） |
| [02_2026-12-28_DRAM_runbook.md](02_2026-12-28_DRAM_runbook.md) / [05_2026-12-29_Images_镜像准备.md](05_2026-12-29_Images_镜像准备.md) / [06_2026-12-29_WebUI.md](06_2026-12-29_WebUI.md) | DRAM 场景手册 / 镜像准备 / WebUI 使用 |

### 调查报告（发生了什么、为什么）
| 文件 | 内容 |
|---|---|
| [15_2026-12-31_RUN_RESULTS_SUMMARY.md](15_2026-12-31_RUN_RESULTS_SUMMARY.md) | **轮次结果总表**：五轮正式测试（1228-001/1230-001~003/1231-001）的批次/结果/根因索引，node1 outputs 产物路径速查 |
| [14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md](14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md) | 历史低带宽分析。每块 300 ms 的推断缺少批次计时证据，见 I-6 |
| [12_2026-12-30_UMDK_LIBURMA_STATUS.md](12_2026-12-30_UMDK_LIBURMA_STATUS.md) | nof2n-1230-001/002 两轮失败证据链：UMDK/liburma/GDR 现状（SPDK host 段被误判 is_gpu_seg → -22 → attach rc=-19）；node1 `/home/yin/ali_analysis/` 为权威源 |
| [13_2026-12-31_SMOKE_READ_ANALYSIS.md](13_2026-12-31_SMOKE_READ_ANALYSIS.md) | 12-31 冒烟四连复盘（其 density 干扰结论已被上一份降级为叠加项，见其 §4） |
| [09_2026-12-30_GDR_HOOK_FIX_REPORT.md](09_2026-12-30_GDR_HOOK_FIX_REPORT.md) | 4090D GDR hook 修复报告（-22 → REGISTER_VIDMEM status=0x0） |
| [10_2026-12-30_GDR_SMOKE_STATUS.md](10_2026-12-30_GDR_SMOKE_STATUS.md) | GDR 修复 6 步链状态总览（前 5 步 ✅，BAR1 为剩余瓶颈） |
| [08_2026-12-30_NoF_GDR_HANDOFF.md](08_2026-12-30_NoF_GDR_HANDOFF.md) | 12-30 冒烟完整现场交接（含配套源码索引） |
| [03_2026-12-28_NOF2N_1228_001_PROGRESS.md](03_2026-12-28_NOF2N_1228_001_PROGRESS.md) | nof2n-1228-001 首轮两节点正式测试全记录（时间线+命令+报错+修复） |
| [04_2026-12-29_Environment_Probe.md](04_2026-12-29_Environment_Probe.md) | 四节点环境只读调查基线（盘/驱动/容器/端口） |
| [01_2026-12-28_HANDOFF_初始交接.md](01_2026-12-28_HANDOFF_初始交接.md) | 12-28 初始交接（历史事实清单，含 JD 场景对照） |

### 其他目录
| 位置 | 内容 |
|---|---|
| `reference/connector_src/` | vllm MooncakeStoreConnector 源码快照（8 个 py，分析用） |
| `reference/node1_files/` | node1 早期脚本快照（已被 node1 `/home/yin/AliKV` 权威版取代，仅供追溯） |
| `reference/` | Official_pipeline、测试流程.txt、容器部署.txt、DRAM_manual.md |
| `archive/sessions/` | 历史会话导出（仅供追溯，不作为事实来源） |
| `legacy/1532/` | 12-29 Ali_Test 旧快照（旧设计 + GDR 开启指南） |
| `Services-Deployment-ali/` | **渲染源 cluster.json**（改环境变量的正确位置）+ nof 脚本 |
| `alikv/` + `ali_bench.py` | 编排器代码（node1 上是权威版） |

## 6. 快速命令速查

```bash
# SSH 模板（本机 Git bash）
SSH="/c/Program Files (x86)/Git/bin/ssh.exe"
"$SSH" -i /c/Users/y00988740/.ssh/urma_diag_key -o StrictHostKeyChecking=no -o ConnectTimeout=15 root@141.61.84.245 "命令"

# 节点：node1=141.61.84.245  node2=.247  node3=.149  node4=.151

# 部署/回放（node1 /home/yin/AliKV，NODE 各自改）
SCENE=nof-2node; TAG=<tag>; NODE=node1
args=(--scenario "$SCENE" --tag "$TAG" --node "$NODE" -c Services-Deployment-ali/cluster.json)
python3 ali_bench.py precheck "${args[@]}"   # 预检
python3 ali_bench.py start    "${args[@]}"   # 启动（node4 先、node1 后）
python3 ali_bench.py health   "${args[@]}"   # 健康检查
python3 ali_bench.py run      "${args[@]}" --batch smoke --count 2 --concurrency 1   # 冒烟
python3 ali_bench.py collect  "${args[@]}"   # 采集留证
python3 ali_bench.py stop     "${args[@]}"   # 停止+恢复盘驱动
```
