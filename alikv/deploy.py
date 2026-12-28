"""Node-local lifecycle. No remote Docker contexts or shell invocation."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
from pathlib import Path

from . import monitor, nof, services
from .cluster import GIB, http, local_ip, require, tcp, token, wait, write

DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]


def docker(*args, log=None):
    p = subprocess.run([*DOCKER, *args], text=True, stdout=log or subprocess.PIPE,
                       stderr=subprocess.STDOUT if log else subprocess.PIPE, timeout=120)
    if p.returncode:
        detail = str(log.name) if log else p.stderr
        raise RuntimeError(f"docker {args[0]} 失败 {detail}")
    return (p.stdout or "").strip()


def password():
    value = os.environ.get("GF_SECURITY_ADMIN_PASSWORD", "")
    require(len(value) >= 12, "node1 需要设置 GF_SECURITY_ADMIN_PASSWORD（至少 12 位）")
    return value


class Deployment:
    def __init__(self, c, node):
        self.c, self.node = c, node
        self.roles = c.roles(node)
        require(self.roles, f"{node} 在 {c.scenario} 没有部署角色")
        self.path = c.run / node
        self.state = self.path / "instances.json"
        self.ids = {}
        self.images = {}
        self.selected_bdfs = None
        self.selection = c.run / "precheck" / (node + ".json")

    def plan(self):
        return {role: DOCKER + services.command(self.c, self.node, role, self.selected_bdfs) for role in self.roles}

    def precheck(self):
        c, cfg = self.c, self.c.cfg
        if c.nof:
            nof.validate_disks(c)
        local_ip(c.nodes[self.node])
        require(not self.path.exists(), f"{self.path} 已存在，请使用新 tag")
        names = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
        for role in self.roles:
            require(services.name(role) not in names, f"{role} 容器已存在，先检查原实例")
            image = docker("image", "inspect", "--format", "{{.Id}}", c.images[role])
            self.images[role] = image
            print(role, image)
        if c.nof:
            self.selected_bdfs = nof.precheck(c, self.node)
        dirs = [cfg["share"], cfg["cuda"], "/mnt/hugepages"]
        if c.nof:
            dirs = dirs[:2] if "vllm" in self.roles else []
        for d in dirs:
            require(Path(d).is_dir(), f"缺少目录 {d}")
        if c.clients:
            require(os.path.ismount("/mnt/hugepages"), "hugepages 未挂载")
        ports = []
        if "vllm" in self.roles:
            token()
            password()
            require(Path("/dev/nvidia0").exists(), "缺少 GPU 设备")
            require((Path(cfg["share"]) / cfg["model"] / "config.json").is_file(), "模型未就绪")
            ports = ["vllm", "prometheus", "grafana"]
        if "master" in self.roles:
            ports += ["rpc", "metrics"] + (["etcd", "peer", "cvm"] if c.nof else ["metadata"])
        if "client" in self.roles:
            ports.append("client")
        for key in ports:
            with socket.socket() as sock:
                try:
                    sock.bind(("0.0.0.0", c.ports[key]))
                except OSError as e:
                    raise OSError(f"{key} 端口 {c.ports[key]} 不可用 {e}") from e
        if c.mode["offload"]:
            root = Path(cfg["ssd"])
            require(root.is_mount() and root.stat().st_dev != Path("/").stat().st_dev,
                    "SSD 必须为独立挂载，禁止写系统盘")
            require(shutil.disk_usage(root).free >= cfg["min_ssd_free_gib"] * GIB, "SSD 可用空间不足")
            require(not (root / ("alikv-" + c.tag)).exists(), "SSD 目录已存在")

    def load(self):
        local_ip(self.c.nodes[self.node])
        state = json.loads(self.state.read_text())
        require(state["labels"] == self.c.labels, "配置已变更，请使用本轮 cluster.json 和 scenario")
        self.ids = state["ids"]
        self.selected_bdfs = state.get("selected_bdfs")

    def inspect(self, role):
        obj = json.loads(docker("inspect", "--type", "container", self.ids[role]))[0]
        labels = obj["Config"]["Labels"]
        require(obj["Id"] == self.ids[role] and obj["Name"] == "/" + services.name(role)
                and labels.get(services.LABEL) == self.c.tag
                and labels.get("org.alikv.config") == self.c.labels["config_id"],
                f"{role} 容器归属不匹配")
        return obj["State"]["Status"]

    def wait_ready(self, check):
        def probe():
            for role in self.ids:
                if self.inspect(role) != "running":
                    raise RuntimeError(f"{role} 已退出，使用 collect 查看日志")
            check()
        wait(probe, self.c.cfg["timeout_s"])

    def launch(self, role):
        print("启动", self.node, role, flush=True)
        if role == "etcd":
            (self.path / role / "data").mkdir(parents=True)
        if role == "target" and self.c.nof["bdev"] == "nvme":
            Path(nof.CLAIMS).mkdir(exist_ok=True, parents=True)
        if role in ("vllm", "client", "master", "target"):
            (self.path / role / "mooncake").mkdir(parents=True)
        if role == "vllm" and self.c.mode.get("requester_offload"):
            (self.path / role / "buckets").mkdir()
        self.ids[role] = docker(*services.command(self.c, self.node, role, self.selected_bdfs))
        self.save()
        if not self.c.nof and role in ("client", "master"):
            docker("exec", self.ids[role], "spdiag", "start")

    def save(self):
        state = {"labels": self.c.labels, "ids": self.ids}
        if self.selected_bdfs:
            state["selected_bdfs"] = self.selected_bdfs
        write(self.state, state)

    def start(self):
        self.precheck()
        c = self.c
        if self.selected_bdfs and self.selection.exists():
            checked = json.loads(self.selection.read_text())
            require(checked == {"labels": c.labels, "bdfs": self.selected_bdfs},
                    "配置或候选盘自 precheck 后发生变化，停止启动，请重新核对并执行 precheck")
        self.path.mkdir(parents=True)
        write(self.path / "cluster.json", c.cfg)
        write(self.path / "images.json", self.images)
        write(self.path / "commands.json", self.plan())
        self.save()
        if c.mode["offload"]:
            (Path(c.cfg["ssd"]) / ("alikv-" + c.tag)).mkdir()
        if "prometheus" in self.roles:
            for filename, data in services.files(c).items():
                config = self.path / "config" / filename
                write(config, data)
                # Non-root Grafana and Prometheus users must be able to read bind mounts.
                config.parent.chmod(0o755)
                config.chmod(0o644)
            self.launch("prometheus")
            self.launch("grafana")
            self.wait_ready(lambda: monitor.check_dashboard(c, password()))
        if "etcd" in self.roles:
            self.launch("etcd")
            self.wait_ready(lambda: require(http(c.url("etcd", "/health"))["health"] in ("true", True),
                                            "etcd 尚未就绪"))
        if "master" in self.roles:
            self.launch("master")
        if c.nof:
            self.wait_ready(lambda: c.scrapes(master_only=True))
            self.wait_ready(lambda: tcp(c.nodes[c.master], c.ports["rpc"]))
            if "target" in self.roles:
                self.launch("target")
                self.wait_ready(self.target_ready)
        elif c.clients:
            self.wait_ready(lambda: c.scrapes(master_only=True))
            if "client" in self.roles:
                self.wait_ready(lambda: tcp(c.nodes[c.master], c.ports["rpc"]))
                self.wait_ready(lambda: tcp(c.nodes[c.master], c.ports["metadata"]))
                self.launch("client")
                self.wait_ready(lambda: tcp(c.nodes[self.node], c.ports["client"]))
        if "vllm" in self.roles:
            if c.store_enabled:
                print("等待存储注册和容量校验", flush=True)
                self.wait_ready(c.storage)
            self.launch("vllm")
            self.wait_ready(c.health)

    def target_ready(self):
        check = ('test -s /tmp/nof-target-registered && '
                 'kill -0 "$(cat /var/tmp/nvmf_tgt.pid)" && echo ready || echo pending')
        require(docker("exec", self.ids["target"], "bash", "-c", check) == "ready",
                "等待本机 SPDK target 完成注册")

    def collect(self):
        errors = []
        for role, cid in self.ids.items():
            folder = self.path / role
            folder.mkdir(exist_ok=True)
            try:
                status = self.inspect(role)
                with (folder / "stdout.log").open("wb") as log:
                    docker("logs", "--timestamps", cid, log=log)
                if role == "target" and status == "running":
                    with (folder / "iostat.json").open("wb") as log:
                        docker("exec", cid, "bash", "-ec",
                               "cd /home/mooncake/spdk && PYTHONPATH=$PWD/python "
                               "scripts/rpc.py -s /var/tmp/spdk.sock bdev_get_iostat", log=log)
                if not self.c.nof and role in ("master", "client"):
                    require(status == "running", f"{role} 已退出，无法采集 spdiag")
                    with (folder / "spdiag.txt").open("wb") as log:
                        docker("exec", cid, "spdiag", "show", log=log)
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
                errors.append(str(e))
        require(not errors, "采集不完整 " + " / ".join(errors))

    def stop(self):
        for role in reversed(self.roles):
            if role not in self.ids:
                continue
            cid = self.ids[role]
            status = self.inspect(role)
            if status == "running":
                docker("stop", "--time", "45", cid)
            # Capture shutdown messages before removing this exact container.
            folder = self.path / role
            folder.mkdir(exist_ok=True)
            with (folder / "stdout.log").open("wb") as log:
                docker("logs", "--timestamps", cid, log=log)
            if role == "target" and self.c.nof["bdev"] == "nvme":
                require(self.inspect(role) in ("exited", "created"), "target 未停止，拒绝恢复磁盘")
                nof.release(self.c, self.node, self.selected_bdfs)
            docker("rm", cid)
            del self.ids[role]
            self.save()

    def execute(self, action):
        if action == "start":
            self.start()
        elif action == "precheck":
            self.precheck()
            if self.selected_bdfs:
                write(self.selection, {"labels": self.c.labels, "bdfs": self.selected_bdfs})
        else:
            self.load()
            if action == "status":
                print(json.dumps({r: self.inspect(r) if r in self.ids else "absent"
                                  for r in self.roles}, indent=2))
            elif action == "collect":
                self.collect()
            elif action == "stop":
                self.stop()
            elif action == "health":
                require(all(r in self.ids and self.inspect(r) == "running" for r in self.roles),
                        "本机实例不齐或已退出")
                if "grafana" in self.roles:
                    monitor.check_dashboard(self.c, password())
                if "target" in self.roles:
                    self.target_ready()
                self.c.health()
        print(self.node, action, "OK")
