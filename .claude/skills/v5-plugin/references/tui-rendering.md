# TUI rendering of a v5 plugin

Reference for `.claude/skills/v5-plugin/SKILL.md`: field formatting hints,
custom curses layout and the parity rule with v4.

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
