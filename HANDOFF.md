> 历史交接记录。当前入口、部署边界和首轮步骤见 [README](README.md) 与 [DRAM 手册](runbook/DRAM.md)。以下旧命令仅供追溯。

# Ali KV 场景测试流程 — 交接事实清单（HANDOFF）

> 面向：接手开发「Ali KV 场景测试流程」的另一个 agent。
> 本文只记录**已验证的事实**（来源：`wikis/容器部署.txt`、`wikis/测试流程.txt` + 2026-12-28 对 node1-4 的只读 SSH 探测）。
> 与代码/脚本冲突时，以节点上的实际脚本文件为准（路径见各节）。
> 本目录已有产物：`README.md`（设计说明，§7 已按本文修正）、`configs/dram.json`、`ali_bench.py`、`runbook/DRAM_manual.md`、`wikis/`。

---

## 1. 任务目标与范围

- 复现 Ali（华为集群，4 台 aarch64 裸机）上 **Harbor 跑 Agent bench（terminal-bench / swe-bench）→ vLLM 经 Mooncake 走 KV Cache（UB/URMA 传输）→ Prometheus/Grafana 观测 → 导出 CSV 分析** 的整套流程。
- 当前优先 **场景二 DRAM**（master `enable_offload=false` + 三节点 client 各 128GiB DRAM 段 + vLLM 8B 接入 Mooncake），另两个场景 HBM（只起 vllm 基线）、SSD（master `offload=true` + client `offload=true`，2GiB/节点 + `/mnt/ssd`）脚本已有，只需切换。
- 类比对象（JD 场景，本机路径）：
  - 部署层：`D:\0_Projects\5_Mooncake\doc\8.Mooncake_ReadCache\Vesegment\Services-Deployment-vseg_readcache_bench_pressure_v8.back`
  - 测试编排：`D:\0_Projects\5_Mooncake\doc\8.Mooncake_ReadCache\Vesegment\mp-yh_vseg_readcache_bench_pressure_v8.back`
- Ali 与 JD 的本质差异：Ali **没有 k8s / pod 生命周期管理**，容器是**常驻**的（`RestartPolicy=always`、`Cmd=["tail","-f","/dev/null"]`），所有启动脚本挂在共享目录 `/home/w50061600/share`（容器内 `/workspace/share`）。所以"部署层"退化为**容器/挂载校验**，主要工作在**进程编排 + 采集分析**。

---

## 2. 集群、SSH 与写操作边界

- 节点：node1=`141.61.84.245`、node2=`141.61.84.247`、node3=`141.61.84.149`、node4=`141.61.84.151`。
- 本机（Windows Git bash）唯一可用 ssh：`/c/Program Files (x86)/Git/bin/ssh.exe`（对应 scp 为同目录 `scp.exe`）。私钥 `/c/Users/y00988740/.ssh/urma_diag_key`，用户 `root`，端口 22。
- 标准调用：`ssh.exe -i <key> -o StrictHostKeyChecking=no -o ConnectTimeout=10 root@<ip> "<remote cmd>"`。
- 写操作边界（AGENTS.md 强制）：**SSH 写操作只允许 `/home/yin/` 下**；禁止改 `/home/tong/`、`/home/wyh/`、其他用户家目录、`/usr/lib*`、`/etc/`；只读查询任意路径可以；不要 kill 别人启动的进程（节点上有大量他人 bench/master 进程，见 §4.5）。**不要从本机向 GitHub 推送。**
- 本地工作目录：`D:\0_Projects\5_Mooncake\doc\9.Ali_Test`。本机 `python` 可用（3.13），无 `python3`；Git bash PATH 缺 `ls/cat/head/ssh`，用工具或 `cmd.exe`。
- `/home/yin/` 在 node1/node3/node4 确认存在（`/home/yin`）；node2 未验证，使用前 `mkdir -p`。建议远端采集暂存统一 `/home/yin/ali_analysis/<tag>/`。

---

## 3. 节点硬件与运行态事实（2026-12-28 只读探测）

| 项 | node1 (.245) | node2 (.247) | node3 (.149) | node4 (.151) |
| --- | --- | --- | --- | --- |
| 架构/核数/内存 | aarch64 / 308 / ~2261GB | 同 | 同 | 同 |
| 内核 | `6.6.0-gdr_e3cf` | `6.6.0-188.0.0.170.oe2403sp5.aarch64` | 同 node2 | 同 node2 |
| GPU 可用性 | **RTX 4090 D 24GiB，`/dev/nvidia0`、`nvidiactl`、`nvidia-uvm` 存在** | 无 `/dev/nvidia*`（nvidia-smi 失败） | 无 `/dev/nvidia*` | lspci 有 Tesla V100 但**无 `/dev/nvidia*`** |
| 角色（wiki） | master + vllm-8B + prometheus/grafana + 采集/分析 | client + harbor 控制面（+ 设计中的 vllm-27B） | client | client |
| 当前 codeagent 容器 | **无**（`codeagent-mooncake-master-1` / `codeagent-vllm-1` 均不存在） | `codeagent-mooncake-ssd-client-1` Up 4 天 | 同 node2 | 同 node2 |
| 当前监控容器 | `prometheus`、`grafana` 均 `Exited (255) 7 weeks ago`，RestartPolicy=`no` | — | — | — |
| `/home/w50061600/share` 关键内容 | 全部脚本齐全 + `Qwen3-8B/` 目录（已解包）+ `download/` 仅 cuda12.9/go | **无 `Qwen3-8B/`（只有 `Qwen3-8B.tar`）**、无 `download/Qwen3.8-27B-FP8` | 有 `Qwen3-8B/`、无 `download/`、有 `auto-script/`、有 `fake_ssd_storage/` | 有 `Qwen3-8B/`、有 `download/`（含 torch/vllm whl，**无 27B 模型**）、有 `auto-script/` |
| 容器内 `/mnt/ssd` 实际 | 根分区 `/dev/mapper/openeuler-root` 196G（已用 166G，剩 20G 90%） | 同（普通目录，**非独立盘**） | 同（147G 已用 79%） | 同（155G 已用 84%） |
| `/mnt/hugepages` | hugetlbfs 2M 挂载（全部节点一致） | | | |
| `/home/w50061600/share/auto-script` | **不存在** | 不在此路径（实际在 `/home/w50061600/projects/LinQuickRec/share/auto-script`） | 存在（logs/start_all.sh/start_master.sh/start_ssd_client.sh/start_vllm.sh） | 存在（start_all.sh/start_master.sh/start_ssd_client.sh/start_vllm.sh） |

### 3.1 关键阻塞（必须知道）

