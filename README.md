# Multi VPN Split

[![Tests](https://github.com/jn12-29/multi-vpn-split/actions/workflows/test.yml/badge.svg)](https://github.com/jn12-29/multi-vpn-split/actions/workflows/test.yml)
[![MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

在 Windows 上让多个 aTrust 同时在线。每个客户端独占一个 Docker 容器，网页登录在容器内的 Chromium 完成。需要通过校园网再进入实验室时，可以让 UniVPN 等校园网连通后自动启动。Windows 仍由 Clash Verge 负责分流。

适合有权访问多个机构内网、希望保留现有订阅和 TUN 设置的个人电脑。首次配置需要填写每个机构的登录地址、域名后缀和一个可探活的内网服务。后续由隧道路由和 aTrust 的 DNS 决策更新分流，无需逐个登记站点。

![VPN Hub 桌面面板，使用虚构示例数据](docs/panel.png)

## 快速开始

1. 准备 Windows 11 x86-64、默认 WSL2 发行版、Docker Desktop 和 Clash Verge。WSL 需要 Python 3.11+、Git、iproute2 和 Docker 集成。[安装准备与命令行方式](docs/installation.md)
2. 将仓库克隆或解压到固定的 Windows 目录。双击 **[install.cmd](install.cmd)**，Windows 端由 uv 准备向导依赖。若缺少 uv，可选择通过 winget 安装。
3. 逐条添加 aTrust，网页登录勾选 Chromium。只在需要第二层网络时填写 UniVPN。向导默认创建开始菜单入口，桌面和开机自动连接默认关闭。
4. 点「保存并部署」，等待构建、启动并完成机构登录。确认各通道在线后，[接入 Clash Verge](docs/clash-verge.md)，再点「验证分流」。

安装器不修改 Clash 配置、系统代理、防火墙或 Windows 服务。网关可使用 Docker socket，管理页面仅供受信任的本机使用。部署前请阅读[安全边界](SECURITY.md)和[上游与许可证](NOTICE.md)。

## 选择你的场景

| 目标 | 操作 |
| --- | --- |
| 单个 aTrust | [填写一条通道](docs/configuration.md)，无需 UniVPN |
| 多个 aTrust | 每个机构一条，使用不同的域名后缀。支持混用普通客户端与 Chromium |
| 通过校园网进入实验室 | 在第三步选择父通道，并提供[已有 UniVPN 镜像或本地 GUI 构建目录](docs/univpn.md) |
| 已有部署 | 在项目目录用 PowerShell 执行 `.\install.cmd --adopt`，沿用现有配置和会话 |
| 更改桌面或开机入口 | 在面板中点「安装与管理 → 快捷方式管理」，或执行 `.\install.cmd --shortcuts` |
| 检查环境 | 执行 `.\install.cmd --doctor`，参照[故障排查](docs/troubleshooting.md) |
| 退出使用 | [恢复 Clash 后运行卸载程序](docs/uninstall.md)，默认保留个人配置和会话卷 |

## 日常使用

打开开始菜单中的 **VPN Hub**。每条通道按照客户端运行状态显示「启动」或「立即重连」。关闭窗口不会断开连接。

| 操作 | 结果 |
| --- | --- |
| 启动 / 全部启动 | 复用已经运行的客户端。选择 UniVPN 会先启动或复用其父通道 |
| 立即重连 | 中断所选客户端的现有连接，复用原容器和配置卷。重连父通道会暂时影响下级连接。重连 UniVPN 先校验父通道、网关和已配置的证书指纹，跳过自动恢复等待和重启冷却 |
| 停止 | 保留配置和会话卷并记住停用选择。停止父通道会先停止 UniVPN，单独停止 UniVPN 不影响父通道 |
| 登录 | 打开客户端桌面，供人工认证或查看客户端提示 |

等待认证或恢复时，可直接选择另一项通道操作。面板会结束上一次等待，已启动的容器继续运行。「在线」来自隧道和路由探测，「Clash 已验证」表示面板本次运行期间通过了实际服务验证。

「刷新」会立即重新探测通道并同步网关路由。「验证分流」会经 Windows Clash 访问配置的内网服务。登录后显示「等待代理或内网服务恢复」时，先点「刷新」，无需重复登录。面板日志位置见[故障排查](docs/troubleshooting.md)。

UniVPN 主探测失败时，只要父通道在线、隧道路由和出口保护仍有效，内网流量继续走 UniVPN。失去通道时网关拒绝对应流量，避免回落到公网。每个 VPN 容器都有资源上限。进程数异常时网关会暂停转发并自动复查，详见[断线、唤醒与资源保护](docs/recovery.md)。

Clash 可继续使用 Fake-IP。网关在对应的 aTrust 容器内查询域名，把确认过的隧道地址直接交给 SOCKS。可在[通道设置](docs/configuration.md#隧道-dns)中调整 DNS 服务器、缓存上限和额外的 Fake-IP 网段。

双击 `connect.cmd` 直接启动全部。以下命令在 WSL 项目目录执行。

```bash
python3 split.py up --channel Research
python3 split.py up --channel Campus --channel Research
python3 split.py up --channel UniVPN
python3 split.py reconnect --channel UniVPN
python3 split.py verify --channel UniVPN
python3 split.py status
python3 split.py stop --channel UniVPN
python3 split.py up --resume
```

停用父通道时联动停用 UniVPN。单独启用父通道不会恢复明确停用的子通道。手动「全部启动」重新启用全部，Windows 登录启动使用 `--resume`。Docker 自身的容器恢复策略仍然生效。关机后能否免登录取决于客户端及机构认证策略。

## 适用范围

当前按 IPv4 和 TCP 自动分流，依赖 aTrust 的 `utun7` 和 DNS 日志格式。一个 Docker 引擎运行一套部署，支持多条 aTrust 和一条可选的嵌套 UniVPN。暂不自动学习 IPv6 路由，也不提供通用 UDP 或 ICMP 转发。

[架构与开发](docs/architecture.md) · [自动恢复参数](docs/recovery.md) · [更新与卸载](docs/uninstall.md)
