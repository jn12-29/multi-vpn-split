# 分流与排障

## 两层 Mihomo

Windows 脚本在原规则前加入两条规则。命中的本机或 TUN TCP 交给 `127.0.0.1:22811`。其他命中流量拒绝。回送端口、登录网关、Docker Desktop 后端以及 Tailscale 相关流量跳过这两条规则，继续使用原规则。脚本不更改原来的默认出口。

容器内网关约每 20 秒更新一次快照。Windows 的 HTTP rule provider 配置为每 30 秒刷新。探测耗时和提供方缓存会增加延迟。

- **域名**。对配置后缀内的目标，在对应容器内查询 aTrust 的 DNS，读取该次 A 记录响应的 `dt` 分类。隧道响应经该容器 SOCKS 连接，保留客户端自己的 fake IP 语义。明确的 `outer` 经 `host.docker.internal:22812` 返回原 Clash 规则。缺少可识别决策时终止连接。分类只看主机名，不解密业务 TLS。
- **IP**。自动读取 VPN 网卡 IPv4 路由，扣除回环、WSL 已连接网络、Docker 网络、CGNAT、fake IP 池和显式排除网段。忽略默认路由。更长的前缀优先，同前缀优先 UniVPN，两个同级 aTrust 同时声明相同前缀时拒绝。固定规则在相同匹配精度下优先。
- **断线**。保留已学习的 IP 路由和配置后缀。断线期间对应机构的公网子域也可能暂时不可用。首次同步前、尚未学习的 IP、域名后缀之外的站点、绕过代理和 TUN 的流量仍由宿主网络处理。此工具不能替代网络访问控制或完整的断网保护。

## 定位问题

| 现象 | 检查 |
| --- | --- |
| 登录成功但显示离线 | 确认探测服务能稳定完成 SSH banner 或 TLS 握手，端口正确。用 `docker exec vpn-<id> ip -4 route show dev utun7` 检查隧道路由 |
| 网页能打开，客户端提示核心服务异常 | 先检查 `docker exec -u sangfor vpn-<id> test -x /usr/share/sangfor/aTrust/resources/bin/aTrustAgent`。如果权限正常，查看 `docker top vpn-<id> -eo pid,comm,stat,wchan`。进程长期处于 D 状态时，检查 WSL 内核日志中的阻塞调用，避免频繁尝试登录 |
| IP 能用，域名失败 | 用 `curl --proxy socks5h://127.0.0.1:22811 --noproxy "" -I https://portal.campus.example/` 对照。确认后缀、客户端 DNS 地址 `198.18.255.1` 和 `dnsproxyAccess.log` 格式。不要公开日志原文 |
| 机构公网子域失败 | 开启 Clash 脚本后，在网关容器中运行 `docker exec mvsplit-app-1 python -c "import socket; socket.create_connection(('host.docker.internal',22812),3).close()"`。检查 Docker Desktop 能否访问 Windows 回环监听。端口不通时保留原脚本，先排查 Docker 网络 |
| 网关管理页打不开 | 在 WSL 检查 `curl --noproxy '*' http://127.0.0.1:22810/api/auto-routes` 和 `docker compose --project-directory ~/.local/share/multi-vpn-split ps`。修改过端口时替换示例值 |
| WSL 应用没有走 VPN | 先区分 WSL 是否能访问 Docker 发布端口，以及应用是否进入 Windows 的 Clash。镜像网络下可测试 Windows 的回环代理。NAT 下回环地址可能仅指向 WSL。可给单个命令显式指定可达的 SOCKS 端口。内部代理仅接受 VPN 目标，不适合作为全局代理 |
| 规则集未更新 | 检查管理页的最后同步时间、Clash 的规则提供者和本地端口。在 Wi-Fi、网线或 WSL 网络变化后重跑 `up`，刷新直连网段 |

参考 [WSL 网络模式](https://learn.microsoft.com/windows/wsl/networking) 和 [Docker Desktop 网络](https://docs.docker.com/desktop/features/networking/)。不要为了排障将管理页、VNC 或回送代理绑定到所有网卡。
