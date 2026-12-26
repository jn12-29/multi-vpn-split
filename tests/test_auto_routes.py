from ipaddress import ip_network
from unittest.mock import Mock

import pytest

import auto_routes as ar
import domain_policy
import tunnel_dns


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    tunnel_dns.entry.cache_clear()
    monkeypatch.setattr(ar, "progress", {})
    monkeypatch.setattr(ar, "published", {})
    monkeypatch.setattr(ar, "desktop_ready", False)
    monkeypatch.setattr(ar, "SUFFIXES", {"Campus": "campus.example", "Research": "research.example"})
    monkeypatch.setattr(ar, "NESTED", {"interface": "cnem_vnic"})
    monkeypatch.setattr(ar, "SETTINGS", {"local": {"return_port": 22812}})


def test_protected_prefixes():
    skip = ar.RESERVED + (ip_network("172.17.0.0/16"), ip_network("10.99.216.0/21"))
    routes = ["default", "0.0.0.0/0", "198.18.0.55", "127.0.0.2", "169.254.20.1",
              "100.70.2.3", "172.17.0.10", "10.99.208.0/20", "10.42.0.0/23"]
    assert ar.filtered(routes, skip) == [ip_network("10.42.0.0/23"), ip_network("10.99.208.0/21")]


def test_nested_and_peer_conflict(monkeypatch):
    import manager
    state = {
        "a": dict(name="Campus", online=True, networks=["10.0.0.0/8", "10.2.1.1/32"]),
        "b": dict(name="Research", online=True, networks=["10.2.1.1/32", "10.42.0.0/23"]),
        ar.INNER: dict(name="UniVPN", online=True, networks=["10.42.0.0/23"]),
    }
    monkeypatch.setattr(ar, "current", state)
    monkeypatch.setattr(ar, "ENABLED", True)
    rules = manager.build_mihomo_config({}, [{"id":"a"}, {"id":"b"}], [])["rules"]
    assert rules[:5] == [
        "DOMAIN-SUFFIX,campus.example,ch-domain-policy",
        "DOMAIN-SUFFIX,research.example,ch-domain-policy",
        "IP-CIDR,10.2.1.1/32,REJECT,no-resolve",
        "IP-CIDR,10.42.0.0/23,ch-univpn,no-resolve",
        "IP-CIDR,10.0.0.0/8,ch-a,no-resolve",
    ]


def test_offline_overrides_stored_ip_and_domain(monkeypatch):
    import manager
    channels = [dict(name="Campus", id="a")]
    fixed = [dict(kind=kind, pattern=value, enabled=True, channel_id="a") for kind, value in
             [("ip", "192.0.2.15/32"), ("ip", "192.0.2.18/32"), ("domain", "internal.campus.example")]]
    state = dict(a=dict(name="Campus", online=False, networks=["192.0.2.15/32"]))
    monkeypatch.setattr(ar, "current", state)
    monkeypatch.setattr(ar, "ENABLED", True)
    rules = manager.build_mihomo_config({}, channels, fixed)["rules"]
    assert rules.count("IP-CIDR,192.0.2.15/32,REJECT,no-resolve") == 1
    assert "IP-CIDR,192.0.2.18/32,REJECT,no-resolve" in rules
    assert "DOMAIN-SUFFIX,internal.campus.example,REJECT" in rules
    assert not any(",ch-a" in r for r in rules)
    state["a"]["online"] = True
    rules = manager.build_mihomo_config({}, channels, fixed)["rules"]
    assert "IP-CIDR,192.0.2.15/32,ch-a,no-resolve" in rules
    assert "DOMAIN-SUFFIX,internal.campus.example,ch-domain-policy" in rules