1. **node1 上没有 `codeagent-mooncake-master-1` / `codeagent-vllm-1` 容器** → 场景二/三无法直接执行，必须先重建。而仓库里**没有找到任何 `docker run` 创建脚本**（`auto-script/start_all.sh` 只有 `docker start` + `docker exec -d`，见 §6.5）。重建参数必须参考 node2/3/4 上现存 `codeagent-mooncake-ssd-client-1` 的 inspect（§4）与镜像 tar（§4.2）。
2. **node1 的 3000 端口被宿主机进程占用**：`root /api --port 3000`（pid 3382989）。`grafana` 容器是 bridge + `-p 3000:3000`，`docker start grafana` 会因端口冲突失败。需先确认 `/api` 归属（不可随意 kill 他人进程）或改 grafana 宿主端口 / 用 `--network host` 另起。
3. **node2 无 GPU、无 `/dev/nvidia*`，且全集群 4 节点都不存在 `Qwen3.8-27B-FP8` 模型目录**（`start_vllm_qwen3.8_mooncake_ub.sh` 引用 `/workspace/share/download/Qwen3.8-27B-FP8`，node1/node2 的 `download/` 只有 cuda/go 安装包，node2 也没有 `Qwen3-8B/` 解包目录）。→ **27B 这条支线当前不可用**；`HANDOFF` 流程默认只跑 245 上的 Qwen3-8B。如必须跑 27B：需要先提供模型 + 有 GPU 的机器（或改用 node1 同机第二实例，但 24GiB 显存放不下 FP8 27B，需评估）。
4. **node1 上 `codeagent-vllm-1` 的镜像 tar 存在**：`/home/w50061600/dockerimages-new/codeagent-vllm.tar`（node2 还有 qwen3.8 的 tar `codeagent-vllm-qwen3.8-v1.0*`）。
5. **`codeagent-vllm-1` 内 `vllm serve` 依赖 GPU**且 node1 是唯一有 GPU 的节点；`/dev/nvidia*` 已挂在宿主机上，重建容器时需 `--gpus all`（或 `--device`）与 `--privileged`。

### 3.2 节点上他人进程（只读事实，勿 kill）

- node1：`/home/l00991539/e2b-nof-runtime/bin/mooncake_master --rpc_port=50060 --cluster_id=nof-245 ...`（端口 50060/8090/9010，**与 Ali 的 50055/18015/19005 不冲突**）。
- node2：`mooncake_master --rpc_port=50095 --metrics_port=9095 --http_metadata_server_port=8125 --cluster_id=nof268_gdr ...`（`/home/l00955908/nof268_runtime`）。
- 因此 `precheck` 的"无残留进程"检查**必须按精确命令/端口过滤**，不能简单 `grep mooncake_master` 判残留（会把他人进程误判）。`ali_bench.py` 当前 `precheck` 用的是宽匹配 `grep -E 'vllm serve|mooncake_master|mooncake_client'`，在 node1/node2 会误报 → **接手方需改成排除 `/home/l00991539`、`/home/l00955908` 或按端口/容器归属判断**（例如 `docker exec <容器> pgrep -af ...`，或 `ps -eo pid,args | grep -E 'mooncake_master.*50055|mooncake_client.*8975|vllm serve'`）。

---

## 4. 容器与镜像现状

### 4.1 已运行容器（node2/3/4 同一规格，inspect 实测）

`codeagent-mooncake-ssd-client-1`（镜像 `codeagent-mooncake-ssd-client:latest`=`v1.2`，ID `bde3cf612ea0`）：

| 字段 | 值 |
| --- | --- |
| Binds | `/dev:/dev`、`/usr/local/cuda-12.9:/usr/local/cuda`、`/mnt/ssd:/mnt/ssd`、`/mnt/hugepages:/mnt/hugepages`、`/home/w50061600/share:/workspace/share` |
| Cmd | `["tail","-f","/dev/null"]` |
| WorkingDir | `/workspace` |
| NetworkMode | `host` |
| Privileged | `true` |
| Memory | `154618822656`（144GiB）；Swap `309237645312` |
| RestartPolicy | `always` |
| Env（默认，含代理） | `HTTP_PROXY=http://141.1.195.253:3128`、`HTTPS_PROXY=...`、`NO_PROXY=localhost,127.0.0.1,::1,141.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,.huawei.com`（各脚本开头都会 `unset`/清空代理） |

镜像内已装：`/usr/bin/spdiag`（`start/stop/clear/restart/status/show/watch/history/memstat/cachestat/mempoint`；未 `spdiag start` 时 `spdiag show` 报 `spdiag is not running. Please run 'spdiag start' first.`）、`/usr/local/bin/{mooncake_client, mooncake_master, mooncake_http_metadata_server, mc_store_rest_server, transfer_engine_bench, transfer_engine_topology_dump, ...}`、python 包 `mooncake-transfer-engine 0.3.12.post1`（`/usr/local/lib64/python3.11/site-packages/mooncake/`）、`/var/log/mooncake` 目录。`codeagent-vllm` 镜像内 vllm `0.26.1.dev0+g568afb3a1.d20260810`（python3.11，`/usr/local/lib/python3.11/site-packages`）。

### 4.2 镜像与 tar（只读 `docker images` / `ls`）

- node1：
  - `codeagent-mooncake-master:latest`=`v1.2` `19e812dad370`；`v1.1 e3e09e2740d6`；`v1.0 2387eb5de133`
  - `codeagent-mooncake-ssd-client:latest`=`v1.2` `bde3cf612ea0`；`v1.1 0077f881d823`；`v1.0 9687a702e568`
  - `codeagent-vllm:latest`=`v1.1` `c7e15d3d43e7`；`v1.0 d5bf3e501b89`
  - `prom/prometheus:latest`=`v1.1` `ea3d5339d140`；`v1.0 26bf7bb2ea9e`
  - `grafana/grafana-enterprise:latest`=`v1.1` `8d03f4432357`；`v1.0 88aaa2c03632`
  - `codeagent/mooncake:latest fe54e1dfccc6`
- node2：另有 `codeagent-vllm-qwen3.8:latest`=`v1.2` `599772e99cf9`、`v1.0 f910018618ce`；`codeagent-vllm:latest`=`v1.0` `fc94aa9a949c`；`codeagent/vllm-0.26.0:latest`、`codeagent/vllm:latest`、`codeagent/mooncake:latest`；`codeagent-mooncake-master:v1.0 c9286fc875c7`。
- node3：`codeagent-vllm:latest`=`v1.0` `9a2dbabdb501`；client `v1.0 09ddda2da9fa`。
- node4：client `v1.0 5b144c3933d9`；另有 e2b loki。
- tar 目录 `/home/w50061600/dockerimages-new/`：
  - node1：`codeagent-mooncake-master.tar`、`codeagent-mooncake-ssd-client.tar`、`codeagent-vllm.tar`
  - node2：`master.tar`、`master-v1.2.tar`、`ssd-client.tar`、`ssd-client-v1.2.tar`、`codeagent-vllm-qwen3.8-v1.0*.tar`、`vllm.tar`
  - node3/4：`master*.tar`、`ssd-client*.tar`、`vllm.tar`
