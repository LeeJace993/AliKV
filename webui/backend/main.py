"""Start the Windows/Linux desktop console with python -m webui.backend.main --port 8310."""
import argparse
import os
import secrets
from http.server import ThreadingHTTPServer
from pathlib import Path

from alikv.cluster import ROOT, require
from .api import Handler
from .controller import Controller
from .transport import Transport
from .profile import CONFIG, SCENES, defaults, describe, load_config, profile

STATIC = ROOT / "webui/static"
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "application/javascript"),
         "/app.css": ("app.css", "text/css")}


class ConsoleHandler(Handler):
    def trusted(self):
        return self.headers.get("Host") in {f"{name}:{self.server.server_port}"
                                           for name in ("localhost", "127.0.0.1")}

    def do_GET(self):
        if not self.trusted():
            self.respond({}, 403)
        elif self.path in FILES:
            name, mime = FILES[self.path]
            self.respond((STATIC / name).read_bytes(), mime=mime)
        elif self.path == "/api/init":
            self.respond(self.server.initial)
        else:
            self.respond({}, 404)

    def call(self, req):
        require(self.path == "/api/action" and self.trusted(), "无效的控制台地址")
        require(self.headers.get("Origin") == "http://" + self.headers["Host"]
                and secrets.compare_digest(self.headers.get("X-AliKV", ""), self.server.initial["token"]),
                "页面已过期，请刷新")
        ctrl = self.server.controller
        action = req["action"]
        if action == "state":
            return ctrl.snapshot(req.get("tag"))
        if action == "resume":
            return ctrl.resume(req["tag"])
        if action == "cancel":
            return ctrl.cancel()
        if action == "plan":
            c = profile(ctrl.base, req["options"], ctrl.directory)
            return dict(plan=describe(c), config=c.cfg)
        return ctrl.dispatch(action, req["options"], req.get("confirmation", ""))


def server(port, base, folder, *, ssh_port=None, **connection):
    send = Transport(base, folder, port=ssh_port, **connection)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), ConsoleHandler)
    httpd.controller = Controller(base, folder / "runs", send)
    httpd.initial = dict(token=secrets.token_urlsafe(32), nodes=base["nodes"],
                         destinations=send.destinations, sudo=send.sudo,
                         profiles={s: defaults(base, s) for s in SCENES},
                         topology={s: describe(profile(base, defaults(base, s), folder)) for s in SCENES})
    return httpd


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=["127.0.0.1", "localhost"], default="127.0.0.1")
    parser.add_argument("--port", default=int(os.getenv("PORT", "8310")), type=int)
    parser.add_argument("--open", action="store_true", help="在默认浏览器中打开控制台")
    parser.add_argument("--ssh", default="ssh", help="OpenSSH 可执行文件路径")
    parser.add_argument("--ssh-user", help="覆盖 OpenSSH 配置中的登录用户名")
    parser.add_argument("--ssh-port", type=int, help="覆盖 OpenSSH 配置中的端口")
    parser.add_argument("--identity", type=Path, help="可选的本机私钥路径")
    parser.add_argument("--use-node-names", action="store_true", help="连接 SSH 别名 node1 至 node4")
    parser.add_argument("--sudo", action="store_true", help="远端通过 sudo -n 运行任务")
    parser.add_argument("-c", "--config", type=Path, default=CONFIG)
    parser.add_argument("--data", type=Path, default=ROOT / "outputs/console")
    args = parser.parse_args(argv)
    try:
        with server(args.port, load_config(args.config), args.data, ssh=args.ssh,
                    user=args.ssh_user, ssh_port=args.ssh_port, identity=args.identity,
                    aliases=args.use_node_names, sudo=args.sudo) as httpd:
            url = f"http://127.0.0.1:{httpd.server_port}/"
            print("AliKV", url, flush=True)
            if args.open:
                import threading
                import webbrowser
                threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, ImportError, KeyError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
