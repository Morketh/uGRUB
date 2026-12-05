"""Endpoints resolved from the deploying host instead of a literal.

A menu that advertises an address the machine does not hold sends every client
to a host that will not answer, which is exactly what a hard-coded value does
once the service moves. These tests pin the resolution rules.
"""

from __future__ import annotations

import pytest

from provisioning.api.application import _endpoints
from provisioning.errors import ValidationError
from provisioning.netif import address_from_output

ADDR_OUTPUT = "2: ens18    inet 192.168.2.210/24 brd 192.168.2.255 scope global dynamic ens18\\      valid_lft 86390sec preferred_lft 86390sec\n"

ROUTE_OUTPUT = "1.1.1.1 via 192.168.2.1 dev ens18 src 192.168.2.210 uid 1000\n"


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> str:
    """Pin the host lookup so endpoint resolution is deterministic."""
    monkeypatch.setattr(
        "provisioning.api.application.host_ipv4",
        lambda interface="": "192.168.2.210",
    )
    return "192.168.2.210"


def test_address_parsed_from_addr_output() -> None:
    assert address_from_output(ADDR_OUTPUT) == "192.168.2.210"


def test_address_parsed_from_route_output() -> None:
    assert address_from_output(ROUTE_OUTPUT) == "192.168.2.210"


def test_loopback_and_link_local_are_rejected() -> None:
    output = "1: lo    inet 127.0.0.1/8 scope host lo\n2: ens18    inet 169.254.7.9/16 scope link ens18\n"
    assert address_from_output(output) == ""


def test_unset_endpoints_resolve_to_this_host(host: str) -> None:
    assert _endpoints({}, {}, "ens18") == (host, host)


def test_explicit_endpoints_are_never_overwritten(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(interface: str = "") -> str:
        raise AssertionError("the host lookup must not run when both keys are set")

    monkeypatch.setattr("provisioning.api.application.host_ipv4", explode)
    assert _endpoints({"base": "proxy.example:8080"}, {"server": "10.0.0.5"}, "ens18") == (
        "proxy.example:8080",
        "10.0.0.5",
    )


def test_non_standard_port_is_kept_in_the_origin(host: str) -> None:
    assert _endpoints({"port": 8080}, {"server": "10.0.0.5"}, "ens18")[0] == f"{host}:8080"


def test_unresolvable_host_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(interface: str = "") -> str:
        raise ValidationError("no address")

    monkeypatch.setattr("provisioning.api.application.host_ipv4", fail)
    with pytest.raises(ValidationError):
        _endpoints({}, {}, "ens18")
