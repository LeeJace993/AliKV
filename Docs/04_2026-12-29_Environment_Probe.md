# AliKV 四节点环境只读现场调查报告

调查日期:2026-12-29
调查方式:SSH 只读采集(urma_diag_key),未修改任何环境、未启停任何容器、未执行任何 takeover/绑定操作。

- 节点:node1=141.61.84.245 / node2=141.61.84.247 / node3=141.61.84.149 / node4=141.61.84.151
- 结论分级:**[已确认]** = 本次实测;**[历史记录]** = 镜像/容器/文件历史信息;**[尚未确认]** = 无法在不违规操作的前提下验证。

---

## 1. 四节点环境对照表

| 项目 | node1 | node2 | node3 | node4 |
|---|---|---|---|---|
| Docker 版本 | 25.0.5 | 25.0.5 | 25.0.5 | 25.0.5 |
| Runtimes | runc / nvidia / io.containerd.runc.v2 | 同左(已确认 node1/3/4,node2 未细查) | 同左 | 同左 |
| GPU | RTX 4090 D 24GB ×1(driver 575.64.05,占用 79%/22.1GB) | 未查(无 GPU 需求) | 未查 | 未查 |
| URMA EID ACTIVE | 0100:0000 | 0200:0000 | 0300:0000 | 0400:0000 |
| 7T NVMe(3755) | 12 块(8 块入 md0/md1 RAID0) | 11 块(mpath 多路径) | 12 块(裸 nvme 驱动) | 12 块(**11 块已绑 vfio-pci**) |
| 2.9T 系统盘 | 无(7T 盘作系统盘) | nvme11n1 | nvme10n1 | nvme11n1 |
| 2M 大页 Total/Free | 8192 / 6583(16GB) | 227256 / 227255(444GB) | 8192 / 8183(16GB) | 202752 / 202712(396GB) |
| NUMA | 4 nodes × 308 cpu | 4 nodes | 4 nodes | 4 nodes |
| 关键端口占用 | 8000/50055/18015/19005(见 §7) | 无 | 无 | 无 |

## 2. 相关 Docker 镜像清单(按节点)

### node1(镜像仓库最全)
- **mooncake-runtime-r00957249**(最新 8.7GB,2026-12-29 4h 前,tag `202612291133.a4bf297a`)——团队 CI 持续构建中
- **mooncake-runtime-b30084406 / l00958870 / w00921547-v0.3.14** 等多个工号系列
- **mooncake-runtime-nof-vsegment**:`202612221419.a09e1bd0c`(6.72GB,7 天前,最新)及 7 个历史 tag(最早 2026-12-08)
- **prom/prometheus:v1.0**(image 26bf7bb2ea9e)、**grafana/grafana-enterprise:v1.0**(88aaa2c036327)——**[历史记录]** 现网 prometheus 容器即用此镜像
- harbor 全家桶(v2.13.0-aarch64)、local-registry 等
- **[已确认]** 关键镜像 tar 在 `/home/w50061600/dockerimages-new/`:codeagent-mooncake-master.tar(8.3GB)、codeagent-mooncake-ssd-client.tar(8.3GB)、codeagent-vllm.tar(29.5GB)

### node2
- **codeagent-vllm-qwen3.8** latest/v1.2(599772e99cf9,32.4GB,3 个月前)
- 大量 django/astropy SWE 环境镜像(与本次测试无关)

### node3
- **codeagent-mooncake-master** latest/v1.2(19e812dad370,9.51GB)
- **codeagent-mooncake-ssd-client** latest/v1.2(bde3cf612ea0,9.64GB)
- **codeagent-vllm** latest/v1.0(9a2dbabdb501,29.3GB)
- **vllm-mooncake-cu129**(afb00339694e,29.2GB)、**mooncake-master-cuda v1.0**、vllm0.26_fj 系列、vllm/vllm-openai、mooncake-ssd-client 等
- **[已确认]** v1.2 tar 包在 `/home/w50061600/dockerimages-new/`(codeagent-mooncake-master-v1.2.tar 9.6GB、ssd-client-v1.2.tar 9.8GB)

### node4
- **codeagent-mooncake-ssd-client** latest/v1.2(与 node3 同 ID)
- **codeagent-mooncake-master** latest/v1.2(与 node3 同 ID)
- **vllm-mooncake-cu129-d2 v1.0**(2ce4c130921f,29.2GB)
- harbor 全家桶 + e2b/orchestration 栈

