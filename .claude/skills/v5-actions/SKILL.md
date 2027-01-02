---
name: v5-actions
description: "Glances v5 alert actions built on GlancesActionBase. Use when adding or changing an alert action."
metadata:
  author: Nicolas Hennion
  tags: [alerts, actions]
---

# Skill: Glances v5 — Authoring an alert action (`GlancesActionBase`)

## Purpose

Use the v5 action base class (`glances.actions.GlancesActionBase`) to add a new
alert action type (PRs target `develop`). Actions are auto-discovered from the
`glances.actions` package — adding one means dropping a single file, no changes
to any core module.

## Prerequisites

- The dev virtualenv `.venv-uv/` (`make venv-dev`).
- `chevron` (the `glances[action]` extra): without it the `shell` action is
  skipped at discovery.

## When does an action run?

Actions are triggered by `GlancesAlerts` (architecture §3.4, module
`glances/alerts.py`) when a plugin's `_levels` indicates a level transition. The
scheduler calls `alerts.ingest_plugin(plugin)` after every plugin update; the
alert engine debounces transitions with a configurable hysteresis
(`[alerts] min_duration_seconds=N`, default `5.0 s`), then dispatches every
configured action **fire-and-forget** via `asyncio.create_task`. The monitoring
loop never blocks on an action.

Hysteresis can be refined per `(plugin, [pk_value], field, level)` with
`min_duration_seconds` keys following the same precedence used for thresholds
and action keys (4 levels for scalars, 6 for collections — see architecture §3.4
"Hysteresis precedence"). Example:

```ini
[cpu]
# Only the critical level of ctx_switches uses a 300 s ramp;
# careful/warning keep the global default.
ctx_switches_critical_min_duration_seconds=300
```

Concrete actions shipped in v5.0:

- **`glances/actions/shell/`** — `action_name`: `action` (matches v4 `_action`
  keys) — The only concrete action. Optional `[alerts] action_timeout` (seconds,
  `0` = no timeout, v4 parity).

There is **no** Apprise or LLM _action_. The LLM health report is the
`llm_reporter` plugin, requested on demand — see
`.claude/skills/v5-llm-reporter/SKILL.md`.

## Action contract

```python
from glances.actions import GlancesActionBase


class WebhookAction(GlancesActionBase):
    """POST the alert context to a webhook URL.

    Config: [mem] critical_webhook=https://hooks.example.com/alert
    """

    action_name = "webhook"  # → key suffix in glances.conf
    requires = ["httpx"]  # → optional Python module names

    async def execute(
        self,
        plugin_name: str,
        level: str,  # "careful" | "warning" | "critical"
        context: dict,  # plugin.get_export() + built-in vars
        action_value: str,  # raw value from glances.conf
        repeat: bool = False,  # True if the alert is repeating
    ) -> None:
        import httpx  # lazy import — not a Glances dependency

        async with httpx.AsyncClient() as client:
            await client.post(action_value, json=context, timeout=5.0)
```

That's it. The class is auto-discovered and immediately available as
`<level>_webhook=<url>` in any plugin section of `glances.conf` —
`GlancesAlerts` resolves the key with 3-level precedence and dispatches the
action when a transition fires (see "Config key precedence" below).

## Optional dependencies (`requires`)

If your action needs a module that is **not** a core dependency (for example
`apprise`), declare it in `requires`:

```python
class AppriseAction(GlancesActionBase):
    action_name = "apprise"
    requires = ["apprise"]

    async def execute(self, plugin_name, level, context, action_value, repeat=False):
        import apprise

        ...
```

At discovery time `is_available()` checks each module via
`importlib.util.find_spec`. Missing modules → action is skipped with a WARNING
log. **Glances always starts**, even if every optional action is unavailable.

## Auto-discovery

```python
from glances.actions import discover_actions

registry = discover_actions()
# → {"shell": ShellAction(), "apprise": AppriseAction(), ...}
```

Discovery walks the `glances.actions` package via `pkgutil.iter_modules` and
instantiates every concrete subclass of `GlancesActionBase`. Failure modes are
deliberately defensive:

- **Module import raises** — WARNING log, skip — Glances starts
- **`is_available()` returns False** — WARNING log, skip — action unavailable
- **Instantiation raises** (an empty `action_name` included) — WARNING log, skip
- **Two actions share the same `action_name`** — `ValueError` at discovery
  (loud)
- **Re-exported class from another module** — Ignored (only register classes
  defined in their own module)

## Mustache rendering

`action_value` is the **raw** template string from `glances.conf`.
`GlancesAlerts` does not pre-render it — each action renders the template itself
using the `chevron` library (the `glances[action]` extra). This lets different
action types pick the right escape strategy:

