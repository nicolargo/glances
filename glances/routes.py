#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 REST API routes (Phase 1.6).

Mounted under ``/api/5`` by ``glances.webserver.build_app``. All routes
read from objects exposed on ``app.state`` — they hold no state of their
own. The handlers are intentionally tiny: any meaningful work belongs in
the plugin / store / alerts / security modules.

Route inventory:

| Path                          | Method | Source                       |
|-------------------------------|--------|------------------------------|
| ``/api/5/token``              | POST   | Basic → ``JWTHandler``       |
| ``/api/5/pluginslist``        | GET    | ``app.state.plugins`` keys   |
| ``/api/5/all``                | GET    | per-plugin ``get_api_payload()`` |
| ``/api/5/all/msgpack``        | GET    | per-plugin ``get_api_payload()``, MessagePack-encoded |
| ``/api/5/all/limits``         | GET    | per-plugin ``get_limits()``  |
| ``/api/5/all/info``           | GET    | per-plugin ``fields_description`` |
| ``/api/5/alert``              | GET    | ``alerts.get_history()``     |
| ``/api/5/alert/incidents``    | GET    | ``{is_initializing, incidents}`` envelope (``incidents_payload()``) |
| ``/api/5/config``             | GET    | ``as_dict_secure()`` with a password, else ``as_dict_public()`` |
| ``/api/5/args``               | GET    | ``PUBLIC_ARGS`` without a password, else ``app.state.args``, redacted |
| ``/api/5/theme``              | GET    | ``{name, css}``: the WebUI theme of ``[outputs] theme`` (``glances.theme``) |
| ``/api/5/<plugin>``           | GET    | ``plugin.get_api_payload()`` (``_levels`` included) |
| ``/api/5/<plugin>/info``      | GET    | ``plugin.fields_description``|
| ``/api/5/<plugin>/limits``    | GET    | ``plugin.get_limits()``      |
| ``/api/5/<plugin>/history``   | GET    | ``plugin.get_history()`` (``?nb=&field=&item=``) |
| ``/api/5/<plugin>/top/<n>``   | GET    | the first n items of ``get_api_payload()["data"]`` |
| ``/api/5/<plugin>/<field>``   | GET    | ``{field: value}``, a list of values for a collection |
| ``/api/5/<plugin>/<field>/<pk_value>`` | GET | ``{field: value}`` of one collection item |
| ``/api/5/<plugin>/<field>/value/<value>`` | GET | ``{value: [items whose field == value]}`` |
| ``/api/5/processes/sort/<key>`` | POST | ``glances_processes.set_sort_key()`` |
| ``/api/5/llm_reporter/request`` | POST | ``llm_reporter`` plugin's ``request_report()`` |

A plugin that has registered but has not yet produced stats (scheduler
cycle 0) returns ``200 null`` — not an error, just a transient. Clients
poll. Plugins not in the registry → ``404``.

Architecture references:
- §4    REST API server — FastAPI
- §3.4  GlancesAlerts (history feed)
- §8    CVE-2026-32609 / 30928 — ``as_dict_secure()`` for ``/config``
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import TypeAdapter
from pydantic_core import PydanticSerializationError, to_json

from glances import __apiversion__
from glances.alerts_incidents import incidents_payload
from glances.config import GlancesConfig
from glances.plugins.plugin import query as plugin_query
from glances.plugins.plugin.query import PluginQueryError
from glances.processes import glances_processes, sort_processes_stats_list
from glances.security import PasswordCheckBusy, check_login, decode_basic
from glances.theme import DEFAULT_THEME, webui_theme

try:
    import msgpack
except ImportError:
    msgpack = None

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

logger = logging.getLogger(__name__)

# Converts /all/msgpack's payload the way FastAPI converts /all's.
_ALL_STATS = TypeAdapter(dict[str, Any])


