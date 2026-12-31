#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — wave A exporters (P3-3): graphite, statsd, opentsdb, riemann.

Each client library is faked: the tests assert on what reaches it.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from tests.export_fakes import HOSTILE_NAME, fake_module, make_config, missing_module, plugins


class _Recorder:
    """A client that records every call, by method name."""

    instances: list[_Recorder] = []

    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.calls: list[tuple[str, tuple, dict]] = []
        _Recorder.instances.append(self)

    def __getattr__(self, method):
        return lambda *args, **kwargs: self.calls.append((method, args, kwargs))


@pytest.fixture(autouse=True)
def _reset():
    _Recorder.instances = []


# --------------------------------------------------------------- graphite


def test_graphite_sends_numbers_under_v4_names(monkeypatch):
    fake_module(monkeypatch, "graphitesend", GraphiteClient=_Recorder)
    from glances.exports.glances_graphite.export import Export

    config = make_config({"graphite": {"host": "carbon", "port": "2003", "system_name": "box"}})
    Export(config).update(plugins(config))
    client = _Recorder.instances[0]
    assert client.kwargs == {
        "graphite_server": "carbon",
        "graphite_port": 2003,
        "prefix": "glances",
        "lowercase_metric_names": True,
        "connect_on_create": False,
        "system_name": "box",
    }
    sent = {k: v for method, args, _ in client.calls if method == "send_dict" for k, v in args[0].items()}
    assert sent["fakescalar.total"] == 12.5
    assert "fakescalar.label" not in sent and "fakescalar.missing" not in sent, "numbers only"
    assert sent["fakecollection.eth0.rx"] == 10
    assert all(" " not in name for name in sent), "no space in a Graphite name"


def test_graphite_reconnects_after_a_lost_connection(monkeypatch):
    class _Server(_Recorder):
        up = True

        def send_dict(self, metrics):
            if not self.up or self.broken:
                self.broken = True
                raise OSError("connection reset")
            self.calls.append(("send_dict", (metrics,), {}))

        def reconnect(self):
            self.calls.append(("reconnect", (), {}))
            if not self.up:
                raise OSError("connection refused")
            self.broken = False

        broken = False

    fake_module(monkeypatch, "graphitesend", GraphiteClient=_Server)
    from glances.exports.glances_graphite.export import Export

    config = make_config({"graphite": {"host": "carbon", "port": "2003"}})
    exporter = Export(config)
    client = _Recorder.instances[0]

    def cycle():
        client.calls.clear()
        exporter.update(plugins(config))
        return [method for method, _, _ in client.calls]

    healthy = cycle()
    assert healthy and set(healthy) == {"send_dict"}
    client.up = False
    assert cycle() == []
    # One try per cycle while the server is down
    assert cycle() == ["reconnect"]
    client.up = True
    assert cycle() == ["reconnect", *healthy]
    assert cycle() == healthy


def test_graphite_connects_later_when_the_server_is_down_at_start(monkeypatch):
    class _Server(_Recorder):
        up = False

        def connect(self):
            self.calls.append(("connect", (), {}))
            if not self.up:
                raise OSError("connection refused")

        reconnect = connect

    fake_module(monkeypatch, "graphitesend", GraphiteClient=_Server)
    from glances.exports.glances_graphite.export import Export

    config = make_config({"graphite": {"host": "carbon", "port": "2003"}})
    exporter = Export(config)
    client = _Recorder.instances[0]
    exporter.update(plugins(config))
    assert [method for method, _, _ in client.calls] == ["connect", "connect"]
    client.up = True
    exporter.update(plugins(config))
    assert "send_dict" in [method for method, _, _ in client.calls]