- **无任何 `docker run` 创建脚本**：`start_all.sh`（两处路径）仅 `docker start` / `docker exec -d`；shell history 无 docker run。→ 重建 node1 两个缺失容器需用 `docker run` 按 §4.1 参数 + 对应 tar 镜像自行创建，容器名必须对齐 wiki：`codeagent-mooncake-master-1`、`codeagent-vllm-1`。

### 4.3 监控容器（node1）

- `prometheus`：镜像 `prom/prometheus`（latest/v1.1 = `ea3d5339d140`），Cmd `--config.file=/etc/prometheus/prometheus.yml --storage.tsdb.path=/prometheus`，Binds `/home/p50065573/prometheus.yml:/etc/prometheus/prometheus.yml`，`-p 9090:9090`（bridge），RestartPolicy `no`，现 Exited。
- `grafana`：`grafana/grafana-enterprise`，无 bind 挂载（**无持久化**），`-p 3000:3000`（bridge），RestartPolicy `no`，现 Exited。**注意 3000 被宿主机 `/api --port 3000` 占用**。
- 没有 prometheus 数据卷声明（数据在容器内 `/prometheus`，重建容器会丢历史）。wiki 说"只保存 15 天"，实际取决于 TSDB retention 默认值（15d）。
- 节点上没有 `docker-compose` 文件/启动脚本（未发现）。

### 4.4 其他相关容器（勿动）

- node1 有大量他人容器：harbor-log/harbor-core/registry/nginx/redis/postgres、mooncake-runtime-*、mooncake-compile-*、local-registry、start-* 等。
- node4 有 `e2b` loki 等。

---

## 5. 共享目录资产（`/home/w50061600/share` → 容器 `/workspace/share`）

### 5.1 脚本清单（节点可能不齐全，node1 是全集）

`run_master.sh`、`run_master_dram.sh`、`run_dram_client.sh`、`run_ssd_client.sh`、`run_client.sh`（request-only client）、`start_vllm_back.sh`（HBM 基线，无 mooncake）、`start_vllm_mooncake.sh`、`start_vllm_mooncake_ub.sh`（SSD 用）、`start_vllm_mooncake_ub_force.sh`（DRAM 用，带 `save_decode_cache`/`cache_prefix`/forced logits processor）、`start_vllm_qwen3.8_mooncake_ub.sh`（27B，带 mooncake）、`start_vllm_qwem3.8.sh`（27B，HBM 基线，文件名 typo `qwem`）、`start_vllm.sh`（旧）、`mooncake_config.json`（旧：`141.61.84.247/10055` tcp，勿用）、`testcode/test_ssd.py`、`logs/`、`urma/`、`mooncake_UB/`、`mooncake_TCP/`、`mooncake_whl/`、`whl/`、`ub-network-device-plugin.yaml`、`liburma.so.0.0.3`。
> **注意**：node1 脚本最全（`start_vllm_mooncake_ub_force.sh`、`run_master_dram.sh` 只有 node1 有）；node2 的 share 没有 `start_vllm_mooncake_ub_force.sh`（只有 `start_vllm_mooncake_ub.sh`），也没有 `Qwen3-8B/` 解包目录，且无 `run_master_dram.sh`；node3/4 同样缺 `run_master_dram.sh`（master 只在 node1 跑，影响不大）。
> 还有历史日志：`vllm_8b.log`、`vllm_8b_nocache.log`、`vllm_8b_run1_20260905.log`、`ssd_client_test.log`（采集前注意不要把旧日志混入；脚本每次会覆盖写）。

### 5.2 场景二 DRAM 脚本逐项参数

- **`run_master_dram.sh`**（node1 master 容器）：
  - `LD_LIBRARY_PATH=/workspace/fakecuda:/usr/local/cuda/targets/sbsa-linux/lib:$LD_LIBRARY_PATH`；`MC_LOG_ENABLE=on`；`MC_LOG_DIR=/var/log/mooncake`
  - 启动 `/usr/local/bin/mooncake_master --port=50055 --enable_http_metadata_server=true --http_metadata_server_port=18015 --default_kv_lease_ttl=300000 --logtostderr --rpc_thread_num=32 --metrics_port=19005 --enable_offload=false --eviction_high_watermark_ratio=0.9`
- **`run_dram_client.sh`**（node2/3/4 client 容器）：
  - 清代理；`LOCAL_IP=$(ip -4 route get 1.1.1.1 | grep -oP 'src \K[\d.]+')`（兜底 `ip -4 addr`）；`MC_TCP_BIND_ADDRESS=$LOCAL_IP`
  - `LD_PRELOAD=/usr/lib64/liburma.so`；`LD_LIBRARY_PATH=/usr/lib64:/workspace/fakecuda:/workspace/share:/usr/local/cuda/targets/sbsa-linux/lib:/tmp/cuda-lib`
  - env：`MC_STORE_CLIENT_SETUP_RETRIES=3`、`no_proxy=...`、`MC_STORE_CLIENT_METRIC_BANDWIDTH=0`、`MC_SLICE_SIZE=1048576`、`MC_LOG_ENABLE=on`、`MC_LOG_DIR=/var/log/mooncake`、`MOONCAKE_OFFLOAD_LOCAL_BUFFER_SIZE_BYTES=2147483648`、`MOONCAKE_OFFLOAD_BUCKET_KEYS_LIMIT=1`、`MC_MAX_WR=32`、`MC_WORKERS_PER_CTX=2`、`MC_NUM_CQ_PER_CTX=2`、`MC_URMA_BONDING_MULTIPATH_ENABLE=off`、`MC_UB_NUMA_AFFINITY_ENABLE=off`、`MC_YLT_RPC_POOL_WARMUP=1`、`MC_OFFLOAD_RPC_THREAD_NUM=16`、`MOONCAKE_OFFLOAD_USE_URING=0`、`MC_URMA_TRANS_MODE=RM`
  - 启动 `/usr/local/bin/mooncake_client --host=$LOCAL_IP --port=8975 --protocol=ub --threads=32 --master_server_address=141.61.84.245:50055 --metadata_server=http://141.61.84.245:18015/metadata --enable_offload=false --global_segment_size=137438953472 --device_names=bonding_dev_0 --local_buffer_size=2GB --logtostderr`
  - （脚本最后一行没有 `&`，所以必须由调用方加 `> log 2>&1 &` 放后台）
