"""Allowed fields shared by the desktop console and Linux tasks."""
import copy
import json
import re

from alikv import bench, nof
from alikv.cluster import Cluster, ROOT, require

SCENES = ("nof-2node", "nof-vsegment-4node")
CONFIG = ROOT / "Services-Deployment-ali/cluster.json"
IMAGE_ACTIONS = ("inspect_images", "build_images")
ACTIONS = (*IMAGE_ACTIONS, "precheck", "start", "status", "health", "collect", "stop", "run", "logs")
PORTS = ("rpc", "metrics", "cvm", "etcd", "peer", "target", "vllm", "prometheus", "grafana")
TUNING = {
    "target_env": ("NOF_REACTOR_COUNT", "NOF_IOBUF_LARGE_BUFSIZE", "NOF_IOBUF_LARGE_COUNT",
                   "SPDK_URMA_RECV_JFC_COUNT"),
    "initiator_env": ("MC_NOF_WORKERS", "MC_NOF_QPAIRS_PER_SEGMENT", "MC_NOF_SUBMIT_CHUNK_BYTES",
                      "MC_NOF_INFLIGHT_BYTES_LIMIT")
}
GEOMETRY = ("member_count", "initial_count", "stripe_bytes", "extent_bytes", "read_cache_mib")
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}")


def load_config(path=CONFIG):
    return json.loads(path.read_text(encoding="utf8"))


def defaults(cfg, scene):
    mode, store = cfg["scenarios"][scene], cfg["nof"]
    nodes = [n for n in cfg["nodes"] if n in mode["targets"] or n == cfg["server"]]
    ports = {**cfg["ports"], **store["ports"]}
    return dict(scenario=scene, tag="preview", batch="replay", count=32, concurrency=[8],
                devices={n: store["devices"][n] for n in nodes},
                disks={n: store.get("disks", {}).get(n, []) for n in mode["targets"]},
                disks_per_target=mode.get("disks_per_target", len(store.get("disks", {}).get(mode["master"], [])) or 7),
                ports={k: ports[k] for k in PORTS},
                tuning={k: int(store[group][k]) for group in TUNING for k in TUNING[group]},
                runtime_image=store["runtime_image"], vllm_image=store["vllm_image"],
                **{key: mode[key] for key in GEOMETRY if mode["vsegment"]})


def profile(base, options, output):
    """Rebuild from the trusted local config, never accept commands, paths or free-form env."""
    scene = options["scenario"]
    require(scene in SCENES, "仅支持 NoF 场景")
    expected = defaults(base, scene)
    require(options.keys() == expected.keys(), "参数不完整或版本不同，请刷新")
    for group in ("devices", "disks", "ports", "tuning"):
        require(options[group].keys() == expected[group].keys(), f"{group} 字段不匹配")
    reserved = {"CON", "PRN", "NUL", "AUX", *(f"{p}{n}" for p in ("COM", "LPT") for n in range(1, 10))}
    require(options["tag"].upper() not in reserved, "请避开 Windows 保留的轮次名")
    require(NAME.fullmatch(options["batch"]), "批次名仅允许字母、数字、下划线和短横线")
    require(isinstance(options["concurrency"], list) and len(options["concurrency"]) <= 32,
            "并发档数过多")
    bench.validate(dict(suite="replay", count=options["count"], concurrency=options["concurrency"],
                        warmup=0, timeout_s=28800))
    cfg = copy.deepcopy(base)
    mode, store = cfg["scenarios"][scene], cfg["nof"]
    require(store["bdev"] == "nvme", "集中管理只支持 nvme 场景")
    for key in ("runtime_image", "vllm_image"):
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/@-]{0,254}", options[key]), "镜像名无效")
        store[key] = options[key]
    for key, port in options["ports"].items():
        require(type(port) is int and 0 < port <= 65535, f"{key} 端口无效")
        (store if key in store["ports"] else cfg)["ports"][key] = port
    for group, fields in TUNING.items():
        for key in fields:
            value = options["tuning"][key]
            require(type(value) is int and 0 < value < 2**40, f"{key} 需要正整数")
            store[group][key] = str(value)
    require(options["tuning"]["NOF_REACTOR_COUNT"] < 8, "8 个 CPU 需要保留辅助核")
    slot = options["tuning"]["NOF_IOBUF_LARGE_BUFSIZE"]
    require(8192 <= slot <= 8388608 and not slot & (slot - 1), "iobuf 大小应为 8 KiB 到 8 MiB 的 2 次幂")
    mode["disks_per_target"] = options["disks_per_target"]
    if mode["vsegment"]:
        mode.update({k: options[k] for k in GEOMETRY})
    for node, dev in options["devices"].items():
        store["devices"][node] = "auto" if dev in ("", mode["urma_dev"]) else dev
    store.setdefault("disks", {}).update(options["disks"])
    c = Cluster(cfg, scene, options["tag"], output)
    nof.validate_disks(c)
    return c


def describe(c):
    return {"config_id": c.labels["config_id"],
            "roles": {n: c.roles(n) for n in c.nodes if c.roles(n)},
            "grafana": c.url("grafana", "/d/alikv"), "prometheus": c.url("prometheus", ""),
            "master": c.url("metrics", "/metrics"), "vllm": c.url("vllm", "/metrics")}
