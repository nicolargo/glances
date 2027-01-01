#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 FastAPI app skeleton.

Phase 1.5 deliverable. Builds the FastAPI app, wires the security
middlewares (TrustedHost / CORS / Auth), and exposes the liveness probes
``/status`` and ``/healthz``. Concrete REST routes (``/api/5/<plugin>``,
``/api/5/alert``, ``/api/5/token``) land in Phase 1.6 and read from
``app.state``.

Architecture references:
- §4   REST API server — FastAPI
- §8   Security advisories (CVE-2026-32596, 32610, 32632, 34839)

Middleware composition (from outer to inner):

    _SecurityHeadersMiddleware ← response headers, cross-site POST refused
        ↓
    TrustedHostMiddleware   ← DNS rebinding (CVE-2026-32632)
        ↓
    CORSMiddleware          ← Cross-origin policy (CVE-2026-32610 / 34839)
        ↓
    AuthMiddleware          ← Basic / Bearer (CVE-2026-32596)
        ↓
    GZipMiddleware          ← response compression (v4 parity)
        ↓
    route handler / probe

Starlette applies middlewares in reverse registration order, so the code
below registers them inner-first.
"""

from __future__ import annotations

import contextlib
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from glances import __apiversion__, __version__
from glances.alerts import GlancesAlerts
from glances.config import GlancesConfig
from glances.plugins.plugin.base import GlancesPluginBase
from glances.ratelimit import RateLimitMiddleware, route_path
from glances.routes import build_router
from glances.security import JWTHandler, KnownCredentials, PasswordCheckBusy, check_login, is_password_hash
from glances.stats_store import StatsStore

if TYPE_CHECKING:
    import argparse

logger = logging.getLogger(__name__)

# Endpoints that bypass the global Auth middleware. Two categories:
# - Liveness probes (``/status``, ``/healthz``) — must always answer.
# - ``/api/5/token`` — the JWT minting endpoint authenticates Basic creds
#   itself; it cannot live behind the Bearer-or-Basic middleware because
#   the very purpose of the call is to *obtain* the Bearer token.
# Hardcoded — deliberately not configurable so the surface stays predictable.
UNAUTH_PATHS: frozenset[str] = frozenset({"/status", "/healthz", f"/api/{__apiversion__}/token"})

# Loopback addresses that suppress the "no TrustedHost configured" warning.
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})

# The `Host` values a loopback-bound server answers when `webui_allowed_hosts`
# is not set. Starlette compares the host without its port, IPv6 literals
# keeping their brackets.
_LOOPBACK_ALLOWED_HOSTS: tuple[str, ...] = ("localhost", "127.0.0.1", "[::1]")

# Default bind address — matches v4 (``--bind 127.0.0.1`` default).
_DEFAULT_BIND_ADDRESS = "127.0.0.1"

# Default Basic-Auth username — matches v4 CLI default.
_DEFAULT_USERNAME = "glances"

# Default JWT token lifetime in minutes — matches v4.
_DEFAULT_JWT_EXPIRE_MINUTES = 60

# Failed authentications allowed per client address and minute (§4.5).
_DEFAULT_AUTH_FAIL_PER_MINUTE = 10

# WebUI assets. `public/` holds the webpack output and is committed; the
# templates directory holds the root documents. Both are package data;
# `[outputs] webui_root_path` may point elsewhere (see `_webui_paths`).
_WEBUI_ROOT = Path(__file__).parent / "outputs" / "static"
_STATIC_PATH = _WEBUI_ROOT / "public"
_TEMPLATE_PATH = _WEBUI_ROOT / "templates"


class _NoCacheStaticFiles(StaticFiles):
    """Static files the browser has to revalidate (port of v4 #3770).

    glances.js has no version in its URL: without Cache-Control the browser
    caches it heuristically from Last-Modified and can keep running the old
    WebUI after an upgrade. With no-cache it checks the ETag first (a 304 when
    nothing changed).
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def build_app(
    *,
    config: GlancesConfig,
    store: StatsStore,
    alerts: GlancesAlerts | None = None,
    args: argparse.Namespace | None = None,
) -> FastAPI:
    """Build the v5 FastAPI app with security middlewares wired in.

    The returned app:
    - exposes ``/status`` and ``/healthz`` (200 OK, no auth)
    - serves Swagger UI at ``/docs`` and ReDoc at ``/redoc`` unless
      ``[outputs] api_doc=false``
    - applies, from outer to inner: TrustedHost → CORS → Auth
    - exposes ``config``, ``store``, ``alerts``, ``args``, ``jwt_handler``
      via ``app.state``

    The scheduler is *not* started here — Phase 1.7 wires that into the CLI
    entrypoint. Routes for ``/api/5/<plugin>`` and ``/api/5/alert`` land in
    Phase 1.6.
    """
    api_doc_enabled = config.get("outputs", "api_doc", True)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        yield

    app = FastAPI(
        title="Glances REST API",
        version=__apiversion__,
        docs_url="/docs" if api_doc_enabled else None,
        redoc_url="/redoc" if api_doc_enabled else None,
        # The schema lists every route and parameter: it goes with the doc pages
        # (security audit 2026-10-17, W-1).
        openapi_url="/openapi.json" if api_doc_enabled else None,
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.store = store
    app.state.alerts = alerts
    app.state.args = args
    app.state.jwt_handler = None  # set by _wire_auth() when password is configured
    app.state.known_credentials = None  # idem
    # Populated by ``register_plugin(app, plugin)`` — used by /pluginslist
    # and /<plugin>/info. Routes that only need the store payload do not
    # consult this dict.
    app.state.plugins = {}
    # Set by the CLI entrypoint to `scheduler.touch` when the scheduler may
    # idle down; called for every authenticated, non-probe request.
    app.state.on_activity = None

    # Register from inner to outer — Starlette applies middlewares in reverse.
    # GZip innermost (v4 registers it first too): the outer middlewares see
    # the handler's status untouched, and their own small rejections stay plain.
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    app.add_middleware(_ActivityMiddleware)
    _wire_auth(app, config)
    _wire_cors(app, config)
    _wire_rate_limit(app, config)
    _wire_trusted_hosts(app, config, args)
    url_prefix = normalise_url_prefix(config.get("outputs", "url_prefix", ""))
    app.state.url_prefix = url_prefix  # "" or "/glances": the URLs the CLI logs
    if url_prefix:
        app.add_middleware(_UrlPrefixMiddleware, prefix=url_prefix)
    # Outermost: every response gets the headers, a refused request included.
    app.add_middleware(
        _SecurityHeadersMiddleware,
        cors_origins=_csv_to_list(config.get("outputs", "cors_origins", [])),
        frame_ancestors=normalise_frame_ancestors(config.get("outputs", "frame_ancestors", [])),
    )

    _register_health_endpoints(app)
    app.include_router(build_router())

    if args is not None and not getattr(args, "disable_webui", False):
        _wire_webui(app, config, browser=bool(getattr(args, "browser", False)))

    if not _auth_is_configured(config):
        logger.warning(
            "Glances REST API runs unauthenticated (CVE-2026-32596). "
            "Set [outputs] password=<pbkdf2> in glances.conf to enable Basic + Bearer auth."
        )

    return app


def register_plugin(app: FastAPI, plugin: GlancesPluginBase) -> None:
    """Make ``plugin`` discoverable by the REST API.

    Used by the Phase 1.7 CLI entrypoint, which registers each plugin
    with both the scheduler (so it gets updated) and the FastAPI app (so
    ``/api/5/pluginslist`` and ``/api/5/<plugin>/info`` can find it).
    """
    plugins = app.state.plugins
    if plugin.plugin_name in plugins:
        raise ValueError(f"Plugin {plugin.plugin_name!r} is already registered with the FastAPI app")
    plugins[plugin.plugin_name] = plugin


_DEFAULT_MCP_PATH = "/mcp"
# What the server itself serves. An MCP mount on one of these, below one, or
# above one (`/api` would swallow `/api/5`) would shadow it.
_RESERVED_PATHS = ("/api", "/docs", "/redoc", "/openapi.json", "/static", "/status", "/healthz", "/browser")


def resolve_mcp_path(config: GlancesConfig) -> str:
    """`[outputs] mcp_path` (or `--mcp-path`), normalised; `/mcp` by default.

    A leading `/` is added and a trailing one dropped, as in v4
    (`glances_restful_api.py:409-411`). A path that would shadow a route the
    server already serves -- the WebUI's `/` included -- falls back to `/mcp`
    with a WARNING. The auth middleware and MCP's own DNS-rebinding guard do
    not depend on the path.
    """
    raw = str(config.get("outputs", "mcp_path", _DEFAULT_MCP_PATH) or "").strip()
    path = "/" + raw.strip("/")
    clashes = path == "/" or any(
        path == reserved or path.startswith(reserved + "/") or reserved.startswith(path + "/")
        for reserved in _RESERVED_PATHS
    )
    if clashes:
        logger.warning(
            "[outputs] mcp_path %r would shadow a route the server already serves; mounting MCP at %s instead",
            raw,
            _DEFAULT_MCP_PATH,
        )
        return _DEFAULT_MCP_PATH
    return path


def _chain_lifespan(app: FastAPI, context_factory) -> None:
    """Run `context_factory()` inside the app's existing lifespan."""
    previous = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a):
        async with previous(a) as state, context_factory():
            yield state

    app.router.lifespan_context = lifespan


def attach_mcp(
    app: FastAPI,
    *,
    config: GlancesConfig,
    store: StatsStore,
    plugins: list[GlancesPluginBase],
    alerts: GlancesAlerts | None = None,
) -> bool:
    """Serve MCP when the config gate is on: Streamable HTTP at the path, SSE under it.

    At ``/mcp`` (and ``/mcp/sse``) unless ``[outputs] mcp_path`` (or
    ``--mcp-path``) says otherwise -- see ``resolve_mcp_path``.

    Gate: ``[outputs] enable_mcp`` (Boolean, default ``False``). The
    CLI flag ``--enable-mcp`` flips it via the config overlay in
    ``main.assemble`` (cf. G3-MCP Task 3).

    Returns ``True`` when the mount was added, ``False`` when skipped
    (gate off or the ``mcp`` package is missing). Skipping is silent
    on the gate-off path and emits a clear WARNING on the missing-package
    path — never raises.

    Auth posture: the global v5 auth middleware
    (cf. ``_wire_auth``) is HTTP-level and passes through SSE responses
    unchanged. The MCP mount inherits that policy — no extra wiring
    here. Unauthenticated MCP requests get a 401 from the same code path
    as the rest of the API.

    DNS rebinding: ``GlancesMcpServer`` reads
    ``[outputs] mcp_allowed_hosts`` from the config itself (loopback
    only by default). The SSE transport applies its own protection
    independently of ``[outputs] webui_allowed_hosts``.
    """
    if not config.get("outputs", "enable_mcp", False):
        return False

    # Local import so a missing optional dep does not break ``build_app``.
    try:
        from glances.outputs.glances_mcp import MCP_AVAILABLE, GlancesMcpServer
    except ImportError as exc:  # pragma: no cover — defensive
        logger.warning("MCP requested but the import of glances_mcp failed: %s", exc)
        return False

    if not MCP_AVAILABLE:
        logger.warning(
            "MCP requested via [outputs] enable_mcp=true but the 'mcp' package is not installed. "
            "Install with: pip install 'glances[mcp]' — skipping the mount."
        )
        return False

    from types import SimpleNamespace

    from glances.outputs.mcp_adapter import KNOWN_MISSING_PLUGINS, McpStatsAdapter

    adapter = McpStatsAdapter(plugins=plugins, alerts=alerts)
    # ``GlancesMcpServer`` stores ``args`` but never reads it (cf. v4 module).
    # An empty namespace keeps the constructor happy without leaking v4 CLI shape.
    mcp_server = GlancesMcpServer(stats=adapter, args=SimpleNamespace(), config=config)
    mcp_path = resolve_mcp_path(config)
    # The MCP app needs no path of its own: Starlette hands it the mount
    # prefix as `root_path`, from which the SSE transport builds its URLs.
    app.mount(mcp_path, mcp_server.get_asgi_app(mount_path=mcp_path))
    # Streamable HTTP at the mount path itself (`/mcp`), next to SSE under it
    # (`/mcp/sse`): the two never overlap. Same auth middleware, same
    # DNS-rebinding settings.
    app.router.routes.extend(mcp_server.get_streamable_http_app(path=mcp_path).routes)
    _chain_lifespan(app, mcp_server.run_session_manager)
    app.state.mcp_server = mcp_server
    # Read by `main.log_mcp_url`, which logs the full client URL once the
    # bind address and port are known.
    app.state.mcp_path = mcp_path
    logger.debug("MCP endpoint mounted at %s", mcp_path)

    # Surface the v4↔v5 gap so operators know which MCP resources will
    # return "Plugin not found" (cf. McpStatsAdapter docstring). The
    # list is small (≤4 entries) so it fits a single log line.
    missing_in_registry = [p for p in KNOWN_MISSING_PLUGINS if p not in (pl.plugin_name for pl in plugins)]
    if missing_in_registry:
        logger.info(
            "MCP: v4 plugins not yet ported to v5 — requesting these via MCP returns 'Plugin not found': %s",
            ", ".join(missing_in_registry),
        )
    return True


# ---------------------------------------------------------- WebUI


def _webui_paths(config: GlancesConfig) -> tuple[Path, Path]:
    """The WebUI's `public/` and `templates/` folders.

    `[outputs] webui_root_path` (v4 #2021): a distribution that does not ship
    the WebUI lets the user put it in a folder of their choice, laid out as in
    v4: `<webui_root_path>/static/public` and `<webui_root_path>/static/templates`.
    The folder is the operator's choice, and only its two subfolders are
    served: `StaticFiles` refuses any path out of `public/`. A folder that holds
    no WebUI is ignored with a warning, so a typo does not take the UI down.
    """
    configured = str(config.get("outputs", "webui_root_path", "") or "").strip()
    if configured:
        root = Path(configured).expanduser() / "static"
        static, templates = root / "public", root / "templates"
        if static.is_dir() and (templates / "index.html").is_file():
            logger.info("WebUI served from %s ([outputs] webui_root_path)", root)
            return static, templates
        logger.warning(
            "[outputs] webui_root_path=%s holds no WebUI (%s and %s are needed): serving the packaged WebUI",
            configured,
            static,
            templates / "index.html",
        )
    return _STATIC_PATH, _TEMPLATE_PATH


def _wire_webui(app: FastAPI, config: GlancesConfig, browser: bool = False) -> None:
    """Mount the WebUI assets and the root document.

    No route-collision guard is needed: the v5 router carries
    ``prefix="/api/5"``, so its dynamic ``/{plugin_name}`` handler lives at
    ``/api/5/{plugin_name}`` and cannot capture ``/`` or ``/static/*``. This
    differs from v4, where the same handler sits nearer the root.

    Both surfaces inherit the existing middleware stack unchanged:
    TrustedHost (outermost, so it sees every route) and Auth (``/`` is not in
    ``UNAUTH_PATHS``, so a configured password protects the UI as it does in
    v4). Nothing security-related is added here, and nothing may be bypassed.

    No Jinja2: v4 templates its index only to interpolate ``url_prefix`` and
    ``refresh_time``. The v5 WebUI loads its assets and the API with relative
    URLs, so ``url_prefix`` needs no templating (``_UrlPrefixMiddleware``), and
    the refresh rate is already reachable as ``[global] refresh`` through
    ``/api/5/config``.
    """
    static_path, template_path = _webui_paths(config)
    index = template_path / "index.html"
    if not static_path.is_dir() or not index.is_file():
        # Source checkout with no build, or a trimmed package. The REST API
        # must still come up: a missing UI is not a reason to refuse to serve
        # stats. Warn loudly enough to be actionable.
        logger.warning(
            "WebUI assets not found (%s). Serving the REST API only — run `npm run build` in %s.",
            static_path,
            _WEBUI_ROOT,
        )
        return

    app.mount("/static", _NoCacheStaticFiles(directory=static_path), name="static")

    @app.get("/", response_class=FileResponse, include_in_schema=False)
    async def index_page() -> FileResponse:
        return FileResponse(index, media_type="text/html")

    if browser:
        # `-s --browser` (P3-6): the server list, from /api/5/serverslist.
        # Same middlewares as `/`: a configured password protects it too.
        browser_page = template_path / "browser.html"

        @app.get("/browser", response_class=FileResponse, include_in_schema=False)
        async def browser_index() -> FileResponse:
            return FileResponse(browser_page, media_type="text/html")

    logger.info("Glances Web User Interface enabled at %s/", app.state.url_prefix)


# ---------------------------------------------------------- middlewares


def normalise_url_prefix(raw: Any) -> str:
    """`[outputs] url_prefix` as `/glances`: one leading slash, no trailing one; "" for none.

    v4 documents the key with a mandatory final slash (`/glances/`): both forms are accepted.
    """
    segments = [part for part in str(raw or "").strip().split("/") if part]
    return "/" + "/".join(segments) if segments else ""


class _UrlPrefixMiddleware:
    """`[outputs] url_prefix` (v4): serve every route under the prefix.

    For a reverse proxy that forwards the path as it received it.

    Pure ASGI. The prefix becomes the request's `root_path`: Starlette's routing,
    the static files and the MCP mount strip it, FastAPI prefixes the API doc
    with it, and the middlewares compare `route_path(scope)`. A path outside the
    prefix gets 404, the probes included (v4 parity). The bare prefix redirects
    to its slash: the WebUI loads `static/…` and `api/5/…` relatively.
    """

    def __init__(self, app, prefix: str) -> None:  # noqa: ANN001
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if scope["type"] == "http" and path == self.prefix:
            query = scope.get("query_string", b"").decode("latin-1")
            await RedirectResponse(f"{self.prefix}/" + (f"?{query}" if query else ""))(scope, receive, send)
            return
        if not path.startswith(f"{self.prefix}/"):
            if scope["type"] == "http":
                await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)
            else:
                await send({"type": "websocket.close", "code": 1008})
            return
        await self.app(dict(scope, root_path=self.prefix), receive, send)


