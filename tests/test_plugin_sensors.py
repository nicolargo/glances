#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the v5 sensors plugin model."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from glances.config import GlancesConfig
from glances.plugins.sensors.model import PluginModel
from glances.plugins.sensors.sensor import glances_batpercent
from glances.stats_store import StatsStore


@pytest.fixture(autouse=True)
def power_supply(tmp_path, monkeypatch):
    """Keep collection independent of the host's batteries."""
    root = tmp_path / "power_supply"
    monkeypatch.setattr(glances_batpercent, "POWER_SUPPLY", root)
    return root


@pytest.fixture
def store() -> StatsStore:
    return StatsStore()


@pytest.fixture
def config(tmp_path, monkeypatch) -> GlancesConfig:
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "etc" / "glances.conf")
    return GlancesConfig()


def test_plugin_identity(store, config):
    p = PluginModel(store, config)
    assert p.plugin_name == "sensors"
    assert p.IS_COLLECTION is True
    assert p._primary_key == "label"


def test_fields_description_flags():
    fd = PluginModel.fields_description
    assert fd["label"]["primary_key"] is True
    assert fd["value"]["watched"] is True
    # Sensors alerts are coloured text only — no background highlight.
    assert fd["value"].get("prominent") is False
    assert "default_thresholds" not in fd["value"]
    for key in ("type", "unit", "warning", "critical", "status"):
        assert fd[key].get("internal") is True
        assert fd[key].get("watched", False) is False


class _FakeGrabber:
    """Stand-in for every sub-grabber: records its construction, collects nothing."""

    built: list = []

    def __init__(self, *args, **kwargs):
        type(self).built.append(args)

    def update(self):
        return []

    def get(self):
        return []


@pytest.fixture
def fake_grabbers(monkeypatch):
    from glances.plugins.sensors import model

    _FakeGrabber.built = []
    for name in ("GlancesGrabSensors", "GlancesGrabBat"):
        monkeypatch.setattr(model, name, _FakeGrabber)
    return _FakeGrabber


def test_missing_power_supply_dir_keeps_the_other_sensors(store, config, monkeypatch):
    """Without /sys/class/power_supply (a container on Synology DSM, #3905),
    `batinfo.batteries()` raises FileNotFoundError. The battery grabber must
    report no battery instead of failing the whole sensors plugin."""
    from glances.plugins.sensors import model

    class _NoPowerSupplyBatinfo:
        @staticmethod
        def batteries():
            raise FileNotFoundError(2, "No such file or directory", "/sys/class/power_supply")

    monkeypatch.setattr(glances_batpercent, "batinfo", _NoPowerSupplyBatinfo, raising=False)
    monkeypatch.setattr(glances_batpercent, "batinfo_tag", True)
    monkeypatch.setattr(model, "GlancesGrabSensors", _FakeGrabber)

    p = PluginModel(store, config)
    p._collect()
    monkeypatch.setattr(
        p._grab_temp_core,
        "update",
        lambda: [{"label": "Core 0", "unit": "C", "value": 42}],
    )

    rows = p._collect()
    assert [r["label"] for r in rows] == ["Core 0"]
    assert p._grab_bat.get() == []


def test_grabbers_are_not_built_at_init(store, config, fake_grabbers):
    """Constructing the plugin must not probe the hardware. `__init__` runs on
    the synchronous startup path, before the TUI paints its first frame, and
    building the temperature grabber alone calls `psutil.sensors_temperatures()`
    (~230 ms on a laptop). That cost belongs in `_collect()`, which already runs
    in a worker thread."""
    PluginModel(store, config)
    assert fake_grabbers.built == []


def test_grabbers_are_built_on_first_collect(store, config, fake_grabbers):
    p = PluginModel(store, config)
    p._collect()
    assert len(fake_grabbers.built) == 3  # cpu temp, fan, battery


def test_grabbers_are_built_only_once(store, config, fake_grabbers):
    p = PluginModel(store, config)
    p._collect()
    p._collect()
    assert len(fake_grabbers.built) == 3


