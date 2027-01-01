// Glances v5 WebUI -- the process filter's syntax.
//
// Pure: no DOM, no fetch, no imports, so `node --test` can load it.
//
// A copy of `GlancesFilter` (glances/filter.py), so one pattern selects the
// same processes in the terminal (`F4`) and in the browser:
//
//     python              the name or the command line is `python`
//     .*python.*          ... contains `python`
//     username:root       the `username` field is `root`
//
// tests/test_webui_filter_drift.py runs both over the same cases. One
// difference cannot be avoided: JSON does not tell 1.0 from 1, so a float field
// with a whole value reads `1` here and `1.0` in the terminal.

/**
 * The filter `text` stands for: `{ text, key, regexp }`, or null when it is
 * blank, which means no filter. Throws a SyntaxError on an invalid pattern.
 */
export function parseFilter(text) {
	const trimmed = text.trim();
	if (!trimmed) return null;
	// Split once: everything after the first colon is the pattern.
	const colon = trimmed.indexOf(":");
	const key = colon === -1 ? null : trimmed.slice(0, colon);
	const pattern = trimmed.slice(colon + 1);
	// Compiled alone first: the anchors below would make `a)(b` valid.
	new RegExp(pattern);
	// Python's `fullmatch`.
	return { text: trimmed, key, regexp: new RegExp(`^(?:${pattern})$`) };
}

function matchesField({ regexp }, item, key) {
	let value = Object.hasOwn(item, key) ? item[key] : null;
	if (Array.isArray(value)) {
		// The executable alone matches too, as in the terminal.
		if (key === "cmdline" && value.length && regexp.test(value[0])) return true;
		value = value.join(" ");
	}
	if (typeof value === "number") value = String(value);
	return typeof value === "string" && regexp.test(value);
}

/** Whether `item`, a process or a program, is selected by `filter`. */
export function matchesFilter(filter, item) {
	if (filter.key !== null) return matchesField(filter, item, filter.key);
	return matchesField(filter, item, "name") || matchesField(filter, item, "cmdline");
}
