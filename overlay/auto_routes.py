"""Generate the two Mihomo layers from the same live tunnel routes."""
import asyncio
import ipaddress as ip
import json
import logging
import os
from pathlib import Path
import threading
import time

import docker
import yaml

import store
from recovery import Recovery
from ruleutil import normalize_stored_rule

ENABLED = os.getenv("AUTO_ROUTES") == "1"
SETTINGS = json.loads(Path("/local/settings.json").read_text()) if ENABLED else {}
SUFFIXES = {ch["name"]: ch["suffix"] for ch in SETTINGS.get("channels", [])}
NESTED = SETTINGS.get("nested")
recovery = Recovery(NESTED, SETTINGS.get("recovery", {})) if NESTED else None
INNER = "univpn"
CLASSIFIER = "domain-policy"
RESERVED = tuple(map(ip.ip_network, [
    "0.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "198.18.0.0/15", "224.0.0.0/3", "192.168.65.0/24",
]))
STATE = Path(store.DATA_DIR) / "tunnel-routes.json"
current = {}
published = {}
progress = {}
desktop_ready = False
sync_lock = threading.Lock()
fast_until = 0
updated = 0
log = logging.getLogger(__name__)


def filtered(routes, protected):
    """Exclude overlapping subnets without discarding adjacent VPN resources."""
    result = set()
    for route in routes:
        if route == "default":
            continue
        net = ip.ip_network(route, strict=False)
        if net.version != 4 or not net.prefixlen:
            continue
        parts = [net]
        for skip in protected:
            if net.overlaps(skip):
                parts = [p for part in parts for p in (
                    [part] if not part.overlaps(skip) else
                    [] if part.subnet_of(skip) else part.address_exclude(skip))]
        result.update(parts)
    return sorted(result, key=lambda n: (-n.prefixlen, int(n.network_address)))


def protected_networks(dc):
    result = set(RESERVED)
    result.update(map(ip.ip_network, SETTINGS["local"]["exclude"]))
    for network in dc.networks.list():
        for entry in network.attrs["IPAM"].get("Config") or []:
            subnet = entry.get("Subnet")
            if subnet and ":" not in subnet:
                result.add(ip.ip_network(subnet))
    for item in json.loads(Path("/local/connected.json").read_text()):
        for addr in item["addr_info"]:
            if addr["family"] == "inet":
                result.add(ip.ip_network(f"{addr['local']}/{addr['prefixlen']}", strict=False))
    return result


def read_routes(dc, name, interface):
    try:
        container = dc.containers.get(name)
    except docker.errors.NotFound:
        return []
    if not container.attrs["State"]["Running"]:
        return []
    command = ["ip", "-4", "route", "show", "dev", interface]
    if interface == "utun7":
        # aTrust installs a placeholder address before authentication.
        command = ["sh", "-c", r"""
            ip -4 -o addr show dev utun7 | grep -v 'inet 10\.0\.0\.1/' | grep -q 'inet ' &&
            ip -4 route show dev utun7
        """]
    result = container.exec_run(command)
    if result.exit_code:
        return []
    return [line.split()[0] for line in result.output.decode().splitlines()
            if line and line[0].isdigit()]


def accelerate():
    global fast_until
    fast_until = time.monotonic() + 180


def discover(dc, channels, previous, *, force=False):
    import channel_state
    global desktop_ready
    reserved = protected_networks(dc)
    snapshot = {}
    channels = [ch for ch in channels if ch["name"] in SUFFIXES and ch["routing_enabled"]]
    for cid in progress.keys() - {ch["id"] for ch in channels}:
        del progress[cid]
    for ch in channels:
        cid = ch["id"]
        old = previous.get(cid, {})
        routes = read_routes(dc, "vpn-" + cid, "utun7")
        recovering = bool(routes) and not old.get("online")
        if recovering:
            progress[cid] = (ch["name"], "checking_proxy")
        status = channel_state.sample(cid, fresh=force or recovering)
        live = bool(status and status["connected"] and routes)
        if not status or status.get("status") in ("stopped", "down", "error"):
            phase = "unavailable"
        elif live:
            phase = "syncing_routes" if routes != old.get("routes") or recovering else "online"
        elif routes:
            phase = "recovering_proxy"
        else:
            phase = "waiting_login"
        progress[cid] = (ch["name"], phase)
        snapshot[cid] = dict(name=ch["name"], online=live,
                             routes=routes if live else old.get("routes", []))
    if NESTED:
        import manager
        parent = any(c["name"] == NESTED["parent"] and c["online"] for c in snapshot.values())
        try:
            desktop_ready = parent and bool(dc.containers.get("mvsplit-univpn-1").ports.get("6901/tcp"))
        except docker.errors.NotFound:
            desktop_ready = False
        routes = read_routes(dc, "mvsplit-univpn-1", NESTED["interface"]) if parent else []
        online = bool(routes) and manager._probe_once(dict(id=INNER, probe_url=NESTED["probe"]))[0]
        snapshot[INNER] = dict(name="UniVPN", online=online, tunnel=bool(routes),
                               routes=routes or previous.get(INNER, {}).get("routes", []))
    # Keep offline destinations on the original VPN, never on a public proxy.
    for info in snapshot.values():
        info["networks"] = list(map(str, filtered(info["routes"], reserved)))
    return snapshot


