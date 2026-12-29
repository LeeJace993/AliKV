#!/usr/bin/env bash
set -euo pipefail
SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# v2: bind the complete Store launcher before SPDK/SDK libraries initialize.
CPU_GROUP="store-rank-0"
if [[ "${NOF_CPU_BOUND_GROUP:-}" != "$CPU_GROUP" ]]; then
    exec python3 "$SCRIPTS_DIR/nof_cpu_isolation.py" exec --group "$CPU_GROUP" \
        --state /tmp/nof_cpu_affinity.json -- bash "$0" "$@"
fi

BIN=/home/Mooncake/outputs/bin
SPDK=/home/mooncake/spdk
NQN="${NOF_TARGET_NQN:-nqn.2026-01.io.spdk:urma-gpu-test}"
TARGET_PORT="${NOF_TARGET_PORT:-4420}"
TARGET_PIDFILE="${NOF_TARGET_PIDFILE:-/var/tmp/nvmf_tgt.pid}"
RPC_SOCKET="${NOF_TARGET_RPC_SOCKET:-/var/tmp/spdk.sock}"

: "${POD_IP:?set the Store Pod IP}"
: "${MASTER_ENDPOINT:?set the master RPC endpoint}"
LOCAL_TARGET_IP="$POD_IP"
# Reactor count is a Service variable (default 6); nof_cpu_isolation.py reads it.
case "${NOF_REACTOR_COUNT:-6}" in
    ''|*[!0-9]*) echo 'NOF_REACTOR_COUNT must be a positive integer (check envsubst rendering)' >&2; exit 1 ;;
esac
export NOF_REACTOR_COUNT="${NOF_REACTOR_COUNT:-6}"
# Resolve inside the Pod: static CPU Manager may assign a restricted cpuset.
_cpu_requested="${TARGET_CPU_MASK:-auto}"
TARGET_CPU_MASK="$(python3 "$SCRIPTS_DIR/nof_cpu_isolation.py" reactors \
    --group "$CPU_GROUP" --requested "$_cpu_requested")"
# Reserve the lane CPUs that are not reactors for SPDK journal/aux threads, so
# they never timeslice against a busy-poll reactor (see diag_async.h pin helper).
SPDK_DIAG_AUX_CPUS="$(python3 "$SCRIPTS_DIR/nof_cpu_isolation.py" aux \
    --group "$CPU_GROUP" --requested "$_cpu_requested")"
export SPDK_DIAG_AUX_CPUS
echo "[INFO] v2 CPU group=$CPU_GROUP; reactors=${NOF_REACTOR_COUNT}; Target CPU mask=${TARGET_CPU_MASK} aux=${SPDK_DIAG_AUX_CPUS} (exclusive Store lane)"
[[ "$TARGET_PORT" =~ ^[0-9]+$ ]] && (( TARGET_PORT >= 1 && TARGET_PORT <= 65535 )) || {
    echo 'invalid NOF_TARGET_PORT' >&2; exit 1;
}
if [[ "$NQN" != nqn.2026-01.io.spdk:urma-gpu-test || "$TARGET_PORT" != 4420 ||
      "$TARGET_PIDFILE" != /var/tmp/nvmf_tgt.pid ||
      "$RPC_SOCKET" != /var/tmp/spdk.sock ]]; then
    grep -q 'NOF_TARGET_NQN' "$SPDK/target_nvme_takeover.sh" || {
        echo 'custom NoF target identity requires a rebuilt SPDK image' >&2
        exit 1
    }
fi

# 启用 readcache / W2 前先确认镜像里的 target_nvme_takeover.sh 真的支持这些参数。
# 旧镜像会静默忽略新变量，把缓存实验跑成纯 SSD 基线而不报错。
require_nvme_submission_support() {
    case "${NOF_NVME_DELAY_CMD_SUBMIT:-1}" in
        0|1) ;;
        *) echo 'NOF_NVME_DELAY_CMD_SUBMIT must be 0 or 1 (check envsubst rendering)' >&2; return 1 ;;
    esac
    if [[ "${NOF_NVME_DELAY_CMD_SUBMIT:-1}" == 0 ]] &&
       ! grep -q 'NOF_NVME_DELAY_CMD_SUBMIT' "$SPDK/target_nvme_takeover.sh"; then
        echo 'NVMe immediate submission requires a rebuilt SPDK takeover script' >&2
        return 1
    fi
}
export NOF_NVME_DELAY_CMD_SUBMIT="${NOF_NVME_DELAY_CMD_SUBMIT:-1}"
require_nvme_submission_support || exit 1

