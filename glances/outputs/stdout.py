#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — the stdout outputs: ``--stdout``, ``--stdout-json``, ``--stdout-csv``.

v4 formats (``glances/outputs/glances_stdout*.py``), fed from each plugin's
``get_export()`` — the filtered view exporters already use, so what a script
reads here is what a time-series database receives.

- ``--stdout cpu,mem.used,network.eth0.bytes_recv`` prints ``plugin: {...}``,
  ``plugin.attribute: value`` or, for a collection, ``plugin.<key>.attribute:
  value`` per item (all items unless a key is given); ``all`` prints every
  plugin (v4 ``getAll``).
- ``--stdout-json cpu,mem`` prints one JSON object per refresh, keyed by plugin.
- ``--stdout-csv cpu,mem.used`` prints a header line once both have collected,
  then one data line per refresh. A collection's columns are locked at
  header time: an item that disappears prints ``N/A``, one that appears later
  has no column (v4 parity).

The formatters are pure (``render_*``); ``Stdout`` is the thread that calls
them once per refresh. It has the TUI's lifecycle (``start``/``stop``/``join``)
so ``main.serve`` runs it in the TUI's place.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from glances.globals import CONTROL_CHARS_TO_QUESTION_MARK

logger = logging.getLogger(__name__)

_NA = "N/A"

# Seconds the CSV header waits for the first collection of the selected plugins.
# Longer than the TUI's start-up window: a plugin missing from the header has
# no column for the whole run.
_FIRST_COLLECTION_TIMEOUT = 30.0


def parse_selection(spec: str) -> list[tuple[str, str | None, str | None]]:
    """``"cpu,mem.used,network.eth0.bytes_recv"`` → ``[(plugin, key, attribute), ...]``."""
    out: list[tuple[str, str | None, str | None]] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        pieces = part.split(".")
        if len(pieces) == 1:
            out.append((pieces[0], None, None))
        elif len(pieces) == 2:
            out.append((pieces[0], None, pieces[1]))
        else:
            # The key may itself contain dots (a mount point, a disk alias):
            # the attribute is the last piece, the key everything between.
            out.append((pieces[0], ".".join(pieces[1:-1]), pieces[-1]))
    return out


def _item_key(item: dict[str, Any], pk: str | None) -> str:
    return str(item.get(pk)) if pk else "?"


def _csv_line(cells: list[str]) -> str:
    """Join the cells like the CSV export does.

    A cell holding a comma, a double quote or a line break is quoted, any other one is left as is.

    The writer keeps its default line terminator, stripped afterwards: with
    an empty one, Python 3.10 leaves a line break in a cell unquoted.
    """
    out = io.StringIO()
    csv.writer(out).writerow(cells)
    return out.getvalue().removesuffix("\r\n")


def render_plain(
    selection: list[tuple[str, str | None, str | None]],
    exports: dict[str, Any],
    primary_keys: dict[str, str | None],
) -> list[str]:
    """v4 ``GlancesStdout.update``: one line per selected stat."""
    lines: list[str] = []
    for plugin, key, attribute in selection:
        if plugin == "all":
            lines.append(f"all: {exports}")
            break
        if plugin not in exports:
            continue
        stat = exports[plugin]
        if attribute is None:
            lines.append(f"{plugin}: {stat}")
        elif isinstance(stat, dict):
            if attribute in stat:
                lines.append(f"{plugin}.{attribute}: {stat[attribute]}")
            else:
                logger.error("Can not display stat %s.%s (unknown attribute)", plugin, attribute)
        elif isinstance(stat, list):
            pk = primary_keys.get(plugin)
            for item in stat:
                ident = _item_key(item, pk)
                if key is not None and ident != key:
                    continue
                if attribute in item:
                    lines.append(f"{plugin}.{ident}.{attribute}: {item[attribute]}")
    return lines


