---
name: v5-rest-api
description: "Glances v5 REST API on FastAPI. Use when adding or changing API routes."
metadata:
  author: Nicolas Hennion
  tags: [rest-api, fastapi]
---

# Skill: Glances v5 — REST API (FastAPI)

## Purpose

`glances/webserver.py::build_app()` builds the FastAPI app and its security
middlewares, `glances/routes.py` holds the `/api/5` routes, and
`glances/main.py` glues the app, the scheduler and the plugin registry together
(`-s` / `-w`).

## Prerequisites

- The dev virtualenv `.venv-uv/` (`make venv-dev`), which includes the
  `glances[web]` extra (FastAPI, uvicorn, PyJWT).

## Stack

- **Framework:** FastAPI on a single port `:61208`
- **Replaces:** Bottle (`:61208`) **and** XML-RPC (`:61209`) from v4
- **WebUI hosting:** the same FastAPI instance serves the Vue.js WebUI (`/`,
  `/static`; `/browser` with `--browser`) unless `--disable-webui`
- **MCP:** optional, mounted on the same app at `[outputs] mcp_path` (default
  `/mcp`) with `--enable-mcp` — see `.claude/skills/v5-mcp/SKILL.md`
- **Client mode:** `glances -c <server>` (`glances/client.py`) is a REST client
  of `/api/5/all` (MessagePack via `/api/5/all/msgpack` when available)
- **No v4 API compatibility.** API version is `5`.

## Route inventory

All routes live in `glances/routes.py` under the `/api/5` prefix (its module
docstring holds the authoritative table).

- **`/api/5/token`** — Method: POST — Auth: Basic (route-level) — Source:
  `app.state.jwt_handler`
- **`/api/5/pluginslist`** — Method: GET — Auth: per-config — Source:
  `app.state.plugins` keys
- **`/api/5/all`** — Method: GET — Auth: per-config — Source: per-plugin
  `get_api_payload()`
- **`/api/5/all/msgpack`** — Method: GET — Auth: per-config — Source: same as
  `/all`, MessagePack-encoded (only when `msgpack` is installed)
- **`/api/5/all/limits`, `/api/5/all/info`** — Method: GET — Auth: per-config —
  Source: per-plugin `get_limits()` / `fields_description`
- **`/api/5/alert`** — Method: GET — Auth: per-config — Source:
  `alerts.get_history()`
- **`/api/5/alert/incidents`** — Method: GET — Auth: per-config — Source:
  `{is_initializing, incidents}`
- **`/api/5/serverslist`** — Method: GET — Auth: per-config — Source: browser
  server list, no credential (CVE-2026-32633)
- **`/api/5/config`** — Method: GET — Auth: per-config — Source:
  `as_dict_secure()` with a password, else `as_dict_public()`
- **`/api/5/args`** — Method: GET — Auth: per-config — Source: CLI arguments,
  redacted; only the `PUBLIC_ARGS` keys without a password
- **`/api/5/theme`** — Method: GET — Auth: per-config — Source: `{name, css}`:
  the WebUI theme of `[outputs] theme` (`glances/theme.py`)
- **`/api/5/<plugin>`** — Method: GET — Auth: per-config — Source:
  `plugin.get_api_payload()` (with `_levels`)
- **`/api/5/<plugin>/info`, `/limits`, `/history`** — Method: GET — Auth:
  per-config — Source: `fields_description` / `get_limits()` / `get_history()`
- **`/api/5/<plugin>/top/<n>`, `/<field>`, `/<field>/<pk_value>`,
  `/<field>/value/<value>`** — Method: GET — Auth: per-config — Source: slices
  of `get_api_payload()`
- **`/api/5/processes/sort/<key>`, `/api/5/processes/extended/...`** — Method:
  POST — Auth: per-config — Source: process list controls
- **`/api/5/llm_reporter/request`** — Method: POST — Auth: per-config — Source:
  asks the `llm_reporter` plugin for a report (`request_report()`) — see
  `.claude/skills/v5-llm-reporter/SKILL.md`
- **`/status`, `/healthz`** — Method: GET — Auth: **always open** — Source:
  `{"status": "ok", "version": "5", "glances_version": "<release>", "history": <bool>}`
- **`/docs`, `/redoc`** — Method: GET — Auth: per-config — Source: FastAPI
  Swagger / ReDoc (toggle via `[outputs] api_doc=false`)

**"per-config"** = behind the global Auth middleware when `[outputs] password`
is set; otherwise open.

### `/api/5/token` flow

1. Operator sets `[outputs] password=<pbkdf2>` (and optionally `jwt_secret_key`)
   in `glances.conf`.
1. Client `POST /api/5/token` with HTTP Basic Auth → receives
   `{"access_token": "...", "token_type": "bearer", "expires_in": <seconds>}`.
1. Subsequent calls use `Authorization: Bearer <jwt>`.

`/api/5/token` is **exempt from the global Auth middleware** (listed in
`UNAUTH_PATHS` alongside the probes). Otherwise the middleware would 401 before
the route can read Basic credentials. Auth is enforced **inside the route** via
`Depends(HTTPBasic)`.

When `password` is unset → `/api/5/token` returns **404** (no token to mint).
Matches v4.

### Cycle-0 semantics

A plugin registered but not yet updated (scheduler cycle 0) →
`GET /api/5/<plugin>` returns `200 null`. Distinguishes "unknown plugin" (`404`)
from "data not yet available" (transient — clients poll). Decision: never serve
a stale-or-empty fallback dict for cycle 0.

### `_levels` payload included