def additions(snapshot):
    owners = {}
    domains = []
    for cid, info in snapshot.items():
        if info["name"] in SUFFIXES:
            domains.append((SUFFIXES[info["name"]], CLASSIFIER))
        for net in info["networks"]:
            owners.setdefault(net, []).append(cid)
    result = [dict(kind="domain", pattern=domain, channel_id=target, enabled=True)
              for domain, target in domains]
    for net, candidates in owners.items():
        # Explicit UniVPN policy wins a tie. Ambiguous peer routes stay blocked.
        target = INNER if INNER in candidates else candidates[0] if len(candidates) == 1 else None
        if target and not snapshot[target]["online"]:
            target = None
        result.append(dict(kind="ip", pattern=net, channel_id=target, enabled=True))
    return result


def payload():
    rules = store.effective_rules() + additions(published)
    lines = {}
    for r in rules:
        rule = normalize_stored_rule(r["kind"], r["pattern"])
        if r["enabled"] and rule:
            kind, value = rule
            prefix = "IP-CIDR" if kind == "ip" else "DOMAIN-SUFFIX"
            lines[f"{prefix},{value}"] = None
    return yaml.safe_dump({"payload": list(lines)}, sort_keys=False)


def sync(force=False):
    with sync_lock:
        _sync(force)


def _sync(force):
    import manager
    global current, published, updated
    previous = current
    if not previous and STATE.exists():
        previous = json.loads(STATE.read_text())
    state = discover(manager.dc, store.list_channels(), previous, force=force)
    if state != current:
        import domain_policy
        domain_policy.resolve.cache_clear()
        old = current
        current = state
        try:
            if manager.rebuild() != 204:
                raise RuntimeError("Mihomo did not confirm automatic routes")
        except Exception:
            current = old
            raise
        STATE.write_text(json.dumps(state))
    if any(not item["online"] and published.get(cid, {}).get("online", True)
           for cid, item in state.items()):
        accelerate()
    published = state
    for cid, item in state.items():
        if item["online"] and cid != INNER:
            progress[cid] = (item["name"], "online")
    updated = int(time.time())


def status():
    result = {"updated": updated, "channels": {
        v["name"]: {"id": cid, "online": v["online"], "networks": len(v["networks"])}
        for cid, v in published.items()}}
    for cid, (name, phase) in progress.copy().items():
        row = result["channels"].setdefault(name, dict(id=cid, online=False, networks=0))
        row["phase"] = phase
        if phase != "online":
            row["online"] = False
    if "UniVPN" in result["channels"]:
        result["channels"]["UniVPN"]["desktop"] = desktop_ready
    if recovery:
        result["recovery"] = recovery.status
    return result


async def watch():
    import manager
    check_at = 0
    while True:
        delay = 20
        try:
            await asyncio.to_thread(sync)
            if recovery:
                if time.monotonic() >= check_at:
                    await asyncio.to_thread(recovery.tick, manager.dc, published)
                    now = time.monotonic()
                    check_at = now + recovery.options["check_interval"]
                    if recovery.next_try > now:
                        check_at = min(check_at, recovery.next_try)
                delay = min(delay, max(0, check_at - time.monotonic()))
        except Exception:
            log.exception("Route refresh or nested recovery failed")
        deadline = time.monotonic() + delay
        while delay > 0:
            await asyncio.sleep(min(delay, 4))
            if time.monotonic() < fast_until and any(not c["online"] for c in published.values()):
                break
            delay = deadline - time.monotonic()