def test_dante_growth_cooldown_and_parent_gate(monkeypatch):
    import protection
    clock = Mock(return_value=10)
    monkeypatch.setattr(protection, "time", Mock(monotonic=clock))
    monkeypatch.setattr(protection, "apply_limits", Mock())
    run = Mock()
    monkeypatch.setattr(protection, "run", run)
    dc = Mock()
    client = dc.containers.get.return_value
    client.attrs = {"State": {"Running": True, "StartedAt": "first"}}
    client.top.return_value = {"Processes": [["1", "danted"]] * 22}
    monitor = protection.Monitor(ar.OPTIONS, {"parent": "Campus"})
    assert monitor.inspect(client, "a", True, False)
    assert run.call_args.args[-2:] == ("8888", "closed")
    monitor.parent_status(dc, "a", True)
    assert run.call_args.args[-2:] == ("8888", "open")
    clock.return_value += 5
    client.top.return_value = {"Processes": [["1", "danted"]] * 90}
    assert monitor.inspect(client, "a", True, False)
    assert not monitor.available("a")
    assert not monitor.samples["a"].parent_open
    client.restart.assert_not_called()
    assert not monitor.inspect(client, "a", True, False)
    clock.return_value += 60
    assert monitor.inspect(client, "a", True, False)
    assert monitor.available("a")
    assert run.call_args.args[-2:] == ("1080", "open")
    assert not monitor.samples["a"].parent_open
    assert protection.Sample(("a", 0)).excessive(160, 1, ar.OPTIONS)


def test_nested_startup_owns_policy_until_supervisor(monkeypatch):
    import protection
    run = Mock()
    monkeypatch.setattr(protection, "apply_limits", Mock())
    monkeypatch.setattr(protection, "run", run)
    monitor = protection.Monitor(ar.OPTIONS, {"gateway": "192.0.2.15"})
    client = Mock()
    client.attrs = {"State": {"StartedAt": "boot"}}
    client.top.return_value = {"Processes": [["1", "python3"]]}
    assert not monitor.inspect(client, ar.INNER, False, True)
    assert not monitor.available(ar.INNER)
    run.assert_not_called()
    client.top.return_value = {"Processes": [["1", "supervisord"]]}
    assert monitor.inspect(client, ar.INNER, False, False)
    assert monitor.available(ar.INNER)
    run.assert_called_once_with(client, "sh", "-c", protection.NETWORK_POLICY, "policy", "192.0.2.15")


def dns_record(dt="tunnelHostRc|hostDNS", address="10.1.1.8"):
    return dict(type="dns response", domain="a.campus.example", qt="A", dt=dt,
                conn="20.0.0.1:32000-198.18.255.1:53",
                res={"answers": [f"a.campus.example. 3600 IN A {address}"]})


def test_tunnel_dns_does_not_confuse_two_fake_ip_pools():
    args = ("a.campus.example", "198.18.255.1", [ip_network("198.18.0.0/15")])
    assert tunnel_dns.decision(dns_record(), *args) == ("10.1.1.8", 3600)
    record = dns_record("tunnelFakeRc|fakeIP", "198.18.0.55")
    assert tunnel_dns.decision(record, *args) == ("198.18.0.55", 3600)
    for invalid in [dns_record(address="198.18.0.55"), record | {"domain": "other.example"},
                    record | {"conn": "20.0.0.1:32000-127.0.0.11:53"}, record | {"qt": "AAAA"},
                    record | {"dt": "unknown"}, record | {"res": {"answers": []}}]:
        with pytest.raises(ValueError):
            tunnel_dns.decision(invalid, *args)


def test_configurable_resolver_and_pool(monkeypatch):
    import manager
    import json
    client = Mock()
    monkeypatch.setattr(manager, "dc", Mock())
    manager.dc.containers.get.return_value = client
    record = dns_record(address="192.0.2.3") | {"conn": "20.0.0.1:32000-10.1.0.2:53"}
    client.exec_run.return_value = Mock(exit_code=0, output=json.dumps(record).encode())
    options = dict(dns_server="10.1.0.2", fake_ip_ranges=["192.0.2.0/24"])
    with pytest.raises(ValueError):
        tunnel_dns.lookup("a", "a.campus.example", options)
    assert client.exec_run.call_args.args[0][-2:] == ["a.campus.example", "10.1.0.2"]
    client.exec_run.return_value.exit_code = 1
    with pytest.raises(ValueError):
        tunnel_dns.lookup("a", "a.campus.example", {})