@pytest.mark.asyncio
async def test_grab_stats_merges_all_types(store, config, monkeypatch):
    p = PluginModel(store, config)
    p._build_grabbers()  # lazily built on first collect — realise them to patch
    monkeypatch.setattr(
        p._grab_temp_core,
        "update",
        lambda: [{"label": "Core 0", "unit": "C", "value": 42, "warning": 80, "critical": 90}],
    )
    monkeypatch.setattr(p._grab_fan, "update", lambda: [{"label": "fan1", "unit": "R", "value": 1200}])

    def _bat():
        return [{"label": "Battery", "unit": "%", "value": 80, "status": "Charging"}]

    monkeypatch.setattr(p, "_grab_battery", _bat)

    rows = await p._grab_stats()
    by_label = {r["label"]: r for r in rows}
    assert by_label["Core 0"]["type"] == "temperature_core"
    assert by_label["Core 0"]["warning"] == 80
    assert by_label["fan1"]["type"] == "fan_speed"
    assert by_label["fan1"]["warning"] is None  # defaulted
    assert by_label["Battery"]["type"] == "battery"
    assert by_label["Battery"]["status"] == "Charging"


@pytest.mark.asyncio
async def test_grab_stats_survives_one_grabber_failure(store, config, monkeypatch):
    p = PluginModel(store, config)
    p._build_grabbers()  # lazily built on first collect — realise them to patch

    def _boom():
        raise OSError("boom")

    monkeypatch.setattr(p._grab_temp_core, "update", _boom)
    monkeypatch.setattr(p._grab_fan, "update", lambda: [{"label": "fan1", "unit": "R", "value": 1200}])
    monkeypatch.setattr(p, "_grab_battery", lambda: [])

    rows = await p._grab_stats()
    assert [r["label"] for r in rows] == ["fan1"]  # temp core failed, fan survived


def _expand(p, rows):
    """Drive _expand_parameters against a given stats list."""
    p._stats = rows
    p._expand_parameters()
    return p._stats


def _cfg_with(tmp_path, monkeypatch, body: str) -> GlancesConfig:
    # Mirror tests/test_plugin_network.py::_config_with — load a
    # [sensors] body via an XDG-discovered glances.conf.
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "etc" / "glances.conf")
    xdg = tmp_path / "xdg"
    cfg_dir = xdg / "glances"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "glances.conf").write_text(body)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    return GlancesConfig()


def _supply(root, name, **attrs):
    folder = root / name
    folder.mkdir(parents=True)
    for key, value in attrs.items():
        (folder / key).write_text(f"{value}\n")


def test_battery_power_sources(store, config, fake_grabbers, monkeypatch, power_supply):
    monkeypatch.setattr(glances_batpercent, "LINUX", True)
    _supply(power_supply, "AC", type="Mains", power_now=1000000)
    _supply(power_supply, "BAT0", type="Battery", power_now=0, current_now=865698, voltage_now=10000000)
    p = PluginModel(store, config)
    assert p._collect() == [
        {"label": "Power", "type": "power", "unit": "W", "value": 0, "warning": None, "critical": None}
    ]
    (power_supply / "BAT0/power_now").unlink()
    assert p._collect()[0]["value"] == pytest.approx(8.65698)
    (power_supply / "BAT0/current_now").write_text("invalid")
    assert p._collect() == []
    monkeypatch.setattr(glances_batpercent, "LINUX", False)
    (power_supply / "BAT0/power_now").write_text("12300000")
    assert p._collect() == []


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ("mean=false", {"BAT0 Power": 2.5, "BAT1 Power": 6.25}),
        ("mean=true", {"Power": 8.75}),
        ("mean=true\npower_mean=false", {"BAT0 Power": 2.5, "BAT1 Power": 6.25}),
    ],
)
def test_multiple_battery_powers(store, tmp_path, fake_grabbers, monkeypatch, power_supply, settings, expected):
    monkeypatch.setattr(glances_batpercent, "LINUX", True)
    _supply(power_supply, "BAT0", type="Battery", power_now=2500000)
    _supply(power_supply, "BAT1", type="Battery", current_now=500000, voltage_now=12500000)
    p = PluginModel(store, _cfg_with(tmp_path, monkeypatch, f"[sensors]\n{settings}\n"))
    assert {r["label"]: r["value"] for r in _expand(p, p._collect())} == expected


