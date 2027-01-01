// Glances v5 WebUI -- the API side of the history popups.
//
// Kept free of Vue so it runs under `node --test` (the reactive state and the
// `v-history` directive live in history_state.js).

import { getJson } from "./api.js";
import { fetchSchemas } from "./labels.js";

/**
 * Plugin name -> {historised field: unit}, or {} when nothing can be shown.
 *
 * `/status` says whether the server keeps a history at all (`history_size=0`
 * and `--disable-history` leave no store): the fields are only clickable when
 * it does. Any failure means "no history" -- the page is merely not clickable.
 */
export async function resolveHistoryFields() {
	try {
		const [status, schemas] = await Promise.all([getJson("status"), fetchSchemas()]);
		if (!status || status.history !== true) return {};
		const fields = {};
		for (const [plugin, schema] of Object.entries(schemas || {})) {
			const historised = Object.entries(schema || {}).filter(([, desc]) => desc && desc.history === true);
			if (historised.length) fields[plugin] = Object.fromEntries(historised.map(([name, desc]) => [name, desc.unit]));
		}
		return fields;
	} catch {
		return {};
	}
}

/**
 * `GET /api/5/<plugin>/history` narrowed to one series, as `[{t, v}]` with
 * the gaps (`null`) kept: the chart breaks the line there.
 */
export async function fetchSeries({ plugin, field, item }) {
	const query = new URLSearchParams({ field });
	if (item !== undefined && item !== null) query.set("item", item);
	const data = await getJson(`api/5/${encodeURIComponent(plugin)}/history?${query}`);
	let values = data.series?.[field];
	// A collection nests its series by item; a scalar plugin does not.
	if (values && !Array.isArray(values)) values = values[item];
	if (!Array.isArray(values)) return [];
	return data.timestamps.map((t, i) => ({ t, v: values[i] }));
}

/**
 * The `{careful, warning, critical}` limits of one historised field, or null
 * when it has none (the curve then keeps its single colour). Read from the
 * existing `/limits` route; a per-item override wins over the plugin-level one.
 *
 * The limits of a `normalize_by` field are ratios (`load` per core, `network`
 * per link speed) but the curve holds raw values: they are scaled by the
 * current value of that other field. When it is unknown or 0 there is nothing
 * to grade against, as for the server's `_levels`.
 */
export async function fetchThresholds({ plugin, field, item }) {
	try {
		const base = `api/5/${encodeURIComponent(plugin)}`;
		const [limits, schema] = await Promise.all([getJson(`${base}/limits`), getJson(`${base}/info`)]);
		const override = item !== undefined && item !== null ? limits?._per_item?.[item]?.[field] : null;
		const thresholds = { ...limits?.[field], ...override };
		const divisorField = schema?.[field]?.normalize_by;
		if (!divisorField) return thresholds;
		const payload = await getJson(base);
		const row = Array.isArray(payload?.data) ? payload.data.find((r) => String(r[payload._key]) === String(item)) : payload;
		const divisor = row?.[divisorField];
		if (!(divisor > 0)) return null;
		return Object.fromEntries(Object.entries(thresholds).map(([tier, limit]) => [tier, limit * divisor]));
	} catch {
		return null;
	}
}