def _replace_invalid(value: Any) -> Any:
    """`value` with a `?` for each byte that is not UTF-8, in the keys too (`_levels`)."""
    if isinstance(value, str):
        return value.encode("utf-8", errors="replace").decode("utf-8")
    if isinstance(value, dict):
        return {_replace_invalid(key): _replace_invalid(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_replace_invalid(item) for item in value]
    return value


def _encode(encoder: Callable[[Any], bytes], content: Any) -> bytes:
    """Encode the stats, whatever the names read from the system hold.

    A command line or a mount point is bytes, often but not always UTF-8:
    Python keeps the other bytes as lone surrogates, which no encoder accepts.
    The stats are only walked when that happens.
    """
    try:
        return encoder(content)
    except (UnicodeEncodeError, PydanticSerializationError):
        return encoder(_replace_invalid(content))


class _StatsJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return _encode(lambda value: to_json(value, inf_nan_mode="null"), content)


# Static path segments that the dynamic ``/{plugin_name}`` handler must not
# capture. FastAPI matches routes in declaration order, so listing static
# routes first is enough, but this set documents the reservation explicitly
# and guards against rename mistakes in test fixtures.
_RESERVED_NAMES: frozenset[str] = frozenset({"token", "pluginslist", "all", "alert", "config", "args", "theme"})

# Argument names that are sensitive beyond what GlancesConfig._secure_value()
# catches. `config_path` is a filesystem path: it discloses the local username
# and the directory layout, which the config CONTENTS served by /api/5/config
# do not. v4 redacts its equivalent (`conf_file`) the same way.
_SENSITIVE_ARGS: frozenset[str] = frozenset({"config_path"})

# The arguments the WebUI reads (`serverArgs` in glances/outputs/static/js:
# the hotkey flags, the startup SHOW/HIDE flags, the display switches). Without
# a password `/api/5/args` serves these and nothing else: the namespace also
# carries absolute paths (`export_csv_file`, `export_graph_path`) and the
# process filter the operator typed (security audit 2026-10-17, B-12). Same
# spirit as `GlancesConfig.PUBLIC_OPTIONS`.
PUBLIC_ARGS: frozenset[str] = frozenset(
    {
        "auto_sort",
        "byte",
        "disable_left_sidebar",
        "disable_process",
        "disable_quicklook",
        "disable_top",
        "diskio_iops",
        "diskio_latency",
        "enable_light",
        "fahrenheit",
        "fs_free_space",
        "full_quicklook",
        "hide_public_info",
        "load_irix",
        "meangpu",
        "network_cumul",
        "network_sum",
        "percpu",
        "process_short_name",
        "programs",
        "sort_processes_key",
    }
)


def _register_history_route(router: APIRouter) -> None:
    """`GET /api/5/<plugin>/history` (history design 2026-09-26 §5.5).

    Filters are query parameters, not path segments: an item can be `/home`.
    """

    @router.get("/{plugin_name}/history", response_model=dict[str, Any])
    async def plugin_history(
        plugin_name: str,
        request: Request,
        nb: int = Query(0, ge=0, description="Last nb points (0 = all)."),
        field: str | None = Query(None, description="One historised field."),
        item: str | None = Query(None, description="One item of a collection plugin (raw primary-key value)."),
    ) -> Response:
        plugin = _resolve_plugin(request, plugin_name)
        try:
            return _StatsJSONResponse(plugin.get_history(nb=nb, field=field, item=item))
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc.args[0])) from exc


