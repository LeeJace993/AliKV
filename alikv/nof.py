"""Docker adaptation of bare NoF v5 / VSegment v8 (rank)."""
import math
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlencode

from .cluster import ROOT, http, require

SCRIPTS = ROOT / "Services-Deployment-ali/nof"
CLAIMS = "/var/lib/mooncake/nof-nvme-claims"
MOUNT = "/opt/alikv"
BIN = "/home/Mooncake/outputs/bin"

# UB and SPDK use different strings. Unknown values can silently enable
# staging or DMA-BUF. Apply the same policy to older saved NoF profiles.
PEER_ENV = {
    "MC_UB_GPU_MODE": "gdr-peermem",
    "MC_UB_TRANSPORT_CPU_STAGING": "0",
    "MC_NOF_GPU_REG_MODE": "peer",
    "MC_NOF_GPU_STAGING_FALLBACK": "0",
}


def validate(c):
    cfg, mode = c.nof, c.mode
    vseg = c.scenario == "nof-vsegment-4node"
    require(mode["vsegment"] is vseg and mode["urma_dev"] == ("bond" if vseg else "raw"),
            "NoF 场景与 VSegment/URMA 配置不符")
    expected = set(c.nodes) if vseg else {c.master}
    require(c.scenario in ("nof-2node", "nof-vsegment-4node") and mode["forced"]
            and mode["suite"] == "replay", "未知 NoF 场景或回放设置错误")
    require(len(c.stores) == (4 if vseg else 1) and set(c.stores) == expected
            and c.server != c.master and c.driver == c.server, "NoF 拓扑错误")
    require(cfg["bdev"] in ("nvme", "null"), "未知 bdev")
    require(cfg["bdev"] != "null" or not vseg, "Null 仅用于两节点挂载验证")
    require(type(mode["read_cache_mib"]) is int and mode["read_cache_mib"] >= 0 and (vseg or mode["read_cache_mib"] == 0),
            "Bare v5 关闭 ReadCache")
    require(not mode.get("requester_offload"), "NoF 不使用文件 offload")
    for node in set(c.stores + [c.server]):
        device = cfg["devices"][node]
        pattern = r"bonding_dev_[0-9]+" if vseg else r"udma[\w.-]+"
        require(device == "auto" or re.fullmatch(pattern, device), f"{node} 设备类型不匹配")
    for node in c.stores:
        bdfs = pins(c, node)
        require(isinstance(bdfs, list) and len(bdfs) == len(set(bdfs)) and
                all(re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", b) for b in bdfs),
                f"{node} 请填写唯一的 NVMe PCI BDF")
    if vseg:
        require(all(type(mode[k]) is int and mode[k] > 0 for k in
                    ("disks_per_target", "member_count", "stripe_bytes", "extent_bytes", "initial_count", "alignment"))
                and mode["member_count"] <= len(c.stores) * mode["disks_per_target"]
                and (not mode["read_cache_mib"] or mode["read_cache_mib"] >= mode["disks_per_target"])
                and mode["alignment"] % 4096 == 0
                and mode["stripe_bytes"] % mode["alignment"] == 0
                and mode["extent_bytes"] % mode["stripe_bytes"] == 0, "VSegment 几何参数非法")


def pins(c, node):
    return c.nof.get("disks", {}).get(node, [])


def disk_count(c, node):
    if c.nof["bdev"] == "null":
        return 1
    # Legacy bare configurations only contained an explicit list.
    return c.mode.get("disks_per_target", len(pins(c, node)))


def validate_disks(c):
    if c.nof["bdev"] == "null":
        return
    for node in c.stores:
        count = disk_count(c, node)
        require(type(count) is int and count > 0, f"{node} SSD_COUNT 必须为正整数")
        require(not pins(c, node) or len(pins(c, node)) == count,
                f"{node} 指定盘数量应为 {count}，留空则按数量自动选盘")


def owner(c, node):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"alikv/{c.labels['config_id']}/{c.tag}/{node}"))


def nqn(c, node):
    return f"nqn.2026-01.io.spdk:alikv-{c.tag.replace('_', '.')}-{node}"


def etcd(c):
    client, peer = c.url("etcd", ""), c.url("peer", "")
    return ["etcd", "--name=solo", "--data-dir=/data", "--listen-client-urls=" + client,
            "--advertise-client-urls=" + client, "--listen-peer-urls=" + peer,
            "--initial-advertise-peer-urls=" + peer, "--initial-cluster=solo=" + peer,
            "--initial-cluster-state=new", "--auto-compaction-mode=periodic",
            "--auto-compaction-retention=5m", "--max-request-bytes=33554432"]


