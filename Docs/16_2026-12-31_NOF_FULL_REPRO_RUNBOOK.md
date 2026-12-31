# NoF 全链路手动复现 Runbook（node1 + node4，2026-12-31 版）

> **历史记录。** 当前执行请用 [两节点与四节点测试手册](runbook/codex_guidance.md)。`rc=801` 与低带宽的因果关系待复验，旧 staging 开关无法强制批量中转。纯 peer 验收要求 `reg_mode=peer`。

> 目标：任何人不依赖自动化工具，从 Mooncake 源码编译开始，到 wheel 注入 vLLM 镜像、启动全部容器、跑回放实验，在 node1（141.61.84.245）和 node4（141.61.84.151）上完整复现当前 nof-2node 环境。
>
> 每步都标注：在哪个节点执行、执行结果的判据（[OK] 什么样）、常见失败与修复。
> 当前环境快照见文末附录 A；当前问题（rc=801 host staging fallback 实验）见附录 B。

## 0. 环境与分工总览

| 节点 | 角色 | 关键资源 |
|---|---|---|
| node1 · 141.61.84.245 | vLLM（GPU 4090D）、回放、Prometheus | `/home/yin/AliKV`（编排）、`/home/yin/kv-build`（编译）、`/home/w50061600/share`（模型）、`/home/y00909761/KVCacheBenchmark`（回放器） |
| node4 · 141.61.84.151 | etcd、Master、target | 11 块 NVMe（BDF 表在 cluster.json `disks`）、hugepages 2M |

两节点共同前置：
```bash
# 各自节点：核对巨大页、URMA 设备、盘
cat /proc/meminfo | grep -i huge       # node4 target 需 ≥4GiB 空闲 2M 大页
ls /dev/hugepages/                     # hugetlbfs 已挂载
urma_admin show --all | head -20       # URMA 设备在位（udmac0d1e2 等）
lsblk -o NAME,TYPE,SIZE,RO,SERIAL      # node4 盘清单核对
```

---

## 1. Mooncake 编译（node1）

### 1.1 源码与依赖

- 源码树：`/home/yin/nof/mooncake-vesegment`（当前 HEAD `b9b6512f`，含 NoF/GDR 补丁系列）
- SPDK：`/home/yin/nof/spdk`（pin `e12b7cb21`）
- URMA 库：`/home/yin/docker-share/umdk-urma-gdr-prefix`（含 `lib64/liburma.so` + `include/ub/umdk/urma`，是**补丁版驱动配套库**，不能换 `/usr/lib64/liburma.so`——旧版缺 `urma_register_seg_dmabuf` 会链接/加载失败）

### 1.2 一键编译（推荐路径，历史实跑验证）

复用 `docs/build_mooncake_930.sh`（源码树内自带，带完整注释）：

```bash
cd /home/yin/nof/mooncake-vesegment
bash docs/build_mooncake_930.sh \
  --src /home/yin/nof/mooncake-vesegment \
  --build-dir /home/yin/kv-build/build-<tag> \
  --prefix /home/yin/kv-build/install-<tag> \
  --etcd          # STORE_USE_ETCD=ON，master 要用 etcd 做元数据
  --with-wheel    # 产出 cp311 aarch64 wheel（注入 vLLM 镜像必需）
```

实际生效的 cmake 参数（从 `kv-build/build-2948137e.log` 实测记录，写脚本时已固定）：

