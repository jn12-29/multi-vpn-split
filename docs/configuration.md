# 配置通道

向导与命令行共用默认 WSL 发行版中的 `~/.config/multi-vpn-split/settings.toml`。运行目录位于 `~/.local/share/multi-vpn-split`，浏览器、设备资料和登录会话保存在 Docker 卷。请勿上传上述内容、实际生成的 Clash 脚本或日志。

## 选择一个起点

| 需求 | 向导填写方式 |
| --- | --- |
| 单个 aTrust | 添加一条通道。普通 GUI 登录无需勾选 Chromium |
| 两个 aTrust，其中一个使用 SSO | 添加 Campus 和 Research，只为 Campus 勾选 Chromium |
| 通过 Campus 再进实验室 | 在第二种配置上开启 UniVPN，父通道选 Campus。只启动 UniVPN 时会带起 Campus，Research 可保持原状 |

下面名称和地址都是示例，复制后务必改成自己的值。完整的端口与可选参数见 [settings.example.toml](../settings.example.toml)。

```toml
[local]
ui_port = 22810
proxy_port = 22811
return_port = 22812
desktop_port = 22813
exclude = ["192.168.1.0/24"]

[[channels]]
name = "Campus"
server = "https://vpn.campus.example/"
suffix = "campus.example"
probe = "tls://portal.campus.example:443"
chromium = true

[[channels]]
name = "Research"
server = "https://vpn.research.example:1443/"
suffix = "research.example"
probe = "ssh://jump.research.example:22"
```

## 字段

| 字段 | 填写方式 |
| --- | --- |
| `name` | 唯一名称。启动时按名称复用已保存的通道 |
| `server` | 机构 HTTPS 登录地址，不带账号、密码或临时令牌 |
| `suffix` | 机构域名后缀，不加 `*.`，如 `campus.example` |
| `probe` | 只能经该 VPN 访问的稳定服务，如 `tls://portal.campus.example:443` 或 `ssh://192.0.2.20:22`。必须指定端口 |
| `chromium` | 网页认证、SSO 或浏览器回调设为 `true`，普通 GUI 登录可省略 |
| `local.exclude` | 不交给 VPN 的本地 IPv4 网段。WSL NAT 下需补上 WSL 看不到的 Windows 物理局域网 |
| `nested` | 可选的 [UniVPN 父子通道](univpn.md)，默认关闭 |
| `verify` | 可选。Clash 分流测试使用的备用 TLS 或 SSH 地址，默认使用 `probe` |
| `local.clash_port` | Clash Verge 的实际混合端口。接入并验证后再保存 |
| `recovery` | 在「端口与恢复策略」中设置等待时间和重试间隔，详见[自动恢复](recovery.md) |
| `protection` | 可选。在 TOML 中设置每个 VPN 容器的资源上限、Dante 熔断和唤醒检查，向导保留这些设置 |

## 隧道 DNS

在向导「编辑 aTrust」中设置下列可选项，或在对应的 `[[channels]]` 表内添加。使用默认设置即可配合常见的 Clash Fake-IP 地址池。

```toml
dns_server = "198.18.255.1"
dns_cache_seconds = 20
fake_ip_ranges = []
```

- `dns_server` 是当前 aTrust 虚拟网卡接管的内部 DNS IPv4 地址。查询须经 `utun7`，且客户端须在 `dnsproxyAccess.log` 给出匹配的 A 记录分类。请勿填公共 DNS 或宿主机 DNS。
- `dns_cache_seconds` 限制成功的隧道解析可复用多久，实际使用它与 DNS TTL 中的较小值。设为 0 可逐次查询。刷新、唤醒及路由变动会清空缓存。
- `fake_ip_ranges` 在默认的 `198.18.0.0/15` 之外添加宿主机合成地址池，例如 `["192.0.2.0/24"]`。这些网段也从自动生成的 IP 路由中排除。aTrust 明确签发的隧道虚拟地址仅用于所属通道。

## 端口与探测

四个本机端口依次对应管理台、容器内部 SOCKS 代理、Clash 回送、UniVPN 桌面。端口必须互不相同，范围是 1024 到 65535。默认只在本机回环使用。局域网和 VPN 地址重叠时，优先核实 `exclude`，不要把需要访问的内网段一并排除。

先找一个未连接 VPN 时不可用、连接后长期可用的服务。SSH 探测要求返回协议标识，TLS 探测需要握手成功。不要填公共登录门户，否则可能把断线误判为在线。通过 Clash 验证 TLS 时还要求系统信任证书且主机名匹配，可用 `verify` 指向另一个可信服务。

编辑同名通道的服务器、探测值或登录类型后，启动器会核对管理台记录。冲突时先在管理台核对，再决定如何处理原通道。移出向导配置不会删除已有容器。调整服务地址或端口后重新生成 Clash 脚本。
