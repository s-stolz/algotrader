<script setup lang="ts">
import { ref } from 'vue';
import type { Bot } from '../accounts';
const props = defineProps<{ bot: Bot }>();
const expanded = ref<number | null>(props.bot.history[0]?.number ?? null);
const date = new Intl.DateTimeFormat(undefined, {
  timeZone: 'UTC',
  year: 'numeric',
  month: 'short',
  day: 'numeric',
});
const time = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'UTC',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
});
</script>
<template>
  <div class="execution-history">
    <p class="bot-source">{{ bot.name }} · {{ bot.symbol }} · UTC</p>
    <section
      v-for="run in bot.history"
      :key="run.number"
      class="execution-record"
    >
      <button
        class="execution-toggle"
        :aria-expanded="expanded === run.number"
        :aria-controls="'activity-' + run.number"
        @click="expanded = expanded === run.number ? null : run.number"
      >
        <span
          ><strong>Execution {{ run.number }}</strong
          ><small
            >{{ date.format(run.startedAt) }} ·
            {{ time.format(run.startedAt) }}</small
          ></span
        >
        <span
          >{{ run.stoppedAt === null ? 'Running' : 'Stopped' }}
          <span aria-hidden="true">{{
            expanded === run.number ? '▴' : '▾'
          }}</span></span
        >
      </button>
      <ol
        v-if="expanded === run.number"
        :id="'activity-' + run.number"
        class="execution-events"
      >
        <li
          v-for="(event, i) in run.events"
          :key="i"
        >
          <time :datetime="new Date(event.at).toISOString()"
            >{{
              date.format(event.at) !== date.format(run.startedAt)
                ? date.format(event.at) + ' '
                : ''
            }}{{ time.format(event.at) }}</time
          >
          <div
            ><strong>{{ event.title }}</strong
            ><p>{{ event.detail }}</p></div
          >
        </li>
      </ol>
    </section>
  </div>
</template>
<style scoped>
.execution-record {
  border: 1px solid var(--design-color-border);
  border-radius: var(--design-radius-panel);
  margin-bottom: var(--design-space-sm);
}
.execution-toggle {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  width: 100%;
  text-align: left;
  background: var(--design-color-inset);
  color: inherit;
  border: 0;
  border-radius: inherit;
  font: inherit;
  padding: 12px;
  cursor: pointer;
}
.execution-toggle small {
  display: block;
  color: var(--design-color-muted);
  margin-top: 3px;
}
.execution-events {
  list-style: none;
  padding: 0 12px;
  margin: 0;
}
.execution-events li {
  display: grid;
  grid-template-columns: minmax(68px, auto) 1fr;
  gap: 14px;
  padding: 12px 0;
  border-top: 1px solid var(--design-color-border);
}
.execution-events time,
.execution-events p {
  font-size: var(--design-text-secondary);
  color: var(--design-color-muted);
}
.execution-events time {
  font-variant-numeric: tabular-nums;
}
.execution-events p {
  margin: 2px 0 0;
}
</style>
