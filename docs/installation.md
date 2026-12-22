# 安装 VPN Hub

## 1. 准备环境

- Windows 11 x86-64、默认 WSL2 发行版、Docker Desktop 的 Linux 容器。先在 Docker Desktop 中启用该发行版的 WSL 集成。
- Windows 上的 uv 负责为向导准备独立的 Python 环境、Tk 所需的 Python 发行版和依赖。首次运行需要联网。没有 uv 时，双击安装器可以选择通过 winget 安装，完成后重新打开安装器。也可以按 [uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/) 自行安装。
- WSL 需要 Python 3.11+、Git、iproute2 和可用的 Docker Compose。Windows 的 Python 与 WSL 中的 Python 分开使用。
- 准备好 Clash Verge 和可用的原始订阅。首次部署时保留原来的代理设置。

在 Windows PowerShell 确认带星号的默认发行版为日常使用的 WSL2。若只有 Docker Desktop 的内部发行版，请先安装自己的 Linux 发行版。

```powershell
wsl -l -v
wsl -- python3 --version
wsl -- docker compose version
```

安装器不会替你启用系统组件、切换默认 WSL、安装 Docker Desktop 或改动系统代理。先阅读[安全边界](../SECURITY.md)，确认允许使用相应客户端及容器化部署。

## 2. 放置项目

从 GitHub 下载并解压项目，或在 Windows PowerShell 执行以下命令。选择固定的 Windows 盘目录，因为快捷方式会直接引用这里的程序和图标。

```powershell
git clone https://github.com/jn12-29/multi-vpn-split.git
cd multi-vpn-split
.\install.cmd
```

已有可用部署时无需重新构建。用 `.\install.cmd --adopt` 检查环境和配置、注册开始菜单并修复已有入口。它不会新增桌面或开机入口，也不会重新连接 VPN。

## 3. 走完向导

1. **环境**。确认默认 WSL 和个人配置的状态。Docker Desktop 未启动时可先启动，再点「重新检查」。部署时也会尝试启动 Docker。
2. **aTrust**。点「添加通道」，填写机构地址、后缀和内网探测地址。需要网页认证时勾选 Chromium。每个机构重复一次。先留空 Clash 混合端口。[填写示例](configuration.md)
3. **UniVPN**。没有第二层 VPN 时直接下一步。需要时选择父通道、镜像和网关。[准备 UniVPN](univpn.md)
4. **安装**。首次安装保留「构建或更新镜像」和「启动全部通道并等待登录」。快捷方式默认只勾选开始菜单。核对后点「保存并部署」。

![部署确认页，示例名称为 Campus 和 Research](setup.png)

镜像构建需要访问 GitHub、基础镜像和上游客户端资源。Chromium 版本会在本机构建。构建失败时检查日志中的首个错误，修改后重试。已有配置在构建成功后才保存。

## 4. 完成登录

管理台默认位于 [127.0.0.1:22810](http://127.0.0.1:22810/)。修改过端口时使用面板给出的地址。启动约 35 秒后，仍在等待认证的通道会尝试用 Windows 默认浏览器打开登录页。也可点「登录」。UniVPN 的登录入口会等父通道在线且桌面端口已发布后再启用。在容器桌面中完成登录及 MFA，勿将密码写入配置。超过十分钟命令会退出，容器仍可通过管理台检查。

看到每条所需通道在线后，继续[接入 Clash Verge](clash-verge.md)。尚未配置 Clash 时，「在线」仅反映隧道和探测结果。

## 可选的 WSL 命令行流程

不使用 Windows 向导时，在 WSL 进入项目目录。已有配置请跳过 `init`，命令不会覆盖已有文件。

```bash
python3 split.py init
# Edit ~/.config/multi-vpn-split/settings.toml before continuing.
python3 split.py check
python3 split.py build
python3 split.py up
python3 split.py status
```

`check` 只检查配置结构与字段关系。启动前必须替换示例地址。双击 `connect.cmd` 可以在构建完成后启动全部通道。
