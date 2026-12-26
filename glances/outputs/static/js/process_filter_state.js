// Glances v5 WebUI -- the process filter this page applies.
//
// Applied in the browser, on the list the server sent, like the terminal's
// client mode does (`Tui._apply_client_filter`): the engine's own filter is
// global to the server, so setting it from one page would change what every
// other one shows. Shared by the process and program lists, their filter line
// (ProcessFilter.vue) and AppShell, which budgets rows for the lists.
//
// The syntax is in process_filter.js, which stays free of Vue.

import { reactive } from "vue";
import { matchesFilter, parseFilter } from "./process_filter.js";

export const processFilterState = reactive({
	// The filter in use (`parseFilter`), or null.
	filter: null,
	// What the filter line holds, until it is applied or cancelled.
	draft: "",
	editing: false,
	invalid: false,
	// Counts the calls to editFilter(), each of which focuses the line.
	edits: 0,
});

/** Open the filter line, on `prefix` when no filter is in use. */
export function editFilter(prefix = "") {
	const { filter } = processFilterState;
	Object.assign(processFilterState, { draft: filter ? filter.text : prefix, editing: true, invalid: false });
	processFilterState.edits += 1;
}

/** Leave the filter in use as it is. */
export function cancelFilter() {
	const { filter } = processFilterState;
	Object.assign(processFilterState, { draft: filter ? filter.text : "", editing: false, invalid: false });
}

/** Apply `text`, blank for no filter. An invalid pattern changes nothing and is reported. */
export function applyFilter(text) {
	try {
		const filter = parseFilter(text);
		Object.assign(processFilterState, { filter, draft: filter ? filter.text : "", editing: false, invalid: false });
	} catch {
		processFilterState.invalid = true;
	}
}

/** The rows of `payload` the filter in use selects. */
export function filteredRows(payload) {
	const rows = payload?.data || [];
	const { filter } = processFilterState;
	return filter ? rows.filter((item) => matchesFilter(filter, item)) : rows;
}
