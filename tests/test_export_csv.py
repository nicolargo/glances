#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — unit tests for the CSV export module."""

from __future__ import annotations

import argparse
import builtins
import csv as csv_module

import pytest

from glances.config import GlancesConfig
from glances.plugins.plugin.base import GlancesPluginBase
from glances.stats_store import StatsStore
from tests.export_fakes import assert_plugins_untouched, plugins


class FakeScalarPlugin(GlancesPluginBase[dict]):
    plugin_name = "fakescalar"
    IS_COLLECTION = False
    fields_description = {
        "percent": {"description": "p", "unit": "percent"},
        "total": {"description": "t", "unit": "bytes"},
    }

    async def _grab_stats(self) -> dict:
        return {"percent": 50.0, "total": 1024}


class FakeLateScalarPlugin(GlancesPluginBase[dict]):
    """A second scalar plugin distinct from `FakeScalarPlugin` — used to
    simulate one plugin publishing a cycle or two after another (FIX 2)."""

    plugin_name = "fakelate"
    IS_COLLECTION = False
    fields_description = {
        "value": {"description": "v", "unit": "number"},
    }

    async def _grab_stats(self) -> dict:
        return {"value": 7}


class FakeCollectionPlugin(GlancesPluginBase[list]):
    plugin_name = "fakecollection"
    IS_COLLECTION = True
    fields_description = {
        "name": {"description": "n", "unit": "string", "primary_key": True},
        "rx": {"description": "r", "unit": "bytespers"},
    }

    async def _grab_stats(self) -> list:
        return [{"name": "eth0", "rx": 10}]


class FakeFormulaPlugin(GlancesPluginBase[dict]):
    """Text fields drawn from monitored data, as a process name or a mount point are."""

    plugin_name = "fakeformula"
    IS_COLLECTION = False
    fields_description = {
        "cmdline": {"description": "c", "unit": "string"},
        "mnt_point": {"description": "m", "unit": "string"},
        "tab": {"description": "t", "unit": "string"},
        "delta": {"description": "d", "unit": "number"},
        "neg_text": {"description": "n", "unit": "string"},
        "plain": {"description": "p", "unit": "string"},
    }

    async def _grab_stats(self) -> dict:
        return {
            "cmdline": '=HYPERLINK("http://evil.example")',
            "mnt_point": "+cmd|' /C calc'!A0",
            "tab": "\t@SUM(1)",
            "delta": -5,
            "neg_text": "-1+1",
            "plain": "sda1",
        }


def make_config(sections: dict) -> GlancesConfig:
    config = GlancesConfig()
    config._merged = {s: dict(opts) for s, opts in sections.items()}
    return config


def make_args(path, overwrite=False) -> argparse.Namespace:
    return argparse.Namespace(export_csv_file=str(path), export_csv_overwrite=overwrite)


@pytest.mark.asyncio
async def test_csv_writes_header_then_one_row_per_cycle(tmp_path):
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeScalarPlugin(store, config)
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    # First cycle is a warm-up deferral (FIX 2): the header only commits once
    # the contributing-plugin set repeats across two consecutive cycles.
    exporter.update([plugin])
    exporter.update([plugin])
    exporter.update([plugin])
    exporter.exit()

    rows = list(csv_module.reader(path.open()))
    assert rows[0] == ["timestamp", "fakescalar.percent", "fakescalar.total"]
    assert len(rows) == 3  # header + 2 rows (the very first cycle was the warm-up deferral)
    assert rows[1][1:] == ["50.0", "1024"]


@pytest.mark.asyncio
async def test_csv_neutralises_spreadsheet_formulas_in_text_cells_only(tmp_path):
    """Audit R-5: a monitored name starting with `= + - @ \\t \\r` is a formula
    to a spreadsheet. Numbers are written as numbers: `-5` stays `-5`."""
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeFormulaPlugin(store, config)
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral
    exporter.update([plugin])
    exporter.exit()

    header, row = list(csv_module.reader(path.open()))
    cells = dict(zip(header, row))
    assert cells["fakeformula.cmdline"] == "'=HYPERLINK(\"http://evil.example\")"
    assert cells["fakeformula.mnt_point"] == "'+cmd|' /C calc'!A0"
    assert cells["fakeformula.tab"] == "'\t@SUM(1)"
    assert cells["fakeformula.delta"] == "-5"
    assert cells["fakeformula.neg_text"] == "'-1+1"
    assert cells["fakeformula.plain"] == "sda1"
    assert not any(cell.startswith("'") for cell in header)


