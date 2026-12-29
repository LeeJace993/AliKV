"""Node-local lifecycle. No remote Docker contexts or shell invocation."""
from __future__ import annotations

import copy
import json
import os
import shutil
import socket
import subprocess
from pathlib import Path

from . import monitor, nof, replay, services
from .cluster import GIB, ROOT, http, local_ip, require, tcp, token, wait, write

DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]


def docker(*args, log=None):
    p = subprocess.run([*DOCKER, *args], text=True, stdout=log or subprocess.PIPE,
                       stderr=subprocess.STDOUT if log else subprocess.PIPE, timeout=120)
    if p.returncode:
        detail = str(log.name) if log else p.stderr.strip()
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
        self.sources = set()
        self.hugepages = None
        self.image_receipt = c.run / "precheck" / (node + "-images.json")
        self.selected_bdfs = None
        self.selection = c.run / "precheck" / (node + ".json")

    def command(self, role):
        c = self.c
        if c.nof and role in self.images:
            # Use the immutable image ID from precheck even if another job retags it.
            c = copy.copy(c)
            c.images = {**c.images, role: self.images[role]}
            if self.hugepages:
                c.nof = {**c.nof, "hugepages": self.hugepages}
        return services.command(c, self.node, role, self.selected_bdfs)

    def plan(self):
        return {role: DOCKER + self.command(role) for role in self.roles}

    def precheck(self):
        c, cfg = self.c, self.c.cfg
        if c.nof:
            nof.validate_disks(c)
        local_ip(c.nodes[self.node])
        require(not self.path.exists(), f"{self.path} 已存在，请使用新 tag")
        names = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
        errors = []

        def check(label, function, *args):
            try:
                return function(*args)
            except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                if not c.nof:
                    raise
                errors.append(f"{label} · {e}")

        by_image = {}
        for role in self.roles:
            check(role, require, services.name(role) not in names, "容器已存在，先检查原实例")
            by_image.setdefault(c.images[role], []).append(role)
        for ref, roles in by_image.items():
            check("/".join(roles) + " " + ref, self.check_image, ref, roles)
        if c.nof:
            check("URMA", nof.check_urma, c, self.node)
            self.hugepages = check("大页", nof.check_pages, c, self.node)
            if self.node in c.stores and c.nof["bdev"] == "nvme":
                check("VFIO", nof.check_vfio)
                self.selected_bdfs = check("NVMe", nof.select_disks, c, self.node)
        dirs = [cfg["share"], cfg["cuda"], "/mnt/hugepages"]
        if c.nof:
            dirs = dirs[:2] if "vllm" in self.roles else []
        for d in dirs:
            check("目录", require, Path(d).is_dir(), f"缺少目录 {d}")
        if c.clients:
            require(os.path.ismount("/mnt/hugepages"), "hugepages 未挂载")
        ports = []
        if "vllm" in self.roles:
            check("vLLM", token)
            check("Grafana", password)
            check("GPU", require, Path("/dev/nvidia0").exists(), "缺少 GPU 设备")
            if c.nof:
                check("显存", nof.check_gpu)
                case = json.loads((ROOT / "mp-yh_ali/configs/replay.json").read_text())
                check("SWE 回放", replay.precheck, c, case)
            check("模型", require, (Path(cfg["share"]) / cfg["model"] / "config.json").is_file(), "模型未就绪")
            ports = ["vllm", "prometheus", "grafana"]
        if "master" in self.roles:
            ports += ["rpc", "metrics"] + (["etcd", "peer", "cvm"] if c.nof else ["metadata"])
        if "client" in self.roles:
            ports.append("client")
        for key in ports:
            with socket.socket() as sock:
                check(f"{key} 端口 {c.ports[key]}", sock.bind, ("0.0.0.0", c.ports[key]))
        if errors:
            raise ValueError(f"{self.node} 预检发现 {len(errors)} 项问题\n- " + "\n- ".join(errors))
        if c.mode["offload"]:
            root = Path(cfg["ssd"])
            require(root.is_mount() and root.stat().st_dev != Path("/").stat().st_dev,
                    "SSD 必须为独立挂载，禁止写系统盘")
            require(shutil.disk_usage(root).free >= cfg["min_ssd_free_gib"] * GIB, "SSD 可用空间不足")
            require(not (root / ("alikv-" + c.tag)).exists(), "SSD 目录已存在")

    def check_image(self, ref, roles):
        role = roles[0]
        if not self.c.nof or role in ("grafana", "prometheus"):
            image = docker("image", "inspect", "--format", "{{.Id}}", ref)
        else:
            expected = "vllm" if role == "vllm" else "runtime"
            fmt = ('{{.Id}}|{{.Architecture}}|{{with .Config.Labels}}{{index . "org.alikv.nof.role"}}{{end}}'
                   '|{{with .Config.Labels}}{{index . "org.alikv.nof.source"}}{{end}}')
            try:
                image, arch, kind, source = docker("image", "inspect", "--format", fmt, ref).split("|")
            except RuntimeError as exc:
                next_step = "检查构建输入并在 node1 构建镜像" if self.node == self.c.server else "从 node1 分发已构建的 runtime 到本机"
                raise ValueError(f"{exc}。请{next_step}") from exc
            require(arch == "arm64", f"需要 arm64，实际 {arch}")
            require(not kind or kind == expected, f"镜像用途不符，应为 {expected}")
            if ref.startswith(("alikv-nof-runtime:", "alikv-vllm-nof:", "codeagent-", "mooncake-runtime-")):
                require(kind == expected and source, "基础镜像不能直接部署，请先用 images/prepare.py 构建")
            if source:
                self.sources.add(source)
                require(len(self.sources) == 1, "vLLM 与 runtime 的 NoF 来源不同")
            else:
                print("自定义镜像缺少来源标签，需人工确认 NoF 能力", ref)
        self.images.update(dict.fromkeys(roles, image))
        print("/".join(roles), ref, image)

    def image_snapshot(self):
        return dict(labels=self.c.labels, images=self.images, sources=sorted(self.sources), hugepages=self.hugepages)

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
        self.ids[role] = docker(*self.command(role))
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
        if c.nof and self.image_receipt.exists():
            require(json.loads(self.image_receipt.read_text()) == self.image_snapshot(),
                    "预检后镜像、大页挂载或配置变化，请重新预检")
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
            if self.c.nof:
                write(self.image_receipt, self.image_snapshot())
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
