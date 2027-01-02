#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — base class for export modules (architecture §7).

The v5 counterpart of v4's ``glances/exports/export.py``. Three
responsibilities:

1. **Config access** — ``load_conf()`` reads an exporter's section from
   ``GlancesConfig``, mirroring the v4 helper of the same name.
2. **Wire format** — ``build_export()`` and ``normalize_for_influxdb()``
   are ported verbatim from v4 so that field names reaching a backend are
   unchanged. Users' dashboards are keyed on those names.
3. **Payload preparation** — two v5-specific steps the v4 code did not
   need: injecting the ``key`` field (v5 store payloads do not carry one)
   and merging the plugin's config section as flat limits.

``update()`` and ``export()`` are SYNCHRONOUS on purpose. Every backend
client is blocking (file IO, influxdb-client, prometheus-client), so the
coroutine boundary lives one level up: ``AsyncScheduler._export_loop()``
calls ``await asyncio.to_thread(exporter.update, plugins)`` once per
exporter per tick. Architecture §7.3 promises an async ``update()``; that
promise is superseded by design §4.2 — an ``async def`` whose body is
entirely blocking would still need a finer-grained ``to_thread`` for no
gain.
"""

from __future__ import annotations

import ipaddress
import re
import threading
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar

from glances.config import _URL_CREDENTIALS_RE, GlancesConfig
from glances.globals import json_dumps
from glances.logger import logger

if TYPE_CHECKING:
    import argparse

    from glances.plugins.plugin.base import GlancesPluginBase

# Hard-coded fallback, matching the scheduler's own. Used only when neither
# [export] refresh nor [global] refresh is set. Not imported from
# glances.scheduler — a copy lives there too, kept separate on purpose so
# the scheduler does not need a module-top `import glances.exports`, which
# would add fastapi/uvicorn-adjacent import cost to TUI startup.
_DEFAULT_REFRESH_TIME = 2.0


def resolve_export_refresh(config: GlancesConfig, global_refresh: float | None = None) -> float:
    """Resolve `[export] refresh`, floored at the global refresh.

    Exporting faster than the plugins are polled duplicates points in the
    backend without adding information, so a lower value is clamped up
    rather than honoured. Absent key → the global cadence, which is v4's
    effective behaviour (v4 exports once per collection cycle).

    `global_refresh` lets the scheduler pass the value it already resolved
    through its own `refresh` / `refresh_time` precedence chain. Callers
    outside the scheduler omit it and get the same chain applied here.
    """
    if global_refresh is None:
        global_refresh = _DEFAULT_REFRESH_TIME
        for key in ("refresh", "refresh_time"):
            try:
                candidate = float(config.get("global", key, -1.0))
            except (TypeError, ValueError):
                continue
            if candidate > 0:
                global_refresh = candidate
                break

    try:
        value = float(config.get("export", "refresh", -1.0))
    except (TypeError, ValueError):
        return global_refresh
    if value <= 0:
        return global_refresh
    if value < global_refresh:
        logger.warning(
            "[export] refresh=%s is faster than the global refresh (%s) — clamped to %s",
            value,
            global_refresh,
            global_refresh,
        )
        return global_refresh
    return value


def url_host(host: str) -> str:
    """`host` as it goes in a URL: an IPv6 address between brackets.

    `http://::1:9200` is not a URL that requests, pika or elasticsearch can
    parse; `http://[::1]:9200` is. A `user:password@` in front of the
    address is kept, and a host name, an IPv4 address or an address already
    in brackets is returned as is.
    """
    userinfo, at, address = host.rpartition("@")
    try:
        ipaddress.IPv6Address(address)
    except ValueError:
        return host
    return f"{userinfo}{at}[{address}]"


class GlancesExportBase(ABC):
    """Base class every v5 export module derives from."""

    export_name: ClassVar[str] = ""
    """Short identifier — "csv", "influxdb2". Matches the directory suffix
    (``glances/exports/glances_<export_name>/``) and the CLI token accepted
    by ``--export``."""

    # One-shot snapshots can wait for the first collection. Other backends
    # may infer column types from the first non-empty batch.
    WAIT_FOR_FIRST_UPDATE: ClassVar[bool] = False

    # Numeric backends can keep booleans distinct from the strings "true" and "false".
    _PRESERVE_BOOLEANS: ClassVar[bool] = False

    # Set by InfluxDB-family subclasses via load_conf(); read by normalize_for_influxdb().
    tags: str | None = None
    hostname: str | None = None

    def __init__(self, config: GlancesConfig, args: argparse.Namespace | None = None) -> None:
        self.config = config
        self.args = args

        # Mandatory for most export modules; subclasses overwrite via load_conf().
        self.host: Any = None
        self.port: Any = None

        # Common [export] section (v4: load_common_conf).
        # GlancesConfig has no get_list_value(); passing a list default
        # routes the raw string through _coerce_list, which splits on commas.
        self.exclude_fields: list[str] = config.get("export", "exclude_fields", []) if config else []

        # Per-plugin flat limits, built once per plugin name (see _limits_for).
        self._limits_cache: dict[str, dict[str, Any]] = {}

        # Serialises update() against exit(). The scheduler cancels the
        # export task while it may be suspended at
        # `await asyncio.to_thread(exporter.update, plugins)` — cancellation
        # raises CancelledError at the await point but does not stop the
        # worker thread already running update(). stop() then calls exit()
        # concurrently. Held in the base, not per-subclass, so every future
        # exporter inherits the protection (see update()/exit() docstrings).
        self._lifecycle_lock = threading.Lock()

        logger.debug("Init v5 export module %s", self.export_name or type(self).__name__)

    # ------------------------------------------------------------- config

    def load_conf(
        self,
        section: str,
        mandatories: tuple[str, ...] = ("host", "port"),
        options: tuple[str, ...] = (),
    ) -> bool:
        """Load ``[section]`` into instance attributes.

        Returns False when the section is missing or a mandatory key is
        absent — a deliberate strengthening over v4, which silently continued
        with missing mandatories as None. The caller treats False as fatal
        (design §8).

        An optional key that is absent leaves the subclass's own default in
        place; it is NOT set to None.
        """
        if self.config is None or not self.config.has_section(section):
            logger.error("No %s configuration found", section)
            return False

        for opt in mandatories:
            value = self.config.get_value(section, opt)
            if value is None:
                logger.error("Error in the %s configuration (missing option %r)", section, opt)
                return False
            setattr(self, opt, value)

        for opt in options:
            value = self.config.get_value(section, opt)
            if value is not None:
                setattr(self, opt, value)

        logger.debug("Load %s section from the Glances configuration file", section)
        return True

    def _redact(self, error: Exception) -> str:
        """The error text, with the configured credentials masked."""
        # Exporters that authenticate store their credentials in `user` and
        # `password` (see load_conf); either may be unset.
        text = str(error)
        for secret in (getattr(self, "password", None), getattr(self, "user", None)):
            if secret:
                text = text.replace(secret, "***")
        return text

    def is_excluded(self, field: str) -> bool:
        """True when `field` matches one of ``[export] exclude_fields``."""
        return any(re.fullmatch(pattern, field, re.I) for pattern in self.exclude_fields)

    @staticmethod
    def parse_tags(tags: str | None) -> dict[str, str]:
        """Parse ``foo:bar,spam:eggs`` into a dict. Returns {} on malformed input."""
        if not tags:
            return {}
        try:
            return dict(x.split(":", 1) for x in tags.split(","))
        except ValueError:
            logger.info("Invalid tags passed: %s", tags)
            return {}

    # --------------------------------------------------------- wire format

    def build_export(self, stats: dict | list) -> tuple[list[str], list[Any]]:
        """Flatten a payload into parallel (names, values) lists.

        Ported verbatim from v4 ``GlancesExport.build_export``. Behaviour
        that looks like an oversight but is not:

        - the dict is NOT sorted — sorting broke several exporters (#3449);
        - by default booleans become the JSON strings "true"/"false", not 0/1;
        - a list value is joined with spaces rather than expanded.

        For a collection item, ``stats["key"]`` names the field holding the
        item's identity, and its VALUE becomes the ``<value>.`` prefix.
        ``GlancesExportBase._inject_key()`` puts that field there — v5 store
        payloads do not carry one.
        """
        export_names: list[str] = []
        export_values: list[Any] = []

        if isinstance(stats, dict):
            if "key" in stats and stats["key"] in stats:
                pre_key = "{}.".format(stats[stats["key"]])
            else:
                pre_key = ""
            for key, value in stats.items():
                key = str(key).lower()
                if isinstance(value, bool) and not self._PRESERVE_BOOLEANS:
                    value = json_dumps(value).decode()
                if isinstance(value, list):
                    value = " ".join([str(v) for v in value])
                if isinstance(value, dict):
                    item_names, item_values = self.build_export(value)
                    for item_name, item_value in zip(item_names, item_values):
                        full_name = pre_key + key + str(item_name)
                        if not self.is_excluded(full_name):
                            export_names.append(full_name)
                            export_values.append(item_value)
                else:
                    if self.is_excluded(pre_key + key):
                        continue
                    export_names.append(pre_key + key)
                    export_values.append(value)
        elif isinstance(stats, list):
            for item in stats:
                item_names, item_values = self.build_export(item)
                export_names += item_names
                export_values += item_values

        return export_names, export_values

    def normalize_for_influxdb(self, name: str, columns: list[str], points: list[Any]) -> list[dict[str, Any]]:
        """Convert flattened stats into InfluxDB measurements.

        Ported verbatim from v4 ``GlancesExport.normalize_for_influxdb``.
        Requires the subclass to define ``self.tags`` and ``self.hostname``.
        """
        ret: list[dict[str, Any]] = []

        # Converted to tags to avoid InfluxDB type mismatches and to allow filtering.
        FIELD_TO_TAG = ["name", "cmdline", "type"]
        # The AMP 'result' field is a string or a number depending on the AMP (#3419).
        # 'username' is always a string, but a bare numeric UID (e.g. '1000') would
        # otherwise be cast to a float below and clash with string usernames like
        # 'root' on a stricter backend such as InfluxDB 3 (#3802).
        FIELD_TO_STRING = ["result", "username"]

        data_dict = dict(zip(columns, points))

        # issue1871 — a '<x>.key' column marks '<x>' as a measurement identity.
        keys_list = item_keys(columns) or [None]

        for measurement in keys_list:
            if measurement is not None:
                # `eth0.100.rx` starts with `eth0.` too: leave the columns of a
                # longer item key (a VLAN next to its parent) to that item.
                longer = tuple(f"{k}." for k in keys_list if k.startswith(f"{measurement}."))
                fields = {
                    k[len(measurement) + 1 :]: data_dict[k]
                    for k in data_dict
                    if k.startswith(f"{measurement}.") and not k.startswith(longer)
                }
            else:
                fields = data_dict
            # A field with no value is not a measurement. v4 never met this
            # case -- its rate fields were DELETED on the first cycle; v5 keeps
            # them present with the value None, and roughly 46 optional fields
            # (unset thresholds, GPU sensors the hardware does not report, AMP
            # count bounds) stay None for the whole run. All three client
            # libraries skip a None field at serialisation anyway, but InfluxDB
            # 1.x then emits a tags-only line with no field at all, which the
            # server rejects and which costs that plugin its whole cycle. Drop
            # them here so the three exporters behave identically.
            fields = {k: v for k, v in fields.items() if v is not None}
            if not fields:
                continue
            for k in fields:
                if k in FIELD_TO_STRING:
                    # Keep these as strings, and skip the float cast below: it
                    # would turn a numeric-looking value such as the UID
                    # username '1000' into '1000.0'.
                    fields[k] = str(fields[k])
                    continue
                try:
                    fields[k] = float(fields[k])
                except (TypeError, ValueError):
                    try:
                        fields[k] = str(fields[k])
                    except (TypeError, ValueError):
                        pass
            tags = self.parse_tags(self.tags)
            tags["hostname"] = self.hostname
            if "hostname" in fields:
                fields.pop("hostname")
            if "key" in fields and fields["key"] in fields:
                tags[fields["key"]] = str(fields[fields["key"]])
                fields.pop(fields["key"])
            for k in FIELD_TO_TAG:
                if k in fields:
                    tags[k] = str(fields[k])
                    fields.pop(k)
            ret.append({"measurement": name, "tags": tags, "fields": fields})
        return ret

    # ---- payload preparation (v5-specific)

    # Config keys that are command templates, never metrics. Excluded from
    # the exported payload — see design §5.4. v4 exported them in clear text.
    _ACTION_KEY_MARKER = "_action"

    # v4 default: 3 points per second for one day.
    _DEFAULT_HISTORY_SIZE = 28800.0

    def _inject_key(self, plugin: GlancesPluginBase, payload: dict | list) -> dict | list:
        """Add the ``key`` field v4 payloads carried and v5 payloads do not.

        v4's ``build_export`` reads ``stats["key"]`` to learn which field
        holds an item's identity: it builds the ``<value>.`` prefix from it
        (``eth0.rx``) and emits a ``<value>.key`` column that
        ``normalize_for_influxdb`` uses to decide which fields become tags.

        v5 store payloads have no such field — the primary key is declared
        in ``fields_description`` (``primary_key: True``) and resolved into
        ``plugin._primary_key``. Without this injection, every interface's
        ``rx`` collapses onto a single unprefixed series and InfluxDB
        tagging degrades to hostname-only.

        Scalar plugins have no primary key and are returned unchanged.
        """
        primary_key = getattr(plugin, "_primary_key", None)
        if not primary_key or not isinstance(payload, list):
            return payload
        return [{**item, "key": primary_key} for item in payload]

    def _limits_for(self, plugin: GlancesPluginBase) -> dict[str, Any]:
        """Return the plugin's config section flattened v4-style.

        Shape: ``{"<plugin>_<option>": float | list[str]}`` plus
        ``history_size`` from ``[global]`` — the exact shape v4 builds in
        ``GlancesPluginModel.load_limits`` and merges into the exported
        payload, so field names reaching a backend are unchanged.

        Three departures from v4:

        - keys containing ``_action`` are skipped (design §5.4): they hold
          shell commands and Mustache templates, never measurements;
        - keys a secret is kept under (the names `/api/5/config` redacts:
          ``password``, ``token``, ``username``...) are skipped, and a URL
          value loses its credentials and query string (security audit
          2026-10-04, M10): a backend usually has wider readers than the
          host, and `[ip] public_password` or `[ports] web_N_url` went there
          in clear;
        - the result is cached per plugin name — the config does not change
          between ticks.

        This lives in the export layer, not on the plugin: the flat
        ``<plugin>_<key>`` form is an output-format convention. The plugin's
        own ``get_limits()`` answers a different question (effective
        thresholds, structured) for the REST API and MCP; the two must not
        be unified.

        The cache lives for the process's lifetime — nothing currently
        invalidates it. v5 has no config hot-reload story yet; if one ever
        lands, it must clear ``self._limits_cache``, or a changed threshold
        would keep exporting its stale value.
        """
        cached = self._limits_cache.get(plugin.plugin_name)
        if cached is not None:
            return cached

        try:
            history_size = self.config.get_float_value("global", "history_size", self._DEFAULT_HISTORY_SIZE)
        except ValueError:
            # An empty or non-numeric value must not stop the export
            history_size = self._DEFAULT_HISTORY_SIZE

        limits: dict[str, Any] = {"history_size": history_size}

        for option, _ in self.config.items(plugin.plugin_name):
            # Option names keep their case: test and export them lower-cased,
            # as v4 did, so `Critical_ACTION` stays out and `CRITICAL` is still
            # exported as `<plugin>_critical`.
            if self._ACTION_KEY_MARKER in option.lower() or GlancesConfig._is_secret_key(option):
                continue
            name = f"{plugin.plugin_name}_{option.lower()}"
            try:
                limits[name] = self.config.get_float_value(plugin.plugin_name, option)
            except ValueError:
                # Secrets go BEFORE the split: `https://bob:pa,ss@h/` split first
                # exported `ss@h/` (security audit 2026-10-17, R-4).
                raw = _without_url_secrets(str(self.config.get_value(plugin.plugin_name, option)))
                # Strip each item, like v4 `load_limits` (PR #3700): `status_ok=R, S, D`
                # is how a comma-separated value is normally written, and a bare split
                # exported ' S' and ' D' to the backend. Only the edges are trimmed, so
                # a value like `alias=sda1:System Disk` keeps its internal spaces.
                limits[name] = [item.strip() for item in raw.split(",")]

        self._limits_cache[plugin.plugin_name] = limits
        return limits

    def _merge_limits(self, plugin: GlancesPluginBase, payload: dict | list) -> dict | list:
        """Merge the flat limits into the payload, v4-style.

        ``<plugin>_disable`` is dropped, as v4 does — it describes the
        plugin's activation, not its measurements.
        """
        limits = dict(self._limits_for(plugin))
        limits.pop(f"{plugin.plugin_name}_disable", None)

        if isinstance(payload, list):
            return [{**item, **limits} for item in payload]
        return {**payload, **limits}

    # ---------------------------------------------------------- lifecycle

    def update(self, plugins: list[GlancesPluginBase]) -> None:
        """Export every exportable plugin's current stats. One tick's work.

        Called from ``AsyncScheduler._export_loop()`` inside a worker thread
        — this method and everything it calls may block.

        The registry arrives unfiltered: filtering on ``EXPORTABLE`` happens
        here, once, so the scheduler needs no knowledge of what an exporter
        cares about. Disabled plugins are already absent — ``discover_plugins()``
        never instantiates them.

        One plugin failing must not cost the others their tick, so each is
        guarded individually — the same isolation rule the plugin loop and
        the alerts ingest already follow.

        Holds ``self._lifecycle_lock`` for the whole call so a concurrent
        ``exit()`` (``AsyncScheduler.stop()`` after cancelling the export
        task) blocks until this tick finishes rather than tearing down
        backend resources — e.g. closing a file handle — while this thread
        is still writing to them.
        """
        with self._lifecycle_lock:
            for plugin in plugins:
                if not getattr(plugin, "EXPORTABLE", True):
                    continue
                try:
                    payload = plugin.get_export()
                    if not payload:
                        # Plugin registered but has not published yet (cycle 0),
                        # or genuinely empty (no container running). Nothing to send.
                        continue
                    payload = self._inject_key(plugin, payload)
                    payload = self._merge_limits(plugin, payload)
                    names, values = self.build_export(payload)
                    self.export(plugin.plugin_name, names, values)
                except Exception as e:
                    logger.warning(
                        "Export %s: plugin %s failed (%s)",
                        self.export_name,
                        plugin.plugin_name,
                        e,
                    )

    @abstractmethod
    def export(self, name: str, columns: list[str], points: list[Any]) -> None:
        """Write one plugin's flattened stats to the backend."""

    def exit(self) -> None:
        """Release backend resources. Called from ``AsyncScheduler.stop()``.

        Takes ``self._lifecycle_lock`` before doing anything, so a call
        arriving while ``update()`` is still running in its worker thread
        blocks until that tick completes — see ``update()``'s docstring for
        why this matters. A subclass overriding ``exit()`` to close its own
        backend resources gets this protection only by calling
        ``super().exit()`` FIRST, before its own teardown: acquiring and
        releasing the lock there is a barrier that waits for any in-flight
        ``update()`` to finish. Since the scheduler cancels the export task
        before ``stop()`` invokes ``exit()``, no new ``update()`` call can
        start once that barrier has passed, so the subclass's own teardown
        is then safe to run unprotected. A subclass that forgets to call
        ``super().exit()`` gets no protection at all.
        """
        with self._lifecycle_lock:
            logger.debug("Finalise v5 export interface %s", self.export_name)


# `?query#fragment` after a URL authority, up to the next whitespace: applied
# to a whole config value, so a token holding a comma goes with it.
_URL_QUERY_RE = re.compile(r"(?<=://)([^\s?#]*)[?#]\S*")


def item_keys(columns: list[str]) -> list[str]:
    """The items of a flattened collection: a `<item>.key` column marks each of them (issue #1871)."""
    return [c.rsplit(".", 1)[0] for c in columns if c.endswith(".key")]


def split_item(column: str, items: set[str]) -> list[str]:
    """Split `eth0.rx`, a column of a collection with these `items`, into `["eth0", "rx"]`.

    Both sides may hold dots: the item (VLAN `eth0.100`, mount point
    `/mnt/v1.2`), and the field when it is the threshold of such an item
    (`network_eth0.100_rx_careful`), as the limits are merged into every item.
    So the longest known item ends the key. The last dot does for a column
    without one, because `[export] exclude_fields` can leave `.key` out.
    """
    end = column.rfind(".")
    while end != -1:
        if column[:end] in items:
            return [column[:end], column[end + 1 :]]
        end = column.rfind(".", 0, end)
    return column.rsplit(".", 1)


def _without_url_secrets(value: str) -> str:
    """A config value without the credentials (``user:password@``), query string and fragment of its URL.

    Anything that is not a URL is returned as is. The query goes because it
    may carry a token (``?access_token=``), as the ports plugin's published
    URLs already do without it. Works on the WHOLE value, before any split
    on ``,``: a password or a token may hold a comma.
    """
    if "://" not in value:
        return value
    return _URL_QUERY_RE.sub(r"\1", _URL_CREDENTIALS_RE.sub("", value))
