# 通过父通道启动 UniVPN

需要先连接一个 aTrust 才能到达 UniVPN 网关时，使用 `[nested]`。UniVPN 的客户端、桌面和 SOCKS 服务都运行在 Linux 容器内，不要求安装 Windows UniVPN。

## 准备镜像

自行提供有使用许可的 UniVPN Linux GUI 客户端及兼容镜像。参考 [docker-univpn 的 GUI Dockerfile](https://github.com/zx900930/docker-univpn/blob/9c53b792b0338bdae41d27ece1f8f17864edafce/Dockerfile)。该上游仓库包含安装包，请先确认有权获取、核验来源和版本。本项目不代为拉取或分发 UniVPN 镜像。

## 在向导中安装

1. 准备经过审核的 GUI 版 `Dockerfile` 及它所引用的文件，按 Dockerfile 规定的名称和相对路径放好你获准使用的安装包。只选择此构建目录，不要选择包含个人配置或其他项目的上级目录。
2. 在安装向导第三步勾选「通过父通道连接 UniVPN」。父通道选择能访问内层网关的 aTrust，镜像填本地标签，如 `local/univpn:10781.21.0.0831`。
3. 已构建过镜像时使用默认的「使用已有镜像」。需要构建时点「选择构建目录」，最后一步核对路径再点「保存并部署」。向导会在默认 WSL 中执行该目录的 Dockerfile。项目不下载或分发 UniVPN 安装包。

![UniVPN 示例配置](nested.png)

如需单独构建，在 WSL 中进入同一目录执行以下命令。

```bash
docker build -t local/univpn:10781.21.0.0831 .
```

镜像需提供 Python 3、supervisord、用户 `vpnuser`、模板 `/usr/local/UniVPN/sysconfig.ini`、noVNC 6901 和 Dante 1080。配置卷挂载到 `/home/vpnuser/UniVPN`。其他版本的路径、INI 字段、代理类型或网卡名可能不同。

## 配置与验证

如果使用命令行，在 `settings.toml` 末尾启用示例中的整个 `[nested]` 段。`parent` 必须匹配一条 aTrust 的 `name`。`gateway` 是父网内可达的 IPv4 地址。`probe` 填写仅能从下级网络访问的 SSH 或 TLS 服务的 IP 和端口。接口填客户端实际创建的网卡，如 `cnem_vnic`。

1. 运行 `python3 split.py up`。父通道通过探测后，启动器才会启动 UniVPN，客户端使用父容器 `vpn-<id>:8888` 作为 HTTP 代理。初始配置采用自适应隧道并启用路由覆盖。
2. 首次登录在 [本地桌面](http://127.0.0.1:22810/local/univpn) 完成。确认网关、证书和代理设置。是否记住密码、自动登录，由你在客户端内按机构政策选择。证书异常时请先向管理员核实证书链。
3. 检查 `python3 split.py status`。父通道在线、下级接口有 IPv4 路由且经下级 SOCKS 探测成功后才显示 UniVPN 在线。再用内网实际业务服务验证。只在容器内测试 ICMP 时可用 `docker exec mvsplit-univpn-1 ping -c 3 192.0.2.48`，需要镜像提供 ping 和目标允许响应。

### 辅助探测

在向导第三步用英文逗号分隔多个地址，或在已有的 `[nested]` 表中设置下列字段。仅配置你获准访问、平时能稳定响应且属于下级隧道路由的 IPv4 目标。

```toml
probe = "ssh://192.0.2.48:22"
health_probes = ["icmp://192.0.2.48", "tcp://192.0.2.49:443"]
```

主探测决定业务是否在线和 Clash 验证结果。主探测失败后才执行辅助探测。可选 `icmp`（镜像需提供 ping）、`tcp`（建立连接）、`ssh`（读取 SSH 标识）和 `tls`（完成握手）。ICMP 绑定隧道网卡，其余经下级 SOCKS。按配置顺序查看 `checks`。建议选择不同主机。同一台机器的多个协议能区分服务故障，但该机器关机也可能触发一次重连。省略辅助探测时，仍有上游 TCP 连接就不会因单一业务故障重启。

## 自动恢复

配置方法和各状态的含义见[自动恢复](recovery.md)。需要更换机构时先处理旧账号和会话卷。

## 仅限专用网关的启动指纹例外

默认保留客户端证书检查。优先让管理员修复证书链。仅当机构明确允许、已经独立核实证书且接受以下风险时，才在 `[nested]` 中设置 `startup_pin_instead_of_client_check` 为网关叶证书 DER 的 SHA-256 指纹（64 位小写十六进制，无冒号）。

每次启动 UniVPN 容器时，初始化程序先经父通道的 HTTP CONNECT 建立独立 TLS 连接。指纹不符时退出码为 42，客户端不会启动。匹配时关闭该容器的客户端证书警告。**预检不覆盖随后的登录连接和运行中的重连**。不要在该容器使用其他网关。变更或移除该选项前先执行 `stop --channel UniVPN`，修改后运行 `up --channel UniVPN`。证书更换时先联系管理员核实，切勿自动接受新指纹。
