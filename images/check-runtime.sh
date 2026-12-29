#!/usr/bin/env bash
# Build-time checks only. Never invoke the takeover or start a service.
set -euo pipefail
for tool in etcd python3 urma_admin flock lsblk ldd; do command -v "$tool"; done
etcd --version
bin=/home/Mooncake/outputs/bin
spdk=/home/mooncake/spdk
for binary in "$bin/mooncake_master" "$bin/nof_register" "$spdk/bin/nvmf_tgt"; do
    [[ -x "$binary" ]] || { echo "Missing $binary" >&2; exit 1; }
    deps=$(ldd "$binary" 2>&1) || [[ "$deps" == *"not a dynamic executable"* || "$deps" == *"statically linked"* ]] || { echo "$deps"; exit 1; }
    [[ "$deps" != *"not found"* ]] || { echo "$deps"; exit 1; }
done
[[ -x "$spdk/scripts/rpc.py" && -d "$spdk/python/spdk" ]] || { echo "Missing SPDK RPC tools"; exit 1; }
for feature in effective_max_io_size NOF_TARGET_NQN NOF_NVME_DELAY_CMD_SUBMIT NOF_SKIP_VFIO_RESTORE; do
    grep -q "$feature" "$spdk/target_nvme_takeover.sh" || { echo "Missing takeover capability $feature"; exit 1; }
done
bash /opt/alikv-check/patch_takeover.sh "$spdk/target_nvme_takeover.sh" /opt/alikv-check/patched.sh
bash -n /opt/alikv-check/patched.sh
