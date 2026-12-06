# Right column: workloads leave the vertical budget (#3911)

**Date:** 2026-12-06
**Branch:** `develop` (v5)
**Origin:** issue #3911 (from discussion #3908) — a homelab user with 20+
containers sees the WebUI containers block capped at 20 rows, and fewer on a
short viewport, where v4 showed every container.

---

## 1. Problem

The right column's vertical solver (`plan_right_column`,
`glances/outputs/curses_renderer.py:982`, ported 1:1 to
`glances/outputs/static/js/row_budget.js`) treats `vms` + `containers` as one
shared, shrinkable quota: nominal 10, growth ceiling `_MAX_WORKLOADS = 20`
(`:894`), and the FIRST thing the shrink ladder takes (`_SHRINK_STEPS`
a/d/g, `:960`). It also truncates `amps` (step j).

None of this is v4 behaviour:

- **v4 TUI** (`v4.5.10`, `glances_curses.py` `__display_right`): `vms`,
  `containers` and `amps` are painted whole; only the process list is sized,
  to `screen height − height of the blocks below it − 2`.
- **v4 WebUI** (`v4.5.10`, `plugin-containers.vue`, `plugin-vms.vue`,
  `plugin-amps.vue`): a plain `v-for`, no cap at all.

The WebUI inherited the cap on 2026-09-20
(`2026-09-20-glances-v5-webui-right-column-fit-design.md`, defect P1): that
design ported the whole TUI solver to stop the PROCESS list pushing the alerts
below the fold, and workloads came along as a side effect. G9-9A had decided
the opposite for workloads (`2026-09-19-...-g9-9a-...-design.md:60-70`).

## 2. Decisions (maintainer, 2026-12-06)

| # | Decision |
|---|---|
| D1 | TUI and WebUI stay aligned: one algorithm, two ports, drift test kept. |
| D2 | Workloads (`vms`, `containers`, `amps`) are no longer capped by default. |
| D3 | New optional keys `[containers] max_display` and `[vms] max_display` cap the DISPLAY (TUI and WebUI). No key for `amps`. |
| D4 | The process list shrinks first, down to a floor of **3** rows. |
| D5 | Then the RESOLVED alerts shrink (down to the header-only collapse). Ongoing alerts are protected. |
| D6 | Then the workloads are truncated, down to **1 data row per present block**, so the `CONTAINER 1/30` counter stays visible. Workloads yield before processes vanish. |
| D7 | With an ongoing alert, the process list vanishes entirely (existing step l) if still needed. |
| D8 | `amps` is never truncated: step j and its `… +N lines` marker go away. Accepted risk: a very verbose AMP can still push the alerts down. |
| D9 | With an ongoing alert, workloads are hidden (step n) before the ongoing alerts yield (step m). |

**Accepted v4 divergences.** v4 has no process floor and never truncates
workloads to keep the alerts visible. The `N/M` header counter makes the
truncation visible.

## 3. Algorithm

The inputs are unchanged, plus one rule: `n_vms` and `n_containers` are the
DISPLAYABLE counts, `min(len(items), max_display)` when the key is set (§4).

```
MIN_PROCESSES = 3
NOMINAL_ALERTS = 10          # unchanged: also the max alert lines ever painted

floor_alerts  = min(n_ongoing, NOMINAL_ALERTS)
min_workloads = (n_vms > 0) + (n_containers > 0)
state = {
    workloads: n_vms + n_containers,              # D2: uncapped
    alerts:    min(n_alerts, NOMINAL_ALERTS),
    processes: min(n_processes, MIN_PROCESSES),   # D4: start at the floor
    amps:      amps_height,                       # D8: fixed
}

shrink(alerts,    down to floor_alerts)     # D5, one row at a time
shrink(workloads, down to min_workloads)    # D6, one row at a time
if floor_alerts and cost(state) > body:     # D7
    processes = 0                           # step l (existing)
    shrink(workloads, down to 0)            # step n (NEW, see §3.1)
    shrink(alerts,    down to 0)            # step m (existing)
grow_processes()                            # refund every free row (existing)
```

Each `shrink` stops as soon as `cost(state) <= body_height`. Starting the
process list at its floor and growing it back at the end is the same thing as
"processes shrink first, down to 3". `cost()`, `_alert_block_height` and
`_split_workloads` are unchanged. The max-min split still decides how a
truncated workload quota is shared between the two blocks: a quota of 2 with
both blocks present gives one row each, which satisfies D6.

Output: `{vms, containers, processlist, programlist, alert}`. The conditional
`amps` key is removed.

### 3.1 Step n

With an ongoing alert, after step l and with workloads already at one row
each, something else still has to give. Hiding the workloads (n) before
letting the ongoing alerts themselves go (m) is the consistent reading of D6
("alerts before workloads"). Confirmed by the maintainer (2026-12-06,
D9). It only fires on
terminals too small for `processcount` + 2 workload headers + the ongoing
alerts.

### 3.2 What is deleted (no dead code)

| Python (`curses_renderer.py`) | JS (`row_budget.js`) |
|---|---|
| `_NOMINAL_WORKLOADS`, `_NOMINAL_PROCESSES`, `_MAX_WORKLOADS` (`:890-894`) | `NOMINAL_WORKLOADS`, `NOMINAL_PROCESSES`, `MAX_WORKLOADS` |
| `_SHRINK_STEPS` (`:960`) and its comment block | `SHRINK_STEPS` |
| The `amps` branch of the ladder and the `amps` output key | same |
| The `amps` exception in the `row_budget()` docstring (`:897`) | — |