**[已确认]** 无任何节点存在现成的 NoF/VSegment/SPDK 专用 Docker 镜像(mooncake-runtime-nof-vsegment 仅 node1 有,属 CI 测试镜像)。

## 3. 现有相关容器及挂载(node1 重点)

| 容器 | 镜像 | 状态 | 关键配置 |
|---|---|---|---|
| codeagent-vllm | codeagent-vllm:latest(c7e15d3d) | Up 21h(GPU 占用 79%) | host 网络 / Privileged / Runtime=nvidia / PID=host / ShmSize=64MB / IPC=private / WD=/workspace;挂载 share→/workspace/share、/dev、/mnt/hugepages、cuda-12.9→/usr/local/cuda |
| prometheus | prom/prometheus:v1.0 | Up 21h(9090) | 挂载 /home/p50065573/prometheus.yml → /etc/prometheus/prometheus.yml |
| grafana | grafana-enterprise:v1.0 | Exited(255) 7 周前 | — |
| codeagent-mooncake-master-1 / -w00921547 | codeagent-mooncake-master(:latest) | Up | 运行 mooncake_master 50055/18015/19005 |
| codeagent-mooncake-ssd-client | codeagent-mooncake-ssd-client:latest | Up | — |
| mooncake-nof-yyd | mooncake-nof-yyd-snapshot:latest | Up 5d | **[历史记录]** 同事 yyd 的 NoF snapshot 环境 |
| mooncake-v4-l00991539 / mooncake-compile-l00991539 | mooncake-nof-yyd-snapshot | Exited 2 周前 | — |
| etcd | (Created,从未启动) | — | — |

node3/node4:codeagent-mooncake-ssd-client-1、vllm-mooncake-ssd2(node4)Up 5d;vllm-mooncake-cu129 系列均已 Exited。

## 4. Mooncake / SPDK / vLLM 版本与构建来源

### 我们的 NoF 版本(mooncake-vesegment + 自研 SPDK URMA)——仅在 node1
- **[已确认]** 源码:`/home/yin/nof/mooncake-vesegment`,branch `mooncake-vesegment`,commit `be10be29`(2026-11-17 "[Bugfix] Register NoF VSegment benchmark buffers"),remote:LeeJace993/Mooncake.git
- **[已确认]** 构建产物:`/home/yin/Mooncake_Embeddings/builds/mooncake-builds/mooncake-vesegment-build/`(mooncake_master 9.1MB、nof_register 205MB,2026-11-17);同目录 sysurma-build 同 flags
- **[已确认]** CMake flags(vesegment-build 与 sysurma-build 一致):`USE_NOF=ON`、`USE_NOF_URMA=ON`、`USE_NOF_GPU_DIRECT=OFF`、`STORE_USE_ETCD=ON`
- **[已确认]** SPDK:`/home/yin/nof/spdk`(URMA 自研分支),`build/bin/nvmf_tgt`(2026-11-04),`scripts/rpc.py`,最新 `target_nvme_takeover.sh`(2026-11-16,36KB);另有 spdk_shared / spdk_asan / spdk-cpu 副本
- **[已确认]** ReadCache:**[尚未确认]**——build 目录中未见 readcache 专属产物,需查源码 patch(`/home/yin/Mooncake_Embeddings/readcache_v3_patch` 符号链接存在,内容未逐项核对)
- UB 支持:liburma_ubagg.so 存在,**[已确认]**;VSegment 支持:构建名含 vesegment,**[已确认]**

> 注意:任务书中核对的 `/home/Mooncake/outputs/...`、`/home/mooncake/spdk/...` 路径在四节点全部 **MISSING**;实际我们的 NoF 环境在 node1 的 `/home/yin/nof/` 与 `/home/yin/Mooncake_Embeddings/`。node3/node4 **不存在**我们的 NoF 源码或构建产物——四节点测试需要分发。

### 宿主机预装(node1-4 全部)
- `/usr/local/bin/mooncake_master`、`/usr/local/bin/mooncake_client`(2026-11-17 安装,9MB/17MB)——**[历史记录]** 来自同事的内存版安装,非我们 NoF 版
- etcd/etcdctl/urma_admin/python3/flock/lsblk/numactl 全部可用;node1 etcd 进程运行中(2379,pid 28512)