def test_fixed_rules_and_probe_bypass_socks_dns(monkeypatch):
    import manager
    channel = dict(name="Campus", server="https://vpn.campus.example", suffix="campus.example")
    ar.SETTINGS["channels"] = [channel]
    monkeypatch.setattr(ar, "current", {"a": dict(name="Campus", online=True, networks=[])})
    monkeypatch.setattr(ar, "ENABLED", True)
    fixed = [dict(kind="domain", pattern="a.campus.example", enabled=True, channel_id="a")]
    monkeypatch.setattr(ar.store, "effective_rules", lambda: fixed)
    rules = manager.build_mihomo_config({}, [dict(id="a", **channel)], fixed)["rules"]
    assert "DOMAIN-SUFFIX,a.campus.example,ch-domain-policy" in rules
    lookup = Mock(return_value=("10.1.1.8", 3600))
    monkeypatch.setattr(tunnel_dns, "lookup", lookup)
    from unittest.mock import MagicMock
    dial = MagicMock()
    monkeypatch.setattr(tunnel_dns.socks, "create_connection", dial)
    domain_policy.connect("a.campus.example", 443)
    assert dial.call_args.args[0] == ("10.1.1.8", 443)
    assert dial.call_args.kwargs["proxy_rdns"] is False
    dial.return_value.__enter__.return_value.makefile.return_value.read.return_value = b"SSH-"
    assert manager._probe_once(dict(id="a", name="Campus", probe_url="ssh://a.campus.example:22"))[0]
    assert dial.call_args.args[0] == ("10.1.1.8", 22)
    assert lookup.call_count == 1
    tunnel_dns.entry.cache_clear()
    lookup.return_value = (None, 0)
    with pytest.raises(ValueError):
        domain_policy.connect("a.campus.example", 443)
    domain_policy.connect("public.campus.example", 443)
    assert dial.call_args.kwargs["proxy_addr"] == "host.docker.internal"
    assert dial.call_args.args[0] == ("public.campus.example", 443)
    ar.current["a"]["online"] = False
    with pytest.raises(ValueError):
        domain_policy.connect("a.campus.example", 443)


@pytest.mark.parametrize("ttl,limit", [(60, 5), (3, 30), (0, 30), (15, 0)])
def test_dns_cache_respects_ttl_and_channel(monkeypatch, ttl, limit):
    lookup = Mock(return_value=("10.0.0.2", ttl))
    monkeypatch.setattr(tunnel_dns, "lookup", lookup)
    now = Mock(return_value=100)
    monkeypatch.setattr(tunnel_dns, "time", Mock(monotonic=now))
    record = tunnel_dns.entry("a", "h.example")
    options = dict(dns_cache_seconds=limit)
    assert not record.read("a", "h.example", options)[1]
    assert record.read("a", "h.example", options)[1] == bool(min(ttl, limit))
    assert not tunnel_dns.entry("b", "h.example").read("b", "h.example", options)[1]
    now.return_value += min(ttl, limit)
    assert not record.read("a", "h.example", options)[1]


def test_failed_cache_hit_refreshes_once_without_public_fallback(monkeypatch):
    lookup = Mock(side_effect=[("10.1.0.1", 120), ("10.1.0.2", 120), (None, 0)])
    monkeypatch.setattr(tunnel_dns, "lookup", lookup)
    dial = Mock(side_effect=["ok", OSError(), "new", OSError()])
    monkeypatch.setattr(tunnel_dns, "connect_ip", dial)
    assert tunnel_dns.dial("a", "h.example", 22, {}) == "ok"
    assert tunnel_dns.dial("a", "h.example", 22, {}) == "new"
    dial.assert_called_with("a", "10.1.0.2", 22)
    with pytest.raises(OSError):
        tunnel_dns.dial("a", "h.example", 22, {})
    assert lookup.call_count == 3


def test_offline_channel_keeps_destinations_protected():
    state = {"a": dict(name="Campus", online=False, networks=["192.0.2.15/32"])}
    domain, address = ar.additions(state)
    assert domain["pattern"] == "campus.example"
    assert address["pattern"] == "192.0.2.15/32"
    assert address["channel_id"] is None


