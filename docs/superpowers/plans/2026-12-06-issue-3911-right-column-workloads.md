# Right column: workloads leave the vertical budget (#3911) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `vms`, `containers` and `amps` are no longer capped by the right column's vertical solver (TUI and WebUI). Processes shrink first (floor 3), then resolved alerts, then workloads (1 row per block), and ongoing alerts yield last. `[containers]`/`[vms] max_display` is an optional cap.

**Architecture:** One algorithm, two ports: `plan_right_column` (`glances/outputs/curses_renderer.py`) and `planRightColumn` (`glances/outputs/static/js/row_budget.js`), kept identical by `tests/test_webui_row_budget_drift.py`. `max_display` travels model → payload metadata (the `max_name_size` path), and the caller caps the item count it hands the solver.

**Tech Stack:** Python 3 (curses TUI), Vue 3 (WebUI), pytest, node.

**Spec:** `docs/superpowers/specs/2026-12-06-issue-3911-right-column-workloads-design.md` (decisions D1–D9). Read it before any task.

## Global Constraints

- Branch `issue3911`. **Never commit, push or unstage.** Each task ends with `git add` of its own files. After each task, `git status --short | grep -v '^[AM] '` must print nothing new.
- Do not touch `NEWS.rst`.
- `MIN_PROCESSES = 3`, `NOMINAL_ALERTS = 10` (unchanged), no workload ceiling.
- `max_display`: absent, `0` or invalid → no cap. The cap applies in payload order. It never applies in the model (REST/MCP/exports keep every item).
- Delete, do not deprecate: `_NOMINAL_WORKLOADS`, `_NOMINAL_PROCESSES`, `_MAX_WORKLOADS`, `_SHRINK_STEPS`, the solver's `amps` output key, AMP truncation (TUI and WebUI). Keep `_split_workloads`, `_alert_block_height`, `process_extra_rows`.
- Any `file:line` in a comment must be correct after your change. Re-check every one you write.
- If you cannot explain why a test fails, write that down. Never invent a mechanism.

## Review Focus

1. **Overflow without an ongoing alert** — processes never drop below `min(3, n_processes)`. The layout may overflow (curses clips, the browser scrolls). Pinned in Task 1: `test_plan_without_active_alert_never_hides_processes`.
2. **A capped workload count must reach the solver.** If the solver sees 30 containers while the renderer shows 5 (`max_display=5`), 25 rows are lost. Pinned in Task 5: `test_data_count_is_capped_by_max_display`; in Task 6: the `containers-max-display` probe.
3. **A stale `amps` quota** — an old `row_budget` with an `amps` key must truncate nothing. Pinned in Task 3: `test_amps_ignores_a_row_budget`.
4. **Pre-fit cost** — a pre-fit budget lower than the plan forces a rebuild on every cycle. Pinned in Task 3: `test_prefit_budget_does_not_cap_workloads`.
5. **`max_display` set to `"abc"` or negative** → no cap, no crash. Pinned in Task 4.

---

### Task 1: Python solver

**Files:**
- Modify: `glances/outputs/curses_renderer.py:881-1129` (the constants, `row_budget` docstring, `_SHRINK_STEPS`, `plan_right_column`)
- Test: `tests/test_curses_renderer.py:2120-2420` (`_plan`, `_cost`, `test_plan_*`)

**Interfaces:**
- Produces: `plan_right_column(*, body_height, static_heights, amps_height, n_vms, n_containers, n_processes, n_alerts, n_ongoing=0, process_extra_rows=0) -> dict[str, int]`. The signature is unchanged. Keys returned: exactly `vms, containers, processlist, programlist, alert`, never `amps`. `n_vms`/`n_containers` are DISPLAYABLE counts (callers cap them, Task 5).

- [ ] **Step 1: Update the test helpers.** In `_cost`, `amps` is a fixed height: `amps_rows = amps`. Keep `_plan`'s defaults (4 VMs, 30 containers, 400 processes, 40 alerts, `processcount` 1, no AMP).

- [ ] **Step 2: Write the failing tests.** Add a module-level helper `P(vms, containers, procs, alert)` returning the dict below. Every value below was computed by a prototype of the spec §3 algorithm; `P(vms, containers, procs, alert)` means `{"vms": vms, "containers": containers, "processlist": procs, "programlist": procs, "alert": alert}`.