class _ActivityMiddleware:
    """Tell the scheduler a client is reading, so it leaves idle mode.

    Pure ASGI (no per-request task). Sits inside the auth middleware: a
    rejected request does not count. The unauthenticated paths (probes, token) are ignored: a
    health check must not keep an otherwise unused server at full speed.
    """

    def __init__(self, app) -> None:  # noqa: ANN001
        self.app = app

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] in ("http", "websocket") and route_path(scope) not in UNAUTH_PATHS:
            on_activity = scope["app"].state.on_activity
            if on_activity is not None:
                on_activity()
        await self.app(scope, receive, send)


# Sent with every response. `frame-ancestors` cannot go in the WebUI's <meta>
# CSP (index.html), so clickjacking protection is this header.
_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "same-origin"),
)
# `[outputs] frame_ancestors`, one CSP source per comma separated entry: a host
# (`organizr.example.com`), a scheme and host (`https://organizr.example.com`,
# port and a leading `*.` wildcard label allowed), bracketed IPv6, `'self'` or
# `*`. The source goes into a response header, where a space, a `;` or a CR/LF
# would end the directive or the header: a value outside these forms is
# refused (see `normalise_frame_ancestors`).
_FRAME_ANCESTOR_RE = re.compile(
    r"(?:'self'|\*|(?:https?://)?(?:\*\.)?(?:[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*|\[[0-9A-Fa-f:.]+\])(?::\d+)?)"
)
_WRITE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def normalise_frame_ancestors(raw: Any) -> list[str]:
    """`[outputs] frame_ancestors`: the sources allowed to frame the WebUI.

    Comma separated in glances.conf, like `cors_origins`. A source is a CSP
    host-source (`https://organizr.example.com`, `*.home.example`,
    `organizr.example.com:8080`), `'self'` or `*`; a trailing slash is dropped,
    so the URL from the browser's address bar works as pasted. Anything else
    is ignored with a WARNING: the value lands in a response header, where a
    space, a `;` or a newline would end the directive or the header. An invalid
    entry alone leaves the default `X-Frame-Options: DENY` in force.
    """
    sources: list[str] = []
    for value in _csv_to_list(raw):
        source = value.rstrip("/") if "/" in value else value
        if not _FRAME_ANCESTOR_RE.fullmatch(source):
            logger.warning(
                "[outputs] frame_ancestors: %r is not a CSP source "
                "(expected https://host[:port], *.host or 'self'); ignored",
                value,
            )
            continue
        sources.append(source)
    if "*" in sources:
        logger.warning("[outputs] frame_ancestors=* lets any web page frame the WebUI")
    return sources