```bash
cmake -S /home/yin/nof/mooncake-vesegment \
  -B /home/yin/kv-build/build-<tag> \
  -DUSE_UB=ON \
  -DUSE_NOF=ON \
  -DUSE_NOF_URMA=ON \
  -DUSE_NOF_GPU_DIRECT=ON \      # GPU Direct（dmabuf/peermem 数据面）
  -DUSE_CUDA=ON \
  -DUSE_URING=ON \
  -DUSE_HTTP=ON \
  -DUSE_ETCD=ON -DSTORE_USE_ETCD=ON \
  -DWITH_TE=ON -DWITH_STORE=ON \
  -DWITH_STORE_RUST=OFF -DWITH_P2P_STORE=OFF -DWITH_STORE_GO=OFF \
  -DBUILD_BENCHMARK=ON -DBUILD_UNIT_TESTS=OFF -DBUILD_EXAMPLES=ON \
  -DBUILD_SHARED_LIBS=OFF \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_DISABLE_FIND_PACKAGE_AWSSDK=ON \
  -DCMAKE_INSTALL_PREFIX=/home/yin/kv-build/install-<tag> \
  -DURMA_ROOT=/home/yin/docker-share/umdk-urma-gdr-prefix/include/ub/umdk/urma \
  -DURMA_LIBRARY=/home/yin/docker-share/umdk-urma-gdr-prefix/lib64/liburma.so \
  -DUMDK_ROOT=/home/yin/docker-share/umdk-urma-gdr-prefix \
  -DYLT_ENABLE_URMA=ON \
  -DCMAKE_EXE_LINKER_FLAGS="-L/home/yin/docker-share/umdk-urma-gdr-prefix/lib64" \
  -DCMAKE_SHARED_LINKER_FLAGS="-L/home/yin/docker-share/umdk-urma-gdr-prefix/lib64" \
  -DCMAKE_MODULE_LINKER_FLAGS="-L/home/yin/docker-share/umdk-urma-gdr-prefix/lib64" \
  -DMOONCAKE_ENABLE_SPDIAG=ON -DSpDiag_DIR=/usr/lib64/cmake/SpDiag
cmake --build /home/yin/kv-build/build-<tag> -j$(nproc)
cmake --install /home/yin/kv-build/build-<tag>
```

### 1.3 wheel 打包

```bash
cd /home/yin/nof/mooncake-vesegment
BUILD_DIR=/home/yin/kv-build/build-<tag> \
  bash scripts/build_wheel_nof.sh 3.11 /home/yin/kv-build/wheel-out-<tag>
```

- 脚本自动：拷 store.so/engine.so/nof_register/mooncake_master 等 → `python -m build --wheel` → `auditwheel repair`（exclude 列表很长，liburma/libspdiag 都在 exclude 里）→ 产出到 `wheel-out-<tag>/`。
- 产物名形如：`mooncake_transfer_engine-0.3.12.post1-cp311-cp311-manylinux_2_38_aarch64.whl`（~333MB）。
- **[OK] 判据**：`wheel-out-<tag>/` 下出现 `.whl`；`auditwheel repair` 无 ` undefined symbol` 报错。

### 1.4 已知坑（实跑踩过）

| 坑 | 症状 | 修复 |
|---|---|---|
| 旧 liburma 抢链 | `mooncake_master` 链接失败/`store.so undefined symbol: urma_register_seg_dmabuf` | `-L$(UMDK lib64)` 前置（上面 flags 已带）；运行期 `LD_LIBRARY_PATH` 也须前置 |
| 本机 import 验收失败 | venv 里 `import mooncake.store` 报同上 undefined symbol | 容器内不受影响（容器内用 `/opt/umdk-gdr` 的 lib）：`LD_LIBRARY_PATH=/opt/umdk-gdr/lib64:... python3 -c "import mooncake.store"` |
| auditwheel 修 wheel 体积暴涨 | wheel >300MB | 正常现象（vendored libs 全进去），当前就是 333MB |
| venv 不存在 | build_wheel_nof.sh 里 `command -v pip` 失败 | 先建 venv：`python3.11 -m venv /home/yin/venvs/mooncake-bench && pip install aiohttp paramiko build wheel auditwheel` |

---

## 2. Docker 镜像构建（node1）

### 2.1 镜像层叠关系

```
mooncake-runtime-nof-vsegment:202612221419.a09e1bd0c   ← runtime 基础镜像（JD 系，含 SPDK/二进制）
  └─ alikv-nof-runtime:<tag>   = runtime_base + etcd + patch_takeover.sh + 依赖库   （node4 三容器用）
codeagent-vllm:v1.1                                    ← vLLM 基础镜像（vllm 1.x + CUDA 12.9）
  └─ alikv-vllm-nof:<tag>     = vllm base + NoF wheel 注入 + kvcache_trace + 依赖库 （node1 vllm 用）
```