- **`start_vllm_mooncake_ub_force.sh`**（node1 vllm 容器，DRAM 用）：
  - 清代理、设 `no_proxy`（含 `141.61.84.0/24`）；用 python 写 `/tmp/mooncake_config.json`：`mode=standalone-store`、`local_hostname`=socket connect `141.61.84.245:50055` 得到的本机 IP、`metadata_server=http://141.61.84.245:18015/metadata`、`master_server_address=141.61.84.245:50055`、`global_segment_size="0"`、`local_buffer_size="2147483648"`、`protocol=ub`、`device_name=bonding_dev_0`、`enable_offload=true`
  - `MC_TCP_BIND_ADDRESS`=socket connect `141.61.84.247:10055` 得到的 IP；`MOONCAKE_CONFIG_PATH=/tmp/mooncake_config.json`；`MC_LOG_DIR=/var/log/mooncake`；`MC_LOG_ENABLE=on`；`MC_STORE_CLIENT_SETUP_RETRIES=3`；`MC_STORE_CLIENT_METRIC_BANDWIDTH=1`；`MC_SLICE_SIZE=1048576`；`MOONCAKE_OFFLOAD_LOCAL_BUFFER_SIZE_BYTES=2199023255552`；`MC_MAX_WR=32`；`MOONCAKE_OFFLOAD_ENABLE=true`；`MOONCAKE_OFFLOAD_FILE_STORAGE_PATH=/workspace/share/mooncake_ssd`（**目录不存在且脚本未 mkdir**）；`MOONCAKE_OFFLOAD_STORAGE_BACKEND_DESCRIPTOR=bucket_storage_backend`；`MOONCAKE_OFFLOAD_BUCKET_MAX_TOTAL_SIZE=214748364800`；`MOONCAKE_OFFLOAD_BUCKET_EVICTION_POLICY=lru`；`MC_WORKERS_PER_CTX=2`；`MC_NUM_CQ_PER_CTX=2`；`MC_URMA_BONDING_MULTIPATH_ENABLE=off`；`MC_UB_NUMA_AFFINITY_ENABLE=off`；`MC_YLT_RPC_POOL_WARMUP=1`；`MC_OFFLOAD_RPC_THREAD_NUM=16`；`MOONCAKE_OFFLOAD_USE_URING=0`；`MC_STORE_WARMUP=1`；`MC_URMA_TRANS_MODE=RM`；`MC_YLT_RPC_POOL_MAX_CONNECTION=24`；`MC_YLT_RPC_POOL_WARMUP_CONNECTIONS=24`；`MC_YLT_RPC_POOL_IDLE_TIMEOUT_MS=604800000`；`MC_YLT_RPC_POOL_SHORT_IDLE_TIMEOUT_MS=5000`；`MC_UB_STAGING_POOL_SIZE=8589934592`
  - 启动：`vllm serve /workspace/share/Qwen3-8B/ --host 0.0.0.0 --dtype auto --served-model-name Qwen3-8B --api-key local-token --tensor-parallel-size 1 --enable-prefix-caching --gpu-memory-utilization 0.9 --max-model-len 30000 --port 8000 --enable-auto-tool-choice --tool-call-parser hermes --trust-remote-code --logits-processors kvcache_trace.force_tokens:ForcedSequenceLogitsProcessor --kv-transfer-config '{"kv_connector":"MooncakeStoreConnector","kv_role":"kv_both","kv_connector_extra_config":{"mooncake_config_path":"/tmp/mooncake_config.json","save_decode_cache":true,"cache_prefix":"swe-smith-forced-v1"}}' > vllm_8b.log 2>&1 &`
  - **交互风险**：脚本末尾有 `if lsof -i:$PORT; then read -p "是否继续启动（y/n）？" -n 1 -r`。非交互 `docker exec` 且 8000 被占用时会读到 EOF 直接取消退出。编排启动前必须先确认 8000 空闲（`ali_bench.py` 目前没有做该检查/传 `-i`，建议后续加 `</dev/null` 或先 `pkill`）。

### 5.3 场景一 HBM / 场景三 SSD 脚本要点（只需切脚本名）

- HBM：`start_vllm_back.sh`（Qwen3-8B，`/workspace/share/Qwen3-8B/`，`:8000`，`--served-model-name Qwen3-8B --api-key local-token --max-model-len 30000 --enable-prefix-caching`，日志 `vllm_8b_nocache.log`，端口占用时直接 `pkill -f "vllm serve"` 不交互）；27B 用 `start_vllm_qwem3.8.sh`（同样无 mooncake，日志 `vllm_27b.log`）。不启 master/client。
- SSD：`run_master.sh`（与 dram 相同但 `--enable_offload=true --promotion_on_hit=true`，日志仍写 `dram_master.log`）；`run_ssd_client.sh`（与 dram client 相同环境但 `MC_TE_BIND_IP=$LOCAL_IP`、`MC_STORE_WARMUP=1`、`MC_UB_NUMA_AFFINITY_ENABLE=on`、`MOONCAKE_OFFLOAD_FILE_STORAGE_PATH=/mnt/ssd/`（并 mkdir）、`--enable_offload=true --global_segment_size=5368709120`（约 5GiB，wiki 说"每节点 2GB"是内存侧说法；实际段 5GiB，offload 走 `/mnt/ssd/`））；vllm 用 `start_vllm_mooncake_ub.sh`（与 force 版同结构，但 `--kv-transfer-config` 里**没有** `save_decode_cache`/`cache_prefix` 和 `--logits-processors`）。`start_vllm_mooncake_ub.sh` 同样有 `lsof` 交互 read。
- request-only client（非场景主流程）：`run_client.sh`（`--port=19975 --global_segment_size=0 --protocol=ub --threads=16`，`CUDA_VISIBLE_DEVICES="" MC_ENABLE_CUDA=0 MC_DISABLE_GPU=1`，LD_LIBRARY_PATH 含 `/usr/lib64/urma:/workspace/share/mylibs:...`）。
- 27B（不可用，仅记录）：`start_vllm_qwen3.8_mooncake_ub.sh` 用 `/workspace/share/download/Qwen3.8-27B-FP8`、served `Qwen3.8-27B-FP8`、`:8000`、`--max-model-len 1024 --kv-cache-memory-bytes 3221225472 --max-num-seqs 62 --trust-remote-code`，`local_buffer_size=10GB`，`MC_UB_NUMA_AFFINITY_ENABLE=on`，`MOONCAKE_OFFLOAD_FILE_STORAGE_PATH=/workspace/share/mooncake_ssd`（mkdir），`MC_URMA_ACTIVE_PORT=0`、`URMA_RPC_EID_INDEX=0`，日志 `vllm_27b.log`。`start_vllm_qwem3.8.sh` 同模型无 mooncake。

### 5.4 旧 `auto-script` 套件（**不是 wiki 流程用的**，但可能被误引用）

