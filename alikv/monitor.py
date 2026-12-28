"""One query catalog for Grafana provisioning and per-case CSV export."""
import base64
import csv
import math
import time
from urllib.parse import urlencode

from .cluster import http, require, write

UID = "alikv"
DS = {"type": "prometheus", "uid": "alikv-prom"}


def selector(c, job, extra=""):
    labels = dict(c.labels, job=job, instance=c.targets[job])
    fields = ",".join(f'{k}="{v}"' for k, v in labels.items())
    return "{" + fields + extra + "}"


def queries(c):
    vllm = selector(c, "vllm")

    def rate(name):
        return f"sum(rate(vllm:{name}{vllm}[30s]))"

    def p99(name):
        return ('histogram_quantile(0.99, sum by (le) (rate('
                f'vllm:{name}_seconds_bucket{vllm}[30s])))')

    series = {
        "targets_up": (" or ".join("up" + selector(c, job) for job in c.targets), "short"),
        "running_requests": (f"sum(vllm:num_requests_running{vllm})", "short"),
        "prompt_tokens_s": (rate("prompt_tokens_total"), "short"),
        "generation_tokens_s": (rate("generation_tokens_total"), "short"),
        "ttft_p99": (p99("time_to_first_token"), "s"),
        "e2e_p99": (p99("e2e_request_latency"), "s"),
        "prefill_p99": (p99("request_prefill_time"), "s"),
        "prefix_hit_ratio": (rate("prefix_cache_hits_total") + " / " +
                             rate("prefix_cache_queries_total"), "percentunit"),
    }
    if c.store_enabled:
        master = selector(c, "mooncake-master")
        series.update({
            "capacity": (c.cfg["capacity_metric"] + master, "bytes"),
            "allocated": ("master_allocated_bytes" + master, "bytes"),
            "active_clients": ("master_active_clients" + master, "short"),
            "keys": ("master_key_count" + master, "short"),
            "puts_s": (f"sum(rate(master_put_start_requests_total{master}[30s]))", "ops"),
            "gets_s": (f"sum(rate(master_get_replica_list_requests_total{master}[30s]))", "ops"),
            "batch_puts_s": (f"sum(rate(master_batch_put_start_requests_total{master}[30s]))", "ops"),
            "batch_gets_s": (f"sum(rate(master_batch_get_replica_list_requests_total{master}[30s]))", "ops"),
            "memory_hit_bytes_s": (f"sum(rate(mem_cache_hit_bytes_total{master}[30s]))", "Bps"),
        })
        if c.nof:
            del series["memory_hit_bytes_s"]
            series["nof_heartbeat_failures"] = ("master_nof_heartbeat_failure_total" + master, "short")
            if c.mode["vsegment"]:
                series.update({
                    "capacity": ("mooncake_vsegment_total_capacity_bytes" + master, "bytes"),
                    "formed": ("mooncake_vsegment_formed_capacity_bytes" + master, "bytes"),
                    "allocated": ("mooncake_vsegment_allocated_bytes" + master, "bytes"),
                    "committed": ("mooncake_vsegment_committed_allocations" + master, "short"),
                })
            else:
                series.update({
                    "capacity": ("master_total_nof_capacity_bytes" + master, "bytes"),
                    "allocated": ("master_nof_allocated_bytes" + master, "bytes"),
                })
    return series


COUNTERS = ["master_put_start_requests_total", "master_get_replica_list_requests_total",
            "master_batch_put_start_requests_total", "master_batch_get_replica_list_requests_total",
            "mem_cache_hit_bytes_total", "file_cache_hit_bytes_total"]


def allocation_metric(c):
    return "mooncake_vsegment_allocated_bytes" if c.mode["vsegment"] else "master_nof_allocated_bytes"


def snapshot(c):
    # Wait one scrape after warm-up / load so short runs can show counter movement.
    if not c.store_enabled:
        return {}
    counters = COUNTERS if not c.nof else COUNTERS[:4] + [allocation_metric(c)]
    series = selector(c, "mooncake-master", ',__name__=~"' + "|".join(counters) + '"')
    time.sleep(1.2)
    result = c.prom("query?" + urlencode({"query": series}))["result"]
    return {s["metric"]["__name__"]: float(s["value"][1]) for s in result}