### vLLM(node1)
- **[已确认]** codeagent-vllm 容器:vllm 0.26.1.dev0+g568afb3a1.d20260810.cu129,torch 2.11.0+cu129,Python 3.11,arm64
- **[已确认]** mooncake Python 包:mooncake-transfer-engine 0.3.12.post1(纯内存版,**非我们 NoF wheel**;无 mooncake_store 模块)
- **[已确认]** `mooncake.store.MooncakeDistributedStore` 可导入(需 LD_LIBRARY_PATH 指向 cuda);vLLM 内置 `kv_connector/v1/mooncake/`(mooncake_connector.py / mooncake_utils.py / rdma_utils.py / stats.py / store/)
- **[已确认]** 回放框架:node1 宿主机 `/home/y00909761/KVCacheBenchmark/`,可执行 `.venv/bin/kvcache-replay`,`kvcache_trace/force_tokens` 模块存在(ForcedSequenceLogitsProcessor 由其支持);数据 `data/swe-smith_tool_qwen3_8B.jsonl.gz`(472MB)
- **[已确认]** GPU:RTX 4090 D 24GB,当前 vllm 进程占用 79%/22.1GB(8000 端口 serving 中)

## 5. URMA 光组网配置

| 项目 | 值 |
|---|---|
| URMA 设备(bonding) | **bonding_dev_0**(tp_type=UB,ACTIVE,四节点 EID 01/02/03/04::0000 互异唯一)【已确认】 |
| 裸 udma 设备 | **udmac0d1e2、udmac1d1e2**(/sys/class/uburma 下)【已确认】 |
| liburma.so | /usr/lib64/liburma.so.0(→0.1.0,2026-12-11 更新);liburma_ubagg.so 8月版 |
| 驱动痕迹 | dmesg 可见 ubagg topo node_num:8(UB 聚合拓扑) |
| urma_admin 用法 | `urma_admin show --brief`(设备级);`show dev <DEV> jfc/jfs/...`(对象级) |

**结论**:两节点裸 UDMA 测试应填 `udmac0d1e2`(或 udmac1d1e2,按 NUMA 亲和选择,需在发起端实测确认);四节点 bonding 测试填 `bonding_dev_0`。**[尚未确认]** udmac0/udmac1 各自 NUMA 归属与端口带宽——urma_admin 无直接输出,需 `ubsectl display` 或 BMC 侧进一步查询(本次未执行)。

## 6. NVMe / NUMA / 大页状态

### node1(两节点测试 target 候选:node3,node1 为 vLLM 端)
- 12 块 7T HWE7AP457T6L005N:**8 块已组 md0(55.9T xfs→/mnt/e2b-cache)+ md1(21T)**,4 块在 md 里;系统盘为 nvme7n1(RP2A37T6RK004LX 7T,LVM)——**可用裸盘 0 块**,全部被 RAID/LVM 占用
- 大页仅 16GB(8192×2MB,Free 6583)——**对 SPDK NoF target 明显不足**
- VFIO:无盘绑定

### node3(两节点测试 target 主力)【已确认】
- **12 块 7T 盘全部裸**(无 md/RAID/mpath):nvme0-9、11 为 HWE7AP457T6L005N,系统盘 nvme10n1(2.9T)
- NUMA:盘 0-4/10 在 node0,盘 5-9/11 在 node2(lsblk+sysfs numa_node 实测)
- 大页 16GB(8192×2MB)——**不足,SPDK NoF target 需要显式预留更多**(此前 11 盘 takeover 需 ~7TiB 注册空间,依赖 iobuf 而非全量大页,但仍需 precheck)
- vfio 模块已加载但 **0 盘绑定**——takeover 前需现场执行(本次禁止)

### node2
- 11 块 7T 盘 + 1 块 2.9T 系统盘;**9 块 7T 盘处于 device-mapper multipath(mpath_member)**,非裸 nvme 直连——SPDK takeover 前需先清理 mpath(本次禁止)
- 大页 444GB 充足;0 盘绑 vfio

### node4(四节点测试 target)【已确认】
- **11 块 7T 盘已绑定 vfio-pci**(21:00.0、22:00.0、29:00.0、2a:00.0、2b:00.0、91:00.0、92:00.0、a1:00.0、a2:00.0、a3:00.0、a4:00.0),系统盘 ES3000 V6(2c:00.0)保持 nvme 驱动——**与 11 块盘四节点测试布局完全吻合,此前应已跑过一轮 takeover**
- 大页 396GB(202752×2MB,Free 202712)充足
- AnonHugePages 93GB 正在被使用——**[尚未确认]** 是否有残留 SPDK/nof 进程占用(空闲分析另行执行)

