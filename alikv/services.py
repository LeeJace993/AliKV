"""Render foreground processes for isolated, labelled Docker containers."""
import json

from .cluster import GIB
from .monitor import provision

GPU_UTILIZATION = 0.9
LABEL = "org.alikv.run"
CONFIG = "/tmp/mooncake_config.json"


def store_config(c):
    rpc, metadata = c.store_endpoints()
    return dict(mode="standalone-store", local_hostname=c.ip,
                master_server_address=rpc,
                metadata_server=metadata,
                global_segment_size="0", local_buffer_size=str(2 * GIB),
                protocol="ub", device_name=c.nof["devices"][c.server] if c.nof else c.cfg["device"],
                enable_offload=c.requester_offload)


def workload(c, node, role):
    env, process = base_workload(c, node, role)
    if c.mode.get("v8"):
        profile = c.cfg["v8"]
        env.update(profile["common"])
        env.update(profile["requester" if role == "vllm" else "service"])
        env["MC_TCP_BIND_ADDRESS"] = c.nodes[node]
        if role != "master":
            env.update(profile["transport"])
    return env, process


def base_workload(c, node, role):
    cfg, p, mode = c.cfg, c.ports, c.mode
    env = dict(MC_LOG_DIR="/var/log/mooncake", MC_LOG_ENABLE="on",
               HTTP_PROXY="", HTTPS_PROXY="", http_proxy="", https_proxy="", NO_PROXY="*", no_proxy="*")
    offload = str(mode["offload"]).lower()
    if role == "master":
        env["LD_LIBRARY_PATH"] = "/workspace/fakecuda:/usr/local/cuda/targets/sbsa-linux/lib"
        args = ["/usr/local/bin/mooncake_master", f"--port={p['rpc']}", "--enable_http_metadata_server=true",
                f"--http_metadata_server_port={p['metadata']}", "--default_kv_lease_ttl=300000",
                "--logtostderr", "--rpc_thread_num=32", f"--metrics_port={p['metrics']}",
                "--enable_offload=" + offload, "--eviction_high_watermark_ratio=0.9"]
        if mode["offload"]:
            args.append("--promotion_on_hit=true")
        return env, args

    if c.store_enabled:
        env.update(cfg["env"], MC_TCP_BIND_ADDRESS=c.nodes[node],
                   MC_UB_NUMA_AFFINITY_ENABLE="on" if role == "client" and mode["offload"] else "off",
                   MC_STORE_CLIENT_METRIC_BANDWIDTH="1" if role == "vllm" else "0",
                   MOONCAKE_OFFLOAD_ENABLE=offload,
                   MOONCAKE_OFFLOAD_LOCAL_BUFFER_SIZE_BYTES=str(2 * GIB))
        if mode["offload"]:
            env.update(MC_STORE_WARMUP="1", MOONCAKE_OFFLOAD_FILE_STORAGE_PATH="/mnt/ssd",
                       MOONCAKE_OFFLOAD_STORAGE_BACKEND_DESCRIPTOR="bucket_storage_backend",
                       MOONCAKE_OFFLOAD_BUCKET_MAX_TOTAL_SIZE=str(200 * GIB),
                       MOONCAKE_OFFLOAD_BUCKET_EVICTION_POLICY="lru")

    if role == "client":
        rpc, metadata = c.store_endpoints()
        env.update(LD_PRELOAD="/usr/lib64/liburma.so",
                   LD_LIBRARY_PATH="/tmp/cuda-lib:/workspace/fakecuda:/workspace/share:"
                                   "/usr/local/cuda/targets/sbsa-linux/lib:/usr/lib64")
        if mode["offload"]:
            env["MC_TE_BIND_IP"] = c.nodes[node]
        return env, ["/usr/local/bin/mooncake_client", "--host=" + c.nodes[node], f"--port={p['client']}",
                     "--protocol=ub", "--threads=32", "--master_server_address=" + rpc,
                     "--metadata_server=" + metadata, "--enable_offload=" + offload,
                     f"--global_segment_size={mode['segment_gib'] * GIB}",
                     "--device_names=" + cfg["device"], "--local_buffer_size=2GB", "--logtostderr"]

    env["LD_LIBRARY_PATH"] = ("/usr/local/lib64:/usr/local/lib:/usr/local/cuda/targets/sbsa-linux/lib:"
                              "/usr/local/cuda/extras/CUPTI/lib64:/usr/local/cuda/lib64")
    if c.mode.get("requester_offload"):
        # The supplied force script uses a different offload policy on the requester.
        env.pop("MOONCAKE_OFFLOAD_BUCKET_KEYS_LIMIT", None)
        env.update(MOONCAKE_OFFLOAD_ENABLE="true",
                   MOONCAKE_OFFLOAD_LOCAL_BUFFER_SIZE_BYTES=str(2048 * GIB),
                   MOONCAKE_OFFLOAD_FILE_STORAGE_PATH="/workspace/share/mooncake_ssd",
                   MOONCAKE_OFFLOAD_STORAGE_BACKEND_DESCRIPTOR="bucket_storage_backend",
                   MOONCAKE_OFFLOAD_BUCKET_MAX_TOTAL_SIZE=str(200 * GIB),
                   MOONCAKE_OFFLOAD_BUCKET_EVICTION_POLICY="lru")
    model = cfg["model"]
    args = ["vllm", "serve", "/workspace/share/" + model, "--host", "0.0.0.0",
            "--port", str(p["vllm"]), "--served-model-name", model, "--dtype", "auto",
            "--tensor-parallel-size", "1", "--enable-prefix-caching", "--gpu-memory-utilization",
            str(GPU_UTILIZATION), "--max-model-len", "30000", "--enable-auto-tool-choice", "--tool-call-parser",
            "hermes", "--trust-remote-code"]
    if c.store_enabled:
        env.update(MOONCAKE_CONFIG_PATH=CONFIG, MC_STORE_WARMUP="1",
                   MC_YLT_RPC_POOL_MAX_CONNECTION="24", MC_YLT_RPC_POOL_WARMUP_CONNECTIONS="24",
                   MC_YLT_RPC_POOL_IDLE_TIMEOUT_MS="604800000",
                   MC_YLT_RPC_POOL_SHORT_IDLE_TIMEOUT_MS="5000", MC_UB_STAGING_POOL_SIZE=str(8 * GIB))
        extra = {"mooncake_config_path": CONFIG}
        if mode["forced"]:
            args.extend(["--logits-processors", "kvcache_trace.force_tokens:ForcedSequenceLogitsProcessor"])
            extra.update(save_decode_cache=True, cache_prefix="swe-smith-forced-v1")
        args.extend(["--kv-transfer-config", json.dumps(dict(kv_connector="MooncakeStoreConnector",
                     kv_role="kv_both", kv_connector_extra_config=extra))])
    return env, args


