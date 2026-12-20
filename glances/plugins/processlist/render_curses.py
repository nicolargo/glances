#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — TUI curses renderer for the processlist plugin.

Mirror of v4 ``processlist.msg_curse``. Renders a header row + top-N
processes (engine pre-sorts by ``cpu_percent`` descending).

Reference layout:

    CPU%  MEM%  VIRT   RES      PID USER       THR  NI S  TIME+    R/s  W/s  Command
    78.4   3.1  120M  32.1M   12345 alice        4   0 S  0:12     0B   0B   python myscript.py
     0.5   0.2   2.4M  1.0M     512 root         2   0 S  3:42     0B   0B   sshd
    ...

Columns:
- ``CPU%`` / ``MEM%`` — watched, coloured by ``_levels``.
- ``VIRT`` / ``RES``  — psutil ``memory_info.vms`` / ``memory_info.rss``,
  human-readable bytes.
- ``PID``             — right-aligned, width follows widest PID in payload.
- ``USER``            — truncated with a trailing ``+`` marker.
- ``THR``             — number of threads.
- ``NI``              — nice value (categorical alert when configured);
  under Windows, the Win32 priority class shown as a label.
- ``S``               — single-letter status (categorical alert when configured).
- ``TIME+``           — cumulative CPU time (``cpu_times.user + cpu_times.system``).
  Format mirrors v4: ``MM:SS`` under 1h, ``Hh{MM:SS}`` between 1h and 99h,
  ``<hours>h`` past 100h. Unknown → ``?``.
- ``R/s`` / ``W/s``   — IO rates from ``io_counters[0..3]`` / ``time_since_update``
  (engine pattern: ``[r_new, w_new, r_old, w_old, io_tag]``). ``io_tag == 0``
  (access denied or first cycle) → ``?``.
- ``CPU``             — core the process last ran on (``cpu_num``); ``-`` when
  the platform cannot report it (v4 ``_get_process_curses_cpu_num``).
- ``Command``         — v4 ``split_cmdline`` pattern: command name in **bold**,
  arguments in default colour. Falls back to ``[name]`` for kernel threads.

Status / nice cells inherit the ``_levels`` colour when configured
(``status_critical=Z,D`` / ``nice_warning=…`` in ``[processlist]``).

Limit: top 20 processes (engine returns the full sorted list).
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any

from glances.globals import WINDOWS
from glances.outputs.curses_renderer import _LEVEL_TO_ROLE, Cell, ColorRole, Row, row_budget

# Column widths (v4 parity — see ``processlist.layout_header``/``layout_stat``).
# `_W_CPU` is 7: a 5-wide field fits ``100.0`` but not ``9999.9``, and a
# process spread over many cores can genuinely exceed 1000% CPU, overflowing
# a narrower column past 999.9%. Kept equal, on purpose, to the WebUI's
# `PROCESS_COL_WIDTHS["CPU%"]` (process_widths.js), which
# test_webui_width_drift.py compares against this constant.
_W_CPU = 7
_W_MEM = 5
_W_VIRT = 5
_W_RES = 5
_W_USER = 10
_W_THR = 3
_W_NI = 3  # v4 `{:>3}`: nice -20 fits
_W_STATUS = 1
_W_TIME = 8
_W_IO = 5
_W_CPU_NUM = 3  # v4 `processor` layout `{:>3}`
_W_PID_DEFAULT = 7
_MAX_ROWS = 20

# Win32 priority classes, shown in the NI column under Windows (see
# ``_format_nice``). Kept here rather than imported from the v4 plugin so the
# v5 render layer stays independent of it; the labels are 2 chars, so they fit
# ``_W_NI``.
_WINDOWS_NICE_LABELS = {
    256: "RT",  # REALTIME_PRIORITY_CLASS
    128: "Hi",  # HIGH_PRIORITY_CLASS
    32768: "AN",  # ABOVE_NORMAL_PRIORITY_CLASS
    32: "No",  # NORMAL_PRIORITY_CLASS
    16384: "BN",  # BELOW_NORMAL_PRIORITY_CLASS
    64: "Lo",  # IDLE_PRIORITY_CLASS
}

# Responsive columns (see view["right_width"]). When the painted width is
# too narrow for the flexible ``Command`` column to show at least
# ``_MIN_COMMAND_WIDTH`` characters, the lowest-priority fixed columns are
# dropped one at a time, in ``_DROP_ORDER`` (maintainer spec a→h), until
# ``Command`` fits (or all droppable columns are gone). Never dropped:
# CPU%, MEM%, R/s, W/s, Command.
_MIN_COMMAND_WIDTH = 8
# Drop order a→h (maintainer spec), preceded by the CPU core column (an
# `optional` column in v4). Never includes CPU%/MEM%/R/s/W/s/Command.
_DROP_ORDER = ["CPU", "VIRT", "TIME+", "RES", "USER", "PID", "THR", "S", "NI"]
# Fixed columns in display order (the 13 cells before Command).
_FIXED_COL_KEYS = ["CPU%", "MEM%", "VIRT", "RES", "PID", "USER", "THR", "NI", "S", "TIME+", "R/s", "W/s", "CPU"]

