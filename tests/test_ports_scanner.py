#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the Ports plugin."""

import socket

import pytest

import glances.plugins.ports.scanner as ports_mod
from glances.plugins.ports.scanner import ThreadScanner

# Lines printed by the Windows ping, which exits with 0 for all of them
WINDOWS_REPLY = b'Reply from 192.0.2.1: bytes=32 time<1ms TTL=64\r\n'
WINDOWS_UNREACHABLE = b'Reply from 192.0.2.10: Destination host unreachable.\r\n'
WINDOWS_TTL_EXPIRED = b'Reply from 192.0.2.254: TTL expired in transit.\r\n'
WINDOWS_IPV6_REPLY = b'Reply from 2001:db8::1: time<1ms \r\n'


@pytest.fixture
def scanner():
    """Return a ThreadScanner instance without running its full init."""
    return ThreadScanner.__new__(ThreadScanner)


class TestIcmpPingCommand:
    """Test the ping command line built for an ICMP (port 0) check."""

    @pytest.fixture
    def ping_cmd(self, scanner, monkeypatch):
        """Return the ping command line built on the given platform."""

        def build(platform, timeout=3):
            recorded = {}

            def fake_check_call(cmd, **kwargs):
                recorded['cmd'] = cmd
                return 0

            def fake_check_output(cmd, **kwargs):
                recorded['cmd'] = cmd
                return WINDOWS_REPLY

            for name in ('WINDOWS', 'MACOS', 'BSD'):
                monkeypatch.setattr(ports_mod, name, name == platform)
            monkeypatch.setattr(ports_mod.subprocess, 'check_call', fake_check_call)
            monkeypatch.setattr(ports_mod.subprocess, 'check_output', fake_check_output)
            monkeypatch.setattr(ThreadScanner, '_resolv_name', lambda self, host: host)
            scanner._port_scan_icmp({'host': 'example.net', 'port': 0, 'timeout': timeout})
            return recorded['cmd']

        return build

    def test_windows_timeout_is_expressed_in_milliseconds(self, ping_cmd):
        """Windows ping -w is a per-reply timeout in ms, so 3s must be sent as 3000."""
        assert ping_cmd('WINDOWS') == ['ping', '-n', '1', '-w', '3000', 'example.net']

    def test_linux_timeout_stays_in_seconds(self, ping_cmd):
        """Linux ping -W is in seconds, so the value is passed through."""
        assert ping_cmd('LINUX') == ['ping', '-c', '1', '-W', '3', 'example.net']

    def test_macos_timeout_stays_in_seconds(self, ping_cmd):
        """macOS and BSD ping -t is in seconds, so the value is passed through."""
        assert ping_cmd('MACOS') == ['ping', '-c', '1', '-t', '3', 'example.net']

    @pytest.fixture
    def ping_call(self, scanner, monkeypatch):
        """Return the (command, check_call keyword arguments) for a resolved address."""

        def build(platform, ip, timeout=3):
            recorded = {}

            def fake_check_call(cmd, **kwargs):
                recorded['cmd'] = cmd
                recorded['kwargs'] = kwargs
                return 0

            for name in ('WINDOWS', 'MACOS', 'BSD'):
                monkeypatch.setattr(ports_mod, name, name == platform)
            monkeypatch.setattr(ports_mod.subprocess, 'check_call', fake_check_call)
            monkeypatch.setattr(ThreadScanner, '_resolv_name', lambda self, host: ip)
            scanner._port_scan_icmp({'host': 'example.net', 'port': 0, 'timeout': timeout})
            return recorded['cmd'], recorded['kwargs']

        return build

    def test_macos_ipv6_address_uses_ping6(self, ping_call):
        """Check that an IPv6 address is pinged with ping6 on macOS."""
        # macOS ping only knows IPv4 ('cannot resolve ::1: Unknown host'). ping6 has
        # no timeout option there (-t is a node information query), so the timeout
        # is put on the process instead.
        cmd, kwargs = ping_call('MACOS', '2001:db8::1')
        assert cmd == ['ping6', '-c', '1', '2001:db8::1']
        assert kwargs.get('timeout') == 3

    def test_macos_ipv4_address_still_uses_ping(self, ping_call):
        """IPv4 addresses on macOS keep the plain ping command and its -t timeout."""
        cmd, kwargs = ping_call('MACOS', '192.0.2.1')
        assert cmd == ['ping', '-c', '1', '-t', '3', '192.0.2.1']
        assert kwargs.get('timeout') is None

    def test_linux_ipv6_address_keeps_ping(self, ping_call):
        """Linux ping handles IPv6 addresses itself."""
        cmd, kwargs = ping_call('LINUX', '2001:db8::1')
        assert cmd == ['ping', '-c', '1', '-W', '3', '2001:db8::1']
        assert kwargs.get('timeout') is None

    def test_ping6_timeout_marks_the_host_offline(self, scanner, monkeypatch):
        """A ping6 killed by the process timeout means no reply, so the host is offline."""

        def fake_check_call(cmd, **kwargs):
            raise ports_mod.subprocess.TimeoutExpired(cmd, kwargs.get('timeout'))

        for name in ('WINDOWS', 'MACOS', 'BSD'):
            monkeypatch.setattr(ports_mod, name, name == 'MACOS')
        monkeypatch.setattr(ports_mod.subprocess, 'check_call', fake_check_call)
        monkeypatch.setattr(ThreadScanner, '_resolv_name', lambda self, host: '2001:db8::1')
        scanner.plugin_name = 'ports'
        port = {'host': 'example.net', 'port': 0, 'timeout': 3, 'status': None}
        scanner._port_scan_icmp(port)
        assert port['status'] is False

    def test_timeout_is_not_sent_through_the_name_resolver(self, scanner, monkeypatch):
        """The timeout is a number of seconds, not a hostname to look up."""
        resolved = []

        for name in ('WINDOWS', 'MACOS', 'BSD'):
            monkeypatch.setattr(ports_mod, name, False)
        monkeypatch.setattr(ports_mod.subprocess, 'check_call', lambda cmd, **kwargs: 0)
        monkeypatch.setattr(ThreadScanner, '_resolv_name', lambda self, host: resolved.append(host) or host)
        scanner._port_scan_icmp({'host': 'example.net', 'port': 0, 'timeout': 3})
        assert resolved == ['example.net']


