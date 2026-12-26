"""Test the installer without touching the user's folders or Docker daemon."""
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import provision
import windows_setup as setup


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = setup.configuration("")
        self.cfg["channels"] = [
            dict(name="Campus", server="https://vpn.campus.test", suffix="campus.test",
                 probe="tls://portal.campus.test:443", chromium=True),
            dict(name="研究", server="https://vpn.lab.test", suffix="lab.test", probe="ssh://jump.lab.test:22"),
        ]
        self.cfg["nested"] = dict(parent="Campus", gateway="198.51.100.8", port=9443, interface="tun1",
                                  image="local/client:1", probe="ssh://198.51.100.9:22",
                                  startup_pin_instead_of_client_check="a" * 64)

    def test_roundtrip_and_update(self):
        original = "# User note\n" + setup.serialize("", self.cfg)
        cfg = setup.configuration(original)
        self.assertEqual(cfg, self.cfg)
        self.assertEqual(setup.serialize(original, cfg), original)
        cfg["local"]["clash_port"] = 7890
        cfg["local"]["exclude"] = ["192.168.8.0/24"]
        cfg["recovery"]["enabled"] = False
        cfg["recovery"]["stale_tunnel_timeout"] = 0
        cfg["recovery"]["unresponsive_timeout"] = 75
        cfg["recovery"]["restart_cooldown"] = 360
        cfg["nested"]["health_probes"] = ["icmp://198.51.100.9", "tcp://198.51.100.10:443"]
        cfg["protection"]["memory_mb"] = 2048
        edited = setup.serialize(original, cfg)
        self.assertTrue(edited.startswith("# User note"))
        self.assertEqual(tomllib.loads(edited), cfg)
        del cfg["nested"]
        cfg["channels"].pop()
        self.assertEqual(tomllib.loads(setup.serialize(edited, cfg)), cfg)

    def test_private_file_protects_existing_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "user" / "settings.toml"
            text = setup.serialize("", self.cfg)
            provision.save_settings(file, "", text)
            if os.name == "posix":
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(ValueError):
                provision.save_settings(file, text, "[local]\n")
            with self.assertRaises(ValueError):
                provision.save_settings(file, "", text + "\n")
            self.assertEqual(file.read_text(encoding="utf-8"), text)

    def test_no_save_if_build_fails(self):
        checks = dict(engine="linux/x86_64", compose="2", git=True, ip=True)
        with patch.object(setup, "provision") as channel, patch.object(setup, "diagnose", return_value=checks), \
                patch.object(setup, "stream", side_effect=[None, RuntimeError("Build failed")]):
            with self.assertRaisesRegex(RuntimeError, "Build failed"):
                setup.deploy("", self.cfg, True, print)
            channel.assert_called_once_with("image", "local/client:1")

    def test_reuse_skips_build_and_does_not_start(self):
        checks = dict(engine="linux/x86_64", compose="2", git=True, ip=True, built=True)
        original = setup.serialize("", self.cfg)
        with patch.object(setup, "provision") as channel, patch.object(setup, "diagnose", return_value=checks), \
                patch.object(setup, "stream") as stream:
            self.assertEqual(setup.deploy(original, self.cfg, False, print), original)
            stream.assert_called_once()
            channel.assert_called_with("save", [original, original])

    def test_explicit_local_image_build(self):
        checks = dict(engine="linux/x86_64", compose="2", git=True, ip=True, built=False)
        with patch.object(setup, "provision") as channel, patch.object(setup, "diagnose", return_value=checks), \
                patch.object(setup, "stream") as stream:
            setup.deploy("", self.cfg, True, print, "D:/approved image")
            self.assertEqual(stream.call_args_list[1].args[0],
                             ["wsl.exe", "--cd", "D:/approved image", "--exec", "docker", "build",
                              "-t", "local/client:1", "."])
            self.assertEqual(stream.call_args_list[2].args[0][-2:], ["provision.py", "build"])
            self.assertEqual(channel.call_args.args[0], "save")


