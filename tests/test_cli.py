import configparser
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import Mock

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