def _security_headers(frame_ancestors: list[str]) -> tuple[tuple[str, str], ...]:
    """The headers sent: `frame_ancestors` set, CSP replaces X-Frame-Options.

    X-Frame-Options cannot list origins (its ALLOW-FROM is dropped by every
    browser), and a browser that reads both a CSP `frame-ancestors` and
    X-Frame-Options ignores the latter: sending `DENY` next to the CSP would
    only contradict it.
    """
    if not frame_ancestors:
        return _SECURITY_HEADERS
    return tuple(item for item in _SECURITY_HEADERS if item[0] != "X-Frame-Options") + (
        ("Content-Security-Policy", "frame-ancestors " + " ".join(frame_ancestors)),
    )


class _SecurityHeadersMiddleware:
    """Response headers on every route, and no writes from another site.

    Pure ASGI. The three POST routes (sort, pin) could be triggered from any
    web page, also with a password once the browser replays the cached Basic
    header (security audit 2026-10-17, B-5). A POST/PUT/PATCH/DELETE whose
    `Sec-Fetch-Site` is `cross-site`, or whose `Origin` is present and is not
    the request's own host, gets 403 — unless that origin is in
    `[outputs] cors_origins`, which the CORS middleware then validates. A
    request without `Origin` (a `glances -c` client, curl) is same-origin;
    so is `Sec-Fetch-Site: same-origin`, which no page script can set, while a
    reverse proxy may rewrite `Host`. Otherwise `Origin: null` is foreign, and
    only host:port is compared: behind a TLS-terminating proxy the scheme the
    browser saw is unknowable.

    The headers go on the `http.response.start` message only, so a streamed
    body (MCP's SSE) is untouched.
    """

    def __init__(self, app, *, cors_origins: list[str], frame_ancestors: list[str]) -> None:  # noqa: ANN001
        self.app = app
        self._cors_origins = frozenset(cors_origins)
        self._headers = _security_headers(frame_ancestors)

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message) -> None:  # noqa: ANN001
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self._headers:
                    headers[name] = value
            await send(message)

        if scope["method"] in _WRITE_METHODS and self._is_cross_site(Headers(scope=scope)):
            response = JSONResponse(status_code=403, content={"detail": "Cross-site request refused"})
            await response(scope, receive, send_with_headers)
            return
        await self.app(scope, receive, send_with_headers)

    def _is_cross_site(self, headers: Headers) -> bool:
        origin = headers.get("origin")
        if origin is not None and ("*" in self._cors_origins or origin in self._cors_origins):
            return False
        fetch_site = headers.get("sec-fetch-site")
        if fetch_site == "cross-site":
            return True
        if origin is None or fetch_site == "same-origin":
            return False
        return urlsplit(origin).netloc.lower() != headers.get("host", "").lower()


