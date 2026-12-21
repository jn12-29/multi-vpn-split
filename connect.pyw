"""VPN Hub, the Windows control panel for Multi VPN Split."""
import ctypes
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser

from split import Gateway, ROOT

APP_NAME = "VPN Hub"
ASSETS = ROOT / "assets"
BG, CARD, BORDER = "#f2f5fa", "#ffffff", "#dbe3ee"
INK, MUTED, BLUE, GREEN, RED = "#142944", "#536983", "#185bd1", "#087354", "#af3425"
FONT = "Microsoft YaHei UI"
RECOVERY = {
    "waiting_parent": "等待上级通道", "stopped": "已主动停止", "starting": "等待连接",
    "reconnecting": "等待隧道恢复", "login_required": "请检查登录",
    "certificate_changed": "证书变化，已阻止", "profile_changed": "请核对保存的账号",
    "parent_changed": "请重新启动通道", "probe_failed": "内网服务探测失败",
    "gateway_unreachable": "网关不可达", "start_failed": "容器启动失败",
    "not_created": "尚未部署", "unavailable": "容器不可用", "disabled": "自动恢复已关闭",
}


def wsl(action, name=None):
    args = ["wsl.exe", "--cd", str(ROOT), "--", "python3", "-u", "split.py", action]
    if name:
        args.append("--channel=" + name)
    return args


def prepare_windows():
    clash = Path(os.environ["ProgramFiles"]) / "Clash Verge/clash-verge.exe"
    if clash.is_file():
        tasks = subprocess.check_output(["tasklist.exe", "/FI", "IMAGENAME eq clash-verge.exe",
                                         "/NH"], creationflags=subprocess.CREATE_NO_WINDOW)
        if b"clash-verge.exe" not in tasks.lower():
            os.startfile(clash)


def label(parent, text, color=INK, size=10, bold=False, **kwargs):
    return tk.Label(parent, text=text, bg=parent["bg"], fg=color, anchor="w", bd=0,
                    font=(FONT, size, "bold" if bold else "normal"), **kwargs)


def button(parent, text, command, primary=False, link=False):
    bg = BLUE if primary else parent["bg"] if link else "#edf3ff"
    return tk.Button(parent, text=text, command=command, cursor="hand2", relief="flat",
                     borderwidth=0, highlightthickness=0, font=(FONT, 10, "bold" if primary else "normal"),
                     padx=6 if link else 15, pady=6, bg=bg, fg="white" if primary else BLUE,
                     activebackground="#1249ad" if primary else "#dfeaff",
                     activeforeground="white" if primary else BLUE, disabledforeground="#97a9c3")


