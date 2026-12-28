import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import ali_bench
from alikv import bench, deploy, monitor, services
from alikv.cluster import Cluster, ROOT, GIB


class TestAli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.cfg = json.loads((ROOT / "Services-Deployment-ali/cluster.json").read_text())
        self.cfg["timeout_s"] = 0
        self.case = json.loads((ROOT / "mp-yh_ali/configs/smoke.json").read_text())
        self.c = self.cluster()
        env = patch.dict(os.environ, VLLM_API_KEY="secret-token", GF_SECURITY_ADMIN_PASSWORD="secret-password")
        env.start()
        self.addCleanup(env.stop)
        sleep = patch("alikv.monitor.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def cluster(self, scenario="dram"):
        return Cluster(self.cfg, scenario, "test-1", self.out)

    def test_scenarios(self):
        for scenario, gb in [("dram", 128), ("hbm", 0), ("ssd", 5)]:
            c = self.cluster(scenario)
            files = services.files(c)
            args = services.command(c, "node1", "vllm")
            self.assertIn("VLLM_API_KEY", args)
            self.assertNotIn("secret-token", str(args))
            self.assertEqual("--kv-transfer-config" in args, bool(gb))
            self.assertEqual("--logits-processors" in args, scenario == "dram")
            self.assertEqual(len(files["prometheus.yml"]["scrape_configs"]), 2 if gb else 1)
            self.assertEqual(len(c.clients), 3 if gb else 0)
            if not gb:
                self.assertNotIn("master", c.roles("node1"))
                self.assertNotIn("mooncake.json", files)
                continue
            for node in c.clients:
                args = services.command(c, node, "client")
                self.assertIn("--host=" + c.nodes[node], args)
                self.assertIn("--global_segment_size=" + str(gb * GIB), args)
                self.assertEqual("/mnt/ssd" in str(args), scenario == "ssd")
            self.assertEqual(files["mooncake.json"]["enable_offload"], scenario == "ssd")

    def test_preview_is_offline(self):
        out = io.StringIO()
        with patch.object(sys, "argv", ["ali_bench.py", "all", "--dry-run", "--output", str(self.out)]), \
                patch("subprocess.run", side_effect=AssertionError), \
                patch("socket.socket", side_effect=AssertionError), contextlib.redirect_stdout(out):
            self.assertEqual(ali_bench.main(), 0)
        self.assertEqual(list(self.out.iterdir()), [])
        for term in ("ssh ", "pkill", "rm -rf", "secret-password", "secret-token", "27B"):
            self.assertNotIn(term, out.getvalue())

    def test_config_guards(self):
        with self.assertRaises(ValueError):
            Cluster(self.cfg, "dram", "../bad", self.out)
        self.cfg["ports"]["grafana"] = 8000
        with self.assertRaises(ValueError):
            self.cluster()
        for override in ({"count": 0}, {"concurrency": [9]}, {"concurrency": [1, 1]}, {"warmup": -1}):
            with self.assertRaises(ValueError):
                bench.validate(dict(self.case, **override))

    def targets(self):
        c = self.c
        return [{"labels": dict(c.labels, job=k, instance=v), "health": "up"}
                for k, v in c.targets.items()]

    def test_reject_stale_ambiguous_or_down_targets(self):
        good = self.targets()
        for bad in ([], good[:1], good + good, [good[0], dict(good[1], health="down")],
                    [good[0], dict(good[1], labels=dict(good[1]["labels"], run_id="old"))]):
            with patch.object(self.c, "prom", return_value={"activeTargets": bad}), self.assertRaises(ValueError):
                self.c.scrapes()
        with patch.object(self.c, "prom", return_value={"activeTargets": good}):
            self.c.scrapes()

    @patch("alikv.cluster.tcp")
    def test_capacity(self, tcp):
        item = {"metric": self.targets()[1]["labels"], "value": [0, 384 * GIB]}
        with patch.object(self.c, "prom", return_value={"result": [item]}):
            self.c.storage()
            self.assertEqual(tcp.call_count, 3)
            item["value"][1] = 256 * GIB
            with self.assertRaises(ValueError):
                self.c.storage()

    @patch("alikv.cluster.http", return_value={"database": "ok", "data": [{"id": "other"}]})
    def test_wrong_model(self, http):
        c = self.cluster("hbm")
        with patch.object(c, "scrapes"), self.assertRaisesRegex(ValueError, "model"):
            c.health()

    @patch("alikv.deploy.docker")
    def test_stop_rejects_foreign_instance(self, docker):
        d = deploy.Deployment(self.c, "node2")
        d.ids = {"client": "abc"}
        docker.return_value = json.dumps([{"Id": "abc", "Name": "/alikv-client",
                                          "Config": {"Labels": {services.LABEL: "old"}}}])
        with self.assertRaisesRegex(ValueError, "归属"):
            d.stop()
        self.assertEqual(docker.call_count, 1)

    @patch("alikv.deploy.local_ip")
    @patch("alikv.deploy.docker", return_value="alikv-client")
    def test_existing_instance_blocks_launch(self, docker, local_ip):
        with self.assertRaisesRegex(ValueError, "已存在"):
            deploy.Deployment(self.c, "node2").start()
        self.assertEqual(docker.call_count, 1)

    def test_client_waits_for_tagged_master(self):
        d = deploy.Deployment(self.c, "node3")
        with patch.object(d, "precheck"), patch.object(self.c, "scrapes", side_effect=ValueError("down")), \
                patch("alikv.deploy.docker") as docker:
            with self.assertRaises(TimeoutError):
                d.start()
            docker.assert_not_called()

    def test_side_by_side_batches_blocked(self):
        import fcntl
        root = self.c.run / "benchmark"
        root.mkdir(parents=True)
        with (root / ".lock").open("a") as lock, patch("alikv.bench.local_ip"):
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(RuntimeError, "已有压测"):
                bench.run(self.c, self.case, "second")

    def test_lifecycle(self):
        c = self.c
        d = deploy.Deployment(c, c.server)
        events = []

        def fake(*args, log=None):
            if args[0] == "run":
                role = args[args.index("--name") + 1].removeprefix("alikv-")
                events.append(role)
                return role
            if args[0] == "inspect":
                labels = {services.LABEL: c.tag, "org.alikv.config": c.labels["config_id"]}
                return json.dumps([{"Id": args[-1], "Name": "/alikv-" + args[-1],
                                    "Config": {"Labels": labels}, "State": {"Status": "running"}}])
            if args[0] == "stop":
                events.append("-" + args[-1])
            if log:
                log.write(b"output")

        with patch.object(d, "precheck"), patch("alikv.deploy.docker", side_effect=fake), \
                patch.object(c, "storage", side_effect=lambda: events.append("storage")), \
                patch.object(c, "health"), patch.object(c, "scrapes"), patch("alikv.monitor.check_dashboard"):
            d.start()
            d.collect()
            d.stop()
        self.assertEqual(events, ["prometheus", "grafana", "master", "storage", "vllm",
                                  "-vllm", "-master", "-grafana", "-prometheus"])
        self.assertEqual((d.path / "master/spdiag.txt").read_text(), "output")
        self.assertEqual((d.path / "vllm/stdout.log").read_text(), "output")
        self.assertEqual(json.loads(d.state.read_text())["ids"], {})

    def fake_query(self, path):
        params = parse_qs(path.split("?")[1])
        if "start" not in params:
            return {"result": [{"metric": {"__name__": monitor.COUNTERS[0]}, "value": [1, "42"]}]}
        self.assertLessEqual(float(params["start"][0]), float(params["end"][0]))
        return {"result": [{"metric": t["labels"], "values": [[1, "1"]]} for t in self.targets()]}

    def test_activity(self):
        self.assertEqual(monitor.activity({}, {})[0], "unknown")
        self.assertEqual(monitor.activity({"x": 1}, {"x": 0})[0], "unknown")
        self.assertEqual(monitor.activity({"x": 1}, {"x": 1})[0], "no_change")
        self.assertEqual(monitor.activity({"x": 1}, {"x": 2})[0], "requests_observed")
        key = "mem_cache_hit_bytes_total"
        self.assertEqual(monitor.activity({key: 1}, {key: 2})[0], "hit_bytes_observed")

    def test_sweep_and_dashboard_consistency(self):
        c = self.c
        with patch("alikv.bench.local_ip"), patch.object(c, "health"), \
                patch.object(c, "prom", side_effect=self.fake_query), \
                patch("alikv.bench.http", return_value={"usage": {"prompt_tokens": 8, "completion_tokens": 1},
                                                        "choices": [{}]}) as http:
            bench.run(c, self.case, "smoke")
            self.assertEqual(http.call_count, 18)
            with self.assertRaises(FileExistsError):
                bench.run(c, self.case, "smoke")
        path = c.run / "benchmark/smoke"
        self.assertEqual(len((path / "summary.csv").read_text().splitlines()), 3)
        panels = monitor.provision(c)["panels/ali.json"]["panels"]
        for n in (1, 4):
            case = path / f"c{n}"
            self.assertEqual(len((case / "results.jsonl").read_text().splitlines()), 8)
            window = json.loads((case / "window.json").read_text())
            self.assertFalse(window["errors"])
            self.assertEqual([p["targets"][0]["expr"] for p in panels],
                             [s["expr"] for s in window["series"].values()])

    def test_failed_request_keeps_evidence(self):
        path = self.out / "case"
        with patch.object(self.c, "health"), patch.object(self.c, "prom", return_value={"result": []}), \
                patch("alikv.bench.http", side_effect=TimeoutError("timeout")):
            row = bench.batch(self.c, dict(self.case, warmup=0), 4, path)
        self.assertEqual(row["success"], 0)
        self.assertEqual(len(row["errors"]), 2)
        self.assertIn("timeout", (path / "results.jsonl").read_text())
        self.assertTrue((path / "metrics.csv").is_file())

    def test_harbor_isolation(self):
        import yaml

        h = self.cfg["harbor"]
        h["venv"] = h["code"] = h["terminal"]["root"] = str(self.out)
        for file in ("bin/harbor", "tasks/demo/task.toml", h["config"]):
            p = self.out / file
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        (self.out / "tasks/demo/task.toml").write_text('docker_image = "test:v1"')
        (self.out / h["terminal"]["list"]).write_text("demo\n")
        provider = {"models": {self.cfg["model"]: {}}, "options": {}}
        agent = {"env": {}, "kwargs": {"opencode_config": {"provider": {"vllm": provider}},
                                        "host_binary": str(self.out / "bin/harbor")}}
        (self.out / h["config"]).write_text(json.dumps({"agents": [agent]}))
        path = self.out / "case"
        case = dict(self.case, suite="terminal", count=1, concurrency=[1], warmup=0)

        def execute(cmd, **kwargs):
            self.assertEqual(cmd[1], "run")
            config = yaml.safe_load(Path(cmd[3]).read_text())
            self.assertEqual(config["jobs_dir"], str(path / "jobs"))
            job = path / "jobs" / cmd[-1]
            job.mkdir(parents=True)
            (job / "result.json").write_text('{"stats":{"n_errors":1}}')
            return subprocess.CompletedProcess(cmd, 0)

        import subprocess
        with patch.object(self.c, "health"), patch("alikv.bench.docker"), \
                patch("subprocess.run", side_effect=execute), patch.object(self.c, "prom", side_effect=self.fake_query):
            row = bench.batch(self.c, case, 1, path)
        self.assertEqual(row["success"], 0)
        self.assertTrue((path / "results.jsonl").exists(), row)
        self.assertIn("Harbor 报错", (path / "results.jsonl").read_text())
        self.assertFalse((path / ".runtime.yaml").exists())