def render_json(plugins: list[str], exports: dict[str, Any], errors: dict[str, str] | None = None) -> str:
    """v4 ``GlancesStdoutJson``: one object per refresh, keyed by plugin.

    A plugin whose export failed is listed under ``_errors`` (v4
    ``GlancesJSONSerializer(include_errors=True)``).
    """
    out: dict[str, Any] = {name: exports[name] for name in plugins if name in exports}
    failed = [{"error": True, "plugin": name, "message": errors[name]} for name in plugins if name in (errors or {})]
    if failed:
        out["_errors"] = failed
    return json.dumps(out, default=str)


class CsvRenderer:
    """v4 ``GlancesStdoutCsv``: a header line first, then data lines.

    Stateful by nature: the first call locks each collection's item order and
    field names, and every later line is aligned to that schema.
    """

    def __init__(self, selection: list[tuple[str, str | None]]) -> None:
        self.selection = selection
        self._layout: list[tuple[str, str | None, int]] | None = None
        self._keys: dict[str, list[str]] = {}
        self._fields: dict[str, dict[str, list[str]]] = {}
        self._dict_keys: dict[str, list[str]] = {}

    def render(self, exports: dict[str, Any], primary_keys: dict[str, str | None]) -> str:
        cells: list[str] = []
        if self._layout is None:
            self._layout = []
            for plugin, attribute in self.selection:
                if plugin not in exports:
                    continue
                header = self._header(plugin, attribute, exports[plugin], primary_keys.get(plugin))
                self._layout.append((plugin, attribute, len(header)))
                cells.extend(header)
        else:
            for plugin, attribute, width in self._layout:
                if plugin in exports:
                    cells.extend(self._data(plugin, attribute, exports[plugin], primary_keys.get(plugin)))
                else:
                    # A failed export must not shift later values into this plugin's columns.
                    cells.extend([_NA] * width)
        return _csv_line(cells)

    def _header(self, plugin: str, attribute: str | None, stat: Any, pk: str | None) -> list[str]:
        if attribute is not None:
            if isinstance(stat, dict):
                return [f"{plugin}.{attribute}"]
            if isinstance(stat, list):
                items = [i for i in stat if isinstance(i, dict)]
                self._keys[plugin] = [_item_key(i, pk) for i in items]
                self._fields[plugin] = {_item_key(i, pk): list(i) for i in items}
                return [f"{plugin}.{_item_key(i, pk)}.{attribute}" for i in items]
            return [f"{plugin}.{attribute}"]
        if isinstance(stat, dict):
            self._dict_keys[plugin] = list(stat)
            return [f"{plugin}.{k}" for k in stat]
        if isinstance(stat, list):
            items = [i for i in stat if isinstance(i, dict)]
            self._keys[plugin] = [_item_key(i, pk) for i in items]
            self._fields[plugin] = {_item_key(i, pk): list(i) for i in items}
            return [f"{plugin}.{_item_key(i, pk)}.{field}" for i in items for field in i]
        return [plugin]

    def _data(self, plugin: str, attribute: str | None, stat: Any, pk: str | None) -> list[str]:
        if attribute is not None:
            if isinstance(stat, dict):
                return [str(stat.get(attribute, _NA))]
            if isinstance(stat, list):
                current = {_item_key(i, pk): i for i in stat if isinstance(i, dict)}
                return [str(current.get(ident, {}).get(attribute, _NA)) for ident in self._keys.get(plugin, [])]
            return [str(stat.get(attribute, _NA)) if isinstance(stat, dict) else _NA]
        if isinstance(stat, dict):
            return [str(stat.get(k, _NA)) for k in self._dict_keys.get(plugin, [])]
        if isinstance(stat, list):
            current = {_item_key(i, pk): i for i in stat if isinstance(i, dict)}
            return [
                str(current.get(ident, {}).get(field, _NA))
                for ident in self._keys.get(plugin, [])
                for field in self._fields.get(plugin, {}).get(ident, [])
            ]
        return [str(stat)]


