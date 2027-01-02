---
name: v5-webui
description: "Glances v5 web UI in Vue.js 3. Use when changing the web interface code."
metadata:
  author: Nicolas Hennion
  tags: [webui, vuejs]
---

# Skill: Glances v5 — Web UI (Vue.js 3)

## Purpose

The v5 WebUI is a Vue.js 3 rewrite against the `/api/5/` payloads. This skill
captures the stack, the design principles and the contract with the REST API.
Build commands and the pre-PR rules live in `.claude/skills/webui/SKILL.md`.

## Prerequisites

- Node.js LTS (24.x in CI) and npm.
- The dev virtualenv `.venv-uv/` (`make venv-dev`), which installs Playwright's
  Chromium for the browser tests.

## Stack

- **Framework** — **Vue.js 3** single-file components, compiled by `vue-loader`
- **CSS** — Plain CSS with design tokens (custom properties) in
  `css/glances.css` — no Bootstrap, no SCSS
- **Build** — webpack (`glances/outputs/static/webpack.config.js`), `make webui`
- **HTTP client** — Native `fetch`, only through `js/api.js`
- **Hosted by** — The same FastAPI instance as the REST API (architecture §4)

Architecture §10 planned "Vue.js 3, Bootstrap 5, SCSS — largely unchanged from
v4"; the WebUI was rewritten instead, and v5 ships no Bootstrap.

Adding a plugin component is one new `js/Plugin<Name>.vue` file plus one entry
in the registry `js/plugins/index.js` (its `slot` and order mirror the TUI's,
`glances/outputs/curses_renderer.py`).

## Design principles (project CLAUDE.md)

- **Strict typographic consistency** across all plugins — same font size,
  weight, opacity, letter-spacing throughout.
- **Pixel-perfect sparkline alignment** — CSS grid with fixed row heights; no
  inline `<svg>` widths that drift.
- **Footer = vertical alert list** of up to 10 entries — never a single
  horizontal banner.
- **No gauges.** Sparklines with an inline current value replace any gauge
  widget that v4 inherited.

## Routing the WebUI from FastAPI

`_wire_webui()` in `glances/webserver.py` serves
`glances/outputs/static/templates/index.html` at `/` (and `browser.html` at
`/browser` with `--browser`), and mounts `glances/outputs/static/` at `/static`
(`StaticFiles`). `--disable-webui` leaves only the REST API.

- `[outputs] url_prefix` (e.g. `/glances/`) moves every route under a sub-path
  for a reverse proxy that forwards the full path (`_UrlPrefixMiddleware`). That
  is why `js/api.js` uses relative URLs (`api/5/...`, never `/api/5/...`) — keep
  it that way.
- `[outputs] webui_root_path` serves the WebUI from another folder (laid out as
  `<folder>/static/public` and `<folder>/static/templates`).
- `[outputs] theme` — `dark` (default), `light` / `white`, or the path of a user
  `.css` file of `--gl-*` custom properties (`glances/theme.py`,
  `conf/sample_theme.css`); served by `/api/5/theme`, applied by `js/theme.js`.

## Security implications

- **DNS rebinding** — `webui_allowed_hosts` (CVE-2026-32632) applies to WebUI
  requests as well as API requests. See `.claude/skills/v5-security/SKILL.md`.
- **CORS** — same defaults as the REST API: empty `cors_origins`,
  `allow_credentials = false`. WebUI calls go to its own origin, so CORS rarely
  matters, but third-party dashboards consuming `/api/5/*` are affected.
- **Authentication** — `/` is not in `UNAUTH_PATHS`: when `[outputs] password`
  is set, the WebUI is behind the same Basic / Bearer auth as the API.

## Data shape (consumer side)

The WebUI consumes the same payloads as any REST API client:

- **Scalar (cpu, mem, load)** — Endpoint: `GET /api/5/<plugin>` — Payload:
  `{percent: ..., total: ..., _levels: {...}, time_since_update: ...}`
- **Collection (network, fs)** — Endpoint: `GET /api/5/<plugin>` — Payload:
  `{data: [{...}, {...}], _levels: {...}, time_since_update: ...}`

`_levels` is the source of truth for alert highlighting (architecture §3.3 /
§3.4). The WebUI **does not recompute thresholds** — it reads the level decided
by `GlancesAlerts` and styles the cell accordingly.

Fields with `history: True` are clickable when `/status` reports
`"history": true`; `HistoryModal.vue` reads `/api/5/<plugin>/history`. The "AI
report" button and the `H` hotkey call `POST /api/5/llm_reporter/request` (see
`.claude/skills/v5-llm-reporter/SKILL.md`).

`time_since_update` is exposed as an internal field (`exportable: False`) and is
therefore filtered out of `get_export()` but **available via
`get_api_payload()`** (which the REST API serves).

## Testing the WebUI

- `make test-js` — JavaScript unit tests of the `js/*.js` modules
  (`tests/js/*.mjs`, `node --test`).
- `make test-webui` — `tests/test_webui_*.py`: rendering, drift tests that keep
  the WebUI aligned with the TUI, and real-browser tests
  (`tests/test_webui_browser*.py`, Playwright + Chromium).
- CI (`.github/workflows/test.yml`, Linux job) runs both.

UI-level changes must be **visually verified** in a real browser before being
merged — type checking and unit tests verify code correctness, not feature
correctness. When testing manually, exercise both:

- the **golden path** (default config, mainstream plugins)
- the **edge cases** (alert states, very long collection lists, narrow viewport,
  dark mode)

## Limitations

- No threshold is computed client-side: a level missing from `_levels` is a
  backend matter.
- The bundle is committed, so a source change without `make webui` has no effect
  for users.

## Troubleshooting

- **A source change is not visible**: rebuild with `make webui`.
- **Requests fail behind a reverse proxy**: check `[outputs] url_prefix`, and
  that the URL in `js/api.js` is relative.
- **A value shows `NaN` or is empty at startup**: the payload is `null`, or the
  rate `None`, before the second cycle.

## Module path

```text
glances/outputs/static/js/app.js               # main page entry (AppShell.vue)
glances/outputs/static/js/browser_app.js       # browser page entry (BrowserPage.vue)
glances/outputs/static/js/Plugin<Name>.vue     # one component per plugin
glances/outputs/static/js/plugins/index.js     # plugin registry
glances/outputs/static/js/api.js               # the only REST API caller
glances/outputs/static/css/glances.css         # design tokens + styles
glances/outputs/static/templates/index.html    # served at /
glances/outputs/static/templates/browser.html  # served at /browser
glances/outputs/static/public/glances.js       # make webui, committed
glances/outputs/static/public/browser.js       # make webui, committed
glances/webserver.py                           # _wire_webui()
.github/workflows/webui.yml                    # fails if the bundle is stale
```

## Relationship with the `webui.md` skill

`.claude/skills/webui/SKILL.md` documents the WebUI contribution flow (build
commands, npm scripts, pre-PR checks, committing the bundle). This skill
documents the design and the API contract; use both.