- wheel 注入机制（`AliKV/images/Dockerfile` 的 `vllm` stage，node1 上路径为 `/home/yin/AliKV/images/`）：
  1. runtime stage 里 `payload.sh` 找到（或由 `--wheel` 提供的）`mooncake_transfer_engine-*.whl`，连同 libfuse3/librdmacm 等一起放进 `/opt/transfer/`；
  2. vllm stage `COPY --from=payload /opt/transfer/ /opt/alikv-nof/`；
  3. `check-vllm.sh` 里 `pip install --no-index --no-deps --force-reinstall /opt/alikv-nof/mooncake_transfer_engine-*.whl` 完成**wheel 注入**，再检查 `MC_NOF_QPAIRS_PER_SEGMENT` marker（证明 NoF 版 store.so 已装上）。

### 2.2 构建命令（node1，项目根 `/home/yin/AliKV`）

```bash
cd /home/yin/AliKV/images
# 预检（不构建）：确认两个基础镜像存在且 arm64、etcd 可执行、wheel/trace 齐全
python3 prepare.py \
  --wheel /home/yin/kv-build/wheel-out-<tag>/mooncake_transfer_engine-0.3.12.post1-cp311-*.whl \
  --trace-dir <kvcache_trace 目录（含 force_tokens.py）>
# 确认输出后真构建：
python3 prepare.py --build \
  --wheel ...同上... --trace-dir ...同上...
```

- 生成的 tag 从 `Services-Deployment-ali/cluster.json` 的 `runtime_image`/`vllm_image` 字段读出，形如 `alikv-nof-runtime:202612310748.2948137e` / `alikv-vllm-nof:202612310748.2948137e`。
- **[OK] 判据**：两个 tag 都 `docker image inspect` 出来，且 `docker run --rm alikv-vllm-nof:<tag> python3 -c "from mooncake.store import MooncakeDistributedStore"` 容器内 import 成功（LD_LIBRARY_PATH 前缀 `/home/Mooncake/outputs/lib`）。

### 2.3 分发到 node4

runtime 镜像要传 node4（vllm 镜像只留 node1）：

```bash
# node1:
docker save alikv-nof-runtime:<tag> | gzip > /home/yin/docker-share/alikv-nof-runtime-<tag>.tar.gz
# node4:
docker load < /home/yin/docker-share/alikv-nof-runtime-<tag>.tar.gz
```

### 2.4 更新 cluster.json 的镜像 tag

```bash
# node1 /home/yin/AliKV/Services-Deployment-ali/cluster.json:
"runtime_image": "alikv-nof-runtime:<new-tag>",
"vllm_image":  "alikv-vllm-nof:<new-tag>",
# 同步发到 node4 的同名文件（node4 用 runtime_image 起 etcd/master/target）
```

---

## 3. GDR 三件套——4090D 上 GPU Direct 的前置（node1，一次性配置）

三件套缺一不可，全部由 `cluster.json` 里 `"gdr_hook": true` 自动注入（`alikv/nof.py` L164-196）。

| # | 组件 | 机制 | 作用 |
|---|---|---|---|
| 1 | `LD_PRELOAD=/opt/alikv/libgdr_geforce_hook.so` | hook cuMemAlloc→VMM、cuMemCreate 去 RDMA 标志重试、ioctl NV50_THIRD_PARTY_P2P | **绕过 GeForce `nvidia_p2p_get_pages -22`**（4090D 原生路径拒绝） |
| 2 | vllm 参数 `--enable-cumem-allocator` | vLLM KV cache 走 cuMemCreate/cuMemMap VMM | hook 只拦 VMM 分配；旧 allocator 分配的显存 hook 拿不到 |
| 3 | `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` | PyTorch 段式分配 | 配 2 才能通过 vLLM 校验 |

