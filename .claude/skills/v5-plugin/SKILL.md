---
name: v5-plugin
description: "Glances v5 plugins built on GlancesPluginBase. Use when adding or changing a monitoring plugin."
---

# Skill: Glances v5 — Authoring a plugin (`GlancesPluginBase[T]`)

Use the plugin base class (`glances.plugins.plugin.base.GlancesPluginBase`) for
any plugin. Each plugin lives in `glances/plugins/<name>/model.py` as a class
named `PluginModel`, auto-discovered by `discover_plugins()` in
`glances/main.py`.

## Two flavours

- **Scalar** — Type parameter: `GlancesPluginBase[dict]` — Examples: cpu, mem,
  load — Store payload: `{**stats, **metadata, "_levels": {...}}`
- **Collection** — Type parameter: `GlancesPluginBase[list]` — Examples:
  network, fs, containers — Store payload:
  `{"data": [...], **metadata, "_levels": {...}}`

The flavour is also carried at runtime by the `IS_COLLECTION` class attribute —
Python erases the `T` type parameter at runtime, so `IS_COLLECTION` is the
source of truth for branching code in the base class.

## Minimal scalar plugin

```python
from glances.plugins.plugin.base import GlancesPluginBase

import psutil
import asyncio


class PluginModel(GlancesPluginBase[dict]):
    plugin_name = "mem"
    IS_COLLECTION = False

    fields_description = {
        "percent": {
            "description": "Usage percentage.",
            "unit": "percent",
            "label": "MEM",
            "history": True,
            "watched": True,
            "default_thresholds": {
                "careful": 50.0,
                "warning": 70.0,
                "critical": 90.0,
            },
        },
        "total": {
            "description": "Total physical memory.",
            "unit": "bytes",
            "label": "total",
        },
    }

    async def _grab_stats(self) -> dict:
        vm = await asyncio.to_thread(psutil.virtual_memory)
        return {"percent": vm.percent, "total": vm.total}
```

That's it. The base class handles everything else. Thresholds only drive
`_levels` for a field declared `watched: True`, and the schema key is
`default_thresholds` (a `thresholds` key in a field schema is ignored).

## Minimal collection plugin

```python
class PluginModel(GlancesPluginBase[list]):
    plugin_name = "network"
    IS_COLLECTION = True

    fields_description = {
        "interface_name": {
            "description": "Interface name.",
            "unit": "string",
            "primary_key": True,
        },
        "rx": {"description": "Bytes received.", "unit": "bytespers"},
        "tx": {"description": "Bytes sent.", "unit": "bytespers"},
    }

    async def _grab_stats(self) -> list:
        counters = await asyncio.to_thread(psutil.net_io_counters, pernic=True)
        return [
            {"interface_name": iface, "rx": c.bytes_recv, "tx": c.bytes_sent}
            for iface, c in counters.items()
        ]
```

## Class attributes (`ClassVar`) a plugin may set

- **`plugin_name`** — Effect: Mandatory. Matches the package name and the
  `[<name>]` config section.
- **`IS_COLLECTION`** — Default: `False` — Effect: `True` for a `list` plugin
  (one `primary_key` field).
- **`DISABLED_BY_DEFAULT`** — Default: `False` — Effect: Value of
  `[<name>] disable` when the key is absent (opt-in plugins: `connections`,
  `npu`, `vms`, `llm_reporter`). A disabled plugin is never instantiated.
- **`DEFAULT_REFRESH_TIME`** — Default: `None` — Effect: The plugin's own
  cadence when `[<name>] refresh` is unset (see
  `.claude/skills/v5-scheduler/SKILL.md`).
- **`SCHEDULE_AT_GLOBAL_REFRESH`** — Default: `False` — Effect: Publish at the
  global cadence; `[<name>] refresh` then only throttles an asynchronous source
  (`ports`, `llm_reporter`).
- **`EMITS_ALERTS`** — Default: `True` — Effect: `False`: `_levels` still
  colours the UI, but `GlancesAlerts` ignores the plugin (`processlist`).
- **`EXPORTABLE`** — Default: `True` — Effect: `False`: never handed to the
  exporters (`quicklook`, `version`, `psutilversion`, `llm_reporter`).
