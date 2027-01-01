#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — unit tests for the FastAPI app skeleton.

Test stack: pytest + pytest-asyncio (auto mode). See architecture decisions §9.

Coverage:
- build_app returns a configured FastAPI app exposing state
- /status and /healthz: 200 OK, identical payload, no auth required
- Swagger / ReDoc default-on, disabled when api_doc=false
- AuthMiddleware: Basic round-trip, Bearer round-trip, wrong creds → 401
- AuthMiddleware: probes exempt even when auth is configured
- AuthMiddleware: not wired when password is absent
- CORSMiddleware: origin allowlist enforced; wildcard + credentials downgrade
- TrustedHostMiddleware: hostname allowlist enforced; warning when bind is non-loopback
- Startup WARNING when running unauthenticated
- /docs and /redoc reachable; api_doc=false → 404
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import importlib
import importlib.util
import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from glances import __version__, security
from glances.config import GlancesConfig
from glances.security import hash_password
from glances.stats_store import StatsStore
from glances.webserver import build_app, register_plugin

# ----------------------------------------------------------------- fixtures


@pytest.fixture
def config_factory(tmp_path, monkeypatch):
    """Build a hermetic ``GlancesConfig`` and let tests overlay ``[outputs]`` keys."""

    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "no-system.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("GLANCES_CONFIG_FILE", raising=False)
    # Strip any pre-existing GLANCES_* env vars so tests are deterministic.
    for env_key in list(__import__("os").environ):
        if env_key.startswith("GLANCES_"):
            monkeypatch.delenv(env_key, raising=False)

    def make(**outputs) -> GlancesConfig:
        for key, value in outputs.items():
            env_var = f"GLANCES_OUTPUTS__{key.upper()}"
            monkeypatch.setenv(env_var, str(value))
        return GlancesConfig()

    return make


@pytest.fixture
def store() -> StatsStore:
    return StatsStore()


# ------------------------------------------------------------- build_app


def test_build_app_exposes_state(config_factory, store):
    config = config_factory()
    app = build_app(config=config, store=store)
    assert app.state.config is config
    assert app.state.store is store
    assert app.state.alerts is None
    assert app.state.jwt_handler is None


def test_build_app_with_alerts_object(config_factory, store):
    config = config_factory()
    sentinel = object()
    app = build_app(config=config, store=store, alerts=sentinel)  # type: ignore[arg-type]
    assert app.state.alerts is sentinel


# ------------------------------------------------------------- health probes


def test_status_endpoint(config_factory, store):
    config = config_factory()
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        r = client.get("/status")
    assert r.status_code == 200
    # `version` is the API version; `glances_version` is the release, which the
    # WebUI footer reads from here (v4 serves it from its own /status too).
    # No plugin is registered here, hence no history store to announce.
    assert r.json() == {"status": "ok", "version": "5", "glances_version": __version__, "history": False}


def test_status_endpoint_announces_the_history_store(config_factory, store):
    app = build_app(config=config_factory(), store=store)
    recording = SimpleNamespace(history=object())
    app.state.plugins = {"cpu": recording}
    with TestClient(app) as client:
        assert client.get("/status").json()["history"] is True
    recording.history = None
    with TestClient(app) as client:
        assert client.get("/status").json()["history"] is False


def test_healthz_alias_returns_same_payload(config_factory, store):
    config = config_factory()
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        status = client.get("/status").json()
        healthz = client.get("/healthz").json()
    assert status == healthz


def test_probes_exempt_from_auth(config_factory, store):
    config = config_factory(password=hash_password("hunter2"))
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        # No Authorization header at all — must still pass.
        assert client.get("/status").status_code == 200
        assert client.get("/healthz").status_code == 200


# ------------------------------------------------------------- auth basic


def _basic_header(user: str, password: str) -> dict[str, str]:
    encoded = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
    return {"Authorization": f"Basic {encoded}"}


def test_basic_auth_accepts_correct_credentials(config_factory, store):
    config = config_factory(password=hash_password("hunter2"))
    app = build_app(config=config, store=store)
    # Plant a non-probe route so we exercise the middleware on a path that
    # is *not* in UNAUTH_PATHS. Otherwise the request bypasses auth entirely.
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app) as client:
        r = client.get("/secret", headers=_basic_header("glances", "hunter2"))
    assert r.status_code == 200


def test_basic_auth_rejects_wrong_password(config_factory, store):
    config = config_factory(password=hash_password("hunter2"))
    app = build_app(config=config, store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app) as client:
        r = client.get("/secret", headers=_basic_header("glances", "wrong"))
    assert r.status_code == 401
    assert "Basic" in r.headers.get("WWW-Authenticate", "")


def test_basic_auth_rejects_wrong_username(config_factory, store):
    config = config_factory(password=hash_password("hunter2"), username="alice")
    app = build_app(config=config, store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app) as client:
        r = client.get("/secret", headers=_basic_header("glances", "hunter2"))
    assert r.status_code == 401


def test_basic_auth_rejects_missing_authorization(config_factory, store):
    config = config_factory(password=hash_password("hunter2"))
    app = build_app(config=config, store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app) as client:
        r = client.get("/secret")
    assert r.status_code == 401


def test_basic_auth_rejects_garbage_basic_header(config_factory, store):
    config = config_factory(password=hash_password("hunter2"))
    app = build_app(config=config, store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app) as client:
        # Invalid base64 in the Basic credentials section.
        r = client.get("/secret", headers={"Authorization": "Basic !!!notb64!!!"})
    assert r.status_code == 401


# ------------------------------------------------------------- auth bearer