# Header label → engine sort key. The active sort column's header is
# underlined (v4 'SORT' decoration). Columns with no sort key (VIRT, RES,
# PID, THR, NI, S) are never marked. ``R/s`` and ``W/s`` both map to
# ``io_counters`` so the IO sort underlines the pair.
_HEADER_SORT_KEY: dict[str, str] = {
    "CPU%": "cpu_percent",
    "MEM%": "memory_percent",
    "USER": "username",
    "TIME+": "cpu_times",
    "R/s": "io_counters",
    "W/s": "io_counters",
    "CPU": "cpu_num",
    "Command": "name",
}

# ``[processlist] disable_stats`` entry → the columns it hides, in both process
# views. No ``cmdline``: ``Command`` stays and shows the process name. Copied by
# the WebUI (``STAT_COLUMNS``, processlist_columns.js), compared by
# tests/test_webui_processlist_drop_order_drift.py.
_STAT_COLUMNS: dict[str, list[str]] = {
    "cpu_percent": ["CPU%"],
    "memory_percent": ["MEM%"],
    "memory_info": ["VIRT", "RES"],
    "username": ["USER"],
    "num_threads": ["THR"],
    "nice": ["NI"],
    "status": ["S"],
    "cpu_times": ["TIME+"],
    "io_counters": ["R/s", "W/s"],
    "cpu_num": ["CPU"],
}


# ----------------------------------------------------------- value formatting


def _format_percent(value: Any, width: int) -> str:
    """Percent with one decimal, dropped at >= 1000 so the column stays ``width``.

    A process spread over many cores can report e.g. ``1384.7``; above 1000
    the decimal carries no useful signal, so it is dropped: ``1384``. The
    1000 threshold is not tied to ``_W_CPU``'s own 7-character width (wide
    enough that a value in the thousands still fits with its decimal, e.g.
    ``9999.9``): dropping the decimal above 1000 keeps every value inside the
    column regardless, simply with more room to spare than a narrower field
    would need. Mirrors v4 ``layout_stat['cpu_no_digit']`` (v4 switches at
    100 for its 6-wide column).
    """
    try:
        fvalue = float(value)
    except (TypeError, ValueError):
        return "?".rjust(width)
    precision = 0 if abs(fvalue) >= 1000 else 1
    return f"{fvalue:>{width}.{precision}f}"


def _format_int(value: Any, width: int, *, signed: bool = False) -> str:
    try:
        ival = int(value)
    except (TypeError, ValueError):
        return "?".rjust(width)
    # Never truncated: keeping the last `width` characters turned nice -20
    # into "20". An oversized value overflows its column instead (v4 parity).
    return f"{ival:>+{width}d}" if signed else f"{ival:>{width}d}"


def _format_nice(value: Any) -> str:
    """Format the NI column, mapping the Win32 priority classes to labels.

    Windows has no nice ladder: psutil reports the priority *class*, whose
    values are neither ordered nor small (32 is normal, 32768 is above
    normal), so the raw number is both meaningless as a nice value and too
    wide for the column. Show
    the same short labels Windows itself uses (v4 ``display_nice``, #3672).
    An unmapped value falls through to the number, so a priority class
    Windows adds later stays visible.

    Display only: the level driving the cell colour is computed upstream on
    the raw value, since the ``nice_*`` limits are POSIX nice numbers.
    """
    if WINDOWS:
        label = _WINDOWS_NICE_LABELS.get(value)
        if label is not None:
            return label.rjust(_W_NI)
    return _format_int(value, _W_NI, signed=False)


def _format_cpu_num(value: Any) -> str:
    """v4 parity: the core number, or ``-`` when unknown or negative."""
    if isinstance(value, int) and value >= 0:
        return f"{value:>{_W_CPU_NUM}}"
    return "-".rjust(_W_CPU_NUM)


def _format_username(value: Any) -> str:
    text = str(value) if value is not None else "?"
    if len(text) > _W_USER:
        return text[: _W_USER - 1] + "+"
    return text.ljust(_W_USER)