def _register_extended_process_routes(router: APIRouter) -> None:
    """Register the two pin/unpin routes.

    Their own function, not inlined in ``build_router``: they are the only
    state-changing pair in an otherwise read-only API, and grouping them
    keeps that visible rather than buried among thirteen getters.
    """
    # ----------------------------------------- the pinned process (2.X-b3)
    #
    # Declared BEFORE the `/{plugin_name}` family so nothing about their
    # ordering has to be reasoned about later. `POST`, and state-changing, in
    # an API that is otherwise read-only — the same two routes v4 carries
    # (`glances_restful_api.py:534-537`), reaching the same engine.
    #
    # Security posture, stated rather than left implicit: Glances is
    # unauthenticated by default. What an unauthenticated caller gains here is
    # one pinned process' affinity, ionice, fd count, swap and connection
    # counts — the same nature of information as the process list it can
    # already GET, and exactly v4's exposure. Nothing on the host is modified.
    # Under `[outputs] password` these sit behind the same auth middleware as
    # every other route.
    #
    # The pin is GLOBAL: one pinned process per server, set either from here
    # or by the TUI's ENTER key. Extended stats cost a psutil grab per cycle, so
    # that ceiling is a property worth having rather than an accident.

    def _pinnable_pids(request: Request) -> set[int]:
        """PIDs the current process list actually carries.

        Read from the store rather than from `glances_processes` directly:
        the store is what every other route answers from, so a pid accepted
        here is a pid the caller can see in `/api/5/processlist`.
        """
        payload = request.app.state.store.get("processlist", {})
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            return set()
        return {item["pid"] for item in data if isinstance(item, dict) and isinstance(item.get("pid"), int)}

    @router.post("/processes/extended/disable")
    async def unpin_extended_process(request: Request) -> bool:
        """Stop collecting extended stats for whichever process was pinned."""
        glances_processes.extended_pid = None
        glances_processes.disable_extended_tag = True
        # Clearing this is what actually stops the grab — it is keyed on
        # `extended_process` being set (`processes.py:663-669`), not on the
        # tag. v4 leaves it set and keeps paying for it.
        glances_processes.extended_process = None
        return True

    @router.post("/processes/extended/{pid}")
    async def pin_extended_process(pid: int, request: Request) -> bool:
        """Collect extended stats for `pid` from the next cycle on.

        404 on a pid the process list does not carry, as v4 does — v4 reaches
        that through `int(pid)`, which raises `ValueError` (→ 500) on garbage;
        here FastAPI's path type rejects it with a 422 before the handler runs.
        """
        if pid not in _pinnable_pids(request):
            raise HTTPException(status_code=404, detail=f"Unknown PID process {pid}")
        glances_processes.extended_pid = pid
        glances_processes.disable_extended_tag = False
        # The previous pin's accumulated min/max/mean must not carry over to
        # the new process. The model's own pid guard would hide it for one
        # cycle anyway; clearing it here means there is nothing to hide.
        glances_processes.extended_process = None
        return True


# `auto` hands the key back to the alerts (`GlancesAlerts._update_auto_sort`),
# as the TUI's `a` does.
_SORT_KEYS: tuple[str, ...] = ("auto", *sort_processes_stats_list)


def _register_sort_route(router: APIRouter) -> None:
    """`POST /api/5/processes/sort/{key}` (shared sort design, 2026-09-30).

    The engine's sort key is the ONE sort of the server: the WebUI, a client
    TUI and the alerts all set the same `glances_processes` key, and
    `processcount` publishes it back every cycle. Containers and VMs sort on
    it too (`containers/model.py::_sort`, `vms/model.py`).

    Same security posture as the pin routes above: what an unauthenticated
    caller changes is the ORDER of a list it can already read.
    """

    @router.post("/processes/sort/{key}")
    async def sort_processes(key: str, request: Request) -> bool:
        """Sort the processes (and the containers and VMs) by `key`, or `auto`."""
        if key not in _SORT_KEYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown sort key {key!r}, expected one of: {', '.join(_SORT_KEYS)}",
            )
        # A manual key turns auto-sort off; `auto` turns it back on (v4 contract).
        glances_processes.set_sort_key(key, key == "auto")
        return True


def _register_llm_reporter_route(router: APIRouter) -> None:
    """`POST /api/5/llm_reporter/request`: ask the llm_reporter plugin for a report.

    The `H` key (WebUI and client TUI) and the WebUI's "AI report" button. Answers the
    plugin's state after the request (`request_report()`): a report starts
    unless one is under way or the last call started less than `min_interval`
    seconds ago. 404 while the plugin is disabled.

    Security posture: unlike the routes above, this one can COST something,
    as each report is an LLM call the provider may bill. An unauthenticated
    caller (Glances is unauthenticated by default) gains a report of stats it
    can already read, and the plugin calls the LLM at most once per
    `min_interval`, however often it is asked. Under `[outputs] password` this
    route sits behind the same auth middleware as every other.
    """

    @router.post("/llm_reporter/request")
    async def request_llm_report(request: Request) -> dict[str, Any]:
        """Ask for a new LLM report; return the report state that follows."""
        plugin = _plugins(request).get("llm_reporter")
        if plugin is None:
            raise HTTPException(status_code=404, detail="The llm_reporter plugin is disabled")
        return plugin.request_report()