@pytest.mark.asyncio
async def test_csv_prefixes_collection_items_with_the_primary_key(tmp_path):
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeCollectionPlugin(store, config)
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # same contributing set -> commits
    exporter.exit()

    header = list(csv_module.reader(path.open()))[0]
    assert "fakecollection.eth0.rx" in header


@pytest.mark.asyncio
async def test_csv_never_writes_limit_columns(tmp_path):
    """v4 parity: the CSV exporter bypasses the limits merge."""
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({"fakescalar": {"careful": "50", "warning": "70"}})
    plugin = FakeScalarPlugin(store, config)
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # same contributing set -> commits
    exporter.exit()

    header = list(csv_module.reader(path.open()))[0]
    assert not [column for column in header if "careful" in column or "warning" in column]


def test_csv_update_leaves_the_plugin_view_and_the_store_untouched(tmp_path):
    """Port of v4 #3767: the injected `key` stays in the CSV row."""
    from glances.exports.glances_csv.export import Export

    config = make_config({"fakecollection": {"rx_careful": "60"}})
    built = plugins(config)
    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update(built)
    exporter.update(built)
    exporter.exit()

    assert "fakecollection.eth0.key" in list(csv_module.reader(path.open()))[0]
    assert_plugins_untouched(built)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [b"\r\n", b"\n", b"\r", b""])
async def test_csv_appends_to_an_existing_file_with_a_matching_header(tmp_path, ending):
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeScalarPlugin(store, config)
    await plugin.update()
    path = tmp_path / "glances.csv"

    first = Export(config, make_args(path))
    first.update([plugin])  # warm-up deferral (FIX 2)
    first.update([plugin])  # same contributing set -> commits header + row
    first.exit()
    path.write_bytes(path.read_bytes().rstrip(b"\r\n") + ending)

    # The file now carries a real on-disk header, so the second run's
    # old_header is not None -> it takes the "appending" branch. The columns
    # are those of the file, so it commits on its very first cycle.
    second = Export(config, make_args(path))
    second.update([plugin])
    second.exit()

    rows = list(csv_module.reader(path.open()))
    assert len(rows) == 3  # header + one row per run
    assert rows[0][0] == "timestamp"
    assert rows[1][1:] == rows[2][1:] == ["50.0", "1024"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["\n", ""])
async def test_csv_startup_mismatch_rotates_instead_of_refusing(tmp_path, caplog, ending):
    """Rewrite of the old test_csv_refuses_to_append_when_headers_differ.

    v4 behaviour (and this module until yesterday): an incompatible on-disk
    header logs an ERROR and refuses to write, permanently, for the rest of
    the run (issue #1525). The maintainer now wants this routed through the
    same rotation mechanism as a mid-run divergence: WARNING, then roll over
    to `-001` with the new header, instead of losing every cycle after a
    restart whose header happens to have drifted (e.g. a plugin enabled).
    """
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    path = tmp_path / "glances.csv"
    path.write_text("timestamp,something.else\n2026-01-01 00:00:00,1" + ending)

    plugin = FakeScalarPlugin(store, config)
    await plugin.update()
    exporter = Export(config, make_args(path))
    with caplog.at_level("WARNING"):
        exporter.update([plugin])  # warm-up deferral (FIX 2)
        exporter.update([plugin])  # same contributing set -> the mismatch is real
    exporter.exit()

    # Original file left exactly as it was found.
    assert path.read_text() == "timestamp,something.else\n2026-01-01 00:00:00,1" + ending

    rotated = tmp_path / "glances-001.csv"
    assert rotated.exists()
    rows = list(csv_module.reader(rotated.open()))
    assert rows[0] == ["timestamp", "fakescalar.percent", "fakescalar.total"]
    assert len(rows) == 2  # new header + this cycle's row

    warning_records = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warning_records) == 1
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


