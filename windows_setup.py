"""Windows integration for the installer. The panel has no third-party dependencies."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

import tomlkit

import split

ROOT = split.ROOT
PYTHONW = Path(sys._base_executable).with_name("pythonw.exe")
FOLDERS = ("Programs", "Desktop", "Startup")
WSL = ["wsl.exe", "--cd", str(ROOT), "--exec", "python3", "-u"]


class Shortcuts:
    def __init__(self, directories=None):
        from win32com.shell import shell, shellcon

        if directories is None:
            ids = (shellcon.CSIDL_PROGRAMS, shellcon.CSIDL_DESKTOPDIRECTORY, shellcon.CSIDL_STARTUP)
            directories = {key: shell.SHGetFolderPath(0, ident, None, 0) for key, ident in zip(FOLDERS, ids)}
        self.paths = {key: Path(directories[key]) / "VPN Hub.lnk" for key in FOLDERS}

    @staticmethod
    def link(path=None):
        import pythoncom
        from win32com.shell import shell

        obj = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                         shell.IID_IShellLinkW)
        if path:
            obj.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path))
        return obj

    @staticmethod
    def save(link, path):
        import pythoncom

        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), True)

    def inspect(self):
        result = set()
        for key, path in self.paths.items():
            if not path.exists():
                continue
            link = self.link(path)
            if (link.GetDescription() != "VPN Hub" or Path(link.GetPath(0)[0]).name.lower() != "pythonw.exe"
                    or not re.fullmatch(r'"[^"]+\\connect\.pyw"( --background)?', link.GetArguments())):
                raise ValueError(f"同名快捷方式不属于 VPN Hub，已保留 {path}")
            result.add(key)
        return result

    def apply(self, selected):
        current = self.inspect()
        if selected and not PYTHONW.exists():
            raise ValueError("Windows Python 缺少 pythonw.exe，请使用包含 Tk 的 Python。")
        for key in selected:
            path = self.paths[key]
            path.parent.mkdir(parents=True, exist_ok=True)
            link = self.link()
            link.SetPath(str(PYTHONW))
            link.SetArguments(f'"{ROOT / "connect.pyw"}"' + (" --background" if key == "Startup" else ""))
            link.SetWorkingDirectory(str(ROOT))
            link.SetIconLocation(str(ROOT / "assets/vpn-hub.ico"), 0)
            link.SetDescription("VPN Hub")
            self.save(link, path)
        for key in current - selected:
            self.paths[key].unlink()


def command(args, *, data=None, timeout=35):
    result = subprocess.run(args, cwd=ROOT, input=data, capture_output=True, timeout=timeout,
                            text=True, encoding="utf-8", errors="replace",
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "Command failed").replace("\x00", "").strip())
    return result.stdout


def provision(action, data=None):
    return command([*WSL, "provision.py", action],
                   data=json.dumps(data) if data is not None else None)


def stream(args, log, data=None):
    with subprocess.Popen(args, cwd=ROOT, stdin=subprocess.PIPE if data else subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                          creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        if data:
            proc.stdin.write(data)
            proc.stdin.close()
        for line in proc.stdout:
            if line.strip():
                log(line.strip())
        if proc.wait():
            raise RuntimeError("操作未完成，请检查上方日志。")


def diagnose():
    version = command([*WSL, "-c", "import sys; print(sys.version_info >= (3,11))"])
    if version.strip() != "True":
        raise ValueError("请在默认 WSL 发行版安装 Python 3.11 或更高版本。")
    checks = json.loads(provision("diagnose"))
    clash = Path(os.environ["ProgramFiles"]) / "Clash Verge/clash-verge.exe"
    checks["clash"] = clash.is_file()
    return checks


def report(checks):
    return [
        ("Windows Python + Tk", sys.version.split()[0] if PYTHONW.exists() else "缺少 pythonw.exe"),
        ("WSL Python", checks["python"]),
        ("Git / iproute2", "就绪" if checks["git"] and checks["ip"] else "请安装 git 和 iproute2"),
        ("Docker Desktop", checks.get("engine") or "请启动 Docker 并启用 WSL 集成"),
        ("Docker Compose", checks.get("compose") or "未检测到 Compose v2"),
        ("Clash Verge", "已找到" if checks["clash"] else "默认位置未找到，可手动启动"),
        ("个人配置", "已有配置，将沿用" if checks["configured"] else "首次安装"),
        ("网关模板", "已有部署" if checks["built"] else "需要构建"),
    ]


def validate_environment(checks):
    if not checks["git"] or not checks["ip"]:
        raise ValueError("请在 WSL 安装 git 和 iproute2。")
    if checks.get("engine") not in ("linux/x86_64", "linux/amd64") or not checks.get("compose"):
        raise ValueError("请确认 Docker 使用 Linux x86-64 容器，并启用默认 WSL 的 Docker Desktop 集成。")


def configuration(original):
    if original:
        cfg = tomllib.loads(original)
        split.validate(cfg)
        return cfg
    cfg = tomllib.loads((ROOT / "settings.example.toml").read_text(encoding="utf-8"))
    cfg["channels"] = []
    return cfg


def serialize(original, cfg):
    split.validate(cfg, live=True)
    doc = tomlkit.parse(original)
    for section in ("local", "channels", "nested", "recovery", "protection"):
        if section not in cfg:
            doc.pop(section, None)
        elif doc.get(section) != cfg[section]:
            if section == "channels":
                entries = tomlkit.aot()
                for ch in cfg[section]:
                    entries.append(tomlkit.item(ch))
                doc[section] = entries
            else:
                table = doc.setdefault(section, tomlkit.table())
                for key in list(table):
                    if key not in cfg[section]:
                        del table[key]
                table.update(cfg[section])
    return tomlkit.dumps(doc)


def deploy(original, cfg, build, log, image_source=""):
    text = serialize(original, cfg)
    log("正在检查 Docker Desktop 和默认 WSL 环境…")
    stream(["cmd.exe", "/d", "/c", "connect.cmd", "--prepare"], log)
    checks = diagnose()
    validate_environment(checks)
    if not build and not checks["built"]:
        raise ValueError("首次安装需要构建镜像，请勾选构建选项。")
    if "nested" in cfg:
        image = cfg["nested"]["image"]
        if image_source:
            log("正在从选定的本地目录构建 UniVPN 镜像…")
            stream(["wsl.exe", "--cd", image_source, "--exec", "docker", "build", "-t", image, "."], log)
        provision("image", image)
    if build:
        log("开始构建镜像。首次构建 Chromium 可能需要较长时间。")
        stream([*WSL, "provision.py", "build"], log, text)
    provision("save", [original, text])
    log("个人配置已就绪，保存于 WSL 用户目录。")
    return text


def launch_panel():
    subprocess.Popen([PYTHONW, ROOT / "connect.pyw"], cwd=ROOT)
