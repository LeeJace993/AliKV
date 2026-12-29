#!/usr/bin/env python3
"""AliKV node-local deployment and benchmark CLI."""
from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

from alikv import bench, monitor, nof, replay, services
from alikv.cluster import Cluster, ROOT, local_ip, require, write
from alikv.deploy import Deployment

SERVICE = ["ui", "render", "precheck", "start", "status", "health", "collect", "stop"]
BENCH = ["run", "export"]


def main(actions=None):
    console_mode = sys.argv[1:2] == ["webui"] or (sys.argv[1:2] == ["ui"] and
                   not any(arg.split("=")[0] == "--scenario" for arg in sys.argv[2:]))
    if console_mode and actions != BENCH:
        from webui.backend.main import main as console
        return console(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__, epilog="集中控制台  python ali_bench.py webui --port 8310")
    parser.add_argument("action", choices=["plan"] + (actions or SERVICE + BENCH + ["all"]))
    parser.add_argument("-c", "--config", type=Path, default=ROOT / "Services-Deployment-ali/cluster.json")
    parser.add_argument("--scenario", choices=["hbm", "dram", "ssd", "official-dram", "dram-v8", "nof-2node", "nof-vsegment-4node"], default="dram")
    parser.add_argument("--tag", help="同轮所有节点共用，实际执行必填")
    parser.add_argument("--node", help="本机节点名，实际部署必填")
    parser.add_argument("--output", type=Path, default=ROOT / "outputs")
    parser.add_argument("--case", type=Path)
    parser.add_argument("--suite", choices=["prefix", "terminal", "swebench", "replay"])
    parser.add_argument("--batch", help="压测批次名，默认与 suite 同名")
    parser.add_argument("--count", type=int)
    parser.add_argument("--concurrency", type=int, nargs="+")
    parser.add_argument("--warmup", type=int)
    parser.add_argument("--dry-run", action="store_true", help="只在本地打印计划")
    parser.add_argument("--from", type=float, dest="start", help="Unix 秒")
    parser.add_argument("--to", type=float, dest="end", help="Unix 秒")
    a = parser.parse_args()
    preview = a.dry_run or a.action == "plan"
    if a.action == "ui" and not a.scenario.startswith("nof-"):
        parser.error("ui 请指定 --scenario nof-2node 或 nof-vsegment-4node")
    if not preview and not a.tag and a.action != "ui":
        parser.error("请指定 --tag")
    try:
        c = Cluster(json.loads(a.config.read_text()), a.scenario, a.tag or "preview", a.output)
        if a.action == "ui":
            target = a.output.resolve() / (c.scenario + ".html")
            if not preview:
                template = (nof.SCRIPTS / "configure.html").read_text(encoding="utf8")
                cfg = json.dumps(c.cfg, ensure_ascii=True).replace("<", r"\u003c")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(template.replace("__SCENARIO__", c.scenario).replace("__CONFIG__", cfg),
                                  encoding="utf8")
            print("浏览器打开", target.as_uri())
            return 0
        if c.nof:
            if preview or a.action == "render":
                try:
                    nof.validate_disks(c)
                except ValueError as exc:
                    print("预览，实跑前需处理", exc, file=sys.stderr)
            elif a.action in ("all", "run"):
                require(c.nof["bdev"] == "nvme", "Null 仅允许部署验证，禁止压测")
                nof.validate_disks(c)
        if a.node:
            require(a.node in c.nodes, "未知节点")
        if a.action in ("run", "plan", "all", "render", "precheck"):
            require(not (a.case and a.suite), "--case 和 --suite 二选一")
            suite = a.suite or c.suite
            filename = "smoke" if suite == "prefix" else suite
            case = json.loads((a.case or ROOT / "mp-yh_ali/configs" / (filename + ".json")).read_text())
            for key in ("count", "concurrency", "warmup"):
                if getattr(a, key) is not None:
                    case[key] = getattr(a, key)
            bench.validate(case)

            label = a.batch or case["suite"]
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", label), "无效批次名")
            replay_commands = {}
            if case["suite"] == "replay":
                replay.validate(c, case)
                for n in case["concurrency"]:
                    folder = c.run / "benchmark" / label / f"c{n}"
                    replay_commands[n] = replay.command(c, case, n, folder)
                if not preview and not c.nof and a.action in ("precheck", "all") and a.node == c.driver:
                    replay.precheck(c, case)

        if a.action == "render":
            path = c.run / "render"
            if not preview:
                path.mkdir(parents=True)
                if replay_commands:
                    write(path / "replay.json", replay_commands)
                for filename, data in services.files(c).items():
                    write(path / filename, data)
                for node in c.nodes:
                    if c.roles(node):
                        write(path / f"{node}.json", Deployment(c, node).plan())
            print("离线配置", path)
            return 0
        if a.action in BENCH:
            require(not a.node or a.node == c.driver, f"压测节点应为 {c.driver}")
        if a.action == "export":
            require(a.start and a.end and 0 < a.start < a.end, "需要 --from 和 --to，单位 Unix 秒")
            path = c.run / "exports" / f"{a.start}-{a.end}"
            if preview:
                print("导出", path, monitor.queries(c))
            else:
                local_ip(c.nodes[c.driver])
                path.mkdir(parents=True)
                report = monitor.export(c, path, a.start, a.end)
                require(not report["errors"], str(report["errors"]))
            return 0

        if preview:
            print("AliKV", c.labels, "targets", c.targets)
            if actions != BENCH and a.action != "run":
                for node in ([a.node] if a.node else c.nodes):
                    if not c.roles(node):
                        continue
                    print(node, c.nodes[node], a.action)
                    if a.action in ("plan", "all", "start"):
                        for cmd in Deployment(c, node).plan().values():
                            print(shlex.join(cmd))
                    else:
                        print(c.roles(node))
                if a.action in ("plan", "all", "start"):
                    print("生成配置", list(services.files(c)))
            if a.action in ("run", "plan", "all") and actions != SERVICE:
                print(c.driver, "压测", json.dumps(case, ensure_ascii=False))
                for cmd in replay_commands.values():
                    print(shlex.join(cmd))
            return 0

        if a.action in SERVICE or a.action == "all":
            require(a.node, "请用 --node 指定本机")
            if a.action != "all" or c.roles(a.node):
                Deployment(c, a.node).execute("start" if a.action == "all" else a.action)
            else:
                require(a.node == c.driver, "本机无任务")
        if a.action == "run" or (a.action == "all" and a.node == c.driver):
            bench.run(c, case, label)
        return 0
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, ImportError, subprocess.TimeoutExpired) as exc:
        print("失败，保留现场", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
