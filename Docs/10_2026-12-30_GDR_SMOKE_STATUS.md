# 4090D GDR 修复完整交接(2026-12-30)

## 结论

**-22 (nvidia_p2p_get_pages EINVAL) 已彻底解决**。当前唯一剩余瓶颈是 BAR1 256MB(纯容量问题)。**扩到 32G 无需 BIOS**——软件运行时扩容即可(指南 §6),见 11_2026-12-30_BAR1_32G_RUNBOOK.md。

## 修复链(6 步,前 5 步已完成并验证)

| # | 步骤 | 验证证据 |
|---|------|----------|
| 1 | GDR 内核 6.6.0-gdr_e3cf | uname -r ✅ |
| 2 | 模块链 nvidia/nvidia_peermem/udma_nv_p2p_bridge | lsmod + dmesg "GPU P2P ops registered" ✅ |
| 3 | PeerMappingOverride=1 | /proc/driver/nvidia/params ✅ |
| 4 | **libgdr_geforce_hook.so LD_PRELOAD** | `[gdr-geforce] allocated NV50_THIRD_PARTY_P2P hTPP=...` ✅ |
| 5 | **--enable-cumem-allocator + expandable_segments:True** | KV cache 走 cuMemCreate VMM(cumem_allocator.abi3.so 内部调的正是 hook 拦的 API)✅ |
| 6 | **BAR1 32G 运行时扩容(软件,非 BIOS)** | ✅ 已完成(2026-12-30 14:15)。pci_unpreserve.ko(适配 a5:00.0,node1:/home/yin/ali_nof/pci_unpreserve/) → 停 llmsim-nvidia-idle 服务(否则 nvidia 10s 内自动重载导致 EBUSY) → 卸 bridge+nvidia → `echo 15 > resource1_resize` → 重载+HBM 锁。lspci Region 1 = 32G @ a00800000000 |

## 端到端数据(8B 正式冒烟,node1,2026-12-30,BAR1 32G 后)

```
REGISTER_VIDMEM status=0x0: 152 次
KV cache 整段 4.83GB (va=0x1ab0a00000) 注册成功:
  udma_nv_p2p_bridge: nvidia_p2p_get_pages success entries=73800
  [GPU-TRACE] NV pin + SG build OK: gpu_va=0x1ab0a00000 mapped_size=0x120480000
推理: Qwen3-8B 正常回复(/v1/chat/completions 200)
GPU: 22031 MiB / 10501 MHz / P2 | BAR1: 32G
BAR1 扩容后新增 dmesg 错误: 0 条(无 -12/-22/no space for BAR1)
8B 启动参数: gpu_memory_utilization=0.92, max_model_len=28000, KV_BUF_MB=1G
```

## 0.6B 阶段数据(历史,BAR1 仍 256M 时)

```
REGISTER_VIDMEM status=0x0: 62 次
错误演变: -22 (EINVAL) → hook 后: -12 (ENOMEM) + "no space for BAR1 mappings"
→ BAR1 32G 后: 0 错误,全链路通
```

## 关键机制(为什么需要三件套)

1. **hook**(libgdr_geforce_hook.so, LD_PRELOAD):劫持 cuMemAlloc/cuMemCreate → VMM + `NV50_THIRD_PARTY_P2P` ioctl,绕过 `nvidia_p2p_get_pages`(GeForce 4090D 原生路径被驱动拒绝,-22 根因)。
2. **--enable-cumem-allocator**:vLLM 默认 KV cache 分配走传统 cudaMalloc(0xfff... 段),hook 拦不到;启用后走 cumem_allocator.abi3.so(cuMemCreate/cuMemMap/cuMemAddressReserve)——正是 hook 拦的 API,分配出 0x304... VMM 段。
3. **expandable_segments:True**:vLLM 校验强制要求与 cumem allocator 同时开(PYTORCH_CUDA_ALLOC_CONF)。

## 冒烟命令(node1)

```bash
# 已注入三件套 + kv_buffer_size=200MB(BAR1 适配)
bash /home/yin/nof_scripts/smoke_nof_0.6B.sh vllm

# 验证点
# 1. vllm 日志: REGISTER_VIDMEM ... status=0x0
# 2. dmesg: 无新 "p2p_get_pages.*-22"
# 3. 推理 200 正常
# 4. BIOS 扩 BAR1 后: register_buffer 不再报 BAR1 no space
```

## BIOS 操作(需要重启 node1)

BIOS → Advanced/PCI Subsystem → **Resizable BAR: Enabled** + **Above 4G Decoding: Enabled** → 重启。
预期:`nvidia-smi -q | grep -A3 'BAR1'` 显示 Total 32GB(或至少 > KV cache 段大小)。

## 相关文件

| 文件 | 位置 |
|------|------|
| hook 库 | node1:/home/yin/nof_scripts/gdr-hook/libgdr_geforce_hook.so |
| 冒烟脚本(已注入三件套) | node1:/home/yin/nof_scripts/smoke_nof_0.6B.sh |
| 本报告 | node1:/home/yin/{nof_scripts,ali_nof}/GDR_HOOK_FIX_REPORT.md |
| 原始指南 | D:\0_Projects\5_Mooncake\doc\9.Ali_Test\node1_4090D_GDR开启指南.md |