def test_battery_disappears_during_read(store, config, fake_grabbers, monkeypatch, power_supply):
    monkeypatch.setattr(glances_batpercent, "LINUX", True)
    _supply(power_supply, "BAT0", type="Battery", current_now=100000, voltage_now=10000000)
    _supply(power_supply, "BAT1", type="Battery", power_now=2000000)
    read = Path.read_text

    def unplug(path, *args, **kwargs):
        if path.name == "voltage_now":
            raise FileNotFoundError
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unplug)
    rows = PluginModel(store, config)._collect()
    assert [(row["label"], row["value"]) for row in rows] == [("BAT1 Power", 2)]


def test_alias_relabels(tmp_path, monkeypatch, store):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nalias=core 0:CPU Package\n")
    p = PluginModel(store, config)
    out = _expand(
        p,
        [{"label": "Core 0", "unit": "C", "value": 42, "warning": None, "critical": None, "type": "temperature_core"}],
    )
    assert out[0]["label"] == "CPU Package"


def test_alias_matches_label_and_type(tmp_path, monkeypatch, store):
    """v4 `__get_alias` falls back to `<label>_<type>` (docs/aoa/sensors.rst,
    note 2): a fan and a temperature sharing one unit name get distinct
    aliases. v5 only looked up the bare label."""
    config = _cfg_with(
        tmp_path,
        monkeypatch,
        "[sensors]\nalias=nct6798_temperature_core:Board temp,nct6798_fan_speed:Board fan\n",
    )
    p = PluginModel(store, config)
    out = _expand(
        p,
        [
            {
                "label": "nct6798",
                "unit": "C",
                "value": 42,
                "warning": None,
                "critical": None,
                "type": "temperature_core",
            },
            {"label": "nct6798", "unit": "R", "value": 900, "warning": None, "critical": None, "type": "fan_speed"},
        ],
    )
    assert sorted(r["label"] for r in out) == ["Board fan", "Board temp"]


def test_bare_label_alias_wins_over_label_and_type(tmp_path, monkeypatch, store):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nalias=core 0:Bare,core 0_temperature_core:Typed\n")
    p = PluginModel(store, config)
    out = _expand(
        p,
        [{"label": "Core 0", "unit": "C", "value": 42, "warning": None, "critical": None, "type": "temperature_core"}],
    )
    assert out[0]["label"] == "Bare"


def _rows_core(*values):
    return [
        {"label": f"Core {i}", "unit": "C", "value": v, "warning": 80, "critical": 90, "type": "temperature_core"}
        for i, v in enumerate(values)
    ]


def test_fold_enabled_collapses_group(tmp_path, monkeypatch, store):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_mean=true\n")
    p = PluginModel(store, config)
    out = _expand(p, _rows_core(40, 42, 44))
    assert len(out) == 1
    assert out[0]["label"] == "Core (mean)"
    assert out[0]["value"] == 42  # int(126/3 + 0.5)
    assert out[0]["warning"] == 80  # copied from first


def test_fold_disabled_keeps_rows(tmp_path, monkeypatch, store):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\n")  # no mean key
    p = PluginModel(store, config)
    out = _expand(p, _rows_core(40, 42, 44))
    assert len(out) == 3
    assert {r["label"] for r in out} == {"Core 0", "Core 1", "Core 2"}


def test_fold_singleton_unchanged(tmp_path, monkeypatch, store):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_mean=true\n")
    p = PluginModel(store, config)
    out = _expand(p, _rows_core(40))  # only Core 0
    assert len(out) == 1
    assert out[0]["label"] == "Core 0"  # not folded


