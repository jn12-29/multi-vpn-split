"""Reconcile the nested client with its parent and the user's stop requests."""
import http.client
import json
import logging
from pathlib import Path
import time

DEFAULTS = dict(enabled=True, check_interval=20, retry_intervals=[5, 15, 30, 60, 120],
                login_timeout=90, stale_tunnel_timeout=90)
log = logging.getLogger(__name__)


def stopped(local):
    path = local / "stopped.json"
    return set(json.loads(path.read_text())) if path.exists() else set()


def set_stopped(local, names):
    tmp = local / "stopped.tmp"
    tmp.write_text(json.dumps(sorted(names)))
    tmp.replace(local / "stopped.json")


def gateway_disconnected(dc, host, nested):
    """Only a successful, empty socket query proves the upstream leg is gone."""
    import docker
    from requests import RequestException

    endpoint = f"{nested['gateway']}:{nested['port']}"
    try:
        result = dc.containers.get(host).exec_run(
            ["ss", "-Htn", "state", "established", "dst", endpoint])
    except (docker.errors.DockerException, RequestException, OSError):
        return False
    return result.exit_code == 0 and not result.output.strip()


class Recovery:
    """Only restart a running desktop after losing a previously healthy tunnel."""

    def __init__(self, nested, options, local=Path("/local")):
        self.nested = nested
        self.options = DEFAULTS | options
        self.local = local
        self.status = {"state": "waiting_parent"}
        self.blocked = False
        self.reset()

    def reset(self):
        self.healthy = False
        self.offline_since = None
        self.stale_since = None
        self.generation = None
        self.attempts = 0
        self.next_try = 0

    def report(self, state, **details):
        if state != self.status["state"]:
            log.info("UniVPN recovery: %s", state)
        self.status = dict(state=state, **details)

    def backoff(self, reason):
        delays = self.options["retry_intervals"]
        delay = delays[min(self.attempts, len(delays) - 1)]
        self.attempts += 1
        self.next_try = time.monotonic() + delay
        self.report(reason, attempt=self.attempts, retry_at=int(time.time() + delay))

    def tick(self, dc, snapshot):
        import docker
        import init_nested

        parent = self.nested["parent"]
        if {parent, "UniVPN"} & stopped(self.local):
            self.reset()
            return self.report("stopped")
        if not self.options["enabled"]:
            return self.report("disabled")
        if self.blocked:
            return self.report("certificate_changed")
        cid = next((key for key, item in snapshot.items()
                    if item["name"] == parent and item["online"]), None)
        if not cid:
            self.offline_since = self.stale_since = None
            return self.report("waiting_parent")

        inner = snapshot["univpn"]
        try:
            client = dc.containers.get("mvsplit-univpn-1")
        except docker.errors.NotFound:
            return self.report("not_created")
        host = "vpn-" + cid
        if "PARENT_HOST=" + host not in client.attrs["Config"]["Env"]:
            return self.report("parent_changed")
        state = client.attrs["State"]
        running = state["Status"] == "running"
        generation = (client.id, state["StartedAt"])
        if inner["online"] and running:
            self.reset()
            self.healthy = True
            self.generation = generation
            return self.report("online")
        if self.healthy and generation != self.generation:
            self.reset()
        if state["Status"] == "exited" and state["ExitCode"] in (42, 43):
            self.blocked = state["ExitCode"] == 42
            return self.report("certificate_changed" if state["ExitCode"] == 42 else "profile_changed")
        if not running and state["Status"] not in ("exited", "created"):
            return self.report("unavailable")
        now = time.monotonic()
        if not inner["tunnel"]:
            self.stale_since = None
        if running and inner["tunnel"]:
            self.offline_since = None
            timeout = self.options["stale_tunnel_timeout"]
            if not (self.healthy and timeout and gateway_disconnected(dc, host, self.nested)):
                self.stale_since = None
                return self.report("probe_failed")
            if self.stale_since is None:
                self.stale_since = now
            remaining = self.stale_since + timeout - now
            if remaining > 0:
                return self.report("stale_tunnel", retry_at=int(time.time() + remaining))
        elif running:
            if self.offline_since is None:
                self.offline_since = now
            if now - self.offline_since < self.options["login_timeout"]:
                return self.report("reconnecting" if self.healthy else "starting")
            if not self.healthy:
                # Preserve the login window. No more restarts until a confirmed session.
                return self.report("login_required")
        if now < self.next_try:
            return
        try:
            if not init_nested.verify_gateway(host, self.nested):
                self.blocked = True
                return self.report("certificate_changed")
        except (OSError, http.client.HTTPException):
            return self.backoff("gateway_unreachable")

        # A stop can arrive while the gateway check is in flight.
        if {parent, "UniVPN"} & stopped(self.local):
            self.reset()
            return self.report("stopped")
        try:
            if running:
                client.restart(timeout=10)
            else:
                client.start()
        except docker.errors.DockerException:
            log.warning("UniVPN container failed to start")
            return self.backoff("start_failed")
        self.healthy = False
        self.stale_since = None
        self.offline_since = time.monotonic()
        self.backoff("starting")