def activity(before, after):
    delta = {k: after[k] - before[k] for k in before.keys() & after.keys()}
    if not delta or any(v < 0 for v in delta.values()):
        return "unknown", delta
    if any(v > 0 for k, v in delta.items() if "hit_bytes" in k):
        return "hit_bytes_observed", delta
    if any(v > 0 for v in delta.values()):
        return "requests_observed", delta
    return "no_change", delta


def provision(c):
    jobs = [{"job_name": job, "static_configs": [{"targets": [addr], "labels": c.labels}]}
            for job, addr in c.targets.items()]
    panels = []
    for i, (name, (expr, unit)) in enumerate(queries(c).items()):
        panels.append({
            "id": i + 1, "title": name, "type": "timeseries", "datasource": DS,
            "gridPos": {"x": i % 2 * 12, "y": i // 2 * 8, "w": 12, "h": 8},
            "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
            "targets": [{"expr": expr, "refId": "A", "datasource": DS,
                         "legendFormat": "{{job}}" if name == "targets_up" else name}],
        })
    return {
        "prometheus.yml": {"global": {"scrape_interval": "1s", "scrape_timeout": "1s"},
                           "scrape_configs": jobs},
        "datasources/ali.yaml": {"apiVersion": 1, "datasources": [
            dict(DS, name="AliKV", access="proxy", isDefault=True,
                 url=c.url("prometheus", ""), jsonData={"timeInterval": "1s"})]},
        "dashboards/ali.yaml": {"apiVersion": 1, "providers": [
            {"name": "AliKV", "type": "file", "options": {"path": "/var/lib/alikv"}}]},
        "panels/ali.json": {"uid": UID, "title": f"AliKV · {c.scenario} · {c.tag}",
                            "schemaVersion": 38, "refresh": "5s", "panels": panels,
                            "time": {"from": "now-15m", "to": "now"}},
    }


def check_dashboard(c, password):
    auth = "Basic " + base64.b64encode(("admin:" + password).encode()).decode()
    dashboard = http(c.url("grafana", "/api/dashboards/uid/" + UID), auth=auth)
    require(dashboard["dashboard"]["uid"] == UID, "Grafana 看板未加载")
    path = "/api/datasources/proxy/uid/" + DS["uid"] + "/api/v1/query?query=up"
    data = http(c.url("grafana", path), auth=auth)
    require(data["status"] == "success", "Grafana 数据源不可用")


def export(c, path, start, end):
    # Evaluation timestamps stay inside the case. Rates use a 30 s lookback.
    step = max(1, math.ceil((end - start) / 3600))
    report = {"from": start, "to": end, "step_s": step, "series": {}, "errors": [],
              "grafana": c.url("grafana", f"/d/{UID}/alikv?from={int(start*1000)}&to={int(end*1000)}")}
    write(path / "window.json", report)
    with (path / "metrics.csv").open("w", newline="") as file:
        rows = csv.writer(file)
        rows.writerow(["unix_s", "panel", "job", "instance", "value", "unit"])
        for name, (query, unit) in queries(c).items():
            params = urlencode(dict(query=query, start=start, end=end, step=step))
            values, healthy = [], set()
            try:
                result = c.prom("query_range?" + params)["result"]
                for series in result:
                    m = series["metric"]
                    job = m.get("job", "")
                    for ts, val in series["values"]:
                        rows.writerow([ts, name, job, m.get("instance", ""), val, unit])
                        if name == "targets_up" and job in c.targets:
                            if float(val) == 1:
                                healthy.add(job)
                            elif f"{job} down" not in report["errors"]:
                                report["errors"].append(f"{job} down")
                        if math.isfinite(float(val)):
                            values.append(float(val))
                if name == "targets_up" and healthy != set(c.targets):
                    report["errors"].append("缺少 UP 样本")
            except (KeyError, ValueError, OSError) as e:
                report["errors"].append(f"{name} {e}")
            report["series"][name] = {"samples": len(values), "expr": query,
                                       "mean": sum(values) / len(values) if values else None,
                                       "max": max(values, default=None)}
    report["missing"] = [k for k, v in report["series"].items() if not v["samples"]]
    write(path / "window.json", report)
    return report