def test_bearer_auth_accepts_valid_jwt(config_factory, store):
    config = config_factory(
        password=hash_password("hunter2"),
        jwt_secret_key="stable-secret-of-at-least-thirty-two-bytes",
    )
    app = build_app(config=config, store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    token = app.state.jwt_handler.create_access_token("glances")
    with TestClient(app) as client:
        r = client.get("/secret", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


def test_bearer_auth_rejects_invalid_jwt(config_factory, store):
    config = config_factory(
        password=hash_password("hunter2"),
        jwt_secret_key="stable-secret-of-at-least-thirty-two-bytes",
    )
    app = build_app(config=config, store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app) as client:
        r = client.get("/secret", headers={"Authorization": "Bearer not-a-real-jwt"})
    assert r.status_code == 401
    assert r.headers.get("WWW-Authenticate") == "Bearer"


# ------------------------------------------------------------- no auth


def test_no_auth_when_password_absent(config_factory, store):
    config = config_factory()
    app = build_app(config=config, store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    assert app.state.jwt_handler is None
    with TestClient(app) as client:
        # No auth configured → routes are open.
        assert client.get("/secret").status_code == 200


def test_warning_logged_when_unauthenticated(config_factory, store, caplog):
    config = config_factory()
    with caplog.at_level(logging.WARNING):
        build_app(config=config, store=store)
    assert any("unauthenticated" in rec.message for rec in caplog.records)


# ------------------------------------------------------------- GZip


def test_api_responses_are_gzipped_above_the_minimum_size(config_factory, store):
    """v4 `GZipMiddleware(minimum_size=1000)`: a large `/all` is compressed, a small probe is not."""

    class _Big:
        plugin_name = "big"

        def get_api_payload(self):
            return {f"field_{i}": i for i in range(200)}

    app = build_app(config=config_factory(), store=store)
    register_plugin(app, _Big())
    client = TestClient(app)
    resp = client.get("/api/5/all", headers={"Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    assert resp.headers["Content-Encoding"] == "gzip"
    assert resp.json()["big"]["field_199"] == 199
    assert "Content-Encoding" not in client.get("/status", headers={"Accept-Encoding": "gzip"}).headers


# ------------------------------------------------------------- CORS


def test_cors_allowlist_enforced(config_factory, store):
    config = config_factory(cors_origins="https://allowed.example")
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        # Allowed origin → ACAO echoed back.
        r = client.get("/status", headers={"Origin": "https://allowed.example"})
        assert r.headers.get("access-control-allow-origin") == "https://allowed.example"
        # Disallowed origin → header absent.
        r = client.get("/status", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in r.headers


def test_cors_wildcard_with_credentials_downgrades(config_factory, store, caplog):
    config = config_factory(cors_origins="*", cors_allow_credentials="true")
    with caplog.at_level(logging.WARNING):
        app = build_app(config=config, store=store)
    assert any("CORS spec" in rec.message or "CVE-2026-32610" in rec.message for rec in caplog.records)
    with TestClient(app) as client:
        r = client.get("/status", headers={"Origin": "https://any.example"})
    # The wildcard is honoured but credentials are off.
    assert r.headers.get("access-control-allow-origin") == "*"
    assert r.headers.get("access-control-allow-credentials") is None


def test_cors_multi_origin_allowlist_with_wildcard_downgrades(config_factory, store, caplog):
    """A multi-entry allowlist containing '*' must still trip the credentials guard.

    v4's guard used exact list equality (`cors_origins == ["*"]`), which a
    multi-origin allowlist like `*,https://trusted` slipped past
    (GHSA-fp27-88fp-2phg). v5's `_wire_cors` uses a membership test; this
    locks that in.
    """
    config = config_factory(cors_origins="*,https://trusted.example", cors_allow_credentials="true")
    with caplog.at_level(logging.WARNING):
        app = build_app(config=config, store=store)
    assert any("CORS spec" in rec.message or "CVE-2026-32610" in rec.message for rec in caplog.records)
    with TestClient(app) as client:
        r = client.get("/status", headers={"Origin": "https://trusted.example"})
    assert r.headers.get("access-control-allow-credentials") is None


@pytest.mark.parametrize("origin", ["https://a.example", "https://b.example"])
def test_cors_echoes_each_origin_of_a_multi_origin_allowlist(origin, config_factory, store):
    """v4 `test_xmlrpc` 031/032 (CVE-2026-46608): the matching origin is
    echoed, never `*`, and the answer varies by Origin for caches."""
    config = config_factory(cors_origins="https://a.example,https://b.example")
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        r = client.get("/status", headers={"Origin": origin})
    assert r.headers.get("access-control-allow-origin") == origin
    assert "Origin" in r.headers.get("vary", "")


def test_cors_no_origin_header_gets_no_allow_origin(config_factory, store):
    config = config_factory(cors_origins="https://a.example,https://b.example")
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        r = client.get("/status")
    assert "access-control-allow-origin" not in r.headers


def test_cors_absent_by_default(config_factory, store):
    config = config_factory()
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        r = client.get("/status", headers={"Origin": "https://any.example"})
    assert "access-control-allow-origin" not in r.headers


# ------------------------------------------------------------- TrustedHost


def test_trusted_host_allowlist_enforced(config_factory, store):
    config = config_factory(webui_allowed_hosts="glances.example,glances.local")
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        r = client.get("/status", headers={"Host": "glances.example"})
        assert r.status_code == 200
        r = client.get("/status", headers={"Host": "evil.example"})
        assert r.status_code == 400


@pytest.mark.parametrize(
    ("allowed", "host", "status"),
    [
        ("*.glances.test", "node1.glances.test", 200),
        # The wildcard needs a subdomain: the bare domain is not let through.
        ("*.glances.test", "glances.test", 400),
        # The port is not part of the match.
        ("127.0.0.1", "127.0.0.1:61208", 200),
    ],
)
def test_trusted_host_wildcard_and_port(allowed, host, status, config_factory, store):
    app = build_app(config=config_factory(webui_allowed_hosts=allowed), store=store)
    with TestClient(app) as client:
        assert client.get("/status", headers={"Host": host}).status_code == status


def test_trusted_host_rejects_a_request_without_host(config_factory, store):
    """An HTTP/1.0 request may omit Host; TestClient always sends one, so the
    ASGI scope is built by hand."""
    app = build_app(config=config_factory(webui_allowed_hosts="127.0.0.1"), store=store)
    scope = {
        "type": "http",
        "http_version": "1.0",
        "method": "GET",
        "scheme": "http",
        "path": "/status",
        "raw_path": b"/status",
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 61208),
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 400


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("localhost:61208", 200),
        ("127.0.0.1:61208", 200),
        pytest.param(
            "[::1]:61208",
            200,
            marks=pytest.mark.skipif(
                not hasattr(importlib.import_module("starlette._utils"), "parse_host_header"),
                reason="this starlette cannot parse a bracketed IPv6 Host header (fixed in 1.7)",
            ),
        ),
        ("rebind.attacker.example:61208", 400),
        ("rebind.attacker.example", 400),
    ],
)
def test_loopback_bind_answers_loopback_hosts_only_by_default(host, status, config_factory, store):
    """Audit M2: DNS rebinding targets a server on 127.0.0.1, the default bind."""
    app = build_app(config=config_factory(), store=store)
    with TestClient(app) as client:
        assert client.get("/api/5/config", headers={"Host": host}).status_code == status


def test_non_loopback_bind_without_allowlist_filters_no_host(config_factory, store):
    """A server bound to the network cannot guess the names it is reached by."""
    exposed = argparse.Namespace(bind="0.0.0.0", disable_webui=True)
    app = build_app(config=config_factory(), store=store, args=exposed)
    with TestClient(app) as client:
        assert client.get("/status", headers={"Host": "glances.lan"}).status_code == 200


def test_trusted_host_warning_when_bind_non_loopback(config_factory, store, caplog):
    config = config_factory(bind_address="0.0.0.0")
    with caplog.at_level(logging.WARNING):
        build_app(config=config, store=store)
    assert any("webui_allowed_hosts" in rec.message for rec in caplog.records)


def test_trusted_host_no_warning_when_bind_loopback(config_factory, store, caplog):
    config = config_factory(bind_address="127.0.0.1")
    with caplog.at_level(logging.WARNING):
        build_app(config=config, store=store)
    assert not any("webui_allowed_hosts" in rec.message for rec in caplog.records)


def test_trusted_host_warning_follows_the_cli_bind(config_factory, store, caplog):
    """`--bind` overrides `[outputs] bind_address` (main.assemble): the
    warning must follow the address actually bound, in both directions."""
    exposed = argparse.Namespace(bind="0.0.0.0", disable_webui=True)
    with caplog.at_level(logging.WARNING):
        build_app(config=config_factory(), store=store, args=exposed)
    assert any("webui_allowed_hosts" in rec.message for rec in caplog.records)

    caplog.clear()
    loopback = argparse.Namespace(bind="127.0.0.1", disable_webui=True)
    with caplog.at_level(logging.WARNING):
        build_app(config=config_factory(bind_address="0.0.0.0"), store=store, args=loopback)
    assert not any("webui_allowed_hosts" in rec.message for rec in caplog.records)


# ------------------------------------------------------------- docs


def test_docs_default_on(config_factory, store):
    config = config_factory()
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 200
        assert client.get("/redoc").status_code == 200
        assert client.get("/openapi.json").status_code == 200


def test_docs_disabled_by_config(config_factory, store):
    config = config_factory(api_doc="false")
    app = build_app(config=config, store=store)
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404, "the schema goes with the doc pages (W-1)"


# ------------------------------------------------------------- attach_mcp (G3-MCP Task 2)


def _has_mount(app, prefix: str) -> bool:
    """Return True if `app` has a Mount route whose path starts with `prefix`."""
    from starlette.routing import Mount

    return any(isinstance(r, Mount) and r.path == prefix for r in app.routes)


def test_build_app_does_not_mount_mcp_by_default(config_factory, store):
    """Without [outputs] enable_mcp=true, /mcp must NOT be mounted."""
    config = config_factory()
    app = build_app(config=config, store=store)
    assert not _has_mount(app, "/mcp")
    with TestClient(app) as client:
        assert client.get("/mcp").status_code == 404


def test_attach_mcp_skips_when_gate_off(config_factory, store):
    from glances.webserver import attach_mcp

    config = config_factory()
    app = build_app(config=config, store=store)
    attached = attach_mcp(app, config=config, store=store, plugins=[])
    assert attached is False
    assert not _has_mount(app, "/mcp")


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp is not installed (optional)")
def test_attach_mcp_mounts_when_gate_on(config_factory, store):
    """[outputs] enable_mcp=true → /mcp is mounted."""
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true")
    app = build_app(config=config, store=store)
    attached = attach_mcp(app, config=config, store=store, plugins=[])
    assert attached is True
    assert _has_mount(app, "/mcp")


# --mcp-path / [outputs] mcp_path (v4 parity, decided 2026-09-26)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("/glances/mcp", "/glances/mcp"), ("glances/mcp/", "/glances/mcp"), ("", "/mcp")],
)
def test_mcp_path_is_normalised(raw, expected, config_factory):
    """A leading `/` is added and a trailing one dropped, as in v4."""
    from glances.webserver import resolve_mcp_path

    assert resolve_mcp_path(config_factory(mcp_path=raw)) == expected


def test_mcp_path_defaults_to_mcp(config_factory):
    from glances.webserver import resolve_mcp_path

    assert resolve_mcp_path(config_factory()) == "/mcp"


@pytest.mark.parametrize("raw", ["/", "/api", "/api/5", "/api/5/mcp", "/docs", "/redoc", "/static/mcp", "/status"])
def test_mcp_path_that_would_shadow_a_route_falls_back(raw, config_factory, caplog):
    from glances.webserver import resolve_mcp_path

    with caplog.at_level(logging.WARNING):
        assert resolve_mcp_path(config_factory(mcp_path=raw)) == "/mcp"
    assert "mcp_path" in caplog.text


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp is not installed (optional)")
def test_attach_mcp_mounts_at_the_configured_path(config_factory, store):
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true", mcp_path="/glances/mcp")
    app = build_app(config=config, store=store)
    assert attach_mcp(app, config=config, store=store, plugins=[]) is True
    assert _has_mount(app, "/glances/mcp")
    assert not _has_mount(app, "/mcp")


def test_a_custom_mcp_path_stays_behind_auth(config_factory, store):
    """The auth middleware covers every path outside UNAUTH_PATHS, so moving
    the mount does not move it out of reach of the password."""
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true", mcp_path="/glances/mcp", password=hash_password("hunter2"))
    app = build_app(config=config, store=store)
    attach_mcp(app, config=config, store=store, plugins=[])
    with TestClient(app) as client:
        assert client.get("/glances/mcp/sse").status_code == 401


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp is not installed (optional)")
def test_a_custom_mcp_path_keeps_the_dns_rebinding_guard(config_factory, store):
    """MCP's own TransportSecuritySettings do not depend on the mount path.

    Bound to the network, so the REST layer filters no Host and the 421 is
    MCP's own (a loopback bind would answer 400 before MCP sees the request)."""
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true", mcp_path="/glances/mcp")
    app = build_app(config=config, store=store, args=argparse.Namespace(bind="0.0.0.0", disable_webui=True))
    attach_mcp(app, config=config, store=store, plugins=[])
    url = "/glances/mcp/messages/?session_id=" + "0" * 32
    body = {"content": b"{}", "headers": {"content-type": "application/json"}}
    with TestClient(app, raise_server_exceptions=False) as client:
        evil = client.post(url, **{**body, "headers": {**body["headers"], "host": "evil.example"}})
        local = client.post(url, **{**body, "headers": {**body["headers"], "host": "localhost:61208"}})
    assert evil.status_code == 421
    assert local.status_code != 421


# Streamable HTTP transport, served next to SSE: clients that only speak it
# (OpenCode 2.x POSTs to the URL and never falls back to SSE) get a 405 otherwise.
_MCP_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
}
_MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def _mcp_streamable_app(config_factory, store, **conf):
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true", **conf)
    app = build_app(config=config, store=store, args=argparse.Namespace(bind="0.0.0.0", disable_webui=True))
    assert attach_mcp(app, config=config, store=store, plugins=[]) is True
    return app


@pytest.mark.parametrize("mcp_path", ["/mcp", "/glances/mcp"])
def test_mcp_streamable_http_answers_initialize(mcp_path, config_factory, store):
    pytest.importorskip("mcp")
    app = _mcp_streamable_app(config_factory, store, mcp_path=mcp_path)
    # `with`: the session manager only runs inside the app lifespan.
    with TestClient(app, base_url="http://localhost:61208") as client:
        resp = client.post(mcp_path, json=_MCP_INIT, headers=_MCP_HEADERS)
    assert resp.status_code == 200
    assert resp.headers.get("mcp-session-id")
    assert '"serverInfo"' in resp.text


@pytest.mark.parametrize("host", ["myserver.example.com", "myserver.example.com:61208", "localhost"])
def test_mcp_allowed_host_with_or_without_a_port(host, config_factory, store):
    """A client leaves the default port (80, 443) out of `Host` and `Origin`: a
    server published there, e.g. by a TLS reverse proxy, must accept both forms."""
    pytest.importorskip("mcp")
    app = _mcp_streamable_app(config_factory, store, mcp_allowed_hosts="localhost,myserver.example.com")
    with TestClient(app) as client:
        headers = {**_MCP_HEADERS, "host": host, "origin": f"https://{host}"}
        assert client.post("/mcp", json=_MCP_INIT, headers=headers).status_code == 200
        for name in ("evil.example.com", "myserver.example.com.evil.example.com"):
            refused = client.post("/mcp", json=_MCP_INIT, headers={**_MCP_HEADERS, "host": name})
            assert refused.status_code == 421


def test_mcp_streamable_http_keeps_sse_served(config_factory, store):
    """Adding the transport moves nothing: SSE's message endpoint still answers
    (404 = unknown session, i.e. routed to the SSE transport, not to a 405)."""
    pytest.importorskip("mcp")
    app = _mcp_streamable_app(config_factory, store)
    with TestClient(app, base_url="http://localhost:61208") as client:
        resp = client.post("/mcp/messages/?session_id=" + "0" * 32, json={}, headers=_MCP_HEADERS)
    assert resp.status_code == 404


def test_mcp_streamable_http_stays_behind_auth(config_factory, store):
    pytest.importorskip("mcp")
    app = _mcp_streamable_app(config_factory, store, password=hash_password("hunter2"))
    with TestClient(app, base_url="http://localhost:61208") as client:
        assert client.post("/mcp", json=_MCP_INIT, headers=_MCP_HEADERS).status_code == 401


def test_mcp_streamable_http_keeps_the_dns_rebinding_guard(config_factory, store):
    pytest.importorskip("mcp")
    app = _mcp_streamable_app(config_factory, store)
    with TestClient(app, base_url="http://evil.example", raise_server_exceptions=False) as client:
        assert client.post("/mcp", json=_MCP_INIT, headers=_MCP_HEADERS).status_code == 421


def test_mcp_sse_endpoint_streams_events(config_factory, store):
    """v4 `test_mcp::test_001`: the SSE stream never ends, so the ASGI app is
    driven by hand and cancelled once the response has started."""
    pytest.importorskip("mcp")
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true")
    app = build_app(config=config, store=store)
    attach_mcp(app, config=config, store=store, plugins=[])
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/mcp/sse",
        "raw_path": b"/mcp/sse",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"localhost:61208")],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 61208),
    }

    async def drive():
        started = asyncio.get_running_loop().create_future()

        async def receive():
            await asyncio.Event().wait()  # the client never disconnects

        async def send(message):
            if message["type"] == "http.response.start" and not started.done():
                started.set_result(message)

        task = asyncio.create_task(app(scope, receive, send))
        try:
            return await asyncio.wait_for(started, 5)
        finally:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task

    start = asyncio.run(drive())
    assert start["status"] == 200
    assert "text/event-stream" in dict(start["headers"])[b"content-type"].decode()