def _wire_trusted_hosts(app: FastAPI, config: GlancesConfig, args: argparse.Namespace | None = None) -> None:
    """Filter requests by ``Host`` header against an allowlist.

    ``[outputs] webui_allowed_hosts`` when set. Otherwise, a loopback bind
    gets the loopback names (`_LOOPBACK_ALLOWED_HOSTS`): DNS rebinding
    targets exactly a service on 127.0.0.1, so leaving it unfiltered let any
    web page read the API (security audit 2026-10-04, M2; MCP already
    defaults the same way). A non-loopback bind cannot guess its own names:
    nothing is wired and a WARNING says the mitigation is off (CVE-2026-32632).
    """
    allowed = _csv_to_list(config.get("outputs", "webui_allowed_hosts", []))
    if not allowed:
        # `--bind` wins over the config key, as in main.assemble.
        bind = getattr(args, "bind", None) or config.get("outputs", "bind_address", _DEFAULT_BIND_ADDRESS)
        if not _is_loopback(bind):
            logger.warning(
                "[outputs] webui_allowed_hosts is not set and bind_address=%s is not loopback. "
                "DNS rebinding mitigation (CVE-2026-32632) is disabled.",
                bind,
            )
            return
        allowed = list(_LOOPBACK_ALLOWED_HOSTS)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed)


