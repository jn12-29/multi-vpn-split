import configparser
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch, call

import init_nested
import provision
import split


class SettingsTests(unittest.TestCase):
    def setUp(self):
        example = (split.ROOT / "settings.example.toml").read_text()
        self.config = tomllib.loads(example.split("# [nested]")[0])
        self.inner = tomllib.loads("[nested]" + example.split("# [nested]")[1].replace("\n# ", "\n"))["nested"]

    def test_wait_for_wsl_docker_and_compose(self):
        with patch.object(provision, "docker", side_effect=[
                FileNotFoundError(), "", "linux", "", "linux", "2.0"]) as docker, \
                patch("provision.time.sleep") as sleep:
            provision.wait_docker()
            self.assertEqual(sleep.call_count, 3)
            docker.assert_called_with("compose", "version", "--short")
        with patch("provision.time.monotonic", side_effect=[0, 121]), \
                self.assertRaisesRegex(ValueError, "WSL integration"):
            provision.wait_docker()

    def test_login_opens_windows_url_protocol(self):
        gateway = split.Gateway(22810)
        with patch("split.shutil.which", return_value=True), patch("split.subprocess.run") as run:
            gateway.login("/channel.html?id=abc#login")
            run.assert_called_once_with(["rundll32.exe", "url.dll,FileProtocolHandler",
                                         gateway.url + "/channel.html?id=abc#login"], check=False)

    def test_do_not_reopen_login_during_proxy_recovery(self):
        gateway = split.Gateway(22810)
        gateway.ensure_channels = Mock(return_value={"Research": "r"})
        gateway.api = Mock(side_effect=[{"channels": {"Research": row}} for row in (
            {"phase": "recovering_proxy"}, {"phase": "syncing_routes"}, {"online": True})])
        with tempfile.TemporaryDirectory() as folder, patch("split.STATE", Path(folder)), \
                patch("split.prepare", return_value=False), patch("split.compose"), \
                patch("split.time.sleep"), patch("split.time.monotonic", side_effect=[0, 42, 46, 50]), \
                patch.object(gateway, "login") as login:
            gateway.up(self.config, ["Research"])
            login.assert_not_called()
            self.assertEqual(gateway.api.call_args_list[0].args, ("auto-routes/refresh", {}))

    def test_example_and_clash_output(self):
        split.validate(self.config)
        with self.assertRaises(ValueError):
            split.validate(self.config, live=True)
        js = split.clash(self.config)
        self.assertIn("vpn.campus.example", js)
        self.assertNotIn("__SPLIT_SETTINGS__", js)
        self.assertNotIn("jump.research.example", js)

    def test_panel_can_end_passive_wait_without_stopping_channels(self):
        gateway = split.Gateway(22810)
        gateway.ensure_channels = Mock(return_value={"Research": "r"})
        gateway.api = Mock(return_value={"channels": {"Research": {"online": False}}})
        with tempfile.TemporaryDirectory() as folder, patch("split.STATE", Path(folder)), \
                patch("split.prepare", return_value=False), patch("split.compose") as compose, \
                patch("select.select", return_value=([object()], [], [])):
            gateway.up(self.config, ["Research"], panel_wait=True)
        compose.assert_called_once_with("up", "-d", "app", check=True)
        gateway.api.assert_called_once_with("auto-routes/refresh", {})

    def test_no_ambiguous_suffix(self):
        self.config["channels"][0]["suffix"] = "lab.research.example"
        with self.assertRaises(ValueError):
            split.validate(self.config)

    def test_dns_options(self):
        ch = self.config["channels"][0]
        ch.update(dns_server="10.1.1.1", dns_cache_seconds=0, fake_ip_ranges=["192.0.2.0/24"])
        split.validate(self.config)
        for key, value in [("dns_server", "resolver.example"), ("dns_cache_seconds", -1),
                           ("dns_cache_seconds", False), ("fake_ip_ranges", ["bad"]),
                           ("fake_ip_ranges", "10.1.1.1/32")]:
            with self.subTest(key=key), patch.dict(ch, {key: value}), self.assertRaises(ValueError):
                split.validate(self.config)

    def test_panel_metadata(self):
        self.config["nested"] = self.inner
        self.assertEqual(split.panel_info(self.config), {
            "port": 22810, "verify": False,
            "channels": [{"name": "Campus", "chromium": True},
                         {"name": "Research", "chromium": False},
                         {"name": "UniVPN", "parent": "Campus"}],
        })

    def test_selective_start_keeps_all_policies(self):
        self.config["nested"] = self.inner
        self.config["local"]["clash_port"] = 7890
        gateway = split.Gateway(22810)
        online = {name: {"online": True} for name in ("Campus", "Research", "UniVPN")}
        gateway.api = Mock(return_value={"channels": online})
        gateway.ensure_channels = Mock(side_effect=lambda plan: {
            ch["name"]: ch["name"].lower() for ch in plan["channels"]})
        for selected, expected, nested in [
            (["Campus"], ["Campus"], False),
            (["Research"], ["Research"], False),
            (["UniVPN"], ["Campus"], True),
            (None, ["Campus", "Research"], True),
        ]:
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as folder, \
                    patch("split.STATE", Path(folder)), patch("split.prepare", return_value=False) as prepare, \
                    patch("split.compose") as compose, patch("split.verify_clash") as verify:
                local = Path(folder) / "local"
                local.mkdir()
                split.recovery.set_stopped(local, {"UniVPN"})
                gateway.up(self.config, selected)
                prepare.assert_called_once_with(self.config)
                plan = gateway.ensure_channels.call_args.args[0]
                self.assertEqual([ch["name"] for ch in plan["channels"]], expected)
                self.assertEqual("nested" in plan, nested)
                self.assertEqual("UniVPN" in split.recovery.stopped(local), not nested)
                self.assertEqual(compose.call_count, 2 if nested else 1)
                if nested:
                    self.assertEqual(compose.call_args.kwargs["parent"], "vpn-campus")
                    self.assertEqual(compose.call_args.args[0], "create")
                verify.assert_called_once_with(plan)

    def test_selective_stop_and_resume(self):
        self.config["nested"] = self.inner
        gateway = split.Gateway(22810)
        gateway.wait = Mock(return_value=[])
        gateway.api = Mock(side_effect=[
            [dict(name="Campus", id="a", status="running"), dict(name="Research", id="b", status="running")],
            {}, {}, {"channels": {"Research": {"online": True}}}])
        gateway.ensure_channels = Mock(return_value={"Research": "b"})
        with tempfile.TemporaryDirectory() as folder, patch("split.STATE", Path(folder)), \
                patch("split.prepare", return_value=False), patch("split.compose") as compose:
            local = Path(folder) / "local"
            local.mkdir()
            gateway.stop(self.config, ["Campus"])
            compose.assert_called_once_with("stop", "univpn", check=True)
            gateway.api.assert_has_calls([call("channels/a/stop", {}), call("auto-routes/refresh", {})])
            self.assertEqual(split.recovery.stopped(local), {"Campus", "UniVPN"})
            gateway.up(self.config, resume=True)
            self.assertEqual(split.channel_names(gateway.ensure_channels.call_args.args[0]), {"Research"})
            split.recovery.set_stopped(local, split.channel_names(self.config))
            gateway.up(self.config, resume=True)
            gateway.ensure_channels.assert_called_once()

    def test_resume_does_not_undo_dashboard_stop(self):
        self.config["nested"] = self.inner
        gateway = split.Gateway(22810)
        gateway.wait = Mock(return_value=[dict(name="Campus", status="stopped")])
        gateway.ensure_channels = Mock(return_value={"Research": "b"})
        gateway.api = Mock(return_value={"channels": {"Research": {"online": True}}})
        with tempfile.TemporaryDirectory() as folder, patch("split.STATE", Path(folder)), \
                patch("split.prepare", return_value=False), patch("split.compose") as compose:
            gateway.up(self.config, resume=True)
            self.assertEqual(split.channel_names(gateway.ensure_channels.call_args.args[0]), {"Research"})
            compose.assert_called_once_with("up", "-d", "app", check=True)

    def test_protection_options(self):
        for key, value in [("pids_limit", 160), ("memory_mb", 0), ("cpus", False),
                           ("dante_growth", 200), ("resume_gap_seconds", 5), ("unknown", True)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                split.validate(self.config | {"protection": {key: value}})
        options = split.limits.options({"cpus": 1.5, "memory_mb": 1024})
        caps = split.limits.resources(options)
        self.assertEqual(caps["cpu_quota"], 150000)
        self.assertEqual(caps["mem_limit"], 1024**3)

    def test_recovery_options(self):
        split.validate_recovery({"unresponsive_timeout": 0})
        split.validate_recovery({"stale_tunnel_timeout": 0})
        for value in (-1, False, 2.5, "90"):
            with self.assertRaises(ValueError):
                split.validate_recovery({"stale_tunnel_timeout": value})
        for key, value in [("enabled", 1), ("retry_intervals", []), ("retry_intervals", [30, 5]),
                           ("check_interval", 0), ("login_timeout", False), ("unknown", True),
                           ("restart_cooldown", 0), ("unresponsive_timeout", -1)]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.config["recovery"] = {key: value}
                split.validate(self.config)

    def test_health_probes(self):
        self.config["nested"] = self.inner
        split.validate(self.config)
        for bad in ("tcp://192.0.2.49:80", ["icmp://192.0.2.49:123"], ["tcp://192.0.2.49"],
                    ["icmp://host.example"], [self.inner["probe"]], [False], ["tcp://192.0.2.49:0"]):
            self.inner["health_probes"] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                split.validate(self.config)

    def test_verify_nested_alone_and_reject_unknown_before_start(self):
        with patch("split.prepare") as prepare, self.assertRaises(ValueError):
            split.Gateway(22810).up(self.config, ["Campus", "UniVPN"])
        prepare.assert_not_called()
        self.config["nested"] = self.inner
        plan = split.select_channels(self.config, ["UniVPN"])
        self.assertEqual(plan["channels"], [])
        self.assertEqual(plan["nested"], self.inner)

    def test_no_credentials(self):
        ch = self.config["channels"][0]
        ch["server"] = "https://account@vpn.campus.example"
        with self.assertRaises(ValueError):
            split.validate(self.config)
        ch["server"] = "https://vpn.campus.example"
        ch["password"] = "example"
        with self.assertRaises(ValueError):
            split.validate(self.config)

    def test_parent_and_profile(self):
        self.config["nested"] = self.inner
        split.validate(self.config)
        self.inner["parent"] = "Missing"
        with self.assertRaises(ValueError):
            split.validate(self.config)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            template = root / "template.ini"
            template.write_text("[ADVANCED]\n[PROXY]\n")
            init_nested.configure(root, template, "vpn-abc", self.inner)
            ini = configparser.ConfigParser()
            ini.read(root / "sysconfig.ini")
            self.assertEqual(ini["PROXY"]["ProxyAddr"], "vpn-abc")
            self.assertEqual(ini["ADVANCED"]["ClientServerCheck"], "1")
            self.assertEqual(ini["Session0"]["AutoLogin"], "0")
            self.inner["gateway"] = "192.0.2.25"
            with self.assertRaises(SystemExit) as result:
                init_nested.configure(root, template, "vpn-def", self.inner)
            self.assertEqual(result.exception.code, 43)

    def test_reuse_running_channel(self):
        gateway = split.Gateway(22810)
        first = self.config["channels"][0]
        gateway.wait = Mock(return_value=[dict(id="a", name=first["name"], status="logged_in",
            vpn_type="atrust_chromium", server=first["server"], probe_url=first["probe"])])
        gateway.api = Mock(return_value=dict(id="b"))
        self.assertEqual(gateway.ensure_channels(self.config), {"Campus": "a", "Research": "b"})
        gateway.api.assert_called_once()
        self.assertEqual(gateway.api.call_args.args[1]["vpn_type"], "atrust")

    def test_reconnect_one_client_reuses_volume_and_aborts_pending_stop(self):
        gateway = split.Gateway(22810)
        ch = self.config["channels"][0]
        plan = split.select_channels(self.config, [ch["name"]])
        gateway.wait = Mock(return_value=[dict(id="a", name=ch["name"], status="logged_in",
            vpn_type="atrust_chromium", server=ch["server"], probe_url=ch["probe"])])
        gateway.api = Mock(return_value={})
        gateway.ensure_channels(plan, reconnect=ch["name"])
        self.assertEqual(gateway.api.call_args_list,
                         [call("channels/a/stop", {}), call("channels/a/start?reuse=true", {})])
        gateway.api = Mock(return_value={"stop_pending": True})
        with self.assertRaises(RuntimeError):
            gateway.ensure_channels(plan, reconnect=ch["name"])
        gateway.api.assert_called_once_with("channels/a/stop", {})

    def test_nested_reconnect_waits_for_configured_parent_and_new_service(self):
        self.config["nested"] = self.inner
        self.inner["parent"] = "Research"
        gateway = split.Gateway(22810)
        gateway.ensure_channels = Mock(return_value={"Research": "b"})
        def status(parent, child):
            return {"channels": {"Research": {"online": parent},
                                 "UniVPN": {"running": True, "online": child}}}
        gateway.api = Mock(side_effect=[status(False, False), status(True, True), {"state": "starting"},
                                       status(True, False), status(True, True)])
        with tempfile.TemporaryDirectory() as folder, patch("split.STATE", Path(folder)), \
                patch("split.prepare", return_value=False), patch("split.compose") as compose, \
                patch("split.time.sleep"), patch("split.subprocess.check_output", return_value="running 0"):
            gateway.up(self.config, ["UniVPN"], reconnect=True)
            compose.assert_called_once_with("up", "-d", "app", check=True)
        self.assertEqual(gateway.api.call_args_list, [call("auto-routes/refresh", {}), call("auto-routes"),
                         call("auto-routes/reconnect", {}), call("auto-routes"), call("auto-routes")])
        plan = gateway.ensure_channels.call_args.args[0]
        self.assertEqual(split.channel_names(plan), {"Research", "UniVPN"})

    def test_stopping_nested_leaves_parent_running(self):
        self.config["nested"] = self.inner
        gateway = split.Gateway(22810)
        gateway.api = Mock(side_effect=[[dict(name="Campus", id="a", status="running")], {}])
        with tempfile.TemporaryDirectory() as folder, patch("split.STATE", Path(folder)), patch("split.compose") as compose:
            local = Path(folder) / "local"
            local.mkdir()
            gateway.stop(self.config, ["UniVPN"])
            self.assertEqual(split.recovery.stopped(local), {"UniVPN"})
            compose.assert_called_once_with("stop", "univpn", check=True)
            self.assertEqual(gateway.api.call_args_list, [call("channels"), call("auto-routes/refresh", {})])

    def test_stopped_channel_requests_same_container(self):
        gateway = split.Gateway(22810)
        self.config["channels"] = self.config["channels"][:1]
        ch = self.config["channels"][0]
        gateway.wait = Mock(return_value=[dict(id="abc", name=ch["name"], status="stopped",
            vpn_type="atrust_chromium", server=ch["server"], probe_url=ch["probe"])])
        gateway.api = Mock()
        gateway.ensure_channels(self.config)
        gateway.api.assert_called_once_with("channels/abc/start?reuse=true", {})

    def test_pin_before_saved_login(self):
        self.config["nested"] = self.inner
        key = "startup_pin_instead_of_client_check"
        self.inner[key] = ""
        with self.assertRaises(ValueError):
            split.validate(self.config)
        self.inner[key] = "a" * 64
        split.validate(self.config)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "sysconfig.ini"
            original = "[ADVANCED]\n[PROXY]\n[Session0]\nAutoLogin=1\nRemPwd=1\n"
            path.write_text(original)
            with patch.object(init_nested, "verify_gateway", return_value=False):
                with self.assertRaises(SystemExit) as result:
                    init_nested.configure(root, path, "vpn-abc", self.inner)
                self.assertEqual(result.exception.code, 42)
                self.assertEqual(path.read_text(), original)
            with patch.object(init_nested, "verify_gateway", return_value=True):
                init_nested.configure(root, path, "vpn-abc", self.inner)
            ini = configparser.ConfigParser()
            ini.read(path)
            self.assertEqual(ini["ADVANCED"]["ClientServerCheck"], "0")
            self.assertEqual(ini["Session0"]["AutoLogin"], "1")
            del self.inner[key]
            init_nested.configure(root, path, "vpn-abc", self.inner)
            ini.read(path)
            self.assertEqual(ini["ADVANCED"]["ClientServerCheck"], "1")

    def test_clash_verification(self):
        self.config["local"]["clash_port"] = 7890
        self.config["channels"][0]["verify"] = "tls://office.campus.example:443"
        self.config["nested"] = self.inner
        split.validate(self.config)
        with patch.object(split, "check_service", return_value=True) as check:
            split.verify_clash(self.config)
            self.assertEqual(check.call_count, 3)
            check.assert_any_call(7890, "tls://office.campus.example:443")
            check.assert_any_call(7890, self.inner["probe"])
