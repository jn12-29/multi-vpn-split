"""Multi VPN Split CLI. Run in the WSL distribution connected to Docker Desktop."""
import argparse
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import time
import tomllib
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

import sources

ROOT = sources.ROOT
CONFIG = Path.home() / ".config/multi-vpn-split/settings.toml"
STATE = Path(os.getenv("MVSPLIT_HOME", Path.home() / ".local/share/multi-vpn-split"))
PORTS = ("ui_port", "proxy_port", "return_port", "desktop_port")
HTTP = build_opener(ProxyHandler({}))


def fields(obj, required, optional=()):
    missing = set(required) - obj.keys()
    unknown = obj.keys() - set(required) - set(optional)
    if missing or unknown:
        raise ValueError(f"Missing keys {sorted(missing)}, unexpected keys {sorted(unknown)}")


def hostname(value):
    return re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", value)


def endpoint(value, schemes):
    url = urlsplit(value)
    if (url.scheme not in schemes or not hostname(url.hostname or "") or url.username is not None
            or url.query or url.fragment or url.port == 0
            or (url.scheme != "https" and (not url.port or url.path))):
        raise ValueError(f"Expected a host with scheme {schemes}, no credentials or parameters")
    return url.hostname


def validate(cfg, live=False):
    fields(cfg, ("local", "channels"), ("nested",))
    local = cfg["local"]
    fields(local, (*PORTS, "exclude"), ("clash_port",))
    ports = [local[p] for p in PORTS]
    if "clash_port" in local:
        ports.append(local["clash_port"])
    if len(set(ports)) != len(ports) or any(type(p) is not int or not 1024 <= p <= 65535 for p in ports):
        raise ValueError("Use distinct ports between 1024 and 65535")
    for value in local["exclude"]:
        ipaddress.IPv4Network(value)
    names, suffixes = set(), set()
    for ch in cfg["channels"]:
        fields(ch, ("name", "server", "suffix", "probe"), ("chromium", "verify"))
        if "verify" in ch:
            endpoint(ch["verify"], ("tls", "ssh"))
        name, suffix = ch["name"], ch["suffix"]
        if name in names or not name.strip() or name == "UniVPN":
            raise ValueError("Use unique channel names other than UniVPN")
        if not hostname(suffix) or any(("." + s).endswith("." + suffix)
                                       or ("." + suffix).endswith("." + s) for s in suffixes):
            raise ValueError("Use distinct, non-overlapping lowercase DNS suffixes")
        names.add(name)
        suffixes.add(suffix)
        if not isinstance(ch.get("chromium", False), bool):
            raise ValueError("chromium must be a boolean")
        server = endpoint(ch["server"], ("https",))
        probe = endpoint(ch["probe"], ("tls", "ssh"))
        if live and any(s.endswith(".example") for s in (server, probe, suffix)):
            raise ValueError("Replace the example addresses in settings.toml before starting")
    if not names:
        raise ValueError("Configure at least one aTrust channel")
    if "nested" in cfg:
        inner = cfg["nested"]
        fields(inner, ("parent", "gateway", "port", "interface", "probe", "image"),
               ("startup_pin_instead_of_client_check",))
        if "startup_pin_instead_of_client_check" in inner and not re.fullmatch(
                r"[0-9a-f]{64}", inner["startup_pin_instead_of_client_check"]):
            raise ValueError("Expected a lowercase SHA-256 certificate fingerprint")
        if inner["parent"] not in names:
            raise ValueError("nested.parent must name an aTrust channel")
        ipaddress.IPv4Address(inner["gateway"])
        if type(inner["port"]) is not int or not 1 <= inner["port"] <= 65535:
            raise ValueError("Invalid nested gateway port")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", inner["interface"]) or not re.fullmatch(
                r"[a-z0-9./:@_-]+", inner["image"]):
            raise ValueError("Invalid nested interface or image")
        ipaddress.IPv4Address(endpoint(inner["probe"], ("ssh", "tls")))
        if live and inner["gateway"].startswith("192.0.2."):
            raise ValueError("Replace the example nested gateway")


def clash(cfg):
    local = cfg["local"]
    settings = dict(ui=local["ui_port"], proxy=local["proxy_port"], back=local["return_port"],
                    gateways=[urlsplit(ch["server"]).hostname for ch in cfg["channels"]])
    body = (ROOT / "clash.js").read_text().replace("__SPLIT_SETTINGS__", json.dumps(settings))
    return body + "\nfunction main(config, profileName) { return withMultiVpn(config); }\n"