def _wire_cors(app: FastAPI, config: GlancesConfig) -> None:
    """Wire CORS only when an explicit origin allowlist is configured.

    A wildcard origin combined with credentials is invalid per the CORS
    spec (CVE-2026-32610). When detected, downgrade ``allow_credentials``
    to ``False`` with a WARNING — do not refuse to start.
    """
    origins = _csv_to_list(config.get("outputs", "cors_origins", []))
    allow_credentials = config.get("outputs", "cors_allow_credentials", False)

    if any(o == "*" for o in origins) and allow_credentials:
        logger.warning(
            "[outputs] cors_origins='*' with cors_allow_credentials=True is invalid "
            "per the CORS spec (CVE-2026-32610). Forcing allow_credentials=False."
        )
        allow_credentials = False

    if not origins:
        return

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_credentials,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
    )


def _wire_rate_limit(app: FastAPI, config: GlancesConfig) -> None:
    """Limit requests per client address, between TrustedHost and CORS (§4.5).

    The general limit is off unless ``rate_limit_per_minute`` is set; the
    failed-authentication one is on (``auth_fail_per_minute``, 0 turns it off).
    """
    per_minute = config.get("outputs", "rate_limit_per_minute", 0)
    auth_fail_per_minute = config.get("outputs", "auth_fail_per_minute", _DEFAULT_AUTH_FAIL_PER_MINUTE)
    if per_minute <= 0 and auth_fail_per_minute <= 0:
        return
    app.add_middleware(
        RateLimitMiddleware,
        per_minute=per_minute,
        burst=config.get("outputs", "rate_limit_burst", 0),
        auth_fail_per_minute=auth_fail_per_minute,
        # Set by `_wire_auth`, which runs first; None without a password.
        known_credentials=app.state.known_credentials,
    )


