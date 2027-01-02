#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for glances.globals helper functions."""

import errno
import ipaddress
import socket
import subprocess
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import mock_open, patch

import pytest

from glances import gateway_windows
from glances.globals import WINDOWS, exit_after, get_default_gateway, get_ip_address


def test_exit_after_preserves_result_when_queue_creation_is_denied():
    # Strict Snap confinement can prevent creation of the timeout queue.
    # The synchronous fallback must still return the wrapped function's result.
    with (
        patch('glances.globals.LINUX', True),
        patch('glances.globals.ctx_mp_fork.Queue', side_effect=PermissionError(errno.EACCES, 'Permission denied')),
    ):

        @exit_after(2, default=None)
        def calculate_free(total, *, used):
            return total - used

        assert calculate_free(100, used=40) == 60


def _stat(isup=True):
    return SimpleNamespace(isup=isup, duplex=0, speed=0, mtu=1500, flags='')


def _addr(family, address, netmask='255.255.255.0'):
    return SimpleNamespace(family=family, address=address, netmask=netmask, broadcast=None, ptp=None)


def _no_route(*args, **kwargs):
    """Simulate a host without a default route (socket probe fails)."""
    raise OSError("Network is unreachable")


class _FakeSocket:
    """A connected UDP socket whose kernel-chosen source address we control."""

    def __init__(self, address):
        self._address = address

    def __call__(self, *args, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def connect(self, target):
        pass

    def getsockname(self):
        return (self._address, 0)


class TestGetIpAddress:
    """get_ip_address() should return the default-route interface's address,
    falling back to the first up, non-loopback interface."""

    def test_default_route_address_wins_over_interface_order(self):
        # Regression test for #3465: the interface order must not matter.
        # docker0 comes FIRST here; the kernel routes default traffic from
        # eth0's address, so eth0's address must be returned.
        addrs = {
            'docker0': [_addr(socket.AF_INET, '172.18.0.1')],
            'eth0': [_addr(socket.AF_INET, '192.168.0.150')],
        }

        with (
            patch('glances.globals.socket.socket', _FakeSocket('192.168.0.150')),
            patch('glances.globals.psutil.net_if_addrs', return_value=addrs),
        ):
            ip_address, ip_netmask = get_ip_address()

        assert ip_address == '192.168.0.150'
        assert ip_netmask == '255.255.255.0'

    def test_routed_address_without_psutil_entry_returns_none_netmask(self):
        # ip_to_cidr() handles a None netmask (#1528), so the correct address
        # must not be discarded just because its netmask cannot be found.
        with (
            patch('glances.globals.socket.socket', _FakeSocket('10.9.8.7')),
            patch('glances.globals.psutil.net_if_addrs', return_value={}),
        ):
            ip_address, ip_netmask = get_ip_address()

        assert ip_address == '10.9.8.7'
        assert ip_netmask is None

    def test_returns_first_matching_interface_not_last(self):
        # Regression test for #3617: on hosts with Docker, a virtual bridge
        # interface (docker0) sorted after the real LAN interface used to
        # silently win because the outer loop never stopped scanning.
        stats = OrderedDict(
            [
                ('eth0', _stat()),
                ('docker0', _stat()),
            ]
        )
        addrs = {
            'eth0': [_addr(socket.AF_INET, '192.168.0.150')],
            'docker0': [_addr(socket.AF_INET, '172.18.0.1')],
        }

        with (
            patch('glances.globals.socket.socket', _no_route),
            patch('glances.globals.psutil.net_if_stats', return_value=stats),
            patch('glances.globals.psutil.net_if_addrs', return_value=addrs),
        ):
            ip_address, ip_netmask = get_ip_address()

        assert ip_address == '192.168.0.150'
        assert ip_netmask == '255.255.255.0'

    def test_loopback_probe_result_falls_back_to_interface_scan(self):
        # Hosts that locally blackhole documentation/bogon ranges can resolve
        # the probe to a loopback source; that must never be reported as the
        # primary address (nor used as the zeroconf bind address).
        stats = OrderedDict([('eth0', _stat())])
        addrs = {'eth0': [_addr(socket.AF_INET, '192.168.0.150')]}

        with (
            patch('glances.globals.socket.socket', _FakeSocket('127.0.0.1')),
            patch('glances.globals.psutil.net_if_stats', return_value=stats),
            patch('glances.globals.psutil.net_if_addrs', return_value=addrs),
        ):
            ip_address, ip_netmask = get_ip_address()

        assert ip_address == '192.168.0.150'
        assert ip_netmask == '255.255.255.0'

    def test_skips_loopback_and_down_interfaces(self):
        stats = OrderedDict(
            [
                ('lo', _stat()),
                ('eth1', _stat(isup=False)),
                ('eth0', _stat()),
            ]
        )
        addrs = {
            'lo': [_addr(socket.AF_INET, '127.0.0.1')],
            'eth1': [_addr(socket.AF_INET, '10.0.0.5')],
            'eth0': [_addr(socket.AF_INET, '192.168.0.150')],
        }

        with (
            patch('glances.globals.socket.socket', _no_route),
            patch('glances.globals.psutil.net_if_stats', return_value=stats),
            patch('glances.globals.psutil.net_if_addrs', return_value=addrs),
        ):
            ip_address, ip_netmask = get_ip_address()

        assert ip_address == '192.168.0.150'

    def test_returns_none_when_no_interface_matches(self):
        stats = OrderedDict([('lo', _stat())])
        addrs = {'lo': [_addr(socket.AF_INET, '127.0.0.1')]}

        with (
            patch('glances.globals.socket.socket', _no_route),
            patch('glances.globals.psutil.net_if_stats', return_value=stats),
            patch('glances.globals.psutil.net_if_addrs', return_value=addrs),
        ):
            ip_address, ip_netmask = get_ip_address()

        assert ip_address is None
        assert ip_netmask is None

    @pytest.mark.parametrize(
        'loopback_name,ipv6,loopback_addr,loopback_mask,lan_addr,lan_mask',
        [
            ('lo0', False, '127.0.0.1', '255.0.0.0', '192.0.2.10', '255.255.255.0'),
            ('Loopback Pseudo-Interface 1', False, '127.0.0.1', '255.0.0.0', '192.0.2.10', '255.255.255.0'),
            ('lo0', True, '::1', 'ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff', '2001:db8::10', None),
            ('Loopback Pseudo-Interface 1', True, '::1', None, '2001:db8::10', None),
        ],
    )
    def test_skips_non_linux_loopback_interfaces(
        self, loopback_name, ipv6, loopback_addr, loopback_mask, lan_addr, lan_mask
    ):
        family = socket.AF_INET6 if ipv6 else socket.AF_INET
        stats = OrderedDict([(loopback_name, _stat()), ('en0', _stat())])
        addrs = {
            loopback_name: [_addr(family, loopback_addr, loopback_mask)],
            'en0': [_addr(family, lan_addr, lan_mask)],
        }

        with (
            patch('glances.globals.socket.socket', _no_route),
            patch('glances.globals.psutil.net_if_stats', return_value=stats),
            patch('glances.globals.psutil.net_if_addrs', return_value=addrs),
        ):
            ip_address, ip_netmask = get_ip_address(ipv6=ipv6)

        assert ip_address == lan_addr
        assert ip_netmask == lan_mask

    @pytest.mark.parametrize(
        'ipv6,loopback_addr,unspecified_addr',
        [
            (False, '127.0.0.1', str(ipaddress.IPv4Address(0))),
            (True, '::1', str(ipaddress.IPv6Address(0))),
        ],
    )
    def test_skips_unspecified_and_returns_none_when_only_loopback_is_up(self, ipv6, loopback_addr, unspecified_addr):
        family = socket.AF_INET6 if ipv6 else socket.AF_INET
        stats = OrderedDict([('lo0', _stat()), ('eth0', _stat())])
        addrs = {
            'lo0': [_addr(family, loopback_addr, None)],
            'eth0': [_addr(family, unspecified_addr, None)],
        }

        with (
            patch('glances.globals.socket.socket', _no_route),
            patch('glances.globals.psutil.net_if_stats', return_value=stats),
            patch('glances.globals.psutil.net_if_addrs', return_value=addrs),
        ):
            ip_address, ip_netmask = get_ip_address(ipv6=ipv6)

        assert ip_address is None
        assert ip_netmask is None

    def test_skips_invalid_address_and_keeps_zone_scoped_ipv6(self):
        stats = OrderedDict([('bad0', _stat()), ('lo0', _stat()), ('en0', _stat())])
        addrs = {
            'bad0': [_addr(socket.AF_INET6, 'not-an-ip', None)],
            'lo0': [_addr(socket.AF_INET6, '::1%lo0', None)],
            'en0': [_addr(socket.AF_INET6, 'fe80::1%en0', None)],
        }

        with (
            patch('glances.globals.socket.socket', _no_route),
            patch('glances.globals.psutil.net_if_stats', return_value=stats),
            patch('glances.globals.psutil.net_if_addrs', return_value=addrs),
        ):
            ip_address, ip_netmask = get_ip_address(ipv6=True)

        assert ip_address == 'fe80::1%en0'
        assert ip_netmask is None


class TestGetDefaultGateway:
    """get_default_gateway() should skip a default route that has no gateway."""

    @pytest.fixture(autouse=True)
    def _linux(self, monkeypatch):
        for name in ('BSD', 'MACOS', 'SUNOS', 'WINDOWS'):
            monkeypatch.setattr(f'glances.globals.{name}', False)

    def test_skips_a_default_route_without_gateway(self):
        route = (
            "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
            "wg0\t00000000\t00000000\t0001\t0\t0\t0\t00000000\t0\t0\t0\n"
            "eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
        )
        with patch('builtins.open', mock_open(read_data=route)):
            assert get_default_gateway() == '192.168.1.1'

    def test_skips_the_ipv6_reject_route(self):
        zero = '0' * 32
        route = (
            f"{zero} 00 {zero} 00 {zero} ffffffff 00000001 00000000 00200200 lo\n"
            f"{zero} 00 {zero} 00 fe800000000000000000000000000001 00000400 00000001 00000000 00450003 eth0\n"
        )
        with patch('builtins.open', mock_open(read_data=route)):
            assert get_default_gateway(ipv6=True) == 'fe80:0000:0000:0000:0000:0000:0000:0001'

    def test_skips_a_half_range_vpn_route(self):
        route = (
            "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
            "tun0\t00000000\t0200000A\t0003\t0\t0\t0\t00000080\t0\t0\t0\n"
            "eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
        )
        with patch('builtins.open', mock_open(read_data=route)):
            assert get_default_gateway() == '192.168.1.1'

    def test_skips_an_ipv6_half_range_vpn_route(self):
        zero = '0' * 32
        route = (
            f"{zero} 01 {zero} 00 fd000000000000000000000000000002 00000400 00000001 00000000 00000003 tun0\n"
            f"{zero} 00 {zero} 00 fe800000000000000000000000000001 00000400 00000001 00000000 00450003 eth0\n"
        )
        with patch('builtins.open', mock_open(read_data=route)):
            assert get_default_gateway(ipv6=True) == 'fe80:0000:0000:0000:0000:0000:0000:0001'

    def test_returns_none_when_no_default_route_has_a_gateway(self):
        route = (
            "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
            "ppp0\t00000000\t00000000\t0001\t0\t0\t0\t00000000\t0\t0\t0\n"
        )
        with patch('builtins.open', mock_open(read_data=route)):
            assert get_default_gateway() is None


class TestGetDefaultGatewayFromRoute:
    """macOS and BSD have no /proc/net/route: get_default_gateway() should ask the route command."""

    @pytest.fixture(autouse=True)
    def _macos(self, monkeypatch):
        monkeypatch.setattr('glances.globals.MACOS', True)
        monkeypatch.setattr('glances.globals.WINDOWS', False)

    @staticmethod
    def _run(output):
        return patch('glances.globals.subprocess.run', return_value=SimpleNamespace(stdout=output))

    def test_reads_the_gateway(self):
        output = (
            "   route to: default\n"
            "destination: default\n"
            "       mask: default\n"
            "    gateway: 192.168.1.1\n"
            "  interface: en0\n"
            "      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL>\n"
        )
        with self._run(output) as run:
            assert get_default_gateway() == '192.168.1.1'
        assert run.call_args.args[0] == ['/sbin/route', '-n', 'get', 'default']

    def test_reads_the_ipv6_gateway_with_its_zone(self):
        with self._run("   route to: default\n    gateway: fe80::1%en0\n  interface: en0\n") as run:
            assert get_default_gateway(ipv6=True) == 'fe80::1%en0'
        assert '-inet6' in run.call_args.args[0]

    @pytest.mark.parametrize(
        'output',
        [
            "",
            "   route to: default\n  interface: utun4\n",
            "   route to: default\n    gateway: link#21\n  interface: utun4\n",
        ],
    )
    def test_returns_none_without_a_gateway(self, output):
        with self._run(output):
            assert get_default_gateway() is None

    @pytest.mark.parametrize('error', [FileNotFoundError(), subprocess.TimeoutExpired('route', 3)])
    def test_returns_none_when_the_command_fails(self, error):
        with patch('glances.globals.subprocess.run', side_effect=error):
            assert get_default_gateway() is None


def _ipv4_route(destination, mask, next_hop, metric, route_type=4):
    """A row of the Windows routing table."""
    row = gateway_windows.IpForwardRow(ForwardMetric1=metric, ForwardType=route_type)
    for field, address in (('ForwardDest', destination), ('ForwardMask', mask), ('ForwardNextHop', next_hop)):
        getattr(row, field)[:] = socket.inet_aton(address)
    return row


class TestGetDefaultGatewayOnWindows:
    """get_default_gateway() should read the routing table of Windows."""

    def test_takes_the_route_with_the_lowest_metric(self, monkeypatch):
        routes = [
            _ipv4_route('0.0.0.0', '0.0.0.0', '10.0.0.1', 50),
            _ipv4_route('0.0.0.0', '0.0.0.0', '192.168.1.1', 35),
            _ipv4_route('192.168.1.0', '255.255.255.0', '192.168.1.20', 1, route_type=3),
        ]
        monkeypatch.setattr('glances.globals.WINDOWS', True)
        monkeypatch.setattr(gateway_windows, 'get_ipv4_routes', lambda: routes)
        assert get_default_gateway() == '192.168.1.1'
        assert get_default_gateway(ipv6=True) is None

    def test_skips_a_route_without_a_gateway(self, monkeypatch):
        routes = [
            # Half of the addresses, through a VPN
            _ipv4_route('0.0.0.0', '128.0.0.0', '10.8.0.1', 1),
            # A device only: no next hop, or the address of the device itself
            _ipv4_route('0.0.0.0', '0.0.0.0', '0.0.0.0', 2),
            _ipv4_route('0.0.0.0', '0.0.0.0', '100.64.0.7', 3, route_type=3),
        ]
        monkeypatch.setattr(gateway_windows, 'get_ipv4_routes', lambda: routes)
        assert gateway_windows.get_default_gateway() is None

    @pytest.mark.skipif(not WINDOWS, reason='needs Windows')
    def test_reads_the_table_of_the_system(self):
        # The loopback routes are there without a network too
        destinations = [bytes(route.ForwardDest) for route in gateway_windows.get_ipv4_routes()]
        assert socket.inet_aton('127.0.0.1') in destinations
