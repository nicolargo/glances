#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — the shipped Grafana dashboards only read exported fields."""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

import pytest

CONF = Path(__file__).parent.parent / "conf"


def _targets(node):
    """Yield (panel title, target) for every query of a dashboard."""
    if isinstance(node, dict):
        for target in node.get("targets", []):
            yield node.get("title"), target
        for value in node.values():
            yield from _targets(value)
    elif isinstance(node, list):
        for value in node:
            yield from _targets(value)


def _fields_read(target):
    """Return (plugin name, fields) read by a Flux, raw InfluxQL or query-builder target."""
    query = target.get("query", "")
    if query.startswith("from("):
        return re.search(r'_measurement == "(\w+)"', query)[1], re.findall(r'_field == "(\w+)"', query)
    if target.get("rawQuery"):
        return re.search(r'FROM "(\w+)"', query)[1], re.findall(r'mean\("(\w+)"\)', query)
    return target["measurement"], [p["params"][0] for s in target["select"] for p in s if p["type"] == "field"]


@pytest.mark.parametrize("name", ["glances-grafana-flux.json", "glances-grafana-influxql.json"])
def test_dashboard_reads_exported_fields(name):
    dashboard = json.loads((CONF / name).read_text(encoding="utf-8"))
    missing = set()
    for title, target in _targets(dashboard):
        if "measurement" not in target:
            continue
        plugin, fields = _fields_read(target)
        assert fields, f"no field found in the query of {title!r}"
        schema = importlib.import_module(f"glances.plugins.{plugin}.model").PluginModel.fields_description
        missing |= {f"{title}: {plugin}.{f}" for f in fields if not schema.get(f, {}).get("exportable", f in schema)}
    assert not missing


def test_sensor_panels_select_exported_types():
    from glances.plugins.sensors.model import _FAN_SPEED, _TEMP_CORE

    dashboard = json.loads((CONF / "glances-grafana-influxql.json").read_text(encoding="utf-8"))
    types = {tag["value"] for _, t in _targets(dashboard) for tag in t.get("tags", []) if tag["key"] == "type"}
    assert types == {f"/^{_TEMP_CORE}$/", f"/^{_FAN_SPEED}$/"}