- **`DISPLAY_IN_TUI`** — Default: `True` — Effect: `False`: served by the API /
  exporters only (`core`, `version`, `psutilversion`).
- **`DEPENDS_ON`** — Default: `()` — Effect: Plugins the Python API
  (`glances/api.py`) must update first; the scheduler ignores it.
- **`FILTER_EXTRA_FIELDS`** — Default: `()` — Effect: Extra item fields matched
  by `show` / `hide` (`fs`: `device_name`).
- **`HIDE_ZERO_FIELDS`** — Default: `[]` — Effect: Rate fields eligible for the
  sticky `hide_zero` filter (`network`, `diskio`).

## The `update()` pipeline (architecture §3.1)

Implemented once in the base class. **Never override.**

```text
update()
├── self._stats_previous = self._stats
├── self._stats = await _grab_stats()           ← only mandatory plugin hook
├── _validate_stats_type()                       ← guard against wrong type
├── _add_metadata()                              ← time_since_update, etc.
├── _transform()                                 ← pipeline of 4 sub-steps
│   ├── _transform_gauge()      (optional override — counter→rate)
│   ├── _expand_parameters()    (optional override — split compound fields)
│   ├── _derived_parameters()   (optional override — derived + _levels)
│   └── _remove_parameters()    (final — strip undeclared / internal keys)
└── store.set(plugin_name, build_payload())
```

A plugin overrides only the steps specific to its data model (e.g.
`_transform_gauge()` for network rate computation, `_expand_parameters()` for
`cpu_times` → `user/system/iowait`).

### Resilience

Any exception inside the pipeline is logged at `WARNING` level and
**swallowed**. The asyncio gather loop must never crash because of a single
plugin. The store is **not** updated for that cycle — the previous payload stays
in place.

## `fields_description` schema (architecture §3.2)

- **`description`** — Type: str — Used by `/api/5/<plugin>/info` and `--api-doc`
- **`unit`** — Type: str — `bytes`, `percent`, `bytespers`, `seconds`, `string`,
  …
- **`label`** — Type: str — Compact label for TUI/WebUI (replaces v4
  `short_name`)
- **`history`** — Type: bool — When `True`, the field is recorded in the bounded
  in-memory time series of `glances/history.py` (`HistoryStore`, v4
  `items_history_list`), served by `/api/5/<plugin>/history` and the MCP
  `glances://stats/<plugin>/history` resource. Size: `[global] history_size`
  (`0` or `--disable-history` = no history).
- **`watched`** — Type: bool — If `True`, this field gets a `_levels` entry
  computed each cycle. Default `False`.
- **`watch_direction`** — Type: `"high"` / `"low"` — Threshold direction.
  `"high"` (default) alerts on `value >= threshold`; `"low"` alerts on
  `value <= threshold` (e.g. fs free).
- **`prominent`** — Type: bool — When `True`, the field is rendered with
  **background highlight** (TUI/WebUI) and every level transition is tagged
  `prominent: True` in the alert event feed. Replaces v4 `_log` flag. Default
  `True` for watched fields.
- **`default_thresholds`** — Type: dict —
  `{"careful": …, "warning": …, "critical": …}` — plugin-author defaults.
  Overridable per-level following the **3-level precedence** (most-specific
  wins, first non-empty key): `<pk_value>_<field>_<level>` (collection items,
  e.g. `wlan0_bytes_recv_warning=0.7`) > `<field>_<level>` (multi-watched
  plugins) > `<level>` (single-field plugins). Layering is per-key: overriding
  only `critical` keeps `careful` and `warning` at defaults.
- **`normalize_by`** — Type: str — Optional. Name of another field whose value
  divides this field before threshold comparison:
  `level = compute_level(value / stats[normalize_by], …)`. Used for per-core
  normalisation (`load.min15` ÷ `cpucore`) and percent-of-capacity comparisons
  (`network.bytes_recv` ÷ `bytes_speed_rate_per_sec`). When the divisor is
  **missing, `None`, or `0`** the level is **skipped** for that field — meaning
  "no meaningful threshold computable" (e.g. interface with unknown link speed).
  Capacity-relative thresholds should be declared as ratios in `[0, 1]`.
  **`cpu.ctx_switches` is NOT normalised in v5** — absolute thresholds
  (10k/15k/20k); see `glances/plugins/cpu/model.py` for the rationale.