配套挂载与 env（gdr_hook=true 时自动加，无需手动）：
- `-v /home/yin/docker-share/umdk-urma-gdr-prefix:/opt/umdk-gdr:ro` + 覆盖 `/usr/lib64/liburma.so.0.0.3` 与 `/usr/lib64/urma`（容器内用补丁版 URMA 库）
- `MC_UB_GPU_MODE=gdr-peermem`、`MC_UB_TRANSPORT_CPU_STAGING=0`、`GDR_GEFORCE_VERBOSE=1`
- kv-transfer-config 自动加 `"enable_cross_layers_blocks": true`

**[OK] 判据**（启动时容器日志）：
```
[gdr-geforce] loaded (GPU 0). ioctl inspects only NVIDIA RM fds; cuMemAlloc->VMM
[gdr-geforce] DEVICE #0 hClient=... hDevice=... fd=...
NoF GPU Direct: CUDA provider registered, reg_mode=dmabuf     ← GDR 数据面注册成功
```
- dmesg 无新增 `nvidia_p2p_get_pages failed ... ret=-22`。
- 详见本仓库 `09_2026-12-30_GDR_HOOK_FIX_REPORT.md`。

**注意**：`reg_mode=dmabuf` 注册成功 ≠ dmabuf export 运行期可用。当前 4090D 无 Resizable BAR（BAR1 256MB），运行期 `cuMemGetHandleForAddressRange` 持续回 `rc=801` → per-block 回退注册 → 读带宽 7-11MB/s（根因见 `14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md`）。**修 A**：BIOS Resizable BAR（256MB→32GB）。**修 B**：`MC_NOF_GPU_STAGING_FALLBACK=1` 走 host staging（见附录 B）。

---

## 4. 容器启动（正式路径：ali_bench.py）

### 4.1 配置与预检（node1 与 node4 各自执行）

```bash
cd /home/yin/AliKV
SCENE=nof-2node
TAG=<你的 tag>        # 例：nof2n-1231-001
# node1:
NODE=node1
# node4:
NODE=node4
args=(--scenario "$SCENE" --tag "$TAG" --node "$NODE" -c Services-Deployment-ali/cluster.json)
python3 ali_bench.py precheck "${args[@]}"
```

- 两个节点必须使用**同一份** cluster.json（tag、镜像 ID 一致）。
- node1 需先 export 本轮凭据：
  ```bash
  read -rsp 'vLLM API key ' VLLM_API_KEY && echo
  read -rsp 'Grafana password ' GF_SECURITY_ADMIN_PASSWORD && echo
  export VLLM_API_KEY GF_SECURITY_ADMIN_PASSWORD
  ```

### 4.2 启动顺序

**node4 先启动**（etcd → master → target）：
```bash
cd /home/yin/AliKV && python3 ali_bench.py start "${args[@]}"   # NODE=node4
```
- etcd 起在 :17879/:17880，master :17701-17703，target :4420（URMA）。
- target 启动会按 cluster.json `disks.node4` 的 BDF 清单逐盘接管（nvme→vfio 驱动换绑）。**接管会覆盖盘数据**；盘清单务必逐条核对。
- **[OK] 判据**：`docker ps | grep alikv` 三个容器 Up；`urma_admin show --all` target EID 在位；master 日志 `nof_segment_total_capacity_bytes` 与盘数吻合（11 盘 ≈ 76TiB 池）。

**node1 后启动**（prometheus → vllm）：
```bash
cd /home/yin/AliKV && python3 ali_bench.py start "${args[@]}"   # NODE=node1
python3 ali_bench.py health "${args[@]}"
```
- **[OK] 判据**：health 通过；vllm 日志出现 `NoF GPU Direct: CUDA provider registered, reg_mode=dmabuf`；`curl http://127.0.0.1:8010/v1/models` 带钥匙可达；prometheus `:19090` 能查到 `master_nof_allocated_bytes`。

### 4.3 网络端口速查

