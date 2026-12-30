import copy
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import ali_bench
from alikv.cluster import write
from webui.backend import main, node, ssh_config
from webui.backend.controller import Controller
from webui.backend.transport import Transport
from webui.backend.profile import SCENES, defaults, load_config, profile


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.cfg = load_config()
        self.opts = defaults(self.cfg, SCENES[1])
        self.calls = []
        self.offline = None
        self.ctrl = Controller(self.cfg, self.directory, self.send)

    def send(self, host, req):
        self.calls.append((host, req["action"]))
        if host == self.offline:
            raise ValueError("simulated offline")
        if req["action"] == "start":
            self.assertEqual(req["ticket"], "ticket-" + host)
        return dict(done=True, ok=True, log="ok", bdfs=["disk"], ticket="ticket-" + host,
                    images=dict(images={}, sources=[]))

    def run_step(self, action):
        self.ctrl.dispatch(action, self.opts, self.opts["tag"])
        for _ in range(300):
            data = self.ctrl.snapshot()
            if not data["active"]:
                return data["state"]
            time.sleep(.01)
        self.fail("controller operation timed out")

    def test_cli_web_port_is_independent_of_ssh_port(self):
        settings = self.directory / "settings.json"
        settings.write_bytes((ssh_config.ROOT / "settings.json").read_bytes())
        for extra in ([], ["--ssh-port", "2222"]):
            argv = ["ali_bench.py", "webui", "--port", "8401", "--open",
                    "--data", str(self.directory), *extra]
            with self.subTest(extra=extra), patch.object(sys, "argv", argv), \
                    patch.object(ssh_config, "ROOT", self.directory), \
                    patch.object(main, "ThreadingHTTPServer") as http, patch("webbrowser.open") as browser:
                server = http.return_value
                server.__enter__.return_value = server
                server.server_port = 8401
                opened = threading.Event()
                browser.side_effect = lambda url: opened.set()
                self.assertEqual(ali_bench.main(), 0)
                http.assert_called_once_with(("127.0.0.1", 8401), main.ConsoleHandler)
                self.assertTrue(opened.wait(2))
                browser.assert_called_once_with("http://127.0.0.1:8401/")
                server.serve_forever.assert_called_once()
                ssh = server.controller.send.argv("node1")
                self.assertEqual(ssh[ssh.index("-p")+1], "2222" if extra else "22")
                self.assertEqual(ssh[-2], "root@" + self.cfg["nodes"]["node1"])
                self.assertEqual(Path(ssh[ssh.index("-i")+1]).name, "urma_diag_key")

    def test_ssh_settings_per_node_and_cli_overrides(self):
        path = self.directory / "settings.local.json"
        key = self.directory / "key with spaces"
        key.write_text("private contents")
        opts = dict(defaults=dict(username="root", port=22, private_key=key.name,
                                  connect_timeout=10, sudo=True),
                    nodes=[dict(name="node3", ip=self.cfg["nodes"]["node3"], username="tester",
                                port=2222, private_key="other-key", connect_timeout=45, sudo=False)])
        path.write_text(json.dumps(opts), encoding="utf-8-sig")
        with patch.object(ssh_config, "ROOT", self.directory):
            self.assertEqual(ssh_config.default_settings(), path)
        client = Transport(self.cfg, self.directory, settings=path)
        node1, node3 = client.argv("node1"), client.argv("node3")
        self.assertEqual(node1[-2], "root@141.61.84.245")
        self.assertTrue(node1[-1].startswith("sudo -n -H "))
        self.assertEqual(node1[node1.index("-i")+1], str(key.resolve()))
        self.assertEqual(node3[-2], "tester@141.61.84.149")
        self.assertFalse(node3[-1].startswith("sudo"))
        self.assertIn("ConnectTimeout=45", node3)
        self.assertEqual(node3[node3.index("-p")+1], "2222")
        self.assertFalse(client.describe()["node3"]["key_exists"])
        self.assertNotIn("private contents", json.dumps(client.describe()))
        with patch("webui.backend.transport.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "找不到私钥"):
                client("node3", dict(op="ping"))
            run.assert_not_called()
            run.return_value = subprocess.CompletedProcess([], 255, b"", b"Permission denied (publickey)")
            with self.assertRaisesRegex(OSError, "SSH 认证失败.*root@141"):
                client("node1", dict(op="ping"))
            self.assertNotIn("private_key", json.loads(run.call_args.kwargs["input"]))
        override = Transport(self.cfg, self.directory, settings=path, user="admin", port=2200,
                             identity=key, sudo=False)
        self.assertEqual(override.argv("node3")[-2], "admin@141.61.84.149")
        self.assertTrue(override.describe()["node3"]["key_exists"])
        self.assertEqual(override.describe()["node3"]["port"], 2200)
        self.assertFalse(override.describe()["node1"]["sudo"])

    def test_ssh_settings_reject_inconsistent_targets(self):
        path = self.directory / "settings.json"
        node1 = dict(name="node1", ip=self.cfg["nodes"]["node1"])
        for rows in [[node1, node1], [dict(node1, ip="127.0.0.1")], [dict(node1, port=0)],
                     [dict(node1, sudo="false")], [dict(node1, connect_timeout=-2)]]:
            write(path, dict(nodes=rows))
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                Transport(self.cfg, self.directory, settings=path)

    def test_defaults_and_aliases(self):
        for scene, mode, count in zip(SCENES, ("raw", "bond"), (7, 11)):
            opts = defaults(self.cfg, scene)
            opts["devices"]["node3"] = mode
            c = profile(self.cfg, opts, self.directory)
            self.assertEqual(c.mode["disks_per_target"], count)
            self.assertEqual(c.nof["devices"]["node3"], "auto")
            self.assertEqual(c.cfg, self.cfg)

    def test_reject_untrusted_fields(self):
        for key, value in [("tag", "../unsafe"), ("runtime_image", "--privileged"),
                           ("share", "/"), ("count", -1), ("disks_per_target", 0)]:
            with self.assertRaises(ValueError):
                profile(self.cfg, {**self.opts, key: value}, self.directory)
        self.opts["tuning"]["LD_PRELOAD"] = "x"
        with self.assertRaises(ValueError):
            profile(self.cfg, self.opts, self.directory)

    def test_start_requires_current_precheck_and_confirmation(self):
        with self.assertRaises(ValueError):
            self.run_step("start")
        self.offline = "node2"
        self.assertFalse(self.run_step("precheck")["checked"])
        with self.assertRaises(ValueError):
            self.run_step("start")
        self.offline = None
        self.assertTrue(self.run_step("precheck")["checked"])
        with self.assertRaises(ValueError):
            self.ctrl.dispatch("start", self.opts)
        self.opts["member_count"] = 8
        with self.assertRaises(ValueError):
            self.run_step("start")

    def test_image_tasks_target_only_node1(self):
        self.assertTrue(self.run_step("precheck")["checked"])
        self.calls.clear()
        with self.assertRaisesRegex(ValueError, "确认"):
            self.ctrl.dispatch("build_images", self.opts)
        with self.assertRaisesRegex(ValueError, "输出标签"):
            self.ctrl.dispatch("build_images", dict(self.opts, vllm_image="other:v1"), self.opts["tag"])
        self.run_step("inspect_images")
        self.assertFalse(self.run_step("build_images")["checked"])
        self.assertEqual(self.calls, [("node1", "inspect_images"), ("node1", "build_images")])
        with self.assertRaisesRegex(ValueError, "预检"):
            self.run_step("start")

    def test_image_task_payload_and_command(self):
        client = Transport(self.cfg, self.directory)
        c = profile(self.cfg, self.opts, self.directory)
        for action in ("inspect_images", "build_images"):
            req = dict(op="submit", action=action, options=self.opts, request_id="test", config_id=c.labels["config_id"])
            with patch("webui.backend.transport.subprocess.run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, b'{"done":false}', b"")
                with self.assertRaises(ValueError):
                    client("node3", req)
                run.assert_not_called()
                client("node1", req)
                data = json.loads(run.call_args.kwargs["input"])
                self.assertFalse(data["env"])
                for path in ("images/prepare.py", "images/Dockerfile", "Services-Deployment-ali/cluster.json",
                             "Services-Deployment-ali/nof/hugepages.py"):
                    self.assertIn(path, data["sources"])
            w = node.Worker(self.cfg, "node1", {}, self.directory)
            with patch("webui.backend.node.subprocess.Popen") as proc:
                proc.return_value.poll.return_value = 0
                self.assertTrue(w.call(req)["ok"])
                args = proc.call_args.args[0]
                self.assertIn("prepare.py", str(args))
                self.assertEqual("--build" in args, action == "build_images")

    def test_mismatch_prevents_cluster_start(self):
        def different_sources(node, req):
            result = self.send(node, req)
            result["images"]["sources"] = ["base2" if node == "node1" else "base1"]
            return result
        self.ctrl.send = different_sources
        result = self.run_step("precheck")
        self.assertFalse(result["checked"])
        self.assertIn("镜像不一致", result["message"])
        with self.assertRaisesRegex(ValueError, "预检"):
            self.run_step("start")

    def test_order_history_and_replay_scope(self):
        self.assertNotIn("tickets", self.run_step("precheck"))
        self.assertTrue(self.run_step("start")["locked"])
        self.ctrl = Controller(self.cfg, self.directory, self.send)
        self.opts["concurrency"] = [2, 4]
        self.calls.clear()
        self.run_step("run")
        self.assertEqual(self.calls, [("node1", "run")])
        with self.assertRaises(ValueError):
            self.ctrl.dispatch("status", {**self.opts, "member_count": 8})
        self.assertTrue(self.run_step("stop")["stopped"])
        self.assertEqual(self.calls[1], ("node1", "stop"))
        self.assertEqual(self.calls[-1], ("node3", "stop"))
        self.assertEqual(set(self.calls[2:-1]), {("node2", "stop"), ("node4", "stop")})

    def test_recover_only_polls_existing_job(self):
        self.run_step("precheck")
        state = self.ctrl.current
        state.update(busy=True, checked=False)
        self.ctrl.persist()
        calls = []
        def receive(host, req):
            calls.append((req["op"], req["request_id"]))
            return self.send(host, req)
        ctrl = Controller(self.cfg, self.directory, receive)
        self.assertTrue(ctrl.snapshot(self.opts["tag"])["state"]["interrupted"])
        ctrl.resume(self.opts["tag"])
        for _ in range(100):
            if not ctrl.snapshot()["active"]:
                break
            time.sleep(.01)
        self.assertTrue(ctrl.snapshot()["state"]["checked"])
        self.assertEqual(calls, [("resume", state["request_id"])] * 4)

    def test_stop_failure_protects_master(self):
        self.opts = defaults(self.cfg, SCENES[0])
        self.run_step("precheck")
        self.run_step("start")
        self.offline = "node1"
        self.assertFalse(self.run_step("stop")["stopped"])
        self.assertNotIn(("node3", "stop"), self.calls)
        self.assertEqual(set(n for n, _ in self.calls), {"node1", "node3"})

    def test_node_rejects_unapproved_commands_and_stale_disks(self):
        c = profile(self.cfg, self.opts, self.directory)
        w = node.Worker(self.cfg, "node3", {"VLLM_API_KEY": "private-value"}, self.directory)
        req = dict(op="submit", request_id="test", action="shell", config_id=c.labels["config_id"], options=self.opts)
        with self.assertRaises(ValueError):
            w.call(req)
        with self.assertRaises(ValueError):
            w.call(dict(req, action="status", config_id="wrong"))
        with patch("webui.backend.node.subprocess.Popen") as proc:
            proc.return_value.poll.return_value = 0
            selection = c.run / "precheck/node3.json"
            write(selection, dict(labels=c.labels, bdfs=list(range(11))))
            write(selection.with_name("node3-images.json"), dict(labels=c.labels, images={}, sources=[]))
            result = w.call(dict(req, action="precheck"))
            self.assertNotIn("private-value", str(proc.call_args.args))
            write(selection, dict(labels=c.labels, bdfs=[]))
            with self.assertRaisesRegex(ValueError, "清单"):
                w.call(dict(req, action="start", ticket=result["ticket"]))
            self.assertEqual(proc.call_count, 1)

    @unittest.skipUnless(os.getenv("ALIKV_TEST_LOOPBACK") == "1", "enable loopback tests")
    def test_browser_api(self):
        with main.server(0, self.cfg, self.directory) as httpd:
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                conn = http.client.HTTPConnection(*httpd.server_address, timeout=5)
                conn.request("GET", "/api/init")
                token = json.loads(conn.getresponse().read())["token"]
                for origin, status in [("https://example.invalid", 400),
                                       (f"http://127.0.0.1:{httpd.server_port}", 200)]:
                    conn.request("POST", "/api/action", json.dumps(dict(action="plan", options=self.opts)),
                                 {"Content-Type": "application/json", "Origin": origin, "X-AliKV": token})
                    response = conn.getresponse()
                    self.assertEqual(response.status, status, response.read())
                conn.close()
            finally:
                httpd.shutdown()

    def test_check_connections_respects_scene_and_permissions(self):
        seen = set()

        def check(host, req):
            self.assertEqual(req, {"op": "ping"})
            seen.add(host)
            return dict(node=host, busy=False, root=False)

        self.ctrl.send = check
        data = self.ctrl.dispatch("ping", defaults(self.cfg, SCENES[0]))
        self.assertEqual(seen, {"node1", "node3"})
        self.assertEqual(data["connections"]["node1"], "在线")
        self.assertIn("--sudo", data["connections"]["node3"])
        seen.clear()
        self.ctrl.dispatch("ping", self.opts)
        self.assertEqual(seen, set(self.cfg["nodes"]))

    def test_inventory_failure_keeps_connection_status(self):
        self.ctrl.send = lambda host, req: dict(node=host, busy=False, images=None, image_warning="daemon error")
        data = self.ctrl.dispatch("ping", defaults(self.cfg, SCENES[0]))
        self.assertEqual(data["connections"], {"node1": "在线", "node3": "在线"})
        self.assertEqual(data["inventory"], {})
        self.assertEqual(data["image_warnings"]["node3"], "daemon error")

    def test_transport_keeps_credentials_and_sources_out_of_argv(self):
        identity = self.directory / "private key"
        identity.touch()
        with patch("webui.backend.transport.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b'{"node":"node1","busy":false}', b"")
            client = Transport(self.cfg, self.directory, user="root", port=2222, identity=identity)
            self.assertFalse(run.called)
            client("node1", dict(op="ping"))
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[-2], "root@" + self.cfg["nodes"]["node1"])
            self.assertIn("StrictHostKeyChecking=yes", cmd)
            self.assertIn("BatchMode=yes", cmd)
            self.assertIn(str(identity), cmd)
            self.assertNotIn("sources", json.loads(run.call_args.kwargs["input"]))
            self.assertFalse((self.directory / "credentials.json").exists())
            client("node3", dict(op="submit"))
            data = json.loads(run.call_args.kwargs["input"])
            self.assertNotIn("GF_SECURITY_ADMIN_PASSWORD", data["env"])
            self.assertNotIn(data["env"]["VLLM_API_KEY"], str(run.call_args.args))
            self.assertIn("Services-Deployment-ali/nof/target.sh", data["sources"])
            self.assertFalse(any("outputs" in path for path in data["sources"]))
            client("node1", dict(op="submit"))
            env = json.loads(run.call_args.kwargs["input"])["env"]
            self.assertIn("GF_SECURITY_ADMIN_PASSWORD", env)
            self.assertEqual(env["VLLM_API_KEY"], data["env"]["VLLM_API_KEY"])
            with self.assertRaises(ValueError):
                Transport(self.cfg, self.directory, user="root;echo")
            with self.assertRaises(ValueError):
                Transport(self.cfg, self.directory, port=65536)
            alias = Transport(self.cfg, self.directory, aliases=True, sudo=True)
            alias("node3", dict(op="ping"))
            self.assertEqual(run.call_args.args[0][-2], "node3")
            self.assertTrue(run.call_args.args[0][-1].startswith("sudo -n -H "))

    @unittest.skipUnless(os.getenv("ALIKV_TEST_LOOPBACK") == "1" and os.name == "posix", "Linux loopback only")
    def test_local_job_roundtrip(self):
        # Replace OpenSSH entirely. Only run a fake precheck in a temporary workspace.
        cfg = copy.deepcopy(self.cfg)
        cfg["nodes"]["node3"] = "127.0.0.1"
        client = Transport(cfg, self.directory)
        client.sources["ali_bench.py"] = """
import json, sys
from pathlib import Path
def arg(k): return sys.argv[sys.argv.index(k)+1]
path = Path(arg('--output')) / arg('--tag') / 'precheck' / 'node3.json'
path.parent.mkdir(parents=True)
path.write_text(json.dumps(dict(labels=LABELS, bdfs=list(range(11)))))
path.with_name('node3-images.json').write_text(json.dumps(dict(labels=LABELS, images={}, sources=[])))
print('safe simulated precheck')
"""
        opts = defaults(cfg, SCENES[1])
        c = profile(cfg, opts, self.directory)
        client.sources["ali_bench.py"] = client.sources["ali_bench.py"].replace("LABELS", repr(c.labels))
        run = subprocess.run

        def simulate(argv, **kwargs):
            command = argv[-1].replace("/home/yin/alikv", str(self.directory / "local"))
            self.assertTrue(command.startswith("python3 -I"))
            return run(["/bin/sh", "-c", command], **kwargs)

        with patch("webui.backend.transport.subprocess.run", side_effect=simulate):
            req = dict(op="submit", action="precheck", request_id="a"*32,
                       config_id=c.labels["config_id"], options=opts)
            answer = client("node3", req)
            self.assertFalse(answer["done"])
            with self.assertRaises(ValueError):
                client("node3", dict(op="cancel", id=answer["id"]))
            for _ in range(50):
                answer = client("node3", dict(op="poll", id=answer["id"]))
                if answer["done"]:
                    break
                time.sleep(.05)
            self.assertTrue(answer.get("ok"), answer)
            self.assertIn("simulated precheck", answer["log"])
            self.assertEqual(len(answer["bdfs"]), 11)
            self.assertEqual(client("node3", dict(req, op="resume")), answer)
            with self.assertRaises(ValueError):
                client("node3", dict(req, op="resume", action="start"))
            with self.assertRaises(ValueError):
                client("node3", req)
