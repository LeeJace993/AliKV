# Ali 场景流程设计（场景二 DRAM）

> 依据：`wikis/容器部署.txt`、`wikis/测试流程.txt` + 对 node1-4 的只读探测（容器 / 挂载 / 脚本 / 端口）。
> 目标：把 Ali 现在的"手工逐条 `docker exec` 敲命令"流程，类比 JD 的
> `Services-Deployment-*` + `mp-yh_*` 两套工具，整理成可编排、可复现、可采集的流程。

---

## 1. JD 流程 ↔ Ali 流程 映射

| 维度 | JD 场景（参照） | Ali 场景（本目录） |
| --- | --- | --- |
| 运行形态 | k8s 集群：`k8s-controller` + pod（`kubectl cp/exec`） | 宿主机 Docker 容器（4 台裸机，`docker exec`） |
| 服务部署管理 | `Services-Deployment-vseg_readcache_bench_pressure_v8.back`：FastAPI(8310) + `cluster.json` + `services/<svc>/service.json` + 下发脚本 + 实例状态机 | `ali_bench.py`（见 §4）+ `configs/dram.json`：节点/容器/脚本/端口声明式配置 + 分阶段编排 |
| 服务定义 | `service.json`（name/description/workspace/start/stop/variables/nodes） | `configs/*.json` 里的 `stack[]`（name/nodes/container/workdir/script/log/ports） |
| 测试编排 | `mp-yh_vseg_readcache_bench_pressure_v8.back/benchmark.py` + `configs/` + `outputs/` | `ali_bench.py --stage`（precheck → monitor → start → health → harbor → collect → cleanup）+ `outputs/` |
| 集群描述 | `cluster.json`（node1-4 + k8s-controller，ssh key `urma_diag_key`） | `configs/dram.json` 中 `nodes`：node1-4 同一份 ssh key |
| 节点/容器 | pod 每轮新建 | 容器常驻（`RestartPolicy=always`），只重启进程 / 清日志 |
| 数据采集 | `outputs/<run>/` + `log-report.html` | `outputs/<run_id>/`：mooncake 日志（`docker cp`）+ spdiag + grafana CSV + 分析报告 |
| 变量冻结 | service.json `variables` 快照写入实例 | `configs/*.json` 本身就是快照（不存在节点侧变量） |

**关键差异**：JD 的"部署层"负责建 pod / 下发脚本 / 变量；Ali 的容器已经常驻且脚本全都挂在共享目录
`/home/w50061600/share` → 容器内 `/workspace/share`，所以 Ali 的"部署层"退化成
**容器存活与挂载校验**，主要工作量在"运行编排 + 采集"。

---

## 2. Ali 物理拓扑（只读探测确认）

```
node1 141.61.84.245  ── prometheus / grafana（监控面，docker start 即可）
                     ── codeagent-mooncake-master-1   （50055 RPC / 18015 metadata / 19005 metrics）
                     ── codeagent-vllm-1              （Qwen3-8B，:8000）
node2 141.61.84.247  ── codeagent-mooncake-ssd-client-1（:8975）
                     ── codeagent-vllm-qwen3.8-1      （Qwen3.8-27B-FP8）
                     ── Harbor 控制面（/home/s30085340/codeagent，venv ~/venvs/harbor）
node3 141.61.84.149  ── codeagent-mooncake-ssd-client-1
node4 141.61.84.151  ── codeagent-mooncake-ssd-client-1
```

- 共享目录（全部容器）：宿主 `/home/w50061600/share` → 容器 `/workspace/share`（脚本 + `Qwen3-8B/` 模型）
- 容器规格：`network_mode=host`、`privileged=true`、`/dev:/dev`、`/mnt/hugepages`、`/mnt/ssd`、
  `/usr/local/cuda-12.9:/usr/local/cuda`、内存 144GiB、`RestartPolicy=always`
- URMA/UB：`device_names=bonding_dev_0`、`MC_URMA_TRANS_MODE=RM`、`LD_PRELOAD=/usr/lib64/liburma.so`
- Prometheus（245）：`/home/p50065573/prometheus.yml` 抓 `141.61.84.245:8000/metrics`（vllm）与
  `141.61.84.245:19005/metrics`（mooncake-master），`scrape_interval: 1s`；**数据只保留 15 天**
- 分析脚本（245）：`/home/p50065573/grafana_export_v6_Benchmark.py`、`/home/p50065573/analysis_log/scripts/mooncake_batch_analyze.py`

---