class TestWindowsPingReply:
    """Windows ping exits with 0 for any ICMP answer, even an error sent by another host."""

    @pytest.fixture
    def scan(self, scanner, monkeypatch):
        """Return the status of an address for which the Windows ping exits with 0."""

        def run(ip, output):
            for name in ('WINDOWS', 'MACOS', 'BSD'):
                monkeypatch.setattr(ports_mod, name, name == 'WINDOWS')
            monkeypatch.setattr(ports_mod.subprocess, 'check_call', lambda cmd, **kwargs: 0)
            monkeypatch.setattr(ports_mod.subprocess, 'check_output', lambda cmd, **kwargs: output)
            port = {'host': ip, 'port': 0, 'timeout': 3, 'status': None}
            monkeypatch.setattr(ThreadScanner, '_resolv_name', lambda self, host: host)
            scanner._port_scan_icmp(port)
            return port['status']

        return run

    @pytest.mark.parametrize('output', [WINDOWS_UNREACHABLE, WINDOWS_TTL_EXPIRED])
    def test_an_icmp_error_is_reported_offline(self, scan, output):
        """The host did not answer: the error comes from this machine or from a router."""
        assert scan('192.0.2.1', output) is False

    @pytest.mark.parametrize('ip, output', [('192.0.2.1', WINDOWS_REPLY), ('2001:db8::1', WINDOWS_IPV6_REPLY)])
    def test_a_reply_is_reported_online(self, scan, ip, output):
        """A reply has a round-trip time. Windows ping does not print the TTL of an IPv6 one."""
        assert isinstance(scan(ip, output), float)