位置：node2 `/home/w50061600/projects/LinQuickRec/share/auto-script/`（4 个脚本）；node3/4 `/home/w50061600/share/auto-script/`（node3 有 logs+start_all/start_master/start_ssd_client/start_vllm，node4 同）；**node1 无**。
- `start_all.sh`：参数 `--with-mooncake` / `--with-ssd` / `--clear-ssd-data` / `--stop` / `-h`；按节点 IP 配置 `NODE1_IP=245 / NODE3_IP=149 / NODE4_IP=151`（**不含 node2**）；对 node1 的 `codeagent-mooncake-master-1`、`codeagent-vllm-1` 和 node3/4 的 `codeagent-mooncake-ssd-client-1` 执行 `docker start` + `docker exec -d ... bash /workspace/share/auto-script/<script>`；等待 50055 / 50052 端口；`--stop` 逐节点 `docker stop`/`docker kill`。**全程无 `docker run`**。
- `start_master.sh`：`mooncake_master --port=50055 --enable_http_metadata_server=true --http_metadata_server_port=18015 --default_kv_lease_ttl=300000 --logtostderr --rpc_thread_num=32 --metrics_port=19005 --enable_offload=true --promotion_on_hit=true --eviction_high_watermark_ratio=0.9`。
- `start_ssd_client.sh`：**client 端口 50052**（不是 8975）、`--local_buffer_size=10GB`、offload 路径 `/workspace/share/fake_ssd_storage`、`MC_TE_BIND_IP`、`MC_URMA_ACTIVE_PORT=0`、`LD_LIBRARY_PATH` 含 `/workspace/share/mylibs:...:/usr/lib64/urma`。
- `start_vllm.sh`：写 `/tmp/mooncake_config.json`（同 UB 配置），`MC_TCP_BIND_ADDRESS` 连接 `141.61.84.245:50055`，`vllm serve /workspace/share/Qwen3-8B/ ... --kv-transfer-config MooncakeStoreConnector/kv_both`（**无 `save_decode_cache`/`cache_prefix`**），日志 `vllm_8b.log`，`--enable-auto-tool-choice --tool-call-parser hermes`。
- 依赖路径 `/workspace/share/auto-script/...`，而 node1/2 的 share 根下无 `auto-script` 目录（在 node3/4 有、node2 在另一个 share 路径下）。**不要**用这套作为主线；主线是 wiki 的 `/home/w50061600/share/*.sh`。

---

## 6. 场景二 DRAM 端到端流程（wiki 7 步 + 采集 + 清理）

详见 `runbook/DRAM_manual.md` 与 `README.md` §3；下面是必须遵守的顺序与判定。

| # | 阶段 | 节点/容器 | 动作 | 成功判定 |
| --- | --- | --- | --- | --- |
| 0 | precheck | 全部 | 确认上一轮日志已采集；确认无 Ali 残留进程（**排除他人 mooncake_master**）；确认容器存在且 Up | 见 §3.1 / §3.2 |
| 1 | monitor | node1 | `docker start prometheus`；`docker start grafana`（**3000 冲突需先处理**） | `:9090` 可达，targets 全绿 |
| 2 | clean-logs | 全部容器 | `rm -rf /var/log/mooncake/* /mnt/ssd/*` | wiki 的检查循环输出 `EMPTY` |
| 3 | start master | node1 `codeagent-mooncake-master-1` | `cd /workspace/share && bash run_master_dram.sh > /var/log/mooncake/dram_master.log 2>&1 &`；`spdiag start` | 50055/18015/19005 监听；`/var/log/mooncake/dram_master.log` 有输出 |
| 4 | start client | node2/3/4 `codeagent-mooncake-ssd-client-1` | `cd /workspace/share && bash run_dram_client.sh > /var/log/mooncake/dram_client.log 2>&1 &`；`spdiag start` | 8975 监听；客户端日志显示注册 master 成功 |
| 5 | start vllm | node1 `codeagent-vllm-1` | `cd /workspace/share && bash start_vllm_mooncake_ub_force.sh`（脚本自身后台写 `vllm_8b.log`） | `:8000/v1/models` 返回 `Qwen3-8B`；`vllm_8b.log` 出现 `MooncakeStoreConnector` 初始化成功 |
| 6 | health | node1 | `curl :9090/api/v1/targets` 看 `vllm`、`mooncake-master` 均 `up` | 两个 target 全是绿色 |
| 7 | harbor | node2 | `cd /home/s30085340/codeagent && source /root/venvs/harbor/bin/activate && ./run_terminal_batch.sh 89 32`（或 `./run_swebench_batch.sh 128 128`） | 生成 `batch-runs-terminal/<RUN_ID>/results.txt`；`harbor view jobs --host 141.61.84.247` 可看轨迹 |
| 8 | collect | node1（+各节点） | spdiag show；`docker cp` mooncake 日志；`mooncake_batch_analyze.py`；`grafana_export_v6_Benchmark.py`；scp 到本地 | 见 §7 |
| 9 | cleanup | 全部 | `pkill -f mooncake_client`、`pkill -f mooncake_master`、`pkill -f 'vllm serve'`；清 `/var/log/mooncake/*`、`/mnt/ssd/*`；node2 删 `__env-main` 容器 | wiki 检查命令全 `EMPTY`；`__env-main` 计数 0 |

**关键约束**：
- 顺序不能乱：**先 master、再 client、再 vllm**（vllm 启动时通过 `MooncakeStoreConnector` 连接 master/metadata）。
- `run_dram_client.sh` / `run_master_dram.sh` 末尾没有 `&`，必须由外部加 `> log 2>&1 &`。
- `start_vllm_mooncake_ub_force.sh` 自己 `> vllm_8b.log 2>&1 &`，且 8000 被占用时会交互询问（非交互会被取消）。
- node1 的 `codeagent-vllm-1` 容器当前不存在，**必须先重建**（见 §4.2），且 `--gpus all`。

---

## 7. 监控、采集与分析

### 7.1 Prometheus / Grafana

- `docker start prometheus` / `docker start grafana`（node1）。
- `/home/p50065573/prometheus.yml`：global scrape 60s / eval 60s；job `vllm` → `141.61.84.245:8000/metrics` `scrape_interval: 1s`；job `mooncake-master` → `141.61.84.245:19005/metrics` `scrape_interval: 1s`。**没有抓 node2 的 vllm 或各 client 的 metrics**。
- 修改 prometheus.yml 属他人目录（`/home/p50065573`），**需先确认授权**；本流程默认不改。
- Grafana dashboard UID `advn78vtest`；`grafana/grafana-enterprise` 无持久化挂载。
- Prometheus 仅留 ~15 天，**当天采集**。

### 7.2 导出脚本 `grafana_export_v6_Benchmark.py`（node1 `/home/p50065573/`）

