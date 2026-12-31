import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alikv import bench, deploy, monitor, nof, replay, services
from alikv.cluster import Cluster, ROOT

BARE, VSEG = "nof-2node", "nof-vsegment-4node"


def helper(name):
    spec = importlib.util.spec_from_file_location(name, nof.SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NoFTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.cfg = json.loads((ROOT / "Services-Deployment-ali/cluster.json").read_text())
        self.cfg["timeout_s"] = 0
        self.case = json.loads((ROOT / "mp-yh_ali/configs/replay.json").read_text())
        self.cfg["scenarios"][VSEG]["disks_per_target"] = 2
        self.cfg["scenarios"][BARE]["disks_per_target"] = 2
        for n in self.cfg["nodes"]:
            self.cfg["nof"]["disks"][n] = ["0000:01:00.0", "0000:02:00.0"]

    def cluster(self, scenario):
        return Cluster(self.cfg, scenario, "test_1", self.out)

    def test_profiles(self):
        for scenario, flag in [(BARE, "false"), (VSEG, "true")]:
            c = self.cluster(scenario)
            nof.validate_disks(c)
            self.assertEqual(c.roles("node3"), ["etcd", "master", "target"])
            self.assertEqual(c.roles("node2"), ["target"] if scenario == VSEG else [])
            self.assertEqual(len(c.stores), 4 if scenario == VSEG else 1)
            self.assertFalse(c.clients)
            self.assertEqual(c.driver, "node1")
            self.assertIn("--cvm_segments_vsegment_exclusive=" + flag, nof.master(c))
            self.assertIn("--vsegment_auto_plan=" + flag, nof.master(c))
            target = services.command(c, "node3", "target")
            self.assertIn("NOF_READ_CACHE_MIB=" + ("512" if scenario == VSEG else "0"), target)
            self.assertIn("ALI_BDFS=0000:01:00.0,0000:02:00.0", target)
            self.assertNotIn("_", nof.nqn(c, "node3"))
            self.assertIn("urma_dev=" + ("bond" if scenario == VSEG else "raw"), target)
            plan = deploy.Deployment(c, "node1").plan()
            self.assertIn("--logits-processors", plan["vllm"])
            self.assertIn("MOONCAKE_OFFLOAD_ENABLE=false", plan["vllm"])
            self.assertEqual("MC_NOF_REPLICA_NUM=1" in plan["vllm"], scenario == BARE)
            self.assertEqual("MC_MEM_REPLICA_NUM=0" in plan["vllm"], scenario == BARE)
            self.assertIn("swe-smith-forced-v1", str(plan))
            self.assertEqual(services.store_config(c)["master_server_address"], "etcd://141.61.84.149:17779")
            self.assertIn(monitor.allocation_metric(c), monitor.queries(c)["allocated"][0])
            self.assertNotIn("master_total_capacity_bytes", str(monitor.queries(c)))

    def test_peer_only_initiator(self):
        expected = {"MC_NOF_GPU_REG_MODE": "peer", "MC_NOF_GPU_STAGING_FALLBACK": "0",
                    "MC_UB_GPU_MODE": "gdr-peermem", "MC_UB_TRANSPORT_CPU_STAGING": "0"}
        for scenario in (BARE, VSEG):
            c = self.cluster(scenario)
            initiator = services.command(c, c.server, "vllm")
            target = services.command(c, c.master, "target")
            self.assertIn("MC_NOF_WHOLE_POOL_STRICT=1", initiator)
            self.assertIn("MC_NOF_WHOLE_POOL_REGISTER=1", initiator)
            self.assertNotIn("MC_NOF_WHOLE_POOL_STRICT=1", target)
            for key, value in expected.items():
                self.assertEqual(initiator.count(f"{key}={value}"), 1)
                self.assertFalse(any(arg.startswith(key + "=") for arg in target))
        env = self.cfg["nof"]["initiator_env"]
        for key in expected:
            env.pop(key)
        env.pop("MC_NOF_WHOLE_POOL_STRICT")
        c = self.cluster(BARE)
        legacy = services.command(c, c.server, "vllm")
        for key, value in expected.items():
            self.assertIn(f"{key}={value}", legacy)
        self.assertIn("MC_NOF_WHOLE_POOL_STRICT=1", legacy)
        with patch.dict(env, MC_NOF_WHOLE_POOL_REGISTER="0", MC_NOF_WHOLE_POOL_STRICT="0"):
            control = services.command(c, c.server, "vllm")
            self.assertIn("MC_NOF_WHOLE_POOL_STRICT=0", control)
            self.assertIn("MC_NOF_GPU_REG_MODE=peer", control)
        with patch.dict(env, MC_NOF_WHOLE_POOL_STRICT="0"):
            with self.assertRaisesRegex(ValueError, "MC_NOF_WHOLE_POOL_STRICT"):
                services.command(c, c.server, "vllm")
        for key, value in (("MC_NOF_GPU_REG_MODE", "peermem"), ("MC_NOF_GPU_REG_MODE", "dmabuf"),
                           ("MC_NOF_GPU_STAGING_FALLBACK", "1"), ("MC_UB_GPU_MODE", "staging"),
                           ("MC_UB_TRANSPORT_CPU_STAGING", "1")):
            with self.subTest(key=key, value=value), patch.dict(env, {key: value}):
                with self.assertRaisesRegex(ValueError, key):
                    services.command(c, c.server, "vllm")

    def test_strict_entry_checks_wheel_before_starting_vllm(self):
        # Exercise the container's Python bootstrap with local import stubs.
        for package, module, name in (("mooncake", "store", "MooncakeDistributedStore"),
                                      ("kvcache_trace", "force_tokens", "ForcedSequenceLogitsProcessor")):
            folder = self.out / package
            folder.mkdir()
            (folder / "__init__.py").touch()
            (folder / (module + ".py")).write_text(name + " = object\n")
        entry = (nof.SCRIPTS / "entry.sh").read_text()
        script = entry.split("python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        script = script.replace("/opt/ali-template.json", "template.json").replace(
            "/var/log/mooncake/mooncake-effective.json", "effective.json")
        (self.out / "template.json").write_text("{}")
        for strict, supported, ok in (("1", False, False), ("0", False, True), ("1", True, True)):
            if supported:
                with (self.out / "mooncake/store.py").open("a") as store:
                    store.write("_nof_strict_pool_supported = True\n")
            env = dict(os.environ, MC_NOF_WHOLE_POOL_STRICT=strict, URMA_DEVICE="udma0",
                       MOONCAKE_CONFIG_PATH="config.json")
            result = subprocess.run([sys.executable, "-B", "-c", script], cwd=self.out,
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            if not ok:
                self.assertIn("wheel", result.stderr)
                self.assertFalse((self.out / "config.json").exists())

    def test_44_namespaces(self):
        cfg = json.loads((ROOT / "Services-Deployment-ali/cluster.json").read_text())
        for n in cfg["nodes"]:
            cfg["nof"]["disks"][n] = [f"0000:{i:02x}:00.0" for i in range(11)]
        c = Cluster(cfg, VSEG, "four", self.out)
        nof.validate_disks(c)
        self.assertIn("--vsegment_member_count=4", nof.master(c))
        for n in c.stores:
            self.assertIn("SSD_COUNT=11", services.command(c, n, "target"))
        c.mode["member_count"] = 8
        self.assertIn("--vsegment_member_count=8", nof.master(c))
        cfg["nof"]["disks"]["node1"].pop()
        with self.assertRaisesRegex(ValueError, "11"):
            nof.validate_disks(c)

    def test_disk_guards(self):
        self.cfg["nof"]["disks"]["node3"] = []
        self.cfg["scenarios"][BARE]["disks_per_target"] = 0
        with self.assertRaisesRegex(ValueError, "SSD_COUNT"):
            deploy.Deployment(self.cluster(BARE), "node3").precheck()
        self.cfg["nof"]["bdev"] = "null"
        with self.assertRaisesRegex(ValueError, "Null"):
            self.cluster(VSEG)
        with self.assertRaisesRegex(ValueError, "Null"):
            bench.run(self.cluster(BARE), self.case, "x")
        self.assertNotIn(nof.CLAIMS, str(services.command(self.cluster(BARE), "node3", "target")))

    def test_count_only_profiles(self):
        cfg = json.loads((ROOT / "Services-Deployment-ali/cluster.json").read_text())
        for scene, count in [(BARE, 7), (VSEG, 11)]:
            c = Cluster(cfg, scene, "auto", self.out)
            nof.validate_disks(c)
            for n in c.stores:
                self.assertIn(f"SSD_COUNT={count}", services.command(c, n, "target"))
                self.assertIn("--auto", nof.disk_command(c, n))
                self.assertNotIn("--bdfs", nof.disk_command(c, n))
                with self.assertRaisesRegex(ValueError, "禁止重新选盘"):
                    nof.disk_command(c, n, release=True)
            c.mode["disks_per_target"] = 7 if count == 11 else 11
            nof.validate_disks(c)
            self.assertIn(f"SSD_COUNT={c.mode['disks_per_target']}", services.command(c, "node3", "target"))

    def test_selected_disks_pinned_through_stop(self):
        self.cfg["nof"]["disks"]["node3"] = []
        c = self.cluster(BARE)
        d = deploy.Deployment(c, "node3")
        bdfs = ["0000:01:00.0", "0000:03:00.0"]
        with patch("alikv.nof.subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, stdout=",".join(bdfs) + "\n")):
            d.selected_bdfs = nof.select_disks(c, d.node)
        self.assertIn("ALI_BDFS=" + ",".join(bdfs), d.plan()["target"])
        self.assertFalse(c.nof["disks"][d.node])
        d.save()
        restored = deploy.Deployment(c, d.node)
        with patch("alikv.deploy.local_ip"):
            restored.load()
        cmd = nof.disk_command(c, d.node, release=True, selected_bdfs=restored.selected_bdfs)
        self.assertEqual(cmd[-2:], ["--bdfs", ",".join(bdfs)])
        self.assertNotIn("--auto", cmd)

    def test_changed_selection_blocks_launch(self):
        self.cfg["nof"]["disks"]["node3"] = []
        d = deploy.Deployment(self.cluster(BARE), "node3")
        d.selected_bdfs = ["0000:01:00.0", "0000:03:00.0"]
        with patch.object(d, "precheck"), patch.object(d, "launch") as launch:
            d.execute("precheck")
            d.selected_bdfs[1] = "0000:02:00.0"
            with self.assertRaisesRegex(ValueError, "候选盘"):
                d.start()
            launch.assert_not_called()

    def test_legacy_pinned_list(self):
        self.cfg["scenarios"][BARE].pop("disks_per_target")
        c = self.cluster(BARE)
        nof.validate_disks(c)
        self.assertEqual(nof.disk_count(c, "node3"), 2)
        self.assertIn("--bdfs", nof.disk_command(c, "node3"))
        self.assertNotIn("--auto", nof.disk_command(c, "node3"))

    def test_pci_selection(self):
        mod = helper("disks")
        block, pci = self.out / "block", self.out / "pci"
        block.mkdir()
        devices = []
        for i in (1, 2):
            dev = pci / f"0000:0{i}:00.0"
            dev.mkdir(parents=True)
            (dev / "nvme").mkdir()
            (dev / "driver").symlink_to(dev / "nvme")
            name = f"nvme{i}n1"
            (block / name).symlink_to(dev)
            devices.append(dict(name=name, size=1024, type="disk"))
        selected = [dev.name]
        auto = mod.auto_disks
        self.assertEqual(auto(devices[::-1], block, pci, 1, set())[0][1], "nvme1n1")
        self.assertEqual(len(auto(devices, block, pci, 2, set())), 2)
        self.assertEqual(auto(devices, block, pci, 1, {"0000:01:00.0"})[0][1], "nvme2n1")
        with self.assertRaisesRegex(ValueError, "found 2"):
            auto(devices, block, pci, 3, set())
        self.assertEqual(mod.listed_disks(devices, block, pci, selected, set())[0][1], "nvme2n1")
        for bad in ({"fstype": "ext4"}, {"mountpoints": ["/"]}, {"children": [{}]}, {"ro": True}, {"pttype": "gpt"}):
            self.assertEqual(auto([dict(devices[0], **bad), devices[1]], block, pci, 1, set())[0][1], "nvme2n1")
            with self.assertRaises(ValueError):
                mod.listed_disks([devices[0], dict(devices[1], **bad)], block, pci, selected, set())
        with self.assertRaises(ValueError):
            mod.listed_disks(devices, block, pci, selected, set(selected))
        (block / "nvme2n2").symlink_to(dev)
        with self.assertRaisesRegex(ValueError, "found 1"):
            auto(devices, block, pci, 2, set())
        with self.assertRaises(ValueError):
            mod.listed_disks(devices, block, pci, selected, set())

    def test_urma(self):
        for device, mode, flag in [("udma2", "raw", "0"), ("bonding_dev_1", "bond", "1")]:
            cmd = """
source "$1/urma.sh"
urma_admin() {
    echo '0 bonding_dev_0 UB ACTIVE'
    echo '1 udma1 UB eid0 4245:12 DOWN'
    echo '2 udma2 UB eid2 4245:22 ACTIVE'
    echo '3 bonding_dev_1 UB eid2 4245:32 ACTIVE'
}
export_urma_device
export_nof_urma_env
echo "$URMA_DEVICE $SPDK_URMA_EID_INDEX $SPDK_URMA_BONDING_BALANCE $SPDK_URMA_BONDING_MULTIPATH_ENABLE"
"""
            result = subprocess.run(["bash", "-euc", cmd, "test", nof.SCRIPTS], capture_output=True,
                                    text=True, env=dict(os.environ, urma_dev=mode, URMA_DEVICE="auto"))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), f"{device} 2 {flag} {flag}")

    def endpoints(self, c):
        return [f"traddr:{c.nodes[n]} trsvcid:4420 subnqn:{nof.nqn(c, n)} trtype:URMA adrfam:IPv4 ns:{i}"
                for n in c.stores for i in (1, 2)]

    def test_bare_master_metrics(self):
        c = self.cluster(BARE)
        labels = dict(c.labels, job="mooncake-master", instance=c.address("metrics"))
        segments = [dict(metric=dict(labels, segment=s), value=[0, "100"]) for s in self.endpoints(c)]
        def query(q):
            return dict(result=segments if "nof_segment_total" in q else [dict(metric=labels, value=[0, "200"])])
        with patch.object(c, "prom", query), patch("alikv.nof.http", side_effect=AssertionError):
            c.storage()
            segments[0]["metric"]["run_id"] = "stale"
            with self.assertRaisesRegex(ValueError, "挂载"):
                c.storage()

    def test_four_node_layout(self):
        c = self.cluster(VSEG)
        segments = [dict(segment_id=str(i), medium="nof", te_endpoint=s, masters=["m"], vsegment_exclusive=True)
                    for i, s in enumerate(self.endpoints(c))]
        views = [dict(stripe_size=1048576, members=[dict(segment_id=str(i)) for i in indices])
                 for indices in ((0, 2, 4, 6), (1, 3, 5, 7))]
        self.assertEqual(nof.layout_coverage(segments, views), {4: 2})
        self.assertEqual(nof.layout_coverage(segments, [{"members": segments[:4]}]), {2: 1})
        def get(url):
            return views if url.endswith("/layouts") else dict(segments=segments)
        with patch("alikv.nof.http", get), patch("alikv.nof.metric", return_value=[({}, 1)]) as metric:
            c.storage()
            metric.return_value = [({}, 0)]
            with self.assertRaisesRegex(ValueError, "capacity"):
                c.storage()
            views[0]["members"].pop()
            with self.assertRaisesRegex(ValueError, "成员"):
                c.storage()
            segments[0]["vsegment_exclusive"] = False
            with self.assertRaisesRegex(ValueError, "挂载"):
                c.storage()

    def test_lifecycle(self):
        c = self.cluster(VSEG)
        events = []
        def launch(self, role):
            events.append(role)
        with patch.object(deploy.Deployment, "launch", launch), patch.object(deploy.Deployment, "precheck"), \
                patch.object(deploy.Deployment, "target_ready", lambda self: events.append("registered")), \
                patch("alikv.deploy.http", return_value={"health": "true"}), patch("alikv.deploy.tcp"), \
                patch("alikv.deploy.password"), patch("alikv.monitor.check_dashboard"), \
                patch.object(c, "scrapes"), patch.object(c, "health"), \
                patch.object(c, "storage", lambda: events.append("layout")):
            deploy.Deployment(c, "node3").start()
            deploy.Deployment(c, "node1").start()
        self.assertEqual(events, ["etcd", "master", "target", "registered", "prometheus", "grafana",
                                  "target", "registered", "layout", "vllm"])

    def test_release_failure_keeps_instance(self):
        c = self.cluster(BARE)
        d = deploy.Deployment(c, "node3")
        d.path.mkdir(parents=True)
        d.ids = {"target": "mine"}
        with patch.object(d, "inspect", side_effect=["running", "exited"]), patch("alikv.deploy.docker") as docker, \
                patch("alikv.nof.release", side_effect=ValueError("busy")):
            with self.assertRaisesRegex(ValueError, "busy"):
                d.stop()
            self.assertIn("target", d.ids)
            self.assertEqual([x.args[0] for x in docker.call_args_list], ["stop", "logs"])

    def test_replay(self):
        c = self.cluster(BARE)
        case = self.case
        c.cfg["replay_root"] = c.cfg["share"] = str(self.out)
        exe, manifest, tokenizer = replay.paths(c, case)
        for folder in [exe.parent, manifest.parent, tokenizer]:
            folder.mkdir(parents=True)
        manifest.write_text("fake")
        exe.write_text("""#!/usr/bin/env python3
import sys
def opt(k):
    return sys.argv[sys.argv.index('--' + k) + 1]
assert opt('seed') == '20261011' and opt('num-tasks') == '32'
assert opt('session-concurrency') == '8' and opt('output-mode') == 'forced'
assert opt('endpoints') == 'http://127.0.0.1:8000' and opt('api-key') == 'temporary-key'
for f in ('selection-out', 'summary', 'results'):
    open(opt(f), 'x').write('{"ok":true}')
""")
        exe.chmod(0o700)
        replay.precheck(c, case)
        for size in (16, 0):
            path = self.out / str(size)
            samples = [{"master_put_start_requests_total": i, monitor.allocation_metric(c): i * size}
                       for i in range(2)]
            with patch.dict(os.environ, VLLM_API_KEY="temporary-key"), patch.object(c, "health"), \
                    patch("alikv.monitor.snapshot", side_effect=samples), \
                    patch("alikv.monitor.export", return_value=dict(errors=[], missing=[], grafana="url")):
                row = bench.batch(c, case, 8, path)
            self.assertEqual(bool(row["errors"]), size == 0, row)
            self.assertEqual(row["request_records"], 1)
            self.assertNotIn("temporary-key", (path / "replay-command.json").read_text())
