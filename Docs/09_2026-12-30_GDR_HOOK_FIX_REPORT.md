# 4090D GDR 修复突破 - hook 验证报告

> 日期:2026-12-30
> 节点:node1 (141.61.84.245),RTX 4090D 24GB
> 结论:**`libgdr_geforce_hook.so` LD_PRELOAD 成功解决 `nvidia_p2p_get_pages -22`**

## 1. 问题回顾

GDR 注册 GPU 显存时,内核 `nvidia_p2p_get_pages` 返回 `-22 (EINVAL)`:
- 4GB KV cache 区(va=0xffeb4ba00000 len=0x1005c0000)→ -22
- 1MB 2MB 对齐区(va=0xffeb4c0c0000 len=0x100000)→ -22
- `PeerMappingOverride=1` 已生效但无效
- 根因:GeForce 4090D 的原生 `nvidia_p2p_get_pages` 路径对消费卡拒绝

## 2. 修复机制(来自 node1_4090D_GDR开启指南.md)

`libgdr_geforce_hook.so` 通过 LD_PRELOAD 劫持 CUDA 调用:
- `cuMemAlloc` / `cuMemAlloc_v2` → 转 VMM 分配
- `cuMemCreate` → RDMA-capable 标志失败时重试无标志
- `ioctl` → 检测 NVIDIA RM fd,走 `NV50_THIRD_PARTY_P2P` 路由
- **完全绕过 `nvidia_p2p_get_pages`**

## 3. 验证证据(hook 生效前后对比)

### 3.1 hook 加载确认
```
[gdr-geforce] loaded (GPU 0). ioctl inspects only NVIDIA RM fds; cuMemAlloc->VMM
[gdr-geforce] DEVICE #0 hClient=0xc1d0054b hDevice=0x5c000002 fd=8
[gdr-geforce] ready GPU 0 client=0xc1d0054b device=0x5c000002 subdev=0x5c000003 va=0x5c000007
```
hook 在 `/proc/self/maps` 中有 4 个映射区(r-xp/---p 等)。

### 3.2 GPU 显存通过 VMM + REGISTER_VIDMEM 注册(核心证据)
```
[gdr-geforce] cuMemCreate RDMA-capable failed (101), retry without flag
[gdr-geforce] captured hMemory=0x5c00009d class=0x40
[gdr-geforce] SYNC_MEMOPS on VMM va=0x304400000 returned 801 (ignored; GeForce)
[gdr-geforce] allocated NV50_THIRD_PARTY_P2P hTPP=0xcaf00007
[gdr-geforce] REGISTER_VA_SPACE hVASpace=0x5c000007 token=0xfe00 status=0x0
[gdr-geforce] REGISTER_VIDMEM hMemory=0x5c00009d va=0x304400000 size=0x400000 status=0x0
[gdr-geforce] cuMemAlloc -> VMM va=0x304400000 size=0x400000
cuMemAlloc_v2(4MB) rc=0 ptr=0x304400000
```
**`REGISTER_VIDMEM status=0x0` = RDMA 注册成功**,这正是 GDR 所需。

### 3.3 dmesg 无 -22(修复确认)
- hook 前:每次 GPU 显存注册 → dmesg `nvidia_p2p_get_pages failed ... ret=-22`
- hook 后:**dmesg 中 `p2p_get_pages failed` 计数 = 0**(最近 5 分钟内为 0)

## 4. 重要前提(踩坑记录)

**必须先建 CUDA context 再调 cuMemAlloc**,否则 hook 拿不到 hClient/hDevice:
- 裸调 `cuMemAlloc`(无 context)→ `VMM replace failed (201)` → 回退原生 → OOM
- 先 `cuDevicePrimaryCtxRetain` + `cuCtxSetCurrent` → hook 正常 → `REGISTER_VIDMEM status=0x0`

vllm 进程天然会建 context,所以 vllm 内 hook 正常工作。

## 5. 剩余问题(与 GDR 无关)

探针里 `batch_put_tensor rc=[-200]`(INSUFFICIENT SPACE)是**探针进程的 client 侧空间问题**:
- 探针用 `global_segment_size=0`,且独立进程没有挂载 NoF 空间
- 真实 vllm 冒烟走 MooncakeStoreConnector,会正确挂载 NoF 段,不受此影响

## 6. 下一步(等 GPU 窗口)

**显存约束**:同事 vllm 占 22.1GB(0.9 util),只剩 ~1.9GB。0.6B 冒烟需 3.53GiB,当前放不下。

GPU 释放后执行:
```bash
bash /home/yin/nof_scripts/smoke_nof_0.6B.sh vllm
```
该脚本已自动注入 LD_PRELOAD hook(`GDR_HOOK=1` 默认)并用 Qwen3-0.6B(~2GB)。

验证三件事:
1. vllm 启动日志有 `[gdr-geforce] REGISTER_VIDMEM ... status=0x0`
2. 推理后 dmesg 无新 `-22`
3. `/v1/metrics` 的 `mooncake_store_operation_total{operation="save_put",status="success"}`

## 7. 文件位置

| 文件 | 路径 |
|------|------|
| hook 库 | `/home/yin/nof_scripts/gdr-hook/libgdr_geforce_hook.so` (md5 9359e137...) |
| 冒烟脚本 | `/home/yin/nof_scripts/smoke_nof_0.6B.sh`(已注入 hook) |
| 探针脚本 | 本地 `gdr_hook_probe3.py`(验证 hook 核心) |
| 指南 | `D:\0_Projects\5_Mooncake\doc\9.Ali_Test\node1_4090D_GDR开启指南.md` |