def master(c):
    vseg = str(c.mode["vsegment"]).lower()
    cmd = [BIN + "/mooncake_master", "--default_kv_lease_ttl=300000",
           "--default_kv_soft_pin_ttl=300000", f"--metrics_port={c.ports['metrics']}",
           f"--rpc_port={c.ports['rpc']}", "--rpc_address=" + c.nodes[c.master],
           "--ha_backend_type=etcd", "--etcd_endpoints=" + c.address("etcd"),
           "--enable_ha=true", "--enable_oplog=true", "--enable_metrics_report_to_backend=true",
           "--enable_offload=false", "--enable_snapshot=false", "--enable_snapshot_restore=false",
           "--cluster_id=alikv_" + c.tag, "--submaster_count=1", f"--cvm_http_port={c.ports['cvm']}",
           "--cvm_segments_vsegment_exclusive=" + vseg, "--vsegment_auto_plan=" + vseg,
           "--io_pattern_cold_eviction=false", "--io_pattern_tier_down_bytes_per_cycle=0",
           "--io_pattern_admission_frequency_threshold=1"]
    if c.mode["vsegment"]:
        cmd.extend(["--vsegment_required_medium=nof", "--vsegment_reserved_ratio=0",
                    f"--vsegment_io_alignment={c.mode['alignment']}",
                    f"--vsegment_member_count={c.mode['member_count']}",
                    f"--vsegment_stripe_size={c.mode['stripe_bytes']}",
                    f"--vsegment_initial_count={c.mode['initial_count']}",
                    f"--vsegment_member_extent_size={c.mode['extent_bytes']}"])
    return cmd


def command(c, node, role, args, selected_bdfs=None):
    cfg, mode, image = c.nof, c.mode, c.images[role]
    folder = c.run / node / role
    if role == "etcd":
        return args + ["-v", f"{folder}/data:/data", "--entrypoint", "etcd", image, *etcd(c)[1:]]
    args.extend(["--privileged", "--ulimit", "memlock=-1:-1", "-v", "/dev:/dev",
                 "--mount", f"type=bind,src={cfg['hugepages']},dst=/dev/hugepages", "-v", f"{SCRIPTS}:{MOUNT}:ro",
                 "-v", f"{folder}/mooncake:/var/log/mooncake"])
    env = dict(MC_RPC_PROTOCOL="tcp", MC_YLT_URMA_ENABLE="0", urma_dev=mode["urma_dev"], URMA_DEVICE=cfg["devices"][node], POD_IP=c.nodes[node],
               MC_LOG_ENABLE="on", MC_LOG_DIR="/var/log/mooncake", MC_TCP_BIND_ADDRESS=c.nodes[node],
               SPDK_URMA_CAPSULE_TRANSPORT="urma", SPDK_URMA_MAX_IO_SIZE="8388608",
               MC_NOF_VSEGMENT=str(int(mode["vsegment"])), PYTHONDONTWRITEBYTECODE="1")
    v8 = c.cfg["v8"]
    if role == "target":
        if cfg["bdev"] == "nvme":
            args.extend(["--mount", f"type=bind,src={CLAIMS},dst={CLAIMS}"])
        env.update(cfg["target_env"])
        env.update(MASTER_ENDPOINT=c.address("rpc"), BDEV_MODE=cfg["bdev"],
                   NOF_TARGET_PORT=str(c.ports["target"]), NOF_TARGET_NQN=nqn(c, node),
                   NOF_TARGET_SUBSYS_SN="ALI" + owner(c, node).replace("-", "")[:16],
                   NOF_NVME_OWNER_UID=owner(c, node), POD_UID=owner(c, node),
                   ALI_BDFS=",".join(selected_bdfs or pins(c, node)), SSD_COUNT=str(disk_count(c, node)),
                   NOF_READ_CACHE_ENABLED=str(int(mode["read_cache_mib"] > 0)),
                   NOF_READ_CACHE_MIB=str(mode["read_cache_mib"]),
                   NOF_TARGET_LOGFILE="/var/log/mooncake/nvmf_tgt.log", NOF_SKIP_VFIO_RESTORE="1")
        process = [MOUNT + "/target.sh"]
    elif role == "master":
        env.update(v8["common"])
        env.update(v8["service"])
        env.update(MC_VSEGMENT_OPLOG_MODE="aligned", MC_HIFREQ_LOG_SAMPLE_RATE="0",
                   MOONCAKE_VSEGMENT_METRICS_REFRESH_INTERVAL_MS="1000")
        if mode["vsegment"]:
            env["MOONCAKE_VSEGMENT_MOUNT_QUIET_MS"] = "30000"
        process = [MOUNT + "/entry.sh", role, *master(c)]
    else:
        from .services import base_workload
        base, vllm = base_workload(c, node, role)
        env.update(base)
        env.update(v8["common"])
        env.update(v8["requester"])
        env.update(cfg["initiator_env"])
        for key, expected in PEER_ENV.items():
            require(env.setdefault(key, expected) == expected,
                    f"NoF 纯 peer-memory 测试要求 {key}={expected}")
        pool = env.setdefault("MC_NOF_WHOLE_POOL_REGISTER", "1")
        strict = env.setdefault("MC_NOF_WHOLE_POOL_STRICT", pool)
        require(pool in ("0", "1") and strict == pool,
                "MC_NOF_WHOLE_POOL_REGISTER 和 MC_NOF_WHOLE_POOL_STRICT 必须同时为 1，"
                "仅逐 IO 对照组同时设为 0")
        env["MC_URMA_LOG_REDIRECT"] = "1"
        env["ALI_LIB_PREFIX"] = env.pop("LD_LIBRARY_PATH")
        if not mode["vsegment"]:
            env.update(MC_MEM_REPLICA_NUM="0", MC_NOF_REPLICA_NUM="1")
        args.extend(["--gpus", "all", "--shm-size=8g", "-e", "VLLM_API_KEY",
                     "-v", c.cfg["cuda"] + ":/usr/local/cuda:ro",
                     "-v", c.cfg["share"] + ":/workspace/share:ro",
                     "-v", f"{c.run}/{node}/config/mooncake.json:/opt/ali-template.json:ro"])
        process = [MOUNT + "/entry.sh", role, *vllm]
    for k, value in env.items():
        args.extend(["-e", f"{k}={value}"])
    return args + ["--entrypoint", "bash", image, *process]


