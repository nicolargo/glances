# Glances Architecture

## Modes (entry point `glances/__init__.py::main` -> `glances/main.py::main`)

`glances/main.py` parses the CLI and assembles the stack: config -> plugins
-> `StatsStore` -> `GlancesAlerts` -> `AsyncScheduler` -> FastAPI app.

- **Standalone** -- curses TUI (`Tui` in `glances/outputs/glances_curses.py`),
  no TCP socket bound
- **Server** -- `-s` (`-w` is an alias): FastAPI REST API + Vue.js WebUI +
  optional MCP (`glances/webserver.py`) on port 61208, bound to `127.0.0.1`
  by default; headless, `--disable-webui` for REST only
- **Client** -- `-c <server>`: the TUI fed by a remote v5 server over
  `/api/5/all` (`glances/client.py`); there is no XML-RPC any more
- **Browser** -- `--browser`: server list in the TUI
  (`glances/outputs/browser_curses.py`), or in the WebUI with `-w --browser`

## Scheduler and store

- **`AsyncScheduler`** (`glances/scheduler.py`) -- one asyncio task per
  plugin, each calling `plugin.update()` at its own `refresh_time`; also runs
  the alerts ingest and the export loop; idle mode slows the loops down in
  server mode when no client is polling
- **`HistoryStore`** (`glances/history.py`) -- bounded in-memory time series
  of the fields declared `history: True` (`[global] history_size`)
- **`StatsStore`** (`glances/stats_store.py`) -- latest payload per plugin;
  writes serialised, reads lockless (TUI thread, REST API, exporters)
- **`GlancesAlerts`** (`glances/alerts.py`) -- level transitions, history,
  fire-and-forget actions (`glances/actions/`)

## Plugin System (`glances/plugins/`)

- **Base class:** `GlancesPluginBase[T]` in `glances/plugins/plugin/base.py`
  (thresholds in `glances/plugins/plugin/thresholds.py`)
- **Convention:** each plugin lives in `glances/plugins/<name>/model.py`,
  class named `PluginModel`; optional per-plugin TUI layout in
  `glances/plugins/<name>/render_curses.py`
- **Interface:** `async _grab_stats()` is the only mandatory hook; the base
  class `update()` pipeline transforms, computes `_levels` and writes to the
  store. `fields_description` declares field metadata (unit, thresholds,
  rates, primary key, exportable)
- **Auto-discovery:** `discover_plugins()` in `glances/main.py` imports every
  `glances.plugins.<name>.model` -- no central registration needed
- **35 plugins:** cpu, mem, memswap, network, diskio, fs, containers, gpu,
  npu, sensors, processlist, vms, llm_reporter, etc.

## LLM health report (`glances/plugins/llm_reporter/`)

Opt-in plugin (`[llm_reporter] disable=False`) that asks an LLM for a
health report on demand (`H` key, WebUI "AI report" button,
`POST /api/5/llm_reporter/request`). Providers: litellm, anthropic,
openai, ollama, each an optional extra (`glances[llm-<provider>]`).

## Export System (`glances/exports/`)

- **Base class:** `GlancesExportBase` in `glances/exports/export_base.py`
- **Convention:** each exporter in `glances/exports/glances_<name>/export.py`,
  class named `Export`
- **Auto-discovery:** `discover_exporters()` in `glances/main.py`, enabled by
  `--export <name>` -- no central registration needed
- **Non-exportable plugins** (`EXPORTABLE = False`): llm_reporter,
  psutilversion, quicklook, version
- **24 exporters:** CSV, JSON, InfluxDB (v1/v2/v3), Prometheus, Elasticsearch,
  Kafka, MQTT, etc.

## REST API (`glances/webserver.py` + `glances/routes.py`)

FastAPI app with Basic + JWT auth (`glances/security.py`), CORS, rate limiting
(`glances/ratelimit.py`), optional TLS, DNS rebinding protection. Endpoints
under `/api/5/<plugin>` for stats, `/api/5/<plugin>/history` for time-series.

Every configuration key is read with `config.get(section, key, default)` --
always with a default. Advanced options use config-file keys only (no CLI
flag) -- follow the `cors_origins` pattern.

## MCP Server (`glances/outputs/glances_mcp.py`)

MCP Python SDK (1.x `FastMCP` and 2.x `MCPServer` both supported), mounted
as ASGI in the FastAPI app (`attach_mcp()` in `glances/webserver.py`) with
`-s --enable-mcp`, at `[outputs] mcp_path` (default `/mcp`). Provides
resources (plugin stats, limits, info, history, alert incidents), tools and
prompts (system health, alert analysis, top processes, storage health).

## WebUI (`glances/outputs/static/`)

Vue.js 3 sources in `js/` (entries `js/app.js`, `js/browser_app.js`), styles
in `css/glances.css`, templates `templates/index.html` / `browser.html`;
`make webui` builds `public/glances.js` and `public/browser.js`.

## Process Manager (`glances/processes.py`)

Complex module (~37 KB) managing the process list with threading, sorting, and
filtering. Used by the `processlist` plugin.

## Configuration (`glances/config.py`)

`GlancesConfig`: INI format, **one** file -- `-C <path>`, else the first
existing of `~/.config/glances/glances.conf` (XDG) and
`/etc/glances/glances.conf` -- then `GLANCES_<SECTION>__<KEY>` env vars on
top. Per-plugin sections with thresholds and options. Sensitive keys
(passwords, tokens, API keys) are filtered from public API responses.
