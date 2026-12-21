# 安全边界

仅在可信的个人电脑上使用。管理页可以控制带有 [Docker socket](https://docs.docker.com/engine/security/) 权限的网关，且没有独立用户认证。本机应用、能进入 Docker 网络的容器以及有 Docker 权限的用户都属于信任范围。不要用于共享服务器，不要将管理页放到公网、局域网、隧道转发或共享反向代理后面。

- Compose 仅向 `127.0.0.1` 发布端口，aTrust 的动态桌面端口同样绑定回环。VPN 客户端需要 `NET_ADMIN` 和 `/dev/net/tun`。使用维护中的 Docker Desktop，并核实实际监听范围。[Docker 端口发布说明](https://docs.docker.com/engine/network/port-publishing/) 列出了旧版 Docker 对回环端口的限制。
- Chromium 按上游容器方式运行，带有 `--no-sandbox`。仅用于可信的机构登录流程，不要用来日常浏览。登录 URL、管理 API 响应和 noVNC 链接可能包含敏感信息。
- 容器内 SSH/TLS 探活只检查服务可达性，不发送用户凭据，不验证 TLS 证书身份。经 Clash 的 TLS 验证使用系统信任库。UniVPN 默认启用客户端证书检查。仅在明确配置[启动指纹例外](docs/univpn.md)时，才会在该专用容器内关闭客户端检查。
- `~/.config/multi-vpn-split/settings.toml` 保存地址、路由和可选的网关指纹。WSL 的 `~/.local/share/multi-vpn-split` 内含控制器密钥、VNC 口令、网络和运行配置。Docker 卷可能包含会话、设备标识、浏览器缓存和客户端保存的密码。`stop` 不清除它们。不要把运行目录、镜像、卷、抓包、实际规则集、完整日志或生成的 Clash 脚本上传到 GitHub。
- 报告漏洞时优先使用 GitHub 私密漏洞报告（如已启用）。公开 issue 仅提供已脱敏的最小复现。凭据误发后请撤销会话并轮换凭据。
