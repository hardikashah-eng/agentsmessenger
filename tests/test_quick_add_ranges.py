"""Quick add's link check: address ranges the plain is_private / is_link_local tests miss.

No network: the resolver is replaced, so each test decides which address a link resolves to.
"""

import pytest

from agentsmessenger import quick_add


def resolves_to(monkeypatch, *ips):
    """Make every host name resolve to `ips`, the way socket.getaddrinfo reports them."""
    def fake(*_args, **_kwargs):
        return [(10 if ":" in ip else 2, 1, 6, "", (ip, 443)) for ip in ips]
    monkeypatch.setattr(quick_add.socket, "getaddrinfo", fake)


@pytest.mark.parametrize("ip", ["100.64.0.1", "100.101.102.103", "100.127.255.254"])
def test_hosted_refuses_carrier_grade_nat(monkeypatch, ip):
    resolves_to(monkeypatch, ip)
    with pytest.raises(quick_add.NotAllowed, match="private network"):
        quick_add.check_target("https://peer.example/", allow_private=False)


def test_a_vpn_peer_is_a_local_agent_at_home(monkeypatch):
    resolves_to(monkeypatch, "100.101.102.103")  # e.g. a Tailscale peer
    quick_add.check_target("http://laptop.example:8080/", allow_private=True)
    quick_add.check_target("https://laptop.example/", allow_private=True)


@pytest.mark.parametrize("ip", ["100.100.100.200", "168.63.129.16", "fd00:ec2::254"])
@pytest.mark.parametrize("allow_private", [True, False])
def test_cloud_metadata_is_never_read(monkeypatch, ip, allow_private):
    resolves_to(monkeypatch, ip)
    for url in ("http://metadata.example/", "https://metadata.example/"):
        with pytest.raises(quick_add.NotAllowed, match="isn't one the messenger will read from"):
            quick_add.check_target(url, allow_private=allow_private)


@pytest.mark.parametrize("ip", ["::ffff:169.254.169.254", "::ffff:100.100.100.200"])
def test_ipv4_mapped_metadata_is_refused(monkeypatch, ip):
    resolves_to(monkeypatch, ip)
    with pytest.raises(quick_add.NotAllowed, match="isn't one the messenger will read from"):
        quick_add.check_target("http://metadata.example/", allow_private=True)


def test_ipv4_mapped_addresses_are_judged_as_ipv4(monkeypatch):
    resolves_to(monkeypatch, "::ffff:10.0.0.5")
    with pytest.raises(quick_add.NotAllowed, match="private network"):
        quick_add.check_target("https://intranet.example/", allow_private=False)
    resolves_to(monkeypatch, "::ffff:93.184.216.34")
    quick_add.check_target("https://example.com/", allow_private=False)  # a public address, written the IPv6 way


def test_one_bad_address_among_several_refuses(monkeypatch):
    resolves_to(monkeypatch, "93.184.216.34", "100.64.0.9")
    with pytest.raises(quick_add.NotAllowed):
        quick_add.check_target("https://mixed.example/", allow_private=False)
