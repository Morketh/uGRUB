"""The deploying host's own IPv4 endpoint.

Menu, proxy-DHCP and HTTP artifacts must name the address this machine
actually holds. A literal in ``config/pxe.toml`` is a value somebody has to
remember to change when the service moves, and when they forget the menu
advertises a host that does not answer.

Leaving ``[http] base`` or ``[tftp] server`` empty therefore means "this
host": the address is resolved from the interface named in ``[network]
interface``, falling back to the interface carrying the default route.

Resolution runs when the configuration is loaded, so every consumer (the menu
renderer, the proxy-DHCP template, the HTTP template, diagnostics and the TUI)
sees the same address and nothing downstream has to know where it came from.
"""

from __future__ import annotations

import ipaddress
import subprocess

from .errors import ValidationError

TIMEOUT_SECONDS = 5


def address_from_output(output: str) -> str:
    """Return the first usable IPv4 address in ``ip`` output.

    Handles both shapes this module parses: ``ip -4 -o addr`` lines carry the
    address after ``inet``, ``ip -4 route get`` lines carry it after ``src``.
    Loopback and link-local addresses are skipped because neither is reachable
    from a booting client.

    Args:
        output: Captured stdout of an ``ip`` invocation.

    Returns:
        The address as a string, empty when the output carries none.
    """
    for line in output.splitlines():
        tokens = line.split()
        for marker in ("inet", "src"):
            if marker not in tokens:
                continue
            candidate = tokens[tokens.index(marker) + 1].partition("/")[0]
            try:
                address = ipaddress.IPv4Address(candidate)
            except ipaddress.AddressValueError:
                continue
            if address.is_loopback or address.is_link_local:
                continue
            return str(address)
    return ""


def host_ipv4(interface: str = "") -> str:
    """Return this host's address on ``interface``, else on the default route.

    Args:
        interface: Interface to query first; empty asks for any interface.

    Returns:
        The address a booting client can reach.

    Raises:
        ValidationError: When neither lookup yields an address, so a caller
            never silently generates a menu pointing nowhere.
    """
    commands: list[list[str]] = []
    if interface:
        commands.append(["ip", "-4", "-o", "addr", "show", "dev", interface])
    commands.append(["ip", "-4", "-o", "addr", "show"])
    commands.append(["ip", "-4", "route", "get", "1.1.1.1"])
    for command in commands:
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        address = address_from_output(result.stdout)
        if address:
            return address
    raise ValidationError(
        "cannot determine this host's IPv4 address for the PXE endpoints "
        f"(interface {interface or 'default route'}); set [http] base and "
        "[tftp] server in config/pxe.toml to pin them"
    )
