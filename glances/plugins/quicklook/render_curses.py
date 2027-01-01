#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — TUI curses renderer for the quicklook plugin.

Mirrors v4 `quicklook.msg_curse()` (bars for CPU / MEM / LOAD, optional
per-core CPU view, and an optional CPU name/frequency header), minus the
GPU section and the sparkline history path (see the G2 plan).

The horizontal bar is drawn by reusing the pure v4 `Bar` helper
(`glances.outputs.glances_bars.Bar`) — it returns a plain string such as
``"||||||         45.0%"`` which becomes the text of a single `Cell`,
coloured by the field's alert level from ``payload["_levels"]``.

`render()` accepts the optional `view` dict (auto-detected by the
renderer). Recognised keys:
- ``view["percpu"]``         -> bool: replace the CPU bar with per-core bars
- ``view["full_quicklook"]`` -> bool: full-width mode (wider bars)
- ``view["quicklook_width"]``-> int : inner bar size (full-width mode only)
- ``view["quicklook_freq_only"]`` -> bool: header shows "Frequency" instead
  of the CPU name (cascade step d); compact bars shrink to match

In compact mode (not ``full_quicklook``) with a header present, every bar
row is justified to the header line's painter-width.
"""

from __future__ import annotations

from typing import Any

from glances.outputs.curses_renderer import _LEVEL_TO_ROLE, Cell, ColorRole, Row
from glances.outputs.glances_bars import Bar

# Default inner-bar size (the `Bar` width, i.e. the number of cells the
# `||||      45.0%` string occupies) when the TUI does not pass one in
# `view` (e.g. unit tests, or the very first cycle, or when there is no
# header to justify against). v4 capped the quicklook column at 48 — keep
# the inner bar comfortably under that.
_DEFAULT_BAR_WIDTH = 38

# Label cell is `f"{label:<4} "` -> always 5 painter columns (4 + trailing
# space). The flush brackets add 2 columns ("[" + "]"). So a bar row's
# painter-width is always `_LABEL_WIDTH + _BRACKETS_WIDTH + bar_size`.
_LABEL_WIDTH = 5
_BRACKETS_WIDTH = 2

# Floor for the justified bar-row total painter-width. Keeps the inner bar
# usable even when the header (CPU name + freq) is very short. 5 (label) +
# 2 (brackets) + 8 (bar) = 15.
_MIN_BAR_TOTAL = _LABEL_WIDTH + _BRACKETS_WIDTH + 8

# Fallback bar selection, used only when the payload carries no `stats_list`
# (which the model fills from `[quicklook] list`). Kept GPU-inclusive so a
# payload without the field still shows everything it carries.
_BAR_KEYS = ("cpu", "mem", "load", "gpu_mem", "gpu_proc")

# 4-char display labels (the bar label cell is padded to 4). Keeps the
# grid aligned — raw upper-cased keys "GPU_MEM"/"GPU_PROC" (7 chars) would
# break it.
_BAR_LABEL = {"gpu_mem": "GMEM", "gpu_proc": "GPU"}

# Per-core: top-N shown, the rest collapsed into a "CPU*" mean row (v4).
# Fallback cut, used only when the payload carries no `max_cpu_display`
# (the model publishes it from `[percpu] max_cpu_display`) — an older server.
_DEFAULT_MAX_CPU_DISPLAY = 4


def _role_for(payload: dict[str, Any], key: str) -> ColorRole:
    """Map the field's alert level (from `_levels`) to a colour role."""
    level = payload.get("_levels", {}).get(key, {}).get("level")
    return _LEVEL_TO_ROLE.get(level, ColorRole.DEFAULT)


def _prominent_for(payload: dict[str, Any], key: str) -> bool:
    """Whether the field's `_levels` entry asks for the prominent treatment.

    That is the reverse-video badge; same entry `_role_for` reads its level from. Dormant today: every
    bar-selectable field ships `prominent: False` in the schema (G9-8 smoke fix 2, the Web UI's filled
    badge was rejected after a smoke test), but a payload is still free to set it, and ignoring it here
    would silently stop honouring a future `True` — see `folders` and `ports`, which read the same key
    the same way.
    """
    entry = payload.get("_levels", {}).get(key)
    return bool(entry.get("prominent")) if isinstance(entry, dict) else False


def _bar_width(view: dict[str, Any] | None) -> int:
    if view and isinstance(view.get("quicklook_width"), int) and view["quicklook_width"] > 12:
        return view["quicklook_width"]
    return _DEFAULT_BAR_WIDTH


def _bar_cells(
    label: str, percent: Any, role: ColorRole, width: int, bar_char: str = "|", prominent: bool = False
) -> list[Cell]:
    """`LABEL [||||      45.0%]` as label + bracket + bar + bracket cells.

    `prominent` lands on the bar cell only (the graphic + percentage text
    together) — that cell is quicklook's VALUE, the same role the size cell
    plays in `folders` and the value cell in `ports`, both of which carry
    `prominent` the same way. The label and bracket cells are decoration,
    never alert-coloured, so they never carry it either.
    """
    bar = Bar(width, bar_char=bar_char)
    try:
        bar.percent = float(percent)
    except (TypeError, ValueError):
        bar.percent = 0.0
    return [
        Cell(text=f"{label:<4} "),
        # glue: the painter inserts a space before every non-glue cell; the
        # bracketed bar must paint flush ("CPU  [||||45.0%]") for v4 parity.
        Cell(text="[", bold=True, glue=True),
        Cell(text=bar.get(), color=role, prominent=prominent, glue=True),
        Cell(text="]", bold=True, glue=True),
    ]


def _hz_to_ghz(hz: Any) -> float:
    return float(hz) / 1_000_000_000.0


