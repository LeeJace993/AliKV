# AliKV 两节点 NoF 镜像准备

## 先核对现场

以下判断基于 2026-12-29 用户提供的只读报告。先测 node1 + node3 裸 NoF。两个业务镜像均需准备，更新控制台不会在现场创建它们。

| 节点 | 报告里的可用输入 | 还需确认 |
|---|---|---|
| node1 | `codeagent-vllm:latest`，ID 前缀 `c7e15d3d`，Python 3.11、CUDA 12.9 | 基础镜像内的 connector 和 forced processor。运行中容器可能装过额外依赖 |
| node1 | `mooncake-runtime-nof-vsegment:202612221419.a09e1bd0c` | CI 镜像内的 SPDK、etcd 依赖、NoF wheel 与 Python ABI |
| node1 | Prometheus 和 Grafana 的 v1.1 已在之前预检通过 | 保留 19090、13000 和独立配置，不修改现有监控 |
| node3 | 宿主机具备 NVMe 和 2 MiB 大页 | 缺 runtime。两机的裸 udma 都需要 ACTIVE EID，不能只根据 sysfs 设备名判断 |

JD v8 镜像脚本将 wheel 放在镜像内 `/home/Mooncake/outputs/dist/`，SPDK 放在 `/home/mooncake/spdk/`。宿主机没有这些目录不影响容器内路径。镜像名的后缀与本地 Mooncake 提交 `a09e1bd0c` 对应，不能据此断言实际镜像内容、编译选项或团队版本。现场 11 月的 `be10be29` 产物另属一次构建。请勿把两次构建的二进制混装。

| 通过阶段 | 已有证据 | 仍待验证 |
|---|---|---|
| 找到基础镜像 | node1 能列出对应 ID 与架构 | CI 镜像内的文件、依赖、ABI |
| 构建检查通过 | 两个产物完成构建并带用途和来源标签 | 现场 GPU、URMA、容器动态加载、回放 |
| 预检通过 | 所有参与节点的主机资源、镜像、选盘符合脚本检查条件 | 盘数据归属、注册、实测缓存路径 |
| 真实回放通过 | 保存请求结果与错误计数、注册容量、NoF 分配量和读写统计 | 仅有请求成功记录不能证明 NoF 命中或 GPU Direct |

## 1. 在 node1 核对输入

Windows WebUI 的「检查连接」列出相关镜像。需要首次制作镜像时，在 node1 的 AliKV 仓库根目录执行以下命令。只需要构建机有代码副本，其他节点仍由 WebUI 下发任务。默认只读检查本地 Docker 镜像 ID、架构和宿主机 etcd 路径。

```bash
python3 images/prepare.py
```

检查通过也不能证明镜像内部完整。请确认有构建权限、足够的 Docker 空间，且镜像和提供的二进制来自可信构建。以下构建和分发仅在现场允许写入的准备阶段执行。

## 2. 在 node1 制作两个独立镜像

```bash
python3 images/prepare.py --build
```

- [构建脚本](../images/prepare.py) 使用本地 Docker，构建步骤关闭网络。脚本拒绝覆盖已有输出标签，默认标签由 [cluster.json](../Services-Deployment-ali/cluster.json) 的 `nof` 段指定。原服务和容器不参与构建。
- runtime 使用 CI 基础镜像，复制宿主机 etcd，检查 Master、nof_register、SPDK、动态库和 takeover 脚本适配。构建期间只检查和生成脚本副本，不执行接管。
- vLLM 从 CI 镜像获取 wheel 和相应库，在独立镜像中离线安装。检查 NoF 二进制特征和 Python 源码，构建不需要 GPU。JD 的参考编译配置关闭了 USE_CUDA 和 USE_NOF_GPU_DIRECT。特征检查不能确认 Python 实际导入、GPU 缓冲区支持或真实 NoF I/O，需结合运行日志和指标验证。不把构建成功当作 GPU Direct 结果。
- 如果缺 wheel、存在多个 wheel 或 pip 报 ABI 不兼容，可为 `--build` 追加 `--wheel /实际目录/mooncake_transfer_engine-实际文件名.whl`。要求来源与 runtime 匹配、支持 Linux ARM64 和 Python 3.11，启用 NoF、NoF URMA、UB 和 etcd。不要用旧内存版包替代。若缺 forced processor，可加 `--trace-dir /实际目录/kvcache_trace`，目录需含 `force_tokens.py`。仅复制该包的 Python 文件。
- 如果检查失败，保留首个出错步骤和错误日志，不要启动服务。更换输入可用 `--runtime-base`、`--vllm-base` 和 `--etcd`。若已有输出需保留，请在配置中使用新的输出标签并同步控制台。

## 3. 仅分发 runtime 到 node3

两个默认输出分别为 `alikv-vllm-nof:202612221419.a09e1bd0c` 和 `alikv-nof-runtime:202612221419.a09e1bd0c`。vLLM 留在 node1。现场允许镜像分发后，通过内部镜像库或受控的 Docker 镜像传输流程把 runtime 交给 node3，保留相同标签并比对两端完整 ID。无需传输私钥、代码归档或原容器。

```bash
docker image inspect --format '{{.Id}}' alikv-nof-runtime:202612221419.a09e1bd0c
```

## 4. 在 WebUI 新建两节点轮次

1. 先点「检查连接」。镜像列表中的「用途匹配」只核对构建标签。预检会比对两个镜像记录的 CI 来源 ID 和各 Target 的镜像 ID。自定义无标签镜像需自行确认来源和能力。
2. node1 的现有服务占用 8000 和约 22111 / 24564 MiB 显存。默认 vLLM 要求 90% 显存，请协调独占窗口。默认保持 8000 与回放一致，也可换空闲端口。改端口不解决显存不足。node3 独立使用 17779、17780、17701、17702、17703，无需停用 node1 的旧 Master 或 etcd。
3. 选 7 盘，设备先保留 auto，检查裸设备 EID。若只能看到 bonding 的 ACTIVE EID，应核对裸口链路，保持两节点基线。默认单 Target 的 2 MiB 大页门槛为 4 GiB。8183 页约 15.98 GiB，超过此门槛，仍需核实实际可分配量和 NUMA。无需预先绑定 VFIO。当前自动选盘只接受内核 nvme 驱动下的空闲候选盘。
4. 点击预检，先核对节点日志。报告的 node3 盘数和设备编号有出入，排除系统盘 nvme10n1，以实时 BDF、占用关系和数据归属为准。只有明确可覆盖时才确认启动。启动后等 etcd、Master、Target 注册和 vLLM 健康检查通过，再回放并核对 [NoF 指标](NoF.md)。

四节点方案保持每机 11 块、4 成员，不自动降级。node1 的 RAID/LVM、node2 的 multipath 和 node4 未确认归属的 VFIO 盘都不能直接用于本轮。请先取得足够的独立测试盘与可用节点，并验证 ReadCache 和 bonding 策略。