require_urma_tail_probe_support() {
    case "${SPDK_URMA_TAIL_PROBE:-0}" in
        0|1) ;;
        *) echo 'SPDK_URMA_TAIL_PROBE must be 0 or 1 (check envsubst rendering)' >&2; return 1 ;;
    esac
    if [[ "${SPDK_URMA_TAIL_PROBE:-0}" == 1 ]] &&
       ! grep -qa URMA_TAIL_PROBE_V1 "$SPDK/bin/nvmf_tgt" "$SPDK"/lib/libspdk*.so* 2>/dev/null; then
        echo 'target lacks URMA_TAIL_PROBE_V1; rebuild SPDK before collecting tail probes' >&2
        return 1
    fi
}
export SPDK_URMA_TAIL_PROBE="${SPDK_URMA_TAIL_PROBE:-0}"
require_urma_tail_probe_support || exit 1

require_readcache_support() {
    local mib="${NOF_READ_CACHE_MIB:-0}"
    local ack="${NOF_WRITE_ACK_POLICY:-backend_complete}"
    local script="${SPDK:-/home/mooncake/spdk}/target_nvme_takeover.sh"

    case "${SPDK_READCACHE_FILL_TRACE:-0}" in
        0|1) ;;
        *) echo "readcache: SPDK_READCACHE_FILL_TRACE 必须为 0 或 1（检查 envsubst 渲染）" >&2; return 1 ;;
    esac
    case "${SPDK_READCACHE_INLINE_WAITERS:-1}" in
        0|1) ;;
        *) echo "readcache: SPDK_READCACHE_INLINE_WAITERS 必须为 0 或 1（检查 envsubst 渲染）" >&2; return 1 ;;
    esac
    (( mib > 0 )) || return 0
    if [[ ! -f "$script" ]]; then
        echo "readcache: 缺少 $script，需要重编 SPDK 镜像" >&2
        return 1
    fi
    grep -q 'bdev_readcache_create' "$script" || {
        echo "readcache: 镜像不支持 bdev_readcache_create，拒绝以 NOF_READ_CACHE_MIB=$mib 启动" >&2
        return 1
    }
    if [[ "${SPDK_READCACHE_FILL_TRACE:-0}" == 1 ]]; then
        local marker
        for marker in READCACHE_FILL URMA_CHILD_TX URMA_CHILD_RX URMA_CHILD_DATA SPDK_DIAG_ASYNC URMA_FAST_POLL_V1; do
            if ! grep -qa "$marker" "$SPDK/bin/nvmf_tgt" "$SPDK"/lib/libspdk*.so* 2>/dev/null; then
                echo "readcache: target 缺少 $marker，需要完整重编 SPDK，不能使用旧镜像跑 fill 诊断" >&2
                return 1
            fi
        done
    fi
    if [[ "$ack" == volatile_early_ack_wait_read ]]; then
        grep -q 'NOF_WRITE_ACK_POLICY' "$script" &&
        grep -q -- '--dirty-capacity-bytes' "$script" || {
            echo "readcache: W2 需要镜像支持 NOF_WRITE_ACK_POLICY/--dirty-capacity-bytes" >&2
            return 1
        }
    fi
    return 0
}
require_readcache_support || exit 1
export NOF_HUGEPAGES_MODE=verify
export NOF_TARGET_HUGE_DIR=/dev/hugepages
python3 -B "$SCRIPTS_DIR/hugepages.py" "$NOF_TARGET_HUGE_DIR" || exit 1