def test_graphite_waits_longer_when_the_first_connection_times_out(monkeypatch):
    clock = [100.0]

    class _Silent(_Recorder):
        up = False

        def connect(self):
            self.calls.append(("connect", (), {}))
            if not self.up:
                clock[0] += 2
                raise OSError("timed out")

        def send_dict(self, metrics):
            if not self.up:
                raise OSError("connection reset")

        reconnect = connect

    fake_module(monkeypatch, "graphitesend", GraphiteClient=_Silent)
    from glances.exports.glances_graphite import export

    monkeypatch.setattr(export, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    config = make_config({"graphite": {"host": "carbon", "port": "2003"}})
    exporter = export.Export(config)
    client = _Recorder.instances[0]

    def tries(cycles):
        client.calls.clear()
        for _ in range(cycles):
            exporter.update(plugins(config))
            clock[0] += 2
        return len(client.calls)

    assert [tries(1), tries(9), tries(1)] == [1, 0, 1]
    # Once connected, a lost connection is tried again at every cycle
    client.up = True
    assert tries(12) == 1
    client.up = False
    assert tries(4) == 3


def test_graphite_and_statsd_names_cannot_carry_a_second_metric():
    """Audit B-20: a newline or a space in a monitored name (a mount point, a
    process) ended the line, and the rest was read as another metric."""
    from glances.exports.glances_graphite.export import normalize as graphite
    from glances.exports.glances_statsd.export import normalize as statsd

    injected = "eth0\nglances.cpu.total 99 0\n.rx"
    assert graphite(injected) == "eth0_glances.cpu.total_99_0_.rx"
    assert statsd("fs./home:1|g\nevil:1|g.percent") == "fs._home1_g_evil1_g.percent", "v4 drops `:`, then the whitelist"
    for fn in (graphite, statsd):
        assert re.fullmatch(r"[A-Za-z0-9_.-]+", fn(f"fakecollection.{HOSTILE_NAME}.rx"))
        assert fn("fakecollection.eth0.rx") == "fakecollection.eth0.rx", "a sane name is untouched"


# ----------------------------------------------------------------- statsd


def test_statsd_sends_one_gauge_per_number(monkeypatch):
    fake_module(monkeypatch, "statsd", StatsClient=_Recorder)
    from glances.exports.glances_statsd.export import Export

    config = make_config({"statsd": {"host": "sd", "port": "8125", "prefix": "g"}})
    Export(config).update(plugins(config))
    client = _Recorder.instances[0]
    assert client.args == ("sd", 8125) and client.kwargs == {"prefix": "g"}
    gauges = {args[0]: args[1] for method, args, _ in client.calls if method == "gauge"}
    assert gauges["fakescalar.total"] == 12.5
    assert gauges["fakecollection.eth0.rx"] == 10
    assert all(":" not in n and "%" not in n and " " not in n for n in gauges), "v4 #1068"


# --------------------------------------------------------------- opentsdb


def test_opentsdb_sends_prefixed_points_with_tags_and_drains_on_exit(monkeypatch):
    fake_module(monkeypatch, "potsdb", Client=_Recorder)
    from glances.exports.glances_opentsdb.export import Export

    config = make_config({"opentsdb": {"host": "tsdb", "port": "4242", "tags": "env:prod,dc:par"}})
    exporter = Export(config)
    exporter.update(plugins(config))
    client = _Recorder.instances[0]
    assert client.args == ("tsdb",) and client.kwargs == {"port": 4242, "check_host": True}
    sends = [(args, kwargs) for method, args, kwargs in client.calls if method == "send"]
    assert (("glances.fakescalar.total", 12.5), {"env": "prod", "dc": "par"}) in sends
    exporter.exit()
    assert client.calls[-1][0] == "wait"


def test_opentsdb_names_cannot_carry_a_second_command(monkeypatch):
    """Audit B-20, the exporter it missed: OpenTSDB metric names are normalized."""
    # potsdb refuses a metric name outside `[A-Za-z0-9_./-]` with an `assert`,
    # so a space in a monitored name (a mount point, a process) dropped the
    # rest of the plugin's points, and under `python -O` the name went out as
    # it was, a newline ending the `put` line.
    from glances.exports.glances_opentsdb.export import Export, normalize

    assert normalize("glances.fs./mnt/my disk.percent") == "glances.fs./mnt/my_disk.percent"
    assert normalize("glances.fs.x\nput evil 0 1 host=h\n.percent") == "glances.fs.x_put_evil_0_1_host_h_.percent"
    assert normalize("glances.fakecollection.eth0.rx") == "glances.fakecollection.eth0.rx", "a sane name is untouched"

    fake_module(monkeypatch, "potsdb", Client=_Recorder)
    config = make_config({"opentsdb": {"host": "tsdb", "port": "4242"}})
    Export(config).update(plugins(config))
    names = [args[0] for method, args, _ in _Recorder.instances[0].calls if method == "send"]
    assert names and all(re.fullmatch(r"[A-Za-z0-9_./-]+", name) for name in names)
    assert normalize(f"glances.fakecollection.{HOSTILE_NAME}.rx") in names, "the hostile item is still exported"


# ---------------------------------------------------------------- riemann


def test_riemann_sends_one_event_per_number(monkeypatch):
    fake_module(monkeypatch, "bernhard", Client=_Recorder)
    from glances.exports.glances_riemann.export import Export

    config = make_config({"riemann": {"host": "rie", "port": "5555"}})
    exporter = Export(config)
    exporter.update(plugins(config))
    client = _Recorder.instances[0]
    assert client.kwargs == {"host": "rie", "port": 5555}
    events = [args[0] for method, args, _ in client.calls if method == "send"]
    assert {"host": exporter.hostname, "service": "fakescalar total", "metric": 12.5} in events
    assert {"host": exporter.hostname, "service": f"fakecollection {HOSTILE_NAME}.rx", "metric": 20} in events


# ------------------------------------------------------------------ common


@pytest.mark.parametrize(
    ("name", "library"),
    [("graphite", "graphitesend"), ("statsd", "statsd"), ("opentsdb", "potsdb"), ("riemann", "bernhard")],
)
def test_a_missing_section_or_library_is_fatal_and_says_so(monkeypatch, caplog, name, library):
    import importlib

    module = importlib.import_module(f"glances.exports.glances_{name}.export")
    with pytest.raises(SystemExit):
        module.Export(make_config({}))
    missing_module(monkeypatch, library)
    with pytest.raises(SystemExit):
        module.Export(make_config({name: {"host": "h", "port": "1"}}))
    assert library in caplog.text


def test_a_failing_send_is_a_warning_not_a_crash(monkeypatch, caplog):
    class Broken(_Recorder):
        def gauge(self, *args):
            raise OSError("network down")

    fake_module(monkeypatch, "statsd", StatsClient=Broken)
    from glances.exports.glances_statsd.export import Export

    config = make_config({"statsd": {"host": "sd", "port": "8125"}})
    Export(config).update(plugins(config))
    assert "Cannot export fakescalar stats to StatsD" in caplog.text


def test_the_exporters_are_discovered_by_export(monkeypatch):
    from glances.main import apply_export_flags, build_parser, discover_exporters

    for library, attr in (
        ("graphitesend", "GraphiteClient"),
        ("statsd", "StatsClient"),
        ("potsdb", "Client"),
        ("bernhard", "Client"),
    ):
        fake_module(monkeypatch, library, **{attr: _Recorder})
    args = build_parser().parse_args(["--export", "graphite,statsd,opentsdb,riemann"])
    apply_export_flags(args)
    sections = {n: {"host": "h", "port": "1"} for n in ("graphite", "statsd", "opentsdb", "riemann")}
    assert sorted(e.export_name for e in discover_exporters(make_config(sections), args)) == [
        "graphite",
        "opentsdb",
        "riemann",
        "statsd",
    ]
