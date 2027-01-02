---
name: v5-security
description: "Glances v5 security model and CVE checklist. Use when reviewing security-sensitive changes."
metadata:
  author: Nicolas Hennion
  tags: [security, cve]
---

# Skill: Glances v5 — Security model and CVE checklist

## Purpose

Glances is a wide-audience OSS project used in production. Security work follows
a strict OSS philosophy — protections are added without breaking the experience
of users with zero configuration, who are the majority.

## Prerequisites

- The `gh` CLI, authenticated, to list the published and draft advisories.
- The dev virtualenv `.venv-uv/` (`make venv-dev`) to run the tests.

## The four OSS rules (apply to every security PR)

1. **Do not change default behaviour** unless the vulnerability is critical and
   exploitable without user action.
1. **Add a startup WARNING** when running in the exposed/insecure mode — visible
   but never fatal.
1. **Offer optional config keys** for advanced deployments — commented out by
   default so the default behaviour is unchanged.
1. **Document the risk and the hardening recommendation** in the official docs.

Pattern for a new optional protection:

```ini
# Commented = behaviour unchanged (backward compatibility guaranteed).
# Uncomment and configure to enable the protection.
# my_protection = value, value2
```

## Glances-specific baseline

- **Glances runs unauthenticated by default** — intentional and documented. Most
  users deploy on private networks for personal use.
- The four rules above apply to every CVE fix and every new hardening feature,
  without exception.

## Authentication

- **Basic Auth (PBKDF2-SHA256)** — Status: ✅ — Module: `glances/webserver.py` +
  `glances/security.py`
- **JWT Bearer (HS256, PyJWT)** — Status: ✅ (`/api/5/token` route) — Module:
  `glances.security.JWTHandler`
- **Unauthenticated mode** — Status: Default — startup `WARNING` logged
  (CVE-2026-32596) — Module: `glances/webserver.py`

### Config keys (`[outputs]`)

- **`password`** — Default: unset — Effect: PBKDF2 hash from
  `glances --set-password`. Setting it enables Basic + Bearer; unsetting → API
  open + WARNING (CVE-2026-32596).
- **`username`** — Default: `glances` — Effect: Basic-Auth username.
- **`jwt_secret_key`** — Default: random per process — Effect: HS256 signing
  key. Random default → tokens invalidate on every restart. Set in production.
- **`jwt_expire_minutes`** — Default: 60 — Effect: JWT lifetime.

### Middleware order

`build_app()` registers, from inner to outer (Starlette runs them outer-first):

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

### Liveness / readiness probes

