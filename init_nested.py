"""Seed a dedicated UniVPN volume. The client owns credentials and TLS decisions."""
import configparser
import hashlib
import http.client
import json
import os
from pathlib import Path
import pwd
import ssl
import subprocess

HOME = Path("/home/vpnuser/UniVPN")
APP = Path("/usr/local/UniVPN")

# UniVPN reaches its gateway only through the parent's on-link HTTP proxy.
# Suppress default routes while retaining connected Docker and tunnel routes.
NETWORK_POLICY = """
set -eu
ip -4 rule show pref 90 | grep -q 'prohibit' || ip -4 rule add pref 90 to "$1" prohibit
ip -4 rule show pref 100 | grep -q 'suppress_prefixlength 0' ||
    ip -4 rule add pref 100 lookup main suppress_prefixlength 0
for family in -4 -6; do
    ip "$family" rule show pref 101 | grep -q 'prohibit' || ip "$family" rule add pref 101 prohibit
done
"""


def verify_gateway(parent, settings):
    """Check the leaf through the exact parent proxy before starting the GUI."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(parent, 8888, timeout=8, context=context)
    conn.set_tunnel(settings["gateway"], settings["port"])
    try:
        conn.connect()
        leaf = conn.sock.getpeercert(binary_form=True)
        pin = settings.get("startup_pin_instead_of_client_check")
        return not pin or hashlib.sha256(leaf).hexdigest() == pin
    finally:
        conn.close()


def configure(home, template, parent, settings):
    if not parent:
        raise ValueError("Start the parent channel first")
    (home / "config").mkdir(parents=True, exist_ok=True)
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str
    path = home / "sysconfig.ini"
    with (path if path.exists() else template).open(encoding="utf-8-sig") as source:
        ini.read_file(source)
    pinned = "startup_pin_instead_of_client_check" in settings
    if pinned and not verify_gateway(parent, settings):
        print("Gateway certificate mismatch. Login blocked.", flush=True)
        raise SystemExit(42)
    if pinned:
        print("Gateway certificate verified through parent proxy.", flush=True)
    ini["ADVANCED"].update(ClientLastAccessSession="nested.ini", ClientServerCheck="0" if pinned else "1")
    ini["PROXY"].update(ProxyType="3", ProxyAddr=parent, ProxyPort="8888")
    if "Session0" not in ini:
        ini["Session0"] = dict(ConnectType="1", ProfileName="nested.ini", AuthType="0",
                               RemPwd="0", AutoLogin="0", ProfileUser="", ProfileInfo="")
    address = f"{settings['gateway']}:{settings['port']}"
    if ini["Session0"].get("LastLoginAddr", address) not in ("", address):
        print("The saved account belongs to another gateway. Use a clean volume.", flush=True)
        raise SystemExit(43)
    ini["Session0"].update(LastLoginAddr=address, ProfileName="nested.ini")
    profile = home / "config/nested.ini"
    config = configparser.ConfigParser(interpolation=None)
    config.optionxform = str
    config.read(profile, encoding="utf-8-sig")
    if "GLOBAL" not in config:
        config["GLOBAL"] = dict(iConnectionType="1", TunnelMode="2", iroutecoverEnable="1",
                                DefaultGateway="-1", icertificateEnable="0", igmalgorithmEnable="0")
    config["GLOBAL"].update(GatewayAddress=settings["gateway"], GatewayPort=str(settings["port"]))
    for file, data in [(profile, config), (path, ini)]:
        with file.open("w", encoding="utf-8") as out:
            data.write(out)
        file.chmod(0o600)


if __name__ == "__main__":
    cfg = json.loads(Path("/local/settings.json").read_text())
    subprocess.run(["sh", "-c", NETWORK_POLICY, "policy", cfg["nested"]["gateway"]], check=True)
    os.umask(0o077)
    configure(HOME, APP / "sysconfig.ini", os.environ["PARENT_HOST"], cfg["nested"])
    account = pwd.getpwnam("vpnuser")
    for path in (HOME, HOME / "config", HOME / "sysconfig.ini", HOME / "config/nested.ini"):
        os.chown(path, account.pw_uid, account.pw_gid)
    os.umask(0o022)
    os.execl("/usr/bin/supervisord", "supervisord", "-c", "/etc/supervisor/supervisord.conf")
