import assert from "node:assert/strict";
import { test } from "node:test";

import { commandText } from "../../glances/outputs/static/js/process_shared.js";

test("no command line at all is a kernel thread: [name]", () => {
	assert.equal(commandText({ name: "kworker/0:1", cmdline: [] }), "[kworker/0:1]");
	assert.equal(commandText({ name: "kworker/0:1", cmdline: null }), "[kworker/0:1]");
	// A process can end before its command line is read: no key, still `[name]`.
	assert.equal(commandText({ name: "kworker/0:1" }), "[kworker/0:1]");
});

test("a command line that is not collected shows the plain name", () => {
	// `[processlist] disable_stats=cmdline`: the key is absent from the item.
	assert.equal(commandText({ name: "python3" }, true, true), "python3");
	assert.equal(commandText({ name: "python3" }, false, true), "python3");
});
