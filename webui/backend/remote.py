"""One Linux request over stdin/stdout. No listening ports or persistent service."""
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def revision(root, sources):
    digest = hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
    dest = root / digest
    if not dest.exists():
        temp = Path(tempfile.mkdtemp(dir=root))
        for name, contents in sources.items():
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError("Invalid source path")
            path = temp / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents, encoding="utf8")
            if path.suffix == ".sh":
                path.chmod(0o700)
        temp.rename(dest)
    return dest


def locked(file):
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True


def image_inventory():
    fmt = '{{.Repository}}:{{.Tag}} {{.ID}} {{.Label "org.alikv.nof.role"}}'
    output = subprocess.check_output(["docker", "--host", "unix:///var/run/docker.sock",
                                      "image", "ls", "--no-trunc", "--format", fmt],
                                     text=True, timeout=15)
    images = {}
    for row in output.splitlines():
        parts = row.split()
        if len(parts) < 2 or "<none>" in parts[0]:
            continue
        ref, image = parts[:2]
        role = parts[2] if len(parts) > 2 and parts[2] in ("runtime", "vllm") else ""
        if role or re.search("alikv|mooncake|vllm|prometheus|grafana|spdk|etcd", ref, re.I):
            images[ref] = dict(id=image.removeprefix("sha256:"), role=role)
    return images


def dispatch(data, workspace):
    node, req = data["node"], data["request"]
    if not re.fullmatch("node[1-4]", node) or sys.version_info < (3, 10):
        raise ValueError("Expected node1..node4 and Linux Python 3.10+")
    ip = ipaddress.IPv4Address(data["ip"])
    if ip.is_unspecified:
        raise ValueError("Invalid node IP")
    with socket.socket() as sock:
        sock.bind((str(ip), 0))
    root = workspace / node
    op = req["op"]
    if op == "ping":
        if not shutil.which("docker") or not os.access("/var/run/docker.sock", os.W_OK):
            raise ValueError("Docker or socket access unavailable")
        busy = False
        if (root / "lock").exists():
            with (root / "lock").open("rb") as lock:
                busy = locked(lock)
        return dict(node=node, busy=busy, root=os.geteuid() == 0, images=image_inventory())

    job_id = req["request_id"] if op in ("submit", "resume") else req["id"]
    if not re.fullmatch("[0-9a-f]{32}", job_id):
        raise ValueError("Invalid job id")
    job = root / "jobs" / job_id
    result = job / "result.json"
    active = root / "active"
    if op == "submit":
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o077:
            raise ValueError("Unsafe AliKV workspace permissions")
        with (root / "lock").open("a") as lock:
            if locked(lock):
                raise ValueError("Another AliKV task is running")
            source = revision(root, data.pop("sources"))
            job.mkdir(parents=True)
            with (job / "request.json").open("x") as f:
                json.dump({k: v for k, v in data.items() if k != "env"}, f)
            active.write_text(job_id)
            with (job / "worker.log").open("xb") as log:
                # The child inherits the lock and releases it on exit, even after disconnect.
                subprocess.Popen([sys.executable, "-E", "-s", "-X", "utf8", "-m", "webui.backend.node", str(job)],
                                 cwd=source, env={**os.environ, **data["env"]}, pass_fds=(lock.fileno(),),
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        return dict(id=job_id, done=False, log="")

    if op not in ("resume", "poll", "cancel") or not job.is_dir():
        raise ValueError("Unknown task, check the original node and account")
    original = json.loads((job / "request.json").read_text())["request"]
    if op == "resume" and any(original[k] != req[k] for k in ("action", "config_id", "options")):
        raise ValueError("Task parameters changed")
    if op == "cancel":
        if original["action"] != "run":
            raise ValueError("Only replay can be cancelled")
        (job / "cancel").touch()
    # Avoid creating an SSH process every few seconds throughout a long replay.
    if op == "poll" and original["action"] == "run":
        for _ in range(16):
            if result.exists() and json.loads(result.read_text())["done"]:
                break
            time.sleep(.5)
    with (root / "lock").open("rb") as lock:
        busy = locked(lock)
        state = json.loads(result.read_text()) if result.is_file() else dict(done=False, log="")
        if not state["done"] and (not busy or active.read_text() != job_id):
            raise ValueError(f"Task interrupted. Inspect {job}/worker.log")
        return dict(state, id=job_id)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(json.dumps(dispatch(json.load(sys.stdin), Path("/home/yin/alikv"))))
    except Exception as exc:
        print(json.dumps({"error": str(exc) or type(exc).__name__}))
