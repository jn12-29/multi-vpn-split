"""Windows status window for the same WSL launcher used by connect.cmd."""
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk

ROOT = Path(__file__).resolve().parent
events = queue.Queue()


def connect():
    try:
        clash = Path(os.environ["ProgramFiles"]) / "Clash Verge/clash-verge.exe"
        if clash.is_file():
            tasks = subprocess.check_output(["tasklist.exe", "/FI", "IMAGENAME eq clash-verge.exe",
                                             "/NH"], creationflags=subprocess.CREATE_NO_WINDOW)
            if b"clash-verge.exe" not in tasks.lower():
                os.startfile(clash)
        with subprocess.Popen(
            ["cmd.exe", "/d", "/c", "connect.cmd", "--gui"], cwd=ROOT,
            creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace",
        ) as proc:
            for line in proc.stdout:
                line = line.strip()
                if line:
                    events.put(line)
            events.put(proc.wait())
    except OSError as exc:
        events.put(str(exc))
        events.put(1)


def main():
    root = tk.Tk()
    if "--background" in sys.argv:
        root.withdraw()
    root.title("连接内网")
    root.configure(bg="white", padx=20, pady=16)
    title = tk.Label(root, text="正在启动 Docker 和内网通道", bg="white", fg="#172a44",
                     font=("Microsoft YaHei UI", 13, "bold"))
    title.pack(anchor="w", pady=(0, 10))
    output = tk.Text(root, width=62, height=9, wrap="word", borderwidth=0,
                     bg="white", fg="#304560", font=("Consolas", 10), state="disabled")
    output.pack(expand=True, fill="both")

    def refresh():
        while not events.empty():
            event = events.get()
            if isinstance(event, int):
                if event == 0:
                    title.configure(text="内网已就绪", fg="#13775b")
                    root.after(2200, root.destroy)
                else:
                    root.deiconify()
                    title.configure(text="连接未完成，请检查下方提示", fg="#b63d22")
                return
            if event.startswith("Sign in:"):
                root.deiconify()
                title.configure(text="请在浏览器中完成认证")
            output.configure(state="normal")
            output.insert("end", event + "\n")
            output.see("end")
            output.configure(state="disabled")
        root.after(150, refresh)

    threading.Thread(target=connect, daemon=True).start()
    refresh()
    root.mainloop()


if __name__ == "__main__":
    main()
