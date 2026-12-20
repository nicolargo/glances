#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — tests for the programlist plugin's curses renderer."""

from __future__ import annotations

import pytest

from glances.outputs.curses_renderer import ColorRole
from glances.plugins.programlist.render_curses import render

# Fixed-column indices (header + data rows share this prefix).
CPU_COL = 0
MEM_COL = 1
VIRT_COL = 2
RES_COL = 3
NPROCS_COL = 4
USER_COL = 5
THR_COL = 6
NICE_COL = 7
STATUS_COL = 8
TIME_COL = 9
RS_COL = 10
WS_COL = 11
CMD_START = 12


def _program(**overrides):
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


@pytest.fixture
def fields():
    return {
        "name": {"unit": "string", "primary_key": True},
        "username": {"unit": "string"},
        "nprocs": {"unit": "number"},
        "num_threads": {"unit": "number"},
        "cpu_percent": {"unit": "percent", "watched": True, "prominent": False},
        "memory_percent": {"unit": "percent", "watched": True, "prominent": False},
        "cmdline": {"unit": "list"},
        "status": {"unit": "string", "watched": True, "threshold_type": "categorical"},
        "nice": {"unit": "number", "watched": True, "threshold_type": "categorical"},
        "memory_info": {"unit": "byte", "internal": True},
        "cpu_times": {"unit": "second", "internal": True},
        "io_counters": {"unit": "byte", "internal": True},
        "time_since_update": {"unit": "second", "internal": True},
    }


@pytest.fixture
def payload():
    return {
        "data": [
            _program(name="python3", cpu_percent=78.4, memory_percent=12.5, nprocs=5),
            _program(name="bash", cpu_percent=2.0, memory_percent=1.0, nprocs=1),
        ],
        "_levels": {
            "python3": {
                "cpu_percent": {"level": "warning", "prominent": False},
                "memory_percent": {"level": "ok", "prominent": False},
            },
            "bash": {
                "cpu_percent": {"level": "ok", "prominent": False},
                "memory_percent": {"level": "ok", "prominent": False},
            },
        },
    }


# ---------------------------------------------------------- structure


def test_render_header_has_nprocs_not_pid(payload, fields):
    rows = render(payload, fields)
    flat = " ".join(c.text for c in rows[0].cells)
    for col in ("CPU%", "MEM%", "VIRT", "RES", "NPROCS", "USER", "THR", "NI", "S", "TIME+", "R/s", "W/s", "Command"):
        assert col in flat, col
    assert "PID" not in flat


def test_render_one_row_per_program_plus_header(payload, fields):
    rows = render(payload, fields)
    assert len(rows) == 3


def test_render_nprocs_column_shows_child_count(payload, fields):
    rows = render(payload, fields)
    assert rows[1].cells[NPROCS_COL].text.strip() == "5"
    assert rows[2].cells[NPROCS_COL].text.strip() == "1"


def test_render_cpu_cell_inherits_level_color(payload, fields):
    rows = render(payload, fields)
    assert rows[1].cells[CPU_COL].color == ColorRole.WARNING


def test_render_levels_keyed_by_name(fields):
    payload = {
        "data": [_program(name="redis", status="Z")],
        "_levels": {"redis": {"status": {"level": "critical", "prominent": False}}},
    }
    rows = render(payload, fields)
    assert rows[1].cells[STATUS_COL].color == ColorRole.CRITICAL


def test_render_command_shows_program_name(payload, fields):
    rows = render(payload, fields)
    cmd_cells = rows[1].cells[CMD_START:]
    assert any("python3" in c.text and c.bold for c in cmd_cells)


def test_render_time_column_aggregated_dict(fields):
    """Program cpu_times is a merged dict — TIME+ formats user+system."""
    p = _program(name="x", cpu_times={"user": 60.0, "system": 30.0})  # 1m30s
    rows = render({"data": [p], "_levels": {}}, fields)
    assert "1:30" in rows[1].cells[TIME_COL].text


def test_render_memory_columns_from_aggregated_dict(payload, fields):
    rows = render(payload, fields)
    assert "M" in rows[1].cells[VIRT_COL].text
    assert "M" in rows[1].cells[RES_COL].text


# ---------------------------------------------------------- sort indicator


def test_render_sort_indicator_underlines_active_column(payload, fields):
    rows = render(payload, fields, view={"sort_key": "memory_percent"})
    assert rows[0].cells[MEM_COL].underline is True
    assert rows[0].cells[CPU_COL].underline is False