@pytest.mark.asyncio
async def test_csv_overwrite_flag_truncates(tmp_path):
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    path = tmp_path / "glances.csv"
    path.write_text("timestamp,something.else\n2026-01-01 00:00:00,1\n")

    plugin = FakeScalarPlugin(store, config)
    await plugin.update()
    exporter = Export(config, make_args(path, overwrite=True))
    # --export-csv-overwrite forces old_header=None (start fresh), so this
    # still goes through the "genuinely new file" warm-up gate (FIX 2).
    exporter.update([plugin])
    exporter.update([plugin])
    exporter.exit()

    rows = list(csv_module.reader(path.open()))
    assert rows[0] == ["timestamp", "fakescalar.percent", "fakescalar.total"]
    assert len(rows) == 2


def test_csv_exits_when_the_file_cannot_be_opened(tmp_path):
    from glances.exports.glances_csv.export import Export

    unreachable = tmp_path / "no-such-dir" / "glances.csv"
    with pytest.raises(SystemExit) as excinfo:
        Export(make_config({}), make_args(unreachable))
    assert excinfo.value.code == 2


def test_csv_exit_calls_super_first(tmp_path, monkeypatch):
    """super().exit() is the barrier — it must run BEFORE the file is closed.

    Asserting only that super().exit() was called is not enough: closing the
    file first and calling the barrier afterwards would still satisfy that,
    while reintroducing the race where AsyncScheduler.stop() closes csv_file
    while an in-flight update() is still writing from a worker thread.
    """
    from glances.exports.export_base import GlancesExportBase
    from glances.exports.glances_csv.export import Export

    observed = []
    real_exit = GlancesExportBase.exit

    def spy(self):
        # Captured at barrier time: the file must still be open here.
        observed.append(self.csv_file.closed)
        return real_exit(self)

    monkeypatch.setattr(GlancesExportBase, "exit", spy)

    exporter = Export(make_config({}), make_args(tmp_path / "g.csv"))
    exporter.exit()

    assert observed == [False], "super().exit() must run before csv_file is closed"
    assert exporter.csv_file.closed, "exit() must still close the file"


@pytest.mark.asyncio
async def test_csv_skips_a_cycle_where_no_plugin_has_published_yet(tmp_path):
    """Race between the export loop and the per-plugin loops (v5 concurrent

    scheduler): the export tick can fire before any plugin has published to
    the store. Writing a bare ["timestamp"] header would corrupt the file
    for every later, full-width row — so this cycle must write nothing.
    """
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeScalarPlugin(store, config)
    # Deliberately NOT calling `await plugin.update()`: the plugin is
    # registered but has not published anything to the store yet.

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])
    exporter.exit()

    assert path.read_text() == ""
    assert exporter.first_line is True


@pytest.mark.asyncio
async def test_csv_writes_the_real_header_once_the_plugin_publishes(tmp_path):
    """The deferred cycle above must not permanently suppress the header:

    once the plugin has real data, the header commits once that
    contributing set has repeated across two consecutive cycles (FIX 2) —
    still well before the row count reflects every skipped/deferred cycle.
    """
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeScalarPlugin(store, config)

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # no data yet -> skipped (total-empty guard), nothing written

    await plugin.update()  # plugin now publishes to the store
    exporter.update([plugin])  # first cycle with real data -> warm-up deferral (FIX 2)
    exporter.update([plugin])  # same contributing set as previous cycle -> commits + writes row
    exporter.exit()

    rows = list(csv_module.reader(path.open()))
    assert len(rows) == 2  # header + one data row (the skipped/deferred cycles wrote nothing)
    assert rows[0] == ["timestamp", "fakescalar.percent", "fakescalar.total"]
    assert rows[1][1:] == ["50.0", "1024"]
    # This is the assertion that would have caught the shipped bug: the
    # header and its data row must have the same number of columns.
    assert len(rows[0]) == len(rows[1])