def metric(c, name):
    result = c.prom("query?" + urlencode({"query": name}))["result"]
    labels = dict(c.labels, job="mooncake-master", instance=c.address("metrics"))
    return [(s["metric"], float(s["value"][1])) for s in result if labels.items() <= s["metric"].items()]


def endpoint_fields(endpoint):
    return dict(t.split(":", 1) for t in endpoint.split() if ":" in t)


def layout_coverage(segments, views):
    hosts = {s["segment_id"]: endpoint_fields(s["te_endpoint"])["traddr"]
             for s in segments if s.get("medium") == "nof" and s.get("vsegment_exclusive")}
    counts = {}
    for view in views:
        n = len({hosts[m["segment_id"]] for m in view["members"]})
        counts[n] = counts.get(n, 0) + 1
    return counts


def check_storage(c):
    # Bare mode does not publish exclusive CVM descriptors on dc5d301d.
    expected = {(c.nodes[n], str(i), nqn(c, n)) for n in c.stores
                for i in range(1, 1 + disk_count(c, n))}
    validate_disks(c)
    if c.mode["vsegment"]:
        segments = http(c.url("cvm", "/segment_view"))["segments"]
        endpoints = [s["te_endpoint"] for s in segments if s.get("medium") == "nof"
                     and s.get("masters") and s.get("vsegment_exclusive")]
        metrics = ["mooncake_vsegment_total_capacity_bytes", "mooncake_vsegment_formed_capacity_bytes"]
    else:
        endpoints = [m["segment"] for m, v in metric(c, "nof_segment_total_capacity_bytes") if v > 0]
        metrics = ["master_total_nof_capacity_bytes"]
    actual = set()
    for endpoint in endpoints:
        f = endpoint_fields(endpoint)
        if f.get("trtype") == "URMA" and f.get("trsvcid") == str(c.ports["target"]):
            actual.add((f.get("traddr"), f.get("ns"), f.get("subnqn")))
    require(expected and actual == expected and len(endpoints) == len(expected),
            f"NoF 挂载不匹配 缺少 {expected - actual} 多出 {actual - expected}")
    if c.mode["vsegment"]:
        views = http(c.url("metrics", "/vsegment/layouts"))
        hosts = {s["segment_id"]: endpoint_fields(s["te_endpoint"])["traddr"]
                 for s in segments if s.get("te_endpoint") in endpoints}
        used = set()
        for view in views:
            members = {m["segment_id"] for m in view["members"]}
            require(len(members) == c.mode["member_count"] and members <= hosts.keys()
                    and view["stripe_size"] == c.mode["stripe_bytes"], "VSegment 成员或条带不匹配")
            used.update(hosts[m] for m in members)
        require(used == {c.nodes[n] for n in c.stores}, f"ACTIVE 卷尚未覆盖四节点，当前 {used}")
    for key in metrics:
        values = metric(c, key)
        require(len(values) == 1 and math.isfinite(values[0][1]) and values[0][1] > 0, f"{key} 未就绪")


