import configparser
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch

import init_nested
import split


class SettingsTests(unittest.TestCase):
    def setUp(self):
        example = (split.ROOT / "settings.example.toml").read_text()
        self.config = tomllib.loads(example.split("# [nested]")[0])
        self.inner = tomllib.loads("[nested]" + example.split("# [nested]")[1].replace("\n# ", "\n"))["nested"]

    def test_example_and_clash_output(self):
        split.validate(self.config)
        with self.assertRaises(ValueError):
            split.validate(self.config, live=True)
        js = split.clash(self.config)
        self.assertIn("vpn.campus.example", js)
        self.assertNotIn("__SPLIT_SETTINGS__", js)
        self.assertNotIn("jump.research.example", js)

    def test_no_ambiguous_suffix(self):
        self.config["channels"][0]["suffix"] = "lab.research.example"
        with self.assertRaises(ValueError):
            split.validate(self.config)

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
            with self.assertRaises(ValueError):
                init_nested.configure(root, template, "vpn-def", self.inner)

    def test_reuse_running_channel(self):
        gateway = split.Gateway(22810)
        first = self.config["channels"][0]
        gateway.wait = Mock(return_value=[dict(id="a", name=first["name"], status="logged_in",
            vpn_type="atrust_chromium", server=first["server"], probe_url=first["probe"])])
        gateway.api = Mock(return_value=dict(id="b"))
        self.assertEqual(gateway.ensure_channels(self.config), {"Campus": "a", "Research": "b"})
        gateway.api.assert_called_once()
        self.assertEqual(gateway.api.call_args.args[1]["vpn_type"], "atrust")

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
