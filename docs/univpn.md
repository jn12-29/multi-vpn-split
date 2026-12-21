# 通过父通道启动 UniVPN

需要先连接一个 aTrust 才能到达 UniVPN 网关时，使用 `[nested]`。UniVPN 的客户端、桌面和 SOCKS 服务都运行在 Linux 容器内，不要求安装 Windows UniVPN。

## 准备镜像

自行提供有使用许可的 UniVPN Linux GUI 客户端及兼容镜像。参考 [docker-univpn 的 GUI Dockerfile](https://github.com/zx900930/docker-univpn/blob/9c53b792b0338bdae41d27ece1f8f17864edafce/Dockerfile)。该上游仓库包含安装包，请先确认有权获取、核验来源和版本。本项目不代为拉取或分发 UniVPN 镜像。

如已有经审核的上述源码和安装包，在其目录执行以下命令。使用 GUI 版 Dockerfile。

```bash
docker build -t local/univpn:10781.21.0.0831 .
```

镜像需提供 Python 3、supervisord、用户 `vpnuser`、模板 `/usr/local/UniVPN/sysconfig.ini`、noVNC 6901 和 Dante 1080。配置卷挂载到 `/home/vpnuser/UniVPN`。其他版本的路径、INI 字段、代理类型或网卡名可能不同。

## 配置与验证

在 `settings.toml` 末尾启用示例中的整个 `[nested]` 段。`parent` 必须匹配一条 aTrust 的 `name`。`gateway` 是父网内可达的 IPv4 地址。`probe` 填写仅能从下级网络访问的 SSH 或 TLS 服务的 IP 和端口。接口填客户端实际创建的网卡，如 `cnem_vnic`。

1. 运行 `python3 split.py up`。父通道通过探测后，启动器才会启动 UniVPN，客户端使用父容器 `vpn-<id>:8888` 作为 HTTP 代理。初始配置采用自适应隧道并启用路由覆盖。
2. 首次登录在 [本地桌面](http://127.0.0.1:22810/local/univpn) 完成。确认网关、证书和代理设置。是否记住密码、自动登录，由你在客户端内按机构政策选择。证书异常时请先向管理员核实证书链。
3. 检查 `python3 split.py status`。父通道在线、下级接口有 IPv4 路由且经下级 SOCKS 探测成功后才显示 UniVPN 在线。再用内网实际业务服务验证。只在容器内测试 ICMP 时可用 `docker exec mvsplit-univpn-1 ping -c 3 192.0.2.48`，需要镜像提供 ping 和目标允许响应。

## 自动恢复

已配置 `[nested]` 时，管理容器负责恢复现有的 UniVPN。首次部署、父通道 ID 改变后重新绑定，以及主动停用后的再启用，都使用 `python3 split.py up --channel UniVPN`。关闭桌面面板不影响网关巡检。当前支持一个 UniVPN 和任意一个已配置的 aTrust 父通道。

在 WSL 的 `~/.config/multi-vpn-split/settings.toml` 中修改以下独立表，再执行 `up --channel UniVPN`。下列值也是省略此表时的默认值。

```toml
[recovery]
enabled = true
check_interval = 20
retry_intervals = [5, 15, 30, 60, 120]
login_timeout = 90
```

所有时间均为正整数秒。`check_interval` 控制恢复检查间隔。重试延迟按列表递增，耗尽后沿用末项，连接成功后重置。检查和探测本身也需要时间。`enabled = false` 关闭网关自动恢复，保留手动启动、Windows 登录启动以及路由探测。aTrust 仍由 Docker 和厂商客户端管理。

| 状态 | 行为 |
|---|---|
| `waiting_parent` | 等待父通道在线且隧道有路由。需要认证时从面板进入父通道登录页 |
| `gateway_unreachable` / `start_failed` | 无法经父代理连到网关或容器启动失败，按退避计划重试。`retry_at` 是下一次尝试的 Unix 时间 |
| `reconnecting` | 曾经在线的客户端丢失隧道路由后，先留出 `login_timeout` 让客户端自行恢复。仍未恢复时，经父代理预检成功后重启一次 |
| `starting` / `login_required` | 新启动的客户端在等待期内没有建立隧道，保留登录窗口并提示人工检查。此状态由超时推断，无法直接识别厂商的 MFA 窗口 |
| `probe_failed` | 有隧道路由但业务探测失败，保留会话，继续探测 |
| `certificate_changed` / `profile_changed` | 证书指纹不符或已保存账号属于另一网关，停止启动。先核实变更，避免自动使用错误的账号 |
| `stopped` | 已主动停用，监测程序不再启动该通道 |

用 `python3 split.py stop --channel UniVPN` 停用并保留配置卷。正在运行的容器中，厂商客户端或镜像自身仍可能执行重连。管理器只接管容器生命周期。更换机构前请通过客户端清除旧账号，并为新网关准备独立的空配置卷。

## 仅限专用网关的启动指纹例外

默认保留客户端证书检查。优先让管理员修复证书链。仅当机构明确允许、已经独立核实证书且接受以下风险时，才在 `[nested]` 中设置 `startup_pin_instead_of_client_check` 为网关叶证书 DER 的 SHA-256 指纹（64 位小写十六进制，无冒号）。

每次启动 UniVPN 容器时，初始化程序先经父通道的 HTTP CONNECT 建立独立 TLS 连接。指纹不符时退出码为 42，客户端不会启动。匹配时关闭该容器的客户端证书警告。**预检不覆盖随后的登录连接和运行中的重连**。不要在该容器使用其他网关。变更或移除该选项前先执行 `stop --channel UniVPN`，修改后运行 `up --channel UniVPN`。证书更换时先联系管理员核实，切勿自动接受新指纹。