class FakeVariableCollectionPlugin(GlancesPluginBase[list]):
    """A collection plugin whose item count changes between calls.

    Simulates a new network interface / container appearing mid-run: the
    column set legitimately widens because of the per-item prefix.
    """

    plugin_name = "fakevar"
    IS_COLLECTION = True
    fields_description = {
        "name": {"description": "n", "unit": "string", "primary_key": True},
        "rx": {"description": "r", "unit": "bytespers"},
    }
    items: list[dict] = [{"name": "eth0", "rx": 10}]

    async def _grab_stats(self) -> list:
        return self.items


@pytest.mark.asyncio
async def test_csv_mid_run_divergence_logs_warning_and_rotates(tmp_path, caplog):
    """Rewrite of the old test_csv_width_guard_skips_row_and_logs_error_on_divergence.

    Old behaviour: ERROR logged, row skipped, file stops growing. New
    behaviour: WARNING logged, exporter rolls over to `<base>-001.csv` and
    that file's first line is the new (widened) header.
    """
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeVariableCollectionPlugin(store, config)
    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # commits the header (1 item)
    original_content_after_first_row = path.read_text()

    # A new interface appears mid-run: the column set widens.
    plugin.items = [{"name": "eth0", "rx": 10}, {"name": "eth1", "rx": 20}]
    await plugin.update()
    with caplog.at_level("WARNING"):
        exporter.update([plugin])
    exporter.exit()

    warning_records = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warning_records) == 1
    assert not [r for r in caplog.records if r.levelname == "ERROR"]

    # The original file is left intact — same content as right after the
    # first row, not truncated or appended to.
    assert path.read_text() == original_content_after_first_row

    rotated = tmp_path / "glances-001.csv"
    assert rotated.exists()
    rotated_rows = list(csv_module.reader(rotated.open()))
    assert "fakevar.eth1.rx" in rotated_rows[0]  # new header on the first line
    # Every row in the new file has exactly that file's header column count —
    # the property the whole mechanism protects.
    for row in rotated_rows[1:]:
        assert len(row) == len(rotated_rows[0])


@pytest.mark.asyncio
async def test_csv_second_divergence_rotates_again(tmp_path, caplog):
    """Rewrite of the old test_csv_width_guard_logs_once_per_distinct_divergence.

    The old per-episode dedup no longer applies: rotation opens a fresh file
    per divergence, so the same divergence cannot repeat within one file.
    What still matters is that a further, distinct column-set change (here:
    shrinking back down) rotates again, to `-002`.
    """
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeVariableCollectionPlugin(store, config)
    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # commits the header (1 item) -> base file

    plugin.items = [{"name": "eth0", "rx": 10}, {"name": "eth1", "rx": 20}]
    await plugin.update()
    with caplog.at_level("WARNING"):
        exporter.update([plugin])  # 1st divergence -> rotates to -001
        exporter.update([plugin])  # same column set as -001's header -> no rotation

    # Interface disappears again: this now diverges from -001's (2-item)
    # committed header, so it rotates again, to -002.
    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()
    exporter.update([plugin])
    exporter.exit()

    warning_records = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warning_records) == 2

    second_rotation = tmp_path / "glances-002.csv"
    assert second_rotation.exists()
    rows = list(csv_module.reader(second_rotation.open()))
    assert "fakevar.eth1.rx" not in rows[0]  # back to the 1-item header
    for row in rows[1:]:
        assert len(row) == len(rows[0])


@pytest.mark.asyncio
async def test_csv_rotation_collision_without_overwrite_advances_to_first_free_index(tmp_path):
    """A `-001` left by a previous run, --export-csv-overwrite not set.

    The exporter must skip past it to `-002` and leave the pre-existing
    `-001` untouched — and its internal counter must remember `-002` was
    used, so a later rotation this run does not retry `-001`.
    """
    from glances.exports.glances_csv.export import Export

    path = tmp_path / "glances.csv"
    collision = tmp_path / "glances-001.csv"
    collision.write_text("pre-existing content\n")

    store = StatsStore()
    config = make_config({})
    plugin = FakeVariableCollectionPlugin(store, config)
    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()

    exporter = Export(config, make_args(path, overwrite=False))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # commits the header (1 item)

    plugin.items = [{"name": "eth0", "rx": 10}, {"name": "eth1", "rx": 20}]
    await plugin.update()
    exporter.update([plugin])  # diverges -> -001 taken, must use -002
    exporter.exit()

    assert collision.read_text() == "pre-existing content\n"
    assert (tmp_path / "glances-002.csv").exists()
    assert exporter._rotation_index == 2


