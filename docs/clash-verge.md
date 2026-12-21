# 接入 Clash Verge

先让 VPN Hub 显示所需通道在线。保留已有订阅和原有扩展脚本的副本，选择规则模式。使用支持脚本、逻辑规则和 HTTP rule provider 的 Mihomo 内核。

## 1. 先单独测试容器出口

在 WSL 项目目录运行以下命令，地址换成真实的内网站点，端口换成自己的配置。

```bash
python3 split.py status
curl --noproxy '*' http://127.0.0.1:22810/clash/auto.yaml
curl --proxy socks5h://127.0.0.1:22811 --noproxy "" -I https://portal.campus.example/
```

确认通道 `online` 为 true、规则集包含目标域名后缀和网段、内网站点有预期响应。跳转到机构统一登录页也可能是正常响应。此阶段失败先查[排障指南](troubleshooting.md)。

## 2. 合并扩展脚本

在向导完成页点「复制 Clash 脚本」。也可以在 WSL 运行 `python3 split.py clash`，复制整个输出。生成的内容含本机端口和机构地址，请勿公开。

在 Clash Verge 当前生效的订阅或全局扩展脚本中编辑。只选一个生效位置。保留原内容的副本，避免与已有的 `mvsplit`、`mvsplit-auto` 名称冲突。

| 当前脚本 | 如何处理 |
| --- | --- |
| 空白或只有空的默认函数 | 粘贴完整输出，保存并重载 |
| 有自己的 `main` | 只追加生成结果里的 `withMultiVpn` 函数。保留原有处理逻辑，把原返回对象传给它。文件内只留一个 `main` |
| 已有旧版 VPN Hub 脚本 | 替换旧的 `withMultiVpn` 函数，保留原调用位置，不要再追加一次 |

例如原函数最后返回 `config`，合并后结构如下。此片段仅展示调用位置。

```js
function main(config, profileName) {
  // Keep the existing transformations here.
  return withMultiVpn(config);
}
// Append the generated withMultiVpn function here.
```

```mermaid
flowchart LR
    A[应用] --> B[Clash Verge]
    B -->|原有规则| C[普通公网]
    B -->|mvsplit-auto 命中| D[容器代理]
    D -->|内网| E[对应 VPN]
    D -->|机构公网| B
```

## 3. 验证分流

- 在向导中点「验证分流」，输入实际的 Clash 混合端口。全部通过才会把端口写进个人配置。以后可在面板重复验证。命令行用户可在 `[local]` 添加 `clash_port` 后执行 `python3 split.py verify`。
- 用 Windows 浏览器分别打开内网页面、同后缀的机构公网网站和普通公网网站，在连接面板检查路径。再用 WSL 或 SSH 客户端访问一个内网服务。
- 只有使用代理或进入 TUN 的应用会走分流。系统代理不能覆盖所有命令行程序。外部 ping 不经过 SOCKS，不能据此判断 TCP 分流。

验证命令从 WSL 经 Windows 回环混合端口发起。WSL NAT 下两边的回环可能不同，请按[排障说明](troubleshooting.md)检查。向导不会开启 Clash 局域网访问、重写系统代理或修改防火墙。

## 回退

先恢复原扩展脚本并重载，确认普通网络正常，再[停用或卸载](uninstall.md)。只停容器会留下仍命中缓存规则的流量。
