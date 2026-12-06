// Glances v5 WebUI -- the right column's vertical row budget.
//
// Pure: no DOM, no fetch, no imports, so `node --test` can load it -- the same
// contract degrade.js and processlist_columns.js state in their own headers.
//
// A port of glances/outputs/curses_renderer.py's `plan_right_column`
// (:967), `_split_workloads` (:945) and `_alert_block_height` (:614).
// tests/test_webui_row_budget_drift.py runs BOTH solvers over a case matrix
// and requires identical output -- the existing drift tests compare constant
// lists, which cannot express an algorithm. Never edit one side alone.

// Nominal alert budget in DATA rows (curses_renderer.py:890), and the floor of
// process rows kept while no alert is active (:893).
const NOMINAL_ALERTS = 10;
const MIN_PROCESSES = 3;

// Max-min fairness: an equal share first, then whatever one block does not use
// goes to the other, so 2 VMs beside 30 containers still show both. The odd
// leftover is offered to vms first, matching RIGHT_SLOT order.
export function splitWorkloads(quota, nVms, nContainers) {
	const share = Math.floor(quota / 2);
	let vms = Math.min(nVms, share);
	let containers = Math.min(nContainers, share);
	let leftover = quota - vms - containers;
	if (leftover > 0) {
		const take = Math.min(leftover, nVms - vms);
		vms += take;
		leftover -= take;
	}
	if (leftover > 0) containers += Math.min(leftover, nContainers - containers);
	return [vms, containers];
}

// Title row + column-header row + data rows, collapsing to a single line when
// there is nothing to show or the shrink took every row (header-only collapse).
export function alertBlockHeight(nIncidents, quota) {
	if (nIncidents <= 0 || quota <= 0) return 1;
	return 2 + Math.min(nIncidents, quota);
}

export function planRightColumn({
	bodyHeight,
	staticHeights = {},
	ampsHeight = 0,
	nVms = 0,
	nContainers = 0,
	nProcesses = 0,
	nAlerts = 0,
	nOngoing = 0,
}) {
	// Rows the alert block may never give up while the cascade still has
	// anything else to take (curses_renderer.py:1038).
	const floorAlerts = Math.min(Math.max(0, nOngoing), NOMINAL_ALERTS);
	const minWorkloads = (nVms ? 1 : 0) + (nContainers ? 1 : 0);
	const state = {
		workloads: nVms + nContainers,
		alerts: Math.min(nAlerts, NOMINAL_ALERTS),
		processes: Math.min(nProcesses, MIN_PROCESSES),
	};

	// Mirrors `_paint_sidebar`: the visible block heights plus one blank line
	// between blocks (curses_renderer.py:1046-1067). AMPs are never truncated: always full cost.
	const cost = (candidate) => {
		const [vmsQ, containersQ] = splitWorkloads(candidate.workloads, nVms, nContainers);
		const heights = [];
		if (nVms && vmsQ) heights.push(1 + vmsQ);
		if (nContainers && containersQ) heights.push(1 + containersQ);
		for (const h of Object.values(staticHeights)) if (h) heights.push(h);
		if (ampsHeight) heights.push(ampsHeight);
		// A zero quota hides the block outright, header included (step l).
		if (nProcesses && candidate.processes) heights.push(1 + Math.min(nProcesses, candidate.processes));
		// The alert block is ALWAYS emitted, if only as a header line.
		heights.push(alertBlockHeight(nAlerts, candidate.alerts));
		return heights.reduce((a, b) => a + b, 0) + Math.max(0, heights.length - 1);
	};

	// Take rows from `key` one at a time, down to `lowest`, while the layout
	// still overflows (curses_renderer.py:1069).
	const shrink = (key, lowest) => {
		while (state[key] > lowest && cost(state) > bodyHeight) state[key] -= 1;
	};

	shrink("alerts", floorAlerts);
	shrink("workloads", minWorkloads);
	if (floorAlerts && cost(state) > bodyHeight) {
		// Step l: drop the process block entirely; step n: then the workloads.
		state.processes = 0;
		shrink("workloads", 0);
		// Step m: the floor itself gives way, one row at a time.
		shrink("alerts", 0);
	}
	// Refund: the process block is the elastic one; hand it every row still
	// free, one at a time so the result provably fits (curses_renderer.py:1085).
	while (state.processes < nProcesses && cost({ ...state, processes: state.processes + 1 }) <= bodyHeight) {
		state.processes += 1;
	}

	const [vmsQ, containersQ] = splitWorkloads(state.workloads, nVms, nContainers);
	return {
		vms: vmsQ,
		containers: containersQ,
		processlist: state.processes,
		programlist: state.processes,
		alert: state.alerts,
	};
}
