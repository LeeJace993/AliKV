# AliKV · Docker NoF 测试

4090D 的两节点读回实验见 [纯 peer-memory 配置和整池注册复验](NoF-peer.md)。现场使用 node1 和 node4，下面的示例拓扑及镜像标签与现场有差异。

希望从一台电脑管理所有服务时，请使用 [WebUI 集中管理](WebUI.md)。本文介绍单机 CLI 和两种入口共用的实跑条件。

使用团队的 `~/nof/upstream/mooncake-vesegment` 和 `~/nof/spdk`。本次按本地源码 dc5d301d 和 44fca8a72 核对。保留 [Official_pipeline.md](../Official_pipeline.md) 的 Qwen3-8B、forced 回放及第 3 节拓扑。JD 参照 `6.mooncake-vesegment/k8s_deploy/` 下的两套 rank 服务。所有命令在各自节点本地执行。无需 Kubernetes 或远端控制器。

| 场景 | 两节点 nof-2node | 四节点 nof-vsegment-4node |
|---|---|---|
| JD 参照 | Bare_Nof_Without_Vsegment/WithoutCache v5 | Vesegment v8 |
| node1 · 141.61.84.245 | vLLM、回放、Prometheus、Grafana | 同左，另起一个 target |
| node3 · 141.61.84.149 | etcd、Master、target | 同左 |
| node2 · .247 和 node4 · .151 | 不参与 | 每台一个 target |
| SPDK 数据面 | 单个 udma 设备，关闭 bonding 和多路径 | bonding 设备，BALANCE + IODIE |
| 物理段 | node3 默认 7 块，每盘一个 NSID | 每台 11 块，共 44 个 NSID |
| Master | 关闭 exclusive 和 auto-plan | 开启 exclusive 和 auto-plan，medium 为 nof |
| vLLM 客户端 | MC_MEM_REPLICA_NUM=0，MC_NOF_REPLICA_NUM=1 | 清除这两个覆盖值 |
| ReadCache | 关闭 | 默认每台 512 MiB，按盘向下取整分配 |
| VSegment | 关闭 | 每卷 4 成员，每分区预建 5 卷，条带 1 MiB，4 KiB 对齐 |

数据面用 URMA，RPC 用 TCP。两节点的 50 GB/s 目标依赖实际端口和链路，脚本没有限速器。四节点按 Ali 光组网要求打开 SPDK 多路径，和原 JD 的 PORT 有差异。TE 与 SPDK 的 bonding 参数各自生效。两组还同时改变了盘数、组网和缓存，不能把性能差异都归给 VSegment。

## 1. 在本地网页填写参数

在项目根目录用 Python 3.10+ 生成离线网页，打开打印出的 file URL。页面无后端，下载配置不会修改仓库或启动任何服务。

```bash
python3 ali_bench.py ui --scenario nof-vsegment-4node
python3 ali_bench.py ui --scenario nof-2node
```

- 网页下载的文件名为场景名加 `.json`。可用 `-c 已有配置.json` 生成预填的页面，也可直接编辑 [cluster.json](../Services-Deployment-ali/cluster.json) 的副本。两套配置分别保存，避免裸设备和 bonding 设备互相覆盖。
- 两个页面的 SSD_COUNT 对应 `scenarios.<场景>.disks_per_target`，只填数量即可。两节点默认 7，四节点每台默认 11。“每卷成员数”对应 `member_count`，传给 Master 的 `--vsegment_member_count`。从 4 改为 8 不会改变 44 块盘的注册数量。变更布局需停旧轮后用新 tag 和新 etcd 数据目录重新规划。Grafana 只读监控。
- 默认按 PCI 地址升序选取前 N 块符合条件的 NVMe 盘。跳过分区、文件系统、挂载、只读、被占用、有多命名空间或已有归属记录的盘，盘数不足即失败。若只允许用指定盘，展开高级选项，按节点填写完整清单，格式如 `0000:81:00.0`。不同机器允许同一地址。可在各机用 `lsblk -o NAME,TYPE,SIZE,FSTYPE,PTTYPE,MOUNTPOINTS,RO,SERIAL` 和 `readlink -f /sys/block/nvme*n*` 核对。工具不沿用 JD 排除盘 UUID，不自动补盘，不组 RAID0。禁止使用系统盘、业务盘或需保留数据的裸盘。**接管会改变驱动绑定，压测会覆盖盘上数据。stop 仅恢复驱动，不能恢复数据。**
- 4 个成员指 4 个不同的物理段。调度器可能在同一主机选多个段。启动检查所有 ACTIVE 卷合起来覆盖四台主机。回放前后记录每卷实际分布。
- v8 的每成员 extent 为 120022106112 B，32 个分区。每盘每分区可用槽数近似为盘容量除以 32 再除以 extent，向下取整，每盘最多计入预建卷数。所有盘合计需至少达到成员数乘预建卷数，默认每分区需 20 个槽。小盘请按实际可用容量调小 extent，保持条带整倍数。注册成功但容量未形成时核对 Master 的 quota 日志。