def panel_info(cfg):
    """Expose only the fields needed by the Windows launcher."""
    channels = [{"name": ch["name"], "chromium": ch.get("chromium", False)}
                for ch in cfg["channels"]]
    if "nested" in cfg:
        channels.append({"name": "UniVPN", "parent": cfg["nested"]["parent"]})
    return {"port": cfg["local"]["ui_port"], "verify": "clash_port" in cfg["local"],
            "channels": channels}


def select_channels(cfg, names, *, start=False):
    if not names:
        return cfg
    selected = set(names)
    unknown = selected - {ch["name"] for ch in panel_info(cfg)["channels"]}
    if unknown:
        raise ValueError("Unknown channel: " + ", ".join(sorted(unknown)))
    plan = {"local": cfg["local"]}
    if "UniVPN" in selected:
        plan["nested"] = cfg["nested"]
        if start:
            selected.add(cfg["nested"]["parent"])
    plan["channels"] = [ch for ch in cfg["channels"] if ch["name"] in selected]
    return plan


def prepare(cfg):
    local = STATE / "local"
    local.mkdir(parents=True, exist_ok=True)
    (STATE / "mihomo").mkdir(exist_ok=True)
    for name in ("compose.yaml", "init_nested.py"):
        shutil.copyfile(ROOT / name, STATE / name)
    env_file = STATE / ".env"
    if env_file.exists():
        saved = dict(line.split("=", 1) for line in env_file.read_text().splitlines())
        env = {key: saved[key] for key in ("CONTROLLER_SECRET", "VNC_PASSWORD")}
    else:
        env = dict(CONTROLLER_SECRET=secrets.token_hex(24), VNC_PASSWORD=secrets.token_hex(4))
    env.update({key.upper(): cfg["local"][key] for key in PORTS})
    if "nested" in cfg:
        env.update(INNER_IMAGE=cfg["nested"]["image"], INNER_INTERFACE=cfg["nested"]["interface"])
    env_file.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
    config = STATE / "mihomo/config.yaml"
    if not config.exists():
        template = (STATE / "config.template.yaml").read_text()
        config.write_text(template.replace("__SECRET__", env["CONTROLLER_SECRET"]))
    settings = local / "settings.json"
    changed = settings.exists() and json.loads(settings.read_text()) != cfg
    if changed or not settings.exists():
        settings.write_text(json.dumps(cfg))
    addresses = local / "connected.new"
    addresses.write_bytes(subprocess.check_output(["ip", "-j", "-4", "addr", "show", "up"]))
    addresses.replace(local / "connected.json")
    return changed


def compose(*args, parent="", **kwargs):
    return subprocess.run(["docker", "compose", "--profile", "nested", *args], cwd=STATE,
                          env=dict(os.environ, PARENT_HOST=parent), **kwargs)


def check_service(port, url):
    target = urlsplit(url)
    proxy = http.client.HTTPConnection("127.0.0.1", port, timeout=7)
    proxy.set_tunnel(target.hostname, target.port)
    try:
        proxy.connect()
        if target.scheme == "ssh":
            with proxy.sock.makefile("rb") as stream:
                return stream.read(4) == b"SSH-"
        with ssl.create_default_context().wrap_socket(proxy.sock, server_hostname=target.hostname):
            return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        proxy.close()


def verify_clash(cfg):
    port = cfg["local"]["clash_port"]
    checks = {ch["name"]: ch.get("verify", ch["probe"]) for ch in cfg["channels"]}
    if "nested" in cfg:
        checks["UniVPN"] = cfg["nested"]["probe"]
    deadline = time.monotonic() + 75
    while checks:
        for name, url in list(checks.items()):
            if check_service(port, url):
                print(name, "verified via Clash", flush=True)
                del checks[name]
        if checks:
            if time.monotonic() >= deadline:
                raise RuntimeError("Check Clash routing for " + ", ".join(checks))
            time.sleep(4)


