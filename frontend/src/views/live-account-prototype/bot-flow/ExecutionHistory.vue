<script setup lang="ts">
import type { BotExecution } from './executions';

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
          v-for="run in runs"
          :key="run.number"
        >
          <th scope="row">#{{ run.number }}</th>
          <td>
            <time :datetime="new Date(run.start.at).toISOString()">{{
              timestamp.format(run.start.at)
            }}</time>
            <small>{{ run.start.reason }}</small>
          </td>
          <td>
            <template v-if="run.stop">
              <time :datetime="new Date(run.stop.at).toISOString()">{{
                timestamp.format(run.stop.at)
              }}</time>
              <small>{{ run.stop.reason }}</small>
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
