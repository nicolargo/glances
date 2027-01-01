#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — RabbitMQ export module (P3-3, wave B).

Ported from the v4 module of this exporter: same `[rabbitmq]` section, one
message per plugin and tick on the default exchange, routed to `queue`, whose
body is the v4 text line `hostname=<h>, name=<plugin>, dateinfo=<UTC ISO>,
<column>=<value>, ...` (numbers only). `pika` is imported when the exporter
starts, so this module stays importable without it.
"""

from __future__ import annotations

import datetime
import socket
import sys
from numbers import Number
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from glances.exports.export_base import GlancesExportBase, url_host
from glances.logger import logger

if TYPE_CHECKING:
    import argparse

    from glances.config import GlancesConfig
    from glances.plugins.plugin.base import GlancesPluginBase


class Export(GlancesExportBase):
    """Send Glances stats to a RabbitMQ queue."""

    export_name = "rabbitmq"

    def __init__(self, config: GlancesConfig, args: argparse.Namespace | None = None) -> None:
        super().__init__(config, args)
        self.user: str | None = None
        self.password: str | None = None
        self.queue: str | None = None
        self.protocol: str | None = None
        if not self.load_conf(
            "rabbitmq", mandatories=("host", "port", "user", "password", "queue"), options=("protocol",)
        ):
            logger.critical("Missing rabbitmq config")
            sys.exit(2)
        # Only amqp and amqps are supported; anything else falls back to amqp (v4).
        self.protocol = "amqps" if (self.protocol or "").lower() == "amqps" else "amqp"
        self.hostname = socket.gethostname()
        self.connection: Any = None
        self._unreachable = False
        self.client = self.init()

    def init(self) -> Any:
        try:
            import pika
        except ImportError as e:
            logger.critical("Export rabbitmq needs the pika library (%s)", e)
            sys.exit(2)
        try:
            # The URL carries the password: it is never logged. Percent-encoded,
            # as CouchDB does: a `@ / # ? %` in it was read as URL syntax (audit R-6).
            user, password = quote(self.user, safe=""), quote(self.password, safe="")
            host = url_host(self.host)
            self._parameters = pika.URLParameters(f"{self.protocol}://{user}:{password}@{host}:{self.port}/")
            self._connection_class = pika.BlockingConnection
            channel = self._connect()
        except Exception as e:
            logger.critical("Connection to the RabbitMQ server %s:%s failed (%s)", self.host, self.port, e)
            sys.exit(2)
        logger.info("Stats will be exported to the RabbitMQ server %s:%s", self.host, self.port)
        return channel

    def _connect(self) -> Any:
        self.connection = self._connection_class(self._parameters)
        return self.connection.channel()

    def _close(self) -> None:
        try:
            self.connection.close()
        except Exception as e:
            # pika raises when the connection is already closed
            logger.debug("Cannot close the RabbitMQ connection (%s)", e)

    def _publish(self, data: str) -> None:
        self.client.basic_publish(exchange="", routing_key=self.queue, body=data)

    def update(self, plugins: list[GlancesPluginBase]) -> None:
        # A server that is down is tried once per cycle, not once per plugin.
        self._unreachable = False
        super().update(plugins)

    def export(self, name: str, columns: list[str], points: list[Any]) -> None:
        if self._unreachable:
            return
        # Naive UTC, as v4's datetime.utcnow() (deprecated) produced: no "+00:00".
        dateinfo = datetime.datetime.now(datetime.UTC).replace(tzinfo=None).isoformat()
        data = f"hostname={self.hostname}, name={name}, dateinfo={dateinfo}"
        for column, value in zip(columns, points):
            if isinstance(value, Number):
                data += f", {column}={value}"
        try:
            try:
                self._publish(data)
            except Exception as e:
                # The server restarted, or closed a connection idle for too long
                logger.debug("RabbitMQ connection lost (%s), reconnect", e)
                self._close()
                self._unreachable = True
                self.client = self._connect()
                self._unreachable = False
                self._publish(data)
        except Exception as e:
            logger.warning("Cannot export %s stats to RabbitMQ (%s)", name, e)
        else:
            logger.debug("Export %s stats to RabbitMQ", name)

    def exit(self) -> None:
        # The barrier first (see the base class), then the connection (v4 left it open).
        super().exit()
        self._close()