@pytest.mark.asyncio
async def test_csv_rotation_collision_with_overwrite_replaces_target(tmp_path):
    """Same collision, but --export-csv-overwrite is set: -001 is overwritten."""
    from glances.exports.glances_csv.export import Export

    path = tmp_path / "glances.csv"
    collision = tmp_path / "glances-001.csv"
    collision.write_text("pre-existing content\n")

    store = StatsStore()
    config = make_config({})
    plugin = FakeVariableCollectionPlugin(store, config)
    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()

    exporter = Export(config, make_args(path, overwrite=True))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # commits the header (1 item)

    plugin.items = [{"name": "eth0", "rx": 10}, {"name": "eth1", "rx": 20}]
    await plugin.update()
    exporter.update([plugin])  # diverges -> -001 overwritten
    exporter.exit()

    rows = list(csv_module.reader(collision.open()))
    assert "fakevar.eth1.rx" in rows[0]
    assert "pre-existing content" not in collision.read_text()


@pytest.mark.asyncio
async def test_csv_empty_cycle_after_header_committed_does_not_rotate(tmp_path):
    """A cycle producing no plugin column is not a divergence.

    Passing an empty plugin list mid-run must write nothing and must NOT be
    mistaken for a column-set change against the already-committed header.
    """
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeScalarPlugin(store, config)
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # commits the header + one row

    exporter.update([])  # no plugin data this cycle
    exporter.exit()

    rows = list(csv_module.reader(path.open()))
    assert len(rows) == 2  # header + the one real row; the empty cycle wrote nothing
    assert not (tmp_path / "glances-001.csv").exists()


def test_csv_rotated_path_naming(tmp_path):
    """Direct test of the `-NNN` naming helper: extension, no extension, multiple dots."""
    from glances.exports.glances_csv.export import Export

    assert Export._rotated_path("/tmp/glances.csv", 1) == "/tmp/glances-001.csv"
    assert Export._rotated_path("/tmp/glances", 1) == "/tmp/glances-001"
    assert Export._rotated_path("/tmp/my.data.csv", 1) == "/tmp/my.data-001.csv"
    assert Export._rotated_path("/tmp/glances.csv", 12) == "/tmp/glances-012.csv"


@pytest.mark.asyncio
async def test_csv_width_guard_every_written_row_matches_header_width(tmp_path, caplog):
    """The property the whole guard exists to protect."""
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeVariableCollectionPlugin(store, config)
    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # commits the header

    plugin.items = [{"name": "eth0", "rx": 10}, {"name": "eth1", "rx": 20}]
    await plugin.update()
    with caplog.at_level("ERROR"):
        exporter.update([plugin])
        exporter.update([plugin])

    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()
    exporter.update([plugin])
    exporter.exit()

    rows = list(csv_module.reader(path.open()))
    header = rows[0]
    for row in rows[1:]:
        assert len(row) == len(header)


def test_csv_update_holds_the_lifecycle_lock(tmp_path):
    """CSV overrides update() without calling super(), so it must lock itself."""
    from glances.exports.glances_csv.export import Export

    exporter = Export(make_config({}), make_args(tmp_path / "g.csv"))
    held = []

    original = exporter._write_cycle

    def spy(plugins):
        held.append(exporter._lifecycle_lock.locked())
        return original(plugins)

    exporter._write_cycle = spy
    exporter.update([])
    exporter.exit()

    assert held == [True], "update() must hold _lifecycle_lock while writing"


# ---------------------------------------------------------- FIX 2: warm-up header guard


