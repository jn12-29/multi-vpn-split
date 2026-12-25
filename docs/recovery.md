# 断线、唤醒与 UniVPN 自动恢复

网关根据实际隧道和内网探测判断在线状态。aTrust 掉线后，固定 IP 和域名也受离线拒绝规则约束。父通道的 HTTP 代理拒绝新的下级连接，桌面和登录会话保留。父通道重新通过探测后才开放代理。UniVPN 直连网关和经默认路由外出的路径受容器内路由策略限制。

监控循环发现时间跳变时会重新检查出口限制、清除域名分类缓存、强制探测通道并重新判断依赖。VPN Hub 窗口打开时还监听 Windows 唤醒事件，更新 WSL 直连网段并发起刷新。关闭窗口后仍有容器侧监控。支持联网待机的电脑可能全程运行，未出现时间跳变时网关继续常规检查。用户主动停止的通道保持停用。机构撤销会话或要求 MFA 时仍需登录。

## 资源保护

在 WSL 的 `~/.config/multi-vpn-split/settings.toml` 中调整以下默认值。保存后重新启动通道。升级旧版本时需先通过安装向导更新网关镜像。限制分别作用于每个托管的 VPN 客户端容器，不更改整个 WSL 的资源设置。

| `[protection]` 字段 | 默认值 | 作用 |
| --- | ---: | --- |
| `pids_limit` | 1024 | 进程和线程总数上限 |
| `memory_mb` | 3072 | 内存上限，单位 MiB。内存加交换空间上限为两倍 |
| `cpus` | 2 | CPU 配额，可用小数 |
| `dante_max` | 160 | Dante 进程数达到该值时熔断 |
| `dante_growth` | 60 | 相邻两次采样间增加的进程数达到该值时熔断 |
| `sample_seconds` | 5 | 独立于连通性探测的采样间隔 |
| `cooldown_seconds` | 60 | 熔断后暂停分流的时间 |
| `resume_gap_seconds` | 15 | 两次采样间隔达到该值时按唤醒处理 |

配置应满足 `dante_growth <= dante_max < pids_limit` 和 `sample_seconds < resume_gap_seconds`。Chromium 和 VPN 客户端也会消耗线程与内存。可用 `docker stats --no-stream` 检查日常占用后再降低上限。

熔断时网关隔离异常通道并终止 Dante 进程，保留 VPN 客户端。aTrust 的代理在冷却后重新启动并重新探测，UniVPN 由镜像内 supervisord 管理代理。面板显示「代理负载过高，暂时隔离」时可在网关日志中搜索 `Dante circuit`。

## 嵌套客户端重连

**手动重连**。在运行中的通道旁点「立即重连」，或执行 `python3 split.py reconnect --channel UniVPN`。每次只指定一个通道。UniVPN 会复用在线的父通道，在父通道未就绪时先等待其上线。重连会跳过探测倒计时、重启冷却和退避，仍受资源隔离与证书校验约束。自动恢复关闭时也可手动操作。重连会中断该通道的 SSH 等现有连接。保留配置卷不能保证机构会话仍有效。

重连 aTrust 时只停止并原地启动选中的客户端。依赖它的 UniVPN 会短暂失去上游，不会被标记为停用。希望停止整条依赖链时，点父通道「停止」。单独启动父通道不会唤起已明确停止的 UniVPN。

已配置 `[nested]` 时，管理容器负责恢复现有的 UniVPN。首次部署、父通道 ID 改变后重新绑定，以及主动停用后的再启用，都使用 `python3 split.py up --channel UniVPN`。关闭桌面面板不影响网关巡检。当前支持一个 UniVPN 和任意一个已配置的 aTrust 父通道。

在 WSL 的 `~/.config/multi-vpn-split/settings.toml` 中修改以下独立表，再执行 `up --channel UniVPN`。下列值也是省略此表时的默认值。

```toml
[recovery]
enabled = true
check_interval = 20
retry_intervals = [5, 15, 30, 60, 120]
login_timeout = 90
stale_tunnel_timeout = 90
unresponsive_timeout = 120
restart_cooldown = 600
```

