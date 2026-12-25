"""VPN Hub, the Windows control panel for Multi VPN Split."""
import ctypes
from http.client import HTTPException
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox
import webbrowser

from split import Gateway, ROOT

APP_NAME = "VPN Hub"
ASSETS = ROOT / "assets"
BG, CARD, BORDER = "#f2f5fa", "#ffffff", "#dbe3ee"
INK, MUTED, BLUE, GREEN, RED = "#142944", "#536983", "#185bd1", "#087354", "#af3425"
FONT = "Microsoft YaHei UI"
PHASES = {
    "guard_pending": "等待出口保护就绪", "cooldown": "代理负载过高，暂时隔离",
    "waiting_login": "等待登录或建立隧道", "checking_proxy": "隧道已建立，检查代理",
    "recovering_proxy": "等待代理或内网服务恢复", "syncing_routes": "正在同步路由",
    "online": "在线", "offline": "未连接", "unknown": "状态未知",
}
MESSAGES = {
    "Reconnecting client": "正在重启所选客户端，保留会话卷",
    "Reconnecting nested client": "正在通过父通道预检网关和证书，随后重启子通道",
    "Waiting for Docker in WSL...": "等待 WSL 中的 Docker 引擎和 Compose…",
    "WSL Docker ready": "WSL 中的 Docker 已就绪",
    "WSL Docker unavailable. Check Docker Desktop WSL integration and Docker Compose.":
        "WSL 中的 Docker 未就绪，请检查 Docker Desktop 的 WSL 集成和 Compose",
    "Timed out waiting for VPNs. Check the dashboard and internal probes.":
        "等待连接超时，请检查登录状态和内网探测服务",
}
RECOVERY = {
    "waiting_parent": "等待上级通道", "stopped": "已主动停止", "starting": "等待连接",
    "reconnecting": "等待隧道恢复", "login_required": "请检查登录",
    "stale_tunnel": "隧道路由仍在，网关已断开",
    "unresponsive": "隧道仍在，多项探测失败",
    "restart_cooldown": "等待重启冷却结束",
    "waiting_tunnel": "认证成功，等待隧道",
    "certificate_changed": "证书变化，已阻止", "profile_changed": "请核对保存的账号",
    "parent_changed": "请重新启动通道", "probe_failed": "内网服务探测失败",
    "gateway_unreachable": "网关不可达", "start_failed": "容器启动失败",
    "not_created": "尚未部署", "unavailable": "容器不可用", "disabled": "自动恢复已关闭",
}


def panel_logger():
    logger = logging.Logger("vpn-hub")
    folder = Path(os.environ["LOCALAPPDATA"]) / APP_NAME / "logs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(folder / "panel.log", maxBytes=512 * 1024, backupCount=2,
                                      encoding="utf-8")
    except OSError:
        handler = logging.NullHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%Y-%m-%d %H:%M:%S"))
    logger.addHandler(handler)
    return logger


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


