// Glances v5 WebUI -- which processlist columns are visible.
//
// Pure: no DOM and no fetch, so `node --test` can load it.
//
// Two families, as in `containers_columns.js`: DATA-driven (the config options
// `[processlist] disable_virtual_memory` and `disable_stats`, published in the
// payload under the same names) and WIDTH-driven (the cascade in
// `drop_order.js`).

import { droppedColumns } from "./drop_order.js";

// A copy of `_DROP_ORDER` (glances/plugins/processlist/render_curses.py:89):
// the browser cannot import Python. `CPU%`, `MEM%`, `R/s`, `W/s` and
// `Command` are deliberately absent -- they are never dropped.
// `Command` is the protected TAIL here, the opposite of `containers`, whose
// own `command` column is the FIRST one dropped -- both mirror their own
// terminal renderer, and this is not an inconsistency to "fix".
// tests/test_webui_processlist_drop_order_drift.py compares the two
// copies; never edit one side alone.
export const PROCESSLIST_DROP_ORDER = ["CPU", "VIRT", "TIME+", "RES", "USER", "PID", "THR", "S", "NI"];

// A copy of `_STAT_COLUMNS` (same file), compared by the same test: the columns
// each `disable_stats` entry hides. No `cmdline`: Command stays and shows the
// process name.
export const STAT_COLUMNS = {
	cpu_percent: ["CPU%"],
	memory_percent: ["MEM%"],
	memory_info: ["VIRT", "RES"],
	username: ["USER"],
	num_threads: ["THR"],
	nice: ["NI"],
	status: ["S"],
	cpu_times: ["TIME+"],
	io_counters: ["R/s", "W/s"],
	cpu_num: ["CPU"],
};

// The union of both families: a column the config hides cannot come back when
// the window widens.
export function hiddenColumns(flags, disableVirtualMemory = false, disableStats = []) {
	const hidden = droppedColumns(flags);
	if (disableVirtualMemory) hidden.add("VIRT");
	for (const stat of disableStats || []) {
		for (const column of STAT_COLUMNS[stat] || []) hidden.add(column);
	}
	return hidden;
}

// What the config alone hides, in both process views.
export function configHiddenColumns(payload) {
	return hiddenColumns({}, payload?.disable_virtual_memory === true, payload?.disable_stats);
}
