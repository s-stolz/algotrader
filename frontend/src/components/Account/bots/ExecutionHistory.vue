<script setup lang="ts">
import { cancellationResults } from './stopEntries';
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
  <template
    v-for="(run, index) in runs"
    :key="run.execution_id"
  >
    <p
      v-for="(result, i) in cancellationResults(run)"
      :key="i"
      role="status"
    >
      Run {{ runs.length - index }} · {{ result }}
    </p>
  </template>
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
      <tbody
        v-for="(run, index) in runs"
        :key="run.execution_id"
      >
        <tr>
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
              <small v-if="run.retain_entries">Pending entries retained</small>
            </template>
            <span v-else>Running</span>
          </td>
        </tr>
        <tr v-if="run.trades?.length"
          ><td colspan="3">
            <div
              v-for="trade in run.trades"
              :key="trade.command_id"
              class="trade"
            >
              <template v-if="trade.resting">
                {{ trade.resting.action }} {{ trade.resting.kind }}
                {{ trade.side }}
                {{
                  trade.resting.action === 'protect' ||
                  trade.resting.action === 'cancel'
                    ? trade.resting.remaining
                    : trade.quantity
                }}
                <template v-if="trade.resting.price"
                  >@ {{ trade.resting.price }}</template
                >
                ·
                {{
                  trade.status === 'partial' ? 'partially filled' : trade.status
                }}
                <small v-if="trade.resting.action === 'protect'"
                  >Position {{ trade.resting.target }}</small
                >
                <small v-else-if="trade.order_id">
                  Order {{ trade.order_id }}
                  <template v-if="trade.remaining && trade.remaining !== '0'"
                    >· {{ trade.remaining }} remaining</template
                  >
                </small>
                <small v-if="trade.oco_group"
                  >OCO · {{ trade.oco_group }}</small
                >
                <small v-if="trade.resting.expiry"
                  >Expiry · {{ timestamp.format(trade.resting.expiry) }}</small
                >
              </template>
              <template v-else>
                {{ trade.close_id ? 'Close' : trade.side }}
                {{ trade.quantity }} ·
                {{ trade.status }}
              </template>
              <small v-if="trade.valuation_ms !== undefined">
                Equity {{ trade.equity }} {{ trade.currency }} ·
                {{ timestamp.format(trade.valuation_ms) }}
              </small>
              <small v-if="trade.reason">{{ trade.reason }}</small>
              <small
                v-for="fill in trade.fills"
                :key="fill.deal_id"
              >
                {{ fill.quantity }} @ {{ fill.price }} ·
                {{ timestamp.format(fill.time) }} · Deal {{ fill.deal_id }} ·
                Order {{ fill.order_id }} · Position {{ fill.position_id }}
              </small>
            </div>
          </td></tr
        >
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
.trade {
  margin-top: var(--design-space-sm);
  overflow-wrap: anywhere;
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
.run-history th {
  white-space: nowrap;
}
.run-history td {
  font-variant-numeric: tabular-nums;
}
</style>