def test_login_to_route_confirmation(monkeypatch, tmp_path):
    import channel_state
    import manager
    monkeypatch.setattr(ar, "NESTED", None)
    monkeypatch.setattr(ar, "current", {})
    monkeypatch.setattr(ar, "updated", 0)
    monkeypatch.setattr(ar, "fast_until", 0)
    monkeypatch.setattr(ar, "STATE", tmp_path / "routes.json")
    monkeypatch.setattr(ar.store, "list_channels", lambda: [dict(name="Campus", routing_enabled=True, id="a")])
    monkeypatch.setattr(ar, "protected_networks", lambda dc: [])
    routes = Mock(return_value=[])
    monkeypatch.setattr(ar, "read_routes", routes)
    sample = Mock(return_value={"status": "running", "connected": False})
    monkeypatch.setattr(channel_state, "sample", sample)
    rebuild = Mock(return_value=204)
    monkeypatch.setattr(manager, "rebuild", rebuild)

    def row():
        return ar.status()["channels"]["Campus"]

    ar.sync()
    assert row()["phase"] == "waiting_login"
    sample.assert_not_called()
    assert ar.fast_until > ar.time.monotonic()
    routes.return_value = ["192.0.2.0/24"]
    ar.sync()
    sample.assert_called_with("a", fresh=True)
    assert row()["phase"] == "recovering_proxy"
    assert rebuild.call_count == 1
    sample.return_value = {"status": "logged_in", "connected": True}

    def reject():
        assert row()["phase"] == "syncing_routes"
        assert not row()["online"]
        return 503

    rebuild.side_effect = reject
    with pytest.raises(RuntimeError):
        ar.sync()
    assert not row()["online"]
    assert not ar.current["a"]["online"]
    rebuild.side_effect = None
    ar.sync()
    assert row()["phase"] == "online" and row()["networks"] == 1
    ar.sync()
    sample.assert_called_with("a", fresh=False)
    ar.sync(force=True)
    sample.assert_called_with("a", fresh=True)
    assert rebuild.call_count == 3
    routes.return_value = []
    ar.sync()
    assert not row()["online"] and row()["networks"] == 1
    assert ar.additions(ar.current)[1]["channel_id"] is None


def test_nested_requires_parent_and_probe(monkeypatch):
    import channel_state
    import manager
    monkeypatch.setattr(ar, "NESTED", dict(interface="cnem_vnic", parent="Campus",
                                          probe="ssh://192.0.2.48:22"))
    monkeypatch.setattr(ar, "protected_networks", lambda dc: [])
    monkeypatch.setattr(ar, "read_routes", lambda dc, name, device: ["192.0.2.0/24"])
    monkeypatch.setattr(channel_state, "sample", lambda cid, fresh: {"connected": True})
    campus = dict(name="Campus", routing_enabled=True, id="a")
    monkeypatch.setattr(manager, "_probe_once", lambda ch: (False, None))
    dc = Mock()
    monkeypatch.setattr(ar, "health", ar.Health())
    dc.containers.get.return_value.attrs = {"State": {"Running": True, "StartedAt": "2026-01-01T00:00:00Z"}}
    orphan = ar.discover(dc, [], {})[ar.INNER]
    assert orphan["running"] and not orphan["online"] and not orphan["forwarding"] and not ar.desktop_ready
    dc.containers.get.return_value.ports = {}
    state = ar.discover(dc, [campus], {})
    assert not state[ar.INNER]["online"] and state[ar.INNER]["forwarding"]
    assert ar.additions(state)[-1]["channel_id"] == ar.INNER
    assert not ar.desktop_ready
    monkeypatch.setattr(manager, "_probe_once", lambda ch: (ch["id"] == "univpn", 1))
    dc.containers.get.return_value.ports = {"6901/tcp": [{}]}
    assert ar.discover(dc, [campus], {})[ar.INNER]["online"]
    assert ar.desktop_ready


