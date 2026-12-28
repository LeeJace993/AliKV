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
        bdfs = cfg["disks"][node]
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


def validate_disks(c):
    if c.nof["bdev"] == "null":
        return
    for node in c.stores:
        require(c.nof["disks"][node], f"未配置 {node} 专用测试盘，拒绝自动选盘")
    if c.mode["vsegment"]:
        count = c.mode["disks_per_target"]
        for node in c.stores:
            require(len(c.nof["disks"][node]) == count, f"{node} 应填写 {count} 块专用盘的 BDF")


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


def command(c, node, role, args):
    cfg, mode, image = c.nof, c.mode, c.images[role]
    folder = c.run / node / role
    if role == "etcd":
        return args + ["-v", f"{folder}/data:/data", "--entrypoint", "etcd", image, *etcd(c)[1:]]
    args.extend(["--privileged", "--ulimit", "memlock=-1:-1", "-v", "/dev:/dev",
                 "-v", f"{cfg['hugepages']}:/dev/hugepages", "-v", f"{SCRIPTS}:{MOUNT}:ro",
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
                   ALI_BDFS=",".join(cfg["disks"][node]), SSD_COUNT=str(len(cfg["disks"][node])),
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
                for i in range(1, 1 + (1 if c.nof["bdev"] == "null" else len(c.nof["disks"][n])))}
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


def disk_command(c, node, release=False):
    disks = c.nof["disks"][node]
    script = "nof_nvme_cleanup.py" if release else "disks.py"
    return [sys.executable, "-B", str(SCRIPTS / script), "release" if release else str(len(disks)),
            "--shared-root", CLAIMS, "--owner-uid", owner(c, node), "--bdfs", ",".join(disks)]


def precheck(c, node):
    mount = str(Path(c.nof["hugepages"]).resolve())
    require(any(fields[1:3] == [mount, "hugetlbfs"] and "pagesize=2M" in fields[3].split(",")
                for fields in map(str.split, Path("/proc/mounts").read_text().splitlines())),
            f"{mount} 需要 pagesize=2M 的 hugetlbfs")
    if node in c.stores:
        profile = c.nof["target_env"]
        pool = int(profile["NOF_IOBUF_LARGE_COUNT"]) * int(profile["NOF_IOBUF_LARGE_BUFSIZE"])
        needed = max(2, math.ceil((pool + 16384 * 8192) / 2**30) + 1)
        free = int(Path("/sys/kernel/mm/hugepages/hugepages-2048kB/free_hugepages").read_text())
        require(free >= needed * 512, f"target 至少需要 {needed} GiB 空闲 2 MiB 大页")
    if node in c.stores and c.nof["bdev"] == "nvme":
        require(os.geteuid() == 0, "接管和恢复专用测试盘需要本机 root")
        flags = [Path("/sys/module") / driver / "parameters/enable_unsafe_noiommu_mode"
                 for driver in ("vfio", "vfio_iommu_type1")]
        require(Path("/sys/bus/pci/drivers/vfio-pci").is_dir() and
                any(f.exists() and f.read_text().strip() in ("Y", "y", "1") for f in flags), "VFIO 环境与 JD takeover 要求不符，拒绝修改主机配置")
        require(subprocess.run(disk_command(c, node)).returncode == 0, "专用测试盘检查失败")


def release(c, node):
    require(subprocess.run(disk_command(c, node, release=True)).returncode == 0,
            "恢复测试盘失败，已保留实例和记录，请检查后重试 stop")