def test_render_sort_indicator_name_underlines_command(payload, fields):
    rows = render(payload, fields, view={"sort_key": "name"})
    assert rows[0].cells[CMD_START].underline is True


def test_render_nprocs_never_underlined(payload, fields):
    """NPROCS has no engine sort key — never marked, whatever the sort."""
    for key in ("cpu_percent", "memory_percent", "cpu_times", "io_counters", "name"):
        rows = render(payload, fields, view={"sort_key": key})
        assert rows[0].cells[NPROCS_COL].underline is False, key


# ---------------------------------------------------------- robustness


def test_render_handles_empty_data(fields):
    rows = render({"data": [], "_levels": {}}, fields)
    assert len(rows) == 1


def test_render_handles_empty_payload(fields):
    rows = render({}, fields)
    assert len(rows) == 1
    assert "NPROCS" in " ".join(c.text for c in rows[0].cells)


def test_render_caps_at_top_20(fields):
    payload = {"data": [_program(name=f"p{i}", cpu_percent=100.0 - i) for i in range(50)], "_levels": {}}
    rows = render(payload, fields)
    assert len(rows) == 21


def test_render_nprocs_underscore_when_unparsable(fields):
    """A program whose nice differs across children ('_') renders '?'."""
    p = _program(name="x", nice="_")
    rows = render({"data": [p], "_levels": {}}, fields)
    assert "?" in rows[1].cells[NICE_COL].text


# ---------------------------------------------------------- row_budget (vertical fit)


def _many_programs(n):
    return {"data": [_program(name=f"prog{i}") for i in range(n)], "_levels": {}}


def test_row_budget_caps_the_number_of_programs(fields):
    rows = render(_many_programs(50), fields, view={"row_budget": {"programlist": 7}})
    assert len(rows) == 1 + 7


def test_row_budget_above_the_default_shows_more_than_twenty(fields):
    rows = render(_many_programs(50), fields, view={"row_budget": {"programlist": 45}})
    assert len(rows) == 1 + 45


def test_without_row_budget_the_default_cap_still_applies(fields):
    rows = render(_many_programs(50), fields)
    assert len(rows) == 1 + 20


def test_row_budget_zero_hides_the_block_entirely(fields):
    """Palier l de la cascade verticale : le bloc disparaît en-tête comprise."""
    assert render(_many_programs(50), fields, view={"row_budget": {"programlist": 0}}) == []


def test_render_nice_shows_windows_priority_class_as_a_label(fields, monkeypatch):
    """Same NI formatting as the processes view (#3672): the programs view
    printed the raw Win32 priority class, overflowing the NI column."""
    monkeypatch.setattr("glances.plugins.processlist.render_curses.WINDOWS", True)
    rows = render({"data": [_program(name="x", nice=32768)], "_levels": {}}, fields)
    assert rows[1].cells[NICE_COL].text.strip() == "AN"


# ------------------------------------ `[processlist] disable_virtual_memory`


def test_disable_virtual_memory_hides_virt_in_programlist(payload, fields):
    full = render(payload, fields)
    rows = render({**payload, "disable_virtual_memory": True}, fields)
    labels = [c.text.strip() for c in rows[0].cells]
    assert "VIRT" not in labels and "RES" in labels
    assert {len(r.cells) for r in rows} == {len(full[0].cells) - 1}
    # Absent or False: unchanged.
    assert render({**payload, "disable_virtual_memory": False}, fields) == full


# ------------------------------------ `[processlist] disable_stats`


def test_disable_stats_hides_its_columns_in_programlist(payload, fields):
    full = [c.text.strip() for c in render(payload, fields)[0].cells]
    rows = render({**payload, "disable_stats": ["username", "io_counters"]}, fields)
    assert [c.text.strip() for c in rows[0].cells] == [c for c in full if c not in {"USER", "R/s", "W/s"}]
    assert {len(r.cells) for r in rows} == {len(full) - 3}


def test_disable_stats_cmdline_shows_the_program_name(payload, fields):
    data = [{k: v for k, v in item.items() if k != "cmdline"} for item in payload["data"]]
    rows = render({**payload, "data": data, "disable_stats": ["cmdline"]}, fields)
    assert [(r.cells[-1].text, r.cells[-1].bold) for r in rows[1:]] == [(p["name"], True) for p in data]