export LD_LIBRARY_PATH="${BIN%/bin}/lib:/usr/lib64:/usr/lib64/urma:${LD_LIBRARY_PATH:-}"
source "$SCRIPTS_DIR/urma.sh"
export_urma_device
export_nof_urma_env
echo "Selected target URMA_DEVICE=$URMA_DEVICE"
export PYTHONPATH="$SPDK/python:${PYTHONPATH:-}"
# Target-side diagnostic verbosity; separate process from the mp-yh client.
export SPDK_URMA_DIAG="${SPDK_URMA_DIAG:-0}"
export SPDK_URMA_DEV_NAME="$URMA_DEVICE"
export SPDK_URMA_CAPSULE_TRANSPORT="${SPDK_URMA_CAPSULE_TRANSPORT:-urma}"
export URMA_LOG_LEVEL=warn
# 性能轮关闭 target 侧周期打点日志（诊断轮可设 >0 重新打开）。
# 0 disables the periodic breakdown dump poller (printf + profile lock on a
# reactor core every 5s). The DaemonSet owns the value; see docs/84.
export SPDK_URMA_TARGET_DUMP_SEC="${SPDK_URMA_TARGET_DUMP_SEC:-0}"
export SPDK_URMA_SEND_JFC_COUNT=6
# Target transport reads this at creation; preserve the Service override.
configure_urma_recv_jfc_count() {
    local count="${SPDK_URMA_RECV_JFC_COUNT:-6}"
    if [[ ! "$count" =~ ^[1-9][0-9]*$ ]] ||
       (( ${#count} > 10 )) || (( count > 4294967295 )); then
        echo 'SPDK_URMA_RECV_JFC_COUNT must be a positive uint32 (check envsubst rendering)' >&2
        return 1
    fi
    export SPDK_URMA_RECV_JFC_COUNT="$count"
    echo "[INFO] target requested JFC counts: send=$SPDK_URMA_SEND_JFC_COUNT recv=$SPDK_URMA_RECV_JFC_COUNT (actual: nvmf_get_transports)"
}
configure_urma_recv_jfc_count || exit 1

[[ -x "$BIN/nof_register" ]] || {
    echo 'NoF register binary is missing' >&2
    exit 1
}
[[ -x "$SPDK/bin/nvmf_tgt" && -x "$SPDK/scripts/rpc.py" ]] || {
    echo 'SPDK target or RPC script is missing from the image' >&2
    exit 1
}
# The image stores nvmf_tgt under spdk/bin; takeover expects build/bin.
mkdir -p /opt/spdk/build
ln -sfn "$SPDK/bin" /opt/spdk/build/bin
ln -sfn "$SPDK/scripts" /opt/spdk/scripts
ln -sfn "$SPDK/python" /opt/spdk/python

# Small slots require the rebuilt SPDK capability negotiation and takeover.
grep -q 'effective_max_io_size' "$SPDK/target_nvme_takeover.sh" || {
    echo 'v4 requires a rebuilt SPDK image with independent iobuf slot sizing' >&2
    exit 1
}
# v4 iobuf profile: derive pool and hugepages from slot/strip; no host writes.
profile_vars="$(python3 "${SCRIPTS_DIR}/nof_iobuf_profile.py" \
    --slot "${NOF_IOBUF_LARGE_BUFSIZE:-1048576}" \
    --shell)" || exit 1
eval "$profile_vars"
args=(-p "${SPDK_URMA_CAPSULE_TRANSPORT:-urma}" -i "$LOCAL_TARGET_IP" -N "$URMA_DEVICE" -w /opt/spdk
      -L /usr/lib64 -y -m "${TARGET_CPU_MASK}" -I "$NOF_IOBUF_SPEC" -O 8388608 -C 32)
# Shared host lock covers selection, ownership recording and binding. Pending
# claims exclude disks even before vfio binding. Keep failed claims for stop.sh.
NVME_CLAIM_ROOT=/var/lib/mooncake/nof-nvme-claims
acquire_nvme_claim_lock() {
    : "${NOF_NVME_OWNER_UID:?namespace UID required for SSD ownership}"
    : "${POD_UID:?Pod UID required for SSD ownership}"
    mkdir -p "$NVME_CLAIM_ROOT"
    exec {nvme_claim_fd}>"$NVME_CLAIM_ROOT/allocation.lock"
    flock -x "$nvme_claim_fd"
}
release_nvme_claim_lock() {
    if [[ -n "${nvme_claim_fd:-}" ]]; then
        flock -u "$nvme_claim_fd"
        exec {nvme_claim_fd}>&-
        unset nvme_claim_fd
    fi
}

case "${BDEV_MODE:-nvme}" in
    null) segment_count=1; args+=(-Z) ;;
    nvme)
        grep -q '^SKIP_VFIO_RESTORE="${NOF_SKIP_VFIO_RESTORE:-0}"' \
            "$SPDK/target_nvme_takeover.sh" || {
            echo 'NVMe requires NOF_SKIP_VFIO_RESTORE support; refusing global restore' >&2
            exit 1
        }
        export NOF_SKIP_VFIO_RESTORE=1
        [[ "${SSD_COUNT:-}" =~ ^[1-9][0-9]*$ ]] || { echo 'SSD_COUNT must be positive' >&2; exit 1; }
        acquire_nvme_claim_lock
        selected_disks="$(python3 "$SCRIPTS_DIR/disks.py" \
            "$SSD_COUNT" --bdfs "$ALI_BDFS" --shared-root "$NVME_CLAIM_ROOT" \
            --owner-uid "$NOF_NVME_OWNER_UID" --store-slot 0)"
        segment_count="$SSD_COUNT"
        args+=(-d "$selected_disks") ;;
    *) echo "invalid BDEV_MODE=$BDEV_MODE" >&2; exit 1 ;;