def build_router() -> APIRouter:
    """Return an ``APIRouter`` carrying the v5 REST routes.

    ``build_app()`` mounts this router under ``/api/5``. Splitting the
    router into its own factory keeps the routes testable in isolation and
    keeps ``webserver.py`` focused on middlewares.
    """
    router = APIRouter(prefix=f"/api/{__apiversion__}", tags=["v5"], default_response_class=_StatsJSONResponse)

    @router.post("/token", tags=["auth"])
    async def issue_token(request: Request):
        config = request.app.state.config
        jwt_handler = request.app.state.jwt_handler
        password_hash = config.get("outputs", "password", "")

        # Auth is not configured at all → no token to mint. Mirrors v4
        # behaviour: returning 404 rather than 501/503 keeps the response
        # surface uniform with "missing resource".
        if not password_hash or jwt_handler is None:
            raise HTTPException(status_code=404, detail="JWT auth not configured")

        # The same decoder and check as the auth middleware: UTF-8, and no
        # short-circuit between the user name and the password.
        authorization = request.headers.get("Authorization", "")
        if decode_basic(authorization) is None:
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
                headers={"WWW-Authenticate": 'Basic realm="Glances"'},
            )

        user = config.get("outputs", "username", "glances")
        if not await _check_login(request, authorization, user, password_hash):
            raise HTTPException(
                status_code=401,
                detail="Invalid credentials",
                headers={"WWW-Authenticate": 'Basic realm="Glances"'},
            )

        token = jwt_handler.create_access_token(user)
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": jwt_handler.expire_minutes * 60,
        }

    @router.get("/pluginslist")
    async def plugins_list(request: Request) -> list[str]:
        plugins = _plugins(request)
        return sorted(plugins.keys())

    # A response, not a dict: FastAPI would convert the stats before encoding them.
    @router.get("/all", response_model=dict[str, Any])
    async def all_stats(request: Request) -> Response:
        return _StatsJSONResponse(_get_all_stats(request))

    if msgpack is not None:

        @router.get("/all/msgpack", response_class=Response)
        async def all_stats_msgpack(request: Request) -> Response:
            return Response(
                content=_encode(
                    lambda stats: msgpack.packb(_ALL_STATS.dump_python(stats, mode="json")), _get_all_stats(request)
                ),
                media_type="application/vnd.msgpack",
                headers={"Content-Disposition": 'attachment; filename="all.msgpack"'},
            )

    @router.get("/all/limits")
    async def all_limits(request: Request) -> dict[str, Any]:
        # Declared BEFORE /{plugin_name}/limits: FastAPI matches in
        # declaration order, so the dynamic route would otherwise swallow
        # `all` as a plugin name. _RESERVED_NAMES is the belt, this is the
        # braces.
        out: dict[str, Any] = {}
        for name, plugin in _plugins(request).items():
            limits = plugin.get_limits()
            if limits:
                out[name] = limits
        return out

    # Declared BEFORE /{plugin_name}/info: FastAPI matches routes in declaration
    # order, so the dynamic route would otherwise swallow `all` as a plugin name.
    router.add_api_route("/all/info", _all_info, methods=["GET"], name="all_info")

    @router.get("/alert")
    async def alert_history(request: Request) -> list[dict[str, Any]]:
        alerts = request.app.state.alerts
        if alerts is None:
            raise HTTPException(status_code=404, detail="Alerts subsystem disabled")
        return alerts.get_history()

    # Declared BEFORE /{plugin_name}, like /all/info: FastAPI matches routes
    # in declaration order, so a dynamic route declared first would swallow
    # `alert` as a plugin name.
    router.add_api_route("/alert/incidents", _alert_incidents, methods=["GET"], name="alert_incidents")
    # Same ordering reason: before /{plugin_name}.
    router.add_api_route("/serverslist", _servers_list, methods=["GET"], name="servers_list")

    router.add_api_route("/config", _config_dump, methods=["GET"], name="config_dump")
    router.add_api_route("/theme", _theme, methods=["GET"], name="theme")

    @router.get("/args")
    async def args_dump(request: Request) -> dict[str, Any]:
        """Return the CLI argument namespace, redacted (issue #1527 / CVE-2026-68520).

        Only the keys the WebUI reads without a password, like `/config`.
        """
        redacted = _redact_args(getattr(request.app.state, "args", None))
        if request.app.state.jwt_handler is None:
            return {key: value for key, value in redacted.items() if key in PUBLIC_ARGS}
        return redacted

    _register_extended_process_routes(router)
    _register_sort_route(router)
    _register_llm_reporter_route(router)
    _register_history_route(router)

    @router.get("/{plugin_name}/info")
    async def plugin_info(plugin_name: str, request: Request) -> dict[str, Any]:
        plugin = _resolve_plugin(request, plugin_name)
        return plugin.fields_description

    @router.get("/{plugin_name}/limits")
    async def plugin_limits(plugin_name: str, request: Request) -> dict[str, Any]:
        plugin = _resolve_plugin(request, plugin_name)
        return plugin.get_limits()

    @router.get("/{plugin_name}")
    async def plugin_payload(plugin_name: str, request: Request):
        plugins = _plugins(request)
        if plugin_name not in plugins:
            raise HTTPException(status_code=404, detail=f"Plugin {plugin_name!r} not found")
        # Plugin is registered but may not have published a payload yet
        # (scheduler cycle 0). Return a bare JSON ``null`` so clients can
        # distinguish "unknown plugin" (404) from "data not yet available"
        # without surfacing a transient as an error.
        # get_api_payload() returns {} where the store returned None, so the
        # cycle-0 guard tests emptiness. The `null` body is unchanged.
        payload = plugins[plugin_name].get_api_payload()
        if not payload:
            return JSONResponse(content=None)
        return payload

    # v4's field routes. After /info, /limits and /history: FastAPI matches in
    # declaration order, so `/{plugin_name}/{field}` would swallow them. `/top`
    # and `/value` before the `{pk_value:path}` catch-all for the same reason.
    router.add_api_route("/{plugin_name}/top/{n}", _plugin_top, methods=["GET"], name="plugin_top")
    router.add_api_route("/{plugin_name}/{field}", _plugin_field, methods=["GET"], name="plugin_field")
    router.add_api_route(
        "/{plugin_name}/{field}/value/{value:path}", _plugin_value, methods=["GET"], name="plugin_value"
    )
    router.add_api_route(
        "/{plugin_name}/{field}/{pk_value:path}", _plugin_item_field, methods=["GET"], name="plugin_item_field"
    )

    return router


