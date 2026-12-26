# 故障排查

先在 Windows 项目目录的 PowerShell 运行 `.\install.cmd --doctor`，确认默认 WSL、Git、iproute2、Docker 和 Compose 状态。进入 WSL 后，在仓库目录运行 `python3 split.py check` 检查配置，运行 `python3 split.py status` 查看在线状态。安装未完成时可能还没有管理台。

在资源管理器地址栏输入 `%LOCALAPPDATA%\VPN Hub\logs` 查看 `panel.log`。面板按本地时间记录操作和状态变化，按显示顺序用通道编号代替名称。单文件上限 512 KiB，保留两份历史文件。子进程原始输出只在当前窗口显示，分享截图前请检查敏感信息。

## 安装和启动

| 现象 | 下一步 |
| --- | --- |
| 找不到 uv | 在 Windows 安装 uv，重新打开终端后执行 `uv --version`。仅在 WSL 安装 uv 无法启动 Windows 向导 |
| WSL 找不到 Python 或 Docker | 用 PowerShell 执行 `wsl -l -v`，核对默认发行版和版本。在该发行版运行 `python3 --version`、`docker info` 和 `docker compose version` |
| 等待 WSL 中的 Docker | Windows 启动器会等待约两分钟。超时后检查 Docker Desktop 的 WSL Integration 是否已对默认发行版启用 |
| 镜像构建失败 | 从日志首个失败步骤区分 Git、镜像仓库与安装包下载。先恢复访问，再重试。UniVPN 还要核对 GUI Dockerfile 和构建目录 |
| 快捷方式失效 | 把仓库放在固定目录，然后从该目录运行 `.\install.cmd --shortcuts`。如有同名的其他程序快捷方式，请先自行改名 |
| UniVPN 在等待 | 按 [状态表](recovery.md) 区分父通道离线、内层网关不可达、等待认证和业务探测失败 |
| 唤醒后 UniVPN 仍有路由但不可用 | 运行 `python3 split.py status`。`stale_tunnel` 表示已确认上游断链。`unresponsive` 表示上游连接仍在但多项探测全部失败。核对 `checks` 和 `forwarding`，见[唤醒后仍有路由但连不上](recovery.md#唤醒后仍有路由但连不上) |
| 验证分流失败 | 核对 Windows 混合端口及 WSL 回环可达性。TLS 目标应使用证书对应的域名。排查时先用容器 SOCKS 做对照，见 [Clash 接入](clash-verge.md) |

## 定位问题

| 现象 | 检查 |
| --- | --- |
| 等待登录或建立隧道 | 根据隧道状态推断，无法直接读取 MFA 结果。若已登录，点「刷新」，用 `docker exec vpn-<id> ip -4 route show dev utun7` 检查隧道路由 |
| 等待代理或内网服务恢复 | 已检测到隧道。检查探测服务的端口、SSH banner 或 TLS 握手，观察是否转为「正在同步路由」或「在线」 |
| 刷新失败或长期停在同步路由 | 检查网关和 Mihomo 日志。升级项目后需在安装向导勾选「构建或更新镜像」并重新部署以更新网关接口 |
| 网页能打开，客户端提示核心服务异常 | 先检查 `docker exec -u sangfor vpn-<id> test -x /usr/share/sangfor/aTrust/resources/bin/aTrustAgent`。如果权限正常，查看 `docker top vpn-<id> -eo pid,comm,stat,wchan`。进程长期处于 D 状态时，检查 WSL 内核日志中的阻塞调用，避免频繁尝试登录 |
| IP 能用，域名失败 | 先点「刷新」清空网关解析缓存。用 `curl --proxy socks5h://127.0.0.1:22811 --noproxy "" -I https://portal.campus.example/` 对照。按[隧道 DNS](configuration.md#隧道-dns)核对通道的 DNS 地址、服务域名后缀和客户端日志格式。Windows 返回 Fake-IP 属于预期行为。不要公开日志原文 |
| 机构公网子域失败 | 开启 Clash 脚本后，在网关容器中运行 `docker exec mvsplit-app-1 python -c "import socket; socket.create_connection(('host.docker.internal',22812),3).close()"`。检查 Docker Desktop 能否访问 Windows 回环监听。端口不通时保留原脚本，先排查 Docker 网络 |
| 网关管理页打不开 | 在 WSL 检查 `curl --noproxy '*' http://127.0.0.1:22810/api/auto-routes` 和 `docker compose --project-directory ~/.local/share/multi-vpn-split ps`。修改过端口时替换示例值 |
| WSL 应用没有走 VPN | 先区分 WSL 是否能访问 Docker 发布端口，以及应用是否进入 Windows 的 Clash。镜像网络下可测试 Windows 的回环代理。NAT 下回环地址可能仅指向 WSL。可给单个命令显式指定可达的 SOCKS 端口。内部代理仅接受 VPN 目标，不适合作为全局代理 |
| 规则集未更新 | 检查管理页的最后同步时间、Clash 的规则提供者和本地端口。在 Wi-Fi、网线或 WSL 网络变化后重跑 `up`，刷新直连网段 |

参考 [WSL 网络模式](https://learn.microsoft.com/windows/wsl/networking) 和 [Docker Desktop 网络](https://docs.docker.com/desktop/features/networking/)。不要为了排障将管理页、VNC 或回送代理绑定到所有网卡。
