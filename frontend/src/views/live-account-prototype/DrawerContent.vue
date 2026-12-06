<script setup lang="ts">
import { computed } from 'vue';
import { useExecutionLogStore } from '@/stores/executionLogStore';
import BotPanel from './BotPanel.vue';
import ExposurePanel from './ExposurePanel.vue';
import { type Account, format } from './accounts';
import type { DrawerVariant } from './variants';

const props = defineProps<{
  accounts: Account[];
  section: string;
  sections: string[];
  variant: DrawerVariant;
  outcome: string;
}>();
const index = defineModel<number>('index', { required: true });
defineEmits<{ select: [section: string]; close: [] }>();
const log = useExecutionLogStore();
const account = computed(() => props.accounts[index.value]);
const pnl = computed(() =>
  account.value.positions.reduce((sum, row) => sum + row.pnl, 0),
);
const margin = computed(() =>
  account.value.positions.reduce((sum, row) => sum + row.units * 0.035, 0),
);
const measures = computed(() => [
  ['Balance', account.value.balance],
  ['Equity', account.value.balance + pnl.value],
  ['Unrealized P&L', pnl.value],
  ['Used margin', margin.value],
  ['Free margin', account.value.balance + pnl.value - margin.value],
]);
</script>
<template>
  <section
    class="account-drawer"
    :class="'drawer-' + variant"
    aria-label="Workspace drawer"
  >
    <nav
      v-if="variant !== 'A'"
      class="inner-tabs"
      aria-label="Drawer sections"
    >
      <button
        v-for="name in sections"
        :key="name"
        :aria-pressed="section === name"
        @click="$emit('select', name)"
        >{{ name }}</button
      >
    </nav>
    <div class="drawer-page">
      <header class="drawer-heading">
        <h2>{{ section === 'Trades' ? 'Backtest trades' : section }}</h2>
        <template v-if="section !== 'Trades'">
          <label
            ><span>Viewed Account</span
            ><select v-model="index"
              ><option
                v-for="(item, i) in accounts"
                :key="i"
                :value="i"
                >{{ item.identity }}</option
              ></select
            ></label
          >
          <small
            >{{ account.mode }} ·
            {{
              account.connection === 'Checking ownership'
                ? 'Current'
                : account.connection
            }}</small
          >
        </template>
        <button
          class="collapse"
          aria-label="Collapse drawer"
          title="Collapse drawer"
          @click="$emit('close')"
          >⌄</button
        >
      </header>
      <template v-if="section === 'Trades'">
        <div
          v-if="log.selectedRun"
          class="history-scroll"
          ><slot name="trades"
        /></div>
        <p
          v-else
          class="trade-empty"
          >Select a Run in
          <router-link
            :to="{ path: '/backtests', query: $route.query }"
            @click="$emit('close')"
            >Backtests</router-link
          >
          to view its trades.</p
        >
      </template>
      <template v-else>
        <div
          v-if="account.connection === 'Disconnected'"
          class="notice"
          >Disconnected · Last account snapshot at 09:42:18 UTC. Trading
          controls are unavailable.</div
        >
        <div
          v-else-if="account.connection === 'Monitoring only'"
          class="notice"
          >Viewing permission only. Trading controls are unavailable.</div
        >
        <div class="account-scroll">
          <BotPanel
            v-if="section === 'Bot'"
            :account="account"
            :outcome="outcome"
          />
          <template v-else>
            <div class="valuation-line">
              <dl
                ><div
                  v-for="[label, value] in measures"
                  :key="label"
                  ><dt>{{ label }}</dt
                  ><dd>{{ format(Number(value)) }}</dd></div
                ></dl
              >
              <small
                >USD ·
                {{
                  account.connection === 'Disconnected' ? 'Stale' : 'Estimate'
                }}
                · 09:42:18 UTC</small
              >
            </div>
            <ExposurePanel
              :tab="section"
              :account="account"
              :outcome="outcome"
            />
          </template>
        </div>
      </template>
    </div>
  </section>
</template>
