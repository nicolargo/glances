#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — QuestDB export module.

QuestDB ingests the InfluxDB Line Protocol over HTTP and creates the table
and any missing column on the first write, so no schema has to be declared
beforehand. The measurement shape is the one produced by
`GlancesExportBase.normalize_for_influxdb()`, shared with the three InfluxDB
exporters; only the serialisation and the write call live here.

The lines are sent with `requests`, already a Glances dependency: no extra
client library is needed.
"""

from __future__ import annotations

import re
import sys
import time
from platform import node
from typing import TYPE_CHECKING, Any

from glances.exports.export_base import GlancesExportBase
from glances.logger import logger

if TYPE_CHECKING:
    import argparse

    from glances.config import GlancesConfig

# QuestDB refuses a table or column name holding any of `?.,'"\/:)(+-*%~`
# or a non-printable character. Names drawn from monitored data (a mount
# point, an interface) are reduced to a set that is always accepted.
_UNSAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_]")
# In a tag value, these three end the value; a line break ends the line.
_TAG_ESCAPE_RE = re.compile(r"([,= ])")
_LINE_BREAK_RE = re.compile(r"[\r\n]+")


def normalize_name(name: str) -> str:
    """A QuestDB table or column name: `[A-Za-z0-9_]` only, anything else as `_`."""
    return _UNSAFE_NAME_RE.sub("_", name)


def _tag_value(value: Any) -> str:
    text = _LINE_BREAK_RE.sub(" ", str(value)).replace("\\", "\\\\")
    return _TAG_ESCAPE_RE.sub(r"\\\1", text)


def _field_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(float(value))
    text = _LINE_BREAK_RE.sub(" ", str(value)).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def to_line(measurement: dict[str, Any], timestamp: int) -> str | None:
    """One InfluxDB Line Protocol line, or None when no field is left to send."""
    fields = ",".join(
        f"{normalize_name(k)}={_field_value(v)}"
        for k, v in measurement["fields"].items()
        # NaN and the infinities have no line protocol form.
        if not (isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))))
    )
    if not fields:
        return None
    tags = "".join(
        f",{normalize_name(k)}={_tag_value(v)}"
        for k, v in measurement["tags"].items()
        # An empty tag value is a syntax error for the whole line.
        if str(v) != ""
    )
    return f"{normalize_name(measurement['measurement'])}{tags} {fields} {timestamp}"


class Export(GlancesExportBase):
    """Write Glances stats to a QuestDB server."""

    export_name = "questdb"

    def __init__(self, config: GlancesConfig, args: argparse.Namespace | None = None) -> None:
        super().__init__(config, args)

        # Optional keys. Assigned BEFORE load_conf(): an absent optional key
        # leaves the value below in place (it is not reset to None).
        self.protocol: str = "http"
        self.user: str | None = None
        self.password: str | None = None
        self.token: str | None = None
        self.prefix: str | None = None
        self.tags: str | None = None

        if not self.load_conf(
            "questdb",
            mandatories=("host", "port"),
            options=("protocol", "user", "password", "token", "prefix", "tags"),
        ):
            logger.critical("Missing questdb config")
            sys.exit(2)

        # ssl_verify: a boolean, or the path to a CA bundle (Requests' `verify`).
        try:
            self.ssl_verify: bool | str = self.config.get_bool_value("questdb", "ssl_verify")
        except ValueError:
            self.ssl_verify = self.config.get_value("questdb", "ssl_verify")

        # The hostname is always added as a tag.
        self.hostname: str = node().split(".")[0]

        self.url = f"{self.protocol.lower()}://{self.host}:{self.port}/write"
        self.session = self.init()

    def init(self) -> Any:
        """Open the HTTP session and check that the server answers."""
        import requests

        session = requests.Session()
        session.verify = self.ssl_verify
        if self.token:
            session.headers["Authorization"] = f"Bearer {self.token}"
        elif self.user is not None and self.password is not None:
            session.auth = (self.user, self.password)

        try:
            # An empty write is accepted and touches no table.
            response = session.post(self.url, params={"precision": "s"}, data=b"", timeout=5)
            response.raise_for_status()
        except Exception as e:
            logger.critical("Cannot connect to the QuestDB server %s (%s)", self.url, self._redact(e))
            sys.exit(2)

        logger.info("Stats will be exported to QuestDB server: %s", self.url)
        return session

    def export(self, name: str, columns: list[str], points: list[Any]) -> None:
        """Write one plugin's measurements."""
        if self.prefix is not None:
            name = self.prefix + "." + name
        if not points:
            logger.debug("Cannot export empty %s stats to QuestDB", name)
            return
        now = int(time.time())
        lines = [
            line
            for line in (to_line(m, now) for m in self.normalize_for_influxdb(name, columns, points))
            if line is not None
        ]
        if not lines:
            return
        try:
            response = self.session.post(
                self.url,
                params={"precision": "s"},
                data=("\n".join(lines) + "\n").encode("utf-8"),
                timeout=5,
            )
            response.raise_for_status()
        except Exception as e:
            # Warning, not error: a momentary outage must not read as a bug (#1561).
            logger.warning("Cannot export %s stats to QuestDB (%s)", name, self._redact(e))
        else:
            logger.debug("Export %s stats to QuestDB", name)

    def exit(self) -> None:
        super().exit()
        self.session.close()
