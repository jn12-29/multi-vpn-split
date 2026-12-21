# 上游与许可证

Multi VPN Split 自有代码使用 [MIT](LICENSE)。本仓库发布集成代码和补丁，不发布构建完成的 VPN 客户端、Docker 镜像或任何用户配置。

| 项目 | 用途 | 许可 |
| --- | --- | --- |
| [coxenlab/multi-vpn-gateway](https://github.com/coxenlab/multi-vpn-gateway/tree/0dfec57ee5730b0b31da284cf565dc660a223b1f) | 管理面、通道生命周期、Mihomo 配置与上游测试。`gateway.patch` 含上游代码 | [MIT](https://github.com/coxenlab/multi-vpn-gateway/blob/0dfec57ee5730b0b31da284cf565dc660a223b1f/LICENSE)，原版权声明见本仓库 LICENSE |
| [Hagb/docker-easyconnect](https://github.com/Hagb/docker-easyconnect/tree/e8fc56a7c518d83b6817e16713f765e3c652e3bf) | `browser.patch` 针对其 aTrust 构建和启动脚本 | [WTFPL v2](https://github.com/Hagb/docker-easyconnect/blob/e8fc56a7c518d83b6817e16713f765e3c652e3bf/LICENSE.txt) |
| [zx900930/docker-univpn](https://github.com/zx900930/docker-univpn/tree/9c53b792b0338bdae41d27ece1f8f17864edafce) | 可选 GUI 镜像接口参考 | [MIT](https://github.com/zx900930/docker-univpn/blob/9c53b792b0338bdae41d27ece1f8f17864edafce/LICENSE)，不涵盖厂商安装包 |
| [MetaCubeX/mihomo](https://github.com/MetaCubeX/mihomo) | 独立运行的分流内核 | [GPL-3.0](https://github.com/MetaCubeX/mihomo/blob/Meta/LICENSE) |
| [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev) | 用户自行安装的 Windows 客户端 | 见上游许可 |

上游开源许可证不授予 aTrust 或 UniVPN 厂商软件的再分发权。请单独核实安装包、第三方组件与镜像的来源和使用条件。本项目与上述厂商及机构无隶属关系。
