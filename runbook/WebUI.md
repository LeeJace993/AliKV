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

默认读取仓库根目录的 [settings.json](../settings.json)。格式与 JD 的 Service-Deployment v8 一致，支持 `defaults` 和逐节点覆盖。已配置四台测试机，默认账号 `root`，端口 22，私钥 `~/.ssh/urma_diag_key`，连接超时 10 秒，关闭 sudo。Windows 下 `~` 代表运行 WebUI 的用户主目录。

1. 在「连接设置」核对配置来源、登录目标、私钥路径、文件是否存在和权限。配置只写本机路径，私钥内容不用复制到项目中。只向远端发送部署需要的脚本和业务配置。
2. 若要保留个人设置，在项目根目录用 `Copy-Item settings.json settings.local.json` 创建副本，编辑后重启 WebUI。该文件已被 Git 忽略，存在时整份替代默认文件。相对路径以 JSON 文件所在目录为准，Windows 绝对路径可以用 `D:/keys/urma_diag_key`。
3. `nodes` 中每行的 `name` 和 `ip` 须与 [业务配置](../Services-Deployment-ali/cluster.json) 一致。可逐台覆盖 `username`、`port`、`private_key`、`connect_timeout`、`sudo`。命令行显式设置的参数优先于 JSON。WebUI 的 `--port` 与 SSH 端口独立。

| 需求 | 启动命令追加参数 |
|---|---|
| 直接读取之前的 Service-Deployment SSH 文件 | `--ssh-config "D:/Ali/cluster.json"` |
| 使用已有 OpenSSH 配置按 IP 登录，跳过 JSON | `--system-ssh` |
| 按 node1、node2 等别名连接，跳过自动加载的 JSON | `--use-node-names` |
| 覆盖用户名、端口或私钥 | `--ssh-user root --ssh-port 22 --identity "$HOME\.ssh\urma_diag_key"` |
| 指定 OpenSSH 程序 | `--ssh "C:\Program Files\Git\usr\bin\ssh.exe"` |
| 全部节点开启或关闭免密 sudo | `--sudo` 或 `--no-sudo` |

如果返回 `Permission denied (publickey,...)`，说明服务器拒绝了登录认证。先核对页面上的账号与私钥路径。文件存在只表明找到了文件。还需要该账号授权对应公钥，如私钥有口令，需确保当前 OpenSSH 客户端能使用已解锁的 ssh-agent。控制台不弹密码框，严格校验主机指纹。登录提示中的 `Authorized users only` 是服务器公告。

- 「检查连接」只访问当前场景的节点，校验 Linux Python 3.10+、业务 IP、Docker 命令及本机 socket 访问权限，并列出相关镜像、ID 和 AliKV 用途标签。Target 接管 NVMe 需要 root。可使用已有 root 账号或明确开启 `--sudo`，后者要求各参与节点均可执行非交互 `sudo -n`。同一轮次保持相同账号、权限和配置。
- 请先核对[实跑条件](NoF.md#2-实跑条件)和 [cluster.json](../Services-Deployment-ali/cluster.json) 中的 IP、模型、镜像和宿主机路径。需要时用 `-c 路径` 指定配置副本。现场需预置镜像、驱动、模型、回放环境和专用测试盘。程序不拉镜像。监控链接需要浏览器能访问 node1 的 Grafana 和 Prometheus 端口。
- 预检等任务会通过标准输入传输指定的运行脚本和配置。远端工作目录为 `/home/yin/alikv/<node>/`，须在独享、可信且可写的目录下运行。脚本按版本缓存。每个节点一次执行一个任务，任务结束后退出。不会开放远程 Docker API。部署后容器持续运行，需在网页主动停止。
- 管理机首次下发任务时生成 `outputs/console/credentials.json`，含 vLLM 令牌和 Grafana 的 admin 密码。只向 node1 提供 Grafana 密码。凭据、日志与结果按敏感数据保管，不要提交到 Git。使用 `--data` 可替换管理机的 `outputs/console` 目录。

## 3. 每轮测试

首次请按[镜像准备](Images.md)核对 node1 和 node3。点击「检查连接」后，展开「镜像」查看各机列表。输入框提供带相应用途标签的镜像候选，runtime 候选要求所有 Target 上的同名镜像 ID 一致。基础镜像和未验证镜像仍会列在明细中。预填值是构建输出名称，检查连接和预检都不会自动构建、拉取或分发。可以先点「检查构建输入」，再按现场授权单独确认「在 node1 构建镜像」。构建完成后仍需分发 runtime 到各 Target。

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