# --------------------------------------------------------------- helpers


def _plugins(request: Request) -> dict[str, Any]:
    plugins = getattr(request.app.state, "plugins", None)
    if not isinstance(plugins, dict):
        return {}
    return plugins


async def _check_login(request: Request, authorization: str, username: str, password_hash: str) -> bool:
    """`security.check_login`, with a 503 when too many password checks are pending."""
    try:
        return await check_login(authorization, request.app.state.known_credentials, username, password_hash)
    except PasswordCheckBusy as exc:
        raise HTTPException(
            status_code=503, detail="Too many logins in progress", headers={"Retry-After": "1"}
        ) from exc


async def _all_info(request: Request) -> dict[str, Any]:
    """Every registered plugin's schema, published or not (G9-5).

    A schema is static, unlike the payloads /all skips at cycle 0. The WebUI
    fetches this once per page load.
    """
    return {name: plugin.fields_description for name, plugin in _plugins(request).items()}


async def _alert_incidents(request: Request) -> dict[str, Any]:
    """The alert history collapsed into incidents.

    The same synthesis the TUI's alert block paints (glances/alerts_incidents.py).

    Module-level rather than a closure inside `build_router()`, like
    `_all_info` above: that factory was already at ruff's complexity
    ceiling, so every route added inside it pushes it over.

    A second projection of the same data as ``/alert``, not a
    replacement: that route stays the raw transition-log export
    contract.

    The ``{is_initializing, incidents}`` envelope and each incident's
    ``duration`` are built by `incidents_payload()`, shared with the MCP
    ``glances://alerts/incidents`` resource; its docstring carries the
    contract (``duration`` may be ``null``, ``is_initializing`` tells
    warm-up from an all-clear).
    """
    alerts = request.app.state.alerts
    if alerts is None:
        raise HTTPException(status_code=404, detail="Alerts subsystem disabled")
    return incidents_payload(alerts)


async def _config_dump(request: Request) -> dict[str, Any]:
    """The redacted config behind a password, else only the WebUI keys.

    Without a password anyone who reaches the API reads this route, and a
    redaction keyed on option names leaks the secrets held in free-form
    values (security audit 2026-10-04, M1).
    """
    config = request.app.state.config
    if request.app.state.jwt_handler is None:
        return config.as_dict_public()
    return config.as_dict_secure()


async def _theme(request: Request) -> dict[str, str | None]:
    """The WebUI theme: a built-in name, or ``custom`` with the CSS of the user's file.

    Served apart from `/config` on purpose: the `theme` option may be a file
    path, and a path discloses the local username and directory layout to an
    unauthenticated reader (`_SENSITIVE_ARGS` explains the same rule).
    """
    return webui_theme(request.app.state.config.get("outputs", "theme", DEFAULT_THEME))


