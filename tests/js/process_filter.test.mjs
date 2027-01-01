import assert from "node:assert/strict";
import test from "node:test";

import { matchesFilter, parseFilter } from "../../glances/outputs/static/js/process_filter.js";

// The syntax itself is compared with the terminal's in
// tests/test_webui_filter_drift.py.
const PROCESS = { pid: 1234, name: "python3", username: "alice", cmdline: ["/usr/bin/python3", "app.py"] };

test("a blank text is no filter", () => {
	assert.equal(parseFilter(""), null);
	assert.equal(parseFilter("  "), null);
});

test("the text is kept without the spaces around it", () => {
	assert.equal(parseFilter(" username:alice ").text, "username:alice");
	assert.equal(parseFilter(" username:alice ").key, "username");
});

test("a pattern has to match the whole name or command line", () => {
	assert.equal(matchesFilter(parseFilter("python3"), PROCESS), true);
	assert.equal(matchesFilter(parseFilter("python"), PROCESS), false);
	assert.equal(matchesFilter(parseFilter(".*app.*"), PROCESS), true);
});

test("a number field is matched as text", () => {
	assert.equal(matchesFilter(parseFilter("pid:12.*"), PROCESS), true);
	assert.equal(matchesFilter(parseFilter("pid:12"), PROCESS), false);
});

test("a field the item does not have selects nothing", () => {
	assert.equal(matchesFilter(parseFilter("nprocs:.*"), PROCESS), false);
	assert.equal(matchesFilter(parseFilter("toString:.*"), PROCESS), false);
});

test("an invalid pattern throws", () => {
	assert.throws(() => parseFilter("("), SyntaxError);
	assert.throws(() => parseFilter("a)(b"), SyntaxError);
});
