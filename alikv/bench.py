"""mp-yh style warm-up, concurrency sweep, task journal and time-aligned metrics."""
from __future__ import annotations

import csv
import json
import math
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import monitor, nof, replay
from .cluster import http, local_ip, require, token, wait, write
from .deploy import docker


def validate(case):
    require(case["suite"] in ("prefix", "terminal", "swebench", "replay"), "未知用例")
    keys = ["count", "timeout_s"]
    if case["suite"] == "prefix":
        keys += ["prefix_repeats", "max_tokens"]
    require(all(type(case[k]) is int and case[k] > 0 for k in keys), "用例参数必须为正整数")
    require(type(case["warmup"]) is int and case["warmup"] >= 0, "warmup 参数错误")
    levels = case["concurrency"]
    require(isinstance(levels, list) and levels
            and all(type(n) is int and 0 < n <= case["count"] for n in levels)
            and len(set(levels)) == len(levels), "并发度须唯一且在 1..count 之间")


def completion(c, prompt, max_tokens, timeout):
    data = http(c.url("vllm", "/v1/completions"),
                {"prompt": prompt, "model": c.cfg["model"], "temperature": 0, "max_tokens": max_tokens},
                token(), timeout)
    require(data["choices"] and data["usage"]["completion_tokens"] > 0, "空推理结果")
    return {k: data["usage"][k] for k in ("prompt_tokens", "completion_tokens")}


class Harbor:
    def __init__(self, c, case, folder):
        import yaml

        h = c.cfg["harbor"]
        suite = h[case["suite"]]
        root, code, venv = Path(suite["root"]), Path(h["code"]), Path(h["venv"])
        self.binary = venv / "bin/harbor"
        require(self.binary.is_file(), f"缺少 {self.binary}")
        self.env = dict(os.environ, PYTHONPATH=str(code), PYTHONDONTWRITEBYTECODE="1",
                        VIRTUAL_ENV=str(venv), PATH=f"{venv}/bin:{os.environ['PATH']}",
                        DOCKER_HOST="unix:///var/run/docker.sock")
        self.env.pop("DOCKER_CONTEXT", None)
        self.env.pop("GF_SECURITY_ADMIN_PASSWORD", None)
        self.folder, self.timeout = folder, case["timeout_s"]
        lines = (root / suite["list"]).read_text().splitlines()
        names = [v.strip() for v in lines if v.strip()][:case["count"]]
        require(len(names) == case["count"], "任务清单不足")
        self.tasks = []
        for name in names:
            require(re.fullmatch(r"[\w.-]+", name) and name not in (".", ".."), "非法任务名")
            task = root / "tasks" / name
            match = re.search(r'''(?m)^\s*docker_image\s*=\s*["']([^"']+)["']''',
                              (task / "task.toml").read_text())
            require(match, f"{task} 缺少 docker_image")
            docker("image", "inspect", "--format", "{{.Id}}", match.group(1))
            self.tasks.append(task)
        write(folder / "tasks.json", [str(t) for t in self.tasks])
        cfg = yaml.safe_load((code / h["config"]).read_text())
        require(len(cfg["agents"]) == 1, "期望单个 Harbor agent")
        agent = cfg["agents"][0]
        provider = agent["kwargs"]["opencode_config"]["provider"]["vllm"]
        require(c.cfg["model"] in provider["models"], "Harbor 模型配置缺失")
        require(Path(agent["kwargs"]["host_binary"]).is_file(), "缺少 opencode 可执行文件")
        agent["model_name"] = "vllm/" + c.cfg["model"]
        agent["env"]["VLLM_API_KEY"] = os.environ["VLLM_API_KEY"]
        for key in ("NO_PROXY", "no_proxy"):
            agent["env"][key] = agent["env"].get(key, "") + "," + c.ip
        provider["options"].update(baseURL=c.url("vllm", "/v1"), apiKey="{env:VLLM_API_KEY}")
        cfg["jobs_dir"] = str(folder / "jobs")
        self.config = folder / ".runtime.yaml"
        with open(self.config, "x", opener=lambda f, flags: os.open(f, flags, 0o600)) as out:
            yaml.safe_dump(cfg, out)

    def task(self, index):
        path = self.tasks[index]
        job = f"ali-{time.time_ns()}-{index}"
        cmd = [str(self.binary), "run", "-c", str(self.config), "-p", str(path), "--job-name", job]
        with (self.folder / f"task-{index}.log").open("wb") as log:
            p = subprocess.run(cmd, cwd=self.folder, env=self.env, stdout=log,
                               stderr=subprocess.STDOUT, timeout=self.timeout)
        require(p.returncode == 0, f"{path.name} exit={p.returncode}")
        result = self.folder / "jobs" / job / "result.json"
        data = json.loads(result.read_text())
        require(not data.get("stats", {}).get("n_errors", 0), f"{path.name} Harbor 报错")
        return {"task": path.name, "job": job}


def measure(fn, index):
    start = time.monotonic()
    try:
        result = dict(fn(index), ok=True)
    except Exception as e:
        result = {"ok": False, "error": str(e)}
    return dict(result, index=index, elapsed_s=time.monotonic() - start)