Elsewhere:

- `amps/render_curses.py:98-105` — the budget truncation and the marker.
- `PluginAmps.vue` `displayRows()` — the line trimming; the template goes
  back to `rows`.
- `glances_curses.py` `_fit_right_column` (`:2019`) — the `amps` branch of
  `effective()`.

`_split_workloads`, `_alert_block_height`, `process_extra_rows` and the
WebUI's pinned-block subtraction (`AppShell.vue` `refitVertical`, `:1088`) all
stay.

## 4. `max_display` — config plumbing

The same path as the existing `max_name_size`, which already reaches both UIs:

- `containers/model.py:153` / `vms/model.py:136` — read `max_display` with
  `int(...)`, default `0`, invalid → `0` (the same try/except as
  `max_name_size`).
- `_add_metadata()` (`containers/model.py:279-281`, `vms/model.py:180-181`) —
  `self._metadata["max_display"] = ...`. Metadata is merged into the payload
  (`plugin/base.py:1229`), so the TUI renderers and the WebUI
  (`this.payload.max_display`) read it with no config access and no
  `as_dict_public()` allowlist change.
- Semantics, aligned with `[outputs] max_processes_display`: absent or `0` → no
  cap; the cap applies in payload order (the first N, never a re-sort).
- REST, MCP and exports are unaffected: the cap is applied at render time,
  never in the model.

Where the cap applies:

| Place | Change |
|---|---|
| `glances_curses.py` `_fit_right_column` `count()` | `vms` / `containers` → `min(data_count, max_display)` |
| `AppShell.vue` `refitVertical` `count()` | same |
| `vms/render_curses.py:168`, `containers/render_curses.py:276` | `items[:min(budget, cap)]`, ignoring a `None` budget or a `0` cap; the counter total stays `len(all items)` |
| `PluginVms.vue`, `PluginContainers.vue` | same composition as `process_block.js:75` (`min` of the caps that are set) |

### 4.1 Pre-fit budget

`_PREFIT_ROW_BUDGET` (`glances_curses.py:2138`) drops its `vms` and
`containers` keys. With a pre-fit value of 10, every host with more than 10
containers would pay one extra frame rebuild per cycle, since the fit plan
would now always differ from the pre-fit value. Rendering every workload in
the pre-fit frame is cheap: these are tens of rows, not hundreds.

## 5. User-visible changes (changelog at release time — NOT NEWS.rst now)

Relative to 5.0.0, in both UIs:

1. `vms`, `containers` and `amps` are shown in full again (v4 parity), unless
   `max_display` is set.
2. The `… +N lines` AMP marker is gone.
3. Processes now yield FIRST (down to a floor of 3 rows, previously 1), so
   with many containers on 80x24 you get about 3 process rows and about 10
   containers, where 5.0.0 showed about 5 containers and more processes.
4. Resolved alerts yield before workloads; ongoing alerts yield last.
5. New keys `[containers] max_display` and `[vms] max_display`.
6. The WebUI gains the `CONTAINER n/m` / `VM n/m` header counter (controller
   ruling R4, ratified by the maintainer on 2026-12-06).
7. `/api/5/containers` and `/api/5/vms` payloads gain a top-level
   `max_display` field (additive).
8. Accepted risk D8: a verbose AMP can push even ongoing alerts off screen.
9. With no ongoing alert, a small terminal starts overflowing earlier
   (floors: 3 processes, 1 row per workload block), and the painter clips at
   the bottom, where the alerts sit.

## 6. Documentation

- `conf/glances.conf` and `docker-compose/glances.conf`: commented key under
  `[containers]` and `[vms]`, after `max_name_size`:
  ```ini
  # Maximum number of containers displayed (TUI and WebUI). 0 or commented = all.
  #max_display=20
  ```
- `docs/aoa/containers.rst`, `docs/aoa/vms.rst`: the key, and the `N/M`
  counter.

## 7. Tests

- **Solver** (`tests/test_curses_renderer.py`): rewrite the ladder cases. Cover:
  - processes stop at 3;
  - resolved alerts go to header-only, ongoing alerts are kept;
  - workloads go down to 1 row per block, split fairly;
  - steps l → n → m, with an ongoing alert only;
  - growth: workloads uncapped, processes absorb the rest;
  - a `max_display`-capped count.
- **Drift** (`tests/test_webui_row_budget_drift.py`): update the case matrix.
  Both solvers must still agree.
- **Renderers**:
  - vms/containers: cap only, budget only, both, the counter total, `0` = no cap;
  - amps: never truncated, even when an old-style `amps` budget is present.
- **WebUI render fixtures** (`tests/fixtures/webui_render_fixtures.js`,
  `tests/test_webui_render.py`): the amps marker is gone; the `max_display`
  cap is applied.
- **Model**: `max_display` parsing (absent, valid, invalid) and its presence
  in the payload.
- **Manual smoke** (maintainer):
  - TUI at 80x24 and on a tall terminal, with 30 containers;
  - WebUI at a laptop height, with and without alerts.

## 8. Out of scope

- The stale comment at `PluginProcesscount.vue:35` ("the WebUI has no vertical
  fit pass").
- The `--process-focus` row, which is not counted on the WebUI side (to be
  verified separately).