@pytest.mark.parametrize("path", ["/api/5/pluginslist", "/mcp/sse"])
def test_cors_preflight_is_answered_before_auth(path, config_factory, store):
    """v4 `test_mcp::test_auth_options_preflight_bypasses_auth`: a browser
    sends no credentials on a preflight, so CORS (outside Auth) answers it."""
    pytest.importorskip("mcp")
    from glances.webserver import attach_mcp

    config = config_factory(
        enable_mcp="true", password=hash_password("hunter2"), cors_origins="https://trusted.example"
    )
    app = build_app(config=config, store=store)
    attach_mcp(app, config=config, store=store, plugins=[])
    headers = {"Origin": "https://trusted.example", "Access-Control-Request-Method": "GET"}
    with TestClient(app) as client:
        r = client.options(path, headers=headers)
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") == "https://trusted.example"


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp is not installed (optional)")
def test_attach_mcp_records_server_in_app_state(config_factory, store):
    """Successful attach exposes the MCP server via app.state for diagnostics."""
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true")
    app = build_app(config=config, store=store)
    attach_mcp(app, config=config, store=store, plugins=[])
    assert app.state.mcp_server is not None


def test_attach_mcp_skipped_path_emits_no_warning(config_factory, store, caplog):
    """Gate off is the common case — must not log anything."""
    from glances.webserver import attach_mcp

    config = config_factory()
    app = build_app(config=config, store=store)
    with caplog.at_level(logging.WARNING):
        attach_mcp(app, config=config, store=store, plugins=[])
    mcp_warnings = [r for r in caplog.records if "MCP" in r.message and r.levelno >= logging.WARNING]
    assert mcp_warnings == []