def test_fold_excludes_non_numeric(tmp_path, monkeypatch, store):
    """A shared-prefix group with one non-numeric member: the numeric members
    fold, the non-numeric one is excluded from the mean and passes through."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_mean=true\n")
    p = PluginModel(store, config)
    rows = [
        {"label": "Core 0", "unit": "C", "value": 40, "warning": None, "critical": None, "type": "temperature_core"},
        {"label": "Core 1", "unit": "C", "value": 44, "warning": None, "critical": None, "type": "temperature_core"},
        {"label": "Core 2", "unit": "C", "value": "n/a", "warning": None, "critical": None, "type": "temperature_core"},
    ]
    out = _expand(p, rows)
    by_label = {r["label"]: r for r in out}
    # Core 0/1 (numeric) fold to one mean row; Core 2 (n/a) is excluded from
    # the mean and passes through unchanged.
    assert "Core (mean)" in by_label
    assert by_label["Core (mean)"]["value"] == 42  # int((40+44)/2 + 0.5)
    assert by_label["Core 2"]["value"] == "n/a"
    assert len(out) == 2  # one mean row + the n/a passthrough


def test_generic_alias_field_not_added(tmp_path, monkeypatch, store):
    """Sensors overrides `_expand_parameters` without calling `super()`, so
    the generic per-item `alias` field (design §5.5) is never published —
    sensors keeps its own label-rewriting mechanism only."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nalias=core 0:CPU Package\n")
    p = PluginModel(store, config)
    out = _expand(
        p,
        [{"label": "Core 0", "unit": "C", "value": 42, "warning": None, "critical": None, "type": "temperature_core"}],
    )
    assert out[0]["label"] == "CPU Package"
    assert "alias" not in out[0]


def test_alias_runs_before_fold(tmp_path, monkeypatch, store):
    """Aliases that introduce a shared prefix must be applied before the
    fold, so the renamed rows collapse into one `<prefix> (mean)` row."""
    config = _cfg_with(
        tmp_path,
        monkeypatch,
        "[sensors]\nalias=temp1:CPU 0,temp2:CPU 1\ntemperature_core_mean=true\n",
    )
    p = PluginModel(store, config)
    rows = [
        {"label": "temp1", "unit": "C", "value": 40, "warning": None, "critical": None, "type": "temperature_core"},
        {"label": "temp2", "unit": "C", "value": 44, "warning": None, "critical": None, "type": "temperature_core"},
    ]
    out = _expand(p, rows)
    assert len(out) == 1
    assert out[0]["label"] == "CPU (mean)"  # only possible if alias ran first
    assert out[0]["value"] == 42


def test_apply_aliases_does_not_reparse_config_every_cycle(tmp_path, monkeypatch, store):
    """`_apply_aliases()` must reuse `self._alias_map` (built once at
    construction by the base class) rather than re-parsing `[sensors] alias`
    from config on every cycle (finding 4)."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nalias=core 0:CPU Package\n")
    p = PluginModel(store, config)
    assert p._alias_map == {"core 0": "CPU Package"}

    calls: list[tuple[str, str]] = []
    real_get = type(config).get

    def _spy(self, section, option, *args, **kwargs):
        calls.append((section, option))
        return real_get(self, section, option, *args, **kwargs)

    monkeypatch.setattr(type(config), "get", _spy)

    rows = [
        {"label": "Core 0", "unit": "C", "value": 42, "warning": None, "critical": None, "type": "temperature_core"}
    ]
    _expand(p, rows)
    _expand(p, rows)

    assert ("sensors", "alias") not in calls


def _rows_fan(*values):
    return [
        {"label": f"fan {i}", "unit": "R", "value": v, "warning": None, "critical": None, "type": "fan_speed"}
        for i, v in enumerate(values)
    ]


def test_global_mean_folds_all_types(tmp_path, monkeypatch, store):
    """[sensors] mean=true folds every type with a >= 2-member prefix group,
    even types that carry no per-type <type>_mean key."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nmean=true\n")
    p = PluginModel(store, config)
    out = _expand(p, _rows_core(40, 42, 44) + _rows_fan(1000, 1200))
    by_label = {r["label"]: r for r in out}
    assert "Core (mean)" in by_label
    assert "fan (mean)" in by_label
    assert len(out) == 2


