#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2027 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""The IPv4 default gateway on Windows, read from the routing table of the system."""

import ctypes
import socket
from ctypes import c_ubyte, c_uint32
from operator import attrgetter

NO_ERROR = 0
ERROR_INSUFFICIENT_BUFFER = 122
# The next hop of such a route is a gateway, not the destination itself
MIB_IPROUTE_TYPE_INDIRECT = 4


class IpForwardRow(ctypes.Structure):
    """MIB_IPFORWARDROW. The addresses are in network byte order."""

    _fields_ = [
        ('ForwardDest', c_ubyte * 4),
        ('ForwardMask', c_ubyte * 4),
        ('ForwardPolicy', c_uint32),
        ('ForwardNextHop', c_ubyte * 4),
        ('ForwardIfIndex', c_uint32),
        ('ForwardType', c_uint32),
        ('ForwardProto', c_uint32),
        ('ForwardAge', c_uint32),
        ('ForwardNextHopAS', c_uint32),
        # Since Windows Vista, the metric of the interface is part of it
        ('ForwardMetric1', c_uint32),
        ('ForwardMetric2', c_uint32),
        ('ForwardMetric3', c_uint32),
        ('ForwardMetric4', c_uint32),
        ('ForwardMetric5', c_uint32),
    ]


def get_ipv4_routes():
    """Return the IPv4 routing table as a list of IpForwardRow."""
    get_ip_forward_table = ctypes.windll.iphlpapi.GetIpForwardTable
    size = c_uint32(0)
    table = None
    # The table may grow between two calls
    while (ret := get_ip_forward_table(table, ctypes.byref(size), False)) == ERROR_INSUFFICIENT_BUFFER:
        table = ctypes.create_string_buffer(size.value)
    if ret != NO_ERROR or table is None:
        return []
    number = c_uint32.from_buffer(table).value
    return list((IpForwardRow * number).from_buffer(table, ctypes.sizeof(c_uint32)))


def get_default_gateway():
    """Return the gateway of the default route that Windows prefers, None if there is none."""
    gateways = [
        route
        for route in get_ipv4_routes()
        # The mask tells the default route (/0) from a VPN route for half of the addresses
        if not any(route.ForwardDest)
        and not any(route.ForwardMask)
        and any(route.ForwardNextHop)
        and route.ForwardType == MIB_IPROUTE_TYPE_INDIRECT
    ]
    if not gateways:
        return None
    return socket.inet_ntoa(bytes(min(gateways, key=attrgetter('ForwardMetric1')).ForwardNextHop))
