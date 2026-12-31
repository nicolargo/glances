// Runs webui_render_probe.js many times in ONE node process, for
// test_webui_render.py: starting node costs as much as the probe itself.
//
// Usage: node webui_render_server.js
// Reads one JSON request per line on stdin, {"bundle", "scenario", "keys"},
// and answers each with one JSON line, {"stdout", "stderr"}: what
// `node webui_render_probe.js <bundle> <scenario> <keys>` would have printed.
//
// Each request loads the probe and its fixtures afresh (module cache
// dropped) and the probe creates its own vm context, so no state goes from
// one request to the next. An exception ends the process, as it does for a
// probe started on its own: the traceback is on stderr.

"use strict";

const readline = require("readline");

const probePath = require.resolve("./webui_render_probe.js");
const fixturesPath = require.resolve("./webui_render_fixtures.js");

const realWrite = process.stdout.write.bind(process.stdout);
const turn = () => new Promise((resolve) => setImmediate(resolve));

async function run({ bundle, scenario, keys }) {
	const captured = { stdout: "", stderr: "" };
	const stderrWrite = process.stderr.write;
	process.stderr.write = (text) => {
		captured.stderr += text;
		return true;
	};
	const printed = new Promise((resolve) => {
		process.stdout.write = (text) => {
			captured.stdout += text;
			resolve();
			return true;
		};
	});
	process.argv = [process.argv[0], probePath, bundle, scenario, keys];
	delete require.cache[probePath];
	delete require.cache[fixturesPath];
	try {
		require(probePath);
		await printed;
		// Let a late error of this run surface before the next one starts.
		await turn();
		await turn();
	} finally {
		process.stderr.write = stderrWrite;
		process.stdout.write = realWrite;
	}
	return captured;
}

(async () => {
	for await (const line of readline.createInterface({ input: process.stdin })) {
		const captured = await run(JSON.parse(line));
		realWrite(`${JSON.stringify(captured)}\n`);
	}
})();
