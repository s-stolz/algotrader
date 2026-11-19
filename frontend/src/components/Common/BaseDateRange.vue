<script setup lang="ts">
import BaseDatePicker from './BaseDatePicker.vue';

defineProps<{
  start: string;
  end: string;
  invalid?: boolean;
  errorId?: string;
}>();
const emit = defineEmits<{
  'update:range': [value: [string, string] | null];
}>();

function pastPeriod(months: number): [number, number] {
  const now = new Date();
  // Naive UI displays local calendar dates. Anchor both dates to today in UTC.
  const year = now.getUTCFullYear();
  const month = now.getUTCMonth();
  const day = now.getUTCDate();
  const end = new Date(year, month, day);
  const lastDay = new Date(year, month - months + 1, 0).getDate();
  const start = months
    ? new Date(year, month - months, Math.min(day, lastDay))
    : new Date(year, 0, 1);
  return [start.getTime(), end.getTime()];
}
const shortcuts = {
  'Past month': () => pastPeriod(1),
  'Past year': () => pastPeriod(12),
  'Past 5 years': () => pastPeriod(60),
  'Past 10 years': () => pastPeriod(120),
  'Year to date': () => pastPeriod(0),
};
</script>
<template>
  <fieldset
    class="date-range"
    :aria-invalid="!!invalid"
    :aria-describedby="invalid ? errorId : undefined"
  >
    <legend>Backtest period (UTC)</legend>
    <BaseDatePicker
      type="daterange"
      value-format="yyyy-MM-dd"
      :formatted-value="start && end ? [start, end] : null"
      :status="invalid ? 'error' : undefined"
      :shortcuts="shortcuts"
      input-readonly
      @update:formatted-value="emit('update:range', $event)"
    />
  </fieldset>
</template>
<style scoped>
.date-range {
  margin: 0;
  padding: 0;
  border: 0;
  min-width: 0;
}
.date-range legend {
  padding: 0;
  margin-bottom: var(--design-space-xs);
  font-size: var(--design-text-secondary);
}
</style>