def test_nested_routing_does_not_flap_with_health(monkeypatch, tmp_path):
    import manager
    monkeypatch.setattr(ar, "STATE", tmp_path / "routes.json")
    monkeypatch.setattr(ar, "current", {})
    inner = dict(name="UniVPN", routes=["192.0.2.0/24"], networks=["192.0.2.0/24"],
                 forwarding=True, tunnel=True, online=False)
    monkeypatch.setattr(ar, "discover", lambda *a, **kw: {ar.INNER: inner.copy()})
    monkeypatch.setattr(ar.store, "list_channels", lambda: [])
    rebuild = Mock(return_value=204)
    monkeypatch.setattr(manager, "rebuild", rebuild)
    fixed = [dict(kind="ip", pattern="192.0.2.48/32", channel_id=ar.INNER)]
    for online in [False, True, False]:
        inner.update(online=online, checks=[dict(ok=online, kind="ssh", ms=4)])
        ar.sync()
        assert ar.status()["channels"]["UniVPN"]["online"] is online
        assert all(r["channel_id"] == ar.INNER for r in ar.merge_rules(fixed, ar.current, []))
    assert rebuild.call_count == 1
    inner.update(forwarding=False, tunnel=False)
    ar.sync()
    assert rebuild.call_count == 2
    assert all(r["channel_id"] is None for r in ar.merge_rules(fixed, ar.current, []))


def test_health_checks_and_stages(monkeypatch):
    import manager
    client = Mock()
    client.attrs = {"State": {"StartedAt": "2026-01-01T00:00:00Z"}}
    ping = Mock(exit_code=1)
    client.exec_run.side_effect = lambda args: ping if args[0] == "ping" else Mock(
        exit_code=0, output=b"1767225602.5")
    nested = dict(interface="tun1", probe="ssh://192.0.2.48:22",
                  health_probes=["icmp://192.0.2.48", "tcp://192.0.2.49:443"])
    manager_probe = Mock(return_value=(False, None))
    monkeypatch.setattr(manager, "_probe_once", manager_probe)
    health = ar.Health()
    def sample():
        return health.sample(client, nested, [ip_network("192.0.2.0/24")])
    first = sample()
    assert first["authenticated"] and first["stages_s"]["auth"] == 2.5
    assert [r["kind"] for r in first["checks"]] == ["ssh", "icmp", "tcp"]
    assert first["failed_since"] is not None and first["failed_since"] == sample()["failed_since"]
    ping.exit_code = 0
    assert sample()["failed_since"] is None
    ping.exit_code = 2
    assert sample()["checks"][1]["ok"] is None
    ping.exit_code = 1
    nested["health_probes"][1] = "tcp://198.51.100.1:80"
    assert sample()["failed_since"] is None
    manager_probe.return_value = (True, 1)
    healthy = sample()
    assert len(healthy["checks"]) == 1 and "service_observed" in healthy["stages_s"]
    client.attrs["State"]["StartedAt"] = "2026-01-01T00:01:00Z"
    client.exec_run.side_effect = None
    client.exec_run.return_value = Mock(exit_code=0, output=b"")
    assert health.sample(client, nested, [])["stages_s"] == {}


@pytest.fixture
def loop(monkeypatch, tmp_path):
    import init_nested
    import recovery
    clock = Mock(return_value=100)
    monkeypatch.setattr(recovery, "time", Mock(monotonic=clock, time=clock))
    check = Mock(return_value=True)
    monkeypatch.setattr(init_nested, "verify_gateway", check)
    dc = Mock()
    container = dc.containers.get.return_value
    container.attrs = {"State": {"Status": "exited", "ExitCode": 1, "StartedAt": "initial"},
                       "Config": {"Env": ["PARENT_HOST=vpn-a"]}}
    container.exec_run.return_value = Mock(exit_code=0, output=b"established\n")
    snapshot = {"a": dict(name="Campus", online=True),
                "univpn": dict(name="UniVPN", online=False, tunnel=False)}
    ctl = recovery.Recovery({"parent": "Campus", "gateway": "192.0.2.51", "port": 4443},
                            {"retry_intervals": [5, 15]}, tmp_path)

    def step(seconds=0, *, manual=False):
        clock.return_value += seconds
        ctl.tick(dc, snapshot, manual=manual)
        return ctl.status["state"]

    return ctl, step, snapshot, container, check


