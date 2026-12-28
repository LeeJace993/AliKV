# DRAM 首轮操作手册

以下命令在对应节点的本机终端运行。四台机放置同一版本项目，建议目录为 `/home/yin/8.AliKV`，工作目录为项目根目录。各机默认写入这里的 outputs/，可统一追加 `--output /home/yin/ali_analysis`。不要假定模型挂载在不同节点之间共享。

## 1. 准备

- 确认本机 IP、Linux Docker 权限、可用内存和日志磁盘。工作负载容器沿用 host 网络、privileged 和 /dev 透传，需要可信镜像及独占测试资源。禁止与其他测试共用同一 GPU 或业务端口。脚本不拉取镜像。若只有 tar 包，先由环境维护者导入并核对实际镜像 ID。
- 限制在受信任测试网。node1 的 50055、18015、19005、8000、19090、13000 和客户端 8975 需按拓扑互通。Prometheus 通过 HTTP 提供无鉴权查询。确认系统时钟同步。node1 需要 NVIDIA 容器运行时、可用 GPU、Qwen3-8B 和 forced processor。若镜像无该扩展，须统一调整所有节点配置中的 dram.forced，并记录实验口径变更。
- 每台机检查 /mnt/hugepages、CUDA 和 share 目录，UB 设备默认 bonding_dev_0。node2 到 node4 需要本地 client 镜像。node2 的 Harbor venv 要能加载 PyYAML、my_agents 和 opencode，任务镜像需预先就绪。
- 每台机使用同一轮次标识。node1 和 node2 在本机分别输入相同的专用 vLLM 密钥。只有 node1 需要 Grafana 密码（至少 12 位，用户 admin）。不要把凭据写进 cluster.json。

```bash
export TAG=dram-r01
# 在各自节点设置实际节点名 node1 / node2 / node3 / node4
export NODE=node1
# 仅 node1 与 node2
read -rsp 'VLLM_API_KEY ' VLLM_API_KEY && export VLLM_API_KEY && echo
# 仅 node1
read -rsp 'GF_SECURITY_ADMIN_PASSWORD ' GF_SECURITY_ADMIN_PASSWORD && export GF_SECURITY_ADMIN_PASSWORD && echo
```

## 2. 先预检，后启动

每台机先执行预检。失败时处理本机缺失项，勿清理他人实例。

```bash
python3 Services-Deployment-ali/deploy.py precheck --tag "$TAG" --node "$NODE"
```

四台预检通过后，在四个终端分别执行下面一条。**并行启动**，不要等 node1 命令返回才启动客户端。node1 先起监控和 master，node2/3/4 等本轮 master 抓取成功后起 client。node1 等 3 个 RPC 端口和 384 GiB 注册容量后才启动 vLLM。node2 等全链路健康后自动跑 smoke。每次等待默认最多 900 秒。

```bash
python3 ali_bench.py all --tag "$TAG" --node "$NODE"
```

如想分阶段，在四台机将 all 换为 start，随后在 node1 做 health，node2 单独运行冒烟。以下命令也适合检查故障。

```bash
python3 Services-Deployment-ali/deploy.py status --tag "$TAG" --node "$NODE"
# node1
python3 Services-Deployment-ali/deploy.py health --tag "$TAG" --node node1
# node2，仅当本轮尚未运行该批次
python3 mp-yh_ali/benchmark.py run --tag "$TAG" --suite prefix
```

HBM 基线只在 node1、node2 执行 all，并为每条命令加入 `--scenario hbm` 和新 tag。node2 仅驱动压测，部署、采集和停止仅在 node1 执行。SSD 须先解决独立盘条件，使用 `--scenario ssd` 和新 tag。

## 3. 验收与 Harbor 正式压测

1. 从受信任网络查看 [Targets](http://141.61.84.245:19090/targets) 和 [Grafana](http://141.61.84.245:13000/d/alikv/alikv)。确认本轮标签一致、vllm 与 mooncake-master 为 UP，容量稳定，Qwen3-8B 能响应。
2. 查看 node2 的 `outputs/$TAG/benchmark/prefix/summary.csv`。默认并发 1 和 4，每档预热 1 次、正式 8 次。确认每档成功 8 次且无采集错误。若 mc_activity 是 unknown 或 no_change，先排查 master 指标、连接器和日志。不要把本地 prefix hit ratio 作为远端命中率。
3. 仅在 node2 上按需运行下列用例。先用小批次验证任务布局、结果文件和资源占用，再选择正式套件。一个部署内顺序跑，避免并发批次相互干扰。每次复跑指定新 batch。需要冷缓存时用新部署。

```bash
source /root/venvs/harbor/bin/activate
python3 mp-yh_ali/benchmark.py run --tag "$TAG" --suite terminal --batch terminal-check --count 2 --concurrency 1
python3 mp-yh_ali/benchmark.py run --tag "$TAG" --suite terminal
python3 mp-yh_ali/benchmark.py run --tag "$TAG" --suite swebench
```

Terminal 默认 89/32，SWE 默认 128/128。可用 `--count 16 --concurrency 1 4 8 --warmup 2` 做小矩阵。任务按清单前 N 条选择，假定两个数据集均为 `<root>/tasks/<name>/task.toml`。按批次生成权限 0600 的临时配置，修改副本的 vLLM 地址、鉴权和 jobs_dir，逐任务执行 harbor run。正常返回后删除临时配置。若强制中断，检查本轮 .runtime.yaml 和残留任务。仅处理已确认归属的资源。

## 4. 采集和停止

压测自动从 Prometheus 导出。补采时在 node2 从 summary.json 读取开始和结束的 Unix 秒，服务还在运行时执行以下命令。

```bash
python3 mp-yh_ali/benchmark.py export --tag "$TAG" --from "$START" --to "$END"
```

结束后先在所有部署节点采集。确认结果完整，再在对应节点停止。服务不会随压测结束自动关闭。

```bash
python3 Services-Deployment-ali/deploy.py collect --tag "$TAG" --node "$NODE"
python3 Services-Deployment-ali/deploy.py stop --tag "$TAG" --node "$NODE"
```

stop 核对本机实例 ID、名称和本轮标签，保存最终日志并移除本工具创建的容器。保留输出、SSD 数据目录和监控数据卷。每轮卷名为 `alikv-<tag>-prom`、`alikv-<tag>-grafana`。定期检查磁盘，15 天保留期只针对运行中的 Prometheus。需要旧配置停止时传 `-c "outputs/$TAG/$NODE/cluster.json"` 并保持原场景。

## 5. 故障定位

| 现象 | 检查项 |
|---|---|
| 等待 master 或容量超时 | 本轮配置和 tag 一致性、客户端 8975、client/stdout.log、UB 设备、master /metrics 下的 master_total_capacity_bytes。镜像指标不同需核对后统一更新 capacity_metric |
| Grafana 初始化失败 | 端口冲突、镜像 tag、provisioning 挂载可读性、管理员密码和已有同名卷 |
| vLLM 退出 | 用 collect 查看 vllm/stdout.log，核对 GPU 显存、VLLM_API_KEY、插件和 connector、模型路径与镜像内 vllm 命令 |
| Harbor 任务失败 | tasks.json、task-N.log、jobs/<job>/result.json、任务镜像、模型路由和 node2 Docker 网络容量 |
| 采集异常 | window.json 中的 errors 和 missing，核对实际 /metrics 名称及节点时钟。采集未完成时保留现场 |

排查需要现场信息时，请提供脱敏后的预检输出、状态和相关日志片段，去掉密钥、环境和请求内容。