class Gateway:
    def __init__(self, port):
        self.url = f"http://127.0.0.1:{port}"

    def api(self, path, body=None, timeout=120):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(self.url + "/api/" + path, data=data, headers={"Content-Type": "application/json"})
        with HTTP.open(req, timeout=timeout) as response:
            return json.load(response)

    def wait(self):
        for _ in range(45):
            try:
                return self.api("channels", timeout=2)
            except (URLError, OSError):
                time.sleep(1)
        raise RuntimeError(f"Gateway unavailable at {self.url}. Check Docker Compose logs.")

    def login(self, path):
        url = self.url + path
        print("Sign in:", url, flush=True)
        if shutil.which("explorer.exe"):
            subprocess.Popen(["explorer.exe", url])

    def ensure_channels(self, cfg):
        current = {c["name"]: c for c in self.wait()}
        ids = {}
        for ch in cfg["channels"]:
            name = ch["name"]
            desired = dict(name=name, server=ch["server"], probe_url=ch["probe"],
                           vpn_type="atrust_chromium" if ch.get("chromium") else "atrust")
            item = current.get(name)
            if not item:
                item = self.api("channels", desired)
            elif any(item[k] != v for k, v in desired.items()):
                raise ValueError(f"Saved channel {name} differs. Review it in the dashboard.")
            elif item["status"] in ("error", "stopped", "down"):
                self.api(f"channels/{item['id']}/start?reuse=true", {})
            ids[name] = item["id"]
        return ids

    def up(self, cfg, names=None):
        plan = select_channels(cfg, names, start=True)
        # The gateway must keep every channel's routing policy even on partial starts.
        changed = prepare(cfg)
        inner = plan.get("nested")
        if inner:
            (STATE / "local/nested-stopped").unlink(missing_ok=True)
        compose("up", "-d", *(["--force-recreate"] if changed else []), "app", check=True)
        print("Dashboard:", self.url, flush=True)
        ids = self.ensure_channels(plan)
        pending = dict(ids)
        opened = set()
        start = time.monotonic()
        nested_start = None
        while time.monotonic() - start < 600:
            status = self.api("auto-routes")["channels"]
            for name, cid in list(pending.items()):
                if status.get(name, {}).get("online"):
                    print(name, "online", flush=True)
                    del pending[name]
                elif name not in opened and time.monotonic() - start > 35:
                    self.login(f"/channel.html?id={cid}#login")
                    opened.add(name)
            if inner and inner["parent"] not in pending:
                if not nested_start:
                    compose("up", "-d", "--pull", "never", "univpn",
                            parent="vpn-" + ids[inner["parent"]], check=True)
                    nested_start = time.monotonic()
                if status.get("UniVPN", {}).get("online"):
                    print("UniVPN online", flush=True)
                    inner = None
                else:
                    state = subprocess.check_output(["docker", "inspect", "-f",
                        "{{.State.Status}} {{.State.ExitCode}}", "mvsplit-univpn-1"], text=True).strip()
                    if state == "exited 42":
                        raise RuntimeError("UniVPN certificate changed. Login blocked.")
                    if state.startswith("exited"):
                        raise RuntimeError("UniVPN startup failed. Check the parent and container logs.")
                    if "UniVPN" not in opened and time.monotonic() - nested_start > 35:
                        self.login("/local/univpn")
                        opened.add("UniVPN")
            if not pending and not inner:
                if "clash_port" in cfg["local"]:
                    verify_clash(plan)
                return
            time.sleep(5)
        raise RuntimeError("Timed out waiting for VPNs. Check the dashboard and internal probes.")

    def stop(self):
        (STATE / "local/nested-stopped").touch()
        compose("stop", "univpn", check=True)
        for item in self.api("channels"):
            if item["status"] != "stopped":
                result = self.api(f"channels/{item['id']}/stop", {})
                if result.get("stop_pending"):
                    raise RuntimeError("Stop pending. Check the dashboard before retrying.")
        compose("stop", "app", "mihomo", check=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "check", "test", "build", "up", "status", "panel", "clash", "verify", "stop"])
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--channel", action="append", help="Channel to start or verify. Repeat to select several.")
    args = parser.parse_args()
    if args.channel and args.action not in ("up", "verify"):
        parser.error("--channel only applies to up and verify")
    if args.action == "init":
        args.config.parent.mkdir(parents=True, exist_ok=True)
        with args.config.open("x") as f:
            f.write((ROOT / "settings.example.toml").read_text())
        print(args.config)
        return
    if args.action == "test":
        return sources.test()
    cfg = tomllib.loads(args.config.read_text())
    validate(cfg, live=args.action == "up")
    gateway = Gateway(cfg["local"]["ui_port"])
    if args.action == "check":
        print(f"Valid configuration: {len(cfg['channels'])} aTrust, nested={'nested' in cfg}")
    elif args.action == "panel":
        print(json.dumps(panel_info(cfg)))
    elif args.action == "clash":
        print(clash(cfg), end="")
    elif args.action == "build":
        sources.build(cfg, STATE)
    elif args.action == "up":
        gateway.up(cfg, args.channel)
    elif args.action == "verify":
        if "clash_port" not in cfg["local"]:
            raise ValueError("Set local.clash_port to the Clash mixed port first")
        verify_clash(select_channels(cfg, args.channel))
    elif args.action == "status":
        print(json.dumps(gateway.api("auto-routes"), indent=2, ensure_ascii=False))
    elif args.action == "stop":
        gateway.stop()


if __name__ == "__main__":
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
