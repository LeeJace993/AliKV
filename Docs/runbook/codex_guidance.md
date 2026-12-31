# AliKV NoF 测试手册 · 两节点与四节点，UB / RDMA × GDR / POSIX

2026-12-31 审阅 · [总览](../README.md) · [历史结果](../15_2026-12-31_RUN_RESULTS_SUMMARY.md) · [纯 peer 验收标准](../18_2026-12-31_NoF_peer.md)

**本表按 vLLM + Mooncake 的端到端回放评估。** 若只想先测 UB 硬件基线，SPDK 已有独立的 [posix / peermem 对照工具](#perf)，请注意它的读测试也会写盘。

**现在先跑 node1 + node4 的 UB / GDR，强制 peer-memory，禁用 DMA-BUF 导出和 CPU 回退。** 当前 AliKV 不能用一个开关切完八组。SPDK 可以把两种传输编进同一版，现场两端是否都编进去了还要查。即使都有，还缺 RDMA 部署、vLLM 批量 CPU 中转和 RDMA 显存直通三部分。

- **现场 Agent 先做** [附录 A 只读采集](#agent)，尤其是两端 SPDK 编译命令、实际库、网卡和现有容器归属。可同时看第 0–1 步，先别重编 SPDK。
- **复现当前主线**按第 0–6 步执行。命令按节点在本机 Bash 中运行，沿用同一终端的变量。每个检查失败即停，保留现场。文中的镜像、硬件及服务状态来自历史记录，本文没有执行远端构建、接管或压测。
- **补齐矩阵**看第 7–9 步。标为“待开发”的接口没有可直接运行的参数。四节点另需 node2、node3 提供盘和网络清单。

## 先分清两个开关

| 选择 | 决定什么 | 本项目含义 |
|---|---|---|
| UB / RDMA | 从发起端到 Target 用哪种 NVMe-oF 传输 | UB 对应 SPDK `trtype:URMA`。RDMA 指 SPDK `trtype:RDMA`，需要 verbs、RDMA CM 和可用的 RoCE 或 IB 数据网 |
| GDR / POSIX | SPDK 读写的数据缓冲区在哪 | GDR 直接使用 CUDA KV 地址。POSIX 沿用现场基线 SPDK `urma_perf -M posix` 的显式 CPU 中转定义，写时 GPU → 主机 → NoF，读时反向。`-M cpu` 则只用主机内存 |
| 两节点 / 四节点 | 谁提供盘，如何组织空间 | 两节点裸 NoF，四节点 NoF VSegment。两者都使用远端存储，均不启用文件 offload |

只比较 NoF 数据路径。Master RPC 可以继续走 TCP。Mooncake TE 的 `protocol=ub`、`MC_UB_GPU_MODE`、SPDK 的 `sock_posix` 和 NVMe-oF 的 transport 各管不同层。若还要把 TE 一并换成 RDMA，另做一组实验。`--with-urma-dmabuf` 是编译能力，本轮运行时仅允许 `peer`。

| 拓扑 | 传输 | KV 数据路径 | 当前能否测 | 放行条件 |
|---|---|---|---|---|
| 2 | UB | GDR | 有历史读写，严格版待复验 | 第 0–6 步，确认实际 NoF 回读 |
| 2 | UB | POSIX | 待开发 | 强制批量双向主机中转，核对拷贝量 |
| 2 | RDMA | POSIX | 待开发、待查网卡 | 先验独立 RDMA 主机缓冲区 I/O，再接批量中转 |
| 2 | RDMA | GDR | 待开发 | RDMA 专用 GPU 注册、地址转换及完成验证 |
| 4 | UB | GDR | 有编排，未验收 | 四台各有 11 块专用盘，检查跨主机布局和各成员直通 |
| 4 | UB | POSIX | 待开发 | 四节点资源就绪，CPU 中转覆盖 VSegment 分片 |
| 4 | RDMA | POSIX | 待开发 | 四台 RDMA 数据面及主机路径通过，逐成员核对 |
| 4 | RDMA | GDR | 待开发 | 两节点 RDMA GDR 通过，再验四台所有成员和本机路径 |

**审阅修正**　[14 号报告](../14_2026-12-31_NOF_READ_BW_ROOT_CAUSE.md) 的 7–11 MB/s 和 87,763 次 `rc=801` 是历史观测。全程错误数除以某一批的 450 个 key 推不出单块耗时。4 个 key 等 129 秒也可能包含排队。`801` 说明当次导出不支持，无法据此认定 BAR1 是根因或改 BIOS 后必然提速。先比较纯 peer 的两种注册方式，再按同一批次量注册、等待和完成时间。不要沿用 [16 号手册](../16_2026-12-31_NOF_FULL_REPRO_RUNBOOK.md) 附录 B 做 POSIX 对照。

## 第 0 步 · node1 固定源码和实验版本

基线为团队 [Mooncake 的 mooncake-vesegment 分支](https://github.com/LeeJace993/Mooncake/tree/mooncake-vesegment) `08af3931`、SPDK 发起端 `44fca8a72`、现场 AliKV。先用独立工作树，保留原目录的 `docs/build_mooncake_930.sh`、`go.mod/go.sum` 和现场配置。以下命令从已有 Mooncake 仓库取指定提交，不改变原分支。若构建机只有离线仓库且已有该提交，可略过 fetch，直接核对提交。

```bash
set -euo pipefail
umask 077
ALI=/home/yin/AliKV
SRC=/home/yin/nof/mooncake-vesegment
S=/home/yin/nof/spdk-cpu
U=/home/yin/docker-share/umdk-urma-gdr-prefix
REV=08af3931acaa0d2862d4f32e17be286c17d512ea
RUN=/home/yin/kv-build/peer-$(date +%Y%m%d-%H%M%S)
mkdir "$RUN"
MC="$RUN/mooncake"
B="$RUN/build"
W="$RUN/wheels"
readlink -f "$SRC"
git -C "$SRC" status --short
git -C "$SRC" fetch https://github.com/LeeJace993/Mooncake.git refs/heads/mooncake-vesegment
git -C "$SRC" merge-base --is-ancestor "$REV" FETCH_HEAD
git -C "$SRC" worktree add --detach "$MC" "$REV"
git -C "$MC" submodule update --init --recursive
git -C "$MC" rev-parse HEAD
git -C "$SRC" diff HEAD --stat -- docs/build_mooncake_930.sh mooncake-common/etcd
cd "$ALI"
git status --short
git rev-parse HEAD
cp -p Services-Deployment-ali/cluster.json "$RUN/cluster.before.json"
printf '本轮构建目录 %s\n' "$RUN"
```

若 `SRC` 不存在，在空目录先用 `git clone --branch mooncake-vesegment https://github.com/LeeJace993/Mooncake.git "$SRC"`。若现场使用更晚的必要修复，先核对其包含 `08af3931`，记录完整 SHA 后以该版另起实验。新工作树不带现场未提交修改，构建依赖若需补丁，先逐项审阅并留档。**不要用本地 AliKV 示例覆盖 node1**。文档 16 的现场版有 Hook 注入，本地模板另有严格 peer 校验，两边需要合并确认。可对照 [AliKV 变更](https://github.com/LeeJace993/AliKV/commit/6b5b2a2) 和第 4 步的最终渲染。

## 第 1 步 · 先决定 SPDK 是否需要编译

node1 检查 **真正会链接进 wheel 的静态库**。历史记录指向 `spdk-cpu`，另一个 `/home/yin/nof/spdk` 曾是 `e12b7cb21`，二者不可混用。

```bash
git -C "$S" rev-parse HEAD
git -C "$S" status --short
grep -E '^CONFIG_(URMA|URMA_DIR|URMA_PEERMEM|URMA_DMABUF|RDMA|RDMA_PROV)[?]?=' "$S/mk/config.mk"
SI=/usr/local/include
SL=/usr/local/lib
DI=/usr/local/include
DL=/usr/local/lib
sha256sum "$S/build/lib/libspdk_nvme.a" "$SL/libspdk_nvme.a"
ar t "$SL/libspdk_nvme.a" | grep -E 'nvme_(rdma|urma)(\.c)?\.o$'
grep -n 'spdk_nvme_urma_register_memory_for_qpair' "$SI/spdk/nvme_urma.h"
nm -g --defined-only "$SL/libspdk_nvme.a" | grep 'spdk_nvme_urma_register_memory_for_qpair'
grep -n is_gpu_seg "$U/include/ub/umdk/urma/urma_types.h"
nm -D "$U/lib64/liburma.so" | grep urma_register_seg_dmabuf
```

1. **先跑 UB / GDR**。确认 `URMA=y`、`URMA_PEERMEM=y`、头文件与静态库均有整池接口，库来源和运行期 UMDK 一致即可复用。若双模式构建，保留相匹配的 DMA-BUF 动态符号。上面最后一项针对现场双模式版。两份归档哈希不同就先溯源。
2. **准备 RDMA**。若已见 `RDMA=y` 和 `nvme_rdma.o`，还要查 Target 端 `nvmf_tgt`。只有一侧支持不能通。缺能力才按第 7 步另建双传输版本。单做 peer 复验不必等 RDMA。
3. **核对 ABI**。历史旧 wheel 按 48 字节构造 `urma_seg_cfg_t`，运行库按 56 字节读取，导致 HOST 段误进 GPU P2P。现场要求带 `is_gpu_seg` 的同一套头、库和 provider。核对工作树、安装目录、容器实际映射三处，不能只看镜像名。详见 [12 号记录](../12_2026-12-30_UMDK_LIBURMA_STATUS.md)。

## 第 2 步 · node1 显式配置 CMake，打独立 wheel

**无需先编辑 CMakeLists.txt。** 这一版 `USE_NOF_GPU_DIRECT=ON` 依赖 `USE_NOF_URMA=ON` 和 `USE_NOF=ON`。仓库原版 `docs/build_mooncake_930.sh` 把 GPU Direct 和 CUDA 都写成 OFF，默认 SPDK 提交也不同。按现场记录显式传参，避免走它的自动安装或分发流程。

使用已备好的 **独立 Python 3.11 构建环境**，含 CUDA 12.9 开发工具、Go/etcd 构建依赖、CMake、编译器和打包工具。`build_wheel_nof.sh` 会清理工作树内打包目录并可能升级 Python 工具，勿在生产 venv 里运行。以下沿用现场 SpDiag 路径，若现场实际关闭则改成 `-DMOONCAKE_ENABLE_SPDIAG=OFF` 并去掉 `SpDiag_DIR`，两组保持一致。

```bash
cd "$MC"
: "${VIRTUAL_ENV:?先激活独立的 Python 3.11 构建 venv}"
python -c 'import sys,platform; assert sys.version_info[:2]==(3,11) and platform.machine()=="aarch64"'
export PATH=/usr/local/cuda-12.9/bin:$PATH
export LD_LIBRARY_PATH="$U/lib64:$U/lib64/urma:/usr/local/cuda-12.9/lib64:${LD_LIBRARY_PATH:-}"
nvcc --version
go version
cmake -S "$MC" -B "$B" \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$RUN/install" \
  -DPython3_EXECUTABLE="$(command -v python)" \
  -DUSE_UB=ON -DUSE_NOF=ON -DUSE_NOF_URMA=ON \
  -DUSE_NOF_GPU_DIRECT=ON -DUSE_CUDA=ON \
  -DUSE_HTTP=ON -DUSE_URING=ON -DUSE_ETCD=ON -DSTORE_USE_ETCD=ON \
  -DWITH_TE=ON -DWITH_STORE=ON -DWITH_STORE_RUST=OFF \
  -DWITH_P2P_STORE=OFF -DWITH_STORE_GO=OFF -DBUILD_SHARED_LIBS=OFF \
  -DBUILD_BENCHMARK=ON -DBUILD_UNIT_TESTS=OFF -DBUILD_EXAMPLES=ON \
  -DCMAKE_DISABLE_FIND_PACKAGE_AWSSDK=ON \
  -DSPDK_INCLUDE_DIR="$SI" -DSPDK_LIB_DIR="$SL" \
  -DDPDK_INCLUDE_DIR="$DI" -DDPDK_LIB_DIR="$DL" \
  -DUMDK_ROOT="$U" -DURMA_ROOT="$U/include/ub/umdk/urma" \
  -DURMA_INCLUDE_DIR="$U/include/ub/umdk/urma" -DURMA_LIBRARY="$U/lib64/liburma.so" \
  -DYLT_ENABLE_URMA=ON -DCMAKE_EXE_LINKER_FLAGS="-L$U/lib64" \
  -DCMAKE_SHARED_LINKER_FLAGS="-L$U/lib64" -DCMAKE_MODULE_LINKER_FLAGS="-L$U/lib64" \
  -DMOONCAKE_ENABLE_SPDIAG=ON -DSpDiag_DIR=/usr/lib64/cmake/SpDiag \
  2>&1 | tee "$RUN/configure.log"
grep -E '^(USE_(CUDA|UB|NOF.*|ETCD)|STORE_USE_ETCD|SPDK_.*DIR|DPDK_.*DIR|URMA_.*|_?Python3_EXECUTABLE):' "$B/CMakeCache.txt"
grep -E '^HAVE_SPDK_URMA_WHOLE_POOL:INTERNAL=1$' "$B/CMakeCache.txt"
```

确认所有预期开关均为 ON、路径正确、整池编译探测通过后再继续。探测失败要查看 CMake 编译错误并修正头库组合，用新构建目录复测，不能手填探测结果。

```bash
cmake --build "$B" -j 8 2>&1 | tee "$RUN/build.log"
mkdir "$W"
BUILD_DIR="$B" bash scripts/build_wheel_nof.sh 3.11 "$W" 2>&1 | tee "$RUN/wheel.log"
shopt -s nullglob
wheels=("$W"/mooncake_transfer_engine-*cp311*manylinux*aarch64.whl)
test "${#wheels[@]}" -eq 1
WHL="${wheels[0]}"
sha256sum "$WHL"
python -m zipfile -l "$WHL" | grep -E 'mooncake/(store.so|engine.so|nof_register|mooncake_master)'
```

此处从构建目录打包，无需覆盖系统安装。若现场脚本改过，核实 `store.so` 来自 `$B/mooncake-integration`，保留构建日志和 wheel 摘要。`undefined symbol: urma_register_seg_dmabuf` 时查加载的 `liburma`，切 peer 也不能消除双模式二进制的链接依赖。

## 第 3 步 · node1 生成独立配置和镜像，分发 runtime

使用现场项目中的 `images` 和 `Services-Deployment-ali`。本地版 `images/prepare.py` 固定读相邻的 `Services-Deployment-ali/cluster.json`，没有 `-c`。下面在独立目录准备镜像，业务目录仍保留原配置。先确认现场 `prepare.py --help` 与下列接口相符。若现场脚本另依赖项目其他文件，在完整的现场工作副本操作。

```bash
cd "$ALI"
python3 images/prepare.py --help
mkdir "$RUN/package"
cp -a images Services-Deployment-ali "$RUN/package/"
CFG="$RUN/package/Services-Deployment-ali/cluster.json"
test ! -L "$CFG"
IMAGE_TAG="$(date +%Y%m%d%H%M).$(git -C "$MC" rev-parse --short=8 HEAD)"
python3 - "$CFG" "$IMAGE_TAG" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
c = json.loads(p.read_text())
n = c["nof"]
n["runtime_image"] = "alikv-nof-runtime:" + sys.argv[2]
n["vllm_image"] = "alikv-vllm-nof:" + sys.argv[2]
n["initiator_env"].update({
    "MC_UB_GPU_MODE":"gdr-peermem", "MC_UB_TRANSPORT_CPU_STAGING":"0",
    "MC_NOF_GPU_REG_MODE":"peer", "MC_NOF_GPU_STAGING_FALLBACK":"0",
    "MC_NOF_WHOLE_POOL_REGISTER":"1", "MC_NOF_WHOLE_POOL_STRICT":"1"
})
n["target_env"]["SPDK_URMA_IMPORT_CACHE"] = "0"
s = c["scenarios"]["nof-2node"]
s.update(master="node4", driver="node1", targets=["node4"], disks_per_target=11,
         urma_dev="raw", vsegment=False, read_cache_mib=0)
assert c["server"] == "node1" and n["bdev"] == "nvme"
assert s["forced"] and s["suite"] == "replay" and not s["offload"]
for k in ("runtime_base", "vllm_base", "runtime_image", "vllm_image", "ports", "devices"):
    print(k, n[k])
print("node4 BDF", n["disks"].get("node4"))
p.write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n")
PY
```

- 人工核对 `runtime_base`、`vllm_base`、Hook 文件、挂载、端口、模型目录、node4 的盘白名单和现有归属。沿用现场两个原始基础镜像 ID，不能从旧示例猜 tag。`urma_dev=raw` 表示类型，`nof.devices.node1/node4` 填 `auto` 或各机实际 ACTIVE 的 `udmac0d1e2` 等，不能填 `raw`。
- `SPDK_URMA_IMPORT_CACHE=0` 是本文为多轮客户端重建选择的对照条件。先确认实际 Target 版本识别该变量。老实现按 transport 生命周期缓存远端段，同址重映射有风险。关闭会增加 import 成本，A/B 必须同值。使用默认缓存的固定池历史结果另列，不能混算。详见 [18 号生命周期说明](../18_2026-12-31_NoF_peer.md)。
- 本地 `images/Dockerfile` 的 runtime 继承基础镜像内的 Master、`nof_register`、SPDK 和脚本。`--wheel` 经 payload 注入 vLLM。若要更换 Target 二进制、SPDK 协议或 Master，先重做匹配的 `runtime_base` 并核对兼容性。**给旧 runtime 换标签不会增加 RDMA 能力。**

```bash
find /home/y00909761/KVCacheBenchmark -path '*/kvcache_trace/force_tokens.py' -print
read -r -p '填写与回放器匹配的 kvcache_trace 目录绝对路径 ' TRACE
test -f "$TRACE/force_tokens.py"
test -s "$WHL"
PREP="$RUN/package/images/prepare.py"
python3 "$PREP" --wheel "$WHL" --trace-dir "$TRACE"
```

无 `--build` 时只检查部分宿主输入。确认两个新标签未占用、arm64 基础镜像和 etcd 正确再构建。记录镜像完整 ID，runtime 通过现有制品库或离线介质分发。node1 保留 vLLM 镜像。

```bash
python3 "$PREP" --build --wheel "$WHL" --trace-dir "$TRACE"
RT="alikv-nof-runtime:$IMAGE_TAG"
docker image inspect "$RT" "alikv-vllm-nof:$IMAGE_TAG" --format '{{.Id}} {{.Architecture}} {{json .RepoTags}}'
docker image save -o "$RUN/runtime.tar" "$RT"
cp "$CFG" "$RUN/peer-b.json"
(cd "$RUN" && sha256sum runtime.tar peer-b.json > SHA256SUMS)
```

把 `runtime.tar`、`peer-b.json`、`SHA256SUMS` 和相同版本的编排文件备到对应节点。node4 在收到的目录执行下列命令，先确认没有同名异 ID 的镜像。四节点每台 Target 均需要该 runtime。

```bash
sha256sum -c SHA256SUMS
docker image load -i runtime.tar
docker image inspect "$(python3 -c 'import json;print(json.load(open("peer-b.json"))["nof"]["runtime_image"])')" --format '{{.Id}}'
```

## 第 4 步 · 每台本机预览、核对、预检

**先处理旧轮归属。** 12-31 16:00 快照曾记录 `nof2n-1231-001` 的 node4 服务仍在线，node1 有失败容器。先取附录 A 的最新状态。若旧轮仍占用容器名、端口、GPU 或盘，先用旧配置、旧 tag 留证，由原负责人按第 6 步正常结束。身份不符即停，不强删、不手工解绑。`config_id` 取决于整个配置和场景，改一个环境变量也应另起 tag。

在 node1、node4 分别执行。将同一份 `peer-b.json` 放到两机各自的本地目录。`TAG` 为示例，两个终端使用相同且未用过的值。不要把含凭据的完整命令或配置贴回。

```bash
set -euo pipefail
umask 077
cd /home/yin/AliKV
read -r -p '本机节点名 node1 或 node4 ' NODE
[[ "$NODE" == node1 || "$NODE" == node4 ]]
read -r -p '本轮 peer-b.json 绝对路径 ' CFG
sha256sum "$CFG"
SCENE=nof-2node
TAG=nof2-ub-peer-b-001
args=(--scenario "$SCENE" --tag "$TAG" --node "$NODE" -c "$CFG")
python3 ali_bench.py plan "${args[@]}"
python3 ali_bench.py render "${args[@]}"
```

每台使用独立的本地 `outputs`。`render` 一次生成全体节点计划，同一输出位置和 tag 不要再次渲染。若共用文件系统，为各机选择不同的 `--output`，并在后续全部命令沿用。

**逐项核对 `outputs/$TAG/render/node1.json` 和 `node4.json`**。`plan` 与 `render` 只说明将执行的命令。容器内脚本可能覆盖变量，启动后还需核对实际进程。

| 对象 | 必须看到 | 缺失时处理 |
|---|---|---|
| node1 vLLM | 新镜像、六项 peer 环境、`LD_PRELOAD=/opt/alikv/libgdr_geforce_hook.so`、`--enable-cumem-allocator`、`PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` | 查现场 `alikv/nof.py`、`services.py` 和挂载目录。单填 `gdr_hook: true` 不能证明注入成功 |
| vLLM 依赖 | Hook 文件可读，`/opt/umdk-gdr` 及实际 provider 指向匹配 gdr-prefix，CUDA、模型挂载正确 | 检查 `entry.sh` 最终库搜索顺序，避免系统旧库抢先加载 |
| KV 连接器 | `MooncakeStoreConnector`、`kv_both`、`save_decode_cache=true`、`enable_cross_layers_blocks=true`、forced processor、相同 cache prefix | 查实际 `--kv-transfer-config`，确认跨层 KV 注册布局 |
| 裸 NoF | `MC_MEM_REPLICA_NUM=0`、`MC_NOF_REPLICA_NUM=1`，node4 为唯一 Target 及 Master，11 盘，禁用 VSegment、ReadCache 和文件 offload | 与 node3 / 7 盘样例混用即停 |
| node4 | 新 runtime、正确 NQN、`SPDK_URMA_IMPORT_CACHE=0`、本轮端口及 etcd 数据目录 | 检查版本和旧轮残留，不能复用旧 transport 做新池对照 |

若模板不包含上述 Hook 或新版本严格校验，先请现场 Agent 对照实际变更合并，再重新渲染。**只执行到这里也不会接管磁盘。**

```bash
export VLLM_API_KEY=local-token
if [[ "$NODE" == node1 ]]; then
  read -rs -p '本轮 Grafana 管理密码，至少 12 位 ' GF_SECURITY_ADMIN_PASSWORD
  printf '\n'
  export GF_SECURITY_ADMIN_PASSWORD
fi
python3 ali_bench.py precheck "${args[@]}"
```

测试 token 沿用 [I-7](../ISSUES.md) 的记录，若已更换则两个终端使用现场值。Grafana 按现场是否启用设置。检查各机时间、模型、空闲显存、端口、镜像标签、ACTIVE EID、2 MiB hugetlbfs 和空闲大页。按实际 iobuf 配置计算，不能仅用总量 16 GiB 判失败。node4 复核 `outputs/$TAG/precheck/node4.json`，将 **11 个 BDF、序列号、容量、用途、当前驱动及归属** 与专用盘清单逐一核对。已绑 VFIO 不等于空闲，裸盘也可能有业务数据。

## 第 5 步 · 启动、验证、回放

**只有在所有节点预检通过，盘主确认允许覆盖本轮专用盘后才执行。** `start` 可能接管设备，回放会写盘，恢复驱动无法恢复数据。不要对 RAID、LVM、multipath、系统盘或归属不明的盘执行。

1. 两个终端准备好，先在 node4 发起 `start`，紧接着在 node1 发起同一条命令。不要等第一个进程结束，Target 和监控可能互相等待。等两端启动完毕后执行 `health`。

```bash
python3 ali_bench.py start "${args[@]}"
```

```bash
python3 ali_bench.py status "${args[@]}"
python3 ali_bench.py health "${args[@]}"
```

2. node4 核对 etcd、Master、Target、11 个实际 namespace 与逐盘 `nof_register` 成功。node1 确认 Prometheus 抓取、Hook 加载和 wheel 能力。以下命令针对现场容器名，若不同先从 `status` 核实。`docker exec` 新进程不继承入口脚本运行后才 export 的变量，必要时在相同 UMDK 环境执行并对照引擎进程 maps。

```bash
docker exec alikv-vllm python3 -c 'import mooncake.store as s; print(s.__file__); assert getattr(s,"_nof_strict_pool_supported",False)'
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' alikv-vllm |
  grep -E '^(MC_NOF_GPU_REG_MODE|MC_NOF_GPU_STAGING_FALLBACK|MC_NOF_WHOLE_POOL_REGISTER|MC_NOF_WHOLE_POOL_STRICT|MC_UB_GPU_MODE|MC_UB_TRANSPORT_CPU_STAGING|LD_PRELOAD|PYTORCH_CUDA_ALLOC_CONF)='
```

3. **只在 node1 执行**。先写一轮，再用同一选择读一轮。两次之间检查 `summary.json`、日志和实际 NoF 写入，失败就停止本次流程。固定 Qwen3-8B、上下文 30000、最小任务 8000、seed 20261011、forced，核对两份 selection 中任务 ID 和顺序。不要把本地 GPU 前缀命中当作远端命中。

```bash
python3 ali_bench.py run "${args[@]}" --suite replay --batch smoke-write --count 2 --concurrency 1
cat "outputs/$TAG/benchmark/smoke-write/c1/summary.json"
```

```bash
python3 ali_bench.py run "${args[@]}" --suite replay --batch smoke-read --count 2 --concurrency 1
cat "outputs/$TAG/benchmark/smoke-read/c1/summary.json"
docker logs alikv-vllm 2>&1 |
  grep -E 'reg_mode=|NoF whole-pool|NoF KV|buffer_domain:|cuda_(read|write):|spdk_urma_regs:|gpu_direct_io:|cuMemGetHandleForAddressRange|register_failed|TRANSFER_FAIL' |
  tail -100
```

4. **放行标准**。同时检查本轮挂载的 Mooncake 和 Engine 日志。首个方向批次及此后每 64 批的快照为进程累计值。按同一 PID、同一窗口算增量，若没覆盖读回窗口就增加相同任务的重复批次或补采计数。缺字段记未知，不填零。

| 检查 | 通过条件 |
|---|---|
| 业务与缓存 | 任务和请求成功、`errors` 为空、`load_get_failed_keys` 和 `save_put_failed_keys` 无新增。`master_nof_allocated_bytes` 有实际分配并有 put 完成，读轮 `cuda_read.success_bytes` 增量大于 0，写轮 `cuda_write.success_bytes` 增量大于 0 |
| 纯 peer | `reg_mode=peer`，`peer_memory` 有成功注册，未观察到 DMA-BUF export 尝试、`rc=801` 或 CPU 中转。`dmabuf_exports` 只数成功，需结合日志。`dmabuf`、`failures`、`gpu_staging_fallbacks`、`staged_bytes`、`cuda_io_failed` 增量为 0，KV 数据无 `host_io`，控制面 HOST 注册允许存在 |
| 严格 B 组 | `strict=1 spdk_whole_pool_available=1`，每个使用中的 endpoint 最迟首次 I/O 时有 `registered`，预热后 `peer_memory` 稳定。注册失败、池外地址、`-5`、`-600` 都需停查 |
| 可比性 | 同窗口无外部请求、无显存争抢。Prometheus `up` 抖动要核对心跳超时、抓取延迟、容器重启和业务失败，保留异常窗口 |

若二次读取全部命中本地，记录该轮无效。可用固定的大一档任务集形成超过本地 KV 容量的工作集，两组同时调整并重新对齐真实回读字节。避免在旧 Target 上反复重建客户端强造冷缓存。

5. 通过后才做正式回放。正式组间统一冷/热起点，建议使用独立新 tag、全新本轮元数据和同样预热程序，避免把冒烟预热过的任务与完全冷启动横比。

```bash
python3 ali_bench.py run "${args[@]}" --suite replay --batch replay --count 32 --concurrency 8
cat "outputs/$TAG/benchmark/replay/c8/summary.json"
```

## 第 6 步 · 留证、结束、切换下一组

每台先采集，保留原始配置、镜像 ID、wheel SHA、SPDK/UMDK 版本、任务选择、请求 JSONL、summary、监控时间窗和日志。等待回放和在途 I/O 结束，再按 node1 → node4 顺序分别停止本轮，Master 最后退出。即使压测返回非零，也要重新进入原目录并恢复相同变量留证。

```bash
python3 ali_bench.py collect "${args[@]}"
python3 ali_bench.py status "${args[@]}"
```

```bash
python3 ali_bench.py stop "${args[@]}"
```

确认实例退出、盘绑定及归属恢复。失败保留记录。下一组复制 `peer-b.json` 为 `peer-a.json`，仅把 `nof.initiator_env` 中 `MC_NOF_WHOLE_POOL_REGISTER`、`MC_NOF_WHOLE_POOL_STRICT` 一起改成字符串 `"0"`，换 tag 后重走第 4–6 步。**两组共用一个 wheel 和镜像，不重编。** A 组允许逐 I/O 注册与 qpair 缓存，B 组要求复用显式登记的整池。两组都走 peer，均禁止 CPU 回退。

记录每组的实际回读 GiB、读窗口秒数、有效 MiB/s、每批 load_get 的 p50/p95、TTFT p50/p95、错误 key、注册次数增量和 Target import 次数。有效 MiB/s = 窗口成功回读字节增量 ÷ 1048576 ÷ 墙钟秒数。另记首次注册耗时，不能把并发请求延迟求和当墙钟时间。若 B 组注册稳定但仍慢，继续按批次查排队、Target import、提交与完成耗时。


## 第 7 步 · 如何开启 SPDK RDMA

### 7.1 先确认有路可走

两端用附录 A 查设备。`urma_admin` 显示 ACTIVE 只能证明 UB 侧有设备。要有可用的 verbs HCA、端口和驱动、RDMA CM、对应网口及可互达的数据 IP。核对 GID/类型、链路层、MTU、NUMA、容器内 `/dev/infiniband`、provider、memlock 与路由。当前注册串写死 `adrfam:IPv4`，优先用已验证的 IPv4 数据地址，不要直接把管理 IP 当成 RoCE 地址。只有 UB 设备时先解决硬件/驱动/布网，编译无法补出 RDMA 网络。

### 7.2 需要时一次编入两种 transport

`44fca8a72:configure` 支持独立组合，`--with-rdma` 默认 provider 为 `verbs`，需要 libibverbs、librdmacm 开发文件。**先拿到两端原始 configure 命令再应用以下增量**。保留原有 DPDK 版本、架构、PIC、编译器、包依赖和匹配的 URMA 参数，移除冲突的 `--without-rdma`、旧前缀及重复选项。若现场需要 `mlx5_dv`，先核实驱动与构建依赖。发起端和 Target 可能由两条流水线生成。

以下是**隔离构建模板**。在 node1 的第 0 步环境执行，需先把核对过的其余参数逐项填入 `base` 数组。不会安装到 `/usr/local`。已有双栈可跳过。

```bash
DUAL="$RUN/spdk-dual"
git -C "$S" worktree add --detach "$DUAL" 44fca8a72
cd "$DUAL"
git submodule update --init --recursive
pkg-config --modversion libibverbs librdmacm
base=()  # 将原命令未在下方列出的参数填入，确认自研修改均已带入
./configure "${base[@]}" --prefix="$RUN/spdk-install" --disable-unit-tests \
  --with-rdma=verbs --with-urma="$U" --with-urma-peermem --with-urma-dmabuf \
  2>&1 | tee "$RUN/spdk-configure.log"
make -j8 2>&1 | tee "$RUN/spdk-build.log"
grep -E '^CONFIG_(RDMA|RDMA_PROV|URMA|URMA_PEERMEM|URMA_DMABUF)[?]?=' mk/config.mk
ar t build/lib/libspdk_nvme.a | grep -E 'nvme_(rdma|urma)(\.c)?\.o$'
ar t build/lib/libspdk_nvmf.a | grep -E '^(rdma|urma)(\.c)?\.o$'
sha256sum build/lib/libspdk_nvme.a build/bin/nvmf_tgt
```

两份归档各应出现两类对象。将 `SI/SL` 指向这次构建配套的 SPDK 头文件与静态库目录，如 `$DUAL/include` 和 `$DUAL/build/lib`，`DI/DL` 指向匹配的 DPDK 头库。确认生成的 `spdk/config.h` 可见。第 2 步换空的 `B/W` 重配、重链、打包，检查链接行和镜像导入。`mooncake-store/src/CMakeLists.txt` 按实际存在的库引入 `rdma` 或 `rdma_cm/rdma_provider/rdma_utils`。查看是否误连旧版 `/usr/local`。同步把匹配的 `nvmf_tgt`、RPC 工具、脚本、依赖及 RDMA provider 打入 runtime 基础镜像，再走第 3 步。仅在宿主 make 无法更新旧 wheel 和容器。

### 7.3 还要改哪些代码才能切换

以下为审阅发现及改造目标，当前还没有实现这些开关。

| 位置 | 当前行为 | 改造要求 |
|---|---|---|
| [alikv/nof.py](../../alikv/nof.py) | `validate` 强制 raw/bond，`check_urma` 查 EID，组装环境时强制 peer，挂载核验只接收 `trtype=URMA` | 增加传输和缓冲区两个独立配置项。按传输选择设备检查、数据 IP、端点身份、挂载验证；保留不支持组合的启动拒绝 |
| [Target 入口](../../Services-Deployment-ali/nof/target.sh) 及 SPDK `target_nvme_takeover.sh` | `-p` 只选 URMA 的 capsule。底层 `nvmf_create_transport` 和 listener 固定 URMA，上层校验 URMA 专属 iobuf 并把 `URMA` 传给 `nof_register` | 增加独立 RDMA transport、监听、NS/容量检查及注册注销分支。复用盘归属和恢复保护。同步维护 [镜像检查](../../images/check-runtime.sh) 与 [脚本补丁](../../Services-Deployment-ali/nof/patch_takeover.sh) |
| Mooncake `ssd_register_client.cpp` | 接受 `RDMA/TCP/URMA`，只有 trtype 参数为空才读 `MC_NOF_TRTYPE` | 显式传 `RDMA`。单设环境变量无法覆盖当前脚本的 `URMA`。注册、注销、Master 视图、initiator 使用同一 NQN、NSID、地址、端口和 trtype |
| Mooncake `real_client.cpp`、`spdk/spdk_wrapper.cpp`、`spdk/nof_memory_domain.cpp` | `NofEndpointIsUrma`、整池注册和 CUDA provider 都绑定 URMA。SPDK `nvme_rdma.c` 使用 `spdk_memory_domain_translate_data` | RDMA GDR 需实现 GPU 内存注册、对目标 RDMA 域提供有效地址及 lkey/rkey、分片边界、完成和注销保护，验证具体 NIC 与 4090D 的 peer-memory 能力。不能仅删除 URMA 检查 |
| [入口脚本](../../Services-Deployment-ali/nof/entry.sh)、启动环境和 UI | 无条件准备 URMA，严格组检查 wheel 标记 | 按数据路径区分前置条件；TE 仍用 UB 时保留它所需设备。禁止缺能力时静默换通路 |

**RDMA 命令应长什么样**　下面是新逻辑应产生的参数示意，供实现和审查。仅适用于独立测试 Target、已创建的子系统和已核准的 NS。不要对在线 URMA Target 手工执行，也不能与现有自动注册重复执行。

```text
rpc.py -s <独立socket> nvmf_create_transport -t RDMA
rpc.py -s <独立socket> nvmf_subsystem_add_listener <NQN> -t RDMA -f IPv4 -a <Target数据IP> -s <端口>
nof_register <NQN> <NSID> <Target数据IP> <端口> RDMA <Master地址:RPC端口> <实际容量字节>
```

在已经隔离且仅暴露一个测试 NS 的 RDMA 子系统上，可先用该版 `build/bin/spdk_nvme_perf` 做主机缓冲区连通性验证。下面是发起端参数示例，地址和 NQN 按实际 listener 填写，先核对本机 `--help`。只看 attach、完成数和错误，内容一致性要另做数据校验。

```text
build/bin/spdk_nvme_perf -q 1 -o 4096 -w read -t 10 -r 'trtype:RDMA adrfam:IPv4 traddr:<Target数据IP> trsvcid:<端口> subnqn:<独立NQN>'
```

验收顺序为 **两端 verbs 可见 → 隔离 RDMA 监听 → 独立主机缓冲区读写及内容校验 → Master 出现 `trtype:RDMA` → 客户端实际 attach RDMA → vLLM 回放**。可先以临时内存 bdev 验证网络，不计入 SSD 成绩。`nvmf_get_transports` 只列已创建的传输，当前仅显示 URMA 不能证明二进制缺 RDMA。若 NIC 无法注册 GPU，就把 RDMA GDR 标为不支持，禁止回退。

## 第 8 步 · 如何补 POSIX 对照

<a id="perf"></a>

### 8.1 不改 Mooncake 就能做的 UB 单盘基线

核对了 `44fca8a72:examples/nvme/urma_perf/urma_perf.c`。该工具要求 `trtype:URMA` 和 `subnqn`，不能换成 RDMA。它绕过 Mooncake、Master、VSegment 和 vLLM，结果只反映单 NS 数据通路。

| 程序参数 | 实际路径 | 如何确认 |
|---|---|---|
| `-M peermem` | GPU 直接注册，provider 无 DMA-BUF 导出回调 | 需要 `--with-urma-peermem` 和现场匹配的 Hook / CUDA / UMDK。工具拼写 `peermem`，Mooncake 环境值为 `peer` |
| `-M posix` | HBM 影子缓冲 + `spdk_dma_zmalloc` 主机缓冲，提交写前 D2H、读完成后 H2D | 检查 `staged_copy` 的方向和次数。工具单列拷贝时间，NVMe 延迟未包含此项 |
| `-M cpu` | 纯主机内存，不经过 GPU | 只能作为附加基线，不与 `posix` 混用 |

**即使 `-w read` 也会先写入校验数据。** 源码在计时前调用 `verify_gpu_to_ssd_path`，`-l` 默认从 LBA 0 开始。必须使用独立、允许完全覆盖且不属于运行中 Mooncake 池的测试 NS。以下为参数模板，不属于附录 A 的只读采集。两轮使用同一设备、同一传输参数和独立的 Target 生命周期，`SPDK_URMA_DEV_NAME` 用实际发起端设备。

```text
build/examples/urma_perf -r 'trtype:URMA adrfam:IPv4 traddr:<数据IP> trsvcid:<端口> subnqn:<独立NQN>' -n <测试NSID> -l <起始LBA> -g 0 -w read -o 1048576 -T 1 -b 1 -t 10 -M peermem
build/examples/urma_perf -r 'trtype:URMA adrfam:IPv4 traddr:<数据IP> trsvcid:<端口> subnqn:<独立NQN>' -n <测试NSID> -l <起始LBA> -g 0 -w read -o 1048576 -T 1 -b 1 -t 10 -M posix
```

先用 `build/examples/urma_perf -h` 确认现场二进制的 `posix` 描述包含 staged。老版本语义可能不同。两组均先 `unset URMA_PERF_REGION_REG`，源码只判断变量是否存在，填 `0` 也会尝试整池。后续若用 `1`，注册失败会降级为逐 I/O 注册，出现 `falling back` 立即判该轮无效。工具在预检后重置注册计数，需要一起看启动日志。`peer_memory_fallback` 是工具打印的 peer 注册计数，不能仅凭字段名断定经历 DMA-BUF 失败。

### 8.2 vLLM 回放缺少的部分

[连接器快照](../reference/connector_src/worker.py) 的关键调用是 `register_buffer`、`batch_put_from_multi_buffers` 和 `batch_get_into_multi_buffers`。`MC_NOF_GPU_STAGING_FALLBACK=1` 只在特定单对象读解析 GPU 域失败时允许中转。`MC_UB_TRANSPORT_CPU_STAGING` 只控制 TE。关闭整池或编译关闭 GPU Direct 也不能保证批量请求安全使用 CPU 指针。

**建议优先在连接器的批量 API 边界做显式中转**，或在 Mooncake 的两条批量路径同时实现。二选一，避免重复拷贝。

1. 为 POSIX 模式独立分配有界、对齐、可注册的主机池。若用 `posix_memalign`，还须核实 SPDK DMA 注册、页固定、NUMA 和传输要求。RDMA 端还需有效 MR。初始化失败就拒绝该组。
2. 写入时等 GPU 生产完毕，执行 D2H，完成后提交 host 地址。读取时先完成 NoF → host，再 H2D 并同步到消费者。保持每个 key、slice、偏移、有效长度、错误码和已有副本语义，直到异步完成才能回收缓冲区。
3. POSIX 组关闭 NoF CUDA 整池并绕开对原始 GPU KV 地址的 NoF 直通注册。禁止遇错自动切回 GDR。裸 NoF 与 VSegment 分片都要对齐测试已知内容、部分失败、超时和并发复用。
4. 记录主机 NoF 有效读写字节、D2H/H2D 字节和拷贝耗时，核对 GPU 直通 KV 字节增量为 0。仅有 `host_io` 次数、CPU 利用率上升或请求成功都不足以证明路径。

**最终切换目标**是同一套已验收的双传输制品，配置分别选择拓扑、传输、缓冲区类型。换实验时重新渲染、使用新 tag 和对应的容器/Target 生命周期。切换传输时重新监听并注册，切换 KV 路径时重建 vLLM 进程。仅改变可用配置不需要每次重编，增加编译能力或更换静态库才需要重链相关制品。

## 第 9 步 · 四节点放行与对比口径

1. [12-29 盘点](../04_2026-12-29_Environment_Probe.md) 记录 node1 的盘在 RAID/LVM，node2 有 multipath，node3、node4 也要重查驱动归属和大页。**按该快照无法做四台各 11 盘。** 不拆 RAID、不清 multipath、不把三台结果标成四台。先补齐专用资源。
2. 四节点使用 `scenarios.nof-vsegment-4node`，node1 为 vLLM 和回放端，默认 node3 为 Master，四台均为 Target。沿用 `forced=true`、`vsegment=true`、`disks_per_target=11`、`member_count=4`、`stripe_bytes=1048576`。UB 使用 `urma_dev=bond` 和实测的 `bonding_dev_0`。**每卷 4 成员不保证分布在 4 台主机。** 预期总计 44 个实际 NS，核对每台的容量与端点。
3. 建议第一轮 `read_cache_mib=0`，本地四节点模板默认 512 MiB，若保留就作为单独变量记录。各机换用同一份四节点配置，`SCENE=nof-vsegment-4node`，`NODE` 各自填 node1 至 node4，去掉第 4 步仅允许两节点的输入检查并重建 `args`。用新 tag、独立 etcd 数据目录和新 NQN。全部预检通过后四个终端相近时间启动，留出挂载静默期，见 [17 号操作手册](../17_2026-12-31_NoF_runbook.md)。
4. 查 CVM `/segment_view`、`/vsegment/layouts`、`mooncake_vsegment_formed_capacity_bytes`、`mooncake_vsegment_allocated_bytes` 和 `vsegment-before.json`、`vsegment-after.json` 的 `volumes_by_distinct_host_count`。检查所测卷是否四主机、成员是否都按预期传输、node1 本地成员是否走了不同路径。停止顺序为 node1 → 其他非 Master → Master，默认 node3 最后。
5. **先在同一拓扑内比较。** 从两节点到四节点同时改变总盘数、raw/bond、分片与本地成员比例，不能将差值全部归给 VSegment。固定模型、任务、实际命中量、缓存状态、qpair、worker、chunk、日志采样和其他流量。建议每格至少三次，报告中位数和波动范围，未完成或零回读的轮次单列。

<a id="agent"></a>

## 附录 A · 直接交给 node1 / node4 Agent 的只读清单

> 请只在各自本机执行。不要跨机连接、改配置、构建、启动或停止服务、加载模块、改网卡、绑盘或运行 takeover。允许查看已有容器及查询只读 RPC。缺工具、容器已退出或权限不足请注明。回传摘要和必要行，隐藏凭据、私钥、外部地址和业务请求内容。请勿发完整 docker inspect、环境、命令历史或完整配置。

### A1 · 两台各回一份

```bash
hostname
date -Is
uname -m
docker ps -a --format '{{.Names}} {{.Image}} {{.Status}}' | grep -Ei 'alikv|mooncake|vllm|prometheus|grafana'
ip -br addr
rdma link show
ibv_devices
ibv_devinfo | grep -E 'hca_id:|port:|state:|link_layer:|active_mtu:'
ibdev2netdev
show_gids
ls -l /dev/infiniband
ulimit -l
urma_admin show --brief
findmnt -t hugetlbfs
grep -E '^HugePages_|^Hugepagesize' /proc/meminfo
lsblk -o NAME,TYPE,SIZE,RO,FSTYPE,MOUNTPOINTS
cat /proc/mdstat
ls -l /sys/bus/pci/drivers/vfio-pci/ | grep '0000:'
```

另填 **HCA / port / netdev / GID 类型及 index / 对端数据 IP / MTU / NUMA / RoCE 或 IB**，两端分别核对 `ip route get <对端数据IP>`。若没有 verbs 网卡请直说。四节点时 node2、node3 也做 A1，并补每台允许覆盖的 BDF 清单、盘数和归属。

### A2 · node1 构建和 vLLM

```bash
cd /home/yin/AliKV
git rev-parse HEAD
git status --short
grep -nE 'gdr_hook|enable-cumem-allocator|enable_cross_layers_blocks|MC_NOF_GPU_REG_MODE|WHOLE_POOL|SPDK_URMA_IMPORT_CACHE' \
  alikv/nof.py alikv/services.py Services-Deployment-ali/nof/entry.sh
for d in /home/yin/nof/mooncake-vesegment /home/yin/nof/spdk-cpu /home/yin/nof/spdk; do
  git -C "$d" rev-parse HEAD
  git -C "$d" status --short
  if test -f "$d/mk/config.mk"; then
    grep -E '^CONFIG_(URMA.*|RDMA.*|DPDK_DIR|PREFIX)[?]?=' "$d/mk/config.mk"
  fi
done
sha256sum /usr/local/lib/libspdk_nvme.a /home/yin/nof/spdk-cpu/build/lib/libspdk_nvme.a
ar t /usr/local/lib/libspdk_nvme.a | grep -E 'nvme_(rdma|urma)(\.c)?\.o$'
nvidia-smi --query-gpu=name,driver_version,memory.free --format=csv
nvidia-smi topo -m
lsmod | grep -Ei 'nvidia.*peer|nv_peer|ib_core|rdma_cm|udma'
```

请附上**实际构建 `libspdk_nvme.a` 的完整 configure 及 make 参数**、DPDK 来源、是否有未提交补丁，以及最后一次成功的 CMake 命令或 `CMakeCache.txt` 中 `USE_NOF* / USE_CUDA / USE_UB / USE_ETCD / STORE_USE_ETCD / SPDK_* / DPDK_* / URMA_* / HAVE_SPDK_URMA_WHOLE_POOL`。另附当前 `runtime_base/runtime_image/vllm_base/vllm_image` 与镜像 ID、实际运行的 wheel SHA、Hook/UMDK 挂载和当前六项 peer 值。若有旧 POSIX 测试，附程序名、命令及 GPU ↔ CPU 拷贝处。若用 `urma_perf`，请仅提供对应源码版本和 `-h` 中 `-M` 的说明，切勿试跑。缺失项标未知。

### A3 · node4 Target 实际制品

```bash
read -r -p '已有 Target 容器名 ' T
docker inspect -f '{{.Name}} {{.Image}} {{.State.Status}}' "$T"
if test "$(docker inspect -f '{{.State.Running}}' "$T")" = true; then
  docker exec "$T" sh -c '
    s=/home/mooncake/spdk
    sha256sum "$s/bin/nvmf_tgt" "$s/target_nvme_takeover.sh"
    grep -nE "nvmf_create_transport|nvmf_subsystem_add_listener|trtype|CAPSULE_TRANSPORT" "$s/target_nvme_takeover.sh" | head -25
    ls -l /dev/infiniband
    ulimit -l
    "$s/scripts/rpc.py" -s "${NOF_TARGET_RPC_SOCKET:-/var/tmp/spdk.sock}" nvmf_get_transports
    "$s/scripts/rpc.py" -s "${NOF_TARGET_RPC_SOCKET:-/var/tmp/spdk.sock}" nvmf_get_subsystems
  '
fi
```

只回传本轮 NQN、listener、trtype、实际 NS 数和容量。若 RPC 路径与入口不同，按当前容器实际路径只读查询。请提供 **这份 `nvmf_tgt` 的源码 SHA、构建命令或 CI 记录、`CONFIG_RDMA/URMA`、`libspdk_nvmf.a` 对象清单、是否支持 `SPDK_URMA_IMPORT_CACHE`**。只有镜像无源码时回传镜像 ID 和二进制摘要，不推断编译能力。

**最小回传包**为两端 SPDK 构建证据、A1 的网络和盘信息、node1 的有效 CMake 与镜像/Hook 配置。拿到这些即可判定是否需要重编、是否具备 RDMA 联调条件，以及四节点还差哪些资源。
