# AliKV 测试工具

> **新入口**：进展与文档索引见 [docs/PROGRESS.md](docs/PROGRESS.md)；问题/瓶颈记录见 [docs/ISSUES.md](docs/ISSUES.md)；全链路手动复现手册见 [docs/runbook/NOF_FULL_REPRO_RUNBOOK_20261231.md](docs/runbook/NOF_FULL_REPRO_RUNBOOK_20261231.md)。

## 从一个 WebUI 管理 AliKV

在有免密登录权限的 **Windows 管理机** 上启动一次。Linux 节点按需执行 Docker 部署和压测，无需逐台安装 AliKV、启动 WebUI 或常驻服务。需要 Python 3.10+ 和已有免密配置的 OpenSSH。

```powershell
python ali_bench.py webui --port 8310 --open
```

也可双击 `start-webui.cmd`。打开 [http://127.0.0.1:8310](http://127.0.0.1:8310/)。默认读取仓库根目录的 [settings.json](settings.json)，以 `root`、端口 `22` 和管理机的 `~/.ssh/urma_diag_key` 连接。可在「连接设置」核对每台机器的目标和私钥路径。详见 [WebUI 连接与操作](docs/runbook/WebUI.md)。

**首次跑两节点，请先看[现场状态与镜像准备](docs/runbook/Images.md)。** 默认镜像名对应仓库提供的构建产物。Windows 控制台的「部署参数 → 镜像」支持检查输入和在 node1 构建 vLLM、runtime。构建后需把 runtime 分发到 node3。2026-12-29 的现场报告显示，node1 的显存和 8000 端口仍被占用。

在「服务部署」选择场景，检查连接并展开镜像列表，预检后核对盘清单，再启动服务。随后在「SWE 回放」运行测试，在「日志与结果」查看汇总和监控。结束时采集并停止该轮。

- 两节点默认只使用 node1 和 node3，node3 提供 7 块 SSD，关闭 VSegment、ReadCache 和文件 offload。
- 四节点默认每台 11 块盘，每卷 4 成员。SSD_COUNT 和成员数可在界面调整。设备保留 auto，BDF 可留空。**压测会覆盖选中的盘，启动前需核对预检清单。**
- 使用团队的 Mooncake NoF、SPDK、nof_register 和 [Official_pipeline.md](Official_pipeline.md) 的 Qwen3-8B 强制回放。业务镜像、模型和测试硬件仍需在现场备好。

## 独立命令行和离线配置

[NoF 操作手册](docs/runbook/NoF.md) 说明节点本地 CLI 和硬件前置条件。原 [DRAM 操作手册](docs/runbook/DRAM.md) 保留。以下命令显式传入场景名时生成离线 HTML 或打印计划。

```bash
python3 ali_bench.py ui --scenario nof-vsegment-4node
python3 ali_bench.py ui --scenario nof-2node
python3 ali_bench.py plan --scenario nof-vsegment-4node
```

| 入口 | 作用 |
|---|---|
| [webui/](webui/) | 本机控制台、OpenSSH 调度和远端任务 |
| [Services-Deployment-ali/deploy.py](Services-Deployment-ali/deploy.py) | ui、plan、render、precheck、start、status、health、collect、stop |
| [Services-Deployment-ali/cluster.json](Services-Deployment-ali/cluster.json) | 拓扑、端口、镜像、设备、场景、Harbor 路径 |
| [mp-yh_ali/benchmark.py](mp-yh_ali/benchmark.py) | run 并发矩阵、export 按 Unix 时间窗口补采 |
| [mp-yh_ali/configs](mp-yh_ali/configs) | replay、smoke、terminal、swebench 四套用例 |
| [ali_bench.py](ali_bench.py) | 统一入口，all 在当前节点启动角色并在 driver 上跑用例 |
| [alikv/](alikv/) | 部署命令、健康门槛、监控配置生成、Harbor 适配与采集 |

## 本地核对

从项目根目录运行。Python 3.10+，部署和前缀冒烟只用标准库。Harbor 适配和相应单测需要 PyYAML。plan 和 --dry-run 不调用 Docker、不联网、不创建本轮输出。render 只写离线文件，可在部署前审阅真实命令、Prometheus 配置、Grafana 数据源和 dashboard JSON。

```bash
python3 ali_bench.py all --scenario dram --tag demo --dry-run
python3 Services-Deployment-ali/deploy.py render --scenario dram --tag demo
python3 mp-yh_ali/benchmark.py plan --suite terminal --count 8 --concurrency 1 4
python3 -m unittest discover -s tests -v
```

render 的文件位于 `outputs/demo/render/`。实际 start 从同一份配置重新生成本机文件，改参数请编辑 cluster.json 或用 `-c` 指定副本。所有节点使用相同配置、场景和 tag。配置摘要进入抓取标签和实例状态。一个 tag 对应一次独立部署，一个部署下可以跑多个不同名称的 batch。重复实例、重复批次都拒绝覆盖。

## 场景与观测

| --scenario | Mooncake | vLLM | 抓取 |
|---|---|---|---|
| nof-2node | node3 etcd、Master、裸 NoF target | node1 forced replay | vLLM、Master NoF |
| nof-vsegment-4node | node3 etcd、Master，四台 target | node1 forced replay | vLLM、Master VSegment |
| official-dram / dram-v8 | 历史内存回放，vLLM 侧开启文件 offload | node1 forced replay | vLLM、Master |
| dram | master + 三台 client，128 GiB/台 | UB、kv_both、默认 forced processor 和 save_decode_cache | vLLM、master |
| hbm | 无 | 仅模型和本地 prefix cache | vLLM |
| ssd | master + 三台 client，5 GiB/台，offload | UB、kv_both | vLLM、master |

- 部署沿用交接中记录的模型和镜像参数，直接启动容器前台进程，独立命名为 `alikv-*`。原有 codeagent、prometheus、grafana 容器及共享脚本不动。共享资产只读挂载。客户端镜像默认使用交接中运行实例的短 ID，部署前须逐机核对。
- 原 dram 场景关闭 master、client 和 vLLM 侧 offload。旧 force 脚本的 vLLM 侧开启了 offload，且申请 2 TiB 本地缓冲区，这里采用 2 GiB。此配置用于纯 DRAM 测试，与历史脚本存在差异。若要比较 HBM 和 DRAM 的缓存效果，需控制 forced、输入、预热和缓存状态等变量。
- SSD 依照交接记录的实际 client 启动参数采用 5 GiB 段。每台机须有独立 SSD 挂载和默认至少 220 GiB 空闲空间，写入该挂载的 `alikv-<tag>` 子目录。交接中记录的根盘普通目录会被拦截。27B 缺 GPU 和模型，未纳入。
- 默认 node1 运行专用 Prometheus（19090，1 秒抓取，15 天保留）与 Grafana（13000，UID `alikv`），避开旧服务和被占用的 3000。每轮采用独立 Docker 数据卷。启动检查 Grafana 看板与数据源代理。按本轮 job、instance、run_id、scenario 和 config_id 校验 Prometheus。客户端 8975 为 RPC 端口，通过 TCP、master 总容量和 spdiag 判断状态。
- 图表与导出共用 [PromQL 定义](alikv/monitor.py)。指标包括吞吐、TTFT、E2E、预填充、前缀命中、容量和单条/批量请求。CSV 直接查询 Prometheus，无需旧 Grafana 导出脚本、固定 API key 或手填时间。
- 这套工具已做离线验证。交接中的镜像、GPU、脚本和端口信息为历史记录，现场可用性仍需按手册验证。

## 如何判断结果

`outputs/<tag>/` 在各节点分别落盘。除非显式配置共享输出盘，汇总时按节点合并目录，保留 node1、node2、node3、node4 和 benchmark 子目录。Harbor 可能在任务日志和 jobs 内记录环境或提示词，原始目录按敏感数据保管。

| 相对路径 | 内容 |
|---|---|
| `<node>/cluster.json`、`commands.json`、`instances.json` | 配置、启动参数、当前容器 ID 与归属标签 |
| `node1/config/` | Prometheus、Grafana、Mooncake 配置 |
| `<node>/<role>/` | stdout.log、Mooncake 原始日志 mooncake/、传统 master/client 的 spdiag.txt 或 NoF target 的 iostat.json |
| `benchmark/<batch>/summary.csv` | 每档并发的成功数、耗时、吞吐、延迟分位、Mooncake 活动、缺失指标、Grafana 时间链接 |
| `benchmark/<batch>/c<N>/` | results.jsonl、summary.json、metrics.csv、window.json，启用 Mooncake 时还有 counters.json，Harbor 还保存 tasks.json、任务日志和 jobs/ |

**先看错误，再看证据。** 任务失败、健康检查失败、采集请求出错或缺少 UP 样本时返回非零并停止后续并发档，保留服务与已有输出。其他缺失或全为 NaN 的面板列入 missing_metrics。请求成功不代表缓存命中。

- prefix 的 P50/P95/P99 为成功 HTTP 请求端到端耗时。generated_tokens_s 来自实际返回 token 数除以整档测量时长。Harbor 的分位数为成功任务运行时长，success 指进程退出成功且结果未报告执行错误。任务得分看各 job 的 result.json。
- mc_activity 比较每档前后两次 master 计数器快照。hit_bytes_observed 表示命中字节计数增长，requests_observed 只说明相关请求增长，no_change 表示所见计数不变，unknown 表示无法判断。快照预留一次抓取时间，可包含异步写回和其他流量。共享前缀可能命中 GPU 本地缓存。判断 Mooncake 命中还需结合 counters.json、日志和独占负载。
- 压测时间窗排除预热，Grafana 的 rate 和直方图使用 30 秒回看，短用例可能包含预热或前一档流量。正式横向比较请用足够长的用例、同步节点时间并保持相同负载。Grafana 链接在对应部署运行时可用，停服前保存 CSV。

## 历史资料

[HANDOFF.md](docs/reports/HANDOFF_20261228.md) 保存原始现场记录。[legacy/](legacy/) 保存原版设计、配置、手册和旧脚本文本，仅供追溯。WebUI 从 SSH JSON 读取登录参数，再调用管理机的 OpenSSH。旧流程中的全局清理和宽匹配杀进程命令均未沿用。