@pytest.mark.asyncio
async def test_csv_empty_cycle_breaks_warmup_streak(tmp_path):
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    network = FakeVariableCollectionPlugin(store, config)
    late = FakeLateScalarPlugin(store, config)
    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    try:
        # A collection disappears for one sample before the second plugin starts.
        for items in ([{"name": "eth0", "rx": 1}], [], [{"name": "eth0", "rx": 2}]):
            network.items = items
            await network.update()
            exporter.update([network, late])
        assert path.read_text() == ""

        await late.update()
        exporter.update([network, late])
        exporter.update([network, late])
    finally:
        exporter.exit()

    rows = list(csv_module.reader(path.read_text().splitlines()))
    assert len(rows) == 2
    assert "fakelate.value" in rows[0]
    assert not (tmp_path / "glances-001.csv").exists()


@pytest.mark.asyncio
async def test_csv_header_waits_for_a_stable_contributing_set_across_staggered_plugins(tmp_path):
    """The scenario FIX 2 targets: plugins publish at staggered times.

    `fakescalar` has data from cycle 1; `fakelate` only starts publishing at
    cycle 2. The committed header must reflect BOTH plugins, never a
    warm-up-only subset — so nothing is written until the same contributing
    set (here: both plugins) repeats across two consecutive cycles.
    """
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    early = FakeScalarPlugin(store, config)
    late = FakeLateScalarPlugin(store, config)
    await early.update()
    # `late` is registered but has not produced stats yet.

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))

    exporter.update([early, late])  # contributing={fakescalar}; previous=None -> deferred
    assert path.read_text() == ""

    await late.update()  # late plugin now publishes too
    exporter.update([early, late])  # contributing={fakescalar,fakelate} != previous -> deferred again
    assert path.read_text() == ""

    exporter.update([early, late])  # same set as previous cycle -> commits
    exporter.exit()

    rows = list(csv_module.reader(path.open()))
    assert len(rows) == 2  # header + one row
    assert rows[0] == ["timestamp", "fakescalar.percent", "fakescalar.total", "fakelate.value"]


@pytest.mark.asyncio
async def test_csv_append_waits_for_staggered_plugins_before_checking_the_header(tmp_path):
    """A restart appends to its own file although one plugin publishes a cycle late."""
    from glances.exports.glances_csv.export import Export

    config = make_config({})
    path = tmp_path / "glances.csv"

    for _ in range(2):
        store = StatsStore()
        early = FakeScalarPlugin(store, config)
        late = FakeLateScalarPlugin(store, config)
        exporter = Export(config, make_args(path))
        await early.update()
        exporter.update([early, late])  # `late` has not published yet
        await late.update()
        exporter.update([early, late])
        exporter.update([early, late])
        exporter.exit()

    assert [p.name for p in tmp_path.glob("*.csv")] == ["glances.csv"]
    rows = list(csv_module.reader(path.open()))
    assert rows[0] == ["timestamp", "fakescalar.percent", "fakescalar.total", "fakelate.value"]
    assert [row[1:] for row in rows[1:]] == [["50.0", "1024", "7"]] * 3  # one row in the first run, two in the second


@pytest.mark.asyncio
@pytest.mark.parametrize("cycles", [1, 2])
async def test_csv_writes_the_held_row_when_the_run_ends_during_warm_up(tmp_path, cycles):
    """--stop-after 1 or 2 ends before the column set repeats; the file must not stay empty."""
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    early = FakeScalarPlugin(store, config)
    late = FakeLateScalarPlugin(store, config)
    await early.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([early, late])
    if cycles == 2:
        await late.update()
        exporter.update([early, late])
    exporter.exit()

    rows = list(csv_module.reader(path.open()))
    header = ["timestamp", "fakescalar.percent", "fakescalar.total"]
    values = ["50.0", "1024"]
    if cycles == 2:
        header.append("fakelate.value")
        values.append("7")
    assert rows[0] == header
    assert [row[1:] for row in rows[1:]] == [values]