def capture_layout(c, path, phase):
    if c.nof and c.mode["vsegment"]:
        segments = http(c.url("cvm", "/segment_view"))["segments"]
        views = http(c.url("metrics", "/vsegment/layouts"))
        write(path / f"vsegment-{phase}.json", {
            "segments": segments, "views": views,
            "volumes_by_distinct_host_count": nof.layout_coverage(segments, views),
        })


def batch(c, case, n, path):
    path.mkdir()
    summary = {"suite": case["suite"], "concurrency": n, "count": case["count"],
               "success": 0, "errors": []}
    harbor = None
    try:
        if case["suite"] not in ("prefix", "replay"):
            harbor = Harbor(c, case, path)
        c.health()
        for i in range(case["warmup"]):
            completion(c, f"Warm up {i}. Return 1.", 4, case["timeout_s"])
        if harbor:
            task = harbor.task
        elif case["suite"] == "prefix":
            prefix = f"Run {c.tag} level {n}. " + "A shared cache prefix. " * case["prefix_repeats"]

            def task(i):
                return completion(c, prefix + f" Question {i}: count to 100.",
                                  case["max_tokens"], case["timeout_s"])

        capture_layout(c, path, "before")
        before = monitor.snapshot(c)
        summary["start"] = time.time()
        started = time.monotonic()
        latencies = []
        generated = 0
        if case["suite"] == "replay":
            # kvcache-replay owns the session pool and the task selection.
            replay.execute(c, case, n, path)
        else:
            with (path / "results.jsonl").open("w") as out, ThreadPoolExecutor(n) as pool:
                futures = [pool.submit(measure, task, i) for i in range(case["count"])]
                for future in as_completed(futures):
                    row = future.result()
                    print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
                    if row["ok"]:
                        summary["success"] += 1
                        latencies.append(row["elapsed_s"])
                        generated += row.get("completion_tokens", 0)
        summary["end"] = time.time()
        summary["seconds"] = time.monotonic() - started
        if case["suite"] == "replay":
            summary.pop("success")
            summary["request_records"] = replay.check_results(case, n, path)
        else:
            summary["success_per_s"] = summary["success"] / summary["seconds"]
        if case["suite"] == "prefix":
            summary["generated_tokens_s"] = generated / summary["seconds"]
        if c.store_enabled:
            after = monitor.snapshot(c)
            capture_layout(c, path, "after")
            if c.nof:
                gauge = monitor.allocation_metric(c)
                value = after.get(gauge)
                require(value is not None and math.isfinite(value), f"缺少 {gauge}")
                summary["nof_allocated_bytes"] = value
                before_counters = {k: v for k, v in before.items() if k != gauge}
                summary["mc_activity"], delta = monitor.activity(before_counters, after)
            else:
                summary["mc_activity"], delta = monitor.activity(before, after)
            write(path / "counters.json", dict(before=before, after=after, delta=delta))
            if c.nof:
                require(summary["nof_allocated_bytes"] > 0, "回放结束后未观察到 NoF 分配")
                require(summary["mc_activity"] == "requests_observed", "本轮未观察到 Master 请求增量")
        if latencies:
            latencies.sort()
            for q in (50, 95, 99):
                summary[f"p{q}_s"] = latencies[math.ceil(len(latencies) * q / 100) - 1]
        if case["suite"] != "replay":
            require(summary["success"] == case["count"], "存在失败任务，详见 results.jsonl")
        c.health()
    except Exception as e:
        summary["errors"].append(str(e))
    finally:
        if harbor:
            harbor.config.unlink(missing_ok=True)
        if "start" in summary:
            summary.setdefault("end", time.time())
            summary.setdefault("seconds", summary["end"] - summary["start"])
            write(path / "summary.json", summary)
            try:
                report = monitor.export(c, path, summary["start"], summary["end"])
                summary["errors"].extend(report["errors"])
                summary["missing_metrics"] = report["missing"]
                summary["grafana"] = report["grafana"]
            except Exception as e:
                summary["errors"].append(f"采集失败 {e}")
        write(path / "summary.json", summary)
    return summary


def run(c, case, label):
    import fcntl

    validate(case)
    if c.nof:
        require(c.nof["bdev"] == "nvme", "Null 禁止压测")
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", label), "无效批次名")
    local_ip(c.nodes[c.driver])
    token()
    if case["suite"] == "replay":
        replay.precheck(c, case)
    root = c.run / "benchmark"
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise RuntimeError(f"{c.tag} 已有压测运行中") from e
        sweep(c, case, root / label)


def sweep(c, case, folder):
    folder.mkdir(parents=True, mode=0o700)
    write(folder / "case.json", case)
    write(folder / "cluster.json", c.cfg)
    write(folder / "labels.json", c.labels)
    wait(c.health, c.cfg["timeout_s"])
    with (folder / "summary.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, ["suite", "concurrency", "count", "success", "seconds",
                                      "request_records", "nof_allocated_bytes", "success_per_s", "generated_tokens_s", "mc_activity",
                                      "p50_s", "p95_s", "p99_s", "errors", "missing_metrics", "grafana"])
        writer.writeheader()
        for n in case["concurrency"]:
            print(f"{folder.name} 并发 {n}", flush=True)
            row = batch(c, case, n, folder / f"c{n}")
            writer.writerow({k: row.get(k) for k in writer.fieldnames})
            out.flush()
            print(json.dumps(row, ensure_ascii=False))
            require(not row["errors"], f"批次失败，保留现场 {folder}")
    print("结果", folder)
