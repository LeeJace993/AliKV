"""Remote image discovery, tested without a Docker daemon or SSH."""
import os
import subprocess
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.name == "posix", "remote bootstrap is Linux-only")
class InventoryTest(unittest.TestCase):
    def setUp(self):
        from webui.backend import remote
        self.remote = remote

    def test_image_formatter_and_label_filters(self):
        rows = ("team/model:v1 sha256:a\nteam/store:v2 sha256:b\ncodeagent-vllm:latest sha256:c\n"
                "<none>:<none> sha256:b\nother:latest sha256:d\n")
        def cli(argv, **kwargs):
            self.assertEqual(argv[:6], ["docker", "--host", "unix:///var/run/docker.sock",
                                        "image", "ls", "--no-trunc"])
            if "--format" in argv:
                self.assertEqual(argv[6:], ["--format", "{{.Repository}}:{{.Tag}} {{.ID}}"])
                return subprocess.CompletedProcess(argv, 0, rows)
            self.assertEqual(argv[6:8], ["--quiet", "--filter"])
            ids = {"label=org.alikv.nof.role=vllm": "sha256:a", "label=org.alikv.nof.role=runtime": "b"}
            return subprocess.CompletedProcess(argv, 0, ids[argv[-1]])
        with patch("subprocess.run", side_effect=cli):
            images, warning = self.remote.image_inventory()
        self.assertEqual(warning, "")
        self.assertEqual(images, {"team/model:v1": dict(id="a", role="vllm"),
                                  "team/store:v2": dict(id="b", role="runtime"),
                                  "codeagent-vllm:latest": dict(id="c", role="")})

    def test_partial_and_unavailable_inventory(self):
        good = subprocess.CompletedProcess([], 0, "alikv-test:v1 sha256:abc")
        bad = subprocess.CompletedProcess([], 1, "", "daemon error")
        with patch("subprocess.run", side_effect=[good, bad, bad]), \
                patch.object(self.remote.socket, "socket"), patch("shutil.which", return_value="docker"), \
                patch("os.access", return_value=True):
            from pathlib import Path
            data = dict(node="node1", ip="127.0.0.1", request=dict(op="ping"))
            partial = self.remote.dispatch(data, Path("."))
            unavailable = self.remote.dispatch(data, Path("."))
        self.assertEqual(partial["images"]["alikv-test:v1"], dict(id="abc", role=""))
        self.assertIsNone(unavailable["images"])
        for result in (partial, unavailable):
            self.assertEqual(result["node"], "node1")
            self.assertIn("daemon error", result["image_warning"])