## 2. 实跑条件

- 仅在手动使用 CLI 时才需要把项目与同一份 JSON 放到所有参与节点。WebUI 自动下发所需文件。各节点需本地 Docker、可用 host 网络、时钟同步、独立输出目录。仅在隔离的可信测试网使用。Master、etcd 和监控端口在测试网可达，etcd 为单实例，无 TLS 和认证。
- `nof.runtime_image` 和 `nof.vllm_image` 对应 [AliKV 构建产物](Images.md)，请核对已分发镜像。工具不拉取镜像。运行时需有 etcd、`/home/Mooncake/outputs/bin/{mooncake_master,nof_register}`、`/home/mooncake/spdk/{bin/nvmf_tgt,scripts/rpc.py,python,target_nvme_takeover.sh}`、urma_admin、Python、flock、lsblk 等。SPDK 需支持独立 iobuf、自定义 NQN、逐盘 ReadCache 和跳过全局 VFIO 恢复。
- vLLM 镜像须有匹配团队版本的 Mooncake Python 包、动态库、MooncakeStoreConnector 和 `kvcache_trace.force_tokens`。核对构建项 USE_NOF、USE_NOF_URMA、STORE_USE_ETCD 和 UB 支持。若测 GPU Direct，另核实 USE_NOF_GPU_DIRECT 和真实数据路径。仅设置 kvtest 的整池注册环境变量无法证明 vLLM 调用了注册 API。
- 使用有权限的专用测试机。target 需本机 root 和特权容器，预先准备 VFIO、nvme 驱动及 JD takeover 需要的 no-IOMMU 环境。此模式缺少 DMA 隔离，脚本不修改内核开关、不重挂 sysfs。默认检查 /mnt/hugepages 和 /dev/hugepages，以可写 hugetlbfs 的实际 2 MiB 页大小为准。自定义 `nof.hugepages` 时只检查该路径。默认 target 单独至少留 4 GiB 空闲大页，另为 Master 和 vLLM 留余量。target 预留 8 个逻辑 CPU 的亲和范围，6 个 reactor。其他容器仍可能占用同一 CPU。
- node1 需 NVIDIA 容器运行时、GPU、`/usr/local/cuda-12.9`、`/home/w50061600/share/Qwen3-8B` 及 `/home/y00909761/KVCacheBenchmark` 下的 .venv/bin/kvcache-replay 和数据。路径可改。设备填 auto 时，从 ACTIVE 且有 EID 的对应类型设备中选择排序第一项。多网卡建议逐节点指定。
- node3 使用 17779/17780、17701/17702/17703。target 的 URMA 服务号 4420 不按 TCP 探测。node1 使用 8000、19090、13000。启动前先核实这些资源没有其他实例占用。

## 3. 启动与回放

每台参与节点在项目根目录设置相同场景和 tag，NODE 改为本机名。两节点用 `SCENE=nof-2node`，只在 node1 和 node3 操作。把网页下载的配置放在项目根目录。

```bash
SCENE=nof-vsegment-4node
TAG=ali-vseg-001
NODE=node1
args=(--scenario "$SCENE" --tag "$TAG" --node "$NODE" -c "$SCENE.json")
python3 ali_bench.py plan "${args[@]}"
```

node1 设置本轮凭据，Grafana 密码至少 12 位。其他节点执行全链路 health 时也需设置同一 VLLM_API_KEY。

