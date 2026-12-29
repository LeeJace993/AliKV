"""Controller-side OpenSSH client. Only trusted local settings affect the command line."""
import ipaddress
import json
import os
import re
import secrets
import shlex
import subprocess
import threading
from pathlib import Path

from alikv.cluster import ROOT, require


def runtime_sources():
    paths = ["ali_bench.py", "mp-yh_ali/configs/replay.json", "webui/__init__.py",
             "webui/backend/__init__.py", "webui/backend/node.py", "webui/backend/profile.py"]
    paths.extend(f"alikv/{module}.py" for module in
                 ("__init__", "bench", "cluster", "deploy", "monitor", "nof", "replay", "services"))
    paths.extend("Services-Deployment-ali/nof/" + script for script in (
        "disks.py", "entry.sh", "nof_aux_affinity.py", "nof_cpu_isolation.py", "nof_iobuf_profile.py",
        "nof_nvme_cleanup.py", "patch_takeover.sh", "target.sh", "urma.sh"))
    # read_text normalizes CRLF from Git for Windows, including the mounted shell scripts.
    return {name: (ROOT / name).read_text(encoding="utf8") for name in paths}


class Transport:
    def __init__(self, cfg, folder, *, ssh="ssh", user=None, port=None, identity=None,
                 aliases=False, sudo=False):
        self.base, self.folder, self.sudo = cfg, folder, sudo
        self.destinations = {}
        if user:
            require(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]*", user), "SSH 用户名无效")
        for node, ip in cfg["nodes"].items():
            require(re.fullmatch("node[1-4]", node), "节点名无效")
            host = node if aliases else str(ipaddress.IPv4Address(ip))
            self.destinations[node] = f"{user}@{host}" if user else host
        self.argv = [ssh, "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                     "-o", "ConnectTimeout=10", "-o", "ClearAllForwardings=yes"]
        if port is not None:
            require(0 < port < 65536, "SSH 端口无效")
            self.argv += ["-p", str(port)]
        if identity:
            require(identity.expanduser().is_file(), "本机 SSH 私钥不存在")
            self.argv += ["-i", str(identity.expanduser().resolve()), "-o", "IdentitiesOnly=yes"]
        bootstrap = Path(__file__).with_name("remote.py").read_text(encoding="utf8")
        self.command = ("sudo -n -H " if sudo else "") + "python3 -I -X utf8 -c " + shlex.quote(bootstrap)
        self.sources = runtime_sources()
        self.lock = threading.Lock()

    def credentials(self):
        path = self.folder / "credentials.json"
        if not path.exists():
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
                json.dump(dict(VLLM_API_KEY=secrets.token_urlsafe(32),
                               GF_SECURITY_ADMIN_PASSWORD=secrets.token_urlsafe(24)), f)
        return json.loads(path.read_text(encoding="utf8"))

    def __call__(self, node, req):
        data = dict(node=node, ip=self.base["nodes"][node], request=req)
        if req["op"] == "submit":
            with self.lock:
                env = self.credentials()
            if node != self.base["server"]:
                env.pop("GF_SECURITY_ADMIN_PASSWORD")
            data.update(sources=self.sources, base=self.base, env=env)
        try:
            p = subprocess.run([*self.argv, self.destinations[node], self.command],
                               input=json.dumps(data).encode(), capture_output=True, timeout=35)
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"{node} 连接超时，请检查免密登录和网络") from exc
        except FileNotFoundError as exc:
            raise ValueError("找不到 OpenSSH，请通过 --ssh 指定 ssh.exe") from exc
        if p.returncode:
            detail = p.stderr.decode("utf8", "replace").strip()[-1500:]
            raise OSError(f"{node} SSH 返回 {p.returncode}，{detail}")
        try:
            result = json.loads(p.stdout)
        except ValueError as exc:
            raise OSError(f"{node} 响应无效，请检查登录脚本是否向 stdout 打印内容") from exc
        if "error" in result:
            raise ValueError(result["error"])
        return result