def _wire_auth(app: FastAPI, config: GlancesConfig) -> None:
    """Install the Basic + Bearer authentication middleware.

    Matches v4 behaviour: JWT Bearer is *only* enabled when a Basic-Auth
    password is configured — otherwise there is no path to mint a token
    through ``/api/5/token`` (which lands in Phase 1.6).
    """
    password_hash = config.get("outputs", "password", "")
    if not password_hash:
        return  # No auth configured — startup warning is emitted by build_app().
    if not is_password_hash(password_hash):
        # Fail closed: `verify_password` answers False to every credential
        # on such a value (security audit 2026-10-17, I-4).
        logger.critical(
            "[outputs] password is not a hash made by `glances --set-password` "
            "(pbkdf2_sha256$<iterations>$<salt>$<hex digest>): every login will be refused"
        )

    username = config.get("outputs", "username", _DEFAULT_USERNAME)
    jwt_secret = config.get("outputs", "jwt_secret_key", "") or None
    jwt_expire = config.get("outputs", "jwt_expire_minutes", _DEFAULT_JWT_EXPIRE_MINUTES)
    jwt_handler = JWTHandler(secret_key=jwt_secret, expire_minutes=jwt_expire, username=username)
    app.state.jwt_handler = jwt_handler
    known = KnownCredentials(jwt_handler)
    app.state.known_credentials = known

    if not jwt_secret:
        logger.info(
            "[outputs] jwt_secret_key not set — generated an ephemeral key. "
            "Tokens become invalid on every restart. Set jwt_secret_key for stable tokens."
        )

    @app.middleware("http")
    async def authenticate(request: Request, call_next):  # noqa: ANN001 — FastAPI middleware signature
        if route_path(request.scope) in UNAUTH_PATHS:
            return await call_next(request)

        auth = request.headers.get("Authorization", "")

        # JWT Bearer takes precedence — checked first so Bearer Authorization
        # headers are never confused with Basic.
        if auth.startswith("Bearer "):
            token = auth[len("Bearer ") :].strip()
            if jwt_handler.verify_token(token) is not None:
                return await call_next(request)
            return _unauth_response(scheme="Bearer")

        if auth.startswith("Basic "):
            # PBKDF2 is ~50 ms of CPU: `check_login` keeps it off the event
            # loop the scheduler shares, and out of the default executor its
            # plugins use (anyio's threadpool, as v4's sync endpoints). A
            # header proven good before is not checked again.
            try:
                accepted = await check_login(auth, known, username, password_hash)
            except PasswordCheckBusy:
                return _busy_response()
            if accepted:
                return await call_next(request)

        return _unauth_response(scheme="Basic")