## 3. 场景二 DRAM 端到端流程（8 步）

对应 `wikis/测试流程.txt` 的 1-7 步 + 数据清理，顺序不可乱：

| # | 阶段 | 节点 | 动作 | 判定成功 |
| --- | --- | --- | --- | --- |
| 0 | `precheck` | 全部 | ① 上一轮 mooncake 日志已采集（`outputs/<last>/` 存在）② 无残留 vllm / mooncake_master / mooncake_client 进程 ③ 容器存在且运行 | 无残留进程、容器 Up |
| 1 | `monitor up` | node1 | `docker start prometheus` / `docker start grafana` | `:9090` `:3000` 可达 |
| 2 | `cleanup logs` | 全部 | 各容器 `rm -rf /var/log/mooncake/*`；`/mnt/ssd/*` | 目录为空 |
| 3 | `start master` | node1 | `docker exec codeagent-mooncake-master-1 bash -lc 'cd /workspace/share && bash run_master_dram.sh > /var/log/mooncake/dram_master.log 2>&1 &'` + `spdiag start` | 50055/18015/19005 监听 |
| 4 | `start client` | node2/3/4 | 各节点 `codeagent-mooncake-ssd-client-1` 内 `bash run_dram_client.sh > /var/log/mooncake/dram_client.log 2>&1 &` + `spdiag start` | 三节点均启动，段大小 128GiB（`--global_segment_size=137438953472`） |
| 5 | `start vllm` | node1（Qwen3-8B）<br>node2（Qwen3.8-27B） | `bash start_vllm_mooncake_ub_force.sh`（日志 `vllm_8b.log`）<br>`bash start_vllm_qwen3.8_mooncake_ub.sh` + `spdiag start` | `:8000/v1/models` 返回 `Qwen3-8B` |
| 6 | `health` | node1 | Prometheus `/api/v1/targets` 中 vllm、mooncake-master 均 `health=up`（绿色） | 两个 target 全绿 |
| 7 | `harbor` | node2 | `cd /home/s30085340/codeagent && source ~/venvs/harbor/bin/activate && ./run_terminal_batch.sh 89 32`（或 `./run_swebench_batch.sh 128 128`） | `harbor view jobs --host 141.61.84.247` 有 job 产出 |
| 8 | `collect` | node1（+node2） | ① 各容器 `spdiag show` ② `docker cp <c>:/var/log/mooncake/.` 到 `/home/p50065573/analysis_log/...` ③ `mooncake_batch_analyze.py` ④ `grafana_export_v6_Benchmark.py -from .. -to .. -o output` ⑤ scp 回本地 | `outputs/<run_id>/` 齐全 |
| 9 | `cleanup` | 全部 | `pkill -f mooncake_client` / `pkill -f mooncake_master`（停 vllm）；`rm -rf /var/log/mooncake/* /mnt/ssd/*`；删 node2 上 harbor 残留 `__env-main` 容器 | 进程清空、目录空 |

> DRAM 场景注意：client 启动参数 `--enable_offload=false`、`--global_segment_size=137438953472`（128GiB/节点）；
> master 启动参数 `--enable_offload=false --eviction_high_watermark_ratio=0.9`。
> 场景一（HBM）只启 vllm：`start_vllm_back.sh`；场景三（SSD）换 `run_master.sh` / `run_ssd_client.sh`（2GB/节点 + `/mnt/ssd`）。
> 三场景只差"脚本名 + 是否启 mooncake"，因此编排层只用一份配置切换 `scenario`。

---

## 4. 编排层设计（`ali_bench.py`）

类比 `mp-yh` 的 `benchmark.py`：本地（Windows Git bash）发起，通过 `ssh.exe` 驱动远端
`docker exec`，结果落到本地 `outputs/<run_id>/`。

```
9.Ali_Test/
├── wikis/                     # 已拷入的 wiki 原文
├── README.md                  # 本文件
├── configs/
│   └── dram.json              # 场景配置（节点 / 容器 / 启动脚本 / 端口 / 采集清单）
├── ali_bench.py               # 编排入口（std-lib only，ssh.exe 走本地）
├── runbook/                   # 手工兜底命令（对应 wiki 原步骤）
└── outputs/                   # <run_id>/ 采集产物
```

子命令（阶段与 §3 一一对应）：