```python
def test_plan_workloads_are_never_capped_on_a_tall_terminal():
    assert _plan(100) == P(4, 30, 46, 10)


def test_plan_processes_shrink_first_down_to_three():
    assert _plan(60) == P(4, 30, 6, 10)
    assert _plan(48)["processlist"] == 3


def test_plan_resolved_alerts_yield_before_workloads():
    assert _plan(48) == P(4, 30, 3, 1)


def test_plan_workloads_are_truncated_once_alerts_are_a_header():
    assert _plan(40) == P(4, 24, 3, 0)
    assert _plan(24) == P(4, 8, 3, 0)


def test_plan_workloads_keep_one_row_per_present_block():
    assert _plan(10) == P(1, 1, 3, 0)  # overflows: accepted, curses clips


def test_plan_ongoing_alerts_are_kept_while_workloads_shrink():
    assert _plan(24, n_ongoing=2) == P(4, 5, 3, 2)


def test_plan_active_alert_hides_processes_after_workloads_reach_one_row():
    assert _plan(14, n_ongoing=2) == P(1, 1, 0, 2)


def test_plan_step_n_hides_workloads_before_active_alerts_yield():
    assert _plan(10, n_ongoing=2) == P(1, 0, 0, 2)
    assert _plan(8, n_ongoing=2) == P(0, 0, 0, 2)


def test_plan_step_m_active_alerts_yield_last():
    assert _plan(4, n_ongoing=2)["alert"] == 0


def test_plan_never_truncates_amps():
    assert _plan(30, amps_height=9) == P(4, 4, 3, 0)
    assert all("amps" not in _plan(h, amps_height=9) for h in range(1, 121))


def test_plan_without_active_alert_never_hides_processes():
    assert all(_plan(h)["processlist"] >= 3 for h in range(1, 121))


def test_plan_fits_whenever_the_floors_allow():
    for h in range(14, 121):
        assert _cost(_plan(h)) <= h, h


def test_plan_cascade_is_monotonic():  # rewrite the existing test
    # `processlist` is deliberately NOT in the list: when the last resolved
    # alert row goes (alert 1 -> 0), the block loses 3 rows at once
    # (title + column header + row -> title), and the refund hands the
    # surplus to the processes: _plan(47) has 4 processes, _plan(48) has 3.
    for key in ("vms", "containers", "alert"):
        values = [_plan(h)[key] for h in range(1, 121)]
        assert values == sorted(values), key


def test_plan_split_is_fair_when_vms_are_few():
    assert _plan(200, n_vms=2) == P(2, 30, 148, 10)
```

Then delete every existing `test_plan_*` test that pins removed behaviour: the nominal 10/20 values, the growth ceiling, ladder steps a/d/g/h/j/k, "never returns zero processes", "keeps five processes". Keep and run the `_split_workloads` tests, `test_plan_absent_blocks_free_room_for_processes`, `test_plan_programlist_mirrors_processlist`, `test_plan_on_a_degenerate_height_does_not_crash`, `test_plan_floor_is_capped_at_the_nominal_maximum` and `test_plan_always_fits_when_alerts_are_active`. If one of these kept tests fails, report it; do not rewrite it to pass.

- [ ] **Step 3: Run the tests and check they fail.** Run: `pytest tests/test_curses_renderer.py -k "plan" -q`. Expected: the new tests FAIL.

- [ ] **Step 4: Implement the spec §3 algorithm in `plan_right_column`.** Add `_MIN_PROCESSES = 3`. Keep `cost()` and `grow_processes()`. AMPs always cost `amps_height`. Replace the docstring's ladder description with the §3 order (processes → resolved alerts → workloads → l → n → m → refund). Drop the `amps` exception from the `row_budget()` docstring. Delete the constants and `_SHRINK_STEPS` listed in Global Constraints.

- [ ] **Step 5: Run the tests and check they pass.** Run: `pytest tests/test_curses_renderer.py -q`. Expected: PASS.

- [ ] **Step 6: Stage.** `git add glances/outputs/curses_renderer.py tests/test_curses_renderer.py`

### Task 2: JS solver port + drift guard

**Files:**
- Modify: `glances/outputs/static/js/row_budget.js`
- Test: `tests/test_webui_row_budget_drift.py`

**Interfaces:**
- Consumes: Task 1's `plan_right_column`.
- Produces: `planRightColumn({bodyHeight, staticHeights, ampsHeight, nVms, nContainers, nProcesses, nAlerts, nOngoing})`, which returns the same five keys. `splitWorkloads` and `alertBlockHeight` are unchanged.

