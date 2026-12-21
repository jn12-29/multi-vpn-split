"""HTTP CONNECT for uncatalogued organization names, used only by inner Mihomo."""
import asyncio
from functools import lru_cache
import time
import ipaddress
import json
import logging
import re

import h11
import socks

from urllib.parse import urlsplit

import auto_routes

log = logging.getLogger(__name__)
LOOKUP = r"""
set -eu
host=$1
log=/root/.aTrust/logs/xtunnel/dnsproxyAccess.log
start=$(stat -c %s "$log")
busybox nslookup -type=A "$host" 198.18.255.1 >/dev/null 2>&1 || true
for n in {1..12}; do
    record=$(tail -c "+$((start + 1))" "$log" |
        grep -F "\"domain\":\"$host\"" | grep -F '"qt":"A"' |
        grep -F '"type":"dns response"' | tail -1)
    if test -n "$record"; then printf '%s\n' "$record"; exit; fi
    sleep .1
done
exit 1
"""

def destination(host, address, classification, cid):
    if "tunnel" in classification.lower() and address:
        return ("vpn-" + cid, 1080, str(ipaddress.IPv4Address(address)))
    if classification == "outer":
        return ("host.docker.internal", auto_routes.SETTINGS["local"]["return_port"], host)
    raise ValueError("No confirmed aTrust decision")


@lru_cache(maxsize=512)
def resolve(host, cid, window):
    """Reuse a tunnel decision for one refresh interval."""
    import manager
    container = manager.dc.containers.get("vpn-" + cid)
    result = container.exec_run(["timeout", "7", "bash", "-c", LOOKUP, "lookup", host])
    if result.exit_code:
        raise ValueError("No DNS response from tunnel")
    decision = json.loads(result.output)
    answers = decision.get("res", {}).get("answers") or []
    address = next((x.split()[-1] for x in answers if " IN A " in x), None)
    if decision["domain"] != host:
        raise ValueError("Unexpected DNS response")
    return destination(host, address, decision["dt"], cid)


def connect(host, port):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,252}", host) or not 0 < port <= 65535:
        raise ValueError("Invalid target")
    for cid, info in auto_routes.current.items():
        suffix = auto_routes.SUFFIXES.get(info["name"])
        if not suffix or not info["online"] or not (host == suffix or host.endswith("." + suffix)):
            continue
        if host in {urlsplit(c["server"]).hostname for c in auto_routes.SETTINGS["channels"]}:
            break
        proxy, proxy_port, target = resolve(host, cid, int(time.monotonic() // 20))
        sock = socks.create_connection((target, port), timeout=8, proxy_type=socks.SOCKS5,
                                       proxy_addr=proxy, proxy_port=proxy_port, proxy_rdns=True)
        sock.setblocking(False)
        return sock
    raise ValueError("Unknown VPN domain")


async def relay(reader, writer):
    while data := await reader.read(65536):
        if writer.is_closing():
            return
        writer.write(data)
        await writer.drain()
    if not writer.is_closing():
        writer.write_eof()


async def handle(reader, writer):
    upstream = None
    try:
        protocol = h11.Connection(h11.SERVER)
        async with asyncio.timeout(8):
            while (request := protocol.next_event()) is h11.NEED_DATA:
                protocol.receive_data(await reader.read(4096))
        if not isinstance(request, h11.Request) or request.method != b"CONNECT":
            raise ValueError("CONNECT required")
        host, port = request.target.decode("ascii").rsplit(":", 1)
        sock = await asyncio.to_thread(connect, host.lower().rstrip("."), int(port))
        remote, upstream = await asyncio.open_connection(sock=sock)
        writer.write(protocol.send(h11.Response(status_code=200, headers=[])))
        await writer.drain()
        upstream.write(protocol.trailing_data[0])
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(relay(reader, upstream))
            tasks.create_task(relay(remote, writer))
    except ExceptionGroup as failures:
        _, unexpected = failures.split(OSError)
        if unexpected:
            raise unexpected
    except Exception as exc:
        if not upstream:
            log.warning("Domain policy refused connection: %s", type(exc).__name__)
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
    finally:
        if upstream:
            upstream.close()
        writer.close()
