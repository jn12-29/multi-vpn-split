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


def test_boot_waits_for_parent_and_honors_pin_failure(monkeypatch):
    monkeypatch.setattr(ar, "NESTED", {"parent": "Campus"})
    dc = Mock()
    client = dc.containers.get.return_value
    client.attrs = {"State": {"Status": "exited", "ExitCode": 42}}
    snapshot = {"a": {"name": "Campus", "online": False}}
    assert not ar.resume_nested(dc, snapshot)
    dc.containers.get.assert_not_called()
    snapshot["a"]["online"] = True
    assert ar.resume_nested(dc, snapshot)
    client.start.assert_not_called()
    client.attrs["State"]["ExitCode"] = 0
    assert ar.resume_nested(dc, snapshot)
    client.start.assert_called_once()


def test_explicit_stop_disables_nested_boot(monkeypatch, tmp_path):
    marker = tmp_path / "nested-stopped"
    marker.touch()
    monkeypatch.setattr(ar, "Path", lambda path: marker)
    monkeypatch.setattr(ar, "NESTED", {"parent": "Campus"})
    dc = Mock()
    assert ar.resume_nested(dc, {"a": {"name": "Campus", "online": True}})
    dc.containers.get.assert_not_called()