```bash
python ali_bench.py precheck  -c configs/dram.json
python ali_bench.py monitor   -c configs/dram.json --action up
python ali_bench.py clean-logs -c configs/dram.json
python ali_bench.py start     -c configs/dram.json --stack master,client,vllm
python ali_bench.py health    -c configs/dram.json
python ali_bench.py harbor    -c configs/dram.json --suite terminal --count 89 --concurrency 32
python ali_bench.py collect   -c configs/dram.json --tag mc-dram-r1 --from "2026-12-28 10:00:00" --to "2026-12-28 11:00:00"
python ali_bench.py cleanup   -c configs/dram.json
python ali_bench.py all       -c configs/dram.json --tag mc-dram-r1 --dry-run
```

- `--dry-run` 只打印将要执行的 ssh 命令，用于改配置后核对；
- `ssh` 复用 `urma_diag_key`，与 JD `cluster.json` 同口径；
- 阶段之间不自动推进（除 `all` 外），失败即停并保留现场，便于对照 wiki 手查；
- 与 JD `Services-Deployment` 的 WebUI 对应关系：此处以 CLI 落地等价能力；若需要 WebUI，
  可把 `configs/*.json` 直接喂给 Services-Deployment 的 `service.json` 模型（字段语义见 §1 映射表）。

---

## 5. 与 JD 的落地对照（要做成 JD 同款时）

| JD 文件 | Ali 对应物 |
| --- | --- |
| `cluster.json` | `configs/dram.json` → `nodes`（node1-4，root，22，`urma_diag_key`） |
| `services/<svc>/service.json` | `configs/dram.json` → `stack[]` 项（container / script / log / ports / nodes） |
| `services/<svc>/*.sh` | 已有，在节点 `/home/w50061600/share/*.sh`（不重复下发） |
| `benchmark.py` + `configs/basic/get.json` | `ali_bench.py` + `configs/dram.json` |
| `outputs/<run>/` | `outputs/<run_id>/`（mooncake 日志 + spdiag + grafana CSV） |
| `deployer.py`（SFTP 下发） | 不需要（脚本在共享目录）；`collect` 阶段需要反向下发分析脚本时才用 scp |

---

## 6. 风险与前置检查

- **Prometheus 数据 15 天过期**：每轮结束当天必须 `collect`，不能拖。
- **监控只抓 245 的 vllm 与 master**：Node2 上 Qwen3.8 的 8000 端口与 node2/3/4 client 的 metrics 未纳入 scrape；
  如需观测，需在 `/home/p50065573/prometheus.yml` 增加 target 并重启 prometheus（**修改他人 node1 文件前需确认授权**；
  该路径属 `/home/p50065573/`，非 `/home/yin/` 可写范围，本设计不改）。
- **共享目录 `/home/w50061600/share` 是只读资产**：编排只读脚本与模型，不写入。
- 手工执行/排查时直接用 `runbook/` 里的命令，与编排脚本等价。

## 7. 容器创建线索（已核实，含纠正）

- **没有任何 `docker run` 创建脚本**：`/home/w50061600/projects/LinQuickRec/share/auto-script/start_all.sh`（node2）与
  `/home/w50061600/share/auto-script/start_all.sh`（node3/4）只有 `docker start` + `docker exec -d`，没有 `docker run`；
  shell history 中也没有。
- **245 上当前没有 `codeagent-mooncake-master-1` / `codeagent-vllm-1` 容器**（只有 Exited 的 `prometheus`、`grafana`）。
  重建需要按 247/149/151 上现存 `codeagent-mooncake-ssd-client-1` 的 inspect 参数（见 `HANDOFF.md` §4.1）自行 `docker run`：
  `--network host --privileged --memory 154618822656 --restart always`，绑定 `/dev:/dev`、`/mnt/ssd:/mnt/ssd`、
  `/mnt/hugepages:/mnt/hugepages`、`/home/w50061600/share:/workspace/share`、`/usr/local/cuda-12.9:/usr/local/cuda`，
  cmd `tail -f /dev/null`；vllm 容器还需 GPU 透传（node1 是唯一有 `/dev/nvidia0` 的节点）。
- 镜像 tar：node1 `/home/w50061600/dockerimages-new/` 有 `codeagent-mooncake-master.tar`、
  `codeagent-mooncake-ssd-client.tar`、`codeagent-vllm.tar`；node2 另有 `codeagent-vllm-qwen3.8-v1.0*.tar`。
- node1 的 **3000 端口被宿主机 `/api --port 3000` 占用**，`docker start grafana` 会端口冲突；需改映射或确认归属。
- 完整现状、阻塞清单与证据见 **`HANDOFF.md`**（交接文档，优先阅读）。