```bash
read -rsp 'vLLM API key ' VLLM_API_KEY && echo
read -rsp 'Grafana password ' GF_SECURITY_ADMIN_PASSWORD && echo
export VLLM_API_KEY GF_SECURITY_ADMIN_PASSWORD
```

先在各机执行 precheck，核对输出的盘名、BDF 和容量。自动筛选无法识别无文件系统的原始业务数据，请确认候选盘均可覆盖。预检会把选中的 BDF 写到 `outputs/<tag>/precheck/<node>.json`。同轮 start 会重新核对，候选盘变化时拒绝启动。直接 start 或 all 会在启动时自行预检。容器持锁复查选中的盘，stop 只使用本轮 instances.json 和归属记录恢复。

全部通过后，在各机相近时间启动 start。不要等第一台 start 退出才启动下一台。启动超时默认 900 秒。precheck 检查镜像、用途标签、显存、端口、主机 URMA EID、大页和盘清单，按节点汇总问题。启动时复查镜像 ID 和盘清单，镜像内动态库、容器设备和实际数据路径仍需现场验证。

```bash
python3 ali_bench.py precheck "${args[@]}"
python3 ali_bench.py start "${args[@]}"
```

node1 先启动监控，node3 先启动 etcd 和 Master。所有 target 等本轮 Master 抓取成功后，逐台校验 BDF、登记归属、启动 nvmf_tgt、核查实际 namespace 和容量，再逐 NSID 调用 nof_register。四节点为挂载预留 30 秒静默期。node1 验证挂载和容量后才启动 vLLM。用 `all` 代替 `start` 可在 node1 自动接着执行默认回放，此时无需再执行 run。

仅 node1 执行以下命令。

```bash
python3 ali_bench.py health "${args[@]}"
python3 ali_bench.py run "${args[@]}"
# 同轮追加独立批次，缓存可能已热
python3 ali_bench.py run "${args[@]}" --batch sweep --concurrency 2 4 8
```

[默认回放](../mp-yh_ali/configs/replay.json) 对应 swe_replay.sh 8，每档只起一个回放进程，32 个任务，seed 20261011，最少 8000 上下文 token，最大长度 30000，forced 模式。开启 prefix caching、save_decode_cache 和 kv_both。使用独立的 NoF target 和 etcd 发现，关闭文件 offload。不启动 DRAM mooncake_client。

## 4. 留证和停止

- 结果在 node1 的 `outputs/<tag>/benchmark/replay/c8/`，查看 requests、selection、原生 summary、回放日志、counters.json、metrics.csv 和 window.json。Grafana 在 `http://141.61.84.245:13000/d/alikv`。每轮原始输出按敏感信息保管。
- 裸 NoF 核对 nof_segment_total_capacity_bytes 和 master_nof_allocated_bytes。四节点核对 CVM /segment_view、/vsegment/layouts、mooncake_vsegment_formed_capacity_bytes 和 mooncake_vsegment_allocated_bytes。查看 `vsegment-before.json` 和 `vsegment-after.json` 中的 `volumes_by_distinct_host_count`。键 4 表示横跨四台主机的卷，数值为卷数。
- 回放检查进程、结果文件、请求错误、Master 请求增量及结束时的分配量。分配量为正不证明本批次命中或所有 SSD 都参与了读写。各机 collect 保存 target/iostat.json，结合 target/mooncake 目录中的 SPDK 快照和日志判断实际 I/O。node1 的 vllm/mooncake/mooncake-effective.json 保存实际设备配置。
- 各机启动失败也可用 status 和 collect。先采集每台，再按 node1、node2 和 node4、最后 node3 的顺序停止，确保 Master 最后退出。两节点跳过 node2 和 node4。每台使用该轮原始配置和 tag。

```bash
python3 ali_bench.py status "${args[@]}"
python3 ali_bench.py collect "${args[@]}"
python3 ali_bench.py stop "${args[@]}"
```

stop 按实例 ID、标签和本机 `/var/lib/mooncake/nof-nvme-claims` 归属记录恢复驱动。若仍有占用或身份不符，会保留记录并报错。检查后使用同一命令重试，不做全机 VFIO 恢复。若仅验证两节点注册，可在配置副本将 nof.bdev 改为 null，仅用 start 和 health，禁止 run 和 all。
