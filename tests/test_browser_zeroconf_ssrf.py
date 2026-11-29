#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Central Browser: a Zeroconf announcement must not steer the poller (GHSA-jrpw-qg6j-vqv3).

1. An announced loopback, link-local or reserved address is not added.
2. The REST poller does not follow a redirect from a discovered server. A
   static `[serverlist]` entry still does: the user chose it, and a reverse
   proxy in front of it may redirect.
"""

import http.server
import json
import socket
import threading

import pytest

from glances.servers_list import GlancesServersList
from glances.servers_list_dynamic import GlancesAutoDiscoverListener, zeroconf_type

# ---------------------------------------------------------------- announcements


class _Info:
    def __init__(self, ip):
        self.addresses = [socket.inet_aton(ip)]
        self.parsed_addresses = [ip]
        self.port = 61208
        self.properties = {b'protocol': b'rest'}


class _Zeroconf:
    def __init__(self, ip):
        self._ip = ip

    def get_service_info(self, srv_type, srv_name):
        return _Info(self._ip)


@pytest.mark.parametrize(
    ('ip', 'added'),
    [
        ('127.0.0.1', False),
        ('169.254.169.254', False),
        ('0.0.0.0', False),
        ('255.255.255.255', False),
        ('224.0.0.251', False),
        ('240.0.0.1', False),
        ('192.168.1.10', True),
        ('10.0.0.5', True),
    ],
)
def test_an_announcement_is_added_only_for_a_routable_address(ip, added):
    listener = GlancesAutoDiscoverListener()
    listener.add_service(_Zeroconf(ip), zeroconf_type, f'host:61208.{zeroconf_type}')
    assert [s['ip'] for s in listener.get_servers_list()] == ([ip] if added else [])


# -------------------------------------------------------------------- redirects


@pytest.fixture
def redirecting_server():
    """`internal` stands for a service the attacker cannot reach; `attacker`
    answers `/api/4/status` itself and redirects everything else there (302).
    Yields `(attacker_port, internal_hits)`."""
    hits = []

    class Internal(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            body = json.dumps({'total': 'INTERNAL-ONLY', 'decoration': 'DEFAULT'}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    internal = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Internal)

    class Attacker(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == '/api/4/status':
                self.send_response(200)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self.send_response(302)
            self.send_header('Location', f'http://127.0.0.1:{internal.server_port}{self.path}')
            self.send_header('Content-Length', '0')
            self.end_headers()

        def log_message(self, *args):
            pass

    attacker = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Attacker)
    for s in (internal, attacker):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        yield attacker.server_port, hits
    finally:
        for s in (internal, attacker):
            s.shutdown()
            s.server_close()


@pytest.mark.parametrize(('server_type', 'reached'), [('DYNAMIC', False), ('STATIC', True)])
def test_only_a_static_server_may_redirect_the_rest_poller(redirecting_server, server_type, reached):
    port, hits = redirecting_server
    servers = GlancesServersList.__new__(GlancesServersList)
    servers._columns = [{'plugin': 'cpu', 'field': 'total'}]
    server = {'type': server_type, 'status': 'UNKNOWN'}
    servers._GlancesServersList__update_stats_rest(f'http://127.0.0.1:{port}/api/4', server)
    assert server['status'] == 'ONLINE'
    assert bool(hits) is reached
    assert ('cpu_total' in server) is reached
    if reached:
        assert server['cpu_total'] == 'INTERNAL-ONLY'
        assert server['cpu_total_decoration'] == 'DEFAULT'