esac

stop_children() {
    [[ -z "${target_pid:-}" ]] || kill "$target_pid" 2>/dev/null || true
}
trap stop_children EXIT
trap 'exit 143' TERM INT

# Reuse the existing Store log hostPath. Keep each target start separate so
# a failed connection's log survives Pod replacement and later retries.
if [[ -z "${NOF_TARGET_LOGFILE:-}" ]]; then
    target_log_root="/var/log/mooncake/store/${POD_NAME:-target}"
    mkdir -p "$target_log_root"
    target_log_run="$(mktemp -d "$target_log_root/run.XXXXXXXX")"
    export NOF_TARGET_LOGFILE="$target_log_run/nvmf_tgt.log"
fi
mkdir -p "$(dirname "$NOF_TARGET_LOGFILE")"
# Some takeover images still open the fixed /tmp path.
if [[ "$NOF_TARGET_LOGFILE" != /tmp/nvmf_tgt.log ]]; then
    ln -sfn "$NOF_TARGET_LOGFILE" /tmp/nvmf_tgt.log
fi
echo "SPDK target log: $NOF_TARGET_LOGFILE"

READY_MARKER=/tmp/nof-target-registered
rm -f "$READY_MARKER"
# Persist ownership BEFORE the first PCI write, including partial takeovers.
# Local stop verifies the run owner and PCI allowlist again before release.
if [[ "${BDEV_MODE:-nvme}" == nvme ]]; then
    python3 "$SCRIPTS_DIR/nof_nvme_cleanup.py" record --disks "$selected_disks" --shared-root "$NVME_CLAIM_ROOT" --owner-uid "$NOF_NVME_OWNER_UID" --bdfs "$ALI_BDFS"
fi
work_dir="$(mktemp -d /tmp/alikv-nof.XXXXXXXX)"
patched_takeover="$work_dir/target_nvme_takeover_patched.sh"
if ! bash "$SCRIPTS_DIR/patch_takeover.sh" \
        "$SPDK/target_nvme_takeover.sh" "$patched_takeover"; then
    release_nvme_claim_lock
    echo 'NoF takeover patch failed' >&2
    exit 1
fi
export PATH="$work_dir:$PATH"
if ! bash "$patched_takeover" "${args[@]}"; then
    release_nvme_claim_lock
    echo 'NoF takeover failed' >&2
    exit 1
fi
release_nvme_claim_lock
if [[ ! -f "$TARGET_PIDFILE" ]] || ! kill -0 "$(cat "$TARGET_PIDFILE")"; then
    echo 'NoF target PID missing or dead' >&2
    exit 1
fi
target_pid="$(cat "$TARGET_PIDFILE")"
# takeover daemonizes SPDK; explicitly retain its PID for all-thread audits.
python3 "$SCRIPTS_DIR/nof_cpu_isolation.py" track --group "$CPU_GROUP" --pid "$target_pid"
# Pin EVERY non-reactor thread (diag, liburma urma_bond_wrk, rpc, ...) to the
# reserved aux cores. SPDK's diag-only pin helper misses external URMA workers,
# which otherwise inherit the first reactor core and timeslice against it.
if [[ -n "${SPDK_DIAG_AUX_CPUS:-}" ]]; then
    [[ -f "$SCRIPTS_DIR/nof_aux_affinity.py" ]] || {
        echo 'missing /opt/alikv/nof_aux_affinity.py' >&2
        exit 1
    }
    python3 "$SCRIPTS_DIR/nof_aux_affinity.py" --pid "$target_pid" \
        --aux-cpus "$SPDK_DIAG_AUX_CPUS" >/var/tmp/nof_aux_affinity.log 2>&1 &
