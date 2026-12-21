# UniVPN 自动恢复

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

[返回 UniVPN 配置](univpn.md) · [检查网络问题](troubleshooting.md)
