---
name: v5-mcp
description: "Glances v5 MCP (Model Context Protocol) endpoint. Use when changing MCP resources, tools, prompts or their exposure."
metadata:
  author: Nicolas Hennion
  tags: [mcp, api]
---

# Skill: Glances v5 — MCP endpoint

## Purpose

Glances v5 can serve its stats to AI agents over the Model Context Protocol
(architecture §11). The server class lives in `glances/outputs/glances_mcp.py`
(`GlancesMcpServer`) and reaches v5 data through a thin facade,
`glances/outputs/mcp_adapter.py`, which exposes the `StatsStore`, the plugin
registry and the alerts engine with the `GlancesStats`-style surface the server
expects.

## Prerequisites

- The dev virtualenv `.venv-uv/` (`make venv-dev`), which includes the
  `glances[mcp]` extra.

## Enabling and mounting

- Off by default. Mounted only with `-s --enable-mcp` (or
  `[outputs] enable_mcp=true` with `-s`), by `attach_mcp()` in
  `glances/webserver.py`, on the same FastAPI app and port as the REST API.
- Path: `[outputs] mcp_path` / `--mcp-path`, default `/mcp` (Streamable HTTP)
  and `/mcp/sse` (SSE). A path that would shadow a served route (`/`, `/api`,
  `/docs`, `/static`, …) falls back to `/mcp`.
- Optional dependency: `pip install 'glances[mcp]'`. The module supports the MCP
  Python SDK **1.x** (`FastMCP`) and **2.x** (`MCPServer`) — keep both import
  paths working (`MCP_V2` flag).
- `make run-mcp` starts a local server with MCP. At startup `log_mcp_url()` logs
  the URL clients use.

## Security

- **Auth** — the MCP mount sits behind the same middleware stack as the REST
  API: with `[outputs] password` set, MCP requests need Basic or Bearer auth. No
  auth logic lives in `GlancesMcpServer`.
- **DNS rebinding** — `[outputs] mcp_allowed_hosts` (default
  `localhost,127.0.0.1`) feeds the SDK's `TransportSecuritySettings`, on both
  transports. `*` disables the protection and logs a WARNING (only behind a
  trusted reverse proxy).
- **Read-only** — resources and tools only read; nothing an MCP client sends may
  change Glances' state or run a command.
- Never return a credential: payloads go through the same plugin APIs
  (`get_api_payload()`, `get_limits()`) as REST, so the REST redaction rules
  apply (`.claude/skills/v5-security/SKILL.md`).

## Surface

- **Resources** — `glances://plugins`, `glances://stats`,
  `glances://stats/{plugin}`, `glances://stats/{plugin}/history`,
  `glances://limits`, `glances://limits/{plugin}`, `glances://info`,
  `glances://info/{plugin}`, `glances://alerts/incidents`
- **Tools** — `get_plugin_history`, `get_plugin_field`, `get_plugin_top`,
  `get_plugin_items_by_value`
- **Prompts** — `system_health_summary`, `alert_analysis` (`level`: `all` /
  `warning` / `critical`), `top_processes_report`, `storage_health`

Tools share their query logic with the REST routes through
`glances/plugins/plugin/query.py` (`PluginQueryError` → `ToolError`), so a REST
slice and its MCP tool answer the same thing. Anticipated failures (unknown
plugin, field or item) are raised so the client sees the message
(`_prompt_error()` handles the 1.x / 2.x difference for prompts).

Adding a resource, tool or prompt: register it in `GlancesMcpServer`, reuse
`query.py` rather than re-slicing payloads, update the class docstring inventory
and `docs/api/mcp.rst`, and add tests.

## Testing

- `tests/test_mcp_adapter.py` — adapter, resources, tools and prompts.
- `tests/test_webserver.py` — `attach_mcp` gate and mount.
- `tests/HOW_TO_TEST_MCP.md` — manual checks with a real client.

## Limitations

- Server mode only (`-s`); read-only by design.
- No authentication of its own: without `[outputs] password` it is as open as
  the REST API.

## Troubleshooting

- **`the 'mcp' package is not installed`** in the log and no `/mcp` route:
  `pip install 'glances[mcp]'`.
- **A remote client is rejected while localhost works**: add the host to
  `mcp_allowed_hosts`.
- **401**: `[outputs] password` is set; send Basic or Bearer credentials.

## Module path

```text
glances/outputs/glances_mcp.py    # GlancesMcpServer + host protection
glances/outputs/mcp_adapter.py    # v5 facade over StatsStore / plugins / alerts
glances/plugins/plugin/query.py   # slicing shared with the REST routes
glances/webserver.py              # attach_mcp(), resolve_mcp_path()
glances/main.py                   # --enable-mcp, --mcp-path, log_mcp_url()
```
