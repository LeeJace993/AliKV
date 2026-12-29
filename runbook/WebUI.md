# AliKV 单机控制台

在已能免密访问测试节点的 **Windows 管理机** 上运行一个 WebUI。浏览器只访问本机回环端口。Linux 节点负责 Docker、Mooncake、SPDK、vLLM、监控与回放。节点不需要克隆本项目、注册服务或监听 WebUI 端口。

## 1. 在 Windows 启动

需要 Python 3.10+、Git 和支持免密登录的 OpenSSH 客户端。WebUI 和 NoF 任务只用 Python 标准库。在 PowerShell 中首次获取代码，已有仓库可改用 `git pull --ff-only`。

```powershell
git clone https://github.com/LeeJace993/AliKV.git
cd AliKV
python ali_bench.py webui --port 8310 --open
```

也可以双击 `start-webui.cmd`，或运行 `python -m webui.backend.main --port 8310`。浏览器访问 [http://127.0.0.1:8310](http://127.0.0.1:8310)。端口被占用时可更换 `--port`。网页仅监听本机，在可信、单用户管理机上使用。启动网页、修改参数和导出 JSON 都不会联系远端。旧命令 `ui --scenario ...` 仅生成静态页面。

## 2. 匹配现有免密方式

控制台使用本机 OpenSSH 客户端和已有配置。默认向 [cluster.json](../Services-Deployment-ali/cluster.json) 的 IP 发起连接，登录用户、端口、密钥由 OpenSSH 选择。按平时的登录方式选择启动参数，所有参数都加在 `python ali_bench.py webui --port 8310` 后面。

| 现有连接方式 | 追加参数 |
|---|---|
| IP 已有免密配置 | 无 |
| 用户 root 加 IP | `--ssh-user root` |
| 配置中有 node1、node2、node3、node4 等别名 | `--use-node-names` |
| 使用其他端口或私钥 | `--ssh-port 2222 --identity "$HOME\.ssh\my_key"` |
| 使用指定 OpenSSH 程序 | `--ssh "C:\Program Files\Git\usr\bin\ssh.exe"` |
| 普通账号且有免密 sudo 权限 | `--sudo` |

例如使用 node1 至 node4 的主机别名时，运行下面这一条即可。

```powershell
python ali_bench.py webui --port 8310 --use-node-names --open
```

- 在「连接设置」检查目标。别名对应的主机必须拥有配置中的业务 IP。各节点账号或密钥不同时，在管理机的 OpenSSH 配置中分别指定。不要把私钥放进仓库。控制台只允许非交互连接，严格核对已知主机密钥。首次连接前按现场流程核对并信任主机指纹。
- 「检查连接」只访问当前场景的节点，校验 Linux Python 3.10+、业务 IP、Docker 命令及本机 socket 访问权限。Target 接管 NVMe 需要 root。可使用已有 root 账号或明确开启 `--sudo`，后者要求各参与节点均可执行非交互 `sudo -n`。同一轮次保持相同账号、权限和配置。
- 请先核对[实跑条件](NoF.md#2-实跑条件)和 [cluster.json](../Services-Deployment-ali/cluster.json) 中的 IP、模型、镜像和宿主机路径。需要时用 `-c 路径` 指定配置副本。现场需预置镜像、驱动、模型、回放环境和专用测试盘。程序不拉镜像。监控链接需要浏览器能访问 node1 的 Grafana 和 Prometheus 端口。
- 预检等任务会通过标准输入传输指定的运行脚本和配置。远端工作目录为 `/home/yin/alikv/<node>/`，须在独享、可信且可写的目录下运行。脚本按版本缓存。每个节点一次执行一个任务，任务结束后退出。不会开放远程 Docker API。部署后容器持续运行，需在网页主动停止。
- 管理机首次下发任务时生成 `outputs/console/credentials.json`，含 vLLM 令牌和 Grafana 的 admin 密码。只向 node1 提供 Grafana 密码。凭据、日志与结果按敏感数据保管，不要提交到 Git。使用 `--data` 可替换管理机的 `outputs/console` 目录。

## 3. 每轮测试

1. 在 **服务部署** 选择两节点裸 NoF 或四节点 VSegment。新建独立轮次，核对镜像名。设备默认 auto，按场景自动选择有 ACTIVE EID 的裸 udma 或 bonding 设备。raw 和 bond 表示模式，同场景的模式名会转换为 auto。也可填真实设备名。
2. 填写每台 SSD_COUNT。两节点默认 7，四节点默认 11。四节点默认每个 VSegment 有 4 个成员，预建 5 卷，按实际容量调整。可以展开端口、SPDK、Mooncake 参数和指定盘清单。
3. 点击 **预检**。控制台向参与节点并行下发参数，页面显示选中盘及各机日志。只在全员预检成功后开启启动按钮。改部署参数后需重新预检。自动选盘无法识别所有裸盘业务数据，**压测会覆盖选中的盘**。若有需保留的数据，使用高级选项指定完整 BDF 清单。
4. 核对清单，点击 **启动服务** 并确认。各节点并行执行，node1 等待 Master、注册和布局就绪后启动 vLLM。启动时配置和盘清单必须与预检一致。启动后可查询实例状态和健康，或打开容器日志。不要同时使用 CLI 操作同一批容器。
5. 在 **SWE 回放** 填批次名、任务数量和并发档位，如 `2 4 8`。默认 32 个任务和并发 8。仅 node1 启动回放。追加批次需更换批次名。取消回放只终止本轮回放进程组，服务继续运行，已有文件可能不完整。
6. 在 **日志与结果** 查看监控链接和每档统计，下载汇总 JSON。容器日志展示最近 30 行的截取。**采集** 保存各节点本地的完整日志和 SPDK 统计，原始结果保留在各节点的 `/home/yin/alikv/<node>/outputs/<tag>/`。node1 的 `benchmark/<batch>/` 下有请求记录、原生汇总、监控 CSV 和布局快照。控制台不自动复制整份原始数据。
7. 点击 **停止服务**，先停止 node1，再并行停止其他非 Master 节点，最后停止 node3。前一组失败会保留后续服务。排除故障后可重试停止。恢复驱动无法恢复已覆盖的数据。

## 历史与异常

- 页面刷新不会停止后台任务。历史轮次和参数在管理机 `outputs/console/runs/<tag>/state.json`。切换轮次可查看该轮最近操作和已保存的回放汇总。
- 管理机进程重启后，在历史中选中原轮次，点击 **恢复任务**。该操作只向节点查询原任务，不重新下发启动或写盘请求。若远端任务中断或原记录不可用，先查询实例状态，必要时采集并停止该轮。若停止过程中断，核实状态后再次点击停止服务。
- 部署失败可能留下部分容器。请先采集、停止本轮，再用新轮次重试。不要删除实例记录或全局恢复 VFIO。远端工作目录中的 `outputs/<tag>/agent/<node>/` 保留本轮命令日志和配置。
