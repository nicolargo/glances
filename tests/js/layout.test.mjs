import { test } from "node:test";
import assert from "node:assert/strict";
import { visiblePlugins, groupBySlot, applyLeftMenu } from "../../glances/outputs/static/js/layout.js";

const REGISTRY = [
	{ name: "system", slot: "header-left" },
	{ name: "uptime", slot: "header-right" },
	{ name: "cloud", slot: "header-right" },
	{ name: "now", slot: "header-right" },
	{ name: "cpu", slot: "top" },
	{ name: "network", slot: "left" },
];

test("visiblePlugins keeps only what the server instantiated, in registry order", () => {
	// pluginslist is SORTED server-side; the registry order must win, or the
	// page would lay out alphabetically.
	const names = ["cloud", "cpu", "network", "now", "system", "uptime"].filter((n) => n !== "cloud");
	assert.deepEqual(
		visiblePlugins(REGISTRY, names).map((e) => e.name),
		["system", "uptime", "now", "cpu", "network"],
	);
});

test("visiblePlugins ignores a server plugin the registry has no component for", () => {
	assert.deepEqual(
		visiblePlugins(REGISTRY, ["cpu", "processlist"]).map((e) => e.name),
		["cpu"],
	);
});

test("visiblePlugins never filters out an ownEndpoint entry, even when pluginslist omits it", () => {
	// `alert` is fed by its own endpoint (/api/5/alert/incidents), never by
	// /api/5/all, so it is never a key of `app.state.plugins` and never
	// appears in a real /api/5/pluginslist answer -- it must stay visible
	// regardless.
	const registry = [...REGISTRY, { name: "alert", slot: "right", ownEndpoint: true }];
	assert.deepEqual(
		visiblePlugins(registry, ["cpu"]).map((e) => e.name),
		["cpu", "alert"],
	);
});

test("an unreadable pluginslist renders the whole registry", () => {
	// null is what resolvePluginNames() returns on failure. Falling back to
	// the full registry is exactly the behaviour before visibility existed.
	assert.equal(visiblePlugins(REGISTRY, null), REGISTRY);
	assert.equal(visiblePlugins(REGISTRY, { detail: "nope" }), REGISTRY);
});

test("groupBySlot keeps registry order inside a slot and omits unused slots", () => {
	const slots = groupBySlot(REGISTRY);
	assert.deepEqual(Object.keys(slots).sort(), ["header-left", "header-right", "left", "top"]);
	assert.deepEqual(slots["header-right"].map((e) => e.name), ["uptime", "cloud", "now"]);
	assert.equal(slots.right, undefined);
});

const FULL_LEFT_REGISTRY = [
	{ name: "system", slot: "header-left" },
	{ name: "now", slot: "header-right" },
	{ name: "cpu", slot: "top" },
	{ name: "network", slot: "left" },
	{ name: "diskio", slot: "left" },
	{ name: "fs", slot: "left" },
	{ name: "sensors", slot: "left" },
	{ name: "processlist", slot: "right" },
];

test("applyLeftMenu returns the entries unchanged when leftMenu is absent or empty", () => {
	assert.equal(applyLeftMenu(FULL_LEFT_REGISTRY, null), FULL_LEFT_REGISTRY);
	assert.equal(applyLeftMenu(FULL_LEFT_REGISTRY, []), FULL_LEFT_REGISTRY);
	assert.equal(applyLeftMenu(FULL_LEFT_REGISTRY, ["  ", ""]), FULL_LEFT_REGISTRY);
});

test("applyLeftMenu filters and reorders only left-slot plugins, ignoring non-left and unknown names", () => {
	const ordered = applyLeftMenu(FULL_LEFT_REGISTRY, ["sensors", "fs", "network", "now", "cpu", "unknown", "sensors"]);
	assert.deepEqual(
		ordered.map((e) => e.name),
		["system", "now", "cpu", "sensors", "fs", "network", "processlist"],
	);
	const slots = groupBySlot(ordered);
	assert.deepEqual(slots.left.map((e) => e.name), ["sensors", "fs", "network"]);
	assert.deepEqual(slots["header-right"].map((e) => e.name), ["now"]);
	assert.deepEqual(slots.top.map((e) => e.name), ["cpu"]);
	assert.deepEqual(slots.right.map((e) => e.name), ["processlist"]);
});

test("applyLeftMenu hides the left slot when no listed name matches a left plugin", () => {
	const ordered = applyLeftMenu(FULL_LEFT_REGISTRY, ["now", "unknown"]);
	const slots = groupBySlot(ordered);
	assert.equal(slots.left, undefined);
	assert.deepEqual(slots["header-right"].map((e) => e.name), ["now"]);
	assert.deepEqual(slots.right.map((e) => e.name), ["processlist"]);
});