fi

namespace_capacities="$(python3 - "$SPDK/scripts/rpc.py" "$RPC_SOCKET" "$NQN" "$segment_count" "$NOF_IOBUF_LARGE_BUFSIZE" "$NOF_READ_CACHE_MIB" <<'PY'
import json
import subprocess
import sys

from pathlib import Path

rpc_script, socket, nqn, count, slot_arg, cache_mib = sys.argv[1:]

def rpc(method):
    raw = subprocess.check_output([rpc_script, "-s", socket, method], text=True)
    Path("/var/log/mooncake", method + ".json").write_text(raw)
    return json.loads(raw)

try:
    transports = [t for t in rpc("nvmf_get_transports") if t.get("trtype") == "URMA"]
    if len(transports) != 1:
        raise ValueError("expected exactly one URMA transport")
    slot = int(slot_arg)
    expected = {"max_io_size": 8388608, "effective_max_io_size": slot,
                "iobuf_small_bufsize": 8192, "iobuf_large_bufsize": slot}
    for name, value in expected.items():
        if transports[0].get(name) != value:
            raise ValueError(f"v4 SPDK mismatch: {name}={transports[0].get(name)!r}, expected {value}; rebuild/distribute the new runtime image")
    print(f"Verified v4 URMA iobuf: slot={slot}, configured_max=8388608, effective_max={slot}", file=sys.stderr)
    subsystems = [s for s in rpc("nvmf_get_subsystems") if s.get("nqn") == nqn]
    if len(subsystems) != 1:
        raise ValueError(f"expected one subsystem for {nqn}, found {len(subsystems)}")
    namespaces = subsystems[0]["namespaces"]
    if sorted(ns["nsid"] for ns in namespaces) != list(range(1, int(count) + 1)):
        raise ValueError(f"expected namespace IDs 1..{count}, got {namespaces}")
    bdevs = {b["name"]: b for b in rpc("bdev_get_bdevs")}
    capacities = []
    for ns in sorted(namespaces, key=lambda ns: ns["nsid"]):
        bdev = bdevs[ns["bdev_name"]]
        if ("readcache" in bdev.get("driver_specific", {})) != (int(cache_mib) > 0):
            raise ValueError(f"unexpected readcache state for {bdev['name']}")
        size, blocks = bdev["block_size"], bdev["num_blocks"]
        if type(size) is not int or type(blocks) is not int or size <= 0 or blocks <= 0:
            raise ValueError(f"invalid bdev geometry for {ns['bdev_name']}")
        capacity = size * blocks
        if capacity >= 1 << 64:
            raise ValueError(f"bdev capacity exceeds uint64 for {ns['bdev_name']}")
        capacities.append((ns["nsid"], capacity))
    # Validate every namespace before allowing any registration.
    for nsid, capacity in capacities:
        print(nsid, capacity)
except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as exc:
    sys.exit(f"namespace capacity discovery failed: {exc}")
PY
)"

# The controller confirms each live (Pod IP, NSID) in the CVM segment view.
registered_nsids=()
while read -r nsid capacity; do
    [[ -n "$nsid" ]] || continue
    echo "Registering full namespace: endpoint=$LOCAL_TARGET_IP nsid=$nsid capacity_bytes=$capacity"
    if ! "$BIN/nof_register" "$NQN" "$nsid" "$LOCAL_TARGET_IP" "$TARGET_PORT" URMA \
        "$MASTER_ENDPOINT" "$capacity"; then
        echo "NoF register failed for nsid=$nsid" >&2
        exit 1
    fi
    registered_nsids+=("$nsid")
done <<< "$namespace_capacities"
echo 'Registration returned; waiting for master mount confirmation on node1'

printf '%s\n' "$LOCAL_TARGET_IP ${registered_nsids[*]}" > "$READY_MARKER.tmp"
mv "$READY_MARKER.tmp" "$READY_MARKER"
while kill -0 "$target_pid" 2>/dev/null; do sleep 5; done
rm -f "$READY_MARKER"
echo 'NoF target exited' >&2
exit 1
