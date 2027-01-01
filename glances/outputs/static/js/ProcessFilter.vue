<template>
	<form v-if="state.editing || state.filter" class="gl-filter" @submit.prevent="apply">
		<label class="gl-header" for="gl-filter-input">Filter:</label>
		<input
			id="gl-filter-input"
			ref="input"
			v-model="state.draft"
			class="gl-filter-input"
			type="text"
			placeholder=".*python.* or username:root"
			autocomplete="off"
			autocapitalize="off"
			spellcheck="false"
			:aria-invalid="state.invalid ? 'true' : 'false'"
			@keydown.esc="cancel"
		/>
		<button type="button" class="gl-filter-erase" @click="erase">Erase</button>
		<span v-if="state.invalid" class="gl-level-critical" role="alert">Not a valid filter pattern</span>
	</form>
</template>

<script>
import { applyFilter, cancelFilter, processFilterState } from "./process_filter_state.js";

export default {
	name: "ProcessFilter",
	data: () => ({ state: processFilterState }),
	watch: {
		"state.edits"() {
			this.$nextTick(() => this.$refs.input?.focus());
		},
	},
	methods: {
		// Applied or cancelled, the line gives the focus up: the page reads no
		// hotkey while a field has it.
		apply() {
			applyFilter(this.state.draft);
			if (!this.state.invalid) this.$refs.input?.blur();
		},
		cancel() {
			cancelFilter();
			this.$refs.input?.blur();
		},
		erase() {
			applyFilter("");
		},
	},
};
</script>

<style scoped>
.gl-filter {
	display: flex;
	gap: 1ch;
	align-items: baseline;
	margin: 0 0 0.35rem;
}
.gl-filter-input {
	flex: 0 1 40ch;
	min-width: 0;
}
.gl-filter-input,
.gl-filter-erase {
	font: inherit;
	color: inherit;
	background: transparent;
	border: 1px solid currentColor;
	border-radius: 3px;
	padding: 0 0.5ch;
}
.gl-filter-erase {
	flex: 0 0 auto;
	cursor: pointer;
}
</style>