### IOMMU
- 四节点 vfio_iommu_type1/vfio_pci 模块均加载;node3/node4 vfio_pci 已注册设备(node4 11 块),IOMMU 未见异常报错。

## 7. 端口占用(12 端口 × 4 节点)【已确认】

| 端口 | node1 | node2/3/4 |
|---|---|---|
| 8000 | **占用**:vllm(pid 442378,codeagent-vllm 容器,serving 中) | 空闲 |
| 50055 / 18015 / 19005 | **占用**:mooncake_master(pid 219053,mooncake Python 包自带 master,etcd-backed) | 空闲 |
| 17701/17702/17703/17779/17780/4420/19090/13000 | 空闲 | 空闲 |
| (附加)9090 | prometheus(docker-proxy) | — |
| (附加)3000 | e2b api 进程占用(Grafana 默认端口被 e2b 占用) | — |
| (附加)2379 | etcd(pid 28512) | — |

## 8. 两节点裸 NoF 测试(node1+node3)目前缺少什么

1. **node3 无我们 NoF 版本的任何产物**【已确认】:mooncake-vesegment 源码、nof_register、配套 SPDK URMA(build/bin/nvmf_tgt + rpc.py + target_nvme_takeover.sh)需从 node1 分发(rsync/scp,属写操作,待授权)
2. **node3 盘未绑 vfio**,takeover 未执行【已确认,按禁令未做】
3. **node3 大页仅 16GB**:需按 target_nvme_takeover.sh 的 hugepage precheck 公式预留(写操作,待授权)
4. vLLM 侧无 NoF 版 mooncake wheel【已确认】:codeagent-vllm 内是 0.3.12.post1 内存版,`kv_connector/v1/mooncake` 是 vLLM 原生;需要基于 USE_NOF 构建的 mooncake wheel 并替换容器内包,或新建 NoF vLLM 镜像
5. 端口冲突:node1 的 8000(vllm)、50055/18015/19005(旧 master)、2379(etcd,若复用需评估)与两节点测试规划冲突——测试前需协调(本次只记录,不处置)
6. prometheus 现有配置文件属他人(p50065573),复用需另建配置;grafana 容器已停 7 周,3000 端口被 e2b 占用——**Grafana 需要换端口或清理**

## 9. 四节点 VSegment 测试(node1/2/3/4 全 target)目前缺少什么

1. node1:12 块 7T 盘全部在 md0/md1 RAID0 + LVM,**无裸盘**——需要决策:(a) 降级为 3 节点(去掉 node1 的 target 角色);(b) 拆除部分 RAID 磁盘(破坏性,禁止自动执行);(c) 在 md 之外选盘——现实不可行
2. node2:9 块盘在 multipath 路径下,需先清理 mpath 才能 takeover(写操作)
3. node2/3/4 无我们 NoF 产物,需分发
4. node1 需作为 target 但大页仅 16GB,同样不足
5. VSegment member_count=4 配置脚本(vseg_scripts 在 node1 `/home/yin/Mooncake_Embeddings/Vsegment/` 有历史版本【历史记录】),四节点版本需核对参数
6. bonding_dev_0 四节点 EID 唯一且 ACTIVE【已确认】,组网就绪;IODE/BALANCE 模式**[尚未确认]**——需 `ubsectl display topo` 或 BMC 进一步确认当前聚合策略

## 10. 镜像复用与重建建议(证据支持)

### 可直接复用
- **监控**:node1 的 `prom/prometheus:v1.0`、`grafana/grafana-enterprise:v1.0`(现成,只需新配置文件;Grafana 端口避开 3000)
- **etcd**:node1 宿主机 etcd 3.4+ 二进制在位,可不依赖镜像;node3 也有 etcd 二进制
- **vLLM 基础镜像**:`codeagent-vllm:latest`(node1,c7e15d3d,vllm 0.26.1.dev/torch 2.11.0+cu129/arm64)——**最佳 NoF vLLM 基础镜像候选**:结构完整(CUDA 12.9、kv_connector/v1/mooncake、host 网络+privileged+nvidia runtime 模板已验证),只需在其上替换 mooncake wheel
- **两节点测试 tar 包**:/home/w50061600/dockerimages-new/ 下 codeagent-mooncake-master/ssd-client/vllm.tar 可直接 `docker load`(node1/node3 均有副本)