class TestUnknownDefaultGateway:
    """The default gateway has no host when it can not be found (always the case out of Linux)."""

    @pytest.mark.parametrize('platform', ['LINUX', 'MACOS', 'WINDOWS'])
    def test_the_other_ports_are_scanned(self, platform, monkeypatch):
        """The gateway is the first of the list: it must not stop the scan of the next ones."""
        pinged = []

        for name in ('WINDOWS', 'MACOS', 'BSD'):
            monkeypatch.setattr(ports_mod, name, name == platform)
        monkeypatch.setattr(ports_mod.subprocess, 'check_call', lambda cmd, **kwargs: pinged.append(cmd[-1]) or 0)
        monkeypatch.setattr(
            ports_mod.subprocess, 'check_output', lambda cmd, **kwargs: pinged.append(cmd[-1]) or WINDOWS_REPLY
        )
        monkeypatch.setattr(ports_mod.time, 'sleep', lambda seconds: None)
        gateway = {'indice': 'port_0', 'host': None, 'port': 0, 'timeout': 3, 'status': None}
        port = {'indice': 'port_1', 'host': '192.0.2.1', 'port': 0, 'timeout': 3, 'status': None}
        ThreadScanner([gateway, port], {}).run()
        assert pinged == ['192.0.2.1']
        assert gateway['status'] is None
        assert port['status'] is not None


class TestTcpScanSocket:
    """Test that a TCP scan configures its own socket and cleans up after itself."""

    @pytest.fixture
    def tcp_port(self):
        """Return a port entry pointing at the discard port, which nothing listens on."""
        return {'host': '127.0.0.1', 'port': 9, 'timeout': 3, 'status': None, 'indice': 'port_0'}

    def test_the_timeout_is_set_on_the_scanning_socket(self, scanner, tcp_port, monkeypatch):
        """The scan must configure the socket it actually uses."""
        seen = {}
        real_socket = socket.socket

        def spy(*args, **kwargs):
            sock = real_socket(*args, **kwargs)
            seen['sock'] = sock
            return sock

        monkeypatch.setattr(ports_mod.socket, 'socket', spy)
        monkeypatch.setattr(ThreadScanner, '_resolv_name', lambda self, host: host)
        scanner._port_scan_tcp(tcp_port)

        assert seen['sock'].gettimeout() == 3

    def test_scanning_does_not_change_the_process_wide_default_timeout(self, scanner, tcp_port, monkeypatch):
        """A port scan must not reconfigure sockets it does not own.

        socket.setdefaulttimeout() applies to every socket created afterwards
        in the process -- exporters, anything that does not set a timeout of
        its own -- and nothing here ever restored it.
        """
        monkeypatch.setattr(ThreadScanner, '_resolv_name', lambda self, host: host)
        # Pin the starting point. The default is process-wide, so an earlier
        # scan in the same session would otherwise have already set it and this
        # test would pass against the very state it exists to forbid.
        previous = socket.getdefaulttimeout()
        socket.setdefaulttimeout(None)
        try:
            scanner._port_scan_tcp(tcp_port)

            assert socket.getdefaulttimeout() is None
            unrelated = socket.socket()
            try:
                assert unrelated.gettimeout() is None
            finally:
                unrelated.close()
        finally:
            socket.setdefaulttimeout(previous)

    def test_a_socket_that_cannot_be_created_is_reported_not_raised(self, scanner, tcp_port, monkeypatch):
        """A failed socket creation must not escape as an UnboundLocalError."""

        def refuse(*args, **kwargs):
            raise OSError("no file descriptors available")

        monkeypatch.setattr(ports_mod.socket, 'socket', refuse)
        monkeypatch.setattr(ThreadScanner, '_resolv_name', lambda self, host: host)
        # Set by ThreadScanner.__init__; the fixture skips it, and the failure
        # path logs with it.
        scanner.plugin_name = 'ports'

        assert scanner._port_scan_tcp(tcp_port) is None

    @pytest.mark.parametrize('previous_status', [None, 0.012])
    def test_a_name_that_does_not_resolve_is_reported_offline(self, scanner, tcp_port, monkeypatch, previous_status):
        """The entry must not stay 'Scanning', nor keep the last round-trip time."""

        def no_address(*args, **kwargs):
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

        monkeypatch.setattr(ports_mod.socket, 'gethostbyname', no_address)
        monkeypatch.setattr(ports_mod.socket, 'getaddrinfo', no_address)
        monkeypatch.setattr(ports_mod.socket.socket, 'connect_ex', no_address)
        scanner.plugin_name = 'ports'
        tcp_port.update(host='no-such-host.invalid', status=previous_status)
        scanner._port_scan_tcp(tcp_port)

        assert tcp_port['status'] is False

    def test_a_closed_port_is_still_reported_offline(self, scanner, tcp_port, monkeypatch):
        """The scan result itself must be unchanged by how the timeout is set."""
        monkeypatch.setattr(ThreadScanner, '_resolv_name', lambda self, host: host)
        scanner._port_scan_tcp(tcp_port)

        assert tcp_port['status'] is False


