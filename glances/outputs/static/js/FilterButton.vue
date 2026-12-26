<template>
	<button type="button" class="gl-filter-button" :title="label" :aria-label="label" @click.stop="edit"></button>
</template>

<script>
import { editFilter } from "./process_filter_state.js";

// The funnel in the USER and Command headers. `prefix` starts the pattern on
// that column's field. `.stop`: a click on the header itself sorts.
export default {
	name: "FilterButton",
	props: {
		label: { type: String, required: true },
		prefix: { type: String, default: "" },
	},
	methods: {
		edit() {
			editFilter(this.prefix);
		},
	},
};
</script>

<style scoped>
/* One character wide in all, so `Command` and its funnel still fit in
 * MIN_COMMAND_WIDTH (process_widths.js). Drawn rather than typed: no glyph for
 * a funnel is sure to be in the font. */
.gl-filter-button {
	width: var(--gl-col);
	height: 1em;
	padding: 0;
	border: 0;
	color: inherit;
	background: none;
	vertical-align: middle;
	cursor: pointer;
}
.gl-filter-button::before {
	content: "";
	display: block;
	width: 80%;
	height: 60%;
	margin: 0 0 0 auto;
	background: currentColor;
	clip-path: polygon(0 0, 100% 0, 60% 50%, 60% 100%, 40% 100%, 40% 50%);
}
</style>