@unittest.skipUnless(sys.platform == "win32", "Windows Shell integration")
class ShellTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folders = {key: Path(tmp.name) / "VPN Hub 测试" / key for key in setup.FOLDERS}
        self.links = setup.Shortcuts(self.folders)

    def test_panel_refresh_browser_and_private_log(self):
        import runpy
        import tkinter as tk
        import time
        Panel = runpy.run_path(str(setup.ROOT / "connect.pyw"))["Panel"]
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.dict(os.environ, LOCALAPPDATA=str(self.folders["Programs"])), \
                patch.object(Panel, "worker") as worker, patch("webbrowser.open") as browser, \
                patch.object(root, "deiconify"), patch.object(root, "after"):
            panel = Panel(root)
            panel.populate(dict(port=22810, verify=True, channels=[dict(name="PrivateSite"),
                                dict(name="UniVPN", parent="PrivateSite")]))
            row = dict(id="private-id", phase="checking_proxy", networks=1, online=False, running=True)
            data = dict(updated=time.time(), channels={"PrivateSite": row, "UniVPN": dict(id="univpn")})
            panel.refresh.invoke()
            panel.render(data)
            worker.assert_called_with(panel.read_status, True)
            with patch.object(panel.gateway, "api", return_value=data) as api:
                panel.read_status(True)
                api.assert_called_once_with("auto-routes/refresh", {})
                panel.dispatch()
            self.assertEqual(panel.refresh["state"], "normal")
            self.assertIn("检查代理", panel.rows["PrivateSite"][0]["text"])
            self.assertEqual(panel.rows["UniVPN"][2]["state"], "disabled")
            self.assertEqual(panel.rows["UniVPN"][3]["text"], "启动")
            self.assertEqual(panel.rows["UniVPN"][4]["state"], "disabled")
            self.assertEqual(panel.rows["PrivateSite"][3]["text"], "立即重连")
            with patch.object(panel, "run") as run:
                panel.rows["UniVPN"][3].invoke()
                run.assert_called_once_with("up", "UniVPN")
            data["channels"]["UniVPN"].update(tunnel=True, forwarding=True, authenticated=True, running=True,
                started_at=1, stages_s=dict(auth=2, tunnel_observed=4))
            data["recovery"] = dict(state="unresponsive", retry_at=time.time() + 120)
            panel.render(data)
            self.assertIn("多项探测失败", panel.rows["UniVPN"][0]["text"])
            self.assertIn("自动重连", panel.rows["UniVPN"][1]["text"])
            self.assertIn("认证成功", panel.log.get("1.0", "end-1c"))
            self.assertEqual(panel.rows["UniVPN"][3]["text"], "立即重连")
            with patch.object(panel, "run") as run, patch("tkinter.messagebox.askokcancel", return_value=False) as ask:
                panel.rows["PrivateSite"][4].invoke()
                self.assertIn("同时停止 UniVPN", ask.call_args.args[1])
                run.assert_not_called()
                ask.return_value = True
                panel.rows["UniVPN"][3].invoke()
                run.assert_called_once_with("reconnect", "UniVPN")
                panel.rows["UniVPN"][4].invoke()
                run.assert_called_with("stop", "UniVPN")
            panel.run("stop", "UniVPN")
            worker.assert_called_with(panel.execute, "stop", "UniVPN")
            panel.render(data)
            self.assertEqual(panel.rows["UniVPN"][4]["state"], "disabled")
            panel.done()
            self.assertIn("已停止", panel.message["text"])
            panel.render(data)
            panel.run("up")
            from io import StringIO
            pipe = StringIO()
            panel.waiting(pipe)
            panel.rows["UniVPN"][3].invoke()
            self.assertTrue(pipe.closed)
            self.assertEqual(panel.queued, ("reconnect", "UniVPN"))
            panel.done()
            worker.assert_called_with(panel.execute, "reconnect", "UniVPN")
            panel.done()
            panel.render(data)
            url = panel.url + "channel.html?id=private-id#login"
            panel.progress("Sign in: " + url)
            panel.progress("Sign in: " + url)
            panel.progress("Sign in: https://example.invalid/")
            browser.assert_called_once_with(url)
            panel.progress("PrivateSite verified via Clash")
            row.update(online=True, phase="online")
            panel.render(data)
            self.assertIn("Clash 已验证", panel.rows["PrivateSite"][0]["text"])
            panel.power.subscription.Callback(None, 0x12, None)
            panel.dispatch()
            self.assertFalse(panel.verified)
            worker.assert_called_with(panel.update_network)
            with patch("subprocess.run") as network:
                panel.update_network()
                self.assertEqual(network.call_args.args[0][-1], "network")
                panel.dispatch()
                worker.assert_called_with(panel.read_status, True)
            panel.progress("internal.example\npassword=secret")
            for line in panel.log.get("1.0", "end-1c").splitlines():
                self.assertRegex(line, r"^\d\d:\d\d:\d\d  ")
            disk = (self.folders["Programs"] / "VPN Hub/logs/panel.log").read_text(encoding="utf-8")
            self.assertIn("通道 1 · Clash 已验证", disk)
            for private in ("PrivateSite", "private-id", "http", "internal.example", "secret"):
                self.assertNotIn(private, disk)

    def test_install_repair_uninstall_in_sandbox(self):
        self.links.apply({"Programs"})
        self.assertEqual(self.links.inspect(), {"Programs"})
        self.links.apply(set(setup.FOLDERS))
        self.links.apply(set(setup.FOLDERS))
        for key, path in self.links.paths.items():
            link = self.links.link(path)
            self.assertEqual("--background" in link.GetArguments(), key == "Startup")
            self.assertEqual(Path(link.GetPath(0)[0]), setup.PYTHONW)
            self.assertEqual(Path(link.GetWorkingDirectory()), setup.ROOT)
            self.assertIn("vpn-hub.ico", link.GetIconLocation()[0])
        self.links.apply({"Programs"})
        self.assertEqual(self.links.inspect(), {"Programs"})
        self.links.apply(set())
        self.assertFalse(self.links.inspect())

    def test_foreign_link_is_preserved(self):
        path = self.links.paths["Desktop"]
        path.parent.mkdir(parents=True)
        link = self.links.link()
        link.SetPath(str(setup.PYTHONW))
        link.SetDescription("Another application")
        self.links.save(link, path)
        with self.assertRaises(ValueError):
            self.links.apply(set())
        self.assertTrue(path.is_file())

    def test_new_wizard_does_not_opt_in_to_autostart(self):
        import install
        root = install.tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(setup, "Shortcuts", return_value=self.links):
            wizard = install.Wizard(root)
            self.assertEqual(wizard.selected_links(), {"Programs"})
            wizard.manage()
            wizard.uninstall()
            self.assertFalse(self.links.inspect())

    def test_wizard_first_setup_and_uninstall(self):
        import install
        import time
        root = install.tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)

        def press(frame, caption):
            btn = next(w for w in frame.winfo_children()
                       if isinstance(w, install.tk.Button) and w["text"] == caption)
            btn.invoke()
            root.update()

        def finish():
            deadline = time.monotonic() + 5
            while wizard.busy and time.monotonic() < deadline:
                root.update()
                time.sleep(0.02)
            self.assertFalse(wizard.busy)

        checks = dict(python="3.13", git=True, ip=True, engine="linux/x86_64", compose="2",
                      configured=False, built=False, clash=True)
        with patch.object(setup, "Shortcuts", return_value=self.links), \
                patch.object(setup, "diagnose", return_value=checks), \
                patch.object(setup, "provision", return_value="") as bridge, \
                patch.object(setup, "stream") as stream:
            wizard = install.Wizard(root)
            wizard.environment()
            finish()
            wizard.channels()
            wizard.edit_channel()
            win = next(w for w in root.winfo_children() if isinstance(w, install.tk.Toplevel))
            inputs = [e for row in win.winfo_children() for e in row.winfo_children()
                      if isinstance(e, install.ttk.Entry)]
            for entry, value in zip(inputs, ("Campus", "https://vpn.school.test/", "school.test",
                                             "tls://portal.school.test:443", "", "10.1.1.1", "0", "192.0.2.0/24")):
                entry.insert(0, value)
            press(win, "保存通道")
            self.assertEqual(wizard.cfg["channels"][0]["name"], "Campus")
            self.assertEqual(wizard.cfg["channels"][0]["dns_cache_seconds"], 0)
            self.assertEqual(wizard.cfg["channels"][0]["fake_ip_ranges"], ["192.0.2.0/24"])
            wizard.nested()
            press(wizard.footer, "下一步  →")
            press(wizard.footer, "保存并部署")
            finish()
            self.assertEqual(wizard.title["text"], "安装完成")
            self.assertEqual(self.links.inspect(), {"Programs"})
            self.assertEqual(bridge.call_args.args[0], "save")
            self.assertEqual(stream.call_args.args[0][-2:], ["split.py", "up"])
            wizard.uninstall()
            press(wizard.footer, "确认卸载")
            self.assertFalse(self.links.inspect())
            self.assertEqual(stream.call_args.args[0][-1], "up")