def test_per_type_false_overrides_global_true(tmp_path, monkeypatch, store):
    """An explicit <type>_mean=false opts a type OUT even when the global
    mean=true is set (global default + per-type override)."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nmean=true\ntemperature_core_mean=false\n")
    p = PluginModel(store, config)
    out = _expand(p, _rows_core(40, 42, 44) + _rows_fan(1000, 1200))
    by_label = {r["label"]: r for r in out}
    # Core NOT folded (explicit opt-out); fan folded (inherits global true).
    assert {"Core 0", "Core 1", "Core 2"} <= set(by_label)
    assert "fan (mean)" in by_label


def test_per_type_true_overrides_global_false(tmp_path, monkeypatch, store):
    """An explicit <type>_mean=true still folds that type when the global
    mean is false — backward compatibility with per-type-only configs."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nmean=false\ntemperature_core_mean=true\n")
    p = PluginModel(store, config)
    out = _expand(p, _rows_core(40, 42, 44) + _rows_fan(1000, 1200))
    by_label = {r["label"]: r for r in out}
    assert "Core (mean)" in by_label  # per-type true wins over global false
    assert {"fan 0", "fan 1"} <= set(by_label)  # fan inherits global false -> not folded


def test_per_type_mean_key_with_mixed_case(tmp_path, monkeypatch, store):
    """The per-type key is found whatever its case: `Temperature_Core_mean=false`
    still opts the type out of the global mean."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nmean=true\nTemperature_Core_mean=false\n")
    p = PluginModel(store, config)
    out = _expand(p, _rows_core(40, 42, 44) + _rows_fan(1000, 1200))
    by_label = {r["label"]: r for r in out}
    assert {"Core 0", "Core 1", "Core 2"} <= set(by_label)
    assert "fan (mean)" in by_label


def _levels(p, rows):
    p._stats = rows
    p._derived_parameters()
    return p._levels


def _temp_row(label, value, warning=None, critical=None):
    return {
        "label": label,
        "unit": "C",
        "value": value,
        "warning": warning,
        "critical": critical,
        "type": "temperature_core",
    }


def test_level_from_hardware_threshold(store, config):
    p = PluginModel(store, config)
    lv = _levels(p, [_temp_row("Core 0", 95, warning=80, critical=90)])
    assert lv["Core 0"]["value"]["level"] == "critical"
    # prominent mirrors the `value` field schema (False = coloured text, no
    # background highlight); it is NOT hardcoded.
    assert lv["Core 0"]["value"]["prominent"] is PluginModel.fields_description["value"]["prominent"]


def test_prominent_follows_field_schema(store, config, monkeypatch):
    """Flipping the schema `prominent` flag flows through to `_levels`."""
    p = PluginModel(store, config)
    monkeypatch.setitem(PluginModel.fields_description["value"], "prominent", True)
    assert _levels(p, [_temp_row("Core 0", 95, warning=80, critical=90)])["Core 0"]["value"]["prominent"] is True
    monkeypatch.setitem(PluginModel.fields_description["value"], "prominent", False)
    assert _levels(p, [_temp_row("Core 0", 95, warning=80, critical=90)])["Core 0"]["value"]["prominent"] is False


def test_level_hardware_warning(store, config):
    p = PluginModel(store, config)
    lv = _levels(p, [_temp_row("Core 0", 85, warning=80, critical=90)])
    assert lv["Core 0"]["value"]["level"] == "warning"


def test_level_none_when_no_critical(store, config):
    p = PluginModel(store, config)
    lv = _levels(p, [_temp_row("Core 0", 85, warning=80, critical=None)])
    assert "Core 0" not in lv  # no threshold source -> no level entry


def test_per_type_config_beats_hardware(tmp_path, monkeypatch, store):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_critical=70\n")
    p = PluginModel(store, config)
    lv = _levels(p, [_temp_row("Core 0", 75, warning=80, critical=90)])
    # config critical 70 < value 75 -> critical, even though hardware critical is 90.
    assert lv["Core 0"]["value"]["level"] == "critical"


def test_per_sensor_config_beats_per_type(tmp_path, monkeypatch, store):
    config = _cfg_with(
        tmp_path,
        monkeypatch,
        "[sensors]\ntemperature_core_critical=70\ntemperature_core_core 0_critical=99\n",
    )
    p = PluginModel(store, config)
    lv = _levels(p, [_temp_row("Core 0", 75, warning=80, critical=90)])
    # per-sensor critical 99 > value 75 -> not critical; warning unset -> ok.
    assert lv["Core 0"]["value"]["level"] == "ok"


def test_battery_alerts_on_inverse(tmp_path, monkeypatch, store):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nbattery_critical=80\n")
    p = PluginModel(store, config)
    row = {
        "label": "Battery",
        "unit": "%",
        "value": 10,
        "warning": None,
        "critical": None,
        "type": "battery",
        "status": "Discharging",
    }
    lv = _levels(p, [row])
    # 100 - 10 = 90 >= config critical 80 -> critical (low battery).
    assert lv["Battery"]["value"]["level"] == "critical"


def _battery_row(value):
    return {
        "label": "Battery",
        "unit": "%",
        "value": value,
        "warning": None,
        "critical": None,
        "type": "battery",
        "status": "Discharging",
    }


def test_battery_at_zero_percent_is_critical(tmp_path, monkeypatch, store):
    """A value of 0 is a real reading, not 'unset': 100 - 0 >= 90."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nbattery_critical=90\n")
    p = PluginModel(store, config)
    assert _levels(p, [_battery_row(0)])["Battery"]["value"]["level"] == "critical"