| 端口 | 用途 | 节点 |
|---|---|---|
| 8010 | vLLM OpenAI API | node1 |
| 19090 | Prometheus | node1 |
| 13000 | Grafana（可选） | node1 |
| 17879/17880 | etcd client/peer | node4 |
| 17701-17703 | master RPC/metrics/CVM | node4 |
| 4420 | target URMA (NoF) | node4 |

### 4.4 手动 docker run 兜底（ali_bench.py 不可用时）

ali_bench.py 实际就是渲染 docker run 后执行，并把每个容器的完整命令存在 `outputs/<tag>/<node>/commands.json`。手动复现可直接照抄这些命令：

```bash
# 查看本轮渲染好的每个容器命令（含全部 env/volume）
python3 - <<'EOF'
import json, subprocess
d = json.load(open('/home/yin/AliKV/outputs/<tag>/node1/commands.json'))
for k, v in d.items():
    print('#', k)
    print(' '.join(v))   # 这就是可直接跑的 docker ... run 命令
EOF
```

node4 同理（`node4/commands.json`：etcd、master、target；`etcd` 命令见下，另两个结构同 vllm——env 全部 `-e K=V` 注入）。

etcd 完整命令模板（node4，替换 `<tag>` 与镜像 tag）：
```bash
docker run --detach --pull=never --name alikv-etcd --network host \
  --label org.alikv.run=<tag> \
  -v /home/yin/AliKV/outputs/<tag>/node4/etcd/data:/data \
  --entrypoint etcd alikv-nof-runtime:<img-tag> \
  --name=solo --data-dir=/data \
  --listen-client-urls=http://141.61.84.151:17879 \
  --advertise-client-urls=http://141.61.84.151:17879 \
  --listen-peer-urls=http://141.61.84.151:17880 \
  --initial-advertise-peer-urls=http://141.61.84.151:17880 \
  --initial-cluster=solo=http://141.61.84.151:17880 \
  --initial-cluster-state=new \
  --auto-compaction-mode=periodic --auto-compaction-retention=5m \
  --max-request-bytes=33554432
```

⚠️ 手动路径的三个易错点（commands.json 里都有，别抄丢）：
1. **vllm 容器 `-e VLLM_API_KEY`（无值）**：从 shell 环境继承。若启动 shell 没有 export 该变量，`entry.sh` 会因 `set -u` 报 `VLLM_API_KEY: unbound variable` 退出——**先 export 再 docker run**。
2. 所有 alikv-* 容器都带 `--privileged -v /dev:/dev -v /dev/hugepages:/dev/hugepages`（大页/设备直通必需）。
3. vllm 容器挂载 `config/mooncake.json:/opt/ali-template.json:ro`（mooncake 配置模板）与 `outputs/<tag>/node1/vllm/mooncake:/var/log/mooncake`（日志落盘位置——66MB 主日志就在这里）。

### 4.5 启动失败速查

| 症状 | 根因 | 处置 |
|---|---|---|
| `VLLM_API_KEY: unbound variable` | 手动 docker run 前没 export | 见 4.4 易错点 1 |
| vllm 反复重启、日志无 `NoF GPU Direct` | gdr_hook 未生效（LD_PRELOAD 失败 / 无 `--enable-cumem-allocator`）| 核对 cluster.json `gdr_hook: true`；核对 /opt/umdk-gdr 挂载 |
| vllm 日志 `refusing host staging (set MC_NOF_GPU_STAGING_FALLBACK=1 to allow)` + rc=801 洪水 | dmabuf export 不通（当前已知根因）| 附录 B |
| target 起不来、SPDK 日志 VFIO 错 | 盘被前一轮接管未释放 | `ali_bench.py stop`（同 tag 同配置）恢复驱动后再 start；不要手工 rm 容器 |
| master 连不上 etcd | etcd 未起/端口占用 | 先起 etcd 再 master；`ss -lntp | grep 17879` 排查 |

---

## 5. 回放实验（node1）

### 5.1 标准冒烟（先跑这个验证链路）

