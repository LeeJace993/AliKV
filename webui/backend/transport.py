"""Controller-side OpenSSH client. Only trusted local settings affect the command line."""
import json
import os
import secrets
import shlex
import subprocess
import threading
from pathlib import Path

from alikv.cluster import ROOT, require
from .profile import IMAGE_ACTIONS
from .ssh_config import connections


def runtime_sources():
    paths = ["ali_bench.py", "mp-yh_ali/configs/replay.json", "webui/__init__.py",
             "webui/backend/__init__.py", "webui/backend/node.py", "webui/backend/profile.py"]
    paths.extend(f"alikv/{module}.py" for module in
                 ("__init__", "bench", "cluster", "deploy", "monitor", "nof", "replay", "services"))
    paths.extend("Services-Deployment-ali/nof/" + script for script in (
        "disks.py", "hugepages.py", "entry.sh", "nof_aux_affinity.py", "nof_cpu_isolation.py", "nof_iobuf_profile.py",
        "nof_nvme_cleanup.py", "patch_takeover.sh", "target.sh", "urma.sh"))
    # read_text normalizes CRLF from Git for Windows, including the mounted shell scripts.
    return {name: (ROOT / name).read_text(encoding="utf8") for name in paths}


class Transport:
    def __init__(self, cfg, folder, *, ssh="ssh", settings=None, **options):
        self.base, self.folder, self.ssh = cfg, folder, ssh
        self.connections = connections(cfg["nodes"], settings, **options)
        bootstrap = Path(__file__).with_name("remote.py").read_text(encoding="utf8")
        self.command = "python3 -I -X utf8 -c " + shlex.quote(bootstrap)
        self.sources = runtime_sources()
        self.lock = threading.Lock()

    def describe(self):
        return {node: dict(options, key_exists=Path(options["private_key"]).is_file()
                           if options["private_key"] else None)
                for node, options in self.connections.items()}

    def argv(self, node):
        conn = self.connections[node]
        args = [self.ssh, "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                "-o", f"ConnectTimeout={conn['connect_timeout']}", "-o", "ClearAllForwardings=yes"]
        if conn["port"] is not None:
            args += ["-p", str(conn["port"])]
        if conn["private_key"]:
            args += ["-i", conn["private_key"], "-o", "IdentitiesOnly=yes"]
        command = ("sudo -n -H " if conn["sudo"] else "") + self.command
        return [*args, conn["destination"], command]

    def credentials(self):
        path = self.folder / "credentials.json"
        if not path.exists():
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
                json.dump(dict(VLLM_API_KEY=secrets.token_urlsafe(32),
                               GF_SECURITY_ADMIN_PASSWORD=secrets.token_urlsafe(24)), f)
        return json.loads(path.read_text(encoding="utf8"))

    def __call__(self, node, req):
        conn = self.connections[node]
        key = conn["private_key"]
        require(not key or Path(key).is_file(), f"{node} 管理机找不到私钥 {key}，请检查连接设置")
        data = dict(node=node, ip=self.base["nodes"][node], request=req)
        if req["op"] == "submit":
            sources = self.sources
            if req.get("action") in IMAGE_ACTIONS:
                require(node == self.base["server"], "镜像准备只在 node1 执行")
                sources = dict(sources)
                for name in ("Dockerfile", "prepare.py", "check-runtime.sh", "check-vllm.sh", "payload.sh"):
                    sources["images/" + name] = (ROOT / "images" / name).read_text(encoding="utf8")
                sources["Services-Deployment-ali/cluster.json"] = json.dumps({"nof": self.base["nof"]})
                env = {}
            else:
                with self.lock:
                    env = self.credentials()
                if node != self.base["server"]:
                    env.pop("GF_SECURITY_ADMIN_PASSWORD")
            data.update(sources=sources, base=self.base, env=env)
        try:
            p = subprocess.run(self.argv(node),
                               input=json.dumps(data).encode(), capture_output=True, timeout=conn["connect_timeout"] + 25)
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"{node} 连接超时，请检查免密登录和网络") from exc
        except FileNotFoundError as exc:
            raise ValueError("找不到 OpenSSH，请通过 --ssh 指定 ssh.exe") from exc
        if p.returncode:
            detail = p.stderr.decode("utf8", "replace").strip()[-1500:]
            if p.returncode == 255 and "permission denied" in detail.lower():
                raise OSError(f"{node} SSH 认证失败 (255)，目标 {conn['destination']}，"
                              f"私钥 {key or '由 OpenSSH 选择'}。请核对账号、密钥及 ssh-agent。\n{detail}")
            raise OSError(f"{node} SSH 返回 {p.returncode}，{detail}")
        try:
            result = json.loads(p.stdout)
        except ValueError as exc:
            raise OSError(f"{node} 响应无效，请检查登录脚本是否向 stdout 打印内容") from exc
        if "error" in result:
            raise ValueError(result["error"])
        return result