def test_attach_mcp_does_not_log_gaps_when_registry_complete(config_factory, store, caplog):
    """Every v4 plugin is ported to v5 as of G4-processlist — the
    "not yet ported" line must NOT appear at MCP mount time.

    If ``KNOWN_MISSING_PLUGINS`` ever grows again (a regression port
    or a new v4-only plugin), flip this test to re-assert the gap list.
    """
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true")
    app = build_app(config=config, store=store)
    with caplog.at_level(logging.INFO):
        attach_mcp(app, config=config, store=store, plugins=[])

    msgs = " ".join(r.message for r in caplog.records if r.levelno == logging.INFO)
    assert "not yet ported" not in msgs


def test_attach_mcp_no_longer_announces_a_history_gap(config_factory, store, caplog):
    """The INFO line announcing empty history datasets went with the history
    store (design 2026-09-26 §5.6): MCP now serves real history."""
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true")
    app = build_app(config=config, store=store)
    with caplog.at_level(logging.INFO):
        attach_mcp(app, config=config, store=store, plugins=[])

    msgs = " ".join(r.message for r in caplog.records if r.levelno == logging.INFO)
    assert "history" not in msgs.lower()


def test_attach_mcp_logs_when_package_missing(config_factory, store, monkeypatch, caplog):
    """If MCP_AVAILABLE is False, attach_mcp returns False + clear WARN."""
    from glances.outputs import glances_mcp
    from glances.webserver import attach_mcp

    monkeypatch.setattr(glances_mcp, "MCP_AVAILABLE", False)

    config = config_factory(enable_mcp="true")
    app = build_app(config=config, store=store)
    with caplog.at_level(logging.WARNING):
        attached = attach_mcp(app, config=config, store=store, plugins=[])

    assert attached is False
    assert not _has_mount(app, "/mcp")
    msgs = " ".join(r.message for r in caplog.records if r.levelno >= logging.WARNING)
    assert "mcp" in msgs.lower()
    assert "pip install" in msgs