- 文件头常量：`GRAFANA_URL=http://141.61.84.245:3000`、API_KEY（脚本内硬编码，**不要外传**）、`DASHBOARD_UID="advn78vtest"`、`VAR_MODEL_NAME="Qwen3-8B"`、`DEFAULT_TIME_RANGE=15`、`DEFAULT_OUTPUT_DIR=grafana_export_output`。
- CLI：`-t/--time-range`（分钟）；`-o/--output`；`-from/--from-time` 与 `-to/--to-time` 可重复成对（多时间段）；无 `-from/-to` 时用 `-t`。
- 支持相对时间 `-from "now-60m" -to "now"`。
- 输出：`merged_all_panels_<from>-<to>.csv`、`summary_all_panels`、`panel_301_Token_Throughput_*`、`panel_510_TTFT_*`、`panel_567_E2E_Request_Latency_*`、`panel_569_Prefill_*`、`panel_570_Average_TTFT_*`。
- 采样间隔在 `query_panel_data` 的 `intervalMs`（默认 60000，即 1 分钟一个点），`maxDataPoints` 默认 1000。
- 运行：`cd /home/p50065573 && python3 grafana_export_v6_Benchmark.py -from "YYYY-MM-DD HH:MM:SS" -to "YYYY-MM-DD HH:MM:SS" -o <outdir>`；之后 `scp -r root@141.61.84.245:<outdir> ./`（wiki 里写的密码已失效，用 key 的 scp）。

### 7.3 Mooncake 日志分析 `mooncake_batch_analyze.py`

- 位置 `/home/p50065573/analysis_log/scripts/`（还有 `mooncake_batch_analyze2.py`、`mooncake_batch_analyze3.py`、`custom_charts3-0923.py`、`parse_mooncake_trace.py`、`show_transfer_fail_timeline.sh`）。
- CLI：`-i/--input`（输入目录，通常包含多个 `mc-*` 子目录）、`-o/--output`（默认 `output`）、`-f/--force`、`-m/--merge`。
- wiki 示例：
  - `python3 .../mooncake_batch_analyze.py -i /home/p50065573/analysis_log/mc-vllm/ -o /home/p50061600/share/analysis_log/output/output_0930/`（实际 wiki 原文写 `/home/w50061600/share/analysis_log/...`）
  - `python3 .../mooncake_batch_analyze.py -i /home/p50065573/analysis_log/test/ -o /home/p50065573/analysis_log/output`
- 目录命名约定（`/home/p50065573/analysis_log` 现有实例）：
  - `mc-20260924-095630--89-32-r1-dram-client`、`...-dram-master`（内含 `dram_master.log` 或 `mooncake/` 子目录）
  - `mc-20260924-121039--89-64-r1-ssd-client`、`...-ssd-master`
  - `mc-swe-client`/`-master`/`-vllm`、`mc-terminal-client`/`-master`/`-vllm`、`others-mc-master`/`others-mc-vllm`、`test/mc-20261008-093828--89-64-r1-dram-vllm`
- wiki 采集命令的目录结构：
  - 245：`mkdir -p /home/p50065573/analysis_log/mc-vllm/<name> && docker cp codeagent-vllm-1:/var/log/mooncake/. <dst>/`
  - 245：`mc-master/<name>` ← `codeagent-mooncake-master-1:/var/log/mooncake/.`
  - 各 client 宿主机：`mc-client/<name>` ← `codeagent-mooncake-ssd-client-1:/var/log/mooncake/.`
  - 这些路径属 `/home/p50065573`，**不建议直接写入**；编排默认写到 `/home/yin/ali_analysis/<tag>/`（可写边界）。

### 7.4 spdiag

- 各容器内 `/usr/bin/spdiag`；启动后 `spdiag start`，采集用 `spdiag show`（另有 `stop/clear/restart/status/watch/history/memstat/cachestat/mempoint`）。
- wiki 在 master、三个 client、27B vllm 上 `spdiag start`（8B vllm `start_vllm_mooncake_ub_force.sh` 流程里没有 `spdiag start`）。
- `spdiag show` 的输出要落盘到本地采集目录（`ali_bench.py` 的 collect 目前只打印到 stdout，**不落文件** → 接手方需改成 `> outputs/<tag>/<label>/spdiag.txt` 或类似）。

---

## 8. Harbor 控制面（node2）细节

- 目录 `/home/s30085340/codeagent`（owner `royi:royi`，权限 700，当前以 root 可读）。
- harbor 版本 0.20.0；**venv 实际在 `/root/venvs/harbor`**（`source /root/venvs/harbor/bin/activate`），不是 `/home/s30085340/venvs`。wiki 里写的 `source ~/venvs/harbor/bin/activate` 在 root 下等价。
- 目录结构：`agents/`、`auto_run/`、`batch-runs/`、`batch-runs-terminal/`、`configs/`、`jobs/`（5033 项历史 job）、`my_agents/`、`runtime/`、`task_logs/`、`tools/`，以及 `run_swebench_batch.sh`、`run_tasks_parallel.sh`、`run_tasks.sh`、`run_terminal_batch.sh`。
- `configs/terminal-arm64-opencode.yaml`（当前批处理用）：
  - `jobs_dir: /home/s30085340/codeagent/jobs`；`n_attempts: 1`
  - `agents: [{import_path: my_agents.local_opencode:LocalOpenCode, model_name: vllm/Qwen3-8B, env: {VLLM_API_KEY: local-token, NO_PROXY/no_proxy: "localhost,127.0.0.1,::1,141.61.84.245,141.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,.huawei.com"}, kwargs: {host_binary: "/root/.nvm/versions/node/v22.23.2/lib/node_modules/opencode-ai/bin/opencode.exe", opencode_config: {provider: {vllm: {name: Local-vLLM, npm: "@ai-sdk/openai-compatible", options: {baseURL: "http://141.61.84.245:8000/v1", apiKey: "{env:VLLM_API_KEY}"}, models: {Qwen3-8B: {name: "Qwen3-88"（typo，原样存在）, limit: {context: 30000, output: 8192}}}}}}}}]`
  - `environment: {type: docker, delete: true, force_build: false}`；`orchestrator: {type: local, n_concurrent_trials: 1}`
  - 另有 `configs/terminal-arm64-opencode-official.yaml`（内置 `name: opencode`，baseURL `http://141.61.84.247:18300/v1`）与两份 `.bak`。
