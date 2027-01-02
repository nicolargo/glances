---
name: v5-llm-reporter
description: "Glances v5 LLM health report (llm_reporter plugin). Use when changing the AI report, its prompt or its providers."
metadata:
  author: Nicolas Hennion
  tags: [llm, plugin]
---

# Skill: Glances v5 — LLM health report (`llm_reporter`)

## Purpose

The AI health report of Glances v5 (issue #3448) is a **plugin**, not an alert
action: `glances/plugins/llm_reporter/`. It is opt-in and writes a report **only
on request**.

## Prerequisites

- The dev virtualenv `.venv-uv/` (`make venv-dev`); the tests need no provider.
- For a manual run: the extra of one provider (see Providers) and its API key,
  or a local Ollama.

## How a report is requested

- `H` key in the TUI and the WebUI, or the "AI report" button of the WebUI's
  alert block (`PluginAlert.vue`, `js/hotkeys.js`)
- `POST /api/5/llm_reporter/request` (a `glances -c` client calls it on its
  server)

The state is served by `GET /api/5/llm_reporter` and the MCP resource
`glances://stats/llm_reporter`.

## Behaviour contract (keep it when changing the plugin)

- **Cost and abuse guard** — Glances is unauthenticated by default and each call
  can be billed: one call at a time, at most one every `min_interval` seconds
  (default 60) counted from the start of the last call. A request inside that
  window returns the previous report, its age and `available_in`.
- **Startup** — a request during Glances' startup waits (`_STARTUP_DELAY`
  seconds, `_STARTUP_CYCLES` refresh cycles, and the end of the alerts engine's
  warm-up); trends skip the first `_STARTUP_SAMPLES_SKIPPED` seconds.
- **Never present an old report as current** — the payload carries
  `generated_at` (date of the stats described) and `age`; the UIs hide the
  report while a new one is being written.
- **Threading** — the prompt is built on the scheduler loop; the LLM call runs
  in a daemon thread that quitting Glances does not wait for. Every call is
  capped by `max_tokens`, a 60 s timeout per attempt and 3 retries.
- **Errors** — a configuration error is logged at startup and published as
  `error`; a failed call is logged, published as `error` (fixed sentences: an
  exception can quote the endpoint), and keeps the previous report.
- **Privacy** — processes are sent **by name only** (command lines can hold
  secrets), with control characters replaced. Cloud providers receive metrics
  and process names; Ollama keeps everything local.

Payload fields (`fields_description`): `state` (`idle` / `starting` /
`generating`), `report`, `status` (`ok` / `degraded` / `critical` / `unknown`),
`model`, `generated_at`, `age`, `available_in`, `error`, `revision` (grows at
each change: the higher revision is the newer copy).

Class attributes: `DISABLED_BY_DEFAULT = True`, `EXPORTABLE = False`,
`DISPLAY_IN_TUI = False`, `EMITS_ALERTS = False`,
`SCHEDULE_AT_GLOBAL_REFRESH = True`,
`DEPENDS_ON = ("cpu", "mem", "memswap", "load", "processlist", "gpu")`.

## Prompt (`prompt.py`)

Read-only sources: current values from the `StatsStore`, trends from the
`HistoryStore` (`trend_samples` points spread over the whole history), alert
incidents (ongoing first, then the last resolved, up to 20) and the top 5
processes. A section whose source is unavailable (disabled plugin, short or
disabled history, no alerts engine) is left out. `parse_status()` extracts the
status the report states.

## Providers (`llm_reporter.py`)

`_build_reporter()` turns `[llm_reporter]` into a provider-agnostic
`(prompt) -> report` callable. Each SDK is an optional extra, imported only when
configured:

- **`litellm`** — SDK: `litellm` — Extra: `glances[llm-litellm]`
- **`anthropic`** — SDK: `anthropic` — Extra: `glances[llm-anthropic]`
- **`openai`** — SDK: `openai` — Extra: `glances[llm-openai]`
- **`ollama`** — SDK: `openai` (Ollama's OpenAI-compatible API, default
  `http://localhost:11434/v1`) — Extra: `glances[llm-ollama]`

Adding a provider: a new `LLMProvider` member, its module in
`_PROVIDER_MODULES`, a `pyproject.toml` extra (added to `all`), the
`conf/glances.conf` example and tests.

## Configuration (`[llm_reporter]`, documented in `conf/glances.conf`)

- **`disable`** — Default: `True` — Opt-in.
- **`min_interval`** — Default: `60` — Seconds between two calls.
- **`provider`** — `litellm` | `anthropic` | `openai` | `ollama`
- **`model`** — As the provider names it (examples use current Claude models,
  e.g. `claude-haiku-5-5`).
- **`api_key`** — Prefer `GLANCES_LLM_REPORTER__API_KEY`. Glances never reads
  the providers' own env vars (`ANTHROPIC_API_KEY`, …) on purpose. Redacted by
  `as_dict_secure()`.
- **`base_url`** — Ollama or another OpenAI-compatible server.
- **`max_tokens`** — Default: `500` — Hard cap on each report.
- **`trend_samples`** — Default: `12` — Points per metric trend.

## Testing

`tests/test_plugin_llm_reporter.py` — fake reporter callables, never a real
provider. Test the rate limit, the startup wait, the error paths and that no
command line reaches the prompt.

## Limitations

- No scheduled or alert-triggered report: on request only.
- `status` is parsed from the model's text, so it can be `unknown`.

## Troubleshooting

- **`provider=… needs the … package`**: install the extra named in the message.
- **`max_tokens (…) used up by reasoning`**: raise `max_tokens` or use a model
  without reasoning.
- **A request returns the previous report**: still inside `min_interval`, see
  `available_in`.

## Module path

```text
glances/plugins/llm_reporter/model.py         # PluginModel, request_report()
glances/plugins/llm_reporter/prompt.py        # prompt, status parsing
glances/plugins/llm_reporter/llm_reporter.py  # LLMConfig, provider factory
glances/routes.py                             # POST /api/5/llm_reporter/request
glances/outputs/glances_curses.py             # TUI report window (H key)
glances/outputs/static/js/PluginAlert.vue     # WebUI report window
tests/test_plugin_llm_reporter.py
```
