"""Observe one UniVPN process generation without exporting vendor logs."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import ipaddress
import logging
import time
from urllib.parse import urlsplit

import docker
from requests import RequestException

log = logging.getLogger("uvicorn.error.nested_health")
# Parse timestamps in the client's own time zone. Only return the event time.
AUTH_EVENT = r"""
from datetime import datetime
from pathlib import Path
import sys
start = float(sys.argv[1])
for path in sorted(Path("/usr/local/UniVPN/log").glob("UniVPN_UniVPNCS_*.log"),
                   key=lambda p: p.stat().st_mtime):
    if path.stat().st_mtime < start:
        continue
    with path.open("rb") as f:
        for line in f:
            if b"[Auth receive success]" not in line:
                continue
            stamp = line.split(b"]", 1)[0].split()[-2:]
            try:
                at = datetime.fromisoformat(b" ".join(stamp).decode()).timestamp()
            except ValueError:
                continue
            if at >= start:
                print(at)
                sys.exit()
"""


def command(client, args):
    try:
        return client.exec_run(args)
    except (docker.errors.DockerException, RequestException, OSError):
        return None


def probe(client, interface, url, networks):
    import manager
    target = urlsplit(url)
    kind = target.scheme
    address = ipaddress.ip_address(target.hostname)
    if not any(address in net for net in networks):
        return dict(kind=kind, ok=None, reason="outside_tunnel")
    start = time.monotonic()
    if kind == "icmp":
        result = command(client, ["ping", "-n", "-c", "1", "-W", "3", "-I", interface, target.hostname])
        if result is None or result.exit_code not in (0, 1):
            return dict(kind=kind, ok=None, reason="unavailable")
        ok = result.exit_code == 0
    else:
        ok, _ = manager._probe_once(dict(id="univpn", probe_url=url))
    return dict(kind=kind, ok=ok, ms=round((time.monotonic() - start) * 1000))


class Health:
    def __init__(self):
        self.started = None
        self.stages = {}
        self.failed_since = None

    def stage(self, name, at):
        if name not in self.stages:
            elapsed = round(at - self.started, 2)
            self.stages[name] = elapsed
            log.info("UniVPN stage=%s elapsed_s=%s", name, elapsed)

    def sample(self, client, nested, networks):
        started = datetime.fromisoformat(client.attrs["State"]["StartedAt"]).timestamp()
        if started != self.started:
            self.started = started
            self.stages = {}
            self.failed_since = None
        if "auth" not in self.stages and "service_observed" not in self.stages:
            event = command(client, ["python3", "-c", AUTH_EVENT, str(started)])
            if event and event.exit_code == 0 and event.output.strip():
                self.stage("auth", float(event.output))
        results = []
        if networks:
            self.stage("tunnel_observed", time.time())

            def check(url):
                return probe(client, nested["interface"], url, networks)

            results.append(check(nested["probe"]))
            extras = nested.get("health_probes", [])
            if results[0]["ok"]:
                self.stage("service_observed", time.time())
            elif extras:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    results.extend(pool.map(check, extras))
            log.info("UniVPN checks %s", " ".join(
                f"{i}:{r['kind']}={r['ok']}/{r.get('ms', '-')}ms" for i, r in enumerate(results)))
        if len(results) > 1 and all(r["ok"] is False for r in results):
            if self.failed_since is None:
                self.failed_since = time.monotonic()
        else:
            self.failed_since = None
        return dict(authenticated="auth" in self.stages, stages_s=self.stages.copy(), checks=results,
                    started_at=started, failed_since=self.failed_since)
