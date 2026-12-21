# 管理、更新与卸载

## 只改快捷方式

从 VPN Hub 点「安装与管理 → 快捷方式管理」，或在 Windows 项目目录执行 `.\install.cmd --shortcuts`。勾选要保留的入口，点「应用快捷方式」。再次执行可以修复解释器和项目路径。取消勾选只移除对应入口。

默认只创建当前用户的开始菜单入口。桌面和「登录 Windows 后自动连接」单独选择。后者会在当前用户的启动目录创建带 `--background` 的快捷方式，需要登录或启动失败时才显示窗口。移除开机入口不改变 Docker Desktop 自身的启动策略。

## 暂时停用

在默认 WSL 的项目目录运行以下命令，名称换成自己的配置。

```bash
python3 split.py stop --channel UniVPN
python3 split.py stop --channel Campus
python3 split.py up --resume
```

第一行只停用 UniVPN。第二行停用 Campus 和依赖它的 UniVPN。第三行启动其余未主动停用的通道。全部停用可执行 `python3 split.py stop`。关闭面板不影响后台连接。

## 更新

1. Git 安装的用户在仓库目录运行 `git pull --ff-only`。ZIP 用户解压新版并保留稳定的项目路径。
2. 双击 `install.cmd`，核对已读入的配置，按需勾选「构建或更新镜像」。启动全部通道会重新启用主动停用的通道。希望保留停用选择时取消该项，部署后执行 `python3 split.py up --resume`。
3. 仅更新面板或图标时可以直接运行 `.\install.cmd --adopt`。该命令检查环境、修复已有入口并注册开始菜单。它不会重建镜像、改配置或新增开机入口。

## 卸载

1. 先把 Clash Verge 扩展脚本恢复到接入前的版本，保存并重载。
2. 在项目目录双击 `uninstall.cmd`。默认移除当前用户的 VPN Hub 快捷方式，连接保持运行。如果要同时停用网关和通道，请勾选已恢复 Clash 的选项，再点「确认卸载」。
3. 确认无需继续运行服务后，可以移走项目目录。请先保留后续管理或重新安装所需的配置。

卸载不会删除 Docker 卷、镜像、容器、WSL 的个人配置和运行目录，也不会卸载 Docker、Clash、uv 或 Python。数据卷可能仍有有效登录会话。交接电脑前，请先在机构客户端退出账号并按组织要求处理本机数据。