- `my_agents/local_opencode.py`：继承 `harbor.agents.installed.opencode.OpenCode`，`name()` 返回 `local-opencode`，`install()` 把 `host_binary` 上传到容器 `/usr/local/bin/opencode`、chmod，并写 `/testbed/AGENTS.md`（system prompt）。
- `run_terminal_batch.sh <task_count> <concurrency>`（wiki 用 `./run_terminal_batch.sh 89 32`）：
  - 常量：`CODEAGENT=/home/s30085340/codeagent`、`TBENCH=/home/terminal-bench-2-1`、`TASK_LIST=$TBENCH/local-ready-tasks.txt`（89 条）、`HARBOR_VENV=/root/venvs/harbor`、`CONFIG=configs/terminal-arm64-opencode.yaml`、`DOCKER_POOL_TOTAL=512`（198.18.0.0/15 分 512 个 /24）。
  - 校验 task_count/concurrency 为正整数且 `<= 可用数`。
  - `RUN_ID=$(date +%Y%m%d-%H%M%S)`；`RUN_DIR=$CODEAGENT/batch-runs-terminal/$RUN_ID`；`logs/`、`results.txt`、`tasks.txt`、`docker-network-cleanup.log`。
  - 取清单前 N 条非空行 → `tasks.txt`。
  - 每任务：`TASK_PATH=$TBENCH/tasks/$TASK`；从 `task.toml` 取 `docker_image` 行；`docker image inspect` 校验本机存在（失败写 `image_missing`）；调用 `harbor run -c "$CONFIG" -p "$TASK_PATH" --job-name "${TASK}-${RUN_ID}-${INDEX}" > "$LOG" 2>&1`；成功/失败写 `results.txt`（`$TASK|SUCCESS|$LOG` 或 `$TASK|FAILED|exit_$EXIT_CODE|$LOG`）。
  - 并发方式 `xargs -P "$CONCURRENCY"`（脚本后半段，已见）。
  - 结束：`cleanup_docker_networks`（`docker network prune -f`，统计 198.18/198.19 占用并写 `docker-network-cleanup.log`）；打印 SUCCESS/FAILED 汇总。
  - 需要 `export PYTHONPATH=$CODEAGENT`（脚本内已做）。
  - **任务依赖 node2 本地已有 `docker_image`**（各 task.toml 声明的镜像），且 **编排跑的是 `harbor run` 本地 orchestrator**。
- `run_swebench_batch.sh`：同结构，`SWEBENCH=/home/swe-bench-verified-arm64`、`imported-arm64.txt`（159 条）、`CONFIG` 同上；wiki 用 `./run_swebench_batch.sh 128 128`。
- `harbor view jobs --host 141.61.84.247`（默认仅绑 127.0.0.1:8080-8089，`--host` 绑到宿主 IP）。
- 历史产物示例：`batch-runs-terminal/<RUN_ID>/{logs,results.txt,tasks.txt}`；`jobs/<job-name>/`（最新到 20261013）。
- `jobs/` 历史已有 5033 个目录，**采集/清理时别动 jobs**；`__env-main` 残留容器在 node2 上，清理见 §6 步骤 9。

---

## 9. 数据清理（wiki 原文动作）

- 各容器：`rm -rf /var/log/mooncake/*`；各容器：`rm -rf /mnt/ssd/*`。
- 检查循环（wiki）：
  ```bash
  for c in codeagent-mooncake-master-1 codeagent-mooncake-ssd-client-1 codeagent-vllm-1; do
    docker exec "$c" sh -c 'for d in /var/log/mooncake /mnt/ssd; do
      if [ ! -d "$d" ]; then printf "%s=NO_DIR " "$d"; elif [ -z "$(ls "$d" 2>/dev/null)" ]; then printf "%s=EMPTY " "$d"; else printf "%s=HAS_DATA " "$d"; fi; done; echo'
  done
  ```
- 杀进程：`pkill -f mooncake_client`、`pkill -f mooncake_master`、`pkill -f 'vllm serve'`（注意：**不要按 `mooncake_master` 粗杀**，节点上有他人进程；pkill 在容器内只影响容器 PID namespace 内进程，安全，但宿主机层面勿杀）。
- 删 node2 Harbor 残留：`docker ps -a --format '{{.Names}}' | grep '__env-main' | xargs -r docker rm -f`；校验 `grep -c '__env-main'` 为 0。
- 场景差异：HBM 只重启 vllm；DRAM 重启 mooncake_client；SSD 同理（重启 client 并确保 `/mnt/ssd` 清空）。

---

## 10. 已知不一致与风险清单（按严重度）

1. **[阻塞]** node1 上没有 `codeagent-mooncake-master-1` 与 `codeagent-vllm-1` 容器；无 `docker run` 脚本；需按 §4.1 参数 + `/home/w50061600/dockerimages-new/*.tar` 重建；vllm 容器需 GPU 透传（`--gpus all`）。
2. **[阻塞]** node1 3000 端口被宿主机 `/api --port 3000` 占用 → `docker start grafana` 会端口冲突。需改 grafana 端口映射/网络模式，或确认 `/api` 归属（他人进程勿 kill）。
3. **[阻塞]** 27B 支线完全不可用：无 `Qwen3.8-27B-FP8` 模型目录；node2/node3/node4 无 GPU 设备；node2 也没有 `Qwen3-8B/` 解包目录（只有 tar）。流程默认只用 245 的 Qwen3-8B。
4. **[高]** `start_vllm_mooncake_ub_force.sh`（与 `start_vllm_mooncake_ub.sh`）在 8000 被占用时走交互式 `read -n 1`，非交互 `docker exec` 会读到 EOF 取消；编排前必须先 pkill 旧 vllm 或预判端口空闲。
5. **[高]** `precheck` 的进程残留判断不能宽匹配 `mooncake_master`——node1 有他人 `mooncake_master --rpc_port=50060`（`/home/l00991539/e2b-nof-runtime`），node2 有他人 `mooncake_master --rpc_port=50095`（`/home/l00955908/nof268_runtime`）。应按端口 50055/8975/8000 或容器内 `pgrep` 判定。
6. **[中]** `/mnt/ssd` 不是独立盘，是根分区上的普通目录（根盘 20–40G 余量，80–90% 已用）；SSD 场景（`/mnt/ssd` 写 offload）容量受限。
7. **[中]** `MOONCAKE_OFFLOAD_FILE_STORAGE_PATH=/workspace/share/mooncake_ssd` 在 `start_vllm_mooncake_ub*.sh` 里未 `mkdir`，且四节点都不存在该目录；若 vllm 走 bucket backend 会可能报错（DRAM 场景 `enable_offload=false`，需确认是否实际使用；如报错可先 `mkdir -p /home/w50061600/share/mooncake_ssd`——属 `/home/w50061600` 非 `/home/yin`，需先确认授权）。
8. **[中]** Prometheus 只抓 245 的 vllm/master；node2 的 vllm（若未来可用）和 7 个 client 的 metrics 不在 scrape 里。Prometheus 容器无数据卷，重建会丢 TSDB；`/home/p50065573/prometheus.yml` 属他人目录，改前需授权。
9. **[中]** Grafana 容器无持久化挂载，dashboard provisioning 数据在容器层（Exited 7 周）；启动后 dashboard UID `advn78vtest` 是否还在需确认；导出脚本硬编码了 Grafana API key（敏感，勿外传）。
10. **[中]** 共享脚本在各节点不一致：node2 缺 `Qwen3-8B/`、缺 `start_vllm_mooncake_ub_force.sh`、缺 `run_master_dram.sh`（node2 列表无 `run_master_dram.sh`）；node3 缺 `download/`；node4 `download/` 有 whl 但无模型。共享目录在不同节点不是同一份内容 → 脚本/模型要按节点确认。
11. **[中]** node1 只有 `codeagent-vllm:latest=v1.1`，node2 的 `codeagent-vllm:latest` 是 `fc94aa9a949c`（本地构建，与 node1 不同），node3 是 `9a2dbabdb501`——同名 tag 不同 ID；跨节点不要假设镜像一致。
12. **[低]** `configs/terminal-arm64-opencode.yaml` 里 `models.Qwen3-8B.name: Qwen3-88` 是 typo（显示名），不影响 baseURL 路由，但如 agent 端按 name 匹配需注意。
13. **[低]** `ali_bench.py` 的 `harbor.venv_activate` 原为 `~/venvs/harbor/bin/activate`（在 root 下等价，但已改为绝对 `/root/venvs/harbor/bin/activate`）；`stage_collect` 的 Grafana 导出默认把 `-o` 指向 `/home/yin/ali_analysis/<tag>/output`（脚本在 `/home/p50065573` 下运行，`cd` 到脚本目录后 `-o` 绝对路径 OK）。
14. **[低]** `spdiag show` 在 `find` 时未落盘（见 §7.4）。
15. **[低]** 采集时 `docker cp` 拿的是 `/var/log/mooncake/*`，若 master/client 把日志同时写到 `/var/log/mooncake/<container>.log` 与 `/workspace/share/vllm_8b.log`（vllm 的 `vllm_8b.log` 在容器工作目录 `/workspace` → 实际是共享目录 `/home/w50061600/share/vllm_8b.log`，不在 `/var/log/mooncake`！）。**vLLM 日志需要单独从 `/workspace/vllm_8b.log`（= host `/home/w50061600/share/vllm_8b.log`）采集**，`docker cp codeagent-vllm-1:/var/log/mooncake/.` 拿不到 vllm 日志（只拿到 Mooncake 相关 plog）。这是 wiki 命令里的一个坑，`ali_bench.py` 目前也只 cp 了 `/var/log/mooncake`，接手方需补抓 vllm 日志。