@pytest.mark.parametrize("automatic", [True, False])
def test_manual_reconnect_bypasses_timers_even_when_online(loop, automatic):
    ctl, step, snapshot, client, check = loop
    client.attrs["State"]["Status"] = "running"
    snapshot["univpn"].update(tunnel=True, online=True)
    ctl.options["enabled"] = automatic
    ctl.cooldown_until = ctl.next_try = 900
    assert step(manual=True) == "starting"
    check.assert_called_once_with("vpn-a", ctl.nested)
    client.restart.assert_called_once_with(timeout=10)
    assert ctl.awaiting_service
    assert ctl.options["enabled"] is automatic
    snapshot["univpn"]["online"] = False
    assert step(200) == ("probe_failed" if automatic else "disabled")
    client.restart.assert_called_once()


def test_manual_reconnect_respects_stop_parent_and_pin(loop):
    import recovery
    ctl, step, snapshot, client, check = loop
    client.attrs["State"]["Status"] = "running"
    recovery.set_stopped(ctl.local, {"UniVPN"})
    assert step(manual=True) == "stopped"
    recovery.set_stopped(ctl.local, set())
    snapshot["a"]["online"] = False
    assert step(manual=True) == "waiting_parent"
    snapshot["a"]["online"] = True
    check.assert_not_called()
    check.side_effect = [TimeoutError(), False]
    assert step(manual=True) == "gateway_unreachable"
    assert step(manual=True) == "certificate_changed"
    client.restart.assert_not_called()


def test_manual_reconnect_during_resource_isolation(monkeypatch):
    monitor = Mock(samples={ar.INNER: Mock()})
    monitor.available.return_value = False
    ctl = Mock()
    monkeypatch.setattr(ar, "monitor", monitor)
    monkeypatch.setattr(ar, "recovery", ctl)
    monkeypatch.setattr(ar, "published", {ar.INNER: {}})
    assert ar.recover(Mock(), manual=True)["state"] == "unavailable"
    ctl.tick.assert_not_called()


def test_reconnect_endpoint_requires_local_json_and_updates_snapshot(monkeypatch):
    import main
    from fastapi import HTTPException
    request = Mock(headers={"content-type": "application/json"})
    request.url.hostname = "127.0.0.1"
    ctl = Mock(status={"state": "starting"})
    monkeypatch.setattr(ar, "ENABLED", True)
    monkeypatch.setattr(ar, "recovery", ctl)
    monkeypatch.setattr(ar, "published", {ar.INNER: dict(running=True)})
    sync = Mock()
    monkeypatch.setattr(ar, "_sync", sync)
    assert main.reconnect_nested(request) == {"state": "starting"}
    ctl.tick.assert_called_once_with(main.manager.dc, ar.published, manual=True)
    sync.assert_called_once_with(True)
    for host, content in [("localhost.example", "application/json"), ("127.0.0.1", "text/plain")]:
        request.url.hostname = host
        request.headers["content-type"] = content
        with pytest.raises(HTTPException) as error:
            main.reconnect_nested(request)
        assert error.value.status_code == 403
    assert ctl.tick.call_count == 1


def test_wait_for_parent_and_gateway_with_backoff(loop):
    ctl, step, snapshot, client, check = loop
    snapshot["a"]["online"] = False
    assert step() == "waiting_parent"
    check.assert_not_called()
    snapshot["a"]["online"] = True
    check.side_effect = [TimeoutError(), OSError(), True, True]
    assert step() == "gateway_unreachable"
    assert ctl.status["retry_at"] == 105
    assert step(4) == "gateway_unreachable"
    check.assert_called_once_with("vpn-a", ctl.nested)
    assert step(1) == "gateway_unreachable"
    assert ctl.status["retry_at"] == 120
    client.start.assert_not_called()
    assert step(15) == "starting"
    client.start.assert_called_once()
    assert step(14) == "starting"
    client.start.assert_called_once()
    assert step(1) == "starting"
    assert client.start.call_count == 2
    client.attrs["State"]["Status"] = "running"
    snapshot["univpn"].update(online=True, tunnel=True)
    assert step() == "online"
    assert ctl.attempts == 0