class ResumeListener:
    """Receive Windows power events without a persistent service or startup task."""
    def __init__(self, callback):
        routine = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p)

        class Subscription(ctypes.Structure):
            _fields_ = [("Callback", routine), ("Context", ctypes.c_void_p)]

        def on_power(context, event, setting):
            if event == 0x12:  # PBT_APMRESUMEAUTOMATIC
                callback()
            return 0

        self.subscription = Subscription(routine(on_power), None)
        self.handle = ctypes.c_void_p()
        self.error = ctypes.windll.powrprof.PowerRegisterSuspendResumeNotification(
            2, ctypes.byref(self.subscription), ctypes.byref(self.handle))  # DEVICE_NOTIFY_CALLBACK

    def close(self):
        if not self.error:
            ctypes.windll.powrprof.PowerUnregisterSuspendResumeNotification(self.handle)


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
        self.parents = {}
        self.running = set()
        self.phases = {}
        self.opened = set()
        self.selected = None
        self.logger = panel_logger()
        root.bind("<Destroy>", self.close_log, add="+")
        self.verified = {}
        self.closed = False
        self.polling = False
        self.refresh_pending = False
        self.busy = False
        self.waiter = None
        self.queued = None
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
        self.refresh = button(footer, "刷新", self.request_refresh, link=True)
        self.refresh.config(state="disabled")
        self.refresh.pack(side="right")
        self.log = tk.Text(root, height=9, width=60, wrap="word", relief="flat", padx=10, pady=8,
                           bg="#182941", fg="#e2ecfc", font=("Consolas", 10), state="disabled")
        bottom = tk.Frame(root, bg=BG)
        bottom.pack(side="bottom", fill="x")
        label(bottom, "关闭窗口不会断开已连接的通道", MUTED, 9).pack(side="left")
        button(bottom, "安装与管理", lambda: os.startfile(ROOT / "install.cmd"), link=True).pack(side="right")
        self.record("面板已打开")
        self.power = ResumeListener(lambda: self.events.put((self.resumed,)))
        if self.power.error:
            self.record("未能注册 Windows 唤醒通知，网关仍会定时检查")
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
                self.parents[name] = ch["parent"]
                desc = "经 " + ch["parent"] + " 接入"
            label(row, desc, MUTED, 9, width=23).grid(row=1, column=0, sticky="w")
            status = label(row, "正在查询", MUTED, bold=True, width=22)
            status.grid(row=0, column=1, sticky="w")
            routes = label(row, "", MUTED, 9)
            routes.grid(row=1, column=1, sticky="w")
            login = button(row, "登录", None, link=True)
            login.config(state="disabled")
            login.grid(row=0, column=2, rowspan=2, padx=(0, 12))
            start = button(row, "启动", lambda n=name: self.operate(n))
            start.config(width=8, padx=5)
            start.grid(row=0, column=3, rowspan=2)
            stop = button(row, "停止", lambda n=name: self.operate(n, stop=True), link=True)
            stop.config(fg=RED, state="disabled")
            stop.grid(row=0, column=4, rowspan=2, padx=(10, 0))
            self.rows[name] = (status, routes, login, start, stop)
        self.start.config(state="normal")
        self.refresh.config(state="normal")
        self.root.update_idletasks()
        self.root.minsize(self.root.winfo_reqwidth(), 1)
        if self.background:
            self.run("up")
        else:
            self.message.config(text="启动未连接的通道，或立即重连运行中的客户端")
        self.poll()

    def copy_url(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.url)
        self.copy.config(text="已复制")
        self.root.after(1600, lambda: self.copy.config(text="复制地址"))

    def timer(self):
        self.poll()
        self.root.after(2000 if self.busy else 4000, self.timer)

    def request_refresh(self):
        self.refresh.config(text="探测中…", state="disabled")
        self.refresh_pending = True
        self.record("重新探测通道并同步路由")
        self.poll()

    def resumed(self):
        self.verified.clear()
        self.record("Windows 已唤醒，重新检查直连网段和隧道")
        if self.gateway:
            self.worker(self.update_network)

    def update_network(self):
        try:
            subprocess.run(wsl("network"), cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW,
                           check=True, timeout=15, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            self.events.put((self.record, "WSL 直连网段暂未更新"))
        self.events.put((self.request_refresh,))

    def poll(self):
        if self.gateway and not self.polling:
            self.polling = True
            force = self.refresh_pending
            self.refresh_pending = False
            self.worker(self.read_status, force)

    def read_status(self, force):
        try:
            data = (self.gateway.api("auto-routes/refresh", {}) if force
                    else self.gateway.api("auto-routes", timeout=2))
        except (OSError, ValueError, HTTPException):
            data = None
        self.events.put((self.render, data, force))

    def render(self, data, force=False):
        self.polling = False
        if self.refresh_pending:
            self.poll()
            return
        if force:
            self.refresh.config(text="刷新", state="normal")
            self.record("探测与路由同步完成" if data else "刷新失败，请检查管理台和网关版本")
        fresh = data and time.time() - data["updated"] < 90
        count = 0
        recovery = data.get("recovery", {}) if fresh else {}
        self.running.clear()
        for name, (status, routes, login, start, stop) in self.rows.items():
            item = data["channels"].get(name, {}) if data else {}
            phase = item.get("phase", "offline") if fresh else "unknown"
            if fresh and (item.get("running") or item.get("online")):
                self.running.add(name)
            start.config(text="立即重连" if name in self.running else "启动")
            if fresh and item.get("online"):
                phase = "online"
                count += 1
                state = "●  在线"
                detail = f"{item['networks']} 条路由"
                if item.get("checks"):
                    detail += f" · {item['checks'][0]['ms']} ms"
                if name in self.verified:
                    state += " · Clash 已验证"
                    detail += " · " + self.verified[name]
                status.config(text=state, fg=GREEN)
                routes.config(text=detail)
            else:
                self.verified.pop(name, None)
                routes.config(text="")
                if name == "UniVPN" and phase not in ("cooldown", "stopped") and recovery.get("state") in RECOVERY:
                    phase = recovery["state"]
                if item.get("tunnel") and phase in ("offline", "starting", "login_required", "disabled"):
                    phase = "probe_failed"
                elif item.get("authenticated") and not item.get("tunnel") and phase == "starting":
                    phase = "waiting_tunnel"
                warning = phase in ("certificate_changed", "profile_changed", "login_required", "cooldown")
                status.config(text="●  " + self.phase_label(phase), fg=RED if warning else MUTED)
                if phase in ("gateway_unreachable", "start_failed"):
                    due = time.strftime("%H:%M:%S", time.localtime(recovery["retry_at"]))
                    routes.config(text=due + " 重试")
                if phase == "probe_failed" and item.get("forwarding"):
                    routes.config(text="隧道已建立 · 保留专属分流")
                if phase in ("stale_tunnel", "unresponsive", "restart_cooldown"):
                    due = time.strftime("%H:%M:%S", time.localtime(recovery["retry_at"]))
                    routes.config(text=due + " 起可自动重连")
                if phase == "cooldown":
                    routes.config(text=f"{item.get('retry_in', 0)} 秒后重新探测")
            if self.phases.get(name) != phase:
                self.phases[name] = phase
                self.record(self.phase_label(phase), name)
            if fresh and name == "UniVPN" and item.get("stages_s"):
                stages = item["stages_s"]
                if getattr(self, "last_stages", None) != (item["started_at"], stages):
                    self.last_stages = (item["started_at"], stages)
                    self.record("启动后 " + " · ".join(
                        f"{label} {stages[key]:g}s" for key, label in (
                            ("auth", "认证成功"), ("tunnel_observed", "检测到隧道"),
                            ("service_observed", "业务可用")) if key in stages), name)
            if name in self.running and item.get("id") and (name not in self.parents or item.get("desktop")):
                path = "local/univpn" if name == "UniVPN" else f"channel.html?id={item['id']}#login"
                login.config(state="normal", command=lambda p=path: self.open_login(self.url + p))
            else:
                login.config(state="disabled")
        self.update_controls()
        summary = f"{count} / {len(self.rows)} 在线" if fresh else "等待路由更新" if data else "管理台未就绪"
        self.summary.config(text=summary, fg=GREEN if count == len(self.rows) else MUTED)
        if self.busy and self.action in ("up", "reconnect"):
            phases = [phase for name, phase in self.phases.items() if not self.selected or name == self.selected]
            for phase in ("syncing_routes", "checking_proxy", "recovering_proxy", "waiting_login"):
                if phase in phases:
                    self.message.config(text=self.phase_label(phase), fg=BLUE)
                    break

    def open_login(self, url):
        if webbrowser.open(url):
            self.opened.add(url)
        else:
            self.record("无法打开默认浏览器，请从管理台登录")

    @staticmethod
    def phase_label(phase):
        return PHASES.get(phase, RECOVERY.get(phase, "状态未知"))

    def set_busy(self, busy):
        self.busy = busy
        self.update_controls()

    def update_controls(self):
        for control in (self.start, self.check):
            control.config(state="disabled" if self.busy or not self.gateway else "normal")
        locked = self.busy and not self.waiter
        for name, row in self.rows.items():
            active = name in self.running or any(self.parents.get(child) == name for child in self.running)
            row[3].config(state="disabled" if locked else "normal")
            row[4].config(state="normal" if active and not locked else "disabled")

    def operate(self, name, stop=False):
        action = "stop" if stop else "reconnect" if name in self.running else "up"
        children = [child for child, parent in self.parents.items() if parent == name]
        if stop or action == "reconnect" and (children or self.phases.get(name) == "online"):
            verb = "停止" if stop else "立即重连"
            note = f"{verb} {name} 将中断该通道上的连接。"
            if children:
                note += "\n" + ("同时停止 " if stop else "重连期间暂时影响 ") + "、".join(children) + "。"
            if not messagebox.askokcancel(verb + " " + name, note, parent=self.root, default="cancel"):
                return
        if self.waiter:
            # Wake the passive CLI wait. Do not kill WSL or interrupt a Docker mutation.
            self.queued = (action, name)
            self.waiter.close()
            self.waiter = None
            self.update_controls()
            self.message.config(text="结束上一次等待，准备执行所选操作…")
        else:
            self.run(action, name)

    def run(self, action, name=None):
        self.set_busy(True)
        self.action = action
        self.selected = name
        self.opened.clear()
        if name:
            self.verified.pop(name, None)
            for child, parent in self.parents.items():
                if name == parent:
                    self.verified.pop(child, None)
        else:
            self.verified.clear()
        verb = {"up": "正在启动", "verify": "正在验证分流", "reconnect": "正在重连", "stop": "正在停止"}[action]
        title = verb + " " + (name or "全部通道")
        if action in ("up", "reconnect") and name in self.parents and self.parents[name] not in self.running:
            title = "先启动父通道 " + self.parents[name]
        self.message.config(text=title, fg=BLUE)
        self.record(verb, name)
        self.worker(self.execute, action, name)

    def execute(self, action, name):
        if action in ("up", "reconnect"):
            prepare_windows()
            self.stream(["cmd.exe", "/d", "/c", "connect.cmd", "--prepare"])
        args = wsl(action, name)
        if action in ("up", "reconnect"):
            args.extend(["--no-browser", "--panel-wait"])
        if self.background and action == "up":
            args.append("--resume")
        self.stream(args)
        self.events.put((self.done,))

    def stream(self, args):
        with subprocess.Popen(args, cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW,
                              stdin=subprocess.PIPE if "--panel-wait" in args else subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace") as proc:
            for line in proc.stdout:
                if line.strip() == "Waiting for channels":
                    self.events.put((self.waiting, proc.stdin))
                elif line.strip():
                    self.events.put((self.progress, line.strip()))
            if proc.wait():
                raise subprocess.CalledProcessError(proc.returncode, args)

    def waiting(self, pipe):
        self.waiter = pipe
        self.update_controls()

    def progress(self, line):
        if line in MESSAGES:
            self.record(MESSAGES[line])
            self.message.config(text=MESSAGES[line], fg=BLUE)
        elif line.startswith("UniVPN recovery:"):
            state = line.split()[-1]
            if state in RECOVERY:
                self.message.config(text="UniVPN · " + RECOVERY[state], fg=BLUE)
                self.record(RECOVERY[state], "UniVPN")
        elif line.startswith("Sign in:"):
            self.root.deiconify()
            url = line.removeprefix("Sign in:").strip()
            if url.startswith(self.url) and url not in self.opened:
                self.open_login(url)
            self.record("请在浏览器完成认证")
            self.message.config(text="请在浏览器完成认证，也可点击对应的登录按钮", fg=BLUE)
        elif line.startswith("Dashboard:"):
            self.record("等待管理台和通道就绪")
        elif line.endswith(" verified via Clash"):
            name = line.removesuffix(" verified via Clash")
            self.verified[name] = time.strftime("%H:%M:%S")
            self.record("Clash 已验证", name)
            self.message.config(text=name + " 已通过 Clash 验证", fg=GREEN)
        elif not line.endswith(" online"):
            self.append_log(line)

    def done(self):
        self.waiter = None
        if self.queued:
            action, name = self.queued
            self.queued = None
            self.background = False
            self.record("已结束上一次等待")
            self.run(action, name)
            return
        self.record("操作完成")
        if self.background:
            self.closed = True
            self.root.destroy()
            return
        self.set_busy(False)
        if self.action == "stop":
            note = self.selected + " 已停止"
        else:
            note = (self.selected or "所选通道") + (" 已重连" if self.action == "reconnect" else " 已就绪")
            if self.verified:
                note += " · Clash 已验证"
        self.message.config(text=note, fg=GREEN)
        self.poll()

    def failed(self, error):
        self.waiter = self.queued = None
        self.record("操作未完成")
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

    def close_log(self, event):
        if event.widget is self.root:
            self.power.close()
            for handler in self.logger.handlers:
                handler.close()

    def record(self, message, name=None):
        # Only fixed UI messages and channel ordinals may reach disk.
        channel = f"通道 {list(self.rows).index(name) + 1} · " if name in self.rows else ""
        self.logger.info("%s%s", channel, message)
        self.append_log(f"{name} · {message}" if name else message)

    def append_log(self, text):
        self.log.config(state="normal")
        for line in text.splitlines():
            self.log.insert("end", time.strftime("%H:%M:%S  ") + line + "\n")
        self.log.see("end")
        self.log.config(state="disabled")


if __name__ == "__main__":
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MultiVpnSplit.VpnHub")
    window = tk.Tk()
    Panel(window, "--background" in sys.argv)
    window.mainloop()