---

## 11. 已交付编排器 `ali_bench.py`（可直接用 / 可改）

- 标准库 only；本地执行 `python ali_bench.py <stage> [-c configs/dram.json] [--scenario dram|hbm|ssd] [--dry-run]`。
- 子命令：`precheck` / `monitor --action up|down|status` / `clean-logs` / `start [--stack master,client,vllm]` / `health` / `harbor [--suite terminal|swebench --count --concurrency]` / `collect [--tag --from --to --skip-grafana]` / `cleanup` / `all`。
- 行为要点：通过 `ssh.exe -i urma_diag_key` 在节点上拼 `docker exec <c> bash -lc '<inner>'`；`start` 按 master→client→vllm 顺序；`collect` 把各节点日志 `docker cp` 到 `/home/yin/ali_analysis/<tag>/<label>`、跑 `mooncake_batch_analyze.py`、跑 `grafana_export_v6_Benchmark.py`、按节点 `scp -r` 回本地 `outputs/<tag>/`；`cleanup` 杀 3 类进程 + 清日志 + 删 node2 `__env-main`；`health` 检查端口/Prometheus targets/vllm `/v1/models`。
- 已知需修改的点（对照 §10）：precheck 宽匹配误判；未检查/清理 8000 占用导致 vllm 脚本交互取消；未采集 `/workspace/vllm_8b.log`；`spdiag show` 未落盘；`stage_start` 默认会尝试启动 27B（现已加 `enabled:false` 跳过）；`collect` 的 Grafana 导出区间需手工传 `--from/--to`（建议改为记录任务起止时间自动填）。

---

## 12. 建议的下一步（给开发 agent）

1. **先修 node1 容器**：按 §4.1 参数用 `docker load < tar` + `docker run` 建 `codeagent-mooncake-master-1`（image `codeagent-mooncake-master:v1.2`）与 `codeagent-vllm-1`（image `codeagent-vllm:v1.1`，加 `--gpus all`/`--device /dev/nvidia0` 等），挂载 `/home/w50061600/share:/workspace/share`、`/dev:/dev`、`/mnt/ssd:/mnt/ssd`、`/mnt/hugepages:/mnt/hugepages`、`/usr/local/cuda-12.9:/usr/local/cuda`，`--network host --privileged --memory=154618822656 --restart=always`，cmd `tail -f /dev/null`。
2. 处理 grafana 3000 冲突（改映射端口或换网络模式），启动 prometheus/grafana 并确认 `:9090` targets 与 dashboard UID。
3. 按 §6 手工跑通一遍 DRAM（先用 `runbook/DRAM_manual.md`），记录每步真实输出与耗时，作为自动化基线。
4. 把 §10 的修复项落到 `ali_bench.py`，并把执行结果沉淀为 `outputs/<tag>/`。
5. 需要改他人目录（`/home/p50065573/prometheus.yml`、`/home/w50061600/share/mooncake_ssd`）前先向用户确认授权；**只在 `/home/yin/` 下写**。

---

## 13. 只读探测证据（命令/输出摘要）

- 容器 inspect（node2）：`Binds ["/dev:/dev","/usr/local/cuda-12.9:/usr/local/cuda","/mnt/ssd:/mnt/ssd","/mnt/hugepages:/mnt/hugepages","/home/w50061600/share:/workspace/share"]`，`Cmd ["tail","-f","/dev/null"]`，`Memory 154618822656`，`NetworkMode host`，`Privileged true`，`RestartPolicy always`。
- 镜像 `docker images | grep codeagent`：见 §4.2。
- 脚本全文：`ssh root@141.61.84.245 "cat /home/w50061600/share/{run_master_dram.sh,run_dram_client.sh,run_master.sh,run_ssd_client.sh,start_vllm_back.sh,start_vllm_mooncake_ub_force.sh,start_vllm_mooncake_ub.sh,start_vllm_qwen3.8_mooncake_ub.sh,start_vllm_qwem3.8.sh,run_client.sh}"`（内容见 §5）。
- `prometheus.yml`、`grafana_export_v6_Benchmark.py`、`analysis_log/scripts/*`：`ssh root@141.61.84.245 "..."`。
- Harbor：`ssh root@141.61.84.247 "sed -n '1,240p' /home/s30085340/codeagent/run_terminal_batch.sh; cat /home/s30085340/codeagent/configs/terminal-arm64-opencode.yaml; wc -l /home/terminal-bench-2-1/local-ready-tasks.txt /home/swe-bench-verified-arm64/imported-arm64.txt"`。
- `ss -ltnp`（node1）：3000 被 `api`（pid 3382989）占用；50055/18015/19005/8000/8975 当前空闲；节点上无 vllm/mooncake_client 残留，仅他人 `mooncake_master --rpc_port=50060`。
- `/mnt/ssd` df：node1 196G/166G(90%)、node3 196G/147G(79%)、node4 196G/155G(84%)。