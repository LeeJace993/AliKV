# AliKV NoF · 一页纸总览（整理于 2026-12-31 16:00）

> 本文件是 **唯一文档入口**。文档已全部归并到 `Docs/`（根目录不再散落 md / txt）。
> node1 `/home/yin/AliKV` 是权威仓库，本地副本只读，**严禁反向覆盖**。

**开始测试请读 [codex_guidance.md](runbook/codex_guidance.md)**。第 0–6 步复现两节点 UB + peer-memory，第 7–9 步说明 RDMA、POSIX 和四节点的放行条件。请先将[只读采集清单](runbook/codex_guidance.md#agent)交给 node1 和 node4 的现场 Agent。

## 0. 目录结构（按时间顺序编号）

```
Docs/
├── README.md          ← 本文件：总览 / 脉络 / 阻塞点 / 编译部署流程 / 关键文件
├── runbook/codex_guidance.md  ← 当前操作步骤、八组矩阵与现场采集清单
├── PROGRESS.md        ← 时间线进展 + 专题链接
├── ISSUES.md          ← 问题台账 I-1 ~ I-9（现象→根因→状态→修复文档）
├── 01_2026-12-28_HANDOFF_初始交接.md            初始现场交接（历史）
├── 02_2026-12-28_DRAM_runbook.md               DRAM 场景手册
├── 03_2026-12-28_NOF2N_1228_001_PROGRESS.md    首轮 node1+node3 全记录
├── 04_2026-12-29_Environment_Probe.md          四节点环境只读基线
├── 05_2026-12-29_Images_镜像准备.md             镜像准备
├── 06_2026-12-29_WebUI.md                      WebUI 使用
├── 07_2026-12-29_NOF_SMOKE_0.6B.md             低显存冒烟（Qwen3-0.6B）
├── 08_2026-12-30_NoF_GDR_HANDOFF.md            12-30 冒烟完整现场交接
├── 09_2026-12-30_GDR_HOOK_FIX_REPORT.md        GDR hook 修复报告
├── 10_2026-12-30_GDR_SMOKE_STATUS.md           GDR 修复 6 步链状态
├── 11_2026-12-30_BAR1_32G_RUNBOOK.md           BAR1 256MB→32G 运行时扩容
├── 12_2026-12-30_UMDK_LIBURMA_STATUS.md        UMDK/liburma 现状 + 1230 失败证据链
├── 13_2026-12-31_SMOKE_READ_ANALYSIS.md        冒烟四连复盘
├── 14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md     历史分析，rc=801 与低带宽的因果关系待复验
├── 15_2026-12-31_RUN_RESULTS_SUMMARY.md        ★ 五轮正式测试总表 + 产物路径
├── 16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md     ★ 全链路手动复现（编译→wheel→镜像→容器→回放）
├── 17_2026-12-31_NoF_runbook.md                团队 upstream 版 NoF 操作手册
├── 18_2026-12-31_NoF_peer.md                   ★ 最新方案：纯 peer-memory + 严格整池注册 A/B
├── reference/         ← 原始资料与快照（Official_pipeline.md、容器部署.txt、测试流程.txt、
│                         DRAM_manual.md、node1_files/、connector_src/）
├── legacy/1532/       ← 12-29 Ali_Test 旧快照（旧设计 README、GDR 开启指南、WebUI console 记录）
└── archive/           ← 历史会话导出（仅本地保留，不入库；不作事实来源）
```

---

## 1. 目标

在 Ali 四节点 aarch64 集群上验证：**Mooncake NoF（NVMe-oF over URMA）远程 KV Cache 供给 vLLM（Qwen3-8B）**。
正式口径：**32 任务 × 8 并发 swe-bench forced 回放**（32×8 replay），观测 `save_put` / `load_get` 延迟带宽与 TTFT。

当前拓扑（nof-2node，12-30 起）：

| 节点 | IP | 角色 |
|---|---|---|
| node1 | 141.61.84.245 | vLLM（RTX 4090D 24GB）、kvcache-replay、Prometheus/Grafana、NoF initiator |
| node4 | 141.61.84.151 | etcd、Mooncake Master、NoF target（11 块 7T NVMe） |
| node2 / node3 | .247 / .149 | 本轮不参与（12-28 的 node1+node3 已废弃） |

---

## 2. 脉络（时间线）

| 时间 | 事件 | 结论 | 文档 |
|---|---|---|---|
| 12-28 | 首轮 node1+node3 `nof2n-1228-001` | 环境/镜像/盘接管多重阻塞，12-30 17:40 叫停；转 node1+node4 | `03_2026-12-28_NOF2N_1228_001_PROGRESS.md` |
| 12-29 | 四节点只读摸底 + 编排工具/WebUI 成型 | 盘/驱动/容器/端口基线；`ali_bench.py` 可 dry-run | `04_2026-12-29_Environment_Probe.md`、`17_2026-12-31_NoF_runbook.md`、`06_2026-12-29_WebUI.md` |
| 12-30 白天 | `nof2n-1230-001/002` 失败 | SPDK host 大页误判 `is_gpu_seg=1` → `nvidia_p2p_get_pages -22` → attach rc=-19；GPU 注册本身成功 | `12_2026-12-30_UMDK_LIBURMA_STATUS.md` |
| 12-30 14:27 | **4090D GDR 打通** | GDR 三件套绕过 -22，`REGISTER_VIDMEM status=0x0` | `09_2026-12-30_GDR_HOOK_FIX_REPORT.md`、`10_2026-12-30_GDR_SMOKE_STATUS.md`、`legacy/1532/1533/node1_4090D_GDR开启指南.md` |
| 12-30 | BAR1 256MB→32GB 运行时扩容 | 无需 BIOS 的 procedure 已验证；BIOS 层未做 | `11_2026-12-30_BAR1_32G_RUNBOOK.md` |
| 12-30 晚 | `nof2n-1230-003` smoke | attach 恢复，VMM pin 仍失败，未观察到 NoF 分配 | `15_2026-12-31_RUN_RESULTS_SUMMARY.md` |
| 12-31 08:23–10:20 | **`nof2n-1231-001` 冒烟四连** | 4/4 成功率 100%，**写路径验证通过**（累计 NoF 分配 32.6GB，11 盘均匀） | `13_2026-12-31_SMOKE_READ_ANALYSIS.md` |
| 12-31 11:15–13:20 | 32×8 replay 中途叫停，读带宽待复验 | `load_get` 仅 7–11 MB/s：`cuMemGetHandleForAddressRange` 全程 rc=801（87,763 次），需按批次测量注册开销 | `14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md` |
| 12-31 14:27–15:00 | 复现手册 + 轮次汇总成文 | 全链路手动复现 runbook；五轮结果总表 | `16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md`、`15_2026-12-31_RUN_RESULTS_SUMMARY.md` |
| 12-31 15:18–15:32 | **方向更新（最新）** | 团队给出**纯 peer-memory + 严格整池注册**复验方案（`18_2026-12-31_NoF_peer.md`，需含 Mooncake `08af3931` 的 wheel + 配套 SPDK `44fca8a72`） | `18_2026-12-31_NoF_peer.md`、`17_2026-12-31_NoF_runbook.md` |

---

## 3. 当前状态与阻塞点（截至 12-31 16:00）

### 3.1 现场
- 运行 tag：`nof2n-1231-001`；node4 etcd/master/target + node1 Prometheus 在线。
- node1 `alikv-vllm` 是 **Exited(1) 的失败重建容器**（旧容器已停删）。
- **修复方向已从“方案 B（host staging）”修正为 `18_2026-12-31_NoF_peer.md` 的“纯 peer-memory + 整池注册严格模式”**：
  - `MC_NOF_GPU_REG_MODE=peer`、`MC_NOF_GPU_STAGING_FALLBACK=0`、`MC_NOF_WHOLE_POOL_REGISTER=1`、`MC_NOF_WHOLE_POOL_STRICT=1`，保留 `MC_UB_GPU_MODE=gdr-peermem`、`MC_UB_TRANSPORT_CPU_STAGING=0`；
  - 旧 wheel（含 `b9b6512f`）**不支持严格模式**，需重新编译含 Mooncake `08af3931` 的 wheel + 配套 SPDK `44fca8a72`；
  - 原 `MC_NOF_GPU_STAGING_FALLBACK=1` A/B 方案**作废**（它只对单对象读且 GPU 域解析失败时生效，对批量读写没有强制中转作用）。
  - A/B：A 组 `WHOLE_POOL_REGISTER=0 / STRICT=0`（逐 IO peer 注册）vs B 组 `1/1`（复用已注册 KV 池）；观察 `cuda_read/cuda_write`、`spdk_urma_regs.peer_memory`、`dmabuf/failures/staging_fallbacks`。
  - 注意：本地 `Services-Deployment-ali/cluster.json` 已出现 peer 六项 env，但镜像是旧 tag `202612221419.a09e1bd0c`、拓扑写的是 node3——**以 node1 现场配置为准**。

### 3.2 阻塞点
| 优先级 | 阻塞 | 说明 / 解法 |
|---|---|---|
| 已解除 | ~~VLLM_API_KEY~~ | **VLLM_API_KEY = `local-token`**，写在 `reference/容器部署.txt`（Harbor yaml）与 `01_2026-12-28_HANDOFF_初始交接.md`（vLLM `--api-key local-token`），12-30 各轮也用的是 `VLLM_API_KEY=local-token`。重建容器前 `export VLLM_API_KEY=local-token` 即可；如当初交互设置过别的值，只需 replay `--api-key` 与容器一致。 |
| 高 | **严格整池注册 wheel 尚未构建** | 从 `08af3931`（Mooncake）+ `44fca8a72`（SPDK）构建新 wheel / 新镜像 tag；验证 `python3 -c 'import mooncake.store as s; assert getattr(s, "_nof_strict_pool_supported", False)'`。 |
| 中 | node1 失败容器残留 | 先核实旧轮归属并留证，按原配置和 tag 正常停止后再重建。 |
| 低 | BIOS Resizable BAR 未开 | BAR1 对带宽的影响待测，纯 peer 复验无需先改 BIOS。 |
| 低 | node1 第三方负载 | density benchmark 是叠加干扰项非主因；实验需错峰。 |

---

## 4. 实际编译部署流程（从源码到出数）

| 阶段 | 操作与验收 |
|---|---|
| 构建 | 用 [当前手册](runbook/codex_guidance.md) 第 0–2 步核对 SPDK、UMDK 和 Mooncake。仓库原版 `docs/build_mooncake_930.sh` 默认关闭 CUDA 与 NoF GPU Direct，现场用过修改版。 |
| 镜像 | 第 3 步先定新标签，再用 `build_wheel_nof.sh` 的产物构建 vLLM。runtime 基础镜像决定 Target 能力，独立核对 ID。 |
| 部署 | 第 4–5 步两端预检，确认专用盘和归属。node4 先发起，node1 紧接着启动，复核 Hook、UMDK 和整池日志。 |
| 测量 | 先写再读，确认 NoF 实际读回且零回退，再跑 32×8。第 6 步留证，按原配置停止。 |
| 扩展 | 第 7–9 步核对双传输、主机中转和四节点资源。当前无法直接切换八组。 |

[16 号手册](16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md) 保留历史环境与排错细节。[18 号方案](18_2026-12-31_NoF_peer.md) 定义纯 peer 和严格整池验收。

---

## 5. 关键文件

### 5.1 代码与配置（本地 `8.AliKV/`，权威版在 node1 `/home/yin/AliKV`）
| 路径 | 作用 |
|---|---|
| `ali_bench.py` | 统一入口（precheck/start/health/run/collect/stop/webui/all） |
| `alikv/{nof,services,cluster,deploy,bench,replay,monitor}.py` | 编排核心。核对现场版 Hook 注入与最终渲染，PromQL 在 `monitor.py` |
| `Services-Deployment-ali/cluster.json` | **渲染源**（镜像 tag、env、端口、盘、场景） |
| `images/{prepare.py,Dockerfile,check-*.sh,payload.sh}` | 两阶段镜像构建（runtime + vllm wheel 注入） |
| `mp-yh_ali/{benchmark.py,configs/}` | replay/smoke/terminal/swebench 用例与并发矩阵 |
| `Docs/runbook/codex_guidance.md` | 当前复现步骤、SPDK 单盘对照、RDMA 与 POSIX 缺口 |
| `Docs/18_2026-12-31_NoF_peer.md` | **当前方案**：peer-only + 严格整池注册 A/B |
| `Docs/16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md` | 历史全链路手动复现记录 |

### 5.2 node1 现场关键路径
| 路径 | 内容 |
|---|---|
| `/home/yin/AliKV` | 权威编排仓库 + `outputs/<tag>/` 全部实验产物 |
| `/home/yin/nof/mooncake-vesegment` | Mooncake 源码（含 NoF/GDR 补丁；`docs/build_mooncake_930.sh`） |
| `/home/yin/nof/spdk-cpu` | 发起端历史基线 `44fca8a72`，用哈希比对 `/usr/local/lib/libspdk_nvme.a` |
| `/home/yin/docker-share/umdk-urma-gdr-prefix` | 补丁版 liburma/头文件（容器内挂 `/opt/umdk-gdr`） |
| `/home/yin/kv-build/` | 历次 build / install / wheel-out |
| `/home/yin/ali_analysis/` | 分析/交接文档落盘 |
| `/home/yin/AliKV/outputs/nof2n-1231-001/` | 当前轮产物（vllm mooncake 主日志、benchmark 各批、commands.json） |
| 容器内 `/opt/alikv/libgdr_geforce_hook.so` | GDR hook（`alikv/nof.py` 注入 `LD_PRELOAD`） |

### 5.3 模板端口（现场以渲染结果为准）
vLLM 8000 · Prometheus 19090 · Grafana 13000 · etcd 17779/17780 · Master 17701/17702/17703 · NoF target 4420（URMA）。

---

## 6. 整理说明
- 所有专题文档已按时间顺序平铺编号（`01_` ~ `18_`），根目录与旧 `runbook/`、`reports/` 已合并/去重：`HANDOFF.md` 取 `01_`，`NoF_GDR_HANDOFF_20261230.md` 取 827 行完整版，`UMDK_1230.md` 与 `NODE1_UMDK_LIBURMA_STATUS` 仅换行符不同、合并为 `12_`。
- `reference/` 放原始资料与源码快照，`legacy/1532/` 放 12-29 旧快照，`archive/` 为本地历史会话导出（不入库）；其余只读参考。
- 旧 `PROGRESS.md` 状态与 `ISSUES.md` 已同步修正（VLLM_API_KEY=`local-token`；最新方案见 `18_2026-12-31_NoF_peer.md`）。