def test_do_not_disrupt_authentication_or_service_outage(loop):
    ctl, step, snapshot, client, check = loop
    client.attrs["State"]["Status"] = "running"
    assert step() == "starting"
    assert step(90) == "login_required"
    assert step(500) == "login_required"
    snapshot["univpn"].update(online=True, tunnel=True)
    assert step() == "online"
    snapshot["univpn"]["online"] = False
    assert step(500) == "probe_failed"
    assert step(500) == "probe_failed"
    client.exec_run.assert_called_with(["ss", "-Htn", "state", "established", "dst", "192.0.2.51:4443"])
    client.restart.assert_not_called()
    check.assert_not_called()


def stale_session(loop):
    ctl, step, snapshot, client, check = loop
    client.attrs["State"]["Status"] = "running"
    snapshot["univpn"].update(online=True, tunnel=True)
    assert step() == "online"
    snapshot["univpn"]["online"] = False
    client.exec_run.return_value = Mock(exit_code=0, output=b"")
    return loop


def test_unresponsive_at_first_login_then_cooldown(loop):
    ctl, step, snapshot, client, check = loop
    client.attrs["State"]["Status"] = "running"
    inner = snapshot["univpn"]
    inner.update(tunnel=True, authenticated=True, failed_since=100)
    assert step() == "unresponsive"
    assert ctl.status["retry_at"] == 220
    assert step(119) == "unresponsive"
    assert step(1) == "starting"
    client.restart.assert_called_once_with(timeout=10)
    client.attrs["State"]["StartedAt"] = "second"
    inner.update(failed_since=221)
    assert step(150) == "probe_failed"
    inner["online"] = True
    assert step() == "online"
    inner.update(online=False, failed_since=370)
    assert step(120) == "restart_cooldown"
    assert ctl.status["retry_at"] == 820
    assert step(329) == "restart_cooldown"
    assert step(1) == "starting"
    assert client.restart.call_count == check.call_count == 2


def test_unresponsive_preserves_login_and_requires_evidence(loop):
    ctl, step, snapshot, client, check = loop
    client.attrs["State"]["Status"] = "running"
    inner = snapshot["univpn"]
    inner.update(tunnel=True, failed_since=100)
    assert step(500) == "probe_failed"
    inner["authenticated"] = True
    ctl.options["unresponsive_timeout"] = 0
    assert step(500) == "probe_failed"
    ctl.options["unresponsive_timeout"] = 60
    client.exec_run.return_value.exit_code = 1
    assert step() == "probe_failed"
    client.exec_run.return_value.exit_code = 0
    inner["failed_since"] = None
    assert step(200) == "probe_failed"
    inner["failed_since"] = 1300
    assert step(59) == "unresponsive"
    check.return_value = False
    assert step(1) == "certificate_changed"
    client.restart.assert_not_called()


def test_stale_tunnel_after_resume_restarts_once(loop):
    ctl, step, snapshot, client, check = stale_session(loop)
    assert step(1800) == "stale_tunnel"
    assert ctl.status["retry_at"] == 1990
    assert step(89) == "stale_tunnel"
    check.assert_not_called()
    assert step(1) == "starting"
    check.assert_called_once_with("vpn-a", ctl.nested)
    assert step(120) == "probe_failed"
    assert step(300) == "probe_failed"
    client.restart.assert_called_once_with(timeout=10)
    snapshot["univpn"]["online"] = True
    assert step() == "online"


def test_auxiliary_success_cancels_restart(loop):
    ctl, step, snapshot, client, check = stale_session(loop)
    assert step() == "stale_tunnel"
    snapshot["univpn"]["checks"] = [dict(ok=False), dict(ok=True)]
    assert step(100) == "probe_failed"
    assert ctl.stale_since is None
    client.restart.assert_not_called()


