#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — unit tests for the ``programlist`` plugin (collection)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from glances.config import GlancesConfig
from glances.plugins.programlist.model import PluginModel
from glances.processes import glances_processes
from glances.stats_store import StatsStore


@pytest.fixture
def store() -> StatsStore:
    return StatsStore()


@pytest.fixture
def config(tmp_path, monkeypatch) -> GlancesConfig:
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "etc" / "glances.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return GlancesConfig()


def _config_with(tmp_path, monkeypatch, body: str) -> GlancesConfig:
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "etc" / "glances.conf")
    xdg = tmp_path / "xdg"
    cfg_dir = xdg / "glances"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "glances.conf").write_text(body)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    return GlancesConfig()


def _program(**overrides):
    """Build a representative engine program dict (processes_to_programs output)."""
    base = {
        "name": "python3",
        "username": "alice",
        "nprocs": 3,
        "num_threads": 12,
        "cpu_percent": 42.5,
        "memory_percent": 9.3,
        "cmdline": ["python3"],
        "memory_info": {"rss": 96 * 1024**2, "vms": 360 * 1024**2},
        "cpu_times": {"user": 3.0, "system": 1.5},
        "io_counters": [0, 0, 0, 0, 1],
        "status": "S",
        "nice": 0,
        "time_since_update": 1.0,
        "pid": "_",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------- contract


def test_plugin_identity(store, config):
    plugin = PluginModel(store, config)
    assert plugin.plugin_name == "programlist"
    assert plugin.IS_COLLECTION is True
    assert plugin._primary_key == "name"


def test_programlist_opts_out_of_alerts(store, config):
    """Like processlist, programlist colours cells but never pages."""
    assert PluginModel.EMITS_ALERTS is False


def test_name_is_primary_key(store, config):
    fields = PluginModel(store, config)._fields
    assert fields["name"].get("primary_key") is True


def test_cpu_and_mem_percent_are_watched_not_prominent(store, config):
    fields = PluginModel(store, config)._fields
    for name in ("cpu_percent", "memory_percent"):
        assert fields[name].get("watched") is True, name
        assert fields[name].get("prominent") is False, name
        assert fields[name].get("default_thresholds") == {
            "careful": 50.0,
            "warning": 70.0,
            "critical": 90.0,
        }, name


def test_internal_fields_flagged(store, config):
    fields = PluginModel(store, config)._fields
    for name in ("memory_info", "cpu_times", "io_counters", "time_since_update"):
        assert fields[name].get("internal") is True, name


# ---------------------------------------------------------- update pipeline


async def test_update_surfaces_engine_programs(store, config):
    plugin = PluginModel(store, config)
    progs = [_program(name="python3"), _program(name="bash", nprocs=1)]
    with patch(
        "glances.plugins.programlist.model.glances_processes.get_list",
        return_value=progs,
    ) as mocked:
        await plugin.update()
    names = sorted(p["name"] for p in store.get("programlist")["data"])
    assert names == ["bash", "python3"]
    # The engine must be asked for the aggregated programs view.
    mocked.assert_called_once_with(as_programs=True)


@pytest.mark.parametrize(
    "sort_key, small, big",
    [
        ("cpu_percent", 30.0, 50.0),
        ("memory_percent", 30.0, 50.0),
        ("cpu_times", {"user": 30.0, "system": 0.0}, {"user": 50.0, "system": 0.0}),
        ("io_counters", [30, 0, 0, 0, 1], [50, 0, 0, 0, 1]),
    ],
)
async def test_programs_are_sorted_on_their_total(store, config, monkeypatch, sort_key, small, big):
    """Two browser processes at 30 are a program at 60: it comes before a single process at 50."""
    processes = [
        _program(name="database", pid=1, **{sort_key: big}),
        _program(name="browser", pid=2, **{sort_key: small}),
        _program(name="browser", pid=3, **{sort_key: small}),
    ]
    monkeypatch.setattr(glances_processes, "processlist", processes)
    monkeypatch.setattr(glances_processes, "_sort_key", sort_key)

    await PluginModel(store, config).update()

    assert [p["name"] for p in store.get("programlist")["data"]] == ["browser", "database"]


@pytest.mark.parametrize("sort_key, values", [("cpu_num", (0, 1, 2)), ("username", ("alice", "bob", "carol"))])
async def test_engine_order_is_kept_when_the_sort_key_has_no_total(store, config, monkeypatch, sort_key, values):
    """A program has no CPU core, and its user is `_` when its processes have several ones."""
    processes = [
        _program(name="database", pid=1, memory_percent=50.0, **{sort_key: values[0]}),
        _program(name="browser", pid=2, **{sort_key: values[1]}),
        _program(name="browser", pid=3, **{sort_key: values[2]}),
    ]
    monkeypatch.setattr(glances_processes, "processlist", processes)
    monkeypatch.setattr(glances_processes, "_sort_key", sort_key)

    await PluginModel(store, config).update()

    assert [p["name"] for p in store.get("programlist")["data"]] == ["database", "browser"]


async def test_update_returns_copy_so_engine_state_isolated(store, config):
    plugin = PluginModel(store, config)
    engine_list = [_program(name="python3")]
    with patch(
        "glances.plugins.programlist.model.glances_processes.get_list",
        return_value=engine_list,
    ):
        await plugin.update()
    store.get("programlist")["data"][0]["name"] = "MUTATED"
    assert engine_list[0]["name"] == "python3"


async def test_update_handles_engine_failure(store, config):
    plugin = PluginModel(store, config)
    with patch(
        "glances.plugins.programlist.model.glances_processes.get_list",
        side_effect=RuntimeError("engine boom"),
    ):
        await plugin.update()
    assert store.get("programlist")["data"] == []


async def test_update_handles_non_list_return(store, config):
    plugin = PluginModel(store, config)
    with patch(
        "glances.plugins.programlist.model.glances_processes.get_list",
        return_value=None,
    ):
        await plugin.update()
    assert store.get("programlist")["data"] == []


# ---------------------------------------------------------- thresholds


async def test_cpu_percent_threshold_triggers_level(store, config):
    plugin = PluginModel(store, config)
    progs = [_program(name="hog", cpu_percent=95.0)]  # > critical (90)
    with patch(
        "glances.plugins.programlist.model.glances_processes.get_list",
        return_value=progs,
    ):
        await plugin.update()
    levels = store.get("programlist")["_levels"]
    assert levels["hog"]["cpu_percent"]["level"] == "critical"
    assert levels["hog"]["cpu_percent"]["prominent"] is False


# ---------------------------------------------------------- export gate (issue #794)


async def test_get_export_empty_by_default(store, config):
    """v4 parity: nothing is exported unless `[processlist] export` is set.

    programlist reuses the SAME `[processlist]` section as processlist —
    v4 has one export filter covering both views.
    """
    plugin = PluginModel(store, config)
    progs = [_program(name="python3"), _program(name="bash")]
    with patch("glances.plugins.programlist.model.glances_processes.get_list", return_value=progs):
        await plugin.update()
    assert plugin.get_export() == []


async def test_get_export_does_not_affect_get_stats(store, config):
    plugin = PluginModel(store, config)
    progs = [_program(name="python3"), _program(name="bash")]
    with patch("glances.plugins.programlist.model.glances_processes.get_list", return_value=progs):
        await plugin.update()
    assert plugin.get_export() == []
    assert len(plugin.get_stats()["data"]) == 2


async def test_get_export_filters_by_name_when_configured(tmp_path, monkeypatch, store):
    config = _config_with(tmp_path, monkeypatch, "[processlist]\nexport=python.*\n")
    plugin = PluginModel(store, config)
    progs = [_program(name="python3"), _program(name="bash", cmdline=["bash"])]
    with patch("glances.plugins.programlist.model.glances_processes.get_list", return_value=progs):
        await plugin.update()
    exported = plugin.get_export()
    assert [p["name"] for p in exported] == ["python3"]


async def test_get_export_invalid_regex_ignored_with_warning(tmp_path, monkeypatch, store, caplog):
    config = _config_with(tmp_path, monkeypatch, "[processlist]\nexport=[invalid(\n")
    with caplog.at_level("WARNING"):
        plugin = PluginModel(store, config)
    assert any("invalid" in rec.message.lower() for rec in caplog.records)
    progs = [_program(name="python3")]
    with patch("glances.plugins.programlist.model.glances_processes.get_list", return_value=progs):
        await plugin.update()
    assert plugin.get_export() == []


async def test_the_core_count_is_published_for_irix_mode(store, config):
    import psutil

    plugin = PluginModel(store, config)
    with patch("glances.plugins.programlist.model.glances_processes.get_list", return_value=[_program()]):
        await plugin.update()
    assert store.get("programlist")["cpucore"] == (psutil.cpu_count(logical=True) or 1)


# ------------------------------------ `[processlist] disable_virtual_memory`


async def _api_payload(plugin, store):
    with patch("glances.plugins.programlist.model.glances_processes.get_list", return_value=[_program(**{})]):
        await plugin.update()
    return plugin.get_api_payload()


async def test_disable_virtual_memory_defaults_to_false(store, config):
    # `config` isolates ~/.config/glances: a developer's own conf cannot leak in.
    payload = await _api_payload(PluginModel(store, config), store)
    assert payload["disable_virtual_memory"] is False


async def test_disable_virtual_memory_reaches_the_api_payload(tmp_path, monkeypatch, store):
    config = _config_with(tmp_path, monkeypatch, "[processlist]\ndisable_virtual_memory=True\n")
    payload = await _api_payload(PluginModel(store, config), store)
    assert payload["disable_virtual_memory"] is True
    # Display only: the collected data still carries the virtual size.
    assert payload["data"][0]["memory_info"]
