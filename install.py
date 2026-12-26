# /// script
# requires-python = ">=3.11"
# dependencies = ["tomlkit==0.15.3", "pywin32==312; sys_platform == 'win32'"]
# ///
"""Interactive installation and maintenance for VPN Hub on Windows."""
import argparse
import ctypes
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import split
import windows_setup as setup

INK, BLUE, MUTED, BG = "#152d49", "#175acb", "#536780", "#eef3fb"
FONT = "Microsoft YaHei UI"
LINK_LABELS = {"Programs": "开始菜单", "Desktop": "桌面快捷方式", "Startup": "登录 Windows 后自动连接"}
CHANNEL = [
    ("name", "通道名称", "Campus"),
    ("server", "登录地址", "https://vpn.campus.example/"),
    ("suffix", "域名后缀", "campus.example"),
    ("probe", "内网探测", "tls://portal.campus.example:443"),
    ("verify", "分流验证（可选）", "ssh://192.0.2.20:22"),
    ("dns_server", "隧道 DNS（可选）", "aTrust 内部地址，默认 198.18.255.1"),
    ("dns_cache_seconds", "DNS 缓存上限", "秒，默认 20，0 关闭"),
    ("fake_ip_ranges", "额外 Fake-IP 网段", "IPv4 CIDR，多个用英文逗号分隔"),
]
INNER = [
    ("image", "本地镜像", "local/univpn:10781.21.0.0831"),
    ("gateway", "网关 IPv4", "192.0.2.15"),
    ("port", "网关端口", "9443"),
    ("interface", "隧道网卡", "cnem_vnic"),
    ("probe", "内网探测", "ssh://192.0.2.48:22"),
    ("health_probes", "辅助探测（可选）", "icmp://192.0.2.48,tcp://192.0.2.49:443"),
]


def text(parent, value, color=INK, size=10, bold=False, **opts):
    return tk.Label(parent, text=value, bg=parent["bg"], fg=color, anchor="w", justify="left",
                    font=(FONT, size, "bold" if bold else "normal"), **opts)


def button(parent, title, fn, primary=False):
    return tk.Button(parent, text=title, command=fn, font=(FONT, 10), cursor="hand2",
                     padx=13, pady=6, borderwidth=0, relief="flat",
                     fg="white" if primary else BLUE, bg=BLUE if primary else "#eaf1ff",
                     activebackground="#d6e6ff", activeforeground=INK)


def line(parent, bg="white"):
    frame = tk.Frame(parent, bg=bg)
    frame.pack(fill="x", pady=4)
    return frame


def fields(parent, spec, data):
    values = {}
    for key, title, hint in spec:
        row = line(parent)
        text(row, title, width=17).pack(side="left")
        values[key] = tk.StringVar(value=data.get(key, ""))
        ttk.Entry(row, textvariable=values[key], width=26).pack(side="left", fill="x", expand=True)
        text(row, hint, MUTED, 9, width=33).pack(side="right", padx=(10, 0))
    return values


def values(form):
    return {key: var.get().strip() for key, var in form.items()}


def number(value, field):
    try:
        return int(value)
    except ValueError:
        raise ValueError(field + "需要填写整数") from None