def _header_row(payload: dict[str, Any], freq_only: bool = False) -> Row | None:
    """CPU name + frequency line (v4 `msg_curse` lines 211-228).

    Shown only when a current frequency is available. Mirrors v4:
    ``<name> <cur>/<max>GHz`` (or just ``<cur>GHz`` when max is unknown).
    When ``freq_only`` (cascade step d), the literal ``"Frequency"`` label
    replaces the CPU name to shrink the block.
    """
    cur = payload.get("cpu_hz_current")
    if cur is None:
        return None
    mx = payload.get("cpu_hz")
    if mx is not None:
        freq = f" {_hz_to_ghz(cur):.2f}/{_hz_to_ghz(mx):.2f}GHz"
    else:
        freq = f" {_hz_to_ghz(cur):.2f}GHz"
    name = "Frequency" if freq_only else (payload.get("cpu_name") or "Frequency")
    return Row(cells=[Cell(text=name, color=ColorRole.HEADER), Cell(text=freq)])


def _painter_width(row: Row) -> int:
    """Width the painter draws a row at.

    Total text + one separator before every non-glue cell after the first (mirrors the TUI painter).
    """
    return sum(len(c.text) for c in row.cells) + sum(1 for i, c in enumerate(row.cells) if i > 0 and not c.glue)


def render(
    payload: dict[str, Any], fields_desc: dict[str, dict[str, Any]], view: dict[str, Any] | None = None
) -> list[Row]:
    """Render the quicklook plugin's TUI block — mirrors v4 `quicklook.msg_curse`."""
    if not payload:
        return [Row(cells=[Cell(text="CPU", color=ColorRole.HEADER, bold=True)])]

    view = view or {}
    full = bool(view.get("full_quicklook"))
    freq_only = bool(view.get("quicklook_freq_only"))

    rows: list[Row] = []

    header = _header_row(payload, freq_only=freq_only)
    if header is not None:
        rows.append(header)

    if full:
        # Full-width mode keeps the explicit `quicklook_width` (inner bar size).
        width = _bar_width(view)
    elif header is not None:
        # Compact mode with a header: justify every bar row to the header's
        # painter-width (floored so the bar stays usable on tiny headers).
        target = max(_painter_width(header), _MIN_BAR_TOTAL)
        width = target - _LABEL_WIDTH - _BRACKETS_WIDTH
    else:
        # Compact mode, no header to justify against -> today's default.
        width = _DEFAULT_BAR_WIDTH

    # `[quicklook] list` drives both the selection and the order; the model
    # publishes it as an internal field. `_BAR_KEYS` is the fallback for a
    # payload that predates the field (a remote v5 server, say).
    bar_keys = payload.get("stats_list") or _BAR_KEYS
    bar_char = payload.get("bar_char") or "|"

    for key in bar_keys:
        if key == "cpu" and view and view.get("percpu") and isinstance(payload.get("percpu"), list):
            rows.extend(_per_cpu_rows(payload, width, bar_char))
            continue
        if key not in payload or payload.get(key) is None:
            continue
        label = _BAR_LABEL.get(key, key.upper())
        rows.append(
            Row(
                cells=_bar_cells(
                    label,
                    payload[key],
                    _role_for(payload, key),
                    width,
                    bar_char,
                    prominent=_prominent_for(payload, key),
                )
            )
        )

    return rows or [Row(cells=[Cell(text="CPU", color=ColorRole.HEADER, bold=True)])]


def _per_cpu_rows(payload: dict[str, Any], width: int, bar_char: str = "|") -> list[Row]:
    """Top-N per-core bars + a CPU* mean row (v4 `_msg_per_cpu`).

    Each bar is coloured from its own core's `level` (model-computed by
    `quicklook/model.py::_decorate_percpu`), and the "CPU*" row from
    `payload["percpu_other"]["level"]` — v4 26a9fe96 fixed both interfaces
    painting every core with the aggregate `cpu` colour. A payload from an
    older server (no per-core `level`, no `percpu_other`, no
    `max_cpu_display`) falls back to the pre-fix behaviour instead of raising.
    """
    cores = [c for c in payload.get("percpu", []) if isinstance(c, dict)]
    rows: list[Row] = []
    if not cores:
        return rows

    max_display = payload.get("max_cpu_display")
    if not isinstance(max_display, int):
        max_display = _DEFAULT_MAX_CPU_DISPLAY

    if len(cores) > max_display:
        ordered = sorted(cores, key=lambda c: float(c.get("total") or 0.0), reverse=True)
    else:
        ordered = cores

    fallback_role = _role_for(payload, "cpu")
    displayed = ordered[:max_display]
    for core in displayed:
        cid = core.get("cpu_number", 0)
        label = f"CPU{cid}" if isinstance(cid, int) and cid < 10 else f"{cid:>4}"
        role = _LEVEL_TO_ROLE.get(core.get("level"), fallback_role)
        rows.append(Row(cells=_bar_cells(label, core.get("total"), role, width, bar_char)))

    percpu_other = payload.get("percpu_other")
    if isinstance(percpu_other, dict):
        role = _LEVEL_TO_ROLE.get(percpu_other.get("level"), fallback_role)
        rows.append(Row(cells=_bar_cells("CPU*", percpu_other.get("total"), role, width, bar_char)))
    else:
        overflow = ordered[max_display:]
        if overflow:
            # v4 Bar-path parity (glances/plugins/quicklook/__init__.py:322-324):
            # the "CPU*" row averages the HIDDEN (overflow) cores, not the displayed ones.
            vals = [float(c.get("total") or 0.0) for c in overflow]
            mean = sum(vals) / len(vals)
            rows.append(Row(cells=_bar_cells("CPU*", mean, fallback_role, width, bar_char)))

    return rows
