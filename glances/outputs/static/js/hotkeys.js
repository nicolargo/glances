// Glances v5 WebUI -- the SHOW/HIDE hotkeys.
//
// A mirror of the `hide` entries of `Tui._HOTKEYS`
// (glances/outputs/glances_curses.py): the browser cannot import Python.
// Same keys, same targets, same descriptions, so the two surfaces cannot tell
// a user different things -- tests/test_webui_hotkeys_drift.py fails on
// any divergence, including the descriptions the help overlay shows.
//
// Kept in its own module, not part of AppShell.vue, because a `.vue` file
// cannot be imported under node -- the same reason degrade.js and
// full_quicklook.js are `.js` modules.
//
// GENERATED FROM THE PYTHON TABLE, then committed. Regenerate rather than
// hand-edit when a key changes; the drift test is what catches a stale copy.

// Keys naming their plugins outright.
export const HIDE_KEYS = {
	A: { desc: "Show/hide AMPs", plugins: ["amps"] },
	C: { desc: "Show/hide cloud", plugins: ["cloud"] },
	d: { desc: "Show/hide disk I/O", plugins: ["diskio"] },
	D: { desc: "Show/hide containers", plugins: ["containers"] },
	f: { desc: "Show/hide filesystem and folders", plugins: ["fs", "folders"] },
	G: { desc: "Show/hide GPU", plugins: ["gpu"] },
	I: { desc: "Show/hide IP module", plugins: ["ip"] },
	K: { desc: "Show/hide TCP connections", plugins: ["connections"] },
	l: { desc: "Show/hide alerts", plugins: ["alert"] },
	n: { desc: "Show/hide network stats", plugins: ["network"] },
	N: { desc: "Show/hide current time", plugins: ["now"] },
	P: { desc: "Show/hide ports stats", plugins: ["ports"] },
	Q: { desc: "Show/hide IRQ module", plugins: ["irq"] },
	r: { desc: "Show/hide SMART stats", plugins: ["smart"] },
	R: { desc: "Show/hide RAID plugin", plugins: ["raid"] },
	s: { desc: "Show/hide sensors", plugins: ["sensors"] },
	V: { desc: "Show/hide VMs", plugins: ["vms"] },
	W: { desc: "Show/hide wifi module", plugins: ["wifi"] },
	z: { desc: "Show/hide processes", plugins: ["processlist", "programlist", "processcount"] },
	7: { desc: "Show/hide NPU", plugins: ["npu"] },
	8: { desc: "Show/hide MPP", plugins: ["mpp"] },
	3: { desc: "Show/hide quicklook", plugins: ["quicklook"] }
};

// Keys covering a whole layout slot. The members are resolved from the plugin
// registry at press time rather than listed here: `plugins/index.js` already
// carries every plugin's slot, and a test keeps that registry in the TUI's
// slot order, so resolving is drift-proof where a second literal list would
// not be.
export const HIDE_SLOT_KEYS = {
	2: { desc: "Show/hide left sidebar", slot: "left" },
	5: { desc: "Show/hide top menu", slot: "top" }
};

// The TOGGLE VIEW keys. Unlike SHOW/HIDE, these do not remove a block -- they
// flip HOW something is shown, and each one has a server-side default the
// viewer is overriding (`serverArgs`, from /api/5/args). `flag` is the key
// that default lives under.
//
// `process_short_name` defaults to TRUE, unlike the others: the TUI's
// `ViewState` and `--process-short-name` both say so, and the browser seeds
// it true for a server too old to publish it.
export const VIEW_KEYS = {
	"1": { desc: "Per-CPU / aggregated CPU", flag: "percpu" },
	"4": { desc: "Full quicklook (hide the rest of the row)", flag: "full_quicklook" },
	"/": { desc: "Short / full process name", flag: "process_short_name" },
	j: { desc: "Threads / programs view", flag: "programs" },
	b: { desc: "Network I/O in bit/s or byte/s", flag: "byte" },
	"6": { desc: "GPU: per-card or mean", flag: "meangpu" },
	F: { desc: "Filesystem: used or free space", flag: "fs_free_space" },
	B: { desc: "Disk I/O in byte/s or IOPS", flag: "diskio_iops" },
	L: { desc: "Disk I/O in byte/s or latency", flag: "diskio_latency" },
	"0": { desc: "Irix mode: load and process CPU% per core", flag: "load_irix" },
	T: { desc: "Network and disk I/O apart or combined", flag: "network_sum" },
	U: { desc: "Network and disk I/O rate or cumulative", flag: "network_cumul" }
};

// The SORT PROCESSES keys: the `sort` entries of `Tui._HOTKEYS`, same keys
// and descriptions (the drift test compares both). Unlike the two groups above
// they change SERVER state -- the engine's sort key, through
// `POST /api/5/processes/sort/{key}` -- so they re-sort every viewer, as the
// pin does (shared sort design, 2026-09-30).
export const SORT_KEYS = {
	a: { desc: "Automatically", sort: "auto" },
	c: { desc: "By CPU consumption", sort: "cpu_percent" },
	m: { desc: "By MEM consumption", sort: "memory_percent" },
	i: { desc: "By disk I/O rate", sort: "io_counters" },
	t: { desc: "By CPU time", sort: "cpu_times" },
	p: { desc: "By process name", sort: "name" },
	u: { desc: "By user name", sort: "username" },
	o: { desc: "By CPU core number", sort: "cpu_num" }
};