### 需重新构建
- **NoF 版 mooncake wheel**:在 node1 源码(mooncake-vesegment@be10be29)上以 USE_NOF=ON 构建 wheel(现有 builds 只有 C++ 产物,`find /home/yin -name "mooncake*.whl"` 为空【已确认】)
- **NoF vLLM 镜像**:基于 codeagent-vllm + NoF wheel 构建新镜像(建议名 `codeagent-vllm-nof`,沿用其 privileged/host/nvidia/shm 配置并调大 ShmSize>64MB)
- **NoF target/master 镜像**:现有 codeagent-mooncake-master/ssd-client 是内存版 3 个月前构建;NoF target 侧建议不进容器、直接宿主机跑(现有 /home/yin/nof/spdk + mooncake-vesegment-build 产物即为此模式),或基于 openeuler-24.03-lts-sp3(四节点在位)构建 `nof-target` 镜像并打包 SPDK URMA 二进制
- mooncake-runtime-nof-vsegment(node1 CI 镜像 6.72GB,tag 202612221419)——**[尚未确认]** 其内容是否为最新 be10be29 构建,如需容器化 NoF target 可优先核查该镜像内容(`docker image save`/`docker run` 均被本次禁令限制,未验证内部)

### 建议路径汇总
| 用途 | 推荐 | 依据 |
|---|---|---|
| vLLM NoF 基础镜像 | node1 codeagent-vllm:latest + NoF wheel 重构建 | 唯一在 serving 且版本匹配 cu129 的 vLLM 环境 |
| NoF target 二进制 | node1 /home/yin/nof/spdk/build/bin/nvmf_tgt + mooncake-vesegment-build 产物,分发到 node2/3/4 | flags 完全正确(USE_NOF+URMA+ETCD)【已确认】 |
| Prometheus | 复用 node1 镜像,新配置文件 | 现网已运行 |
| Grafana | 复用 node1 镜像,端口避开 3000 | 3000 被 e2b 占用【已确认】 |
| etcd | 复用宿主机 etcd(或 node1 现有 2379) | 四节点二进制在位 |

---

### 附:关键原始命令输出摘录

```
# node1 git(我们的 NoF 源码)
/home/yin/nof/mooncake-vesegment: mooncake-vesegment be10be29
origin https://github.com/LeeJace993/Mooncake.git
2026-11-17 08:38:44 +0800 [Bugfix] Register NoF VSegment benchmark buffers

# CMake flags(mooncake-vesegment-build + sysurma-build)
USE_NOF:BOOL=ON / USE_NOF_URMA:BOOL=ON / USE_NOF_GPU_DIRECT:BOOL=OFF / STORE_USE_ETCD:BOOL=ON

# codeagent-vllm 容器
vllm 0.26.1.dev0+g568afb3a1.d20260810.cu129 / torch 2.11.0+cu129
mooncake-transfer-engine 0.3.12.post1
ImageID=sha256:c7e15d3d… NetMode=host Priv=true RT=nvidia IPC=private PID=host Shm=67108864 WD=/workspace

# URMA(四节点一致模板,仅 EID 不同)
urma_admin show --brief:
0  bonding_dev_0  UB  eid0 4245:4944:0000:0000:0000:0000:0X00:0000  ACTIVE
/sys/class/uburma/: bonding_dev_0 udmac0d1e2 udmac1d1e2

# GPU(node1)
NVIDIA GeForce RTX 4090 D, 24564 MiB, driver 575.64.05 / 79%, 22111MiB used

# 端口(node1)
8000  vllm pid=442378 / 50055+18015+19005 mooncake_master pid=219053
9090 prometheus(docker-proxy) / 3000 e2b api / 2379 etcd pid=28512
(node2/3/4 的 12 个检查端口全部空闲)

# node4 vfio 绑定(11 块 7T 盘,四节点测试就绪度最高)
0000:21:00.0 22:00.0 29:00.0 2a:00.0 2b:00.0 91:00.0 92:00.0 a1:00.0 a2:00.0 a3:00.0 a4:00.0
系统盘 0000:2c:00.0 ES3000 V6 保持 nvme 驱动
```
