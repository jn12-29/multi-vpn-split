"""Generate the two Mihomo layers from the same live tunnel routes."""
import asyncio
import ipaddress as ip
import json
import logging
import os
from pathlib import Path
import time

import docker
import yaml

import store
from ruleutil import normalize_stored_rule

ENABLED = os.getenv("AUTO_ROUTES") == "1"
SETTINGS = json.loads(Path("/local/settings.json").read_text()) if ENABLED else {}
SUFFIXES = {ch["name"]: ch["suffix"] for ch in SETTINGS.get("channels", [])}
NESTED = SETTINGS.get("nested")
INNER = "univpn"
CLASSIFIER = "domain-policy"
RESERVED = tuple(map(ip.ip_network, [
    "0.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "198.18.0.0/15", "224.0.0.0/3", "192.168.65.0/24",
]))
STATE = Path(store.DATA_DIR) / "tunnel-routes.json"
current = {}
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
    result = container.exec_run(["ip", "-4", "route", "show", "dev", interface])
    if result.exit_code:
        return []
    return [line.split()[0] for line in result.output.decode().splitlines()
            if line and line[0].isdigit()]


def discover(dc, channels, previous):
    import channel_state
    reserved = protected_networks(dc)
    snapshot = {}
    for ch in channels:
        if ch["name"] not in SUFFIXES or not ch["routing_enabled"]:
            continue
        cid = ch["id"]
        status = channel_state.sample(cid, fresh=False)
        live = status and status["connected"]
        routes = read_routes(dc, "vpn-" + cid, "utun7") if live else []
        snapshot[cid] = dict(name=ch["name"], online=bool(routes),
                             routes=routes or previous.get(cid, {}).get("routes", []))
    if NESTED:
        import manager
        parent = any(c["name"] == NESTED["parent"] and c["online"] for c in snapshot.values())
        routes = read_routes(dc, "mvsplit-univpn-1", NESTED["interface"]) if parent else []
        online = bool(routes) and manager._probe_once(dict(id=INNER, probe_url=NESTED["probe"]))[0]
        snapshot[INNER] = dict(name="UniVPN", online=online,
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
    rules = store.effective_rules() + additions(current)
    lines = {}
    for r in rules:
        rule = normalize_stored_rule(r["kind"], r["pattern"])
        if r["enabled"] and rule:
            kind, value = rule
            prefix = "IP-CIDR" if kind == "ip" else "DOMAIN-SUFFIX"
            lines[f"{prefix},{value}"] = None
    return yaml.safe_dump({"payload": list(lines)}, sort_keys=False)


def sync():
    import manager
    global current, updated
    previous = current
    if not previous and STATE.exists():
        previous = json.loads(STATE.read_text())
    state = discover(manager.dc, store.list_channels(), previous)
    if state != current:
        import domain_policy
        domain_policy.resolve.cache_clear()
        old = current
        current = state
        if manager.rebuild() != 204:
            current = old
            raise RuntimeError("Mihomo did not confirm automatic routes")
        STATE.write_text(json.dumps(state))
    updated = int(time.time())


def resume_nested(dc, snapshot):
    """On gateway boot, resume the previous desktop once its parent is usable."""
    if Path("/local/nested-stopped").exists():
        return True
    if not any(ch["name"] == NESTED["parent"] and ch["online"] for ch in snapshot.values()):
        return False
    try:
        client = dc.containers.get("mvsplit-univpn-1")
    except docker.errors.NotFound:
        return True  # First provisioning belongs to the CLI.
    state = client.attrs["State"]
    if state["Status"] == "exited" and state["ExitCode"] != 42:
        client.start()
    return True


async def watch():
    resume = bool(NESTED)
    while True:
        try:
            await asyncio.to_thread(sync)
            if resume:
                import manager
                resume = not await asyncio.to_thread(resume_nested, manager.dc, current)
        except Exception:
            log.exception("Tunnel route refresh failed")
        await asyncio.sleep(20)