`GET /status` (v4-compat) and `GET /healthz` (k8s / Prometheus / Docker
convention; the Docker images' `HEALTHCHECK`) — same payload, both **hard-coded
as exempt from auth** via `UNAUTH_PATHS` in `glances/webserver.py` (with
`/api/5/token`). Deliberately not configurable: a probe surface must be
predictable.

### Hash format & v4 migration

`hash_password()` writes `pbkdf2_sha256$<iterations>$<salt>$<hex>`
(PBKDF2-SHA256, 600 000 iterations, `dklen=32`, security audit 2026-10-17, B-3).
The older v5 format `<salt>$<hex>` (100 000 iterations, `dklen=128`) is still
read. **Not byte-compatible** with v4 (which applies an extra
`pbkdf2(plain, salt='')` pre-hash). Users migrating from v4 regenerate it with
`glances --set-password` (`make set-password`).

### JWT bearer flow

1. Operator sets `[outputs] password=<pbkdf2>` (and optionally `jwt_secret_key`)
   in `glances.conf`.
1. Client `POST /api/5/token` with HTTP Basic auth → receives
   `{"access_token": "...", "token_type": "bearer", "expires_in": <seconds>}`.
1. Subsequent calls use `Authorization: Bearer <jwt>` until expiry.

JWT Bearer is **only enabled when Basic Auth is configured** — otherwise there
is no way to mint a token. Matches v4 behaviour.

## CVE checklist (architecture §8)

Every published CVE listed below is **non-negotiable** in v5.0 — the v5 release
ships from a hardened baseline that covers every advisory ever issued against
Glances v4. Reference table in
`docs/architecture/glances-v5-architecture-decisions.md` §8 is the source of
truth; the checklist mirrors it.

The entries, one per advisory with its mitigation and v5 status, are in
`references/cve-checklist.md`. Read it when a change touches one of these areas,
and update it with architecture §8 when an advisory is published:

- redaction of `/api/5/config`, `/args`, `/serverslist`, the limits and exports
- SQL / CQL built by an exporter
- commands run from the configuration (alert actions, AMPs, `vms`)
- CORS, Host validation, authentication
- outgoing requests (`ip` plugin, Central Browser autodiscovery)

### Watching — unpublished advisories

None at the last sync (the GitHub list of draft / triage advisories was empty on
2026-12-21). Check it with
`gh api 'repos/nicolargo/glances/security-advisories?state=draft'` (and
`state=triage`) before a release.

Standing hardening rules with no advisory attached:

- Strings drawn from monitored data (process, container, interface names)
  rendered in the TUI, `--stdout*` or `--fetch` have their control characters
  replaced (`glances/globals.py`, `glances/outputs/glances_curses.py`) and their
  length capped — curses escape injection / memory exhaustion.
- Plugin auto-discovery (`discover_plugin_classes()` in `glances/main.py`)
  imports only `glances.plugins.<name>.model` from the installed package, never
  a user-writable or config-specified path; a future runtime enable/disable over
  REST (issue #3548) must only toggle already-discovered plugins.

## Secret redaction — `as_dict_secure()`

Used by the REST API — CVE-2026-32609. Implemented in `glances/config.py`.
`/api/5/config` serves `as_dict_secure()` when `[outputs] password` is set and
only `as_dict_public()` otherwise (security audit 2026-10-04, M1). See
`.claude/skills/v5-config/SKILL.md` for the full list of redacted key fragments
and the conditional access pattern.

Redaction is **value-level as well as key-level** (CVE-2026-68520):
`as_dict_secure()` scrubs credentials embedded in URL values
(`scheme://user:pass@host`) even when the key name looks innocuous, via
`_URL_CREDENTIALS_RE`. Key names `username` / `user` / `login` are also redacted
(`user` / `login` matched exactly so the `user_careful` / `user_warning`
CPU-load thresholds stay visible).

The same redaction discipline applies **anywhere** the API may be consumed
unauthenticated — not just `/api/5/config`. When adding a new endpoint, ask:
"could this leak a credential to an anonymous caller?". **`/api/5/args`** routes
its payload through the same `GlancesConfig._secure_value()` (`_redact_args()`
in `glances/routes.py`).

## CORS — `glances/webserver.py::_wire_cors`

Default values for v5:

```ini
[outputs]
cors_origins =                  # empty: no CORS middleware, same-origin only
cors_allow_credentials = false  # wildcard + credentials -> false + WARNING
```

When `cors_origins` is unset the CORS middleware is **not added** at all —
browsers' default same-origin policy blocks cross-origin requests, which is the
safe stance. Setting any origin wires Starlette's `CORSMiddleware` with
`allow_methods=["GET", "POST"]` and
`allow_headers=["Authorization", "Content-Type"]`.

`cors_origins=*` with `cors_allow_credentials=true` is **invalid per the CORS
spec** (CVE-2026-32610). The middleware logs a WARNING and forces
`allow_credentials=False`. It never refuses to start.

## DNS rebinding — `glances/webserver.py::_wire_trusted_hosts`

```ini
[outputs]
# Comma-separated list. Empty = no Host filtering + WARNING when bind is non-loopback.
# webui_allowed_hosts = glances.example.com, 192.0.2.10
```

Implemented via Starlette's `TrustedHostMiddleware`. With no allowlist, a server
bound to loopback (the v5 default `127.0.0.1`) only answers `localhost`,
`127.0.0.1` and `[::1]` (security audit M2); a server bound to the network
applies no filtering and logs a startup WARNING — the only signal that
DNS-rebinding mitigation is off.

The MCP endpoint already enforces equivalent protection via
`mcp_allowed_hosts` + `TransportSecuritySettings` in
`glances/outputs/glances_mcp.py`.

## Rate limiting (architecture §4.5)

`glances/ratelimit.py`, a pure ASGI middleware between TrustedHost and CORS:

```ini
[outputs]
rate_limit_per_minute = 0       # general limit per client address, 0 = off (default)
rate_limit_burst = 0            # 0 = one minute's worth
auth_fail_per_minute = 10       # failed authentications per address, 0 = off
```

- A request with an `Authorization` header that ends in a 401 spends a try; with
  none left the address gets 429 before PBKDF2 runs. The try that empties the
  bucket logs one WARNING naming the address (fail2ban).
- Exempt: `/status` and `/healthz` only. `/api/5/token` is limited.
- Never read `X-Forwarded-For` in Glances code. Proxy headers are ignored by
  default (`proxy_headers=False`): uvicorn only honours them from the proxies
  listed in `[outputs] forwarded_allow_ips` (security audit 2026-10-17, A1).
  IPv6 clients count per /64.

## Sensitive endpoints — checklist before merging an API change

For every new or modified endpoint, ask:

- [ ] Does it expose any value that could be a credential? → use
      `as_dict_secure()` for unauthenticated access.
- [ ] Does it accept user-supplied input that flows into a SQL or CQL query? →
      parameterize, never interpolate (CVE-2026-32611 / CVE-2026-30930 /
      CVE-2026-35588 pattern).
- [ ] Does it rely on the Host header? → `webui_allowed_hosts` must guard it.
- [ ] Does it leak the configuration of upstream servers (URIs with
      credentials)? → strip them (CVE-2026-32633 pattern).

## Sensitive plugin configuration — checklist when migrating a plugin

For every plugin that reads a URL, hostname, or remote endpoint from
configuration, ask:

- [ ] Does the plugin accept a URL / endpoint from `glances.conf` that becomes
      the destination of an HTTP request? → validate scheme (`http`/`https`
      only), reject loopback / link-local / RFC1918 / cloud-metadata IPs unless
      an explicit `*_allow_internal=true` opt-in is set (CVE-2026-35587
      pattern).
- [ ] Does the plugin send credentials (username / password / token) alongside
      that request? → never forward credentials to a hostname not on an
      allowlist; this is the rule that makes the SSRF actually exfiltrate data.
- [ ] Does the plugin shell out, eval, or otherwise interpret a config value? →
      forbidden by design in v5. The v4 backtick command substitution
      (CVE-2026-33641) was deliberately not ported.

## Responding to a security report

Structure for the public response (architecture / global CLAUDE.md):

1. Acknowledgement of the report and confirmation of the bug
1. Impact analysis per user profile (default vs. configured)
1. Maintainer's position on the default behaviour (justified)
1. What will be done / what will not be done (and why)
1. Diff or pseudo-code of the proposed fix
1. Timeline
1. Thanks to the reporter

Internal security reports and remediation plans are **confidential documents** —
produced as downloadable `.md` files, never inline in a conversation.

## Reproduction of v4 fixes

> "All v4.x security fixes are reproduced in v5.0. v5 starts from the hardened
> baseline." (architecture §8)

Since the cutover, v4 and v5 live on separate branches and nothing propagates
automatically. A security fix for v4 targets `support/glancesv4`; when the same
flaw exists in v5, a separate PR targets `develop` (and conversely). See
`.claude/skills/v5-ci-cd/SKILL.md`.

## v5 cybersecurity audits

Two audits ran before the release:

- `docs/architecture/glances-v5-security-audit.md` (2026-10-04) — answers the
  architecture §4.8 open items and re-checks every CVE of §8.
- `docs/architecture/glances-v5-security-audit-2026-10-17.md` — post-cutover
  audit. Waves 1 and 2 of its action plan (M5, M6, M9, M11, B-1 … B-20, …) were
  fixed before `5.0.0`; see its "Suivi des corrections" sections.

No code may import a deleted v4 module: `tests/test_imports.py` checks every
`glances` import statically.

## Limitations

The checklist is a mirror and can lag behind: check architecture §8 and the
GitHub advisories before concluding that a flaw is covered.

Open after 5.0.0:

- **Wave 3 of the 2026-10-17 audit** (items 29–33): Swagger/ReDoc served locally
  or `api_doc` off outside loopback (B-11), optional TLS keys for Kafka /
  ClickHouse / TimescaleDB / Cassandra / CouchDB (I-11), `uvicorn>=0.34` (W-10),
  the W-4/W-5/W-6 hardening items, case-insensitive `webui_allowed_hosts` (W-8,
  I-5). Already done: PyJWT replaced python-jose, the `wifi` plugin reads
  nl80211 directly (S-14). Check the code before starting one of them.
- **v4 counterparts of the audit findings** — ported to `support/glancesv4` case
  by case (maintainer decision, item 28).

## Troubleshooting

- **Tokens are refused after a restart**: `jwt_secret_key` is not set.
- **Every login is refused**: `password` is not a hash made by
  `glances --set-password`; a v4 hash must be regenerated.
- **Requests are rejected by Host name**: add it to `webui_allowed_hosts`.

## Module path

```text
glances/config.py                  # as_dict_secure() / as_dict_public()
glances/security.py                # PBKDF2 + JWTHandler + KnownCredentials
glances/webserver.py               # build_app + middlewares
glances/ratelimit.py               # rate limiting middleware
glances/routes.py                  # /api/5/config, /api/5/args redaction
glances/actions/shell/             # shell escaping
glances/outputs/glances_mcp.py     # MCP host protection
tests/test_security.py             # PBKDF2 + JWT unit tests
tests/test_webserver.py            # middleware + auth integration tests
tests/test_imports.py              # no import of a deleted module
docs/architecture/glances-v5-architecture-decisions.md  # §4 + §8 CVE table
docs/architecture/glances-v5-security-audit.md          # v5 audit (2026-10-04)
docs/architecture/glances-v5-security-audit-2026-10-17.md  # post-cutover audit
```
