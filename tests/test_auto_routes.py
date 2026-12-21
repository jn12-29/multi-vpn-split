from ipaddress import ip_network
from unittest.mock import Mock

import pytest

import auto_routes as ar
import domain_policy


@pytest.fixture(autouse=True)
def configured(monkeypatch):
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


def test_tunnel_dns_does_not_confuse_two_fake_ip_pools():
    assert domain_policy.destination("h.research.example", "198.18.0.55", "tunnelFakeRc|fakeIP", "b") == (
        "vpn-b", 1080, "198.18.0.55")
    assert domain_policy.destination("www.campus.example", "198.18.1.5", "outer", "a") == (
        "host.docker.internal", 22812, "www.campus.example")
    with pytest.raises(ValueError):
        domain_policy.destination("a.campus.example", None, "tunnelHostRc|hostDNS", "a")


def test_offline_channel_keeps_destinations_protected():
    state = {"a": dict(name="Campus", online=False, networks=["192.0.2.15/32"])}
    domain, address = ar.additions(state)
    assert domain["pattern"] == "campus.example"
    assert address["pattern"] == "192.0.2.15/32"
    assert address["channel_id"] is None


def test_nested_requires_parent_and_probe(monkeypatch):
    import channel_state
    import manager
    monkeypatch.setattr(ar, "NESTED", dict(interface="cnem_vnic", parent="Campus",
                                          probe="ssh://192.0.2.48:22"))
    monkeypatch.setattr(ar, "protected_networks", lambda dc: [])
    monkeypatch.setattr(ar, "read_routes", lambda dc, name, device: ["192.0.2.0/24"])
    monkeypatch.setattr(channel_state, "sample", lambda cid, fresh: {"connected": True})
    campus = dict(name="Campus", routing_enabled=True, id="a")
    assert not ar.discover(None, [], {})[ar.INNER]["online"]
    monkeypatch.setattr(manager, "_probe_once", lambda ch: (False, None))
    assert not ar.discover(None, [campus], {})[ar.INNER]["online"]
    monkeypatch.setattr(manager, "_probe_once", lambda ch: (ch["id"] == "univpn", 1))
    assert ar.discover(None, [campus], {})[ar.INNER]["online"]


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
    container.attrs = {"State": {"Status": "exited", "ExitCode": 1},
                       "Config": {"Env": ["PARENT_HOST=vpn-a"]}}
    snapshot = {"a": dict(name="Campus", online=True),
                "univpn": dict(name="UniVPN", online=False, tunnel=False)}
    ctl = recovery.Recovery({"parent": "Campus"}, {"retry_intervals": [5, 15]}, tmp_path)

    def step(seconds=0):
        clock.return_value += seconds
        ctl.tick(dc, snapshot)
        return ctl.status["state"]

    return ctl, step, snapshot, container, check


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
    client.restart.assert_not_called()
    check.assert_not_called()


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