def _format_cpu_time(item: dict[str, Any], width: int) -> str:
    """Render ``cpu_times.user + cpu_times.system`` as v4-style TIME+.

    Same rules as v4 ``_get_process_curses_cpu_times``:
    - ``hours > 99``           → ``{hours}h`` (left-padded to width).
    - ``0 < hours < 100``      → ``{H}h{MM:SS}``  (e.g. ``1h05:30``).
    - ``hours == 0``           → ``{M}:{SS}``    (e.g. ``5:30``).
    - Missing / unparsable     → ``?``.
    """
    raw = item.get("cpu_times")
    user = system = None
    if isinstance(raw, dict):
        user = raw.get("user")
        system = raw.get("system")
    elif isinstance(raw, (tuple, list)) and len(raw) >= 2:
        user, system = raw[0], raw[1]
    try:
        total = float(user) + float(system)
    except (TypeError, ValueError):
        return "?".rjust(width)
    if total < 0:
        return "?".rjust(width)
    total_int = int(total)
    minutes, seconds = divmod(total_int, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 99:
        text = f"{hours}h"
    elif hours > 0:
        text = f"{hours}h{minutes:02d}:{seconds:02d}"
    else:
        text = f"{minutes}:{seconds:02d}"
    return text.rjust(width)


def _format_bytes(value: Any, width: int) -> str:
    """Render a byte count as a fixed-width human-readable string (K/M/G/T)."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "?".rjust(width)
    if n < 0:
        return "?".rjust(width)
    for suffix, scale in (("T", 1024**4), ("G", 1024**3), ("M", 1024**2), ("K", 1024)):
        if n >= scale:
            v = n / scale
            return (f"{v:.1f}{suffix}" if v < 100 else f"{int(v)}{suffix}").rjust(width)
    return f"{int(n)}B".rjust(width)


# ----------------------------------------------------------- domain accessors


def _memory_info_field(item: dict[str, Any], field: str) -> Any:
    raw = item.get("memory_info")
    if isinstance(raw, dict):
        return raw.get(field)
    return None


def _io_rate(item: dict[str, Any], read: bool) -> tuple[Any, bool]:
    """Return (rate_value_or_None, is_unknown).

    Engine convention: ``io_counters = [r_new, w_new, r_old, w_old, io_tag]``.
    ``io_tag == 0`` means access denied **or** first observation for the
    pid — caller renders ``?``.
    """
    raw = item.get("io_counters")
    if not isinstance(raw, list) or len(raw) < 5:
        return (None, True)
    io_tag = raw[4]
    if io_tag != 1:
        return (None, True)
    elapsed = item.get("time_since_update")
    try:
        elapsed_f = float(elapsed)
    except (TypeError, ValueError):
        return (None, True)
    if elapsed_f <= 0:
        return (None, True)
    new_idx, old_idx = (0, 2) if read else (1, 3)
    try:
        delta = float(raw[new_idx]) - float(raw[old_idx])
    except (TypeError, ValueError):
        return (None, True)
    if delta < 0:
        delta = 0.0
    return (delta / elapsed_f, False)


def _split_cmdline(item: dict[str, Any]) -> tuple[str, str, str]:
    """v4 parity ``split_cmdline`` — returns (path, cmd, args).

    - cmdline missing or empty → (``""``, ``name`` if known else ``""``, ``""``).
    - cmdline[0] starts with the bare process name (psutil's ``name``) →
      treat cmdline[0] as the command (no path split).
    - Else ``os.path.split(cmdline[0])`` separates ``path`` and ``cmd``.
    - Arguments are ``" ".join(cmdline[1:])``.
    """
    cmdline = item.get("cmdline")
    name = str(item.get("name") or "")
    if not isinstance(cmdline, list) or not cmdline:
        return ("", name, "")
    head = str(cmdline[0])
    if name and head.startswith(name):
        path, cmd = "", head
    else:
        path, cmd = os.path.split(head)
    args = " ".join(str(t) for t in cmdline[1:] if t is not None)
    return (path, cmd, args)


# ----------------------------------------------------------- cell builders


def irix_cores(payload: Any, view: dict[str, Any] | None) -> int | None:
    """The divisor of the `0` key's Irix mode, or None when it is off.

    v4 `disable_irix` divides each process' CPU% by the logical core count
    (`processlist/__init__.py:361`); the model publishes that count as
    `cpucore`. A payload without it (an older server) leaves the mode inert
    rather than dividing by a guess.
    """
    if not (view or {}).get("load_irix") or not isinstance(payload, dict):
        return None
    cores = payload.get("cpucore")
    return cores if isinstance(cores, int) and cores > 0 else None


def irix_cpu_label(cores: int | None, wide: str) -> str:
    """v4's CPU header: `CPU%/<n>` under ten cores, `wide` from ten up."""
    if cores is None:
        return "CPU%"
    return f"CPU%/{cores}" if cores < 10 else wide


def irix_value(value: Any, cores: int | None) -> Any:
    """Divide a CPU% by the core count in Irix mode (colour stays the raw level's)."""
    if cores is None or not isinstance(value, (int, float)):
        return value
    return value / cores


def _percent_cell(value: Any, level_entry: dict[str, Any] | None, width: int) -> Cell:
    text = _format_percent(value, width)
    if isinstance(level_entry, dict):
        role = _LEVEL_TO_ROLE.get(level_entry.get("level"), ColorRole.DEFAULT)
        return Cell(text=text, color=role, prominent=bool(level_entry.get("prominent")))
    return Cell(text=text)


def _level_text_cell(text: str, level_entry: dict[str, Any] | None) -> Cell:
    if isinstance(level_entry, dict):
        role = _LEVEL_TO_ROLE.get(level_entry.get("level"), ColorRole.DEFAULT)
        return Cell(text=text, color=role, prominent=bool(level_entry.get("prominent")))
    return Cell(text=text)


def _io_cell(value: Any, is_unknown: bool, width: int) -> Cell:
    if is_unknown:
        return Cell(text="?".rjust(width))
    return Cell(text=_format_bytes(value, width))


def _command_cells(
    item: dict[str, Any], short_name: bool = True, offset: int = 0, name_only: bool = False
) -> list[Cell]:
    """Render the command as bold cmd + plain args.

    - ``short_name=True`` (default, v4 short view): the ``/path/to/``
      prefix of ``cmdline[0]`` is stripped via ``split_cmdline`` — only
      the executable name (bold) + arguments are shown.
    - ``short_name=False`` (v4 ``/`` hotkey full view): when the stripped
      path is a real directory, it is prepended as a plain ``path + os.sep``
      cell before the bold cmd (mirrors v4 ``_get_process_curses_cmdline``,
      including the ``os.path.isdir`` guard so a bogus path is not shown).

    ``offset`` scrolls the ARGUMENTS horizontally (LEFT / RIGHT). The
    executable name — and its path prefix in full mode — stays put: it is the
    part that identifies the row, and scrolling the whole cell would push it
    off the left edge. A ``…`` replaces the leading space once the offset is
    non-zero, exactly as v4 does
    (``processlist/__init__.py:566-567``).

    Empty / missing cmdline falls back to the kernel-thread convention
    ``[name]`` (no bold) — kthreads have no cmdline in ``/proc``. ``name_only``
    (``cmdline_not_collected``): the bold name, whatever the process.
    """
    if name_only:
        return [Cell(text=str(item.get("name") or ""), bold=True)]
    cmdline = item.get("cmdline")
    if not isinstance(cmdline, list) or not cmdline:
        name = str(item.get("name") or "")
        return [Cell(text=f"[{name}]" if name else "")]
    path, cmd, args = _split_cmdline(item)
    cells: list[Cell] = []
    if not short_name and path and os.path.isdir(path):
        # Plain path prefix, with the bold command glued flush after it so
        # it reads "/usr/bin/python3" (no space between path and exe name).
        cells.append(Cell(text=path + os.sep))
        cells.append(Cell(text=cmd, bold=True, glue=True))
    else:
        cells.append(Cell(text=cmd, bold=True))
    if offset > 0:
        # A scrolled row whose arguments have run out shows the marker alone,
        # rather than silently losing the column: the user can see that the
        # text is off to the left and scroll back. Glued: the `…` takes the
        # separator's column, as it takes v4's leading space, so the very
        # first step already moves the arguments.
        cells.append(Cell(text="…" + args[offset:], glue=True))
    elif args:
        # No leading space: the painter already inserts one separator space
        # between this cell and the command (single space, not double).
        cells.append(Cell(text=args))
    return cells


# v4 `get_headers` (`processlist/__init__.py:719-726`), labels included: the
# Linux scheduling class, and Windows' own 0/1/2 with different meanings. The
# "Class is " prefix lives in the values, as it does there, so the mapping is
# a flat lookup rather than a lookup plus a special case for the default.
_IONICE_CLASSES = {
    0: "No specific I/O priority",
    1: "Class is Real Time",
    2: "Class is Best Effort",
    3: "Class is IDLE",
}
_IONICE_CLASSES_WINDOWS = {
    0: "Class is Very Low",
    1: "Class is Low",
    2: "No specific I/O priority",
}


def _ionice_text(ionice: Any) -> str | None:
    """v4's IO-nice line, which v4 itself never renders.

    `maybe_add_ionice_line` (`processlist/__init__.py:728-742`) guards on
    `hasattr(prog['ionice'], 'ioclass')` — but the engine stores
    `namedtuple_to_dict(proc)` (`processes.py:669`), so by render time psutil's
    `pionice` namedtuple is a plain **dict**, which has no `.ioclass`. The
    guard is therefore always False. Verified against the live engine, not
    inferred: it yields `{'ioclass': <IOPriority...: 0>, 'value': 0}`.

    v5 reads the dict, so the line appears.
    """
    if not isinstance(ionice, dict):
        return None
    ioclass = ionice.get("ioclass")
    if ioclass is None:
        return None
    table = _IONICE_CLASSES_WINDOWS if WINDOWS else _IONICE_CLASSES
    label = table.get(int(ioclass), f"Class is {int(ioclass)}")
    value = ionice.get("value")
    if isinstance(value, int) and value != 0:
        label += f" (value {value}/7)"
    return label


def _mmm(payload: dict[str, Any], prefix: str) -> str:
    """v4's `{: >7.1f}` min/max/mean triple."""
    return "{: >7.1f}{: >7.1f}{: >7.1f}%".format(
        payload.get(f"{prefix}_min") or 0.0,
        payload.get(f"{prefix}_max") or 0.0,
        payload.get(f"{prefix}_mean") or 0.0,
    )


def _mmm_bytes(payload: dict[str, Any], prefix: str) -> str:
    """The min/max/mean triple for a byte count (RES)."""
    return "".join(_format_bytes(payload.get(f"{prefix}_{k}") or 0, 7) for k in ("min", "max", "mean"))


def _pinned_title(payload: dict[str, Any]) -> str:
    """The pinned process' command line (with its arguments), else its name."""
    cmdline = payload.get("cmdline")
    if isinstance(cmdline, list) and cmdline:
        return " ".join(str(a) for a in cmdline)
    return str(payload.get("name") or "?")


_PINNED_LABEL = "Pinned task:"
_UNPIN_HINT = "(ENTER to unpin)"


def _extended_rows(payload: dict[str, Any], width: int | None = None) -> list[Row]:
    """The `e` block (2.X-b3), mirroring v4's four lines.

    v4: `_msg_curse_extended_process_thread`
    (`processlist/__init__.py:794-812`) — a pinned title, CPU min/max/mean with
    affinity and IO nice, MEM min/max/mean with the memory breakdown and swap,
    then the Open counters.
    """
    name = _pinned_title(payload)
    if isinstance(width, int):
        # Keep the unpin hint on screen: the command gives way, not the hint
        # (two cells of one-space separators between the three).
        room = width - len(_PINNED_LABEL) - len(_UNPIN_HINT) - 2
        if len(name) > room:
            name = name[: room - 1] + "…" if room > 1 else ""
    rows: list[Row] = [
        Row(
            cells=[
                Cell(text=_PINNED_LABEL, color=ColorRole.HEADER),
                Cell(text=name, underline=True),
                Cell(text=_UNPIN_HINT),
            ]
        )
    ]

    cpu: list[Cell] = [Cell(text=" CPU Min/Max/Mean:"), Cell(text=_mmm(payload, "cpu"), color=ColorRole.OK)]
    affinity = payload.get("cpu_affinity")
    if isinstance(affinity, list):
        cpu += [Cell(text="Affinity:"), Cell(text=f"{len(affinity)} cores", color=ColorRole.OK)]
    ionice = _ionice_text(payload.get("ionice"))
    if ionice:
        cpu += [Cell(text="IO nice:"), Cell(text=ionice, color=ColorRole.OK)]
    rows.append(Row(cells=cpu))

    mem: list[Cell] = [Cell(text=" RES Min/Max/Mean:"), Cell(text=_mmm_bytes(payload, "memory"), color=ColorRole.OK)]
    info = payload.get("memory_info")
    if isinstance(info, dict) and info:
        mem.append(Cell(text="Memory info:"))
        for key, val in info.items():
            mem += [Cell(text=_format_bytes(val, 0), color=ColorRole.OK), Cell(text=str(key))]
    swap = payload.get("memory_swap")
    if isinstance(swap, int):
        mem += [Cell(text=_format_bytes(swap, 0), color=ColorRole.OK), Cell(text="swap")]
    rows.append(Row(cells=mem))

    opened: list[Cell] = [Cell(text=" Open:")]
    for key in ("num_threads", "num_fds", "num_handles", "tcp", "udp"):
        val = payload.get(key)
        if val is not None:
            opened += [Cell(text=str(val), color=ColorRole.OK), Cell(text=key.replace("num_", ""))]
    rows.append(Row(cells=opened))
    return rows


# The aggregate columns of the filtered summary, in the order v4 draws them
# (`processlist/__init__.py:909-1000`). `io` is derived from the rate the row
# renderer already computes, not from the raw counters v4 re-differences.
_SUMMARY_KEYS: tuple[str, ...] = ("cpu_percent", "memory_percent", "vms", "rss", "read", "write")


def summarise(items: list[dict[str, Any]]) -> dict[str, float]:
    """Sum the aggregate columns over `items`. Pure.

    v4 keeps the running min/max on the plugin INSTANCE, which makes its
    renderer stateful (`mmm_min`/`mmm_max`). Here the sum is all the renderer
    computes; the memory across frames belongs to whoever owns the view.
    """
    totals = dict.fromkeys(_SUMMARY_KEYS, 0.0)
    for item in items:
        for key, value in (
            ("cpu_percent", item.get("cpu_percent")),
            ("memory_percent", item.get("memory_percent")),
            ("vms", _memory_info_field(item, "vms")),
            ("rss", _memory_info_field(item, "rss")),
        ):
            if isinstance(value, (int, float)):
                totals[key] += float(value)
        for key, read in (("read", True), ("write", False)):
            rate, unknown = _io_rate(item, read=read)
            # `unknown` is the contract (`_io_rate` returns `(None, True)`),
            # so testing the type as well would be belt-and-braces over our
            # own function two screens up -- and it would make a dropped
            # `unknown` check invisible, since None fails the type test too.
            if not unknown:
                totals[key] += float(rate)
    return totals


def _total_cell(key: str, totals: dict[str, float]) -> Cell | None:
    """The aggregate cell for a column that has a total, or None."""
    if key == "CPU%":
        text = _format_percent(totals["cpu_percent"], _W_CPU)
    elif key == "MEM%":
        text = _format_percent(totals["memory_percent"], _W_MEM)
    elif key == "VIRT":
        text = _format_bytes(totals["vms"], _W_VIRT)
    elif key == "RES":
        text = _format_bytes(totals["rss"], _W_RES)
    elif key == "R/s":
        text = _format_bytes(totals["read"], _W_IO)
    elif key == "W/s":
        text = _format_bytes(totals["write"], _W_IO)
    else:
        return None
    return Cell(text=text, color=ColorRole.CAREFUL)


def _summary_row(label: str, totals: dict[str, float], active: list[str], pid_width: int, note: str = "") -> Row:
    """One aggregate row, aligned to the columns still on screen."""
    cells: list[Cell] = []
    blank_widths = {
        "PID": pid_width,
        "USER": _W_USER,
        "THR": _W_THR,
        "NI": _W_NI,
        "S": _W_STATUS,
        "TIME+": _W_TIME,
        "CPU": _W_CPU_NUM,
    }
    for key in _FIXED_COL_KEYS:
        if key not in active:
            continue
        total_cell = _total_cell(key, totals)
        if total_cell is not None:
            cells.append(total_cell)
        else:
            blank_width = blank_widths.get(key, 1)
            cells.append(Cell(text=" " * blank_width))
    cells.append(Cell(text=f"< {label}"))
    if note:
        cells.append(Cell(text=note))
    return Row(cells=cells)


def _summary_rows(summary: dict[str, Any], active: list[str], pid_width: int) -> list[Row]:
    """v4's three aggregate rows under a filtered process table.

    Drawn only when a filter is on -- which is also why `M` could not ship
    before this chantier: v4 reads its reset flag INSIDE
    `if glances_processes.process_filter is not None`
    (`processlist/__init__.py:648-650`).
    """
    rows = [Row(cells=[Cell(text="_" * 24, color=ColorRole.CAREFUL)])]
    for label, note in (("current", ""), ("min", "('M' to reset)"), ("max", "('M' to reset)")):
        totals = summary.get(label)
        if isinstance(totals, dict):
            rows.append(_summary_row(label, totals, active, pid_width, note))
    return rows


def process_extra_rows(view: dict[str, Any] | None) -> int:
    """Every row the process block carries beyond its header and its data.

    The vertical solver (`curses_renderer.plan_right_column`) models an
    elastic block as "one line per data row plus one header"; the `e` block
    and the filtered summary both break that, so their cost is DECLARED
    rather than left to overflow the body. One function, because the solver
    wants one number.
    """
    view = view or {}
    height = extended_block_height(view.get("extended_process"))
    if view.get("process_focus"):
        height += 1
    summary = view.get("filter_summary")
    if isinstance(summary, dict) and summary:
        height += len(_summary_rows(summary, [], _W_PID_DEFAULT))
    return height


def extended_block_height(payload: Any) -> int:
    """Rows the `e` block adds on top of the process table, 0 when off.

    The vertical solver (`curses_renderer.plan_right_column`) models an
    elastic block as "one line per data row plus one header". The `e` block
    breaks that, so the solver is TOLD its cost rather than left to overflow
    by it. Derived by building the rows, not by a constant a future line
    would silently invalidate.
    """
    if not isinstance(payload, dict) or not payload:
        return 0
    return len(_extended_rows(payload))


def _select(cells: list[Cell]) -> list[Cell]:
    """Decorate the cursor-selected row's command cells (2.X-b).

    v4 marks the SAME cells and nothing else, with `PROCESS_SELECTED` =
    ``OK | A_UNDERLINE`` (`processlist/__init__.py:553`,
    `outputs/glances_colors.py:154`) — an underlined green command, not a
    reverse-video bar. `Cell.underline` already exists for the sort-column
    header, so this needs no new field and no new colour role.
    """
    return [replace(cell, color=ColorRole.OK, underline=True) for cell in cells]


def _pid_width(items: list[dict[str, Any]]) -> int:
    width = len(str(max((int(i.get("pid") or 0) for i in items), default=0)))
    return max(width, 4)


def config_hidden_columns(payload: Any) -> set[str]:
    """The columns the ``[processlist]`` options hide, in both process views."""
    if not isinstance(payload, dict):
        return set()
    hidden = {column for stat in payload.get("disable_stats") or [] for column in _STAT_COLUMNS.get(stat, [])}
    if payload.get("disable_virtual_memory"):
        hidden.add("VIRT")
    return hidden


def cmdline_not_collected(payload: Any) -> bool:
    """``[processlist] disable_stats=cmdline``: ``Command`` shows the process name."""
    return isinstance(payload, dict) and "cmdline" in (payload.get("disable_stats") or [])


def _visible_fixed_keys(available_width: int, pid_width: int, hidden: set[str]) -> list[str]:
    """Return the fixed-column keys that fit at ``available_width``.

    Drops columns in ``_DROP_ORDER`` (a→h) until the flexible ``Command``
    column has at least ``_MIN_COMMAND_WIDTH`` characters (or all droppable
    columns are gone). ``available_width`` is the painted processlist width
    (``view["right_width"]``); ``pid_width`` is the dynamic PID column
    width. ``CPU%``/``MEM%``/``R/s``/``W/s`` are never dropped.
    ``hidden`` (``config_hidden_columns``) is removed BEFORE the cascade, so
    the width it frees goes to ``Command``.
    """
    widths = {
        "CPU%": _W_CPU,
        "MEM%": _W_MEM,
        "VIRT": _W_VIRT,
        "RES": _W_RES,
        "PID": pid_width,
        "USER": _W_USER,
        "THR": _W_THR,
        "NI": _W_NI,
        "S": _W_STATUS,
        "TIME+": _W_TIME,
        "R/s": _W_IO,
        "W/s": _W_IO,
        "CPU": _W_CPU_NUM,
    }
    active = [k for k in _FIXED_COL_KEYS if k not in hidden]

    def command_space() -> int:
        used = sum(widths[k] for k in active)
        n_cells = len(active) + 1  # + Command
        return available_width - used - (n_cells - 1)  # painter separators

    for key in _DROP_ORDER:
        if command_space() >= _MIN_COMMAND_WIDTH:
            break
        if key in active:
            active.remove(key)
    return active


# ----------------------------------------------------------- entry point


def render(
    payload: dict[str, Any],
    fields_desc: dict[str, dict[str, Any]],
    view: dict[str, Any] | None = None,
) -> list[Row]:
    """Render the processlist plugin's process table.

    ``view`` (optional, supplied by the TUI) carries the active engine
    ``sort_key`` — used to underline the sorted column header (v4 'SORT'
    decoration). Absent ``view`` (export / tests) → no column is marked.
    """
    sort_key = (view or {}).get("sort_key")
    short_name = (view or {}).get("process_short_name", True)
    command_offset = (view or {}).get("command_offset") or 0
    available = (view or {}).get("right_width")
    # Absent (export, tests, `--disable-cursor`) → no row is decorated, which
    # is the pre-2.X-b output byte for byte.
    cursor = (view or {}).get("cursor_position")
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

    pid_width = _W_PID_DEFAULT
    items: list[dict[str, Any]] = []

    if isinstance(payload, dict):
        raw_items = payload.get("data")
        if isinstance(raw_items, list):
            items = [i for i in raw_items if isinstance(i, dict)]
            if items:
                pid_width = _pid_width(items)

    budget = row_budget(view, "processlist", _MAX_ROWS)
    if isinstance(budget, int) and budget <= 0:
        # Step l of the vertical cascade: an active alert needs the room, so
        # the block goes entirely — header included (parity with `containers`).
        return []

    # The `e` block (2.X-b3), above the table as in v4. Its cost is declared
    # to the vertical solver through `extended_block_height`, which is why
    # nothing is subtracted from the budget here: the budget the solver hands
    # back has already paid for these rows.
    extended = (view or {}).get("extended_process")
    extended_rows = _extended_rows(extended, available) if isinstance(extended, dict) and extended else []

    raw_levels = payload.get("_levels") if isinstance(payload, dict) else None
    levels_index = raw_levels if isinstance(raw_levels, dict) else {}

    # Responsive columns: which of the 13 fixed columns are visible (minus the
    # ones the config hides). Absent
    # ``right_width`` (export / tests / non-int) → keep all 13 (byte-identical
    # to the historical output, locked by ``test_no_width_keeps_all_columns``).
    hidden = config_hidden_columns(payload)
    name_only = cmdline_not_collected(payload)
    if isinstance(available, int):
        active = _visible_fixed_keys(available, pid_width, hidden)
    else:
        active = [k for k in _FIXED_COL_KEYS if k not in hidden]
    active_set = set(active)

    def _filter_fixed(cells: list[Cell]) -> list[Cell]:
        """Keep only the fixed cells whose key is active, preserving order."""
        return [cell for cell, key in zip(cells, _FIXED_COL_KEYS) if key in active_set]

    header_fixed = [
        _header("CPU%", _W_CPU, text=irix_cpu_label(cores, "CPUi")),
        _header("MEM%", _W_MEM),
        _header("VIRT", _W_VIRT),
        _header("RES", _W_RES),
        _header("PID", pid_width),
        _header("USER", _W_USER, ljust=True),
        _header("THR", _W_THR),
        _header("NI", _W_NI),
        _header("S", _W_STATUS),
        _header("TIME+", _W_TIME),
        _header("R/s", _W_IO),
        _header("W/s", _W_IO),
        _header("CPU", _W_CPU_NUM),
    ]
    header_cells = _filter_fixed(header_fixed) + [_header("Command", len("Command"))]
    rows: list[Row] = [*extended_rows, Row(cells=header_cells)]
    # `--process-focus`: v4 names the filters above the column header
    # (`processlist/__init__.py:844-847`), so a narrowed list never passes
    # for the whole machine. Its row is declared in `process_extra_rows`.
    focus = (view or {}).get("process_focus")
    if focus:
        rows.insert(len(extended_rows), Row(cells=[Cell(text="Focus on following processes: " + ", ".join(focus))]))

    # `_MAX_ROWS` is the nominal fallback; the TUI publishes a height-driven
    # budget in `view["row_budget"]` which may be lower (short terminal) or
    # higher (tall terminal — the list fills the screen).
    for position, item in enumerate(items[:budget]):
        pid = item.get("pid")
        pid_levels = levels_index.get(pid) if isinstance(levels_index, dict) else None
        pid_levels = pid_levels if isinstance(pid_levels, dict) else {}

        r_rate, r_unknown = _io_rate(item, read=True)
        w_rate, w_unknown = _io_rate(item, read=False)
        status_letter = str(item.get("status") or "?")[:1].rjust(_W_STATUS)
        nice_text = _format_nice(item.get("nice"))

        fixed_cells = [
            _percent_cell(irix_value(item.get("cpu_percent"), cores), pid_levels.get("cpu_percent"), _W_CPU),
            _percent_cell(item.get("memory_percent"), pid_levels.get("memory_percent"), _W_MEM),
            Cell(text=_format_bytes(_memory_info_field(item, "vms"), _W_VIRT)),
            Cell(text=_format_bytes(_memory_info_field(item, "rss"), _W_RES)),
            Cell(text=_format_int(pid, pid_width)),
            Cell(text=_format_username(item.get("username"))),
            Cell(text=_format_int(item.get("num_threads"), _W_THR)),
            _level_text_cell(nice_text, pid_levels.get("nice")),
            _level_text_cell(status_letter, pid_levels.get("status")),
            Cell(text=_format_cpu_time(item, _W_TIME)),
            _io_cell(r_rate, r_unknown, _W_IO),
            _io_cell(w_rate, w_unknown, _W_IO),
            Cell(text=_format_cpu_num(item.get("cpu_num"))),
        ]
        command_cells = _command_cells(item, short_name, command_offset, name_only)
        if cursor == position:
            command_cells = _select(command_cells)
        rows.append(Row(cells=_filter_fixed(fixed_cells) + command_cells))

    # v4's aggregate rows, under the table and only while a filter is on.
    summary = (view or {}).get("filter_summary")
    if isinstance(summary, dict) and summary:
        rows.extend(_summary_rows(summary, active, pid_width))

    return rows