def _unauth_response(*, scheme: str) -> JSONResponse:
    headers = {"WWW-Authenticate": 'Basic realm="Glances"' if scheme == "Basic" else "Bearer"}
    return JSONResponse(status_code=401, content={"detail": "Authentication required"}, headers=headers)


def _busy_response() -> JSONResponse:
    """`PasswordCheckBusy`: nothing was checked. Not a 401, so the failed-login limiter gives the try back."""
    return JSONResponse(
        status_code=503, content={"detail": "Too many logins in progress"}, headers={"Retry-After": "1"}
    )


# ---------------------------------------------------------- endpoints


def _register_health_endpoints(app: FastAPI) -> None:
    """Register ``/status`` (v4-compat) and ``/healthz`` (k8s-compat) probes.

    Both endpoints return the same payload. They are *defined* on the app
    but listed in ``UNAUTH_PATHS`` so the auth middleware bypasses them.
    """

    async def status_handler(request: Request):
        # `version` is the API version, as v4's /api/4/status reports it;
        # `glances_version` is the release the server runs, which the WebUI
        # footer shows. Kept on the probe rather than on a route of its own:
        # v4 already serves the release from its own /status.
        # `history` tells the WebUI whether any plugin records a history
        # (`[global] history_size=0` / `--disable-history` leave no store):
        # it only makes the historised fields clickable when it is true.
        history = any(getattr(plugin, "history", None) is not None for plugin in request.app.state.plugins.values())
        return {"status": "ok", "version": __apiversion__, "glances_version": __version__, "history": history}

    app.add_api_route("/status", status_handler, methods=["GET"], tags=["health"])
    app.add_api_route("/healthz", status_handler, methods=["GET"], tags=["health"])


# ---------------------------------------------------------- helpers


def _csv_to_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        return [item.strip() for item in raw.split(",") if item.strip()]
    return []


def _is_loopback(addr: str) -> bool:
    return addr in _LOOPBACK_HOSTS


def _auth_is_configured(config: GlancesConfig) -> bool:
    return bool(config.get("outputs", "password", ""))