@pytest.mark.parametrize("value", [1, 3, 9])
def test_battery_at_zero_matches_a_small_charge(tmp_path, monkeypatch, store, value):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nbattery_critical=90\n")
    p = PluginModel(store, config)
    zero = _levels(p, [_battery_row(0)])["Battery"]["value"]["level"]
    assert _levels(p, [_battery_row(value)])["Battery"]["value"]["level"] == zero


def test_stopped_fan_is_evaluated(tmp_path, monkeypatch, store):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nfan_speed_critical=5000\n")
    p = PluginModel(store, config)
    lv = _levels(p, _rows_fan(0))
    assert lv["fan 0"]["value"]["level"] == "ok"


@pytest.mark.parametrize("value", [[], None, "n/a"])
def test_absent_or_placeholder_value_gets_no_level(store, config, value):
    p = PluginModel(store, config)
    assert _levels(p, [_temp_row("Core 0", value, warning=80, critical=90)]) == {}


@pytest.mark.parametrize(
    ("status", "expected"),
    [("Charging", "ARROW_UP"), ("Full", "CHECK"), (None, None)],
)
def test_battery_trend(status, expected):
    from glances.outputs.glances_unicode import unicode_message
    from glances.plugins.sensors.render_curses import _battery_trend

    row = {} if status is None else {"status": status}
    assert _battery_trend(row) == (unicode_message(expected) if expected else "")