- **`rate`** — Type: bool — When `True`, the field is a cumulative counter; the
  base class converts it to a per-second rate via `_transform_gauge`
  (`(current - previous) / time_since_update`). On the first cycle the field is
  **absent** from the payload (no previous sample). Counter wrap or reboot
  clamps to `0.0`.
- **`primary_key`** — Type: bool — Marks the join key for `_levels` indexing in
  collection plugins
- **`exportable`** — Type: bool — Defaults to `True`. Set `False` for internal
  fields.

`_levels` payload shape (architecture §3.3): each entry is a nested dict
carrying both the level and the prominence flag.

```python
"_levels": {"percent": {"level": "warning", "prominent": True}}
```

Consumers (TUI, WebUI, REST clients, `GlancesAlerts`) read both fields from the
same payload — no extra round-trip to `/api/5/<plugin>/info` needed for alert
rendering.

The base class injects `time_since_update` (with `exportable: False`) into every
plugin's `_fields` automatically — do not redeclare it.

Fields not declared in `fields_description` are **stripped** by
`_remove_parameters()`. Undeclared psutil fields never reach the store or the
API.

### Alert hysteresis — `min_duration_seconds`

`GlancesAlerts` debounces level transitions with a configurable
`min_duration_seconds`. The lookup follows a precedence chain symmetric to
`default_thresholds` — 4 levels for scalars (`<field>_<level>` > `<field>` >
plugin > `[alerts]`), 6 levels for collections (with the extra
`<pk>_<field>_<level>` and `<pk>_<field>` prefixes). The most specific key wins.
See architecture §3.4 "Hysteresis precedence".

Useful for plugins whose levels have very different urgency profiles — e.g.
`[cpu] ctx_switches_critical_min_duration_seconds=300` keeps a fast
careful/warning ramp while only raising critical after 5 minutes of sustained
pressure.

## Consumer access patterns

- **REST API** — Method: `plugin.get_stats()` — Lockless read of the full store
  payload
- **Exporters** — Method: `plugin.get_export()` — **Only** permitted access path
  (architecture §7.2)
- **TUI thread** — Method: `plugin.get_stats()` — Lockless read, runs in a
  separate thread

`get_export()` strips `_*` keys and fields with `exportable: False`. For
collection plugins it returns a `list[dict]` (the unwrapped `data` array), not
the dict envelope.

## Counter-to-rate fields (`rate: True`)

Plugins consuming psutil cumulative counters (cpu ctx_switches, network
bytes_recv, …) declare those fields with `rate: True`. The base class's
`_transform_gauge` walks every such field and replaces the cumulative value with
`(current - previous) / time_since_update`.

```python
# Example with normalize_by — `bytes_recv` is compared as a ratio of link speed:
"bytes_recv": {
    "description": "Bytes received per second.",
    "unit": "bytespers",
    "rate": True,
    "watched": True,
    "prominent": True,
    "default_thresholds": {"careful": 0.7, "warning": 0.8, "critical": 0.9},
    # threshold compared to (rate / link speed)
    "normalize_by": "bytes_speed_rate_per_sec",
}

# Example with absolute thresholds — no per-core or per-link normalisation:
"ctx_switches": {
    "description": "Number of context switches per second.",
    "unit": "number",
    "rate": True,
    "watched": True,
    "prominent": True,
    "default_thresholds": {"careful": 10000.0, "warning": 15000.0, "critical": 20000.0},
}
```

Behaviour:

- **First cycle** — the rate field is **absent** from the payload (no previous
  sample to diff against). Consumers must accept absence.
- **Counter wrap or reboot** — clamped to `0.0`, never negative.
- **Pipeline order** — `_transform_gauge` runs before `_derived_parameters`, so
  `normalize_by` and `_levels` see the per-second rate, not the raw counter.
- **Collection plugins** — rates are computed per item, matched between cycles
  by the field declared with `primary_key: True`. An item that newly appears (or
  comes back from a `hide`) has no previous sample, so its rate fields are
  absent on that first cycle.

## Collection plugins — primary key, `_levels`, filtering

A collection plugin (`IS_COLLECTION = True`) must declare **exactly one** field
with `primary_key: True`. The base class validates this at plugin construction
and uses the primary key to:

1. **Index `_raw_previous`** — `{pk_value: {field: counter}}` snapshots indexed
   by the primary key value, used by `_transform_gauge` to match items across
   cycles.
1. **Index `_levels`** — `{pk_value: {field: {level, prominent}}}` — each item
   has its own per-field level entry.
1. **Filter items via `show` / `hide`** — see below.

### `show` / `hide` filters

Generic regex filtering driven from the plugin's config section. The base class
applies it before any transformation; concrete plugins inherit the feature for
free.

```ini
[network]
# Both keys are optional. Comma-separated list of regexes.
# show: if set, only items matching at least one pattern pass through.
# hide: matching items are dropped (applied after show).
show=eth.*,wlan.*
hide=docker.*,veth.*
```

Matching is done with `re.search` (substring-friendly). Filtering happens at the
data layer, so hidden items never appear in REST payloads, exporters, or any UI
— important for client/server deployments. Filtered items have no
`_raw_previous` entry, so un-hiding restarts the rate window.

## Sharing psutil calls between sibling plugins (samplers)

When two plugins consume the same psutil source — `cpu` ↔ `percpu`, or future
`network` aggregate ↔ per-interface — pull the psutil call into a shared sampler
module so the cost is paid once per refresh window, not twice. See architecture
§3.7. First instance: `glances/cpu_sampler.py` exposes a module-level `sampler`
singleton that both `cpu/model.py` and `percpu/model.py` import. TTL-based
caching (default `1.0 s`) plus an `asyncio.Lock` for serialised access.

Plugin-specific filters stay in the plugin itself — e.g. the `network` plugin's
`hide_no_up` / `hide_no_ip` keys.

## Not in v5 (by design)

- **`msg_curse()` / `update_views()`** — rejected (architecture §3.6); layout
  lives in `render_curses.py` and the WebUI component
- **SNMP** — not ported to v5 (architecture §10)
- **Concrete alert actions other than `shell`** — see
  `.claude/skills/v5-actions/SKILL.md`

## Testing a plugin

Test stack: `pytest` + `pytest-asyncio` (`asyncio_mode = "auto"`) +
`unittest.mock` (architecture decision §9). Style: pytest-native top-level
functions with fixtures and `assert` statements.

Pattern: instantiate the plugin against a real `StatsStore` and `GlancesConfig`,
mock `_grab_stats()` to return a deterministic payload, call
`await plugin.update()`, assert on the store payload or `plugin.get_export()`.

`tests/test_plugin_base.py` provides reference fakes (`FakeScalarPlugin`,
`FakeCollectionPlugin`) demonstrating the pattern.

## Renderer hints in `fields_description`

Four **optional** keys give plugin authors fine control over the TUI/WebUI
rendering without re-introducing the rejected `view_layout` mechanism (§3.6 of
the architecture document):

- **`format`** — Type: `str` — Purpose: Explicit Python format string applied to
  the value (e.g. `"%5.1f%%"`). Overrides the default unit-driven formatter.
- **`column_width`** — Type: `int` — Purpose: Fixed character width for the
  field's column in the TUI. Overrides the auto-sizing computed from label +
  observed max content width.
- **`internal`** — Type: `bool` — Purpose: When `True`, the field is **never
  displayed** in any UI (TUI, WebUI). It is still stored in the StatsStore,
  exposed via the REST API (subject to `exportable`), and available to threshold
  computation and rate calculation. Use for support fields like
  `time_since_update`, `cpucore`, or any value the plugin needs internally but
  shouldn't surface visually.