class Stdout(threading.Thread):
    """Print the selected stats once per refresh, until stopped.

    ``stop_after`` (``--stop-after``) counts PRINTS, not seconds, so a script
    asking for 3 lines gets exactly 3; ``on_quit`` then ends the process the
    way the TUI's `q` does.
    """

    def __init__(
        self,
        *,
        plugins: list[Any],
        refresh_interval: float,
        stdout: str | None = None,
        stdout_json: str | None = None,
        stdout_csv: str | None = None,
        stop_after: int | None = None,
        on_quit: Callable[[], None] | None = None,
        write: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(name="glances-stdout", daemon=True)
        self._plugins = {p.plugin_name: p for p in plugins}
        self._primary_keys = {p.plugin_name: getattr(p, "_primary_key", None) for p in plugins}
        self._refresh = max(0.1, float(refresh_interval))
        self._stop_after = stop_after
        self._on_quit = on_quit
        self._write = write or self._print
        self._stop_event = threading.Event()
        self._plain = parse_selection(stdout) if stdout else None
        self._json = [p for p, _, _ in parse_selection(stdout_json)] if stdout_json else None
        self._csv = CsvRenderer([(p, a) for p, _, a in parse_selection(stdout_csv)]) if stdout_csv else None

    @staticmethod
    def _print(text: str) -> None:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    def _wanted(self) -> set[str]:
        if self._plain is not None:
            if any(p == "all" for p, _, _ in self._plain):
                return set(self._plugins)
            return {p for p, _, _ in self._plain}
        if self._json is not None:
            return set(self._json)
        return {p for p, _ in self._csv.selection} if self._csv else set()

    def _exports(self) -> tuple[dict[str, Any], dict[str, str]]:
        out: dict[str, Any] = {}
        errors: dict[str, str] = {}
        for name in self._wanted():
            plugin = self._plugins.get(name)
            if plugin is None:
                continue
            try:
                out[name] = plugin.get_export()
            except Exception as exc:  # noqa: BLE001 -- one broken plugin must not end the stream
                logger.debug("stdout: %s.get_export() failed: %s", name, exc)
                errors[name] = str(exc)
        return out, errors

    def _emit(self, line: str) -> None:
        # A value drawn from the stats (a process name, a mount point) may
        # carry terminal control sequences: neutralised as the TUI does
        # (security audit 2026-10-17, B-15).
        self._write(line.translate(CONTROL_CHARS_TO_QUESTION_MARK))

    def output_once(self) -> None:
        """Print one refresh worth of output."""
        exports, errors = self._exports()
        if self._plain is not None:
            for line in render_plain(self._plain, exports, self._primary_keys):
                self._emit(line)
        elif self._json is not None:
            self._emit(render_json(self._json, exports, errors))
        elif self._csv is not None:
            self._emit(self._csv.render(exports, self._primary_keys))

    def _late_plugins(self) -> list[str]:
        """The selected plugins whose first collection is not over yet.

        One that found nothing (no GPU, no container) has published an empty
        list: it is not late.
        """
        return sorted(n for n in self._wanted() if n in self._plugins and not self._plugins[n].is_collected())

    def run(self) -> None:
        printed = 0
        deadline = time.monotonic() + _FIRST_COLLECTION_TIMEOUT
        # The first print waits one refresh, enough for most plugins to
        # collect once (v4 prints after its initial update).
        while not self._stop_event.wait(self._refresh):
            # The other formats show a slower plugin at a later refresh, but
            # the CSV header is printed only once.
            if self._csv is not None and printed == 0 and (late := self._late_plugins()):
                if time.monotonic() < deadline:
                    continue
                logger.warning("stdout: CSV header printed without waiting any longer for %s", ", ".join(late))
            try:
                self.output_once()
            except BrokenPipeError:
                # The reader (e.g. head) is done. Keep Python's final flush
                # from writing to the closed pipe a second time.
                if self._write is self._print:
                    with suppress(OSError), open(os.devnull, "w") as sink:
                        os.dup2(sink.fileno(), sys.stdout.fileno())
            else:
                printed += 1
                if self._stop_after is None or printed < self._stop_after:
                    continue
            if self._on_quit is not None:
                self._on_quit()
            return

    def stop(self) -> None:
        self._stop_event.set()