def test_thresholds_resolved_from_single_coherent_tier(tmp_path, monkeypatch, store):
    """v4 parity: the tier that wins on `critical` also supplies `warning`;
    config critical must NOT be mixed with a hardware warning."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_critical=90\n")
    p = PluginModel(store, config)
    # config critical=90 (per-type tier wins), no config warning; hardware
    # warning=80 must be IGNORED because the config tier owns both levels.
    lv = _levels(p, [_temp_row("Core 0", 85, warning=80, critical=95)])
    assert "Core 0" not in lv or lv["Core 0"]["value"]["level"] == "ok"  # not "warning"


def test_per_sensor_warning_from_same_tier(tmp_path, monkeypatch, store):
    """A per-sensor tier supplies its own warning (not the hardware one)."""
    config = _cfg_with(
        tmp_path,
        monkeypatch,
        "[sensors]\ntemperature_core_core 0_critical=95\ntemperature_core_core 0_warning=70\n",
    )
    p = PluginModel(store, config)
    lv = _levels(p, [_temp_row("Core 0", 75, warning=80, critical=90)])
    # per-sensor warning 70 <= value 75 < per-sensor critical 95 -> warning.
    assert lv["Core 0"]["value"]["level"] == "warning"


def test_config_critical_zero_is_honoured(tmp_path, monkeypatch, store):
    """A config threshold of 0 is a real limit, not 'unset'."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_critical=0\n")
    p = PluginModel(store, config)
    lv = _levels(p, [_temp_row("Core 0", 5, warning=None, critical=None)])
    assert lv["Core 0"]["value"]["level"] == "critical"  # 5 >= 0


def test_careful_tier_from_config(tmp_path, monkeypatch, store):
    """The shipped default `[sensors] temperature_core_careful` must be
    honoured (v4 parity: careful/warning/critical ladder)."""
    config = _cfg_with(
        tmp_path,
        monkeypatch,
        "[sensors]\ntemperature_core_careful=45\ntemperature_core_warning=65\ntemperature_core_critical=80\n",
    )
    p = PluginModel(store, config)
    assert _levels(p, [_temp_row("Core 0", 50)])["Core 0"]["value"]["level"] == "careful"
    assert _levels(p, [_temp_row("Core 0", 70)])["Core 0"]["value"]["level"] == "warning"
    assert _levels(p, [_temp_row("Core 0", 85)])["Core 0"]["value"]["level"] == "critical"
    assert _levels(p, [_temp_row("Core 0", 40)])["Core 0"]["value"]["level"] == "ok"


def test_per_type_config_warning_only_is_honoured(tmp_path, monkeypatch, store):
    """#3627: a config tier is selected as soon as ANY level is defined — the
    user is free to set a warning without a critical."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_warning=60\n")
    p = PluginModel(store, config)
    assert _levels(p, [_temp_row("Core 0", 65)])["Core 0"]["value"]["level"] == "warning"
    assert _levels(p, [_temp_row("Core 0", 55)])["Core 0"]["value"]["level"] == "ok"


def test_per_sensor_config_careful_only_is_honoured(tmp_path, monkeypatch, store):
    """#3627: same for a per-sensor tier holding only a careful level."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_core 0_careful=40\n")
    p = PluginModel(store, config)
    assert _levels(p, [_temp_row("Core 0", 50)])["Core 0"]["value"]["level"] == "careful"


