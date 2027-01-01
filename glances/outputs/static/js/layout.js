// Glances v5 WebUI -- page layout: which registered plugins render, and where.
//
// Pure: no DOM, no fetch, no imports. It is not in plugins/index.js because
// that module imports .vue files, which `node --test` cannot load -- logic
// placed there could never be unit-tested.

export function visiblePlugins(registry, names) {
	// `names` is /api/5/pluginslist: the plugins the server instantiated. A
	// disabled plugin is never instantiated (glances/main.py:372), so it is
	// never in /api/5/all either, and fetchAll() would read its absence as
	// "loading" forever -- `cloud` is disabled by default.
	//
	// Anything but an array means the list could not be read: render the whole
	// registry, which is exactly the behaviour before this function existed.
	if (!Array.isArray(names)) return registry;
	const enabled = new Set(names);
	// Filter the REGISTRY, not the names: pluginslist is sorted server-side,
	// and the registry order is the layout order.
	//
	// `ownEndpoint` marks an entry that is not backed by a real GlancesPlugin
	// instance (`alert`: fed by its own endpoint, /api/5/alert/incidents,
	// never by /api/5/all). pluginslist is `app.state.plugins` keys, so such
	// an entry never appears there and would otherwise be filtered out on
	// every real server, always -- it stays visible unconditionally instead.
	return registry.filter((entry) => entry.ownEndpoint || enabled.has(entry.name));
}

export function groupBySlot(entries) {
	const slots = {};
	for (const entry of entries) {
		if (!slots[entry.slot]) slots[entry.slot] = [];
		slots[entry.slot].push(entry);
	}
	return slots;
}

export function applyLeftMenu(entries, leftMenu) {
	if (!Array.isArray(leftMenu) || !leftMenu.length) return entries;
	const rank = new Map();
	for (const raw of leftMenu) {
		if (typeof raw !== "string") continue;
		const name = raw.trim().toLowerCase();
		if (name && !rank.has(name)) rank.set(name, rank.size);
	}
	if (!rank.size) return entries;
	const leftEntries = entries
		.filter((entry) => entry.slot === "left" && rank.has(entry.name))
		.sort((a, b) => rank.get(a.name) - rank.get(b.name));
	const result = [];
	let insertedLeft = false;
	for (const entry of entries) {
		if (entry.slot !== "left") {
			result.push(entry);
		} else if (!insertedLeft) {
			result.push(...leftEntries);
			insertedLeft = true;
		}
	}
	return result;
}