@pytest.mark.parametrize("event", ["socket", "error", "exception", "parent", "replaced", "probe"])
def test_stale_tunnel_requires_continuous_evidence(loop, event):
    ctl, step, snapshot, client, check = stale_session(loop)
    assert step() == "stale_tunnel"
    if event == "socket":
        client.exec_run.return_value.output = b"established"
    elif event == "error":
        client.exec_run.return_value.exit_code = 1
    elif event == "exception":
        client.exec_run.side_effect = TimeoutError()
    elif event == "parent":
        snapshot["a"]["online"] = False
    elif event == "replaced":
        client.attrs["State"]["StartedAt"] = "replacement"
    else:
        snapshot["univpn"]["online"] = True
    assert step(80) in ("probe_failed", "waiting_parent", "online")
    assert ctl.stale_since is None
    client.exec_run.side_effect = None
    client.exec_run.return_value = Mock(exit_code=0, output=b"")
    snapshot["univpn"]["online"] = False
    snapshot["a"]["online"] = True
    assert step(20) == ("probe_failed" if event == "replaced" else "stale_tunnel")
    client.restart.assert_not_called()
    check.assert_not_called()


def test_stale_tunnel_timeout_and_pin(loop):
    ctl, step, snapshot, client, check = stale_session(loop)
    ctl.options["stale_tunnel_timeout"] = 0
    assert step(300) == "probe_failed"
    client.exec_run.assert_not_called()
    ctl.options["stale_tunnel_timeout"] = 30
    assert step() == "stale_tunnel"
    check.side_effect = [TimeoutError(), False]
    assert step(30) == "gateway_unreachable"
    assert step(4) == "gateway_unreachable"
    assert step(1) == "certificate_changed"
    assert step(300) == "certificate_changed"
    client.restart.assert_not_called()


def test_parent_loss_then_one_reconnect_and_pause_for_login(loop):
    ctl, step, snapshot, client, check = loop
    client.attrs["State"]["Status"] = "running"
    snapshot["univpn"].update(online=True, tunnel=True)
    assert step() == "online"
    snapshot["a"]["online"] = False
    snapshot["univpn"].update(online=False, tunnel=False)
    assert step(300) == "waiting_parent"
    snapshot["a"]["online"] = True
    assert step(300) == "reconnecting"
    assert step(89) == "reconnecting"
    client.restart.assert_not_called()
    check.side_effect = [OSError(), True]
    assert step(1) == "gateway_unreachable"
    assert step(5) == "starting"
    assert step(90) == "login_required"
    assert step(300) == "login_required"
    client.restart.assert_called_once_with(timeout=10)


@pytest.mark.parametrize("code,state", [(42, "certificate_changed"), (43, "profile_changed")])
def test_terminal_client_errors(loop, code, state):
    ctl, step, snapshot, client, check = loop
    client.attrs["State"]["ExitCode"] = code
    assert step() == step(100) == state
    client.start.assert_not_called()
    check.assert_not_called()


def test_pin_mismatch_blocks_retries_even_after_parent_returns(loop):
    ctl, step, snapshot, client, check = loop
    check.return_value = False
    assert step() == "certificate_changed"
    snapshot["a"]["online"] = False
    step(60)
    snapshot["a"]["online"] = True
    assert step(60) == "certificate_changed"
    check.assert_called_once()
    client.start.assert_not_called()


def test_disabled_or_stopped_or_wrong_parent(loop):
    import recovery
    ctl, step, snapshot, client, check = loop
    ctl.options["enabled"] = False
    assert step() == "disabled"
    ctl.options["enabled"] = True
    recovery.set_stopped(ctl.local, {"UniVPN"})
    assert step() == "stopped"
    recovery.set_stopped(ctl.local, set())
    client.attrs["Config"]["Env"] = ["PARENT_HOST=vpn-other"]
    assert step() == "parent_changed"
    check.assert_not_called()
    client.start.assert_not_called()


def test_stop_during_gateway_probe(loop):
    import recovery
    ctl, step, snapshot, client, check = loop

    def stop(*args):
        recovery.set_stopped(ctl.local, {"Campus"})
        return True

    check.side_effect = stop
    assert step() == "stopped"
    client.start.assert_not_called()
