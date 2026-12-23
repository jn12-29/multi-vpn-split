"""Per-container limits, proxy isolation and independent Dante sampling."""
from dataclasses import dataclass
import logging
from pathlib import Path
import threading
import time

import docker

from init_nested import NETWORK_POLICY
from limits import resources

log = logging.getLogger(__name__)
EGRESS = Path(__file__).with_name("egress.sh").read_text()
GATE = """
set -eu
for tool in iptables-nft ip6tables-nft; do
    if "$tool" -w 3 -C INPUT -p tcp --syn --dport "$1" -m comment --comment mvsplit -j REJECT 2>/dev/null; then
        if [ "$2" = open ]; then
            if [ "$1" = 1080 ] && ! ss -Hltn 'sport = :1080' | grep -q .; then
                /usr/sbin/danted -D -f /run/danted.conf
            fi
            "$tool" -w 3 -D INPUT -p tcp --syn --dport "$1" -m comment --comment mvsplit -j REJECT
        fi
    elif [ "$2" = closed ]; then
        "$tool" -w 3 -I INPUT 1 -p tcp --syn --dport "$1" -m comment --comment mvsplit -j REJECT
    fi
done
"""
INNER = "univpn"


def run(client, *command):
    if client.exec_run(list(command), user="root").exit_code:
        raise RuntimeError("Could not apply VPN proxy protection")


def apply_limits(client, options):
    caps = resources(options)
    target = {key: caps[source] for key, source in (
        ("PidsLimit", "pids_limit"), ("Memory", "mem_limit"), ("MemorySwap", "memswap_limit"),
        ("CpuPeriod", "cpu_period"), ("CpuQuota", "cpu_quota"))}
    if any(client.attrs["HostConfig"].get(key) != value for key, value in target.items()):
        # docker-py update_container does not expose PidsLimit.
        api = client.client.api
        response = api.post(api._url("/containers/{0}/update", client.id), json=target, timeout=10)
        response.raise_for_status()


@dataclass
class Sample:
    generation: tuple
    count: int = 0
    sampled: float = 0
    until: float = 0
    parent_open: bool = False
    checked: float = 0

    def excessive(self, count, now, opts):
        elapsed = now - self.sampled
        growth = (self.sampled and 0 < elapsed < opts["resume_gap_seconds"]
                  and count - self.count >= opts["dante_growth"])
        self.count, self.sampled = count, now
        return count >= opts["dante_max"] or bool(growth)


class Monitor:
    def __init__(self, options, nested):
        self.options = options
        self.nested = nested
        self.samples = {}
        self.lock = threading.Lock()

    def available(self, cid):
        sample = self.samples.get(cid)
        return sample is not None and not sample.until

    def set_parent(self, client, sample, online):
        if sample.parent_open != online:
            run(client, "sh", "-c", GATE, "gate", "8888", "open" if online else "closed")
            sample.parent_open = online

    def parent_status(self, dc, cid, online):
        with self.lock:
            sample = self.samples.get(cid)
            if sample and sample.parent_open != (online and not sample.until):
                self.set_parent(dc.containers.get(sample.generation[0]), sample, online and not sample.until)

    def inspect(self, client, cid, parent, resume):
        generation = (client.id, client.attrs["State"]["StartedAt"])
        sample = self.samples.get(cid)
        new = sample is None or generation != sample.generation
        rows = client.top(ps_args="-eo pid,comm")["Processes"]
        if cid == INNER and not any(row[1] == "supervisord" for row in rows):
            # init_nested owns the network namespace until pin validation and exec.
            return self.samples.pop(cid, None) is not None
        if new:
            apply_limits(client, self.options)
            sample = Sample(generation)
        now = time.monotonic()
        if new or resume or now - sample.checked >= 60:
            if cid == INNER:
                run(client, "sh", "-c", NETWORK_POLICY, "policy", self.nested["gateway"])
            else:
                run(client, "bash", "-c", EGRESS)
                if new:
                    # An app restart during a cooldown must not strand a closed SOCKS port.
                    run(client, "sh", "-c", GATE, "gate", "1080", "open")
                if parent and (new or resume):
                    run(client, "sh", "-c", GATE, "gate", "8888", "closed")
                    sample.parent_open = False
            sample.checked = now
            self.samples[cid] = sample
        if sample.until:
            if now < sample.until:
                return False
            if cid != INNER:
                run(client, "sh", "-c", GATE, "gate", "1080", "open")
            sample.until = sample.sampled = 0
            log.info("Dante cooldown ended for %s", cid)
            return True
        count = sum(row[1] == "danted" for row in rows)
        if sample.excessive(count, now, self.options):
            sample.until = now + self.options["cooldown_seconds"]
            log.warning("Dante circuit opened for %s (%d processes)", cid, count)
            if parent:
                self.set_parent(client, sample, False)
            if cid != INNER:
                run(client, "sh", "-c", GATE, "gate", "1080", "closed")
            # UniVPN's supervisor owns its Dante process. Never kill the VPN GUI.
            run(client, "sh", "-c", "pkill -TERM -x danted || [ $? = 1 ]")
            return True
        return new or resume

    def scan(self, dc, channels, resume=False):
        targets = {ch["id"]: ("vpn-" + ch["id"], bool(self.nested and ch["name"] == self.nested["parent"]))
                   for ch in channels}
        if self.nested:
            targets[INNER] = ("mvsplit-univpn-1", False)
        changed = False
        for cid in self.samples.keys() - targets.keys():
            del self.samples[cid]
        for cid, (name, parent) in targets.items():
            with self.lock:
                try:
                    client = dc.containers.get(name)
                    if client.attrs["State"]["Running"]:
                        changed |= self.inspect(client, cid, parent, resume)
                        continue
                except docker.errors.NotFound:
                    pass
                except Exception:
                    log.exception("Protection check failed for %s", cid)
                changed |= self.samples.pop(cid, None) is not None
        return changed