- **`short_name`** — Type: `str` — Purpose: Compact label used by per-plugin
  renderers in tight layouts (e.g. cpu's 3-column top-row grid). Falls back to
  `label`, then the field name. Mirrors v4 `short_name`. Example:
  `ctx_switches.short_name = "ctx_sw"`.

All four are pure _formatting_ hints — they describe how a single field is
displayed, never _where_ it sits relative to others. The overall layout (which
fields appear, in which column, in which order) remains owned by the renderer.

**When to use:**

- The unit-driven default does not match v4 (e.g. trailing space, three-digit
  padding) → declare `format`.
- The auto-sized column flickers because content length varies cycle-to-cycle →
  declare `column_width`.

**When NOT to use:** when you want a different _layout_ (custom column order,
two-line rendering, sparkline). The renderer hints above can't change layout —
declare a **per-plugin TUI renderer** instead (next section).

## Per-plugin TUI renderer (`render_curses.py`)

When v4's layout for a plugin can't be reproduced by the generic 2-column /
N-column table fallback — e.g. CPU's 3-column × 4-row grid — the plugin opts in
to a custom layout by providing a `render_curses.py` module next to `model.py`:

```text
glances/plugins/<name>/
├── __init__.py
├── model.py              # stats (no TUI coupling)
└── render_curses.py      # OPTIONAL — per-plugin TUI layout
```

The module exports a pure `render` function:

```python
from glances.outputs.curses_renderer import Cell, ColorRole, Row


def render(payload: dict, fields_desc: dict) -> list[Row]:
    """Build the plugin's TUI block from its current StatsStore payload."""
    ...
```

`build_frame()` auto-discovers the module at first use and caches the lookup. A
plugin without `render_curses.py` falls back to the generic renderer — no
breakage. If `render()` raises at runtime, the generic fallback applies for that
cycle only.

**Why a separate file rather than a method on the plugin class?** The plugin
model must stay pure (no curses imports, no TUI logic) so it can be loaded
headless by exporters and the REST API. The split file keeps that contract while
restoring v4's per-plugin layout freedom.

**Reference implementations:**

- `glances/plugins/cpu/render_curses.py` — 3-column grid (mirrors v4
  `cpu.msg_curse()`).

**Layout reference:** the v4 `msg_curse()` of each plugin was the spec (v4 code:
`support/glancesv4` branch). The catalogue in
`docs/architecture/tui-v4-rendering-patterns.md` summarises every migrated
plugin's v4 layout — read it before writing `render_curses.py`.

## Visual parity contract

A PR that changes the rendering of a plugin that also exists in v4 ships a
screenshot pair (v4 vs v5) in its description, on the same data set (a v5-only
plugin ships a v5 screenshot). The reviewer arbitrates:

- Field labels visually similar?
- Values formatted with the same unit/precision?
- Threshold-driven coloration triggered at the same boundaries?

If the visual diff is non-trivial and the reviewer wants automation, the PR
author adds a text fixture under `tests/fixtures/tui_<plugin>.txt` and a
`tests/test_plugin_<plugin>_render_curses.py` assertion that the renderer output
matches the fixture (line-by-line). This is opt-in per plugin.

The catalogue of v4 patterns lives in
`docs/architecture/tui-v4-rendering-patterns.md` — extend it whenever a new
plugin is migrated.

## Done-bar checklist

Before requesting review on a plugin PR:

- [ ] `glances/plugins/<name>/model.py` exists with a complete
      `fields_description` (description, unit, label, watched, watch_direction,
      prominent, default_thresholds, primary_key for collections, exportable,
      rate where applicable).
- [ ] `tests/test_plugin_<name>.py` covers `_grab_stats`, the four `_transform`
      steps, `_levels`, the field schema, and `get_export`.
- [ ] `GET /api/5/<name>` and `GET /api/5/<name>/info` return the expected
      shapes (verified in `tests/test_routes.py` or via curl in the PR
      description).
- [ ] WebUI wiring: `glances/outputs/static/js/Plugin<Name>.vue` + one entry in
      `glances/outputs/static/js/plugins/index.js` (see
      `.claude/skills/v5-webui/SKILL.md`).
- [ ] New `[<name>]` keys documented (commented out) in `conf/glances.conf`.
- [ ] TUI wiring done in the same PR (`render_curses.py` when the generic table
      is not enough, tested in `tests/test_plugin_<name>_render_curses.py`) —
      screenshot attached (v4 vs v5 when the plugin exists in v4).
- [ ] `make pre-commit` clean.
- [ ] `NEWS.rst` updated if a visible-API change (datamodel, thresholds, config
      keys) is introduced.

## Module path

```text
glances/plugins/plugin/base.py             # GlancesPluginBase
glances/plugins/plugin/thresholds.py       # threshold / level computation
glances/plugins/<name>/model.py            # concrete plugin (class PluginModel)
glances/plugins/<name>/render_curses.py    # optional per-plugin TUI layout
tests/test_plugin_base.py                  # base class unit tests
tests/test_plugin_<name>.py                # plugin unit tests
```
