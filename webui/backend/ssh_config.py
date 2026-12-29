"""Read Service-Deployment style SSH settings on the management PC only."""
import ipaddress
import json
import math
import re
from pathlib import Path

from alikv.cluster import ROOT, require

FIELDS = {"username", "port", "private_key", "connect_timeout", "sudo"}


def default_settings():
    local = ROOT / "settings.local.json"
    return local if local.is_file() else ROOT / "settings.json"


def connections(nodes, path=None, *, user=None, port=None, identity=None, sudo=None, aliases=False):
    defaults, overrides = {}, {}
    if path:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        require(isinstance(config, dict) and config.keys() <= {"defaults", "nodes"},
                "SSH 配置需要 defaults 和 nodes，请勿将业务配置传给 --ssh-config")
        defaults = config.get("defaults", {})
        require(isinstance(defaults, dict) and defaults.keys() <= FIELDS, "SSH defaults 字段无效")
        require(isinstance(config.get("nodes", []), list), "SSH nodes 需要节点列表")
        for row in config.get("nodes", []):
            require(isinstance(row, dict) and row.keys() <= FIELDS | {"name", "ip"}, "SSH 节点字段无效")
            name = row.get("name")
            require(isinstance(name, str) and name in nodes and name not in overrides,
                    f"SSH 节点未知或重复 {name}")
            require(row.get("ip") == nodes[name], f"{name} 的 SSH IP 与业务配置不一致，请核对后再启动")
            overrides[name] = {k: v for k, v in row.items() if k in FIELDS and v is not None}

    cli = dict(username=user, port=port, private_key=str(identity) if identity else None, sudo=sudo)
    resolved = {}
    for node, ip in nodes.items():
        require(re.fullmatch("node[1-4]", node), "节点名无效")
        host = node if aliases else str(ipaddress.IPv4Address(ip))
        opts = {**defaults, **overrides.get(node, {}), **{k: v for k, v in cli.items() if v is not None}}
        login, number = opts.get("username"), opts.get("port")
        timeout, elevate = opts.get("connect_timeout", 10), opts.get("sudo", False)
        key = opts.get("private_key")
        require(login is None or isinstance(login, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]*", login),
                f"{node} SSH 用户名无效")
        require(number is None or type(number) is int and 0 < number < 65536, f"{node} SSH 端口无效")
        require(type(timeout) in (int, float) and 0 < timeout <= 120, f"{node} connect_timeout 应在 0 到 120 秒之间")
        require(type(elevate) is bool, f"{node} sudo 必须为 true 或 false")
        require(key is None or isinstance(key, str) and "\n" not in key and "\r" not in key and "\0" not in key,
                f"{node} private_key 只接受本机文件路径")
        if key:
            key = Path(key).expanduser()
            if path and not identity and not key.is_absolute():
                key = path.parent / key
            key = str(key.resolve())
        resolved[node] = dict(destination=f"{login}@{host}" if login else host, port=number,
                              private_key=key, connect_timeout=math.ceil(timeout), sudo=elevate)
    return resolved
