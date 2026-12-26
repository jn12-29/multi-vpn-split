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
import limits
import tunnel_dns
from nested_health import Health
from protection import Monitor
from recovery import Recovery, stopped
from ruleutil import normalize_stored_rule

ENABLED = os.getenv("AUTO_ROUTES") == "1"
SETTINGS = json.loads(Path("/local/settings.json").read_text()) if ENABLED else {}
SUFFIXES = {ch["name"]: ch["suffix"] for ch in SETTINGS.get("channels", [])}
NESTED = SETTINGS.get("nested")
OPTIONS = limits.options(SETTINGS.get("protection", {}))
monitor = Monitor(OPTIONS, NESTED) if ENABLED else None
recovery = Recovery(NESTED, SETTINGS.get("recovery", {})) if NESTED else None
INNER = "univpn"
health = Health()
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
    for channel in SETTINGS["channels"]:
        result.update(map(ip.ip_network, channel.get("fake_ip_ranges", [])))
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
        guarded = not monitor or monitor.available(cid)
        status = channel_state.sample(cid, fresh=force or recovering) if routes and guarded else None
        live = bool(status and status["connected"] and (not monitor or monitor.available(cid)))
        if NESTED and ch["name"] == NESTED["parent"] and monitor:
            monitor.parent_status(dc, cid, live)
        if ch.get("status") == "stopped":
            phase = "stopped"
        elif (status or ch).get("status") in ("stopped", "down", "error"):
            phase = "unavailable"
        elif not guarded:
            phase = "cooldown" if cid in monitor.samples else "guard_pending"
        elif live:
            phase = "syncing_routes" if routes != old.get("routes") or recovering else "online"
        elif routes:
            phase = "recovering_proxy"
        else:
            phase = "waiting_login"
        progress[cid] = (ch["name"], phase)
        running = phase != "stopped" and bool(live or (monitor and cid in monitor.samples))
        snapshot[cid] = dict(name=ch["name"], online=live, running=running,
                             routes=routes if live else old.get("routes", []))
    if NESTED:
        parent = any(c["name"] == NESTED["parent"] and c["online"] for c in snapshot.values())
        client = None
        try:
            client = dc.containers.get("mvsplit-univpn-1")
        except docker.errors.NotFound:
            pass
        running = bool(client and client.attrs["State"]["Running"])
        desktop_ready = bool(parent and running and client.ports.get("6901/tcp"))
        guarded = parent and running and (not monitor or monitor.available(INNER))
        routes = read_routes(dc, "mvsplit-univpn-1", NESTED["interface"]) if guarded else []
        networks = filtered(routes, reserved)
        if guarded:
            details = health.sample(client, NESTED, networks)
        else:
            health.failed_since = None
            details = {}
        checks = details.get("checks", [])
        snapshot[INNER] = dict(name="UniVPN", running=running, online=bool(checks and checks[0]["ok"]),
                               tunnel=bool(routes), forwarding=bool(networks), **details,
                               routes=routes or previous.get(INNER, {}).get("routes", []))
    # Keep offline destinations on the original VPN, never on a public proxy.
    for info in snapshot.values():
        info["networks"] = list(map(str, filtered(info["routes"], reserved)))
    return snapshot


def can_forward(info):
    return info["forwarding"] if "forwarding" in info else info["online"]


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
        if target and not can_forward(snapshot[target]):
            target = None
        result.append(dict(kind="ip", pattern=net, channel_id=target, enabled=True))
    return result


def merge_rules(rules, snapshot, channels):
    """Never let a stored route re-enable an offline or ambiguous destination."""
    generated = additions(snapshot)
    blocked = [r for r in generated if r["channel_id"] is None]
    active = [r for r in generated if r["channel_id"] is not None]
    managed = {ch["id"] for ch in channels if ch.get("name") in SUFFIXES}
    offline = {cid for cid in managed | snapshot.keys() if cid not in snapshot or not can_forward(snapshot[cid])}
    fixed = []
    for rule in rules:
        cid = rule["channel_id"]
        if cid in offline:
            fixed.append(dict(rule, channel_id=None))
        elif cid in managed and rule["kind"] == "domain":
            fixed.append(dict(rule, channel_id=CLASSIFIER))
        else:
            fixed.append(rule)
    return blocked + fixed + active