# ------------------------------------------------------------- helper


async def _ok_handler():
    return {"ok": True}


# ------------------------------------------------------- WebUI serving (G9-1)


def _args(**overrides):
    base = {"disable_webui": False}
    base.update(overrides)
    return argparse.Namespace(**base)


def test_index_is_served_when_the_webui_is_enabled(config_factory, store):
    app = build_app(config=config_factory(), store=store, args=_args())

    with TestClient(app) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "glances.js" in response.text
    assert "<title>Glances</title>" in response.text


def test_static_directory_is_mounted(config_factory, store):
    """Asserted against the committed bundle in public/."""
    app = build_app(config=config_factory(), store=store, args=_args())

    with TestClient(app) as client:
        response = client.get("/static/glances.js")

    assert response.status_code == 200


def test_disable_webui_unregisters_both_routes(config_factory, store):
    """Assert on the route table, not on a 404: a 404 can come from anywhere,
    and a disabled WebUI must not leave the asset directory reachable."""
    app = build_app(config=config_factory(), store=store, args=_args(disable_webui=True))

    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/" not in paths
    assert "/static" not in paths

    with TestClient(app) as client:
        assert client.get("/").status_code == 404
        assert client.get("/static/glances.js").status_code == 404


def test_webui_is_absent_when_no_args_namespace_is_supplied(config_factory, store):
    """build_app() without args is the embedder / unit-test path. It must not
    start serving a UI by accident."""
    app = build_app(config=config_factory(), store=store)

    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/" not in paths


def test_index_requires_authentication_when_a_password_is_configured(config_factory, store):
    """UNAUTH_PATHS is {"/status", "/healthz", "/api/5/token"}, so the WebUI
    is behind auth -- v4 parity. Pinned so a future UNAUTH_PATHS edit cannot
    expose it silently."""
    config = config_factory(password=hash_password("hunter2"))
    app = build_app(config=config, store=store, args=_args())

    with TestClient(app) as client:
        assert client.get("/").status_code == 401
        assert client.get("/", headers=_basic_header("glances", "hunter2")).status_code == 200


def test_cors_policy_applies_to_the_index(config_factory, store):
    """Spec 5 claims `/` inherits the CORS wiring. A new route silently
    falling outside a middleware is how these protections rot, so verify it
    rather than assume it."""
    config = config_factory(cors_origins="https://trusted.example")
    app = build_app(config=config, store=store, args=_args())

    with TestClient(app) as client:
        allowed = client.get("/", headers={"Origin": "https://trusted.example"})
        denied = client.get("/", headers={"Origin": "https://evil.example"})

    assert allowed.headers.get("access-control-allow-origin") == "https://trusted.example"
    assert "access-control-allow-origin" not in denied.headers


