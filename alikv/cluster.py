"""Shared topology, run identity and readiness checks."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
GIB = 1024**3
HTTP = build_opener(ProxyHandler({}))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    tmp.replace(path)


def http(url, payload=None, auth=None, timeout=5):
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = auth
    raw = None if payload is None else json.dumps(payload).encode()
    with HTTP.open(Request(url, raw, headers), timeout=timeout) as r:
        return json.load(r)


def wait(check, seconds):
    end = time.monotonic() + seconds
    last = None
    while True:
        try:
            return check()
        except (OSError, ValueError, KeyError) as exc:
            if time.monotonic() >= end:
                raise TimeoutError(f"等待超时 ({seconds}s) {exc}") from exc
            if str(exc) != last:
                last = str(exc)
                print("等待", last, flush=True)
            time.sleep(2)


def tcp(ip, port):
    try:
        with socket.create_connection((ip, port), timeout=2):
            pass
    except OSError as e:
        raise OSError(f"{ip}:{port} {e}") from e


def local_ip(ip):
    with socket.socket() as sock:
        sock.bind((ip, 0))


def token():
    key = os.getenv("VLLM_API_KEY")
    require(key and key.strip() == key, "请设置本轮 VLLM_API_KEY")
    return "Bearer " + key


class Cluster:
    def __init__(self, cfg, scenario, tag, output):
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", tag), "无效 tag")
        self.cfg, self.scenario, self.tag = cfg, scenario, tag
        self.run = Path(output).resolve() / tag
        self.mode = cfg["scenarios"][scenario]
        self.nodes, self.ports = cfg["nodes"], cfg["ports"]
        self.server = cfg["server"]
        self.master = self.mode.get("master", self.server)
        self.driver = self.mode.get("driver", cfg["driver"])
        self.nof = cfg["nof"] if "targets" in self.mode else None
        self.stores = self.mode.get("targets", [])
        self.clients = [] if self.nof or scenario == "hbm" else self.mode.get("clients", cfg["clients"])
        self.images = {**cfg["images"], **self.mode.get("images", {})}
        if self.nof:
            from . import nof
            self.ports = {**self.ports, **self.nof["ports"]}
            self.images.update(dict.fromkeys(("target", "master", "etcd"), self.nof["runtime_image"]))
            self.images["vllm"] = self.nof["vllm_image"]
            nof.validate(self)
        self.store_enabled = bool(self.clients or self.nof)
        self.suite = self.mode.get("suite", "prefix")
        self.requester_offload = self.mode.get("requester_offload", self.mode["offload"])
        self.ip = self.nodes[self.server]
        require(self.driver in self.nodes, "未知压测节点")
        require(all(re.fullmatch(r"[\w-]+", n) for n in self.nodes), "节点名不合法")
        require(len(set(self.nodes.values())) == len(self.nodes), "节点 IP 重复")
        for ip in self.nodes.values():
            ipaddress.IPv4Address(ip)
        require(self.master in self.nodes and len(set(self.clients)) == len(self.clients)
                and set(self.clients) <= self.nodes.keys(), "client 拓扑冲突")
        if self.mode.get("v8"):
            require(re.fullmatch(r"bonding_dev_[0-9]+", cfg["device"]), "v8 光组网需要 bonding 设备")
        require(scenario == "hbm" or self.nof or (self.clients and self.mode["segment_gib"] > 0),
                "Mooncake 需要存储节点")
        require(self.mode["offload"] == (scenario == "ssd"), "仅 SSD 场景允许 offload")
        require(len(set(self.ports.values())) == len(self.ports)
                and all(0 < p < 65536 for p in self.ports.values()), "端口冲突或越界")
        require(re.fullmatch(r"[\w.-]+", cfg["model"]) and cfg["model"] not in (".", ".."),
                "模型名不合法")
        require(re.fullmatch(r"[a-zA-Z_:][a-zA-Z0-9_:]*", cfg["capacity_metric"]), "容量指标名不合法")
        digest = hashlib.sha256(json.dumps([scenario, cfg], sort_keys=True).encode()).hexdigest()
        self.labels = {"run_id": tag, "scenario": scenario, "config_id": digest[:16]}
        self.targets = {"vllm": self.address("vllm")}
        if self.store_enabled:
            self.targets["mooncake-master"] = self.address("metrics")

    def address(self, key, node=None):
        host = self.master if key in ("rpc", "metadata", "metrics", "cvm", "etcd", "peer") else self.server
        return f"{self.nodes[node or host]}:{self.ports[key]}"

    def store_endpoints(self):
        if self.nof:
            endpoint = "etcd://" + self.address("etcd")
            return endpoint, endpoint
        return self.address("rpc"), self.url("metadata", "/metadata")

    def url(self, key, path):
        return f"http://{self.address(key)}{path}"

    def roles(self, node):
        roles = ["prometheus", "grafana"] if node == self.server else []
        if self.store_enabled and node == self.master:
            if self.nof:
                roles.append("etcd")
            roles.append("master")
        if node in self.stores:
            roles.append("target")
        if node in self.clients:
            roles.append("client")
        if node == self.server:
            roles.append("vllm")
        return roles

    def prom(self, path):
        obj = http(self.url("prometheus", "/api/v1/" + path))
        require(obj["status"] == "success", "Prometheus 查询失败")
        return obj["data"]

    def scrapes(self, master_only=False):
        active = self.prom("targets")["activeTargets"]
        for job, addr in self.targets.items():
            if master_only and job != "mooncake-master":
                continue
            expected = dict(self.labels, job=job, instance=addr)
            matches = [t for t in active if expected.items() <= t["labels"].items()]
            require(len(matches) == 1 and matches[0]["health"] == "up",
                    f"Prometheus 缺少本轮唯一 UP target {job} {addr} {self.labels}")

    def storage(self):
        if self.nof:
            from .nof import check_storage
            return check_storage(self)
        if not self.clients:
            return
        for node in self.clients:
            tcp(self.nodes[node], self.ports["client"])
        metric = self.cfg["capacity_metric"]
        result = self.prom("query?query=" + metric)["result"]
        values = [float(s["value"][1]) for s in result
                  if dict(self.labels, job="mooncake-master").items() <= s["metric"].items()]
        expected = len(self.clients) * self.mode["segment_gib"] * GIB
        # Some exporters format byte gauges with six significant digits.
        require(len(values) == 1 and abs(values[0] - expected) <= expected * 1e-5,
                f"{metric} 期望 {expected} bytes，实际 {values}")

    def health(self):
        self.scrapes()
        if self.store_enabled:
            for port in (("rpc", "etcd") if self.nof else ("rpc", "metadata")):
                tcp(self.nodes[self.master], self.ports[port])
            self.storage()
        require(http(self.url("grafana", "/api/health"))["database"] == "ok", "Grafana DB 异常")
        models = http(self.url("vllm", "/v1/models"), auth=token())["data"]
        require(self.cfg["model"] in [m["id"] for m in models], "vLLM served model 不匹配")
