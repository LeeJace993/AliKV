"""Ali site regression cases. All Docker, PCI, GPU and network access is simulated."""
import json
import importlib.util
import os
from types import SimpleNamespace
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alikv import deploy, nof
from alikv.cluster import Cluster, ROOT, write
from images import prepare


class ReadinessTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.cfg = json.loads((ROOT / "Services-Deployment-ali/cluster.json").read_text())
        self.c = Cluster(self.cfg, "nof-2node", "probe", self.tmp)

    def test_node1_collects_all_blockers(self):
        def inspect(*args):
            if args[0] == "ps":
                return ""
            if args[-1] == self.c.images["vllm"]:
                raise RuntimeError("No such image")
            return "sha256:monitor"
        with patch("alikv.deploy.docker", side_effect=inspect), patch("alikv.deploy.local_ip"), \
                patch("alikv.deploy.socket.socket") as sock, patch("alikv.nof.check_pages"), \
                patch("alikv.nof.check_urma", side_effect=ValueError("no raw EID")), \
                patch("alikv.nof.check_gpu", side_effect=ValueError("GPU busy")), \
                patch("alikv.deploy.replay.precheck", side_effect=ValueError("missing replay")):
            sock.return_value.__enter__.return_value.bind.side_effect = [OSError("busy"), None, None]
            d = deploy.Deployment(self.c, "node1")
            with self.assertRaises(ValueError) as caught:
                d.execute("precheck")
            for problem in ("No such image", "no raw EID", "GPU busy", "8000", "missing replay"):
                self.assertIn(problem, str(caught.exception))
            self.assertNotIn("50055", str(caught.exception))
            self.assertFalse(d.image_receipt.exists())

    @unittest.skipUnless(os.name == "posix", "hugetlbfs is Linux-only")
    def test_mount_verification(self):
        spec = importlib.util.spec_from_file_location("hugepages", nof.SCRIPTS / "hugepages.py")
        hp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hp)
        paths = ["/mnt/hugepages", "/dev/hugepages"]
        for opts in ("rw", "rw,pagesize=2M", "rw,pagesize=2048K"):
            info = f"101 1 0:35 / /mnt/hugepages rw - hugetlbfs none {opts}\n"
            with patch.object(Path, "read_text", return_value=info), \
                    patch.object(os, "statvfs", return_value=SimpleNamespace(f_bsize=2097152, f_flag=0)):
                self.assertEqual(hp.choose(paths, hp.mounts()), paths[0])
        with patch.object(os, "statvfs", return_value=SimpleNamespace(f_bsize=2097152, f_flag=0)):
            self.assertEqual(hp.choose(paths, {paths[1]: ["hugetlbfs"]}), paths[1])
            self.assertEqual(hp.choose(paths, {paths[1]: ["hugetlbfs"] * 2}), paths[1])
            with self.assertRaisesRegex(ValueError, "tmpfs"):
                hp.choose(paths, {paths[1]: ["hugetlbfs", "tmpfs"]})
            with self.assertRaisesRegex(ValueError, "无独立挂载"):
                hp.choose(paths, {})
            with self.assertRaisesRegex(ValueError, "tmpfs"):
                hp.choose(paths, {paths[0]: ["tmpfs"]})
        for size, flag in ((1024**3, 0), (4096, 0), (2097152, os.ST_RDONLY)):
            with patch.object(os, "statvfs", return_value=SimpleNamespace(f_bsize=size, f_flag=flag)), \
                    self.assertRaises(ValueError):
                hp.choose(paths, {paths[0]: ["hugetlbfs"]})

    def test_pinned_mount_and_capacity(self):
        probe = subprocess.CompletedProcess([], 0, stdout="/dev/hugepages\n", stderr="")
        d = deploy.Deployment(self.c, "node3")
        with patch("alikv.nof.subprocess.run", return_value=probe), patch.object(Path, "read_text", return_value="8183"):
            d.hugepages = nof.check_pages(self.c, d.node)
        d.images = {"target": "sha256:test"}
        self.assertIn("type=bind,src=/dev/hugepages,dst=/dev/hugepages", d.command("target"))
        self.assertEqual(self.c.nof["hugepages"], "/mnt/hugepages")
        write(d.image_receipt, d.image_snapshot())
        d.hugepages = "/mnt/hugepages"
        with patch.object(d, "precheck"), patch.object(d, "launch") as launch:
            with self.assertRaisesRegex(ValueError, "大页挂载"):
                d.start()
            launch.assert_not_called()
        with patch("alikv.nof.subprocess.run", return_value=probe), patch.object(Path, "read_text", return_value="2047"):
            with self.assertRaisesRegex(ValueError, "空闲"):
                nof.check_pages(self.c, d.node)

    def test_reported_memory(self):
        self.assertEqual(nof.target_hugepages_gib(self.c), 4)
        result = subprocess.CompletedProcess([], 0, stdout="24564, 2453", stderr="")
        with patch("alikv.nof.subprocess.run", return_value=result):
            with self.assertRaisesRegex(ValueError, "显存不足"):
                nof.check_gpu()
            result.stdout = "24564, 24000"
            nof.check_gpu()

    def test_urma_brief_fallback_and_missing_raw(self):
        cmd = """
source "$1/urma.sh"
urma_admin() {
    if [[ "$2" == --all ]]; then return 1; fi
    echo '0 bonding_dev_0 UB eid0 4245:12 ACTIVE'
    echo "1 udmac0d1e2 UB eid0 4245:22 $STATE"
}
urma_dev=raw
export_urma_device
echo "$URMA_DEVICE"
"""
        for status, ok in (("ACTIVE", True), ("DOWN", False)):
            result = subprocess.run(["bash", "-ec", cmd, "test", nof.SCRIPTS], capture_output=True,
                                    text=True, env={"STATE": status, "PATH": "/usr/bin:/bin"})
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            if ok:
                self.assertEqual(result.stdout.strip(), "udmac0d1e2")

    def test_image_source_and_changed_tag(self):
        d = deploy.Deployment(self.c, "node3")
        roles = ["etcd", "master", "target"]
        with patch("alikv.deploy.docker", return_value="sha256:x|arm64||") as docker:
            with self.assertRaisesRegex(ValueError, "基础镜像"):
                d.check_image(self.cfg["nof"]["runtime_base"], roles)
            docker.return_value = "sha256:x|arm64|runtime|sha256:ci"
            d.check_image(self.c.images["target"], roles)
            self.assertEqual(set(d.images), set(roles))
            self.assertIn("sha256:x", d.command("master"))
            self.assertNotIn(self.c.images["master"], d.command("master"))
            write(d.image_receipt, d.image_snapshot())
            d.images["master"] = "changed"
            with patch.object(d, "precheck"), patch.object(d, "launch") as launch:
                with self.assertRaisesRegex(ValueError, "镜像、大页挂载或配置变化"):
                    d.start()
                launch.assert_not_called()

    def test_offline_build_plan(self):
        etcd = self.tmp / "etcd"
        etcd.touch()
        args = ["--etcd", str(etcd)]
        with patch.object(prepare, "inspect", return_value="sha256:c7e15d3d" + "0"*56), \
                patch("subprocess.check_output", return_value=""), patch("subprocess.run") as run:
            self.assertEqual(prepare.main(args), 0)
            run.assert_not_called()
            self.assertEqual(prepare.main([*args, "--build"]), 0)
            self.assertEqual(run.call_count, 2)
            for call, role in zip(run.call_args_list, ("vllm", "runtime")):
                argv = call.args[0]
                self.assertIn("--network=none", argv)
                self.assertIn("--pull=false", argv)
                self.assertEqual(argv[argv.index("-t")+1], self.cfg["nof"][role + "_image"])

    def test_build_refuses_existing_tag(self):
        etcd = self.tmp / "etcd"
        etcd.touch()
        with patch.object(prepare, "inspect", return_value="sha256:c7e15d3d"), \
                patch("subprocess.check_output", return_value=self.cfg["nof"]["runtime_image"]), \
                patch("subprocess.run") as run:
            self.assertEqual(prepare.main(["--etcd", str(etcd), "--build"]), 1)
            run.assert_not_called()