# ---------------------------------------------------------- FIX 4: rotation must not sys.exit()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["open", "write", "flush"])
async def test_csv_rotation_failure_does_not_exit_and_keeps_original_file_usable(tmp_path, caplog, monkeypatch, stage):
    """A rotation-target OSError must log an ERROR and survive, not sys.exit().

    The exporter runs inside a worker thread; an uncaught SystemExit there
    propagates out of asyncio.run and takes the whole TUI/REST server down
    with it (design §8: runtime failures log and continue, they are not
    fatal like an init failure).
    """
    import builtins
    from unittest.mock import Mock

    from glances.exports.glances_csv import export

    store = StatsStore()
    config = make_config({})
    plugin = FakeVariableCollectionPlugin(store, config)
    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = export.Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # commits the header (1 item)

    # Widen the column set so the next cycle attempts a rotation.
    plugin.items = [{"name": "eth0", "rx": 10}, {"name": "eth1", "rx": 20}]
    await plugin.update()

    rotation_target = str(tmp_path / "glances-001.csv")
    real_open = builtins.open
    candidate = Mock()
    error = OSError("disk full (simulated)")

    def failing_open(file, *args, **kwargs):
        if str(file) != rotation_target:
            return real_open(file, *args, **kwargs)
        if stage == "open":
            raise error
        getattr(candidate, stage).side_effect = error
        return candidate

    monkeypatch.setattr(export, "open", failing_open, raising=False)
    with caplog.at_level("ERROR"):
        exporter.update([plugin])  # rotation fails -> must not raise SystemExit

    error_records = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(error_records) == 1
    if stage != "open":
        candidate.close.assert_called_once_with()
    assert not exporter.csv_file.closed, "original file must stay open after a failed rotation"
    assert exporter.csv_filename == str(path), "must not have switched to the (failed) rotation target"

    # Original file still receives rows on a later, non-diverging cycle.
    monkeypatch.undo()
    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()
    exporter.update([plugin])
    exporter.exit()

    rows = list(csv_module.reader(path.open()))
    assert len(rows) == 3  # header + first row + this last row (the failed cycle wrote nothing)
    for row in rows[1:]:
        assert len(row) == len(rows[0])


@pytest.mark.asyncio
async def test_csv_reordered_items_keep_the_file_and_the_column_alignment(tmp_path, caplog):
    """A collection whose items change ORDER only (processes re-sorted by CPU,
    containers listed differently) has the same column set: it used to be
    compared as a list, so every re-sort rolled over to a new file."""
    from glances.exports.glances_csv.export import Export

    store = StatsStore()
    config = make_config({})
    plugin = FakeVariableCollectionPlugin(store, config)
    plugin.items = [{"name": "eth0", "rx": 10}, {"name": "eth1", "rx": 20}]
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral (FIX 2)
    exporter.update([plugin])  # commits the header

    plugin.items = [{"name": "eth1", "rx": 21}, {"name": "eth0", "rx": 11}]
    await plugin.update()
    with caplog.at_level("WARNING"):
        exporter.update([plugin])
    exporter.exit()

    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    assert not (tmp_path / "glances-001.csv").exists()
    rows = list(csv_module.reader(path.open()))
    header = rows[0]
    last = dict(zip(header, rows[-1]))
    assert (last["fakevar.eth0.rx"], last["fakevar.eth1.rx"]) == ("11", "21")


@pytest.mark.asyncio
async def test_csv_rotation_survives_old_file_close_error(tmp_path, monkeypatch):
    """A delayed I/O error closing the previous file must not strand the new writer."""
    from unittest.mock import patch

    from glances.exports.glances_csv.export import Export, logger

    config = make_config({})
    plugin = FakeVariableCollectionPlugin(StatsStore(), config)
    plugin.items = [{"name": "eth0", "rx": 10}]
    await plugin.update()
    exporter = Export(config, make_args(tmp_path / "glances.csv"))
    exporter.update([plugin])
    exporter.update([plugin])
    old_close = exporter.csv_file.close

    def close_with_error():
        old_close()
        raise OSError("delayed write error")

    monkeypatch.setattr(exporter.csv_file, "close", close_with_error)
    plugin.items.append({"name": "eth1", "rx": 20})
    await plugin.update()
    with patch.object(logger, "error") as log_error:
        exporter.update([plugin])
    plugin.items[1]["rx"] = 21
    await plugin.update()
    exporter.update([plugin])
    exporter.exit()

    log_error.assert_called_once()
    with (tmp_path / "glances-001.csv").open(newline="") as rotated:
        assert [row["fakevar.eth1.rx"] for row in csv_module.DictReader(rotated)] == ["20", "21"]


