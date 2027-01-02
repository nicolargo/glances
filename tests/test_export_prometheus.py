#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — unit tests for the Prometheus export module.

`prometheus_client` is mocked: these tests assert on metric names, labels
and values, not on a live HTTP endpoint.
"""

from __future__ import annotations

import sys
import types

import pytest

from glances.config import GlancesConfig
from glances.plugins.plugin.base import GlancesPluginBase
from glances.stats_store import StatsStore


class FakeGauge:
    """Stand-in for prometheus_client.Gauge."""

    def __init__(self, name, doc, labelnames=()):
        self.name = name
        self.labelnames = list(labelnames)
        self.values: list[float] = []
        self.last_labels: dict | None = None

    def labels(self, **kwargs):
        self.last_labels = kwargs
        return self

    def set(self, value):
        self.values.append(value)


class FakeRegistry:
    """Stand-in for prometheus_client.REGISTRY."""

    def __init__(self):
        self.registered: set[FakeGauge] = set()
        self.unregistered: list[FakeGauge] = []

    def register(self, gauge):
        self.registered.add(gauge)

    def unregister(self, gauge):
        self.registered.remove(gauge)
        self.unregistered.append(gauge)


@pytest.fixture
def prometheus_client(monkeypatch):
    """Install a fake `prometheus_client` module for the duration of a test."""
    created: dict[str, FakeGauge] = {}
    started: list[dict] = []
    registry = FakeRegistry()

    def gauge_factory(name, doc, labelnames=()):
        gauge = FakeGauge(name, doc, labelnames)
        created[name] = gauge
        registry.register(gauge)
        return gauge

    module = types.ModuleType("prometheus_client")
    module.Gauge = gauge_factory
    module.REGISTRY = registry
    module.start_http_server = lambda port, addr: started.append({"port": port, "addr": addr})
    monkeypatch.setitem(sys.modules, "prometheus_client", module)
    module.created = created
    module.started = started
    return module


class FakeScalarPlugin(GlancesPluginBase[dict]):
    plugin_name = "fakescalar"
    IS_COLLECTION = False
    fields_description = {
        "percent": {"description": "p", "unit": "percent"},
        "label": {"description": "l", "unit": "string"},
    }

    async def _grab_stats(self) -> dict:
        return {"percent": 50.0, "label": "not-a-number"}


class FakeRatePlugin(GlancesPluginBase[dict]):
    """A plugin with a rate field: absent from the payload on cycle 0, and
    present with the value None -- never dropped (see `_compute_rates_in_dict`)."""

    plugin_name = "fakerate"
    IS_COLLECTION = False
    fields_description = {
        "total": {"description": "t", "unit": "number"},
        # Grabbed as a raw counter; converted in place to a per-second rate.
        "bytes_recv": {"description": "r", "unit": "bytespers", "rate": True},
    }

    async def _grab_stats(self) -> dict:
        return {"total": 10, "bytes_recv": 4096}


class FakeCollectionPlugin(GlancesPluginBase[list]):
    plugin_name = "fakecollection"
    IS_COLLECTION = True
    fields_description = {
        "name": {"description": "n", "unit": "string", "primary_key": True},
        "rx": {"description": "r", "unit": "bytespers"},
    }

    async def _grab_stats(self) -> list:
        return [{"name": "eth0", "rx": 10}]


def make_config(sections: dict) -> GlancesConfig:
    config = GlancesConfig()
    config._merged = {s: dict(opts) for s, opts in sections.items()}
    return config


PROM_SECTION = {"prometheus": {"host": "127.0.0.1", "port": "9091", "labels": "src:glances"}}


def test_prometheus_starts_the_http_server(prometheus_client):
    from glances.exports.glances_prometheus.export import Export

    Export(make_config(PROM_SECTION), args=None)

    assert prometheus_client.started == [{"port": 9091, "addr": "127.0.0.1"}]


def test_prometheus_exits_when_the_section_is_missing(prometheus_client):
    from glances.exports.glances_prometheus.export import Export

    with pytest.raises(SystemExit) as excinfo:
        Export(make_config({}), args=None)
    assert excinfo.value.code == 2


def test_prometheus_exits_when_a_mandatory_key_is_missing(prometheus_client):
    """v4 continued with `labels = None` and fell back to a default; v5's
    load_conf() is fatal instead, which is why the v5 module has no fallback."""
    from glances.exports.glances_prometheus.export import Export

    sections = {"prometheus": {"host": "127.0.0.1", "port": "9091"}}
    with pytest.raises(SystemExit) as excinfo:
        Export(make_config(sections), args=None)
    assert excinfo.value.code == 2


def test_prometheus_exits_when_the_server_cannot_start(prometheus_client):
    def boom(port, addr):
        raise OSError("address already in use")

    prometheus_client.start_http_server = boom
    from glances.exports.glances_prometheus.export import Export

    with pytest.raises(SystemExit) as excinfo:
        Export(make_config(PROM_SECTION), args=None)
    assert excinfo.value.code == 2


async def test_prometheus_metric_name_and_value(prometheus_client):
    from glances.exports.glances_prometheus.export import Export

    store = StatsStore()
    config = make_config(PROM_SECTION)
    plugin = FakeScalarPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    exporter.update([plugin])

    assert "glances_fakescalar_percent" in prometheus_client.created
    assert prometheus_client.created["glances_fakescalar_percent"].values == [50.0]


async def test_prometheus_skips_non_numeric_fields(prometheus_client):
    from glances.exports.glances_prometheus.export import Export

    store = StatsStore()
    config = make_config(PROM_SECTION)
    plugin = FakeScalarPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    exporter.update([plugin])

    assert "glances_fakescalar_label" not in prometheus_client.created


async def test_prometheus_skips_a_rate_field_still_at_none(prometheus_client):
    """On cycle 0 a rate field is present with the value None. `None` is not a
    Number, so it must be filtered out rather than crash `float()`."""
    from glances.exports.glances_prometheus.export import Export

    store = StatsStore()
    config = make_config(PROM_SECTION)
    plugin = FakeRatePlugin(store, config)
    await plugin.update()

    assert "bytes_recv" in plugin.get_export()
    assert plugin.get_export()["bytes_recv"] is None

    exporter = Export(config, args=None)
    exporter.update([plugin])

    assert "glances_fakerate_total" in prometheus_client.created
    assert "glances_fakerate_bytes_recv" not in prometheus_client.created


async def test_prometheus_turns_the_primary_key_into_a_label(prometheus_client):
    from glances.exports.glances_prometheus.export import Export

    store = StatsStore()
    config = make_config(PROM_SECTION)
    plugin = FakeCollectionPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    exporter.update([plugin])

    gauge = prometheus_client.created["glances_fakecollection_rx"]
    assert gauge.last_labels == {"src": "glances", "name": "eth0"}
    assert gauge.values == [10.0]


async def test_prometheus_reuses_the_same_gauge_across_cycles(prometheus_client):
    """prometheus_client raises when the same metric name is registered twice."""
    from glances.exports.glances_prometheus.export import Export

    store = StatsStore()
    config = make_config(PROM_SECTION)
    plugin = FakeScalarPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    exporter.update([plugin])
    first = prometheus_client.created["glances_fakescalar_percent"]
    exporter.update([plugin])

    assert prometheus_client.created["glances_fakescalar_percent"] is first
    assert first.values == [50.0, 50.0]


async def test_prometheus_honours_a_custom_prefix(prometheus_client):
    from glances.exports.glances_prometheus.export import Export

    sections = {"prometheus": dict(PROM_SECTION["prometheus"], prefix="myhost")}
    store = StatsStore()
    config = make_config(sections)
    plugin = FakeScalarPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    exporter.update([plugin])

    assert "myhost_fakescalar_percent" in prometheus_client.created


def test_prometheus_sanitises_characters_forbidden_in_metric_names(prometheus_client):
    from glances.exports.glances_prometheus.export import Export

    exporter = Export(make_config(PROM_SECTION), args=None)
    exporter.keys_name = {"fs": "mnt_point"}
    exporter.export("fs", ["/media/data.percent"], [42.0])

    assert "glances_fs_percent" in prometheus_client.created
    gauge = prometheus_client.created["glances_fs_percent"]
    assert gauge.last_labels == {"src": "glances", "mnt_point": "/media/data"}


def test_prometheus_sanitises_the_backslash_of_a_windows_drive(prometheus_client):
    # The keys of `C:\` in glances.conf are exported too. prometheus_client < 0.22
    # refuses a name with a backslash, which ended the export of the plugin.
    from glances.exports.glances_prometheus.export import Export

    exporter = Export(make_config(PROM_SECTION), args=None)
    exporter.keys_name = {"fs": "mnt_point"}
    exporter.export("fs", ["C:\\.fs_c:\\_percent_careful"], [40.0])

    gauge = prometheus_client.created["glances_fs_fs_c___percent_careful"]
    assert gauge.last_labels == {"src": "glances", "mnt_point": "C:\\"}


def test_prometheus_a_key_holding_dots_is_one_label_value(prometheus_client):
    """A VLAN interface (`eth0.100`) or a mount point with a dot keeps the
    metric name of its plugin and carries its full key as the label value,
    like any other item."""
    from glances.exports.glances_prometheus.export import Export

    exporter = Export(make_config(PROM_SECTION), args=None)
    exporter.keys_name = {"network": "interface_name", "fs": "mnt_point"}
    exporter.export("network", ["eth0.rx", "eth0.100.rx"], [1.0, 2.0])
    exporter.export("fs", ["/mnt/v1.2.percent"], [42.0])

    assert "glances_network_eth0_100_rx" not in prometheus_client.created
    gauge = prometheus_client.created["glances_network_rx"]
    assert gauge.last_labels == {"src": "glances", "interface_name": "eth0.100"}
    assert gauge.values == [1.0, 2.0]

    assert "glances_fs__mnt_v1_2_percent" not in prometheus_client.created
    gauge = prometheus_client.created["glances_fs_percent"]
    assert gauge.last_labels == {"src": "glances", "mnt_point": "/mnt/v1.2"}


async def test_prometheus_the_threshold_of_a_dotted_item_makes_no_item(prometheus_client):
    """The thresholds are merged into every item. The one of `eth0.100` has a
    dot in its name, which made an interface `eth0.network_eth0`."""
    from glances.exports.glances_prometheus.export import Export

    class VlanPlugin(FakeCollectionPlugin):
        async def _grab_stats(self) -> list:
            return [{"name": "eth0", "rx": 1}, {"name": "eth0.100", "rx": 2}]

    config = make_config(PROM_SECTION | {"fakecollection": {"eth0.100_rx_careful": "60"}})
    plugin = VlanPlugin(StatsStore(), config)
    await plugin.update()

    exporter = Export(config, args=None)
    exporter.update([plugin])

    assert {labels[1] for _, labels in exporter._series} == {"eth0", "eth0.100"}
    gauge = prometheus_client.created["glances_fakecollection_fakecollection_eth0_100_rx_careful"]
    assert gauge.values == [60.0, 60.0]


def test_prometheus_a_key_holding_a_comma_is_one_label_value(prometheus_client):
    """Audit B-20: `a,b` appended to the `k:v,k:v` label string made it
    malformed, the gauge was created without label names, and the next item
    of the plugin raised on labels(): the plugin lost its cycle."""
    from glances.exports.glances_prometheus.export import Export

    exporter = Export(make_config(PROM_SECTION), args=None)
    exporter.keys_name = {"containers": "name"}
    exporter.export("containers", ["a,b.cpu_percent", "c.cpu_percent"], [7.0, 8.0])

    gauge = prometheus_client.created["glances_containers_cpu_percent"]
    assert gauge.labelnames == ["src", "name"]
    assert gauge.last_labels == {"src": "glances", "name": "c"}
    assert gauge.values == [7.0, 8.0]


def test_prometheus_a_key_cannot_overwrite_a_configured_label(prometheus_client):
    """Audit B-20: an interface named `eth0,src:spoofed` re-parsed as labels
    replaced the configured `src`."""
    from glances.exports.glances_prometheus.export import Export

    exporter = Export(make_config(PROM_SECTION), args=None)
    exporter.keys_name = {"network": "interface_name"}
    exporter.export("network", ["eth0,src:spoofed.rx"], [1.0])

    gauge = prometheus_client.created["glances_network_rx"]
    assert gauge.last_labels == {"src": "glances", "interface_name": "eth0,src:spoofed"}


def test_prometheus_sets_an_unlabelled_gauge_without_labels_nor_key(prometheus_client):
    """No configured label and a scalar field: the gauge has no label names,
    and calling labels() on it would raise, so the value is set directly."""
    from glances.exports.glances_prometheus.export import Export

    exporter = Export(make_config({"prometheus": dict(PROM_SECTION["prometheus"], labels="")}), args=None)
    exporter.export("cpu", ["total"], [7.0])

    gauge = prometheus_client.created["glances_cpu_total"]
    assert gauge.labelnames == []
    assert gauge.last_labels is None
    assert gauge.values == [7.0]


async def test_prometheus_removes_an_unlabelled_gauge_when_its_field_is_gone(prometheus_client, monkeypatch):
    """A scalar field that disappears or turns non-numeric must not stay exposed."""
    from glances.exports.glances_prometheus.export import Export

    sections = {"prometheus": dict(PROM_SECTION["prometheus"], labels="")}
    config = make_config(sections)
    plugin = FakeScalarPlugin(StatsStore(), config)
    exporter = Export(config, args=None)
    payloads = iter(
        [
            {"percent": 7},
            {},
            {"percent": None},
            {"percent": "N/A"},
            {"percent": 0},
            {"percent": 12},
        ]
    )
    monkeypatch.setattr(plugin, "get_export", lambda: next(payloads))

    exporter.update([plugin])
    first = prometheus_client.created["glances_fakescalar_percent"]
    assert first.values == [7.0]
    assert first in prometheus_client.REGISTRY.registered

    for _ in range(3):
        exporter.update([plugin])
        assert first not in prometheus_client.REGISTRY.registered
        assert "glances_fakescalar_percent" not in exporter._metric_dict
    assert first in prometheus_client.REGISTRY.unregistered

    exporter.update([plugin])
    second = prometheus_client.created["glances_fakescalar_percent"]
    assert second is not first
    assert second.values == [0.0]
    assert second in prometheus_client.REGISTRY.registered

    exporter.update([plugin])
    assert second.values == [0.0, 12.0]

    exporter.update([])
    assert second not in prometheus_client.REGISTRY.registered
    assert second in prometheus_client.REGISTRY.unregistered
    assert "glances_fakescalar_percent" not in exporter._metric_dict


async def test_prometheus_removes_the_series_of_an_item_that_is_gone(prometheus_client, monkeypatch):
    """A stopped container or an unplugged disk must not keep its last value."""
    from glances.exports.glances_prometheus.export import Export

    config = make_config(PROM_SECTION)
    plugin = FakeCollectionPlugin(StatsStore(), config)
    exporter = Export(config, args=None)
    removed = []
    monkeypatch.setattr(
        FakeGauge, "remove", lambda self, *values: removed.append(f"{self.name} {values[-1]}"), raising=False
    )

    payloads = iter([[{"name": "eth0", "rx": 10}, {"name": "usb0", "rx": 20}], [{"name": "eth0", "rx": 11}], []])
    monkeypatch.setattr(plugin, "get_export", lambda: next(payloads))

    exporter.update([plugin])
    assert removed == []
    exporter.update([plugin])
    assert "glances_fakecollection_rx usb0" in removed
    assert not [series for series in removed if series.endswith("eth0")]
    exporter.update([plugin])
    assert "glances_fakecollection_rx eth0" in removed


def test_prometheus_exports_booleans_but_skips_text(prometheus_client, monkeypatch):
    """Network is_up must reach the numeric filter as a bool, even when False."""
    from glances.exports.glances_prometheus.export import Export

    config = make_config(PROM_SECTION)
    plugin = FakeCollectionPlugin(StatsStore(), config)
    exporter = Export(config)
    states = iter((True, False))
    monkeypatch.setattr(plugin, "get_export", lambda: [{"name": "eth0", "is_up": next(states), "label": "true"}])

    exporter.update([plugin])
    exporter.update([plugin])

    gauge = prometheus_client.created["glances_fakecollection_is_up"]
    assert gauge.values == [1.0, 0.0]
    assert gauge.last_labels == {"src": "glances", "name": "eth0"}
    assert "glances_fakecollection_label" not in prometheus_client.created