def files(c):
    result = provision(c)
    if c.store_enabled:
        result["mooncake.json"] = store_config(c)
    return result


def name(role):
    return "alikv-" + role


def command(c, node, role, selected_bdfs=None):
    cfg = c.cfg
    base = c.run / node / "config"
    args = ["run", "--detach", "--pull=never", "--name", name(role), "--network", "host",
            "--label", f"{LABEL}={c.tag}", "--label", f"org.alikv.config={c.labels['config_id']}",
            "--log-opt", "max-size=256m", "--log-opt", "max-file=4"]
    if c.nof and role not in ("grafana", "prometheus"):
        from . import nof
        return nof.command(c, node, role, args, selected_bdfs)
    image = c.images[role]
    if role == "prometheus":
        return args + ["-v", f"{base}/prometheus.yml:/etc/prometheus/prometheus.yml:ro",
                       "-v", f"alikv-{c.tag}-prom:/prometheus", image,
                       "--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/prometheus",
                       "--storage.tsdb.retention.time=15d", "--web.listen-address=" + c.address("prometheus")]
    if role == "grafana":
        for d in ("datasources", "dashboards"):
            args.extend(["-v", f"{base}/{d}:/etc/grafana/provisioning/{d}:ro"])
        return args + ["-v", f"{base}/panels:/var/lib/alikv:ro",
                       "-v", f"alikv-{c.tag}-grafana:/var/lib/grafana",
                       "-e", "GF_SECURITY_ADMIN_PASSWORD", "-e", "GF_SERVER_HTTP_ADDR=" + c.ip,
                       "-e", f"GF_SERVER_HTTP_PORT={c.ports['grafana']}", image]

    args.extend(["--privileged", "--memory", f"{cfg['memory_gib']}g", "--workdir", "/workspace",
                 "-v", "/dev:/dev", "-v", "/mnt/hugepages:/mnt/hugepages",
                 "-v", cfg["cuda"] + ":/usr/local/cuda:ro",
                 "-v", f"{c.run}/{node}/{role}/mooncake:/var/log/mooncake"])
    if role == "vllm" and c.mode.get("requester_offload"):
        # Keep the model read-only and isolate possible bucket writes from shared assets.
        model = cfg["model"]
        args.extend(["-v", f"{cfg['share']}/{model}:/workspace/share/{model}:ro",
                     "-v", f"{c.run}/{node}/vllm/buckets:/workspace/share/mooncake_ssd"])
    else:
        args.extend(["-v", cfg["share"] + ":/workspace/share:ro"])
    if c.mode["offload"] and role != "master":
        args.extend(["-v", f"{cfg['ssd']}/alikv-{c.tag}:/mnt/ssd"])
    env, process = workload(c, node, role)
    if role == "vllm":
        args.extend(["--gpus", "all", "--shm-size=8g", "-e", "VLLM_API_KEY"])
        if c.store_enabled:
            args.extend(["-v", f"{base}/mooncake.json:{CONFIG}:ro"])
    env["ALI_LIB_PREFIX"] = env.pop("LD_LIBRARY_PATH")
    for k, value in env.items():
        args.extend(["-e", f"{k}={value}"])
    # Expand the image's own library search path inside the container.
    init = 'export LD_LIBRARY_PATH="$ALI_LIB_PREFIX:${LD_LIBRARY_PATH:-}"'
    if role == "vllm":
        init += '\nexport PATH="/usr/local/cuda/bin:$PATH"'
    if c.mode.get("v8") and role != "master":
        init += """
unset MC_URMA_ACTIVE_PORT MC_URMA_BONDING_BALANCE
eid=$(urma_admin show --all | awk -v dev="$ALI_DEVICE" '
    NF==6 && $2==dev && $4~/^eid[0-9]+$/ && $5~/:/ && $6=="ACTIVE" {print substr($4,4)}
' | sort -nu | sed -n '1p')
test -n "$eid" || { echo "No active EID for $ALI_DEVICE" >&2; exit 1; }
export MC_EID_INDEX="$eid" MC_YLT_URMA_DEVICE="$ALI_DEVICE" MC_YLT_URMA_EID_INDEX="$eid"
echo "URMA_DEVICE=$ALI_DEVICE MC_EID_INDEX=$eid"
"""
        args.extend(["-e", "ALI_DEVICE=" + cfg["device"]])
    init += '\nexec "$@"'
    if role == "vllm":
        init += ' --api-key "$VLLM_API_KEY"'
    return args + ["--entrypoint", "bash", image, "-ec", init, "alikv", *process]