REST clients (UI / WebUI consumers) get the full store payload, including the
`_levels` dict computed during `_transform()`. Exporters use `get_export()`
instead (which strips `_*` keys).

## Authentication & middlewares

Architecture §4.3 / `.claude/skills/v5-security/SKILL.md` are authoritative.
Summary:

```text
_SecurityHeadersMiddleware ← headers; 403 on cross-site writes (audit B-5)
    ↓
_UrlPrefixMiddleware       ← only with [outputs] url_prefix
    ↓
TrustedHostMiddleware      ← DNS rebinding (CVE-2026-32632)
    ↓
RateLimitMiddleware        ← per-address limits (glances/ratelimit.py)
    ↓
CORSMiddleware             ← only when cors_origins is set (CVE-2026-32610 / 34839)
    ↓
AuthMiddleware             ← Basic / Bearer, only when password is set (CVE-2026-32596)
    ↓
_ActivityMiddleware        ← wakes the scheduler from idle mode (scheduler.touch)
    ↓
GZipMiddleware             ← response compression
    ↓
route handler / probe
```

Config keys in `[outputs]`: `password`, `username`, `jwt_secret_key`,
`jwt_expire_minutes`, `cors_origins`, `cors_allow_credentials`,
`webui_allowed_hosts`, `bind_address`, `port`, `api_doc`,
`rate_limit_per_minute`, `rate_limit_burst`, `auth_fail_per_minute`,
`forwarded_allow_ips`, `url_prefix`, `webui_root_path`, `ssl_certfile`,
`ssl_keyfile`, `ssl_keyfile_password`, `theme`, `enable_mcp`, `mcp_path`,
`mcp_allowed_hosts`.

## Sensitive endpoints

- `/api/5/config` returns `config.as_dict_secure()` (secret-bearing keys
  redacted to `***`) when `[outputs] password` is set, and only
  `config.as_dict_public()` (the `PUBLIC_OPTIONS` keys) otherwise — a key-name
  redaction alone leaked secrets held in free-form values (security audit
  2026-10-04, M1). See `.claude/skills/v5-config/SKILL.md`.
- `/api/5/args` — always redacted through `GlancesConfig._secure_value()`
  (`_redact_args()` in `glances/routes.py`), and limited to `PUBLIC_ARGS` (the
  keys the WebUI reads) when no password is set.
- `/api/5/serverslist` — CVE-2026-32633: `ServerEntry.as_dict()` never returns
  the `password` / `uri` fields.

## Plugin registry — `app.state.plugins`

```python
from glances.webserver import build_app, register_plugin

app = build_app(config=config, store=store, alerts=alerts)
register_plugin(app, mem_plugin)
register_plugin(app, cpu_plugin)
```

`build_app()` initialises `app.state.plugins = {}`. `glances/main.py` calls
`register_plugin` for each instantiated plugin (alongside
`scheduler.register(plugin)`). The registry is consulted by `/pluginslist` and
`/<plugin>/info`; routes that read store payloads bypass it.

`register_plugin` raises `ValueError` on duplicate registrations.

## Data flow

```text
HTTP request
    │
    ▼
TrustedHost → CORS → Auth (middleware stack)
    │
    ▼
FastAPI route handler                          (glances/routes.py)
    │
    ▼
plugin.get_api_payload()                       ← lockless store read (§1.3)
or alerts.get_history()
or config.as_dict_secure() / as_dict_public()
or jwt_handler.create_access_token(user)
    │
    ▼
JSON response
```

The REST API never blocks the asyncio scheduler — reads are lockless, writes
happen exclusively in plugin update cycles.

## Datamodel changes vs v4

> "Datamodel changes between v4 and v5 are allowed. v5 is a clean break; API
> consumers must migrate." (architecture §9)

The v5 API can rename fields, change types, drop v4-only fields, add new fields,
restructure collection outputs. Each datamodel change ships with a `NEWS.rst`
entry.

## Testing the REST API

Test stack: `pytest` + `pytest-asyncio` (auto mode) + `unittest.mock`.
Reference: `tests/test_routes.py` + `tests/test_webserver.py`.

Pattern:

```python
from fastapi.testclient import TestClient
from glances.webserver import build_app, register_plugin


def test_my_route(config, store):
    plugin = FakePlugin(store, config)
    asyncio.run(plugin.update())  # populate the store
    app = build_app(config=config, store=store)
    register_plugin(app, plugin)
    with TestClient(app) as client:
        r = client.get("/api/5/fake")
    assert r.status_code == 200
    assert "_levels" in r.json()
```

Auth flow for tests: either skip auth (default — no `password` set), or set
`password=hash_password("hunter2")` and call
`client.post("/api/5/token", auth=("glances", "hunter2"))` then reuse the JWT.

## Limitations

- Runtime plugin enable / disable through the API (issue #3548)

## Troubleshooting

- **`200 null`**: the plugin has not completed its first cycle; poll again.
- **404 on `/api/5/token`**: no `[outputs] password` is set.
- **429**: rate limit or too many failed logins from that address (`[outputs]`
  `rate_limit_per_minute`, `auth_fail_per_minute`).
- **Every login is refused**: `password` is not a hash made by
  `glances --set-password` (CRITICAL line in the log).

## Module path

```text
glances/webserver.py        # build_app + middlewares + register_plugin
glances/routes.py           # /api/5/* router (docstring = route table)
glances/security.py         # PBKDF2 + JWTHandler
glances/alerts.py           # state machine + history (consumed by /api/5/alert)
glances/stats_store.py      # the lockless store
tests/test_webserver.py     # middleware + auth integration tests
tests/test_routes.py        # route handler tests
tests/test_security.py      # PBKDF2 + JWT unit tests
```
