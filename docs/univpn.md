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

父通道掉线时先恢复父通道，再执行 `up`。客户端要求重新认证时仍需登录。为避免误用已保存的账号，检测到网关变化时初始化脚本会停止。更换机构前请通过客户端清除旧账号，并为新网关准备独立的空配置卷。
