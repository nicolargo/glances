#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — TUI curses renderer for the programlist plugin.

The per-program view (v4 ``j`` hotkey) is the per-thread ``processlist`` with
the ``PID`` column replaced by ``NPROCS`` (the number of aggregated children).
Every other column is identical, so this renderer reuses the processlist cell
builders verbatim — only the header set and the per-row identity column differ.

Reference layout:

    CPU%  MEM%  VIRT   RES   NPROCS USER       THR  NI S  TIME+    R/s  W/s  Command
    78.4   3.1  120M  32.1M       4 alice        4   0 S  0:12     0B   0B   python3
    ...

``NPROCS`` has no sort key (the program sort keys are cpu/mem/time/io/name),
so it is never underlined; the other columns honour the active engine sort
key passed via ``view`` exactly like processlist.
"""

from __future__ import annotations

from typing import Any

from glances.outputs.curses_renderer import Cell, ColorRole, Row, row_budget
from glances.plugins.processlist.render_curses import (
    _HEADER_SORT_KEY,
    _W_CPU,
    _W_IO,
    _W_MEM,
    _W_NI,
    _W_RES,
    _W_STATUS,
    _W_THR,
    _W_TIME,
    _W_USER,
    _W_VIRT,
    _command_cells,
    _format_bytes,
    _format_cpu_time,
    _format_int,
    _format_nice,
    _format_username,
    _io_cell,
    _io_rate,
    _level_text_cell,
    _memory_info_field,
    _percent_cell,
    cmdline_not_collected,
    config_hidden_columns,
    irix_cores,
    irix_cpu_label,
    irix_value,
)

# Number-of-children column (v4 ``nprocs`` layout ``{:>7}``).
_W_NPROCS = 7
_MAX_ROWS = 20

# The fixed columns, in DISPLAY order — the single source of truth for the
# header row built below AND for the WebUI's own copy
# (glances/outputs/static/js/process_widths.js's ``PROGRAM_FIXED_COL_KEYS``,
# pinned against this list by tests/test_webui_width_drift.py). A
# <colgroup> is positional, so a silently transposed pair here would mis-size
# every column with no width assertion catching it — ``render()`` builds its
# header cells FROM this list rather than repeating the order by hand, so the
# two cannot drift apart.
_FIXED_COL_KEYS = ["CPU%", "MEM%", "VIRT", "RES", "NPROCS", "USER", "THR", "NI", "S", "TIME+", "R/s", "W/s"]

_FIXED_COL_WIDTHS: dict[str, int] = {
    "CPU%": _W_CPU,
    "MEM%": _W_MEM,
    "VIRT": _W_VIRT,
    "RES": _W_RES,
    "NPROCS": _W_NPROCS,
    "USER": _W_USER,
    "THR": _W_THR,
    "NI": _W_NI,
    "S": _W_STATUS,
    "TIME+": _W_TIME,
    "R/s": _W_IO,
    "W/s": _W_IO,
}


def render(
    payload: dict[str, Any],
    fields_desc: dict[str, dict[str, Any]],
    view: dict[str, Any] | None = None,
) -> list[Row]:
    """Render the programlist plugin's per-program table.

    ``view`` carries the active engine ``sort_key`` (column underline) and
    ``process_short_name`` (command rendering) — same contract as processlist.
    """
    sort_key = (view or {}).get("sort_key")
    short_name = (view or {}).get("process_short_name", True)
    command_offset = (view or {}).get("command_offset") or 0
    cores = irix_cores(payload, view)

    def _header(
        label: str, width: int, *, ljust: bool = False, color: ColorRole = ColorRole.HEADER, text: str | None = None
    ) -> Cell:
        # `label` keys the sort underline; `text` (Irix's `CPU%/4`) only
        # changes what is printed.
        text = text if text is not None else label
        text = text.ljust(width) if ljust else text.rjust(width)
        return Cell(
            text=text,
            color=color,
            bold=True,
            underline=_HEADER_SORT_KEY.get(label) == sort_key if sort_key else False,
        )

    items: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        raw_items = payload.get("data")
        if isinstance(raw_items, list):
            items = [i for i in raw_items if isinstance(i, dict)]

    budget = row_budget(view, "programlist", _MAX_ROWS)
    if isinstance(budget, int) and budget <= 0:
        # Step l of the vertical cascade: an active alert needs the room, so
        # the block goes entirely — header included (parity with `containers`).
        return []

    raw_levels = payload.get("_levels") if isinstance(payload, dict) else None
    levels_index = raw_levels if isinstance(raw_levels, dict) else {}

    # v4's programlist says `CPU%/C` from ten cores up (`_cpu_header_msg`),
    # where processlist says `CPUi`.
    # The `[processlist]` options hide their columns here too (v4 parity).
    hidden = config_hidden_columns(payload)
    name_only = cmdline_not_collected(payload)
    fixed_keys = [k for k in _FIXED_COL_KEYS if k not in hidden]
    header_cells = [
        _header(
            key,
            _FIXED_COL_WIDTHS[key],
            ljust=(key == "USER"),
            text=irix_cpu_label(cores, "CPU%/C") if key == "CPU%" else None,
        )
        for key in fixed_keys
    ] + [
        _header("Command", len("Command")),
    ]
    rows: list[Row] = [Row(cells=header_cells)]

    for item in items[:budget]:
        name = item.get("name")
        item_levels = levels_index.get(name) if isinstance(levels_index, dict) else None
        item_levels = item_levels if isinstance(item_levels, dict) else {}

        r_rate, r_unknown = _io_rate(item, read=True)
        w_rate, w_unknown = _io_rate(item, read=False)
        status_letter = str(item.get("status") or "?")[:1].rjust(_W_STATUS)
        nice_text = _format_nice(item.get("nice"))

        fixed_cells = [
            _percent_cell(irix_value(item.get("cpu_percent"), cores), item_levels.get("cpu_percent"), _W_CPU),
            _percent_cell(item.get("memory_percent"), item_levels.get("memory_percent"), _W_MEM),
            Cell(text=_format_bytes(_memory_info_field(item, "vms"), _W_VIRT)),
            Cell(text=_format_bytes(_memory_info_field(item, "rss"), _W_RES)),
            Cell(text=_format_int(item.get("nprocs"), _W_NPROCS)),
            Cell(text=_format_username(item.get("username"))),
            Cell(text=_format_int(item.get("num_threads"), _W_THR)),
            _level_text_cell(nice_text, item_levels.get("nice")),
            _level_text_cell(status_letter, item_levels.get("status")),
            Cell(text=_format_cpu_time(item, _W_TIME)),
            _io_cell(r_rate, r_unknown, _W_IO),
            _io_cell(w_rate, w_unknown, _W_IO),
        ]
        fixed_cells = [cell for cell, key in zip(fixed_cells, _FIXED_COL_KEYS) if key in fixed_keys]
        rows.append(Row(cells=fixed_cells + _command_cells(item, short_name, command_offset, name_only)))

    return rows