def payload():
    rules = merge_rules(store.effective_rules(), published, store.list_channels())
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
    if force:
        tunnel_dns.entry.cache_clear()
    state = discover(manager.dc, store.list_channels(), previous, force=force)
    # Only a routing change should reload Mihomo or touch the persisted route table.
    routing = {cid: {k: info[k] for k in ("name", "routes", "networks",
                                         "forwarding" if cid == INNER else "online")}
               for cid, info in state.items()}
    if routing != current:
        tunnel_dns.entry.cache_clear()
        old = current
        current = routing
        try:
            if manager.rebuild() != 204:
                raise RuntimeError("Mihomo did not confirm automatic routes")
        except Exception:
            current = old
            raise
        STATE.write_text(json.dumps(routing))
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
        v["name"]: {"id": cid, "online": v["online"], "running": v.get("running", False),
                    "networks": len(v["networks"])}
        for cid, v in published.items()}}
    for cid, (name, phase) in progress.copy().items():
        row = result["channels"].setdefault(name, dict(id=cid, online=False, networks=0))
        row["phase"] = phase
        if phase != "online":
            row["online"] = False
    if "UniVPN" in result["channels"]:
        row = result["channels"]["UniVPN"]
        row["desktop"] = desktop_ready
        row.update({key: published[INNER][key] for key in (
            "tunnel", "forwarding", "authenticated", "stages_s", "started_at", "checks")
                    if key in published[INNER]})
    if monitor:
        for row in result["channels"].values():
            sample = monitor.samples.get(row["id"])
            if sample and sample.until:
                row.update(online=False, phase="cooldown",
                           retry_in=max(0, int(sample.until - time.monotonic())))
    if recovery:
        result["recovery"] = recovery.status
        if "UniVPN" in result["channels"] and "UniVPN" in stopped(recovery.local):
            result["channels"]["UniVPN"].update(phase="stopped", online=False)
    return result


def recover(dc, *, manual=False):
    # Serialize the operator action with automatic recovery and route snapshots.
    with sync_lock:
        if manual:
            accelerate()
            if not recovery or not published or (monitor and INNER in monitor.samples and not monitor.available(INNER)):
                return {"state": "unavailable"}
        recovery.tick(dc, published, manual=manual)
        if manual and recovery.status["state"] == "starting":
            _sync(True)
        return recovery.status


async def supervise(wake):
    import manager
    previous = None
    while True:
        now = time.time()
        resume = previous is not None and (now - previous >= OPTIONS["resume_gap_seconds"] or now < previous)
        if resume:
            log.warning("Clock gap detected, rechecking VPN network and tunnels")
        try:
            channels = [ch for ch in store.list_channels() if ch["name"] in SUFFIXES]
            if await asyncio.to_thread(monitor.scan, manager.dc, channels, resume) or resume or previous is None:
                wake.set()
            previous = now
        except Exception:
            log.exception("VPN monitor failed")
        await asyncio.sleep(OPTIONS["sample_seconds"])


async def watch():
    wake = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(supervise(wake))
        await wake.wait()
        await reconcile(wake)


async def reconcile(wake):
    import manager
    check_at = 0
    while True:
        delay = 20
        force = wake.is_set()
        wake.clear()
        try:
            if force:
                accelerate()
                check_at = 0
            await asyncio.to_thread(sync, force)
            if recovery and (INNER not in monitor.samples or monitor.available(INNER)):
                restored = published[INNER]["online"] and recovery.status["state"] != "online"
                if time.monotonic() >= check_at or restored:
                    await asyncio.to_thread(recover, manager.dc)
                    now = time.monotonic()
                    check_at = now + recovery.options["check_interval"]
                    if recovery.next_try > now:
                        check_at = min(check_at, recovery.next_try)
                delay = min(delay, max(0, check_at - time.monotonic()))
        except Exception:
            log.exception("Route refresh or nested recovery failed")
        deadline = time.monotonic() + delay
        while delay > 0 and not wake.is_set():
            try:
                await asyncio.wait_for(wake.wait(), min(delay, 4))
            except TimeoutError:
                pass
            if time.monotonic() < fast_until and any(not c["online"] for c in published.values()):
                break
            delay = deadline - time.monotonic()
