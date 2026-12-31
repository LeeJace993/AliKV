# 4090D 上的 NoF peer-memory 读回复验

使用包含 Mooncake `08af3931` 的严格整池注册 wheel 和配套 SPDK（现场源码基线 `44fca8a72`）。旧 wheel 包括 `b9b6512f` 不支持严格模式。现场为 node1 执行 vLLM，node4 执行 Master 和 11 盘 Target。保留现场配置中的节点、镜像、GDR Hook、VMM、跨层 KV 布局和 GDR UMDK 挂载。不要用本地示例整份替换现场配置。

## 只用 peer-memory

将下面六项合入现场配置的 `nof.initiator_env`。只对 vLLM 生效。启动前检查最终 Docker 参数，避免后续脚本覆盖。进程初始化时读取配置，修改后需用新环境重建 vLLM 容器。仅在宿主机 export 或重启原容器不会更新 Docker 保存的环境。

```json
{
  "MC_UB_GPU_MODE": "gdr-peermem",
  "MC_UB_TRANSPORT_CPU_STAGING": "0",
  "MC_NOF_GPU_REG_MODE": "peer",
  "MC_NOF_GPU_STAGING_FALLBACK": "0",
  "MC_NOF_WHOLE_POOL_REGISTER": "1",
  "MC_NOF_WHOLE_POOL_STRICT": "1"
}
```

- UB 传输引擎和 SPDK NoF 有各自的开关。NoF 填 `peer`，严格模式会拒绝写成 `peermem` 或 `dmabuf`。选择 `peer` 时 Mooncake 的导出回调为空，SPDK 直接注册显存。保留镜像原有的匹配版 liburma，双模式静态库仍可能依赖 DMA-BUF 符号。
- 早期 AliKV 的 staging 试验仍在 NoF 路径注册显存。基线代码的 `MC_NOF_GPU_STAGING_FALLBACK=1` 仅在单对象读取且 GPU 域解析失败时允许中转，对本次批量读写没有强制中转作用。不要用它模拟 POSIX 主机缓冲区。CPU 控制队列和大页注册仍会存在。
- 在 node1 本地只读检查实际发起端配置和启动日志。

```bash
docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' alikv-vllm |
  grep -E '^(MC_UB_GPU_MODE|MC_UB_TRANSPORT_CPU_STAGING|MC_NOF_GPU_REG_MODE|MC_NOF_GPU_STAGING_FALLBACK|MC_NOF_WHOLE_POOL_REGISTER|MC_NOF_WHOLE_POOL_STRICT)='
docker logs alikv-vllm 2>&1 |
  grep -E 'UbTransport GPU mode|CUDA provider registered|NoF whole-pool|NoF KV|cuda_read:|cuda_write:|spdk_urma_regs:|gpu_direct_io:|cuMemGetHandleForAddressRange|register_failed|fallback to host staging'
```

同时检查本轮挂载的 Mooncake 日志与 Engine 日志。要求 `reg_mode=peer`，有实际 NoF 读回字节，且 NoF DMA-BUF 导出尝试、CPU 数据中转、注册失败和读写失败均为零。未输出的计数按未知处理。peer 模式遇到未知的已注册 provider 会拒绝启动对应 GPU 域。

构建后在 vLLM 镜像的配套动态库环境中运行下列检查。它仅核对 wheel 构建能力，实际 peer-memory 注册仍依赖驱动、设备和 SPDK。

```bash
python3 -c 'import mooncake.store as s; assert getattr(s, "_nof_strict_pool_supported", False)'
```

## 区分注册方式和注册次数

两组都使用同一份支持严格模式的 wheel、相同的 2 个任务和并发 1。各组先写入再重复读取，确保相同的远端命中量。若本地前缀缓存命中使实际 NoF 读取为零，该轮无效。隔离其他流量，保持相同的日志采样率、qpair 和 worker 数。

| 组别 | MC_NOF_WHOLE_POOL_REGISTER | MC_NOF_WHOLE_POOL_STRICT | 验证目标 |
|---|---|---|---|
| A | 0 | 0 | 显式对照组，直接 peer，使用原有逐 IO 注册及 qpair 缓存 |
| B | 1 | 1 | 默认实验组，直接 peer，强制复用已注册的 KV 缓冲区 |

严格组检查 `strict=1 spdk_whole_pool_available=1` 及每个使用中的 endpoint 的 `registered`。首次建连和注册耗时与稳态分开统计。启动时尚无端点可以延迟到首次 IO，注册失败会拒绝该次提交。错误会保留到注销并重新登记该池，避免每个 IO 重试。

严格模式每个方向的首个批次及之后每 64 批会记录进程累计快照。关注 `cuda_read` 和 `cuda_write` 的 `success_bytes` 增量，`spdk_urma_regs` 的 `peer_memory` 应大于零且预热后保持稳定，`dmabuf`、`failures`、`gpu_staging_fallbacks`、`staged_bytes` 均应为零。快照可能包含其他在途请求，不能用两个稀疏采样点代替整个回放结果。多个 lane 的 owner 引用可以共享一次物理注册。

用同一时间窗内实际读回的总字节除以墙钟时间，另报每批延迟。按同一批次关联注册、排队、提交和完成，勿把整个进程的错误次数除以单批 key 数。若两组都慢，继续查队列等待、目标端 import 和 IO 完成耗时。仅凭 CUDA 801 无法确认 BAR1 大小是瓶颈。

## 显存与 Target 的生命周期

- 严格模式针对 vLLM 显式登记的 CUDA KV 池。池范围是 `register_buffer` 的地址和长度，不能借用同一 CUDA 分配里的其他张量。新地址必须先登记，注销时先停止上层发新请求，等待 `unregister_buffer` 成功后再释放或重映射。客户端会阻止新的整池借用，并排空已提交的 IO。未经注销直接重新映射地址无法由客户端识别。
- 现场 SPDK 的 Target import 缓存随 transport 存活，Mooncake 的注销不会清除远端缓存。需要热加载、同址重映射或在同一 Target 上多次重建客户端时，先将 `nof.target_env.SPDK_URMA_IMPORT_CACHE` 设为字符串 `0` 后启动 Target。关闭它仍走 peer-memory，但会增加远端 import 次数。若固定池测试保留默认缓存，请限定在同一池生命周期内，排空请求后先结束对应 Target transport 再释放池。两组对照保持相同的 Target 设置。

## RDMA 编译能力

SPDK 的 URMA 与 RDMA transport 可同时编译。检查与现场产物对应的构建树和实际打入 wheel 的静态库，Target 也要独立核对。以下为 node1 已知路径。

```bash
grep -E '^CONFIG_(URMA|URMA_PEERMEM|URMA_DMABUF|RDMA)[?]?=' /home/yin/nof/spdk-cpu/mk/config.mk
ar t /usr/local/lib/libspdk_nvme.a | grep -E 'nvme_(rdma|urma)(\.c)?\.o$'
```

若只有 URMA，需要补编 RDMA 和重链相关产物。双 transport 版本可复用，但切换仍要配套监听地址、端点、网卡和部署脚本。AliKV 当前启动逻辑使用 URMA，Mooncake 这条 NoF GPU Direct 实现也依赖 URMA。编进 RDMA 不代表 RDMA 已支持同一条显存直通路径。
