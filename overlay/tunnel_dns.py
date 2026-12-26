"""Resolve aTrust destinations inside their tunnel, never via Docker's resolver."""
from functools import lru_cache
import ipaddress
import json
import logging
import threading
import time

import socks

log = logging.getLogger("uvicorn.error.tunnel_dns")
LOOKUP = r"""
set -eu
host=$1
server=$2
log=/root/.aTrust/logs/xtunnel/dnsproxyAccess.log
ip -4 route get "$server" | grep -q ' dev utun7 ' || exit 1
start=$(stat -c %s "$log")
busybox nslookup -type=A "$host" "$server" >/dev/null 2>&1 || true
for n in {1..12}; do
    record=$(tail -c "+$((start + 1))" "$log" |
        grep -F "\"domain\":\"$host\"" | grep -F '"qt":"A"' |
        grep -F '"type":"dns response"' | grep -F -- "-$server:53\"" | tail -1)
    if test -n "$record"; then printf '%s\n' "$record"; exit; fi
    sleep .1
done
exit 1
"""


def decision(record, host, server, ranges):
    """A vendor fake address is valid only with the issuing tunnel's explicit decision."""
    if (record.get("domain") != host or record.get("qt") != "A" or record.get("type") != "dns response"
            or not record.get("conn", "").endswith(f"-{server}:53")):
        raise ValueError("Unexpected tunnel DNS response")
    parts = record.get("dt", "").split("|")
    if parts[-1] == "outer" and not any(p.startswith("tunnel") for p in parts):
        return None, 0
    if not parts[0].startswith("tunnel") or "outer" in parts:
        raise ValueError("Unconfirmed DNS classification")
    vendor_fake = "tunnelFakeRc" in parts and parts[-1] == "fakeIP"
    for answer in (record.get("res") or {}).get("answers") or []:
        fields = answer.split()
        if len(fields) != 5 or fields[2:4] != ["IN", "A"]:
            continue
        address = ipaddress.IPv4Address(fields[4])
        if not vendor_fake and any(address in net for net in ranges):
            log.warning("Rejected an unconfirmed synthetic DNS address")
            continue
        return str(address), int(fields[1])
    raise ValueError("No usable tunnel IPv4 address")


def lookup(cid, host, channel):
    import manager
    server = channel.get("dns_server", "198.18.255.1")
    client = manager.dc.containers.get("vpn-" + cid)
    result = client.exec_run(["timeout", "7", "bash", "-c", LOOKUP, "lookup", host, server])
    if result.exit_code:
        raise ValueError("No response from aTrust DNS")
    ranges = [ipaddress.IPv4Network("198.18.0.0/15")]
    ranges.extend(map(ipaddress.IPv4Network, channel.get("fake_ip_ranges", [])))
    return decision(json.loads(result.output), host, server, ranges)


class Entry:
    def __init__(self):
        self.lock = threading.Lock()
        self.expires = 0
        self.address = None

    def read(self, cid, host, channel):
        with self.lock:
            if self.expires > time.monotonic():
                return self.address, True
            address, ttl = lookup(cid, host, channel)
            self.address = address
            self.expires = time.monotonic() + min(ttl, channel.get("dns_cache_seconds", 20))
            return address, False


@lru_cache(maxsize=512)
def entry(cid, host):
    return Entry()


def dial(cid, host, port, channel, *, allow_outer=False):
    """Only numeric targets reach Dante. Retry a failed cache hit once with fresh evidence."""
    cached = False
    try:
        address = str(ipaddress.IPv4Address(host))
    except ipaddress.AddressValueError:
        item = entry(cid, host)
        address, cached = item.read(cid, host, channel)
    if address is None:
        if not allow_outer:
            raise ValueError("A fixed VPN destination cannot use the public resolver")
        import auto_routes
        return socks.create_connection((host, port), timeout=8, proxy_type=socks.SOCKS5,
                                       proxy_addr="host.docker.internal",
                                       proxy_port=auto_routes.SETTINGS["local"]["return_port"], proxy_rdns=True)
    try:
        return connect_ip(cid, address, port)
    except OSError:
        if not cached:
            raise
        with item.lock:
            if item.address == address:
                item.expires = 0
        log.info("Refreshing a cached tunnel address after connection failure")
        fresh, _ = item.read(cid, host, channel)
        if not fresh or fresh == address:
            raise
        return connect_ip(cid, fresh, port)


def connect_ip(cid, address, port):
    return socks.create_connection((address, port), timeout=6, proxy_type=socks.SOCKS5,
                                   proxy_addr="vpn-" + cid, proxy_port=1080, proxy_rdns=False)
