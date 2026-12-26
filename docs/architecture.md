# 架构与流量路径

```mermaid
flowchart LR
    A[Windows / WSL 应用] --> C[Clash Verge]
    C -->|原规则| O[直连或原代理]
    C -->|机构域名与内网 IP| M[容器内 Mihomo]
    M -->|域名| D[aTrust DNS 分类]
    D -->|内网| V[对应 aTrust]
    D -->|公网| R[回送端口] --> O
    M -->|IP 最长前缀| V
    M -->|下级网段| U[UniVPN]
    U -. 网关经父通道连接 .-> V
```

## 两层 Mihomo

Windows 脚本在原规则前加入两条规则。命中的本机或 TUN TCP 交给 `127.0.0.1:22811`。其他命中流量拒绝。回送端口、登录网关、Docker Desktop 后端以及 Tailscale 相关流量跳过这两条规则，继续使用原规则。脚本不更改原来的默认出口。

网关正常每轮等待至多 20 秒。启动、打开 aTrust 登录页、手动刷新或发现通道掉线后的 3 分钟内，仍有离线通道时每轮等待至多 4 秒。隧道出现后，尚未在线的通道会跳过探测失败缓存。网关串行执行定时同步和手动刷新，路由变动要等内层 Mihomo 确认才发布。UniVPN 恢复仍受独立的重试间隔控制。

面板自动读取快照。点「刷新」会调用本地 `POST /api/auto-routes/refresh`，等待通道探测和网关路由同步结束。Windows Clash 的 HTTP rule provider 仍按 30 秒周期更新。探测耗时和提供方缓存会增加延迟。

快照分别报告客户端运行状态和业务可用性。面板按 `running` 显示操作按钮，按 `online` 显示业务状态。手动重连 UniVPN 使用本地 `POST /api/auto-routes/reconnect`，与自动恢复、路由刷新串行执行。面板通过关闭 WSL 子进程的标准输入结束被替代的等待，保留已完成的容器操作。

同一 IP 前缀只保留一条规则。自动生成的拒绝项排在固定规则前，离线通道的固定目标也改为拒绝。aTrust 容器内通过 iptables 的 socket owner 和连接方向限制 SOCKS、HTTP 代理发起的非本机 TCP 连接，只允许走 `utun7`。网关定期检查规则，并将 OUTPUT 末尾连续重复的 aTrust DNS 跳转合并为一条，保留原有过滤链。嵌套容器使用 Linux 策略路由保留直连网段和专用路由，拒绝直连内层网关和走默认路由。

## 隔离网络测试

完成镜像构建后，在 WSL 的仓库目录执行 `uv run --no-project --with docker==7.1.0 python tests/network.py`。测试在独立的 Docker 内部网络中使用本地 Chromium 和网关镜像，不挂载个人配置或会话。它会模拟证书预检结果并验证子容器重连、停止与启动，切换模拟隧道与普通接口、启动真实 Dante 并触发熔断、检查嵌套路由与 DNS 限制，结束时移除测试容器和网络。Windows 整机睡眠需单独手动验证，观察面板唤醒日志与各通道恢复时间。

- **域名**。固定域名和后缀规则都经网关的 HTTP CONNECT 服务，按最长后缀选择通道。网关在对应容器内查询隧道 DNS，核对本次查询后的域名、记录类型、DNS 服务器和 aTrust 分类。仅对自动后缀规则，明确的 `outer` 才能通过回送端口交回原 Clash 规则。固定域名和健康检查必须取得隧道地址。网关不解密业务 TLS。
- **缓存**。域名请求和 SSH、TLS 健康检查共用按通道和主机隔离的解析结果。仅当 aTrust 标明 `tunnelFakeRc` 和 `fakeIP` 时接受合成网段内的地址。向 Dante 只传 IPv4，保留原域名用于 TLS。缓存命中后连接失败会重新解析一次，仅当隧道地址改变时重试。解析失败不会改写容器 hosts 或重启 Dante。
- **IP**。自动读取 VPN 网卡 IPv4 路由，扣除回环、WSL 已连接网络、Docker 网络、CGNAT、fake IP 池和显式排除网段。忽略默认路由。更长的前缀优先，同前缀优先 UniVPN，两个同级 aTrust 同时声明相同前缀时拒绝。固定规则在相同匹配精度下优先。
- **断线**。保留已学习的 IP 路由和配置后缀。断线期间对应机构的公网子域也可能暂时不可用。首次同步前、尚未学习的 IP、域名后缀之外的站点、绕过代理和 TUN 的流量仍由宿主网络处理。此工具不能替代网络访问控制或完整的断网保护。

## 进程与数据

- Windows 端的 VPN Hub 和安装向导调用默认 WSL 中的 `split.py`。面板退出后，容器继续运行。
- 每条 aTrust 使用独立容器。网关读取隧道状态并生成两层规则，UniVPN 通过指定父容器访问网关。管理容器执行[嵌套恢复](recovery.md)。
- 仓库放置代码和公开示例。个人设置、运行目录和会话卷的位置见[配置说明](configuration.md)。容器权限与本机信任范围见[安全边界](../SECURITY.md)。

## 开发与验证

在 WSL 运行以下命令。

```bash
python3 split.py check --config settings.example.toml
python3 split.py test
node tests/clash.cjs
```

在 Windows PowerShell 运行安装器测试。测试用临时目录代替真实的开始菜单、桌面和启动目录。

```powershell
uv run --with tomlkit==0.15.3 --with pywin32==312 python -X utf8 -m unittest discover -s tests -p test_setup.py
```

测试需要 `uv`、Node.js 和 GitHub/PyPI 访问。覆盖两个补丁的应用、上游网关测试、路由冲突、断线、配置和脚本合并。CI 不连接真实 VPN。`sources.py` 记录上游版本，`patches/` 修改集成点，`overlay/` 提供分流模块和面板。请使用虚构域名和文档示例 IP 提交问题及测试用例。