- **`shell` (`ShellAction`)** — `secure_popen` splits the template into
  arguments **first**, then renders each one, so a monitored value always stays
  inside one argument (CVE-2026-32608, GHSA-56xw-p9qm-r437). Never render before
  splitting, and do not quote the values instead: chevron HTML-escapes the
  quotes.
- **`webhook` (example above)** — JSON-encode context — pass to body, not URL.

`context` is `plugin.get_export()` output (for the matching item, for
collections) plus four built-in variables:

| Variable                 | Value                                            |
| ------------------------ | ------------------------------------------------ |
| `{{_glances_hostname}}`  | Hostname of the Glances instance                 |
| `{{_glances_plugin}}`    | Plugin name (e.g. `mem`, `network`)              |
| `{{_glances_level}}`     | Alert level (`careful` / `warning` / `critical`) |
| `{{_glances_timestamp}}` | ISO 8601 UTC timestamp of the firing             |

## Config key precedence — 3 levels

`GlancesAlerts` resolves each action key against three patterns, walking from
most-specific to least-specific and firing the **first non-empty** value:

1. `<pk_value>_<field>_<level>_<action_name>[_repeat]` (collection items only)
1. `<field>_<level>_<action_name>[_repeat]`
1. `<level>_<action_name>[_repeat]`

Example for the `network` plugin (pk = `interface_name`):

```ini
[network]
critical_action=logger "ANY field on ANY iface"
bytes_recv_warning_action=logger "bytes_recv only, any iface"
wlan0_bytes_recv_warning_action=ifconfig wlan0 down
```

The same precedence applies to thresholds (see
.claude/skills/v5-plugin/SKILL.md).

## Firing semantics

- **Non-repeat** (`<level>_<action>`): fires once, on transition entry into a
  non-ok level.
- **`_repeat`** (`<level>_<action>_repeat`): fires every refresh cycle while the
  committed level stays non-ok (matches v4). Entry cycle fires both keys if both
  are configured.
- **Resolution** (any → `ok`): event recorded in history, no action fired. Use
  `_repeat` for "still failing" reminders.

## Fire-and-forget dispatch

`GlancesAlerts` schedules `action.execute()` via `asyncio.create_task` — the
scheduler never waits. Action failures are caught by `GlancesAlerts` and logged
at WARNING with `plugin_name`, `level`, `repeat`. Well-behaved actions log their
own failures with full context and return normally; do not raise to signal
failure.

## Testing an action

Test stack: `pytest` + `pytest-asyncio` (`asyncio_mode = "auto"`) +
`unittest.mock` (architecture decision §9). Style: pytest-native top-level
functions with fixtures and `assert` statements.

Pattern: instantiate the action directly, call `await action.execute(...)`,
assert on side effects (HTTP mock, subprocess mock, written file…).

For discovery tests: build a fake action package on disk via `tmp_path`, add it
to `sys.path` with `monkeypatch.syspath_prepend`, then call
`discover_actions("fake_pkg_name")`. See `tests/test_action_base.py` for the
reference fixture.

## Hardening rules for any action that runs a command

- `--disable-config-exec` (`[global] disable_config_exec`) must be honoured:
  `ShellAction.allow_operators()` is then False and `secure_popen` passes `&&`,
  `|` and `>` as literal arguments (GHSA-59fj-m2j6-hcxh / CVE-2026-68519).
- A redirection target is written without following a symlink or a rendered
  `../` (GHSA-wh8x-whrq-q6rr).
- See `.claude/skills/v5-security/SKILL.md` for the full CVE checklist.

## Limitations

- **Apprise / webhook actions** — the base class supports them (see the example
  above); none ships yet
- **Per-action retry**
- **Resolution-event actions** (fire on transition to `ok`) — not planned

## Troubleshooting

- **`Skipping action module … import failed`**: a module-level import is missing
  (for `shell`: `chevron`).
- **`Skipping action … missing dependencies`**: install what `requires` lists.
- **The action never fires**: the level must hold for `min_duration_seconds`,
  and the plugin must have `EMITS_ALERTS = True`.

## Module path

```text
glances/actions/__init__.py        # re-exports GlancesActionBase + discover_actions
glances/actions/action_base.py     # base class + discovery
glances/actions/shell/__init__.py  # concrete shell action
glances/alerts.py                  # GlancesAlerts — schedules action.execute()
tests/test_action_base.py          # base class + discovery tests
tests/test_action_shell.py         # shell action tests
tests/test_alerts.py               # state machine + dispatch tests
```

Concrete actions ship as sub-packages: `glances/actions/<name>/__init__.py`.