class Panel:
    def __init__(self, root, background=False):
        self.root = root
        self.background = background
        if background:
            root.withdraw()
        root.title(APP_NAME)
        root.iconbitmap(str(ASSETS / "vpn-hub.ico"))
        root.configure(bg=BG, padx=22, pady=16)
        root.resizable(True, False)
        self.events = queue.Queue()
        self.rows = {}
        self.verified = {}
        self.closed = False
        self.polling = False
        self.gateway = None
        top = tk.Frame(root, bg=BG)
        top.pack(fill="x")
        self.logo = tk.PhotoImage(file=ASSETS / "vpn-hub.png")
        tk.Label(top, image=self.logo, bg=BG, bd=0).pack(side="left", padx=(0, 9))
        label(top, APP_NAME, size=17, bold=True).pack(side="left")
        self.start = button(top, "全部启动", lambda: self.run("up"), primary=True)
        self.start.pack(side="right")
        self.start.config(state="disabled")
        self.check = button(top, "验证分流", lambda: self.run("verify"), link=True)

        links = tk.Frame(root, bg=BG)
        links.pack(fill="x", pady=(6, 12))
        label(links, "管理台", MUTED).pack(side="left")
        self.address = button(links, "正在读取配置…", lambda: webbrowser.open(self.url), link=True)
        self.address.config(state="disabled")
        self.address.pack(side="left")
        self.copy = button(links, "复制地址", self.copy_url, link=True)
        self.copy.config(state="disabled", fg=MUTED)
        self.copy.pack(side="left")
        self.summary = label(links, "", MUTED)
        self.summary.pack(side="right")

        self.table = tk.Frame(root, bg=BORDER, padx=1, pady=1)
        self.table.pack(fill="x")
        self.table.columnconfigure(0, weight=1)
        footer = tk.Frame(root, bg=BG)
        footer.pack(fill="x", pady=(10, 0))
        self.message = label(footer, "正在读取 WSL 配置…", MUTED, width=52)
        self.message.pack(side="left", fill="x", expand=True)
        self.details = button(footer, "展开日志", self.toggle_log, link=True)
        self.details.pack(side="right")
        button(footer, "刷新", self.poll, link=True).pack(side="right")
        self.log = tk.Text(root, height=9, width=60, wrap="word", relief="flat", padx=10, pady=8,
                           bg="#182941", fg="#e2ecfc", font=("Consolas", 10), state="disabled")
        bottom = tk.Frame(root, bg=BG)
        bottom.pack(side="bottom", fill="x")
        label(bottom, "关闭窗口不会断开已连接的通道", MUTED, 9).pack(side="left")
        button(bottom, "安装与管理", lambda: os.startfile(ROOT / "install.cmd"), link=True).pack(side="right")
        self.worker(self.load)
        self.dispatch()
        self.timer()

    def worker(self, target, *args):
        def perform():
            try:
                target(*args)
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                self.events.put((self.failed, str(exc)))
        threading.Thread(target=perform, daemon=True).start()

    def dispatch(self):
        while not self.events.empty():
            callback, *args = self.events.get()
            callback(*args)
            if self.closed:
                return
        self.root.after(120, self.dispatch)

    def load(self):
        result = subprocess.run(wsl("panel"), cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW,
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode:
            raise ValueError(result.stderr or result.stdout)
        self.events.put((self.populate, json.loads(result.stdout)))

    def populate(self, info):
        self.gateway = Gateway(info["port"])
        self.url = self.gateway.url + "/"
        self.address.config(text=self.url, state="normal")
        self.copy.config(state="normal")
        if info["verify"]:
            self.check.pack(side="right", padx=10)
        for i, ch in enumerate(info["channels"]):
            name = ch["name"]
            row = tk.Frame(self.table, bg=CARD, padx=15, pady=13)
            row.grid(row=i, column=0, sticky="ew", pady=(int(i > 0), 0))
            row.columnconfigure(0, weight=1)
            label(row, name, size=12, bold=True).grid(row=0, column=0, sticky="w")
            desc = "aTrust · Chromium" if ch.get("chromium") else "aTrust"
            if "parent" in ch:
                desc = "经 " + ch["parent"] + " 接入"
            label(row, desc, MUTED, 9, width=23).grid(row=1, column=0, sticky="w")
            status = label(row, "正在查询", MUTED, bold=True, width=22)
            status.grid(row=0, column=1, sticky="w")
            routes = label(row, "", MUTED, 9)
            routes.grid(row=1, column=1, sticky="w")
            login = button(row, "登录", None, link=True)
            login.config(state="disabled")
            login.grid(row=0, column=2, rowspan=2, padx=(0, 12))
            start = button(row, "启动", lambda n=name: self.run("up", n))
            start.grid(row=0, column=3, rowspan=2)
            self.rows[name] = (status, routes, login, start)
        self.start.config(state="normal")
        self.root.update_idletasks()
        self.root.minsize(self.root.winfo_reqwidth(), 1)
        if self.background:
            self.run("up")
        else:
            self.message.config(text="选择一条通道或全部启动")
        self.poll()

    def copy_url(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.url)
        self.copy.config(text="已复制")
        self.root.after(1600, lambda: self.copy.config(text="复制地址"))

    def timer(self):
        self.poll()
        self.root.after(6000, self.timer)

    def poll(self):
        if self.gateway and not self.polling:
            self.polling = True
            self.worker(self.read_status)

    def read_status(self):
        try:
            data = self.gateway.api("auto-routes", timeout=2)
        except (OSError, ValueError):
            data = None
        self.events.put((self.render, data))

    def render(self, data):
        self.polling = False
        fresh = data and time.time() - data["updated"] < 90
        count = 0
        recovery = data.get("recovery", {}) if fresh else {}
        for name, (status, routes, login, _) in self.rows.items():
            item = data["channels"].get(name, {}) if data else {}
            if fresh and item.get("online"):
                count += 1
                state = "●  在线"
                detail = f"{item['networks']} 条路由"
                if name in self.verified:
                    state += " · Clash 已验证"
                    detail += " · " + self.verified[name]
                status.config(text=state, fg=GREEN)
                routes.config(text=detail)
            else:
                self.verified.pop(name, None)
                status.config(text="●  未连接" if fresh else "●  状态未知", fg=MUTED)
                routes.config(text="")
                phase = recovery.get("state") if name == "UniVPN" else None
                if phase in RECOVERY:
                    warning = phase in ("certificate_changed", "profile_changed", "login_required")
                    status.config(text="●  " + RECOVERY[phase], fg=RED if warning else MUTED)
                    if phase in ("gateway_unreachable", "start_failed"):
                        due = time.strftime("%H:%M:%S", time.localtime(recovery["retry_at"]))
                        routes.config(text=due + " 重试")
            if item.get("id"):
                path = "local/univpn" if name == "UniVPN" else f"channel.html?id={item['id']}#login"
                login.config(state="normal", command=lambda p=path: webbrowser.open(self.url + p))
            else:
                login.config(state="disabled")
        summary = f"{count} / {len(self.rows)} 在线" if fresh else "等待路由更新" if data else "管理台未就绪"
        self.summary.config(text=summary, fg=GREEN if count == len(self.rows) else MUTED)

    def set_busy(self, busy):
        for control in [self.start, self.check, *(row[3] for row in self.rows.values())]:
            control.config(state="disabled" if busy or not self.gateway else "normal")

    def run(self, action, name=None):
        self.set_busy(True)
        if name:
            self.verified.pop(name, None)
        else:
            self.verified.clear()
        title = ("正在启动 " if action == "up" else "正在验证 ") + (name or "全部通道")
        self.message.config(text=title, fg=BLUE)
        self.append_log(time.strftime("%H:%M:%S  ") + title)
        self.worker(self.execute, action, name)

    def execute(self, action, name):
        if action == "up":
            prepare_windows()
            self.stream(["cmd.exe", "/d", "/c", "connect.cmd", "--prepare"])
        args = wsl(action, name)
        if self.background:
            args.append("--resume")
        self.stream(args)
        self.events.put((self.done,))

    def stream(self, args):
        with subprocess.Popen(args, cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace") as proc:
            for line in proc.stdout:
                if line.strip():
                    self.events.put((self.progress, line.strip()))
            if proc.wait():
                raise subprocess.CalledProcessError(proc.returncode, args)

    def progress(self, line):
        self.append_log(line)
        if line.startswith("UniVPN recovery:"):
            state = line.split()[-1]
            if state in RECOVERY:
                self.message.config(text="UniVPN · " + RECOVERY[state], fg=BLUE)
        if line.startswith("Sign in:"):
            self.root.deiconify()
            self.message.config(text="请在浏览器完成认证，也可点击对应的登录按钮", fg=BLUE)
        elif line.endswith(" verified via Clash"):
            name = line.removesuffix(" verified via Clash")
            self.verified[name] = time.strftime("%H:%M:%S")
            self.message.config(text=name + " 已通过 Clash 验证", fg=GREEN)

    def done(self):
        if self.background:
            self.closed = True
            self.root.destroy()
            return
        self.set_busy(False)
        self.message.config(text="所选通道已通过 Clash 验证" if self.verified else "所选通道已就绪", fg=GREEN)
        self.poll()

    def failed(self, error):
        self.background = False
        self.set_busy(False)
        self.root.deiconify()
        self.message.config(text="操作未完成，请查看日志" if self.gateway else "请检查 WSL 配置后重新打开", fg=RED)
        self.append_log(error)
        if not self.log.winfo_manager():
            self.toggle_log()

    def toggle_log(self):
        if self.log.winfo_manager():
            self.log.pack_forget()
            self.details.config(text="展开日志")
        else:
            self.log.pack(fill="x", pady=(8, 0))
            self.details.config(text="收起日志")

    def append_log(self, text):
        self.log.config(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.config(state="disabled")


if __name__ == "__main__":
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MultiVpnSplit.VpnHub")
    window = tk.Tk()
    Panel(window, "--background" in sys.argv)
    window.mainloop()
