#!/usr/bin/env python3
"""Check local Ali image inputs on node1. Only --build creates Docker images."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
DEPLOY = HERE.parent / "Services-Deployment-ali"
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]


def inspect(ref):
    result = subprocess.run([*DOCKER, "image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", ref],
                            capture_output=True, text=True, check=True)
    image, platform = result.stdout.strip().split()
    if platform != "linux/arm64":
        raise ValueError(f"{ref} 架构不符 {platform}")
    print(ref, image, platform, flush=True)
    return image


def context(folder, etcd, wheel, trace):
    for src in [HERE / "Dockerfile", *HERE.glob("*.sh"), DEPLOY / "nof/patch_takeover.sh"]:
        (folder / src.name).write_text(src.read_text(encoding="utf8"), encoding="utf8", newline="\n")
    shutil.copyfile(etcd, folder / "etcd")
    (folder / "etcd").chmod(0o755)
    extra = folder / "extra"
    extra.mkdir()
    (extra / ".keep").touch()
    if wheel:
        if not wheel.match("mooncake_transfer_engine-*.whl"):
            raise ValueError("--wheel 需要 mooncake_transfer_engine-*.whl")
        shutil.copyfile(wheel, extra / wheel.name)
    if trace:
        if not trace.is_dir() or not (trace / "force_tokens.py").is_file():
            raise ValueError("--trace-dir 请指定包含 force_tokens.py 的 kvcache_trace 包目录")
        for path in trace.rglob("*.py"):
            dst = extra / "kvcache_trace" / path.relative_to(trace)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dst)


def main(argv=None):
    cfg = json.loads((DEPLOY / "cluster.json").read_text(encoding="utf8"))["nof"]
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--build", action="store_true")
    p.add_argument("--wheel", type=Path)
    p.add_argument("--trace-dir", type=Path)
    p.add_argument("--runtime-base", default=cfg["runtime_base"])
    p.add_argument("--vllm-base", default=cfg["vllm_base"])
    p.add_argument("--etcd", default=shutil.which("etcd"))
    args = p.parse_args(argv)
    try:
        source = inspect(args.runtime_base)
        vllm = inspect(args.vllm_base)
        if args.vllm_base == cfg["vllm_base"] and not vllm.startswith("sha256:c7e15d3d"):
            raise ValueError("codeagent-vllm 基础镜像与现场报告不一致，请核对版本")
        if not args.etcd or not Path(args.etcd).is_file():
            raise ValueError("需要指定 node1 的 etcd 可执行文件 --etcd 路径")
        print("etcd", args.etcd)
        if not args.build:
            print("只检查了宿主机输入。未构建、未检查镜像内部，确认后加 --build。")
            return 0
        tags = {role: cfg[role + "_image"] for role in ("runtime", "vllm")}
        existing = subprocess.check_output([*DOCKER, "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"],
                                           text=True).splitlines()
        for tag in tags.values():
            if tag in existing:
                raise ValueError(f"{tag} 已存在。请核对后在业务配置中为新构建指定新标签")
        with tempfile.TemporaryDirectory(prefix="alikv-build-") as tmp:
            context(Path(tmp), args.etcd, args.wheel, args.trace_dir)
            inputs = ["--build-arg", f"RUNTIME_BASE={args.runtime_base}",
                      "--build-arg", f"VLLM_BASE={args.vllm_base}", "--build-arg", f"SOURCE_ID={source}"]
            # Validate the wheel and vLLM layer before publishing either final tag.
            for role in ("vllm", "runtime"):
                subprocess.run([*DOCKER, "build", "--pull=false", "--network=none", *inputs,
                                "--target", role, "-t", tags[role], tmp], check=True)
                inspect(tags[role])
        print("node1 保留 vLLM 镜像。将以下 runtime 镜像分发至 node3 并核对 ID", tags["runtime"])
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        print(getattr(exc, "stderr", None) or exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