def disk_command(c, node, release=False, selected_bdfs=None):
    count = disk_count(c, node)
    disks = selected_bdfs or pins(c, node)
    script = "nof_nvme_cleanup.py" if release else "disks.py"
    args = [sys.executable, "-B", str(SCRIPTS / script), "release" if release else str(count),
            "--shared-root", CLAIMS, "--owner-uid", owner(c, node)]
    if not release:
        args.append("--print-bdfs")
    if disks:
        require(len(disks) == count and len(set(disks)) == count, "本轮磁盘记录数量不符")
        require(not pins(c, node) or set(pins(c, node)) == set(disks), "本轮磁盘与指定盘不符")
        return args + ["--bdfs", ",".join(disks)]
    require(not release, "缺少本轮选盘记录，禁止重新选盘恢复")
    return args + ["--auto"]


def select_disks(c, node):
    result = subprocess.run(disk_command(c, node), stdout=subprocess.PIPE, text=True)
    require(result.returncode == 0, "专用测试盘检查失败")
    disks = result.stdout.strip().split(",")
    require(len(set(disks)) == len(disks) == disk_count(c, node)
            and all(re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", d) for d in disks),
            "选盘结果不完整")
    return disks


def target_hugepages_gib(c):
    profile = c.nof["target_env"]
    pool = int(profile["NOF_IOBUF_LARGE_COUNT"]) * int(profile["NOF_IOBUF_LARGE_BUFSIZE"])
    return max(2, math.ceil((pool + 16384 * 8192) / 2**30) + 1)


def check_urma(c, node):
    env = dict(os.environ, urma_dev=c.mode["urma_dev"], URMA_DEVICE=c.nof["devices"][node])
    result = subprocess.run(["bash", "-ec", 'source "$1" && export_urma_device', "check", str(SCRIPTS / "urma.sh")],
                            env=env, text=True, capture_output=True, timeout=15)
    require(result.returncode == 0, f"缺少可用的 {env['urma_dev']} ACTIVE EID，不能只看 sysfs 设备名。"
            + result.stderr.strip())
    print(result.stderr.strip())


def check_pages(c, node):
    configured = c.nof["hugepages"]
    candidates = [configured]
    if configured == "/mnt/hugepages":
        candidates.append("/dev/hugepages")
    probe = subprocess.run([sys.executable, "-B", str(SCRIPTS / "hugepages.py"), *candidates],
                           text=True, capture_output=True, timeout=10)
    require(probe.returncode == 0, probe.stderr.strip())
    mount = probe.stdout.strip()
    require(mount.startswith("/") and "," not in mount, "无效的 hugetlbfs 目录")
    print(f"hugetlbfs 2 MiB，宿主机 {mount} → 容器 /dev/hugepages")
    if node in c.stores:
        needed = target_hugepages_gib(c)
        free = int(Path("/sys/kernel/mm/hugepages/hugepages-2048kB/free_hugepages").read_text())
        print(f"单 Target 需要 {needed} GiB，当前全机空闲 {free} × 2 MiB")
        require(free >= needed * 512, "空闲 2 MiB 大页不足")
    return mount


def check_vfio():
    require(os.geteuid() == 0, "接管和恢复专用测试盘需要本机 root")
    flags = [Path("/sys/module") / driver / "parameters/enable_unsafe_noiommu_mode"
             for driver in ("vfio", "vfio_iommu_type1")]
    require(Path("/sys/bus/pci/drivers/vfio-pci").is_dir() and
            any(f.exists() and f.read_text().strip() in ("Y", "y", "1") for f in flags),
            "VFIO 环境与 JD takeover 要求不符，拒绝修改主机配置")


def check_gpu():
    result = subprocess.run(["nvidia-smi", "--id=0", "--query-gpu=memory.total,memory.free",
                             "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=15)
    require(result.returncode == 0, "无法查询 GPU 0 可用显存 " + result.stderr.strip())
    total, free = map(int, result.stdout.strip().split(","))
    from .services import GPU_UTILIZATION
    needed = math.ceil(total * GPU_UTILIZATION)
    print(f"GPU 0 可用 {free}/{total} MiB，vLLM 目标 {needed} MiB")
    require(free >= needed, "GPU 显存不足，请协调独占测试窗口，改端口无法释放显存")


def release(c, node, selected_bdfs):
    require(subprocess.run(disk_command(c, node, release=True, selected_bdfs=selected_bdfs)).returncode == 0,
            "恢复测试盘失败，已保留实例和记录，请检查后重试 stop")
