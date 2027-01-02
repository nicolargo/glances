import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { fetchSeries, fetchThresholds, resolveHistoryFields } from "../../glances/outputs/static/js/history.js";

const ok = (body) => ({ ok: true, status: 200, json: async () => body });

beforeEach(() => {
	delete globalThis.fetch;
});

test("only the fields flagged history in the schema are resolved, with their unit", async () => {
	globalThis.fetch = async (path) =>
		ok(
			path === "status"
				? { history: true }
				: { cpu: { user: { history: true, unit: "percent" }, total: { unit: "percent" } }, ip: { address: {} } },
		);
	assert.deepEqual(await resolveHistoryFields(), { cpu: { user: "percent" } });
});

test("no field is clickable when the server keeps no history", async () => {
	globalThis.fetch = async (path) => ok(path === "status" ? { history: false } : { cpu: { user: { history: true } } });
	assert.deepEqual(await resolveHistoryFields(), {});
});

test("an unreachable /status means no history, not an error", async () => {
	globalThis.fetch = async () => ({ ok: false, status: 500, json: async () => ({}) });
	assert.deepEqual(await resolveHistoryFields(), {});
});

test("a scalar series is zipped with the time axis, gaps kept", async () => {
	let url;
	globalThis.fetch = async (path) => {
		url = path;
		return ok({ timestamps: [1, 2, 3], series: { user: [null, 4, 5] } });
	};
	assert.deepEqual(await fetchSeries({ plugin: "cpu", field: "user" }), [
		{ t: 1, v: null },
		{ t: 2, v: 4 },
		{ t: 3, v: 5 },
	]);
	assert.equal(url, "api/5/cpu/history?field=user");
});

test("a collection series is read under its item, which may be a path", async () => {
	let url;
	globalThis.fetch = async (path) => {
		url = path;
		return ok({ timestamps: [1], series: { percent: { "/home": [42] } } });
	};
	assert.deepEqual(await fetchSeries({ plugin: "fs", field: "percent", item: "/home" }), [{ t: 1, v: 42 }]);
	assert.equal(url, "api/5/fs/history?field=percent&item=%2Fhome");
});

const routes = (bodies) => async (path) => ok(bodies[path]);

test("absolute limits are kept, a per-item override winning", async () => {
	globalThis.fetch = routes({
		"api/5/fs/limits": { percent: { careful: 50, critical: 90 }, _per_item: { "/home": { percent: { careful: 70 } } } },
		"api/5/fs/info": { percent: { history: true } },
	});
	assert.deepEqual(await fetchThresholds({ plugin: "fs", field: "percent", item: "/home" }), { careful: 70, critical: 90 });
});

test("per-core limits are scaled by the core count", async () => {
	globalThis.fetch = routes({
		"api/5/load/limits": { min15: { careful: 0.5, warning: 1, critical: 5 } },
		"api/5/load/info": { min15: { history: true, normalize_by: "cpucore" } },
		"api/5/load": { min15: 6, cpucore: 16 },
	});
	assert.deepEqual(await fetchThresholds({ plugin: "load", field: "min15" }), { careful: 8, warning: 16, critical: 80 });
});

test("bandwidth limits are scaled by the link speed of the interface", async () => {
	globalThis.fetch = routes({
		"api/5/network/limits": { bytes_recv: { careful: 0.5, critical: 0.75 } },
		"api/5/network/info": { bytes_recv: { history: true, normalize_by: "bytes_speed_rate_per_sec" } },
		"api/5/network": {
			_key: "interface_name",
			data: [
				{ interface_name: "lo", bytes_speed_rate_per_sec: 0 },
				{ interface_name: "eth0", bytes_speed_rate_per_sec: 1000 },
			],
		},
	});
	assert.deepEqual(await fetchThresholds({ plugin: "network", field: "bytes_recv", item: "eth0" }), { careful: 500, critical: 750 });
	assert.equal(await fetchThresholds({ plugin: "network", field: "bytes_recv", item: "lo" }), null);
});