class Wizard:
    def __init__(self, root):
        self.root = root
        self.links = setup.Shortcuts()
        installed = self.links.inspect()
        self.selected = {k: tk.BooleanVar(value=k in installed or (not installed and k == "Programs"))
                         for k in setup.FOLDERS}
        self.events = queue.Queue()
        self.busy = False
        self.original = ""
        self.cfg = None
        self.image_source = ""
        root.title("VPN Hub 安装与管理")
        root.iconbitmap(str(setup.ROOT / "assets/vpn-hub.ico"))
        root.configure(bg=BG, padx=18, pady=14)
        root.minsize(710, 485)
        root.option_add("*Font", (FONT, 10))
        ttk.Style(root).configure("TCheckbutton", background="white", foreground=INK, font=(FONT, 10))
        root.protocol("WM_DELETE_WINDOW", self.close)
        header = line(root, BG)
        self.logo = tk.PhotoImage(file=setup.ROOT / "assets/vpn-hub.png")
        tk.Label(header, image=self.logo, bg=BG).pack(side="left")
        text(header, "VPN Hub", size=16, bold=True).pack(side="left", padx=8)
        self.step = text(header, "", MUTED)
        self.step.pack(side="right")
        self.footer = tk.Frame(root, bg=BG)
        self.footer.pack(fill="x", side="bottom", pady=(10, 0))
        self.body = tk.Frame(root, bg="white", padx=20, pady=14)
        self.body.pack(fill="both", expand=True, pady=(8, 0))
        self.pump()

    def close(self):
        if self.busy:
            messagebox.showinfo("VPN Hub", "操作正在进行，请等待当前步骤完成。")
        else:
            self.root.destroy()

    def page(self, step, title, hint):
        for frame in (self.body, self.footer):
            for child in frame.winfo_children():
                child.destroy()
        self.step.config(text=step)
        self.title = text(self.body, title, size=13, bold=True)
        self.title.pack(fill="x")
        text(self.body, hint, MUTED, wraplength=650).pack(fill="x", pady=(4, 10))

    def action(self, name, fn, primary=False):
        btn = button(self.footer, name, fn, primary)
        btn.pack(side="right" if primary else "left", padx=3)
        return btn

    def docs(self, path):
        win = self.dialog("VPN Hub · " + path)
        area = tk.Text(win, wrap="word", width=82, height=23, relief="flat", fg=INK)
        area.pack(fill="both", expand=True)
        area.insert("end", (setup.ROOT / "docs" / path).read_text(encoding="utf-8"))
        area.config(state="disabled")
        button(win, "关闭", win.destroy).pack(anchor="e")

    def pump(self):
        while not self.events.empty():
            fn, *args = self.events.get_nowait()
            fn(*args)
        self.root.after(100, self.pump)

    def task(self, job, done, failed):
        self.busy = True
        for item in self.footer.winfo_children():
            item.config(state="disabled")

        def worker():
            try:
                result = job()
            except Exception as exc:
                self.events.put((self.finish, failed, str(exc)))
            else:
                self.events.put((self.finish, done, result))

        threading.Thread(target=worker, daemon=True).start()

    def finish(self, fn, result):
        self.busy = False
        for item in self.footer.winfo_children():
            item.config(state="normal")
        fn(result)

    def environment(self):
        self.page("1 / 4    环境", "检查安装环境", "只读取默认 WSL 的环境和个人配置。安装目录就是当前项目文件夹。")
        status = text(self.body, "正在检查 WSL、Docker 和本地配置…", BLUE, wraplength=645)
        status.pack(fill="x")
        self.action("快捷方式管理", self.manage)
        self.action("重新检查", self.environment)
        self.action("安装说明", lambda: self.docs("installation.md"))

        def load():
            checks = setup.diagnose()
            original = setup.provision("read")
            return checks, original, setup.configuration(original)

        def ready(result):
            checks, self.original, self.cfg = result
            self.build = tk.BooleanVar(value=not checks["built"])
            self.start = tk.BooleanVar(value=not checks["built"])
            status.destroy()
            for title, value in setup.report(checks):
                row = line(self.body)
                text(row, title, MUTED, width=23).pack(side="left")
                text(row, value, bold=True).pack(side="left")
            self.action("配置 aTrust  →", self.channels, True)

        self.task(load, ready, lambda msg: status.config(
            text="无法读取环境，请检查默认 WSL、Python 3.11+ 和配置文件。\n" + msg[:450], fg="#ac392c"))

    def channels(self):
        self.page("2 / 4    aTrust", "配置 aTrust 通道",
                  "每个机构添加一条。探测地址必须仅在该内网可达，支持 TLS 或 SSH。网页登录请勾选 Chromium。")
        tree = ttk.Treeview(self.body, columns=("name", "suffix", "login"), show="headings",
                            height=7, selectmode="browse")
        for col, label, size in (("name", "名称", 140), ("suffix", "域名后缀", 255), ("login", "登录方式", 160)):
            tree.heading(col, text=label, anchor="w")
            tree.column(col, width=size)
        for i, item in enumerate(self.cfg["channels"]):
            tree.insert("", "end", str(i), values=(item["name"], item["suffix"],
                                                   "Chromium" if item.get("chromium") else "aTrust"))
        tree.pack(fill="both", expand=True)
        if tree.get_children():
            tree.selection_set(tree.get_children()[0])

        def edit():
            if tree.selection():
                self.edit_channel(int(tree.selection()[0]))

        def remove():
            if not tree.selection():
                return
            index = int(tree.selection()[0])
            name = self.cfg["channels"][index]["name"]
            if messagebox.askyesno("移出配置", f"从配置中移除 {name}？这不会删除容器和登录资料。"):
                self.cfg["channels"].pop(index)
                self.channels()

        def next_page():
            if not self.cfg["channels"]:
                return self.edit_channel()
            self.nested()

        tree.bind("<Double-Button-1>", lambda _: edit())
        tools = line(self.body)
        for caption, fn in (("＋ 添加通道", self.edit_channel), ("编辑", edit), ("移出配置", remove)):
            button(tools, caption, fn).pack(side="left", padx=(0, 6))
        self.action("端口与恢复策略", self.local)
        self.action("配置说明", lambda: self.docs("configuration.md"))
        self.action("下一步  →", next_page, True)

    def dialog(self, title):
        win = tk.Toplevel(self.root, bg="white", padx=18, pady=15)
        win.title(title)
        win.transient(self.root)
        win.grab_set()
        return win

    def edit_channel(self, index=None):
        channels = self.cfg["channels"]
        item = channels[index] if index is not None else {}
        win = self.dialog("编辑 aTrust" if item else "添加 aTrust")
        text(win, "右侧为填写示例。请勿在地址中写入账号、密码或令牌。", MUTED).pack(anchor="w", pady=(0, 8))
        form = fields(win, CHANNEL, dict(item, fake_ip_ranges=", ".join(item.get("fake_ip_ranges", []))))
        chromium = tk.BooleanVar(value=item.get("chromium", False))
        ttk.Checkbutton(win, text="使用内置 Chromium 完成网页登录 / SSO", variable=chromium).pack(anchor="w", pady=8)

        def save():
            ch = values(form)
            for key in ("verify", "dns_server", "dns_cache_seconds", "fake_ip_ranges"):
                if not ch[key]:
                    ch.pop(key)
            if chromium.get() or "chromium" in item:
                ch["chromium"] = chromium.get()
            new = channels.copy()
            if index is None:
                new.append(ch)
            else:
                new[index] = ch
            try:
                if "dns_cache_seconds" in ch:
                    ch["dns_cache_seconds"] = number(ch["dns_cache_seconds"], "DNS 缓存上限")
                if "fake_ip_ranges" in ch:
                    ch["fake_ip_ranges"] = [net.strip() for net in ch["fake_ip_ranges"].split(",")]
                split.validate(dict(local=self.cfg["local"], channels=new))
                split.validate(dict(local=self.cfg["local"], channels=[ch]), live=True)
            except ValueError as exc:
                return messagebox.showerror("请核对通道字段", str(exc), parent=win)
            self.cfg["channels"] = new
            if not item or item.get("chromium", False) != chromium.get():
                self.build.set(True)
            win.destroy()
            self.channels()

        button(win, "保存通道", save, True).pack(anchor="e")

    def local(self):
        win = self.dialog("本机端口和恢复策略")
        local = self.cfg["local"]
        spec = list(zip(split.PORTS, ["管理台", "内部代理", "Clash 回送", "UniVPN 桌面"],
                        ["22810", "22811", "22812", "22813"]))
        spec += [("clash_port", "Clash 混合端口", "首次部署留空，接入后再填写"),
                 ("exclude", "排除 IPv4 网段", "逗号分隔，如 192.168.1.0/24")]
        form = fields(win, spec, dict(local, exclude=", ".join(local["exclude"])))
        recovery = split.recovery.DEFAULTS | self.cfg.get("recovery", {})
        enabled = tk.BooleanVar(value=recovery["enabled"])
        ttk.Checkbutton(win, text="启用 UniVPN 自动恢复", variable=enabled).pack(anchor="w", pady=(12, 4))
        timing = fields(win, [("check_interval", "检查间隔", "秒"),
                              ("retry_intervals", "退避间隔", "逗号分隔，单位秒"),
                              ("login_timeout", "等待登录", "秒"),
                              ("stale_tunnel_timeout", "网关断连等待", "秒，0 关闭"),
                              ("unresponsive_timeout", "多项探测失败等待", "秒，需配置辅助探测，0 关闭"),
                              ("restart_cooldown", "重启冷却时间", "秒")],
                        dict(recovery, retry_intervals=", ".join(map(str, recovery["retry_intervals"]))))

        def save():
            data = values(form)
            try:
                edited = {k: number(data[k], k) for k in split.PORTS}
                if data["clash_port"]:
                    edited["clash_port"] = number(data["clash_port"], "Clash")
                edited["exclude"] = [n.strip() for n in data["exclude"].split(",") if n.strip()]
                split.validate_local(edited)
                times = values(timing)
                options = dict(enabled=enabled.get(), check_interval=number(times["check_interval"], "检查间隔"),
                               login_timeout=number(times["login_timeout"], "等待登录"),
                               stale_tunnel_timeout=number(times["stale_tunnel_timeout"], "网关断连等待"),
                               unresponsive_timeout=number(times["unresponsive_timeout"], "多项探测失败等待"),
                               restart_cooldown=number(times["restart_cooldown"], "重启冷却时间"),
                               retry_intervals=[number(n, "退避间隔") for n in times["retry_intervals"].split(",")])
                split.validate_recovery(options)
            except ValueError as exc:
                return messagebox.showerror("请核对端口和网段", str(exc), parent=win)
            self.cfg["local"] = edited
            self.cfg["recovery"] = options
            win.destroy()

        button(win, "确定", save, True).pack(anchor="e", pady=(8, 0))

    def nested(self):
        self.page("3 / 4    UniVPN", "是否需要第二层 VPN？",
                  "只有通过某条 aTrust 才能连接 UniVPN 时才启用。客户端镜像需自行准备，账号在登录页填写。")
        inner = self.cfg.get("nested", {})
        enabled = tk.BooleanVar(value=bool(inner))
        names = [ch["name"] for ch in self.cfg["channels"]]
        holder = tk.Frame(self.body, bg="white")
        toggle = ttk.Checkbutton(self.body, text="通过父通道连接 UniVPN", variable=enabled,
                                 command=lambda: holder.pack(fill="x") if enabled.get() else holder.pack_forget())
        toggle.pack(anchor="w", pady=(0, 6))
        if enabled.get():
            holder.pack(fill="x")
        row = line(holder)
        text(row, "父通道", width=17).pack(side="left")
        parent = ttk.Combobox(row, values=names, state="readonly")
        parent.set(inner.get("parent", names[0]))
        parent.pack(side="left")
        form = fields(holder, INNER, {"port": 9443, "interface": "cnem_vnic", **inner,
                                      "health_probes": ", ".join(inner.get("health_probes", []))})
        source = tk.StringVar(value=self.image_source)
        folder = line(holder)

        def choose_source():
            path = filedialog.askdirectory(title="选择含 GUI Dockerfile 和已授权安装包的目录")
            if path:
                source.set(str(Path(path)))

        button(folder, "选择构建目录", choose_source).pack(side="left")
        button(folder, "使用已有镜像", lambda: source.set("")).pack(side="left", padx=5)
        text(folder, "", MUTED, 9, textvariable=source, width=44).pack(side="left")

        def save():
            updated = self.cfg.copy()
            updated.pop("nested", None)
            try:
                if enabled.get():
                    data = dict(inner, **values(form), parent=parent.get())
                    data["port"] = number(data["port"], "UniVPN")
                    data["health_probes"] = [p.strip() for p in data["health_probes"].split(",") if p.strip()]
                    if source.get() and not (Path(source.get()) / "Dockerfile").is_file():
                        raise ValueError("所选目录缺少 Dockerfile。")
                    if "startup_pin_instead_of_client_check" in inner and any(
                            inner[key] != data[key] for key in ("gateway", "port", "parent")):
                        raise ValueError("已有专用证书指纹。切换父通道或网关前请先按文档核实指纹并更新私有配置。")
                    updated["nested"] = data
                split.validate(updated, live=True)
            except ValueError as exc:
                return messagebox.showerror("请核对配置", str(exc))
            if inner and not enabled.get() and not messagebox.askyesno(
                    "移出 UniVPN", "保存后将移除嵌套配置和其中的指纹。请先手动停用该通道。继续？"):
                return
            self.cfg = updated
            self.image_source = source.get() if enabled.get() else ""
            self.review()

        self.action("←  aTrust", self.channels)
        self.action("镜像说明", lambda: self.docs("univpn.md"))
        self.action("下一步  →", save, True)

    def choices(self):
        row = line(self.body)
        for key, label in LINK_LABELS.items():
            ttk.Checkbutton(row, text=label, variable=self.selected[key]).pack(side="left", padx=(0, 16))

    def selected_links(self):
        return {k for k, flag in self.selected.items() if flag.get()}

    def manage(self):
        self.page("维护", "管理快捷方式", "只修改当前用户的 VPN Hub 入口。取消勾选会移除对应入口，不修改网络或个人配置。")
        self.choices()
        self.action("返回安装向导", self.environment)
        self.action("应用快捷方式", self.apply_links, True)

    def apply_links(self):
        try:
            self.links.apply(self.selected_links())
        except Exception as exc:
            return messagebox.showerror("快捷方式更新失败", str(exc))
        messagebox.showinfo("VPN Hub", "已更新所选快捷方式。")

    def review(self):
        self.page("4 / 4    安装", "确认部署选项",
                  "保存到默认 WSL 的 ~/.config/multi-vpn-split/settings.toml。启动会使用 Docker 权限，认证由机构客户端完成。")
        text(self.body, "aTrust  ·  " + "、".join(ch["name"] for ch in self.cfg["channels"]),
             BLUE, bold=True, wraplength=630).pack(anchor="w")
        if "nested" in self.cfg:
            text(self.body, "UniVPN 经 " + self.cfg["nested"]["parent"] + " 接入", MUTED).pack(anchor="w")
            if self.image_source:
                text(self.body, "将执行以下目录的 Dockerfile 并构建 UniVPN 镜像，请确认来源可信。\n" +
                     self.image_source, "#91500a", wraplength=620).pack(anchor="w")
        self.choices()
        ttk.Checkbutton(self.body, text="构建或更新镜像（首次部署需要）", variable=self.build).pack(anchor="w", pady=5)
        ttk.Checkbutton(self.body, text="启动全部通道并等待登录", variable=self.start).pack(anchor="w", pady=5)
        text(self.body, "此操作不改写 Clash。验证后请按接入说明合并分流脚本。", MUTED).pack(anchor="w", pady=8)
        self.action("←  UniVPN", self.nested)
        self.action("保存并部署", self.install, True)

    def log_page(self, title):
        self.page("VPN Hub", title, "个人地址可能出现在运行日志中，请勿原样公开。")
        self.log = tk.Text(self.body, height=13, width=75, bg="#142942", fg="#eef4ff", font=("Consolas", 10),
                           wrap="word", state="disabled", bd=0, padx=10, pady=8)
        self.log.pack(fill="both", expand=True)

    def append(self, msg):
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def write(self, msg):
        self.events.put((self.append, msg))

    def install(self):
        build, start, selected = self.build.get(), self.start.get(), self.selected_links()
        self.log_page("正在部署")
        self.task(lambda: setup.deploy(self.original, self.cfg, build, self.write, self.image_source),
                  lambda result: self.after_save(result, start, selected), self.failed)

    def after_save(self, original, start, selected):
        self.original = original
        try:
            self.links.apply(selected)
        except Exception as exc:
            return self.failed(str(exc))
        self.append("快捷方式已更新。")
        if start:
            self.task(lambda: setup.stream([*setup.WSL, "split.py", "up"], self.write), self.complete, self.failed)
        else:
            self.complete(None)

    def failed(self, error):
        self.title.config(text="部署未完成")
        self.append(error)
        self.append("操作未完成。可返回检查配置并重试。")
        self.action("返回配置", self.review)
        self.action("打开控制台", setup.launch_panel, True)

    def complete(self, _):
        self.title.config(text="安装完成")
        self.append("安装完成。首次接入请先检查管理台，再将生成的脚本合并到 Clash Verge。")
        self.action("接入说明", lambda: self.docs("clash-verge.md"))
        self.action("复制 Clash 脚本", self.copy_script)
        self.action("验证分流", self.verify)
        self.action("打开 VPN Hub", setup.launch_panel, True)

    def copy_script(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(split.clash(self.cfg))
        self.append("已复制脚本。已有 main 函数时请参照接入说明合并，避免覆盖原脚本。")

    def verify(self):
        from tkinter.simpledialog import askinteger

        port = askinteger("验证分流", "填写 Clash 混合端口，全部验证通过后将保存该端口。",
                          minvalue=1024, maxvalue=65535, initialvalue=self.cfg["local"].get("clash_port"))
        if port is None:
            return

        def check():
            cfg = dict(self.cfg, local=dict(self.cfg["local"], clash_port=port))
            new = setup.serialize(self.original, cfg)
            setup.stream([*setup.WSL, "provision.py", "verify", str(port)], self.write)
            setup.provision("save", [self.original, new])
            return cfg, new

        def done(result):
            self.cfg, self.original = result
            self.append("已通过 Clash 验证并保存端口。")

        self.task(check, done, self.append)

    def uninstall(self):
        self.page("卸载", "卸载 VPN Hub", "移除当前用户的开始菜单、桌面和开机快捷方式。配置、镜像、容器、会话卷和源码均保留。")
        stop = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.body, text="我已恢复原 Clash 配置，同时停止所有 VPN Hub 通道和网关",
                        variable=stop).pack(anchor="w", pady=6)
        text(self.body, "不勾选时只卸载快捷方式，后台连接将保持运行。", MUTED).pack(anchor="w")
        self.action("取消", self.close)

        def remove():
            try:
                self.links.apply(set())
            except Exception as exc:
                return messagebox.showerror("快捷方式移除失败", str(exc))
            self.page("完成", "快捷方式已移除", "本机配置与容器数据已保留。")
            self.action("关闭", self.close, True)

        def run():
            if not stop.get():
                return remove()
            self.log_page("正在停用连接")
            self.task(lambda: setup.stream([*setup.WSL, "split.py", "stop"], self.write),
                      lambda _: remove(), self.append)

        self.action("确认卸载", run, True)


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    for arg in ("doctor", "adopt", "shortcuts", "uninstall"):
        group.add_argument("--" + arg, action="store_true")
    args = parser.parse_args()
    if args.doctor or args.adopt:
        checks = setup.diagnose()
        for title, value in setup.report(checks):
            print(title, value)
        setup.validate_environment(checks)
        if args.adopt:
            split.validate(setup.configuration(setup.provision("read")), live=True)
            links = setup.Shortcuts()
            links.apply(links.inspect() | {"Programs"})
            print("VPN Hub 已接管现有安装。保留桌面和开机选项。")
        return
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MultiVpnSplit.Setup")
    root = tk.Tk()
    try:
        wizard = Wizard(root)
        if args.uninstall:
            wizard.uninstall()
        elif args.shortcuts:
            wizard.manage()
        else:
            wizard.environment()
        root.mainloop()
    except Exception as exc:
        messagebox.showerror("VPN Hub", str(exc), parent=root)
        raise


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError) as exc:
        sys.exit(str(exc))
