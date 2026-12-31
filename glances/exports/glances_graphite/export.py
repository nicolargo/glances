#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — Graphite export module (P3-3, wave A).

Ported from the v4 module of this exporter: same `[graphite]` section, same
metric names (`<prefix>.<system_name>.<plugin>.<field>`, lowercased, spaces
as `_`), numbers only. `graphitesend` is imported when the exporter starts,
so this module stays importable without it.
"""

from __future__ import annotations

import re
import sys
import time
from numbers import Number
from typing import TYPE_CHECKING, Any

from glances.exports.export_base import GlancesExportBase
from glances.logger import logger

if TYPE_CHECKING:
    import argparse

    from glances.config import GlancesConfig
    from glances.plugins.plugin.base import GlancesPluginBase


# The plaintext protocol is one `<path> <value> <timestamp>\n` per metric: a
# name drawn from monitored data (a mount point, a process name) must not
# carry a space or a newline, or it writes a second metric (audit B-20).
_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_.-]")


def normalize(name: str) -> str:
    """A Graphite metric path: `[A-Za-z0-9_.-]` only, anything else as `_` (v4 did spaces)."""
    return _UNSAFE_RE.sub("_", name)


class Export(GlancesExportBase):
    """Send Glances stats to a Graphite (carbon) server."""

    export_name = "graphite"

    def __init__(self, config: GlancesConfig, args: argparse.Namespace | None = None) -> None:
        super().__init__(config, args)
        self.prefix: str | None = None
        self.system_name: str | None = None
        if not self.load_conf("graphite", mandatories=("host", "port"), options=("prefix", "system_name")):
            logger.critical("Missing graphite config")
            sys.exit(2)
        self.prefix = self.prefix or "glances"
        self.port = int(self.port)
        self._connection_lost = False
        self._never_connected = False
        self._next_try = 0.0
        self.client = self.init()

    def init(self) -> Any:
        try:
            from graphitesend import GraphiteClient
        except ImportError as e:
            logger.critical("Export graphite needs the graphitesend library (%s)", e)
            sys.exit(2)
        options: dict[str, Any] = {"prefix": self.prefix, "lowercase_metric_names": True, "connect_on_create": False}
        if self.system_name is not None:
            options["system_name"] = self.system_name
        client = GraphiteClient(graphite_server=self.host, graphite_port=self.port, **options)
        try:
            client.connect()
        except Exception as e:
            # Not fatal: update() tries again.
            logger.error("Cannot write to the Graphite server %s:%s (%s)", self.host, self.port, e)
            self._connection_lost = self._never_connected = True
            return client
        logger.info("Stats will be exported to the Graphite server %s:%s", self.host, self.port)
        return client

    def update(self, plugins: list[GlancesPluginBase]) -> None:
        # At most one try per cycle: graphitesend's own `autoreconnect` sleeps between its tries.
        if self._connection_lost:
            start = time.monotonic()
            if start < self._next_try:
                return
            try:
                self.client.reconnect()
            except Exception as e:
                logger.warning("Cannot reconnect to the Graphite server %s:%s (%s)", self.host, self.port, e)
                if self._never_connected:
                    # A wrong address can time out at every try, and the other exporters wait for it:
                    # leave them ten times as long. A refused connection takes 0 s: next cycle.
                    end = time.monotonic()
                    self._next_try = end + 10 * int(end - start)
                return
            self._connection_lost = self._never_connected = False
            logger.info("Reconnected to the Graphite server %s:%s", self.host, self.port)
        super().update(plugins)

    def export(self, name: str, columns: list[str], points: list[Any]) -> None:
        if self._connection_lost:
            return
        metrics = {
            normalize(f"{name}.{column}"): value
            for column, value in zip(columns, points)
            if isinstance(value, Number) and not isinstance(value, bool)
        }
        try:
            self.client.send_dict(metrics)
        except Exception as e:
            logger.warning("Cannot export %s stats to Graphite (%s)", name, e)
            self._connection_lost = True
        else:
            logger.debug("Export %s stats to Graphite", name)
