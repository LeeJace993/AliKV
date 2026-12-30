"""Desktop scheduling, immutable deployment snapshots and local run history."""
import copy
import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from alikv.cluster import require, write
from .profile import ACTIONS, IMAGE_ACTIONS, NAME, describe, load_config, profile


def groups(c, action):
    if action in IMAGE_ACTIONS:
        return [[c.server]]
    if action == "run":
        return [[c.driver]]
    if action == "stop":
        return [[c.server], [n for n in c.stores if n not in (c.server, c.master)], [c.master]]
    return [[n for n in c.nodes if c.roles(n)]]


class Controller:
    def __init__(self, base, directory, send):
        self.base, self.directory, self.send = base, directory, send
        self.lock = threading.RLock()
        self.current = None
        self.active = False
        self.cancelled = False
        directory.mkdir(parents=True, exist_ok=True)

    def history(self):
        paths = sorted(self.directory.glob("*/state.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        return [p.parent.name for p in paths[:100]]

    def read(self, tag):
        require(NAME.fullmatch(tag), "轮次名无效")
        path = self.directory / tag / "state.json"
        if self.current and self.current["options"]["tag"] == tag:
            return copy.deepcopy(self.current)
        if path.exists():
            state = load_config(path)
            if state["busy"]:
                state.update(busy=False, interrupted=True, message="控制台曾中断，请恢复任务查看进度")
            return state
        return None

    def persist(self):
        write(self.directory / self.current["options"]["tag"] / "state.json", self.current)

    def snapshot(self, tag=None):
        with self.lock:
            state = self.read(tag) if tag else copy.deepcopy(self.current)
            if state:
                state.pop("tickets", None)
            return dict(state=state, history=self.history(), active=self.active)

    def start_thread(self, c, action, resume=False):
        self.current.update(busy=True, interrupted=False, message="执行中")
        self.persist()
        self.active, self.cancelled = True, False
        threading.Thread(target=self.execute, args=(c, action, resume), daemon=True).start()
        return self.snapshot()

    def resume(self, tag):
        # Never replay a POST that could have started a container or changed a disk.
        with self.lock:
            require(not self.active, "已有操作执行中")
            state = self.read(tag)
            require(state and state.get("interrupted"), "没有可恢复的任务")
            c = profile(self.base, state["options"], self.directory)
            require(c.labels["config_id"] == state["config_id"], "配置发生变化，无法恢复任务")
            self.current = state
            return self.start_thread(c, state["action"], resume=True)

    def dispatch(self, action, options, confirmation=""):
        with self.lock:
            require(action in (*ACTIONS, "ping"), "未知操作")
            require(not self.active, "已有操作执行中")
            c = profile(self.base, options, self.directory)
            nodes = describe(c)["roles"]
            old = self.read(c.tag) or {}
            if action == "ping":
                return self.ping(nodes, c.stores)
            locked = old.get("locked", False)
            same = old.get("config_id") == c.labels["config_id"]
            if locked:
                require(same, "本轮配置已锁定，请载入历史记录或换一个新轮次")
                require(action not in ("start", "precheck", *IMAGE_ACTIONS), "此轮已尝试启动，请查看状态或使用新轮次")
            tickets = old.get("tickets", {}) if same else {}
            if action == "build_images":
                require(confirmation == c.tag, "请确认在 node1 构建镜像")
                require(all(c.nof[k] == self.base["nof"][k] for k in ("vllm_image", "runtime_image")),
                        "构建只使用仓库配置的输出标签，请恢复默认镜像名")
            if action in ("precheck", *IMAGE_ACTIONS):
                tickets = {}
            elif action == "start":
                require(old.get("checked") and set(tickets) == set(nodes), "请先用相同配置完成所有节点预检")
                require(confirmation == c.tag, "请确认测试盘可以覆盖并核对轮次名")
                locked = True
            else:
                require(locked, "请先启动，或选择已部署的历史轮次")
            if action == "run":
                require(options["batch"] not in old.get("results", {}), "此批次名已存在，请更换")
                require(not old.get("stopped"), "该轮次已停止")
            if action == "stop":
                require(confirmation == c.tag, "请核对要停止的轮次名")
            self.current = dict(options=copy.deepcopy(options), action=action, request_id=secrets.token_hex(16),
                                message="执行中", locked=locked, stopped=old.get("stopped", False),
                                checked=False, tickets=tickets, results=old.get("results", {}),
                                selections=old.get("selections", {}) if action not in ("precheck", *IMAGE_ACTIONS) else {},
                                nodes={n: dict(status="等待", log="") for g in groups(c, action) for n in g},
                                **describe(c))
            return self.start_thread(c, action)

    def ping(self, nodes, stores):
        inventory, warnings = {}, {}
        def check(n):
            try:
                data = self.send(n, dict(op="ping"))
                require(data["node"] == n, "节点身份不匹配")
                if data.get("images") is not None:
                    inventory[n] = data["images"]
                if data.get("image_warning"):
                    warnings[n] = data["image_warning"]
                if n in stores and data.get("root") is False:
                    return "已连接，Target 需要 root 或 --sudo"
                return "忙碌" if data["busy"] else "在线"
            except Exception as exc:
                return str(exc)
        with ThreadPoolExecutor(len(nodes)) as pool:
            return dict(connections=dict(zip(nodes, pool.map(check, nodes))), inventory=inventory, image_warnings=warnings)

    def cancel(self):
        with self.lock:
            require(self.active and self.current["action"] == "run", "当前没有正在执行的回放")
            self.cancelled = True
            return {"message": "正在取消回放"}

    def execute(self, c, action, resume):
        try:
            success = True
            for group in groups(c, action):
                if group:
                    with ThreadPoolExecutor(len(group)) as pool:
                        done = list(pool.map(lambda node: self.perform(node, resume), group))
                    success = all(done) and success
                    if not success and action == "stop":
                        break  # Leave master running while earlier targets may still be serving.
            with self.lock:
                state = self.current
                state["message"] = "已完成" if success else "操作未全部完成，请检查各节点日志"
                if self.cancelled:
                    state["message"] = "回放已取消，请检查输出" if not success else "回放已结束"
                if action == "precheck" and success:
                    snapshots = [row["images"] for row in state["nodes"].values()]
                    sources = {source for item in snapshots for source in item["sources"]}
                    targets = {item["images"]["target"] for item in snapshots if "target" in item["images"]}
                    if len(sources) > 1 or len(targets) > 1:
                        state["message"] = "镜像不一致，请核对各 Target 的镜像 ID 和 vLLM 的 NoF 来源"
                        state["tickets"] = {}
                        success = False
                state["checked"] = action == "precheck" and success
                if action == "stop" and success:
                    state["stopped"] = True
        except Exception as exc:
            with self.lock:
                self.current["message"] = str(exc)
        finally:
            with self.lock:
                self.current["busy"] = self.active = False
                self.persist()

    def perform(self, node, resume):
        state = self.current
        action, row = state["action"], state["nodes"][node]
        with self.lock:
            row["status"] = "执行中"
        try:
            result = self.send(node, dict(op="resume" if resume else "submit", action=action,
                                          request_id=state["request_id"], options=state["options"],
                                          config_id=state["config_id"], ticket=state["tickets"].get(node)))
            while not result["done"]:
                with self.lock:
                    row["log"] = result["log"]
                time.sleep(2)
                op = "cancel" if self.cancelled else "poll"
                for attempt in range(3):
                    try:
                        result = self.send(node, dict(op=op, id=result["id"]))
                        break
                    except OSError:
                        if attempt == 2:
                            raise
                        time.sleep(2)
            with self.lock:
                row.update(status="完成" if result["ok"] else "失败", log=result["log"])
                if action == "precheck" and result["ok"]:
                    row["images"] = result["images"]
                    state["tickets"][node] = result["ticket"]
                    state["selections"][node] = result["bdfs"]
                if "results" in result:
                    state["results"][state["options"]["batch"]] = result["results"]
            return result["ok"]
        except Exception as exc:
            with self.lock:
                state["interrupted"] = state["interrupted"] or isinstance(exc, OSError)
                row.update(status="失败", log=row["log"] + "\n" + str(exc))
            return False
