<script setup lang="ts">
import type { BotExecution } from './botConfiguration';

defineProps<{ runs: BotExecution[] }>();
const timestamp = new Intl.DateTimeFormat(undefined, {
  timeZone: 'UTC',
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
});
</script>

<template>
  <details class="run-history">
    <summary>Run history</summary>
    <table>
      <caption class="run-zone">Times in UTC</caption>
      <thead>
        <tr
          ><th scope="col">Run</th><th scope="col">Started</th
          ><th scope="col">Ended</th></tr
        >
      </thead>
      <tbody>
        <tr
          v-for="(run, index) in runs"
          :key="run.execution_id"
        >
          <th scope="row">#{{ runs.length - index }}</th>
          <td>
            <time :datetime="new Date(run.started_ms).toISOString()">{{
              timestamp.format(run.started_ms)
            }}</time>
            <small>{{ run.start_reason }}</small>
          </td>
          <td>
            <template v-if="run.ended_ms !== null">
              <time :datetime="new Date(run.ended_ms).toISOString()">{{
                timestamp.format(run.ended_ms)
              }}</time>
              <small>{{ run.end_reason }}</small>
            </template>
            <span v-else>Running</span>
          </td>
        </tr>
      </tbody>
    </table>
  </details>
</template>

<style scoped>
.run-history {
  margin-bottom: var(--design-space-md);
  border-bottom: 1px solid var(--design-color-border);
  padding-bottom: var(--design-space-sm);
}
.run-history summary {
  cursor: pointer;
  font-weight: 600;
}
.run-history table {
  margin-top: var(--design-space-sm);
  width: 100%;
  border-collapse: collapse;
  text-align: left;
}
.run-zone,
.run-history small {
  color: var(--design-color-muted);
  font-size: var(--design-text-secondary);
}
.run-zone {
  text-align: left;
}
.run-history small {
  display: block;
}
.run-history th,
.run-history td {
  padding: 6px 6px 6px 0;
  vertical-align: top;
}
.run-history td {
  font-variant-numeric: tabular-nums;
}
</style>