- [ ] **Step 1: Extend the drift test.** Add `14` to `_BODY_HEIGHTS`. Add `test_neither_solver_returns_an_amps_key`, which checks over the full matrix that `"amps"` is absent from both outputs.
- [ ] **Step 2: Run the drift test and check it fails.** Run: `pytest tests/test_webui_row_budget_drift.py -q`. Expected: FAIL (the outputs differ).
- [ ] **Step 3: Port Task 1's algorithm line for line.** Delete `NOMINAL_WORKLOADS`, `NOMINAL_PROCESSES`, `MAX_WORKLOADS` and `SHRINK_STEPS`. Rewrite the header's `curses_renderer.py:NNN` references to the new line numbers.
- [ ] **Step 4: Run the drift test and the node tests.** Run: `pytest tests/test_webui_row_budget_drift.py -q && make test-js`. Expected: PASS.
- [ ] **Step 5: Stage.** `git add` both files.

### Task 3: TUI integration — pre-fit and AMPs

**Files:**
- Modify: `glances/outputs/glances_curses.py:2019-2070` (`_fit_right_column`: `effective()` loses its `amps` branch), `:2138` (`_PREFIT_ROW_BUDGET` loses `vms` and `containers`)
- Modify: `glances/plugins/amps/render_curses.py:98-105` (delete the budget truncation and the `row_budget` import if it becomes unused)
- Test: `tests/test_plugin_amps_render_curses.py:102-125`, `tests/test_curses.py`

- [ ] **Step 1: Write the failing tests.**
  - `test_amps_ignores_a_row_budget`: `render(_verbose_amp(30), {}, view={"row_budget": {"amps": 5}})` returns the same rows as `render(_verbose_amp(30), {}, view=None)`, and no row text starts with `"…"`.
  - Delete `test_amps_budget_truncates_and_appends_a_marker`, `test_amps_budget_larger_than_the_content_is_a_no_op` and `test_amps_budget_of_one_is_the_marker_alone`.
  - `test_prefit_budget_does_not_cap_workloads` (in `tests/test_curses.py`): `"vms" not in` and `"containers" not in` the TUI class's `_PREFIT_ROW_BUDGET`, and `processlist`, `programlist` and `alert` are still present.