def _ipv6_loopback_listener():
    """Return a listening socket on [::1], or None if IPv6 is not available."""
    if not socket.has_ipv6:
        return None
    try:
        listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        listener.bind(('::1', 0))
        listener.listen(1)
    except OSError:
        return None
    return listener


class TestTcpScanIpv6:
    """Test that a TCP scan also works for IPv6 hosts."""

    @pytest.fixture
    def listener(self):
        """Return a socket listening on [::1], or skip without IPv6."""
        listener = _ipv6_loopback_listener()
        if listener is None:
            pytest.skip("IPv6 loopback is not available")
        yield listener
        listener.close()

    def test_an_open_ipv6_port_is_reported_online(self, scanner, listener):
        """An IPv6 address must not stay 'Scanning' forever."""
        scanner.plugin_name = 'ports'
        entry = {'host': '::1', 'port': listener.getsockname()[1], 'timeout': 3, 'status': None, 'indice': 'port_1'}

        assert scanner._port_scan_tcp(entry) == 0
        assert entry['status'] is not False
        assert isinstance(entry['status'], float)

    def test_a_closed_ipv6_port_is_reported_offline(self, scanner, listener):
        """A closed port on an IPv6 host is offline, not unknown."""
        scanner.plugin_name = 'ports'
        port = listener.getsockname()[1]
        listener.close()
        entry = {'host': '::1', 'port': port, 'timeout': 3, 'status': None, 'indice': 'port_1'}

        scanner._port_scan_tcp(entry)

        assert entry['status'] is False

    def test_a_name_with_only_an_ipv6_address_is_resolved(self, scanner, monkeypatch):
        """gethostbyname() is IPv4-only; an AAAA-only name must still resolve."""

        def no_ipv4(hostname):
            raise socket.gaierror(socket.EAI_NONAME, "no IPv4 address")

        def ipv6_only(hostname, port, family=0, type=0, *args):
            assert family == socket.AF_INET6
            return [(socket.AF_INET6, socket.SOCK_STREAM, 6, '', ('2001:db8::17', 0, 0, 0))]

        monkeypatch.setattr(ports_mod.socket, 'gethostbyname', no_ipv4)
        monkeypatch.setattr(ports_mod.socket, 'getaddrinfo', ipv6_only)
        scanner.plugin_name = 'ports'

        assert scanner._resolv_name('v6only.example.net') == '2001:db8::17'

    def test_an_ipv4_name_still_resolves_to_ipv4(self, scanner, monkeypatch):
        """The IPv6 fallback must not change names that have an IPv4 address."""
        monkeypatch.setattr(ports_mod.socket, 'gethostbyname', lambda hostname: '192.0.2.10')
        scanner.plugin_name = 'ports'

        assert scanner._resolv_name('dual.example.net') == '192.0.2.10'