class FakeUnicodePlugin(GlancesPluginBase[list]):
    """Names a legacy Windows code page cannot (all) represent."""

    plugin_name = "fakeunicode"
    IS_COLLECTION = True
    fields_description = {
        "name": {"description": "n", "unit": "string", "primary_key": True},
        "rx": {"description": "r", "unit": "bytespers"},
    }

    names = ["Café", "이더넷"]

    async def _grab_stats(self) -> list:
        return [{"name": name, "rx": 10} for name in self.names]


@pytest.fixture
def cp1252_locale(monkeypatch):
    """Make a text-mode `open()` without an encoding use cp1252, as on Western Windows."""
    from glances.exports.glances_csv import export

    def locale_open(file, mode="r", *args, **kwargs):
        if "b" not in mode and len(args) < 2:
            kwargs.setdefault("encoding", "cp1252")
        return builtins.open(file, mode, *args, **kwargs)

    monkeypatch.setattr(export, "open", locale_open, raising=False)


def read_csv(path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv_module.reader(f))


@pytest.mark.asyncio
async def test_csv_is_utf8_whatever_the_locale(tmp_path, cp1252_locale):
    from glances.exports.glances_csv.export import Export

    config = make_config({})
    plugin = FakeUnicodePlugin(StatsStore(), config)
    await plugin.update()

    path = tmp_path / "glances.csv"
    exporter = Export(config, make_args(path))
    for _ in range(3):
        exporter.update([plugin])
    # A new item changes the column set: the rotated file is UTF-8 too.
    plugin.names = [*plugin.names, "Ελλάδα"]
    await plugin.update()
    exporter.update([plugin])
    exporter.exit()

    header, *rows = read_csv(path)
    assert "fakeunicode.Café.rx" in header
    assert "fakeunicode.이더넷.rx" in header
    assert len(rows) == 2
    rotated_header, *rotated_rows = read_csv(tmp_path / "glances-001.csv")
    assert "fakeunicode.Ελλάδα.rx" in rotated_header
    assert len(rotated_rows) == 1


@pytest.mark.asyncio
async def test_csv_appends_to_an_existing_utf8_file(tmp_path, cp1252_locale):
    from glances.exports.glances_csv.export import Export

    config = make_config({})
    plugin = FakeUnicodePlugin(StatsStore(), config)
    await plugin.update()

    path = tmp_path / "glances.csv"
    for _ in range(2):  # the second run appends to the file of the first one
        exporter = Export(config, make_args(path))
        for _ in range(3):
            exporter.update([plugin])
        exporter.exit()

    header, *rows = read_csv(path)
    assert "fakeunicode.이더넷.rx" in header
    assert len(rows) == 5  # 2 (after the warm-up deferral) + 3
    assert not (tmp_path / "glances-001.csv").exists()


@pytest.mark.asyncio
async def test_csv_rotates_away_from_an_existing_file_in_a_legacy_encoding(tmp_path):
    from glances.exports.glances_csv.export import Export

    config = make_config({})
    plugin = FakeUnicodePlugin(StatsStore(), config)
    plugin.names = ["Café"]
    await plugin.update()

    path = tmp_path / "glances.csv"
    legacy = "timestamp,fakeunicode.Café.name,fakeunicode.Café.rx\r\n".encode("cp1252")
    path.write_bytes(legacy)
    exporter = Export(config, make_args(path))
    exporter.update([plugin])  # warm-up deferral: the header on disk differs
    exporter.update([plugin])
    exporter.exit()

    assert path.read_bytes() == legacy
    header, *rows = read_csv(tmp_path / "glances-001.csv")
    assert "fakeunicode.Café.rx" in header
    assert len(rows) == 1
