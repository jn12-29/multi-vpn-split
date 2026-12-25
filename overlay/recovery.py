"""Reconcile the nested client with its parent and the user's stop requests."""
import http.client
import json
import logging
from pathlib import Path
import time
from datetime import datetime

DEFAULTS = dict(enabled=True, check_interval=20, retry_intervals=[5, 15, 30, 60, 120],
                login_timeout=90, stale_tunnel_timeout=90, unresponsive_timeout=120, restart_cooldown=600)
log = logging.getLogger("uvicorn.error.recovery")


def stopped(local):
    path = local / "stopped.json"
    return set(json.loads(path.read_text())) if path.exists() else set()


def set_stopped(local, names):
    tmp = local / "stopped.tmp"
    tmp.write_text(json.dumps(sorted(names)))
    tmp.replace(local / "stopped.json")


def gateway_connected(dc, host, nested):
    """Keep an unavailable socket query distinct from zero connections."""
    import docker
    from requests import RequestException

    endpoint = f"{nested['gateway']}:{nested['port']}"
    try:
        result = dc.containers.get(host).exec_run(
            ["ss", "-Htn", "state", "established", "dst", endpoint])
    except (docker.errors.DockerException, RequestException, OSError):
        return None
    return bool(result.output.strip()) if result.exit_code == 0 else None


class Recovery:
    """Allow one restart per outage, preserving interactive login and parent checks."""

    def __init__(self, nested, options, local=Path("/local")):
        self.nested = nested
        self.options = DEFAULTS | options
        self.local = local
        self.status = {"state": "waiting_parent"}
        self.blocked = False
        self.cooldown_until = 0
        self.awaiting_service = False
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

    def failure(self, dc, host, inner, now):
        """Return the reason and earliest restart time, or no actionable evidence."""
        if (self.awaiting_service or not (self.healthy or inner.get("authenticated"))
                or any(check["ok"] for check in inner.get("checks", []))):
            return None
        stale = self.options["stale_tunnel_timeout"]
        silent = self.options["unresponsive_timeout"]
        failed = inner.get("failed_since")
        if not stale and not (silent and failed is not None):
            return None
        connected = gateway_connected(dc, host, self.nested)
        if connected is False and stale:
            if self.stale_since is None:
                self.stale_since = now
            return "stale_tunnel", self.stale_since + stale
        self.stale_since = None
        if connected and silent and failed is not None:
            return "unresponsive", failed + silent
        return None

    def backoff(self, reason):
        delays = self.options["retry_intervals"]
        delay = delays[min(self.attempts, len(delays) - 1)]
        self.attempts += 1
        self.next_try = time.monotonic() + delay
        self.report(reason, attempt=self.attempts, retry_at=int(time.time() + delay))

    def tick(self, dc, snapshot, *, manual=False):
        import docker
        import init_nested

        parent = self.nested["parent"]
        if {parent, "UniVPN"} & stopped(self.local):
            self.reset()
            self.awaiting_service = False
            return self.report("stopped")
        if not manual and not self.options["enabled"]:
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
        if (running and "started_at" in inner
                and inner["started_at"] != datetime.fromisoformat(state["StartedAt"]).timestamp()):
            return self.report("starting")
        if not manual and inner["online"] and running:
            self.reset()
            self.awaiting_service = False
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
        reason = "manual" if manual else "tunnel_lost"
        if not inner["tunnel"]:
            self.stale_since = None
        if manual:
            self.attempts = 0
            self.next_try = 0
        elif running and inner["tunnel"]:
            self.offline_since = None
            failure = self.failure(dc, host, inner, now)
            if not failure:
                self.stale_since = None
                return self.report("probe_failed")
            reason, due = failure
            if now < due:
                return self.report(reason, retry_at=int(time.time() + max(due, self.cooldown_until) - now))
        elif running:
            if self.offline_since is None:
                self.offline_since = now
            if now - self.offline_since < self.options["login_timeout"]:
                return self.report("reconnecting" if self.healthy else "starting")
            if not self.healthy:
                # Preserve the login window. No more restarts until a confirmed session.
                return self.report("waiting_tunnel" if inner.get("authenticated") else "login_required")
        if not manual and running and now < self.cooldown_until:
            return self.report("restart_cooldown", reason=reason, retry_at=int(time.time() + self.cooldown_until - now))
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
                log.warning("UniVPN restarting reason=%s", reason)
                client.restart(timeout=10)
                self.cooldown_until = time.monotonic() + self.options["restart_cooldown"]
                self.awaiting_service = True
            else:
                log.info("UniVPN starting after gateway preflight")
                client.start()
        except docker.errors.DockerException:
            log.warning("UniVPN container failed to start")
            return self.backoff("start_failed")
        self.healthy = False
        self.stale_since = None
        self.offline_since = time.monotonic()
        self.backoff("starting")
