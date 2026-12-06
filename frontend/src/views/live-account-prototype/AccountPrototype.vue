<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, reactive, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import AccountChart from './AccountChart.vue';
import BotPanel from './BotPanel.vue';
import ExposurePanel from './ExposurePanel.vue';
import { sampleAccount, format } from './accounts';
import './prototype.css';

const route = useRoute();
const router = useRouter();
const layouts = [
  { key: 'A', name: 'Chart dock' },
  { key: 'B', name: 'Account ledger' },
  { key: 'C', name: 'Bot inspector' },
];
const variant = computed(
  () => layouts.find((item) => item.key === route.query.variant) ?? layouts[0],
);
const accountIndex = ref(0);
const accounts = reactive([sampleAccount(false), sampleAccount(true)]);
const account = computed(() => accounts[accountIndex.value]);
const outcome = ref('Confirm');
const toolsOpen = ref(false);
const detailsOpen = ref(false);
const pnl = computed(() =>
  account.value.positions.reduce((sum, row) => sum + row.pnl, 0),
);
const margin = computed(() =>
  account.value.positions.reduce((sum, row) => sum + row.units * 0.035, 0),
);
const measures = computed(() => [
  ['Balance', format(account.value.balance)],
  ['Equity', format(account.value.balance + pnl.value)],
  ['Unrealized P&L', format(pnl.value)],
  ['Used margin', format(margin.value)],
  ['Free margin', format(account.value.balance + pnl.value - margin.value)],
]);
function cycle(step: number) {
  const index =
    (layouts.indexOf(variant.value) + step + layouts.length) % layouts.length;
  void router.replace({
    query: { ...route.query, variant: layouts[index].key },
  });
}
function keydown(event: KeyboardEvent) {
  if (
    (event.target as HTMLElement).closest(
      'input, textarea, select, [contenteditable=true]',
    )
  )
    return;
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault();
    cycle(event.key === 'ArrowLeft' ? -1 : 1);
  }
}
function reset() {
  accounts[accountIndex.value] = sampleAccount(accountIndex.value === 1);
  outcome.value = 'Confirm';
}
onMounted(() => window.addEventListener('keydown', keydown));
onBeforeUnmount(() => window.removeEventListener('keydown', keydown));
</script>
<template>
  <main
    class="account-prototype"
    :class="'layout-' + variant.key"
  >
    <header class="toolbar">
      <strong>Trading workspace</strong>
      <label
        >Viewed Account
        <select v-model="accountIndex"
          ><option
            v-for="(item, i) in accounts"
            :key="i"
            :value="i"
            >{{ item.identity }}</option
          ></select
        ></label
      >
      <span>{{ account.mode }}</span
      ><span class="connection">{{
        account.connection === 'Checking ownership'
          ? 'Account current'
          : account.connection
      }}</span>
    </header>
    <div
      v-if="account.connection === 'Disconnected'"
      class="banner"
      >Disconnected · Showing the last snapshot at 09:42:18 UTC. Trading
      controls are unavailable.</div
    >
    <div
      v-if="account.connection === 'Monitoring only'"
      class="banner"
      >Viewing permission only. Trading controls are unavailable.</div
    >
    <div class="workspace-grid">
      <section class="valuation block">
        <header
          ><h2>Account valuation</h2
          ><small
            >USD ·
            {{
              account.connection === 'Disconnected'
                ? 'Stale estimate'
                : 'Estimated'
            }}
            · 09:42:18 UTC</small
          ></header
        >
        <dl
          ><div
            v-for="[label, value] in measures"
            :key="label"
            ><dt>{{ label }}</dt
            ><dd>{{ value }}</dd></div
          ></dl
        >
      </section>
      <AccountChart :symbol="account.symbol" />
      <BotPanel
        :account="account"
        :outcome="outcome"
      />
      <div class="activity-area">
        <button
          v-if="variant.key === 'C'"
          :aria-expanded="detailsOpen"
          @click="detailsOpen = !detailsOpen"
          >{{ detailsOpen ? 'Hide' : 'Inspect' }} whole-account activity ·
          {{ account.positions.length }} positions ·
          {{ account.orders.length }} orders</button
        >
        <ExposurePanel
          v-if="variant.key !== 'C' || detailsOpen"
          :account="account"
          :outcome="outcome"
        />
      </div>
    </div>
    <div class="prototype-dock">
      <div
        v-if="toolsOpen"
        class="scenario"
      >
        <label
          >Account scenario
          <select v-model="account.connection"
            ><option
              v-for="item in [
                'Ready',
                'Disconnected',
                'Checking ownership',
                'Monitoring only',
              ]"
              :key="item"
              >{{ item }}</option
            ></select
          ></label
        >
        <label
          >Next broker response
          <select v-model="outcome"
            ><option value="Confirm">Confirm</option
            ><option value="Mixed">Mixed batch results</option
            ><option value="Reject">Reject</option
            ><option value="Unknown">Outcome unknown</option></select
          ></label
        >
        <button @click="reset">Reset viewed account</button>
      </div>
      <nav aria-label="Prototype layouts"
        ><button
          aria-label="Previous layout"
          @click="cycle(-1)"
          >←</button
        ><b>{{ variant.key }} · {{ variant.name }}</b
        ><button
          aria-label="Next layout"
          @click="cycle(1)"
          >→</button
        ><button
          :aria-expanded="toolsOpen"
          @click="toolsOpen = !toolsOpen"
          >Simulation</button
        ></nav
      >
    </div>
  </main>
</template>