def test_config_warning_only_does_not_borrow_the_hardware_critical(tmp_path, monkeypatch, store):
    """#3627 must not break the coherent-tier rule: a config tier that wins on
    `warning` owns EVERY level — the hardware critical must stay ignored."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_warning=60\n")
    p = PluginModel(store, config)
    lv = _levels(p, [_temp_row("Core 0", 95, warning=80, critical=90)])
    assert lv["Core 0"]["value"]["level"] == "warning"  # not "critical"


def test_hardware_tier_has_no_careful(store, config):
    """Hardware thresholds carry only warning/critical — no careful tier."""
    lv = _levels(p=PluginModel(store, config), rows=[_temp_row("Core 0", 55, warning=80, critical=90)])
    # 55 < warning 80, and hardware has no careful -> ok, never careful.
    assert lv["Core 0"]["value"]["level"] == "ok"


def _fan_row(label, value):
    return {"label": label, "unit": "R", "value": value, "type": "fan_speed", "warning": None, "critical": None}


def test_fan_does_not_replace_the_level_of_a_temperature_with_the_same_label(tmp_path, monkeypatch, store):
    """A chip without sensor names (it87) labels its first temperature and its first fan alike."""
    cfg = _cfg_with(
        tmp_path,
        monkeypatch,
        "[sensors]\ntemperature_core_critical=80\nfan_speed_critical=3000\n",
    )
    p = PluginModel(store, cfg)
    levels = _levels(p, [_temp_row("it8622 0", 95), _fan_row("it8622 0", 1200)])
    assert [(r["label"], r["type"]) for r in p._stats] == [
        ("it8622 0", "temperature_core"),
        ("it8622 0 fan", "fan_speed"),
    ]
    assert levels["it8622 0"]["value"]["level"] == "critical"
    assert levels["it8622 0 fan"]["value"]["level"] == "ok"


def test_fan_without_threshold_does_not_take_the_level_of_a_temperature(tmp_path, monkeypatch, store):
    cfg = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_critical=80\n")
    p = PluginModel(store, cfg)
    levels = _levels(p, [_temp_row("it8622 0", 95), _fan_row("it8622 0", 1200)])
    assert set(levels) == {"it8622 0"}
    assert p._stats[1]["label"] == "it8622 0 fan"


def test_shared_label_keeps_its_per_sensor_threshold_key(tmp_path, monkeypatch, store):
    cfg = _cfg_with(tmp_path, monkeypatch, "[sensors]\nfan_speed_it8622 0_critical=1000\n")
    p = PluginModel(store, cfg)
    levels = _levels(p, [_temp_row("it8622 0", 40), _fan_row("it8622 0", 1200)])
    assert levels["it8622 0 fan"]["value"]["level"] == "critical"


def test_label_used_by_one_type_is_unchanged(store, config):
    p = PluginModel(store, config)
    _levels(p, [_temp_row("Core 0", 40), _temp_row("Core 1", 41), _fan_row("fan1", 1200)])
    assert [r["label"] for r in p._stats] == ["Core 0", "Core 1", "fan1"]


def test_emits_alerts_default_true():
    assert PluginModel.EMITS_ALERTS is True


# ---------------------------------------------------------- unrecognised threshold key warning
#
# `sensors` resolves its own thresholds (`_resolve_thresholds`) outside the
# base class's watched-field pipeline, using two tier shapes
# (`<type>_<level>` and `<type>_<label>_<level>`) the generic <field>-suffix
# rule in `base._warn_unknown_threshold_keys` cannot express. These keys
# must not false-positive as "unrecognised" (see
# `PluginModel._recognises_threshold_key`), while a genuinely unknown key
# must still warn.


def _threshold_warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "unrecognised threshold key" in r.getMessage()]


def test_shipped_temperature_core_keys_do_not_warn(tmp_path, monkeypatch, store, caplog):
    config = _cfg_with(
        tmp_path,
        monkeypatch,
        "[sensors]\ntemperature_core_careful=45\ntemperature_core_warning=65\ntemperature_core_critical=80\n",
    )
    with caplog.at_level(logging.WARNING):
        PluginModel(store, config)
    assert _threshold_warnings(caplog) == []


def test_per_sensor_threshold_key_does_not_warn(tmp_path, monkeypatch, store, caplog):
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\ntemperature_core_core 0_critical=85\n")
    with caplog.at_level(logging.WARNING):
        PluginModel(store, config)
    assert _threshold_warnings(caplog) == []


def test_unknown_sensors_threshold_key_still_warns(tmp_path, monkeypatch, store, caplog):
    """The hook must not turn off the whole plugin's check — a threshold key
    that matches neither tier shape still warns."""
    config = _cfg_with(tmp_path, monkeypatch, "[sensors]\nnonsense_careful=1\n")
    with caplog.at_level(logging.WARNING):
        PluginModel(store, config)
    warnings = _threshold_warnings(caplog)
    assert len(warnings) == 1
    assert "nonsense_careful" in warnings[0]
