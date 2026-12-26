"""HTTP CONNECT for fixed and discovered organization domains."""
import asyncio
import logging
import re
from urllib.parse import urlsplit

import h11

import auto_routes
import store
import tunnel_dns
from ruleutil import normalize_stored_rule

log = logging.getLogger("uvicorn.error.domain_policy")


def select(host):
    """Apply the same longest-suffix and fixed-rule precedence as inner Mihomo."""
    channels = {c["name"]: c for c in auto_routes.SETTINGS["channels"]}
    if any(host == urlsplit(c["server"]).hostname for c in channels.values()):
        raise ValueError("VPN bootstrap destination")
    candidates = []
    for rule in store.effective_rules():
        if rule["kind"] != "domain" or not rule["enabled"]:
            continue
        normalized = normalize_stored_rule("domain", rule["pattern"])
        if normalized:
            candidates.append((normalized[1], rule["channel_id"], False))
    for cid, info in auto_routes.current.items():
        if info["name"] in channels:
            candidates.append((channels[info["name"]]["suffix"], cid, True))
    for suffix, cid, automatic in sorted(candidates, key=lambda row: -len(row[0])):
        if host != suffix and not host.endswith("." + suffix):
            continue
        info = auto_routes.current.get(cid)
        if not info or not info.get("online") or info["name"] not in channels:
            break
        return cid, channels[info["name"]], automatic
    raise ValueError("No online VPN for domain")


def connect(host, port):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,252}", host) or not 0 < port <= 65535:
        raise ValueError("Invalid target")
    cid, channel, automatic = select(host)
    sock = tunnel_dns.dial(cid, host, port, channel, allow_outer=automatic)
    sock.setblocking(False)
    return sock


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