async def _servers_list(request: Request) -> list[dict[str, Any]]:
    """The browser's server list (`-s --browser`), for the Web UI browser page.

    CVE-2026-32633: v4 served each server's `uri`, which carried the
    password hash. `ServerEntry.as_dict()` names every key it returns, and
    an entry holds no credential to begin with (`glances/servers_list.py`).
    """
    poller = getattr(request.app.state, "servers_poller", None)
    if poller is None:
        raise HTTPException(status_code=404, detail="Browser mode is off: start the server with --browser")
    return [server.as_dict() for server in poller.servers]


def _query(plugin, query, *args):
    """Run a `glances.plugins.plugin.query` query as a route answer.

    `None` (not published yet) is the bare JSON ``null`` the other plugin
    routes answer at cycle 0; a `PluginQueryError` is a 404.
    """
    try:
        result = query(plugin, *args)
    except PluginQueryError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return JSONResponse(content=None) if result is None else result


async def _plugin_top(request: Request, plugin_name: str, n: int = Path(ge=1)):
    """The first n items of a collection plugin, as a bare list (v4 `/top/<n>`)."""
    return _query(_resolve_plugin(request, plugin_name), plugin_query.top, n)


async def _plugin_field(request: Request, plugin_name: str, field: str):
    """One field: `{field: value}`, a list of values for a collection (v4 `/<plugin>/<item>`)."""
    return _query(_resolve_plugin(request, plugin_name), plugin_query.field_values, field)


async def _plugin_item_field(request: Request, plugin_name: str, field: str, pk_value: str):
    """One field of the item whose primary key is pk_value (v4 `/<plugin>/<item>/<key>`)."""
    return _query(_resolve_plugin(request, plugin_name), plugin_query.item_field, field, pk_value)


async def _plugin_value(request: Request, plugin_name: str, field: str, value: str):
    """The items whose field equals value: `{value: [items]}` (v4 `/<plugin>/<item>/value/<value>`)."""
    return _query(_resolve_plugin(request, plugin_name), plugin_query.items_by_value, field, value)


def _redact_args(args: argparse.Namespace | None) -> dict[str, Any]:
    """Return the CLI argument namespace with sensitive values redacted.

    Module-level rather than a closure inside `build_router()`: that factory
    was already at ruff's complexity ceiling, so every route added inside it
    pushes it over.

    Redaction is UNCONDITIONAL: the route serves this whole dict behind a
    password and only its `PUBLIC_ARGS` keys without one, as `/api/5/config`
    serves `as_dict_secure()` or `as_dict_public()`.

    `config_path` is redacted (see `_SENSITIVE_ARGS`) even though `/config`
    already serves the merged configuration's *contents* to unauthenticated
    callers: the file *path* discloses the local username and directory
    layout, which the contents do not. v4 redacts its equivalent
    (`conf_file`) for the same reason.

    `_secure_value()` is reused rather than reimplemented: CVE-2026-68520
    was a value-level bypass (a credential inside a URL), and a second
    redactor is a second place to get it wrong.
    """
    if args is None:
        return {}
    secure = GlancesConfig._secure_value
    return {
        key: GlancesConfig.SECRET_REDACTED if key in _SENSITIVE_ARGS else secure(key, value)
        for key, value in vars(args).items()
    }


def _resolve_plugin(request: Request, plugin_name: str):
    plugins = _plugins(request)
    if plugin_name in _RESERVED_NAMES:
        # Defensive: FastAPI route matching already excludes these, but
        # raise explicitly if a test ever subclasses the router.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Plugin {plugin_name!r} not found")
    plugin = plugins.get(plugin_name)
    if plugin is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Plugin {plugin_name!r} not found")
    return plugin


def _get_all_stats(request: Request) -> dict[str, Any]:
    # Registry read, not a store read: `/all` must apply each plugin's
    # export filter (issue #3211), which only the plugin can do.
    # Empty payloads are SKIPPED, preserving the existing contract that a
    # registered-but-never-updated plugin is absent from `/all` rather
    # than present with an empty body.
    out: dict[str, Any] = {}
    for name, plugin in _plugins(request).items():
        payload = plugin.get_api_payload()
        if payload:
            out[name] = payload
    return out
