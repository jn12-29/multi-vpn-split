"""Opt-in Linux integration tests. Uses only private, disposable Docker networks."""
from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import Mock, patch
import uuid

import docker

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root / "overlay")]
from init_nested import NETWORK_POLICY
from limits import options
from protection import Monitor, run
from recovery import Recovery, set_stopped


def lifecycle(start):
    """Exercise Docker operations without a vendor process, real profile or external gateway."""
    image = "mvsplit/gateway:local"
    parent = start(image, "sleep", "300")
    child = start(image, "sleep", "300", environment={"PARENT_HOST": "vpn-campus"})
    peer = start(image, "sleep", "300")
    def boot(client):
        client.reload()
        return client.attrs["State"]["StartedAt"]

    original = [boot(c) for c in (parent, child, peer)]
    dc = Mock()
    dc.containers.get.side_effect = {"mvsplit-univpn-1": child}.__getitem__
    snapshot = {"campus": dict(name="Campus", online=True),
                "univpn": dict(name="UniVPN", online=True, tunnel=True)}
    with tempfile.TemporaryDirectory() as folder, patch("init_nested.verify_gateway") as check:
        local = Path(folder)
        recovery = Recovery(dict(parent="Campus"), {}, local)
        recovery.cooldown_until = time.monotonic() + 600
        check.return_value = False
        recovery.tick(dc, snapshot, manual=True)
        assert recovery.status["state"] == "certificate_changed" and boot(child) == original[1]
        check.return_value = True
        recovery = Recovery(dict(parent="Campus"), {}, local)
        recovery.cooldown_until = time.monotonic() + 600
        recovery.tick(dc, snapshot, manual=True)
        assert recovery.status["state"] == "starting" and boot(child) != original[1]
        set_stopped(local, {"UniVPN"})
        child.stop(timeout=1)
        child.reload()
        snapshot["univpn"].update(online=False, tunnel=False)
        recovery.tick(dc, snapshot)
        child.reload()
        assert recovery.status["state"] == "stopped" and child.status == "exited"
        set_stopped(local, set())
        recovery.tick(dc, snapshot)
        child.reload()
        assert child.status == "running"
        assert boot(parent) == original[0] and boot(peer) == original[2]
        print("PASS: isolated manual restart, certificate refusal, persistent stop and start")


def main():
    dc = docker.from_env()
    with ExitStack() as stack:
        network = dc.networks.create("mvsplit-test-" + uuid.uuid4().hex[:10], internal=True)
        stack.callback(network.remove)

        def start(image, entry, *args, environment=None):
            client = dc.containers.run(image, list(args), entrypoint=entry, detach=True,
                                       environment=environment,
                                       network=network.name, cap_add=["NET_ADMIN"])
            stack.callback(client.remove, force=True)
            client.reload()
            return client

        lifecycle(start)
        server = start("mvsplit/gateway:local", "python", "-m", "http.server", "8000", "--directory", "/tmp")
        host = server.attrs["NetworkSettings"]["Networks"][network.name]["IPAddress"]
        client = start("mvsplit/atrust-chromium:2.5.16.20", "sleep", "300")
        monitor = Monitor(options({"cooldown_seconds": 2}), None)
        monitor.inspect(client, "a", False, False)
        client.reload()
        assert client.attrs["HostConfig"]["PidsLimit"] == monitor.options["pids_limit"]
        run(client, "bash", "-ec", """
            echo nft >/etc/iptables-type
            iptables-nft -N ATRUST_BLOCK_DNS
            iptables-nft -A ATRUST_BLOCK_DNS -p tcp --dport 53 -j REJECT
            for i in {1..8}; do iptables-nft -A OUTPUT -j ATRUST_BLOCK_DNS; done
        """)
        monitor.inspect(client, "a", False, True)
        run(client, "bash", "-ec", """
            test "$(iptables-nft -S OUTPUT | grep -cx -- '-A OUTPUT -j ATRUST_BLOCK_DNS')" = 1
            iptables-nft -C ATRUST_BLOCK_DNS -p tcp --dport 53 -j REJECT
        """)
        print("PASS: duplicate DNS jumps compacted without removing DNS filtering")

        def request(user):
            return client.exec_run(["curl", "--noproxy", "*", "-fsS", "-m", "2", "-o", "/dev/null",
                                    f"http://{host}:8000/"], user=user).exit_code == 0

        def rename(old, new):
            run(client, "sh", "-ec", 'ip link set "$1" down; ip link set "$1" name "$2"; ip link set "$2" up',
                "rename", old, new)

        rename("eth0", "utun7")
        for user in ("daemon", "socks"):
            assert request(user), user
        rename("utun7", "eth0")
        assert request("root")
        for user in ("daemon", "socks"):
            assert not request(user), user
        rename("eth0", "utun7")
        for user in ("daemon", "socks"):
            assert request(user), user
        print("PASS: both proxy users fail closed off tunnel and recover on link return")

        run(client, "sh", "-ec", """
            sed -e 's/^internal:.*/internal: 0.0.0.0 port = 1080/' -e 's/^external:.*/external: utun7/' \
                /etc/danted.conf.sample >/run/danted.conf
            /usr/sbin/danted -D -f /run/danted.conf
        """)
        time.sleep(1)
        monitor.options["dante_growth"] = 1
        assert monitor.inspect(client, "a", False, False)
        assert not monitor.available("a")
        time.sleep(1)
        assert not client.exec_run(["ss", "-Hltn", "sport = :1080"]).output
        time.sleep(1.5)
        assert monitor.inspect(client, "a", False, False)
        assert monitor.available("a")
        time.sleep(1)
        assert client.exec_run(["ss", "-Hltn", "sport = :1080"]).output
        print("PASS: real Dante growth triggers isolation, then listener recovery")

        # Poison only the disposable proxy's host lookup. The gateway sends a numeric SOCKS target.
        proxy_ip = client.attrs["NetworkSettings"]["Networks"][network.name]["IPAddress"]
        run(client, "sh", "-ec", "echo '198.18.1.15 portal.campus.example' >> /etc/hosts")
        run(server, "sh", "-ec", 'echo "$1 vpn-campus" >> /etc/hosts', "fixture", proxy_ip)
        run(server, "python", "-c", """
import sys
from unittest.mock import patch
import tunnel_dns

address = sys.argv[1]
with patch.object(tunnel_dns, "lookup", return_value=(address, 60)):
    with tunnel_dns.dial("campus", "portal.campus.example", 8000, {}) as sock:
        sock.sendall(b"GET / HTTP/1.0\\r\\nHost: portal.campus.example\\r\\n\\r\\n")
        assert sock.recv(100).startswith(b"HTTP/1.0 200")
""", host)
        print("PASS: numeric SOCKS target survives poisoned Dante hostname resolution")

        run(client, "sh", "-c", NETWORK_POLICY, "policy", "192.0.2.15")
        run(client, "ip", "route", "add", "default", "dev", "utun7")
        assert client.exec_run(["ip", "route", "get", "192.0.2.15"]).exit_code
        assert client.exec_run(["ip", "route", "get", "192.0.2.17"]).exit_code
        assert request("root")
        print("PASS: nested client has no default escape and retains local proxy connectivity")


if __name__ == "__main__":
    main()