/** The engine sort key `key` selects, or null when `key` is not a SORT key. */
export function sortKeyFor(key) {
	const entry = SORT_KEYS[key];
	return entry ? entry.sort : null;
}

/** The view flag `key` flips, or null when `key` is not a TOGGLE VIEW key. */
export function viewFlag(key) {
	const entry = VIEW_KEYS[key];
	return entry ? entry.flag : null;
}

// The key that opens the overlay listing all of the above, mirroring the TUI's
// `h`. Not a `hide` entry, so it is not part of the drift comparison.
export const HELP_KEY = "h";

// The TUI's `H` (its `llm_report` action, same description): opens and closes
// the alert block's AI report window (PluginAlert.vue), requesting a report as
// it opens. Like every key, listed in the help overlay whether or not its
// plugin is on: a no-op while it is off.
export const LLM_REPORT = { key: "H", desc: "Request an AI health report" };

// The process filter's keys, the TUI's (its `edit_filter` and `erase_filter`
// actions, same descriptions). The filter itself is this page's own
// (process_filter_state.js).
export const FILTER_KEYS = {
	F4: { desc: "Set the process filter (a regular expression)" },
	E: { desc: "Erase the process filter" }
};

// The help overlay's documentation link, the TUI's `_HELP_DOC_URL`
// (tests/test_webui_hotkeys_drift.py).
export const HELP_DOC_URL = "https://glances.readthedocs.io/en/latest/cmds.html#interactive-commands";

/**
 * The plugin names `key` hides, or null when `key` is not a SHOW/HIDE key.
 *
 * `plugins` is the live registry (`AppShell.plugins`), so a slot key covers
 * exactly the plugins that are actually registered -- never a name the server
 * does not serve.
 */
export function hideTargets(key, plugins) {
	const literal = HIDE_KEYS[key];
	if (literal) return literal.plugins;
	const slotKey = HIDE_SLOT_KEYS[key];
	if (!slotKey) return null;
	return plugins.filter((plugin) => plugin.slot === slotKey.slot).map((plugin) => plugin.name);
}

/**
 * Toggle `names` in `hidden` as ONE unit, returning a new Set.
 *
 * Keyed on the FIRST name, exactly like the TUI's dispatcher
 * (`glances_curses._handle_key`): a compound key (`f` -> fs+folders) must
 * never land half-hidden, however its members were toggled individually
 * beforehand.
 *
 * Returns a new Set rather than mutating: the caller assigns it, which is what
 * makes Vue re-render.
 */
export function toggleHidden(hidden, names) {
	const next = new Set(hidden);
	if (!names.length) return next;
	if (next.has(names[0])) {
		for (const name of names) next.delete(name);
	} else {
		for (const name of names) next.add(name);
	}
	return next;
}

// v4's startup visibility flags, each spelled as the SHOW/HIDE keys it
// presses before the first frame. Mirrors `Tui._STARTUP_HIDE_KEYS`
// (tests/test_webui_hotkeys_drift.py): in server mode these flags have no
// TUI to act on, the browser is the only place they mean anything.
export const STARTUP_HIDE_KEYS = {
	disable_left_sidebar: ["2"],
	disable_quicklook: ["3"],
	disable_top: ["5"],
	disable_process: ["z"],
	enable_light: ["2", "z", "l", "A", "D", "V"]
};

/**
 * The plugin names hidden at startup by the flags `serverArgs` carries --
 * the viewer's initial SHOW/HIDE set, so each key still brings its block back.
 */
export function startupHidden(serverArgs, plugins) {
	const hidden = new Set();
	for (const [flag, keys] of Object.entries(STARTUP_HIDE_KEYS)) {
		if (!serverArgs?.[flag]) continue;
		for (const key of keys) for (const name of hideTargets(key, plugins) || []) hidden.add(name);
	}
	return hidden;
}

/**
 * `[{ key, desc, group }]` for the help overlay, grouped the way the TUI
 * groups its own (`_HELP_GROUPS`: TOGGLE VIEW before SHOW/HIDE).
 *
 * Built from the same two objects the dispatcher reads, so a key cannot be
 * bound and undocumented (the property the TUI gets from generating its
 * overlay out of `_HOTKEYS`).
 */
export function helpRows() {
	const rows = (table, group) => Object.entries(table).map(([key, entry]) => ({ key, desc: entry.desc, group }));
	return [
		...rows(SORT_KEYS, "SORT PROCESSES"),
		...rows(VIEW_KEYS, "TOGGLE VIEW"),
		...rows(HIDE_KEYS, "SHOW/HIDE"),
		...rows(HIDE_SLOT_KEYS, "SHOW/HIDE")
	];
}
