"""Execute one fixed Linux task and publish progress until the child exits."""
import csv
import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryFile

from alikv.cluster import ROOT, require, write
from alikv.deploy import Deployment, docker
from .profile import ACTIONS, IMAGE_ACTIONS, load_config, profile


class Worker:
    def __init__(self, base, node, env, output):
        self.base, self.node, self.env, self.output = base, node, env, output
        self.job = None

    def clean(self, text):
        for value in self.env.values():
            if value:
                text = text.replace(value, "[hidden]")
        return text

    def logs(self, c):
        deployment = Deployment(c, self.node)
        deployment.load()
        lines = []
        for role, cid in deployment.ids.items():
            deployment.inspect(role)
            # Docker writes container stderr to the CLI stderr as well.
            with TemporaryFile() as stream:
                docker("logs", "--tail", "30", cid, log=stream)
                stream.seek(0)
                lines.append(role + "\n" + stream.read().decode("utf8", "replace")[-6000:])
        return self.clean("\n".join(lines))

    def call(self, req):
        if req["op"] == "cancel":
            require(self.job and self.job["action"] == "run", "只允许取消回放")
            proc = self.job["proc"]
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
            return self.report()
        require(req["op"] == "submit" and req["action"] in ACTIONS, "不支持的操作")
        request_id = req["request_id"]
        action, opts = req["action"], req["options"]
        c = profile(self.base, opts, self.output)
        require(c.labels["config_id"] == req["config_id"], "配置版本不同，请检查各节点的 cluster.json")
        require(c.roles(self.node), "本机不参与该场景")
        if action in IMAGE_ACTIONS:
            require(self.node == c.server, "只能在 vLLM 节点准备镜像")
        if action == "logs":
            return dict(done=True, ok=True, log=self.logs(c))
        if self.job:
            require(self.job["proc"].poll() is not None, "本机还有任务执行中")
        path = c.run / "agent" / self.node
        path.mkdir(parents=True, exist_ok=True)
        receipt = path / "checked.json"
        if action in ("precheck", *IMAGE_ACTIONS):
            write(receipt, {})
        if action == "start":
            checked = load_config(receipt)
            require(checked.get("labels") == c.labels and checked["ticket"] == req.get("ticket"),
                    "需要本轮预检成功的凭据")
            require(load_config(Deployment(c, self.node).image_receipt) == checked["images"],
                    "镜像清单已变化，请重新预检")
            if self.node in c.stores:
                selection = load_config(c.run / "precheck" / (self.node + ".json"))
                require(selection == {"labels": c.labels, "bdfs": checked["bdfs"]}, "预检盘清单已变化")
            write(receipt, {})
        if action in ("run", "status", "health", "collect", "stop"):
            if action == "stop" and not (c.run / self.node).exists():
                return dict(done=True, ok=True, log="本机未创建部署目录")
            d = Deployment(c, self.node)
            d.load()
            if action == "run":
                require(self.node == c.driver and "vllm" in d.ids and d.inspect("vllm") == "running",
                        "仅可在本轮运行 vLLM 的节点回放")
        config = path / "cluster.json"
        write(config, c.cfg)
        task = secrets.token_hex(12)
        logfile = path / (task + ".log")
        cmd = [sys.executable, "-u", "-X", "utf8", str(ROOT / "ali_bench.py"), action,
               "-c", str(config), "--scenario", c.scenario, "--node", self.node,
               "--tag", c.tag, "--output", str(self.output)]
        if action in IMAGE_ACTIONS:
            cmd = [sys.executable, "-u", "-X", "utf8", str(ROOT / "images/prepare.py")]
            if action == "build_images":
                cmd.append("--build")
        if action == "run":
            require(not (c.run / "benchmark" / opts["batch"]).exists(), "此批次已有输出，请换一个批次名")
            cmd += ["--batch", opts["batch"], "--count", str(opts["count"]),
                    "--concurrency", *map(str, opts["concurrency"])]
        with logfile.open("xb") as log:
            proc = subprocess.Popen(cmd, cwd=ROOT, env={**os.environ, **self.env},
                                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    start_new_session=True)
        self.job = dict(id=task, request_id=request_id, action=action,
                        proc=proc, log=logfile, c=c, batch=opts["batch"])
        return self.report()

    def report(self):
        job = self.job
        if "final" in job:
            return job["final"]
        c, path = job["c"], job["log"]
        code = job["proc"].poll()
        with path.open("rb") as log:
            log.seek(max(0, path.stat().st_size - 16000))
            text = log.read().decode("utf8", "replace")
        result = dict(id=job["id"], done=code is not None, ok=code == 0, log=self.clean(text))
        if code is None:
            return result
        if code == 0 and job["action"] == "precheck":
            bdfs = []
            if self.node in c.stores:
                selected = load_config(c.run / "precheck" / (self.node + ".json"))
                require(selected["labels"] == c.labels, "选盘配置不一致")
                bdfs = selected["bdfs"]
                require(len(bdfs) == c.mode["disks_per_target"], "预检盘数不一致")
            images = load_config(Deployment(c, self.node).image_receipt)
            require(images["labels"] == c.labels, "镜像清单与本轮配置不一致")
            result.update(ticket=secrets.token_hex(16), bdfs=bdfs, images=images)
            write(path.parent / "checked.json", dict(labels=c.labels, ticket=result["ticket"], bdfs=bdfs, images=images))
        if job["action"] == "run":
            summary = c.run / "benchmark" / job["batch"] / "summary.csv"
            if summary.is_file():
                with summary.open(encoding="utf8") as f:
                    result["results"] = list(csv.DictReader(f))
        job["final"] = result
        return result


def execute(job):
    data = load_config(job / "request.json")
    env = {key: os.environ[key] for key in ("VLLM_API_KEY", "GF_SECURITY_ADMIN_PASSWORD") if key in os.environ}
    worker = Worker(data["base"], data["node"], env, job.parents[1] / "outputs")
    result = job / "result.json"
    try:
        state = worker.call(data["request"])
        previous = None
        while not state["done"]:
            if state != previous:
                write(result, state)
                previous = state
            time.sleep(1)
            state = worker.call({"op": "cancel"}) if (job / "cancel").exists() else worker.report()
    except Exception as exc:
        state = dict(done=True, ok=False, log=worker.clean(str(exc) or type(exc).__name__))
    write(result, state)


if __name__ == "__main__":
    execute(Path(sys.argv[1]))
