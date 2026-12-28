"""Run one kvcache-replay process per session-concurrency level on the GPU host."""
import json
import os
import subprocess
from pathlib import Path

from .cluster import require, write


def validate(c, case):
    require(c.driver == c.server, "轨迹回放必须在 vLLM 本机执行")
    require(c.mode["forced"] and c.store_enabled, "forced 回放需要 force processor 和 KV connector")
    require(case["warmup"] == 0, "复现不额外发送预热请求")
    require(case["context_length"] == 30000, "回放上下文必须与 vLLM 的 30000 一致")
    for key in ("seed", "min_task_context_tokens", "measure_min_prompt_tokens"):
        require(type(case[key]) is int and case[key] >= 0, f"无效的 {key}")
    require(case["min_task_context_tokens"] <= case["context_length"], "任务最小上下文过长")
    require(bool(case["manifest"]), "缺少回放 manifest")


def paths(c, case):
    root = Path(c.cfg["replay_root"])
    return (root / ".venv/bin/kvcache-replay", root / case["manifest"],
            Path(c.cfg["share"]) / c.cfg["model"])


def precheck(c, case):
    validate(c, case)
    exe, manifest, tokenizer = paths(c, case)
    require(exe.is_file() and os.access(exe, os.X_OK), f"缺少可执行文件 {exe}")
    require(manifest.is_file() and manifest.stat().st_size, f"清单缺失或为空 {manifest}")
    require(tokenizer.is_dir(), f"缺少 tokenizer 目录 {tokenizer}")


def artifacts(case, n, folder):
    suffix = f"swe-bench-n{case['count']}-c{n}"
    return {key: folder / f"{key}-{suffix}.{ext}" for key, ext in
            (("requests", "jsonl"), ("summary", "json"), ("selection", "json"))}


def command(c, case, n, folder):
    exe, manifest, tokenizer = paths(c, case)
    files = artifacts(case, n, folder)
    return [str(exe), "--manifest", str(manifest), "--tokenizer", str(tokenizer),
            "--model", c.cfg["model"], "--context-length", str(case["context_length"]),
            "--min-task-context-tokens", str(case["min_task_context_tokens"]),
            "--num-tasks", str(case["count"]), "--seed", str(case["seed"]),
            "--session-concurrency", str(n),
            "--measure-min-prompt-tokens", str(case["measure_min_prompt_tokens"]),
            "--output-mode", "forced", "--endpoints", f"http://127.0.0.1:{c.ports['vllm']}",
            "--api-key", "<VLLM_API_KEY>", "--results", str(files["requests"]),
            "--summary", str(files["summary"]), "--selection-out", str(files["selection"])]


def execute(c, case, n, folder):
    argv = command(c, case, n, folder)
    write(folder / "replay-command.json", argv)
    argv[argv.index("--api-key") + 1] = os.environ["VLLM_API_KEY"]
    venv = Path(c.cfg["replay_root"]) / ".venv"
    env = dict(os.environ, VIRTUAL_ENV=str(venv), PATH=f"{venv}/bin:{os.environ['PATH']}",
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost", PYTHONDONTWRITEBYTECODE="1")
    env.pop("GF_SECURITY_ADMIN_PASSWORD", None)
    try:
        with (folder / "replay.log").open("wb") as log:
            p = subprocess.run(argv, cwd=folder, env=env, timeout=case["timeout_s"],
                               stdout=log, stderr=subprocess.STDOUT)
    except subprocess.TimeoutExpired:
        raise TimeoutError("回放超时，详见 replay.log") from None
    require(p.returncode == 0, f"回放 exit={p.returncode}，详见 replay.log")


def check_results(case, n, folder):
    files = artifacts(case, n, folder)
    for key in ("selection", "summary"):
        data = json.loads(files[key].read_text())
        require(isinstance(data, (dict, list)) and data, f"{key} 为空或格式错误")
        if isinstance(data, dict):
            for field in ("num_failed_requests", "failed_requests", "num_errors"):
                require(data.get(field) in (None, 0, [], "0"), f"{key} 报告 {field}")
    count = 0
    with files["requests"].open() as requests:
        for line in requests:
            if not line.strip():
                continue
            row = json.loads(line)
            count += 1
            require(isinstance(row, dict) and row and not row.get("error")
                    and row.get("success") is not False, f"回放请求记录 {count} 异常")
    require(count, "请求明细为空")
    return count