```bash
cd /home/yin/AliKV
# 2 任务 × 并发 1 的 replay 冒烟（suite=replay, count=2, concurrency=1）
python3 ali_bench.py run "${args[@]}" --batch smoke --count 2 --concurrency 1
```
- 参数语义：`--batch`=输出子目录名；`--count`=任务数；`--concurrency` 支持多档（空格分隔）。
- **[OK] 判据**：`outputs/<tag>/benchmark/smoke/c1/summary.json` 有 `errors: []`；`replay.log` 请求全部 success。
- 参考（12-31 实测）：smoke c1（count=2, conc=1）512 秒完成，53 条请求，NoF 分配 18.7GB。

### 5.2 正式 32×8 replay

```bash
python3 ali_bench.py run "${args[@]}" --batch replay --count 32 --concurrency 8
```
- 单进程回放，32 任务、session concurrency 8、上下文 30000、forced 模式。
- 产物：`outputs/<tag>/benchmark/replay/c8/`（metrics.csv / summary.json / replay.log / selection.json）。

### 5.3 手动 kvcache-replay 命令（不走 ali_bench.py）

```bash
# 先 export VLLM_API_KEY（同 4.4）
/home/y00909761/KVCacheBenchmark/.venv/bin/kvcache-replay \
  --manifest /home/y00909761/KVCacheBenchmark/data/swe-smith_tool_qwen3_8B.jsonl.gz \
  --tokenizer /home/w50061600/share/Qwen3-8B \
  --model Qwen3-8B \
  --context-length 30000 --min-task-context-tokens 8000 \
  --num-tasks 2 --seed 20261011 --session-concurrency 1 \
  --measure-min-prompt-tokens 0 \
  --output-mode forced \
  --endpoints http://127.0.0.1:8010 \
  --api-key "$VLLM_API_KEY" \
  --results <dir>/requests-swe-bench-n2-c1.jsonl \
  --summary  <dir>/summary-swe-bench-n2-c1.json \
  --selection-out <dir>/selection-swe-bench-n2-c1.json
```

### 5.4 关键观测点（判断链路健康度）

vllm 容器周期日志（`grep -E 'save_put|load_get' /var/log/mooncake/mooncake-transfer-engine.node1.root.log.INFO.*` 或 vllm 日志）：

| 指标 | 健康 | 当前病灶 |
|---|---|---|
| `load_get avg_ms` | 亚秒级 | 134,000-240,000 ms（≈135-240 秒）→ 走了 rc=801 回退 |
| `save_put avg_ms` | 亚秒级 | 与 load_get 成对慢（同根因） |
| `lookup_exists avg_ms` | ~2ms | ✅ 正常 |
| `load_get_failed_keys` | 0 | ✅ 正常（能读出来，只是慢） |
| 带宽估算（bytes/ms） | ≥数百 MB/s | 仅 7-11 MB/s |

Prometheus 查询：
```bash
curl -s 'http://141.61.84.245:19090/api/v1/query?query=master_nof_allocated_bytes' 
curl -s 'http://141.61.84.245:19090/api/v1/query?query=nof_segment_total_capacity_bytes'
```

日志级证据（rc=801 洪水 = per-block 回退注册在进行）：
```bash
# 容器内主日志按分钟统计 rc=801 次数（>500 次/分钟即在做逐块回退注册）
grep -c 'rc=801' /home/yin/AliKV/outputs/<tag>/node1/vllm/mooncake/mooncake-transfer-engine.node1.root.log.INFO.*
```

---

## 6. 停止（保留现场与完全撤销）

```bash
# 采样停（node4 与 node1 各自执行；顺序 node1 → node4，master 最后退）
python3 ali_bench.py collect "${args[@]}"   # 留证：status、日志、counters
python3 ali_bench.py status  "${args[@]}"   # 查看当前状态
python3 ali_bench.py stop    "${args[@]}"   # 停容器 + 恢复盘驱动（nf → nvme 换绑回来）
```

- stop 依据 `/var/lib/mooncake/nof-nvme-claims` 归属记录恢复驱动；有占用或身份不符会保留报错，处理后重跑同一命令即可。
- 仅停 replay 不停服务：`kill <kvcache-replay pid>`，服务栈（vllm/master/target/etcd）保留即可随时复跑。