def test_trusted_host_middleware_applies_to_the_index(config_factory, store):
    """TrustedHostMiddleware is the outermost middleware, so a new route
    inherits DNS-rebinding protection. Verify rather than assume."""
    config = config_factory(webui_allowed_hosts="trusted.example")
    app = build_app(config=config, store=store, args=_args())

    with TestClient(app) as client:
        assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
        assert client.get("/", headers={"Host": "trusted.example"}).status_code == 200


def test_webui_missing_assets_warns_and_falls_back_to_rest_only(config_factory, store, monkeypatch, tmp_path, caplog):
    """A source checkout or a trimmed package with no `npm run build` must
    still serve the REST API: the missing-assets guard in _wire_webui() logs
    a WARNING and skips the WebUI routes instead of crashing build_app()."""
    from glances import webserver

    missing = tmp_path / "does-not-exist"
    monkeypatch.setattr(webserver, "_STATIC_PATH", missing / "public")
    monkeypatch.setattr(webserver, "_TEMPLATE_PATH", missing / "templates")

    with caplog.at_level(logging.WARNING):
        app = build_app(config=config_factory(), store=store, args=_args())

    assert any("WebUI assets not found" in r.message for r in caplog.records)

    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/" not in paths
    assert "/static" not in paths

    with TestClient(app) as client:
        assert client.get("/status").status_code == 200


def _webui_tree(root):
    """A WebUI laid out as v4's `webui_root_path` expects: `<root>/static/{public,templates}`."""
    (root / "static" / "public").mkdir(parents=True)
    (root / "static" / "templates").mkdir()
    (root / "static" / "public" / "glances.js").write_text("// custom bundle")
    (root / "static" / "templates" / "index.html").write_text("<html>custom index</html>")
    (root / "static" / "templates" / "browser.html").write_text("<html>custom browser</html>")
    return root


def test_webui_root_path_serves_the_webui_from_that_folder(config_factory, store, tmp_path):
    """`[outputs] webui_root_path` (v4 #2021): a distribution that does not ship the
    WebUI lets the user download it elsewhere. Same layout as v4."""
    root = _webui_tree(tmp_path / "webui")
    app = build_app(config=config_factory(webui_root_path=root), store=store, args=_args(browser=True))

    with TestClient(app) as client:
        assert client.get("/").text == "<html>custom index</html>"
        assert client.get("/browser").text == "<html>custom browser</html>"
        assert client.get("/static/glances.js").text == "// custom bundle"
        assert client.get("/static/../templates/index.html").status_code == 404


def test_webui_root_path_without_a_webui_falls_back_to_the_packaged_one(config_factory, store, tmp_path, caplog):
    """A typo must not take the WebUI down: warn, and serve the packaged assets."""
    with caplog.at_level(logging.WARNING):
        app = build_app(config=config_factory(webui_root_path=tmp_path / "empty"), store=store, args=_args())

    assert any("webui_root_path" in r.message for r in caplog.records)
    with TestClient(app) as client:
        assert client.get("/static/glances.js").status_code == 200
        assert "custom" not in client.get("/").text


def test_the_bundle_is_served(config_factory, store):
    """The bundle is a build artifact. If this fails with 404, run
    `npm run build` in glances/outputs/static/ before looking anywhere else."""
    app = build_app(config=config_factory(), store=store, args=_args())

    with TestClient(app) as client:
        response = client.get("/static/glances.js")

    assert response.status_code == 200
    assert len(response.content) > 0


def test_the_bundle_is_revalidated_by_the_browser(config_factory, store):
    """Port of v4 #3770 -- an upgrade must not leave the browser on a stale bundle."""
    app = build_app(config=config_factory(), store=store, args=_args())

    with TestClient(app) as client:
        first = client.get("/static/glances.js")
        again = client.get("/static/glances.js", headers={"If-None-Match": first.headers["etag"]})

    assert first.headers["cache-control"] == "no-cache"
    assert again.status_code == 304
    assert again.headers["cache-control"] == "no-cache"


def _off_loop_spy(calls: list[bool], real):
    """Wrap verify_password, recording whether it ran on the event loop thread."""

    def spy(plaintext, stored):
        try:
            asyncio.get_running_loop()
            calls.append(True)
        except RuntimeError:
            calls.append(False)
        return real(plaintext, stored)

    return spy


def test_basic_auth_hashes_off_the_event_loop(config_factory, store, monkeypatch):
    """PBKDF2 (600k iterations, ~100 ms) on the event loop stalls the API and
    the scheduler, which share that loop — one wrong-password flood freezes
    stats collection. v4 ran the check in a threadpool."""

    calls: list[bool] = []
    monkeypatch.setattr(security, "verify_password", _off_loop_spy(calls, security.verify_password))
    config = config_factory(password=hash_password("hunter2"))
    app = build_app(config=config, store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app) as client:
        assert client.get("/secret", headers=_basic_header("glances", "hunter2")).status_code == 200
        assert client.get("/secret", headers=_basic_header("glances", "wrong")).status_code == 401
    assert calls == [False, False]