时间以整数秒计。`check_interval` 控制恢复检查间隔。重试延迟按列表递增，耗尽后沿用末项，连接成功后重置。检查和探测本身也需要时间。`enabled = false` 关闭网关自动恢复，保留手动启动、Windows 登录启动以及路由探测。aTrust 仍由 Docker 和厂商客户端管理。

### 唤醒后仍有路由但连不上

当父通道在线、下级出口保护正常且有有效路由时，UniVPN 的专属分流继续生效。主探测失败时仍允许实际业务尝试连接。父通道不可用、隧道路由消失或资源保护熔断时，已知内网网段改为拒绝转发。

当前容器已记录认证成功或曾通过业务探测时，网关根据父容器到 `nested.gateway:nested.port` 的 TCP 状态决定是否重启。可在「端口与恢复策略」调整等待时间。两个故障阈值均可单独设为 0 关闭。

- 连接数为零时，等待 `stale_tunnel_timeout` 秒。上游连接重现会取消断链计时。
- 仍有连接时，须配置[辅助探测](univpn.md#辅助探测)，且所有探测连续失败至少 `unresponsive_timeout` 秒。目标超出隧道路由或 ICMP 工具不可用时，不计为全部失败。

任一探测成功都会取消对应故障计时。无法查询上游连接时不启动重连。到期后在下一次检查中确认故障，经过父代理预检网关和已配置的证书指纹，重启一次。重启后要等主探测成功才能再次自动重启，两次重启至少相隔 `restart_cooldown` 秒。计时保存在管理进程内，重启管理容器会重新计时。

运行 `python3 split.py status` 查看 `authenticated`（本次容器启动后观察到认证成功）、`tunnel`（有隧道路由）、`forwarding`（专属分流生效）及 `online`（主探测通过）。`stages_s` 记录自容器启动至各阶段的秒数。认证时间取自兼容的 UniVPNCS 日志，客户端未提供该事件时无法确认认证时间。隧道和业务时间是网关首次观测时间，管理容器重启后可能晚于实际就绪时间。用 `docker logs --since 30m mvsplit-app-1 2>&1 | grep UniVPN` 查看探测耗时、状态变化和重启原因。探测编号 0 表示主探测。

| 状态 | 行为 |
|---|---|
| `waiting_parent` | 等待父通道在线且隧道有路由。需要认证时从面板进入父通道登录页 |
| `gateway_unreachable` / `start_failed` | 无法经父代理连到网关或容器启动失败，按退避计划重试。`retry_at` 是下一次尝试的 Unix 时间 |
| `reconnecting` | 曾经在线的客户端丢失隧道路由后，先留出 `login_timeout` 让客户端自行恢复。仍未恢复时，经父代理预检成功后重启一次 |
| `starting` / `login_required` | 新启动的客户端在等待期内没有建立隧道，保留登录窗口并提示人工检查。此状态由超时推断，无法直接识别厂商的 MFA 窗口 |
| `stale_tunnel` | 隧道路由仍在，业务探测失败且父代理到网关的 TCP 连接已断开。`retry_at` 是最早可重连的 Unix 时间 |
| `waiting_tunnel` | 已记录认证成功，等待隧道建立 |
| `unresponsive` | 上游 TCP 连接仍在，主探测和辅助探测全部失败，等待复查 |
| `restart_cooldown` | 已达到重启条件，尚未到允许重启的时间 |
| `probe_failed` | 有隧道路由但业务探测失败，暂未满足自动重连条件，保留会话并继续探测 |
| `certificate_changed` / `profile_changed` | 证书指纹不符或已保存账号属于另一网关，停止启动。先核实变更，避免自动使用错误的账号 |
| `stopped` | 已主动停用，监测程序不再启动该通道 |

用 `python3 split.py stop --channel UniVPN` 停用并保留配置卷。正在运行的容器中，厂商客户端或镜像自身仍可能执行重连。管理器只接管容器生命周期。更换机构前请通过客户端清除旧账号，并为新网关准备独立的空配置卷。

[返回 UniVPN 配置](univpn.md) · [检查网络问题](troubleshooting.md)