- [ ] **Step 2: Run the tests and check they fail.** Run: `pytest tests/test_plugin_amps_render_curses.py tests/test_curses.py -k "amps_ignores or prefit" -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Update the `_PREFIT_ROW_BUDGET` comment: the workloads are uncapped because the plan never caps them (spec §4.1).
- [ ] **Step 4: Run the tests and check they pass.** Run: `pytest tests/test_curses.py tests/test_plugin_amps_render_curses.py tests/test_curses_renderer.py -q`. Expected: PASS.
- [ ] **Step 5: Stage.**

### Task 4: `max_display` in the models, conf and docs

**Files:**
- Modify: `glances/plugins/containers/model.py:152-155` (parse), `:279-281` (metadata)
- Modify: `glances/plugins/vms/model.py:136` (parse), `:180-181` (metadata)
- Modify: `conf/glances.conf`, `docker-compose/glances.conf` (`[containers]` and `[vms]`, after `max_name_size`), `docs/aoa/containers.rst`, `docs/aoa/vms.rst`
- Test: `tests/test_plugin_containers.py` (beside `test_metadata_carries_disable_stats_and_max_name_size`, `:256`), `tests/test_plugin_vms.py` (beside `test_max_name_size_exposed_in_metadata`, `:189`)

**Interfaces:**
- Produces: payload key `max_display: int` on both plugins; `0` means no cap.

- [ ] **Step 1: Write the failing tests**, in each file, following the neighbouring `max_name_size` test's fixtures:
  - `"12"` → `12`;
  - absent → `0`;
  - `"abc"` → `0`;
  - `"-4"` → `0` (negative clamps to `0`).
- [ ] **Step 2: Run the tests and check they fail.**
- [ ] **Step 3: Implement.** Use the same `try/int/except (TypeError, ValueError)` as `max_name_size`, then `max(0, value)`. The conf text, commented out, is exactly:
  ```ini
  # Maximum number of containers displayed (TUI and WebUI). 0 or commented = all.
  #max_display=20
  ```
  In `[vms]`, write `VMs` instead of `containers`. In the `.rst` pages, document the key and the `NAME N/M` header counter.
- [ ] **Step 4: Run the tests and check they pass.** Run: `pytest tests/test_plugin_containers.py tests/test_plugin_vms.py -q`. Expected: PASS.
- [ ] **Step 5: Stage.**

### Task 5: TUI applies `max_display`

**Files:**
- Modify: `glances/outputs/curses_renderer.py:1340-1346` (`build_frame`'s `data_count`)
- Modify: `glances/plugins/vms/render_curses.py:167-174`, `glances/plugins/containers/render_curses.py:275-286`
- Test: `tests/test_curses_renderer.py`, `tests/test_plugin_vms_render_curses.py`, `tests/test_plugin_containers_render_curses.py`

**Interfaces:**
- Consumes: Task 4's payload `max_display`.
- Produces: `PluginBlock.data_count == min(len(data), max_display)` when `max_display` is a positive int. This is generic: any plugin whose payload carries the key is capped. `_fit_right_column` needs no change.

- [ ] **Step 1: Write the failing tests.**
  - `test_data_count_is_capped_by_max_display`: build a frame where the `containers` payload has 30 items and `max_display` 5 → that block's `data_count == 5`. With `max_display` 0 → `30`.
  - Containers renderer (use `_payload(_many(25))` plus `"max_display"`):
    - cap 7, no budget → 7 data rows, header label `"CONTAINER 7/25"`;
    - cap 7, budget 3 → 3 rows, `"CONTAINER 3/25"`;
    - cap 0 → 25 rows, no counter;
    - cap 30 → 25 rows, no counter.
  - VMs renderer: the same four cases with `_many_vms(12)` (cap 7, budget 3) → the label `"VM 7/12"` / `"VM 3/12"`.
- [ ] **Step 2: Run the tests and check they fail.**
- [ ] **Step 3: Implement.** The limit is the `min` of the budget (when it is an int) and the cap (when it is a positive int). A budget `<= 0` still returns `[]`. The counter's total stays `len(all items)`.
- [ ] **Step 4: Run the tests and check they pass.** Run: `pytest tests/test_curses_renderer.py tests/test_plugin_vms_render_curses.py tests/test_plugin_containers_render_curses.py tests/test_curses.py -q`. Expected: PASS.
- [ ] **Step 5: Stage.**

### Task 6: WebUI — caller cap, block cap, AMPs

**Files:**
- Modify: `glances/outputs/static/js/AppShell.vue:1111` (`count()` caps with `this.results[name]?.max_display` when it is a positive int)
- Modify: `glances/outputs/static/js/PluginContainers.vue` (`rows()`), `PluginVms.vue` (`rows()`): compose both caps the way `process_block.js:75` does (`max_display > 0`, budget `>= 0`)
- Modify: `glances/outputs/static/js/PluginAmps.vue`: delete `displayRows()`; the template uses `rows`
- Modify: `glances/outputs/static/js/amps.js`: comments only, if they cite the deleted truncation
- Test: `tests/fixtures/webui_render_fixtures.js`, `tests/test_webui_render.py`
- Rebuild: `make webui` (the bundle `glances/outputs/static/public/glances.js` is tracked)

- [ ] **Step 1: Write the failing tests.**
  - Replace the `budget-amps-truncated` fixture and `test_a_truncated_amps_block_keeps_a_marker_line` with `test_a_tall_amps_block_is_never_truncated`: the same fixture renders every result line, and no text is `… +N lines`.
  - New fixture `containers-max-display`: 12 containers, `max_display: 5`, a tall viewport. Test `test_containers_max_display_caps_the_block`: 5 rows, and the header shows the counter `5/12` in the same element the budget path uses.
  - New fixture `budget-many-containers`: 30 containers, no alert, a viewport tall enough. Test `test_workloads_are_not_capped_by_the_row_budget`: 30 rows, and `"containers" not in payload["rowBudget"]` or its value `>= 30`.
- [ ] **Step 2: Run the tests and check they fail.** Run: `pytest tests/test_webui_render.py -k "amps or containers or workloads" -q`.
- [ ] **Step 3: Implement**, then run `make webui`.
- [ ] **Step 4: Run the tests and check they pass.** Run: `make test-webui && make test-js`. Expected: PASS. Re-run a flaky test in isolation before diagnosing it.
- [ ] **Step 5: Stage**, including the rebuilt bundle.

### Task 7: Whole-branch verification

- [ ] **Step 1:** `make test`. Expected: all green. `test_perf` and `test_restful` 050/051 are known to be flaky under load: re-run them alone before diagnosing.
- [ ] **Step 2:** `make pre-commit`. Re-stage the files the hooks rewrite, then run it again until it is clean.
- [ ] **Step 3:** Confirm that `git status --short` shows only `A`/`M` entries for this plan's files, plus the spec and plan documents.
- [ ] **Step 4:** Hand the maintainer this manual smoke list:
  - TUI at 80x24 and on a tall terminal, with 30 containers, with and without an ongoing alert;
  - WebUI at a laptop height, with and without alerts;
  - `max_display=5` in both UIs.