def test_basic_auth_rejects_a_non_ascii_username_with_401(config_factory, store):
    """`hmac.compare_digest` raises TypeError on a non-ASCII str: the request
    used to end in a 500 instead of a plain 401."""
    config = config_factory(password=hash_password("hunter2"))
    app = build_app(config=config, store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/secret", headers=_basic_header("glancés", "hunter2"))
    assert r.status_code == 401


def test_a_malformed_stored_hash_refuses_every_login(config_factory, store, caplog):
    """I-4: a stored value that is not hex (`abcd$café`) ended in a 500 on
    every Basic request. Now a CRITICAL at startup and a plain 401."""
    with caplog.at_level(logging.CRITICAL, logger="glances.webserver"):
        app = build_app(config=config_factory(password="abcd$café"), store=store)
    assert "[outputs] password is not a hash" in caplog.text
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/secret", headers=_basic_header("glances", "hunter2")).status_code == 401
        assert client.post("/api/5/token", headers=_basic_header("glances", "hunter2")).status_code == 401


def test_basic_auth_checks_the_password_even_for_a_wrong_user_name(config_factory, store, monkeypatch):
    """B-1: the middleware short-circuited on the user name, so a wrong one
    answered ~250 ms faster than a wrong password."""
    calls: list[str] = []
    real = security.verify_password
    monkeypatch.setattr(security, "verify_password", lambda p, h: calls.append(p) or real(p, h))
    app = build_app(config=config_factory(password=hash_password("hunter2"), username="alice"), store=store)
    app.add_api_route("/secret", _ok_handler, methods=["GET"])
    with TestClient(app) as client:
        assert client.get("/secret", headers=_basic_header("glances", "hunter2")).status_code == 401
        assert client.get("/secret", headers=_basic_header("alice", "wrong")).status_code == 401
    assert calls == ["hunter2", "wrong"]


# ------------------------------------------------ security headers (B-5)


def _sort_engine(monkeypatch):
    """The process engine's sort state, isolated per test (as test_routes does)."""
    from glances.processes import glances_processes

    monkeypatch.setattr(glances_processes, "_sort_key", "cpu_percent", raising=False)
    monkeypatch.setattr(glances_processes, "auto_sort", True, raising=False)
    return glances_processes


@pytest.mark.parametrize("path", ["/", "/api/5/pluginslist", "/status", "/static/glances.js", "/nowhere"])
def test_every_response_carries_the_security_headers(path, config_factory, store):
    """Audit 2026-10-17, B-5: index.html says clickjacking protection belongs
    to the server's middleware, which sent no header at all."""
    app = build_app(config=config_factory(), store=store, args=_args())
    with TestClient(app) as client:
        r = client.get(path)
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Referrer-Policy"] == "same-origin"


def test_frame_ancestors_lets_a_dashboard_frame_the_webui(config_factory, store):
    """#3958: X-Frame-Options can only say DENY, so a self-hosted dashboard
    embedding the WebUI gets a CSP `frame-ancestors` instead. A browser that
    reads both follows the CSP: the DENY header must not be sent next to it."""
    app = build_app(config=config_factory(frame_ancestors="https://organizr.example.com"), store=store, args=_args())
    with TestClient(app) as client:
        r = client.get("/")
    assert r.headers["Content-Security-Policy"] == "frame-ancestors https://organizr.example.com"
    assert "X-Frame-Options" not in r.headers
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Referrer-Policy"] == "same-origin"


def test_frame_ancestors_takes_a_list_including_a_pasted_url(config_factory, store):
    """Comma separated like `cors_origins`; the URL from an address bar (with
    its trailing slash) means the same origin as the bare one."""
    app = build_app(
        config=config_factory(frame_ancestors="https://organizr.example.com/, *.home.example, 'self'"),
        store=store,
        args=_args(),
    )
    with TestClient(app) as client:
        r = client.get("/")
    assert r.headers["Content-Security-Policy"] == "frame-ancestors https://organizr.example.com *.home.example 'self'"


def test_an_invalid_frame_ancestors_entry_is_ignored(config_factory, store, caplog):
    """The source lands in a response header: a value that could end the
    directive or the header (`;`, a space, a CR/LF...) is dropped, the valid
    ones still apply."""
    with caplog.at_level(logging.WARNING):
        app = build_app(
            config=config_factory(frame_ancestors="https://ok.example, https://bad.example; script-src *"),
            store=store,
            args=_args(),
        )
    with TestClient(app) as client:
        r = client.get("/")
    assert r.headers["Content-Security-Policy"] == "frame-ancestors https://ok.example"
    assert any("frame_ancestors" in rec.message and "bad.example" in rec.message for rec in caplog.records)


def test_an_invalid_frame_ancestors_only_keeps_the_default_deny(config_factory, store, caplog):
    with caplog.at_level(logging.WARNING):
        app = build_app(config=config_factory(frame_ancestors="not a source"), store=store, args=_args())
    with TestClient(app) as client:
        r = client.get("/")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "Content-Security-Policy" not in r.headers
    assert any("frame_ancestors" in rec.message for rec in caplog.records)


def test_a_cross_site_post_is_refused(config_factory, store, monkeypatch):
    """Proven in the audit: `Origin: https://evil.example` on the sort route → 200."""
    engine = _sort_engine(monkeypatch)
    app = build_app(config=config_factory(), store=store)
    with TestClient(app) as client:
        foreign = client.post("/api/5/processes/sort/name", headers={"Origin": "https://evil.example"})
        assert foreign.status_code == 403
        assert foreign.json() == {"detail": "Cross-site request refused"}
        assert foreign.headers["X-Frame-Options"] == "DENY"
        assert client.post("/api/5/processes/sort/name", headers={"Origin": "null"}).status_code == 403
        assert client.post("/api/5/processes/sort/name", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert engine._sort_key == "cpu_percent", "the engine was never reached"
        # The WebUI's own fetch (same origin), or no Origin at all (`glances -c`,
        # curl): as before.
        same = {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"}
        assert client.post("/api/5/processes/sort/name", headers=same).status_code == 200
        assert client.post("/api/5/processes/sort/username").status_code == 200
        # A GET from another site is not a write.
        assert client.get("/api/5/pluginslist", headers={"Origin": "https://evil.example"}).status_code == 200


def test_a_post_behind_a_proxy_which_rewrites_the_host_goes_through(config_factory, store, monkeypatch):
    """nginx's `proxy_pass` sends the backend's address as `Host`: `Origin` never
    matches it, only `Sec-Fetch-Site` tells the WebUI from another site."""
    engine = _sort_engine(monkeypatch)
    app = build_app(config=config_factory(), store=store)
    with TestClient(app) as client:

        def sort(key, site):
            headers = {"Host": "127.0.0.1:61208", "Origin": "https://example.com"}
            if site is not None:
                headers["Sec-Fetch-Site"] = site
            return client.post(f"/api/5/processes/sort/{key}", headers=headers).status_code

        assert sort("name", "same-origin") == 200
        assert engine._sort_key == "name"
        for site in ("cross-site", "same-site", "none", "", None):
            assert sort("username", site) == 403, site
        assert engine._sort_key == "name", "a refused request never reaches the engine"


def test_a_post_from_a_cors_origin_goes_through(config_factory, store, monkeypatch):
    """An origin in `[outputs] cors_origins` is the operator's choice: the CORS
    middleware validates it, the cross-site check stays out of the way."""
    _sort_engine(monkeypatch)
    app = build_app(config=config_factory(cors_origins="https://trusted.example"), store=store)
    with TestClient(app) as client:
        trusted = {"Origin": "https://trusted.example", "Sec-Fetch-Site": "cross-site"}
        ok = client.post("/api/5/processes/sort/name", headers=trusted)
        assert ok.status_code == 200
        assert ok.headers["access-control-allow-origin"] == "https://trusted.example"
        assert client.post("/api/5/processes/sort/name", headers={"Origin": "https://evil.example"}).status_code == 403


# ------------------------------------------------- [outputs] url_prefix (v4)


def _prefixed_app(config_factory, store, **conf):
    config = config_factory(url_prefix="/glances/", **conf)
    return build_app(config=config, store=store, args=_args(browser=True))


@pytest.mark.parametrize("raw", ["/glances/", "/glances", "glances/", " /glances// "])
def test_url_prefix_is_normalised(raw):
    from glances.webserver import normalise_url_prefix

    assert normalise_url_prefix(raw) == "/glances"


@pytest.mark.parametrize("raw", ["", "/", "  "])
def test_an_empty_url_prefix_means_no_prefix(raw):
    from glances.webserver import normalise_url_prefix

    assert normalise_url_prefix(raw) == ""


def test_url_prefix_serves_everything_under_the_prefix_only(config_factory, store):
    """v4 semantics: the proxy keeps the prefix, every route lives under it (probes included)."""
    app = _prefixed_app(config_factory, store)
    with TestClient(app) as client:
        assert client.get("/glances/status").status_code == 200
        assert client.get("/glances/healthz").status_code == 200
        assert client.get("/glances/api/5/pluginslist").status_code == 200
        assert client.get("/glances/").status_code == 200
        assert client.get("/glances/browser").status_code == 200
        assert client.get("/glances/static/glances.js").status_code == 200
        for outside in ("/status", "/api/5/pluginslist", "/", "/static/glances.js", "/glancesX/status"):
            assert client.get(outside).status_code == 404, outside


def test_url_prefix_redirects_the_bare_prefix_to_its_slash(config_factory, store):
    """The WebUI loads `static/…` and `api/5/…` relatively: `/glances` must become `/glances/`."""
    app = _prefixed_app(config_factory, store)
    with TestClient(app, follow_redirects=False) as client:
        response = client.get("/glances?x=1")
    assert response.status_code == 307
    assert response.headers["location"] == "/glances/?x=1"


def test_url_prefix_keeps_the_security_headers_on_its_404(config_factory, store):
    app = _prefixed_app(config_factory, store)
    with TestClient(app) as client:
        assert client.get("/status").headers["x-frame-options"] == "DENY"


def test_url_prefix_keeps_the_probes_and_the_token_route_unauthenticated(config_factory, store):
    app = _prefixed_app(config_factory, store, password=hash_password("hunter2"))
    with TestClient(app) as client:
        assert client.get("/glances/status").status_code == 200
        assert client.get("/glances/healthz").status_code == 200
        assert client.get("/glances/api/5/pluginslist").status_code == 401
        assert client.get("/glances/").status_code == 401
        token = client.post("/glances/api/5/token", headers=_basic_header("glances", "hunter2"))
        assert token.status_code == 200
        bearer = {"Authorization": f"Bearer {token.json()['access_token']}"}
        assert client.get("/glances/api/5/pluginslist", headers=bearer).status_code == 200


def test_url_prefix_keeps_the_probes_out_of_the_rate_limit(config_factory, store):
    app = _prefixed_app(config_factory, store, rate_limit_per_minute=1, rate_limit_burst=1)
    with TestClient(app) as client:
        assert [client.get("/glances/status").status_code for _ in range(3)] == [200, 200, 200]
        assert [client.get("/glances/api/5/pluginslist").status_code for _ in range(2)] == [200, 429]


def test_url_prefix_keeps_the_probes_from_waking_the_scheduler(config_factory, store):
    app = _prefixed_app(config_factory, store)
    calls = []
    app.state.on_activity = lambda: calls.append(1)
    with TestClient(app) as client:
        client.get("/glances/status")
        assert calls == []
        client.get("/glances/api/5/pluginslist")
        assert calls == [1]


def test_url_prefix_points_the_api_doc_at_the_prefixed_schema(config_factory, store):
    app = _prefixed_app(config_factory, store)
    with TestClient(app) as client:
        assert "/glances/openapi.json" in client.get("/glances/docs").text
        assert client.get("/glances/openapi.json").status_code == 200


def test_url_prefix_serves_mcp_under_the_prefix(config_factory, store):
    pytest.importorskip("mcp")
    from glances.webserver import attach_mcp

    config = config_factory(enable_mcp="true", url_prefix="/glances/")
    app = build_app(config=config, store=store, args=argparse.Namespace(bind="0.0.0.0", disable_webui=True))
    assert attach_mcp(app, config=config, store=store, plugins=[]) is True
    with TestClient(app, base_url="http://localhost:61208") as client:
        resp = client.post("/glances/mcp", json=_MCP_INIT, headers=_MCP_HEADERS)
        assert resp.status_code == 200
        assert '"serverInfo"' in resp.text
        assert client.post("/mcp", json=_MCP_INIT, headers=_MCP_HEADERS).status_code == 404


def test_no_url_prefix_changes_nothing(config_factory, store):
    app = build_app(config=config_factory(), store=store, args=_args())
    with TestClient(app) as client:
        assert client.get("/status").status_code == 200
        assert client.get("/glances/status").status_code == 404