---

## 附录 A：当前环境快照（2026-12-31 撰写时）

- 运行 tag：`nof2n-1231-001`；cluster.json 镜像：`alikv-nof-runtime:202612310053.dd4e7909`（node4 三容器）、`alikv-vllm-nof:202612310748.2948137e`（node1 vllm）
- 源码：`b9b6512f [Performance] Register the NoF GPU allocation once instead of per I/O`（该提交正是附录 B 问题的缓解尝试之一）
- 12-31 状态：replay 32×8 已中途 kill（12:29），服务栈全保留在线
- 根因分析与修复方案：`14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md`

## 附录 B：host staging A/B 实验（当前待办，任务 #12）

目的：验证 `MC_NOF_GPU_STAGING_FALLBACK=1`（读经 host staging memcpy 中转，不再对每块 GPU 显存做 dmabuf export→失败→peermem 重复注册）能否把 load_get 从 7-11MB/s 提升一个量级以上。

已就绪/已完成的部分：
1. ✅ 渲染源已改：`Services-Deployment-ali/cluster.json` 的 `nof.initiator_env` 已加 `"MC_NOF_GPU_STAGING_FALLBACK": "1"`（备份 `cluster.json.bak.staging-fallback`）
2. ✅ vllm 重建命令已备：`/tmp/vllm_cmd_staging.json`（node1，原 202 元素 docker run + 插入 `-e MC_NOF_GPU_STAGING_FALLBACK=1`）
3. 开关机制确认：store.so 中已确认 `MC_NOF_GPU_STAGING_FALLBACK` 变量与日志 `refusing host staging (set MC_NOF_GPU_STAGING_FALLBACK=1 to allow)`

卡点（12-31 现状）：vllm 旧容器已停删后，发现重建容器必须提供 `VLLM_API_KEY`（`entry.sh` 是 `set -u` + `"$VLLM_API_KEY"` 引用，该变量只存在于当时交互式 shell 的环境，不在任何文件中——`-e VLLM_API_KEY` 无值形式会从启动者环境继承）。需要人工提供一个新的 key 值（或用旧值）后再按 4.4 的手动路径重建。

恢复步骤（拿到 key 后）：
```bash
# node1:
export VLLM_API_KEY='<你的key>'
docker rm -f alikv-vllm   # 清掉 Exited 的失败容器
python3 - <<'EOF'
import json, subprocess, os
cmd = json.load(open('/tmp/vllm_cmd_staging.json'))['vllm']
r = subprocess.run(cmd, capture_output=True, text=True)
print('rc=', r.returncode, r.stdout[:64], r.stderr[-200:] if r.returncode else '')
EOF
# 验证：
docker exec alikv-vllm bash -c 'env | grep MC_NOF_GPU_STAGING_FALLBACK'    # 应输出 =1
docker logs alikv-vllm 2>&1 | grep -m3 'NoF GPU Direct'                      # reg_mode 仍应为 dmabuf（注册层），但 IO 层走 staging
docker logs alikv-vllm 2>&1 | grep -m2 'refusing host staging' || echo '无 refusing = fallback 已生效'
# 随后跑冒烟对比：
python3 ali_bench.py run "${args[@]}" --batch smoke-staging-ab --count 2 --concurrency 1
# 对比 outputs/<tag>/benchmark/smoke/c1（基线 7-11MB/s）与 smoke-staging-ab/c1 的 load_get 平均耗时
```

判定标准：
- load_get avg_ms 从 135-240s 降一个量级以上 → 主因确认为 rc=801 per-block 回退；staging fallback 作为临时方案，同时排期 BIOS Resizable BAR（方案 A）；
- 无改善 → 说明瓶颈另有其处（回退注册可能不是唯一开销），继续排查方向：SPDK target CPU 亲和性、`MC_NOF_*` I/O 深度参数（`MC_NOF_INFLIGHT_BYTES_LIMIT`、`MC_NOF_SUBMIT_CHUNK_BYTES`）、URMA lane 数。
