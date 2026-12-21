# Multi VPN Split

[![Tests](https://github.com/jn12-29/multi-vpn-split/actions/workflows/test.yml/badge.svg)](https://github.com/jn12-29/multi-vpn-split/actions/workflows/test.yml)
[![MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

在 Windows 上让多个 aTrust 同时在线。每个客户端独占一个 Docker 容器，网页登录在容器内的 Chromium 完成。需要通过校园网再进入实验室时，可以让 UniVPN 等校园网连通后自动启动。Windows 仍由 Clash Verge 负责分流。

适合有权访问多个机构内网、希望保留现有订阅和 TUN 设置的个人电脑。首次配置需要填写每个机构的登录地址、域名后缀和一个可探活的内网服务。后续由隧道路由和 aTrust 的 DNS 决策更新分流，无需逐个登记站点。

```mermaid
flowchart LR
    A[Windows / WSL 应用] --> C[Clash Verge]
    C -->|原规则| O[直连或原代理]
    C -->|机构域名与内网 IP| M[容器内 Mihomo]
    M -->|域名| D[aTrust DNS 分类]
    D -->|内网| V[对应 aTrust]
    D -->|公网| R[回送端口] --> O
    M -->|IP 最长前缀| V
    M -->|下级网段| U[UniVPN]
    U -. 网关经父通道连接 .-> V
```

## 环境与边界

- Windows 11 x86-64、Docker Desktop 的 Linux 容器和 WSL2 集成、默认 WSL 发行版内的 Python 3.11+、Git 和 `iproute2`。以下命令在 WSL 执行。把仓库放在 Windows 盘上可以直接双击 `connect.cmd`。
- Clash Verge 使用支持脚本、逻辑规则和 HTTP rule provider 的 Mihomo 内核，选择规则模式。只开系统代理时，只有使用代理的应用能被分流。需要覆盖更多应用时用已有的 TUN。
- 当前自动识别 **IPv4 和 TCP**，aTrust 接口为 `utun7`。每条通道一个互不包含的域名后缀。依赖 Linux 客户端的 DNS 日志格式。暂不支持按 IPv6 路由自动学习、转发 ICMP 或通用 UDP 隧道。
- 单台 Docker 引擎部署一套，应用可访问 Docker socket。使用前阅读 [安全边界](SECURITY.md) 和 [上游与许可证](NOTICE.md)。请遵守所在机构的接入、容器化及客户端许可规定。

## 首次配置

```bash
git clone https://github.com/jn12-29/multi-vpn-split.git
cd multi-vpn-split
python3 split.py init
```

编辑 WSL 中的 `~/.config/multi-vpn-split/settings.toml`。个人配置在仓库外，运行状态保存在 `~/.local/share/multi-vpn-split` 和 Docker 卷。替换[示例配置](settings.example.toml)中的地址，只有一个 VPN 时删除多余的 `[[channels]]` 段。

| 字段 | 填写方式 |
| --- | --- |
| `name` | 唯一名称。启动时按名称复用已保存的通道 |
| `server` | 机构 HTTPS 登录地址，不带账号、密码或临时令牌 |
| `suffix` | 机构域名后缀，不加 `*.`，如 `campus.example` |
| `probe` | 只能经该 VPN 访问的稳定服务，如 `tls://portal.campus.example:443` 或 `ssh://192.0.2.20:22`。必须指定端口 |
| `chromium` | 网页认证、SSO 或浏览器回调设为 `true`，普通 GUI 登录可省略 |
| `local.exclude` | 不交给 VPN 的本地 IPv4 网段。WSL NAT 下需补上 WSL 看不到的 Windows 物理局域网 |
| `nested` | 可选的 [UniVPN 父子通道](docs/univpn.md)，默认关闭 |

默认管理页、内部代理、Clash 回送和 UniVPN 桌面分别使用 `127.0.0.1` 的 `22810–22813`。如有占用，在构建前调整。先保持原 Clash 配置不变。

```bash
python3 split.py check
python3 split.py build
python3 split.py up
```

`check` 只检查格式和字段关系。`build` 在临时目录拉取固定提交、应用补丁、构建网关和重建通道所需的辅助镜像。普通 aTrust 按摘要拉取，选择 Chromium 时还会在本机从上游构建带浏览器的 aTrust 2.5.16.20。客户端包和基础镜像需能正常下载。

`up` 在 [管理页](http://127.0.0.1:22810/) 创建或复用通道。首次启动或登录过期时，约 35 秒后会尝试在 Windows 打开未就绪通道的登录页，也会打印链接。完成机构要求的登录或 MFA。超过十分钟命令退出，容器继续运行，可在管理页检查后重试。

## 验证后接入 Clash Verge

1. 确认 `python3 split.py status` 中每条所需通道均为 `online: true`，检查 [自动规则集](http://127.0.0.1:22810/clash/auto.yaml) 中有预期后缀和网段。
2. 在 WSL 用实际内网服务验证容器代理。`socks5h` 让代理端接收域名。先选择一个已知内网 HTTPS 页面。

   ```bash
   curl --proxy socks5h://127.0.0.1:22811 --noproxy "" -I https://portal.campus.example/
   python3 split.py clash
   ```

3. 备份当前 Clash Verge 扩展脚本。空脚本可粘贴命令输出的完整 JavaScript。已有 `main` 时，只追加 `withMultiVpn` 函数，并在原函数最后返回 `return withMultiVpn(config);`，其中 `config` 是原脚本处理完的配置对象。保留订阅和其余规则。请预留名称 `mvsplit`、`mvsplit-auto`。
4. 保存并重载。用浏览器分别打开内网站点、机构公网网站和普通公网网站。在 Clash 连接面板核对路径。按 IP 访问的 SSH 等应用需要使用代理或进入 TUN。外部 `ping` 无法验证 SOCKS 分流。
5. 可选。在 `[local]` 中填写 `clash_port`（Clash 混合端口），执行 `python3 split.py verify`。此后每次 `up` 都会从 WSL 通过 Clash 逐个验证服务，要求 WSL 能访问 Windows 回环端口。默认检查各自的 `probe`，SSH 要求返回协议标识，TLS 要求系统信任证书且主机名匹配。如果 aTrust 的内部探活目标使用自签证书，可给该通道另设 `verify = "tls://office.campus.example:443"`。

脚本只生成到标准输出。项目不会自动改写 Clash 文件、系统代理、Windows 服务、路由表或防火墙。无需开启 Clash 的局域网访问。WSL 和回送端口的条件见 [分流与排障](docs/routing.md)。

## 日常使用和回退

### <img src="assets/vpn-hub.png" width="24" alt=""> VPN Hub 桌面面板

用带 Tk 的 Windows Python 3.11+ 打开 `connect.pyw`。可以把下面的命令设为桌面快捷方式的目标，路径换成本机路径。将快捷方式命名为 `VPN Hub`，在「属性 → 更改图标」中选择仓库里的 [assets/vpn-hub.ico](assets/vpn-hub.ico)。

```text
"C:\path\to\pythonw.exe" "D:\path\to\connect.pyw"
```

打开面板时只读取配置和状态。点击管理台地址可打开网页，也可复制地址或进入单个通道的登录页。点击「全部启动」或某一行的「启动」时才按需启动 Docker Desktop 和默认路径下的 Clash Verge。关闭面板不会断开已连接的通道。

「在线」来自网关的隧道探测和路由信息。配置了 `local.clash_port` 时，启动会验证所选通道，也可以点「验证分流」单独检查全部通道。面板显示本次打开期间最近通过 Clash 验证的时间，通道离线后清除。失败时会展开日志。

要在 Windows 登录后自动连接，在 `shell:startup` 放入同一快捷方式并在目标末尾加 ` --background`。只有需要认证或启动失败时才显示窗口。后台启动使用 `up --resume`，跳过用脚本明确停用的通道和管理台中已停用的 aTrust。

### 按需启动

双击 `connect.cmd` 或在 WSL 执行 `python3 split.py up` 可以直接启动全部通道。按配置中的名称选择通道，可重复指定 `--channel`。

```bash
python3 split.py up --channel Research
python3 split.py up --channel Campus --channel Research
python3 split.py up --channel UniVPN
python3 split.py verify --channel UniVPN
python3 split.py stop --channel UniVPN
python3 split.py stop --channel Campus
python3 split.py up --resume
```

启动 UniVPN 会先启动或复用其父通道，单独验证 UniVPN 只检查内层目标。选择部分通道时会保留完整分流配置和其他已在线的通道。

`stop --channel UniVPN` 保留父通道。用脚本停父通道时也会停 UniVPN。主动停止的选择保存在本机状态目录，单独启动父通道不会连带恢复已停用的 UniVPN。手动点「全部启动」、双击 `connect.cmd` 或执行不带参数的 `up` 会重新启用全部通道。请用项目命令停用通道，直接停止 Docker 容器可能被判定为异常退出。

网关按 `[recovery]` 配置监测嵌套连接。父通道离线时等待，恢复后通过父代理检查内层网关。运行 `python3 split.py status` 查看恢复状态、重试时间和路由，详见[恢复策略与排障](docs/univpn.md#自动恢复)。

### 更新和回退

- 日常启动复用正在运行的 aTrust，正常停用后优先原地启动。除浏览器目录外，服务与设备资料也保存在通道卷内。关机后原进程、网络连接和内存不会保留，能否免登录取决于客户端及机构认证策略。
- 更新时在项目目录执行 `git pull --ff-only`、`python3 split.py build` 和 `python3 split.py up`。更新容器镜像后，已在线的 aTrust 客户端会保留到下次重建通道。
- 修改后缀或排除网段后再次执行 `up`。改端口或网关后重新生成 Clash 脚本。现有同名通道的地址、探测目标或类型不符时，先在管理页核对并处理旧通道。切换镜像类型前重新 `build`。
- 回退时先恢复备份的 Clash 脚本并重载，再执行 `python3 split.py stop`。只停容器会让 Clash 继续匹配缓存规则。停止保留会话卷，管理端和代理随之关闭。

## 开发

```bash
python3 split.py check --config settings.example.toml
python3 split.py test
node tests/clash.cjs
```

测试需要 `uv`、Node.js 和 GitHub/PyPI 访问。覆盖两个补丁的应用、上游网关测试、路由冲突、断线、配置和脚本合并。CI 不连接真实 VPN。`sources.py` 记录上游版本，`patches/` 修改集成点，`overlay/` 提供分流模块和面板。请使用虚构域名和文档示例 IP 提交问题及测试用例。
