<script setup lang="ts">
import { computed, onMounted, ref, toRaw } from 'vue';
import { useRoute } from 'vue-router';
import { NButton, NCheckbox } from 'naive-ui';
import BaseStepModal from '@/components/Common/BaseStepModal.vue';
import BotConfigurationSummary from './BotConfigurationSummary.vue';
import BotDraftFields from './BotDraftFields.vue';
import type { Account, Bot } from '../accounts';
import type { BacktestRun } from '@/types/backtesterContracts';
import { useMarketsStore } from '@/stores/marketsStore';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useCurrentTimeframeStore } from '@/stores/currentTimeframeStore';
import { fetchStrategyCatalog } from '@/api/backtesterClient';
import { catalog } from './strategyCatalog';
import { newExecution } from './executions';
import { stop } from '../commands';
import {
  draftIssue,
  chartDraft,
  runDraft,
  startReason,
  type Screen,
} from './review';
import ExecutionHistory from './ExecutionHistory.vue';
import './flow.css';

const props = defineProps<{
  accounts: Account[];
  index: number;
  outcome: string;
}>();
const emit = defineEmits<{ saved: [index: number] }>();
const route = useRoute();
const markets = useMarketsStore();
const market = useCurrentMarketStore(),
  chartTime = useCurrentTimeframeStore();
const startRequested = ref(false);
const screen = ref<Screen | null>(null),
  accountIndex = ref(0),
  step = ref(0);
const selected = ref<Bot | null>(null),
  draft = ref<Bot>(chartDraft('', 'M15'));
const cancelEntries = ref(true),
  notice = ref('');
const account = computed(() => props.accounts[accountIndex.value]);
const bot = computed(() =>
  screen.value === 'draft' ? draft.value : (selected.value ?? draft.value),
);
const isDraft = computed(() => screen.value === 'draft');
const block = computed(() => startReason(account.value, bot.value));
const groups = ['Setup', 'Parameters', 'Execution', 'Review'];
const title = computed(
  () =>
    ({
      draft: 'Create Bot',
      configuration: startRequested.value
        ? 'Confirm Start'
        : 'Bot configuration',
      stop: 'Stop Bot',
    })[screen.value ?? 'draft'],
);
const managed = computed(() =>
  account.value.positions.filter((p) => p.manager === bot.value.name),
);
const entries = computed(() =>
  account.value.orders.filter((p) => p.manager === bot.value.name),
);
const entryCommands = ref<string[]>([]);
const results = computed(() =>
  account.value.commands.filter((c) => entryCommands.value.includes(c.id)),
);
const validation = computed(() => draftIssue(draft.value, account.value));
let openRequest = 0;
function openDraft(value: Bot) {
  openRequest++;
  accountIndex.value = props.index;
  draft.value = value;
  step.value = 0;
  screen.value = 'draft';
  notice.value = '';
  entryCommands.value = [];
}
function fromChart() {
  const viewed = props.accounts[props.index];
  const chartMarket = markets.all.find((m) => m.symbol_id === market.symbol_id);
  const draft = chartDraft('', chartTime.value);
  if (market.symbol)
    draft.source = 'Chart · ' + market.symbol + ' · ' + chartTime.value;
  if (
    chartMarket?.source_type === 'broker' &&
    chartMarket.broker_environment === viewed.environment
  ) {
    // The preview adds the chart instrument to the matching simulated account.
    const symbol =
      viewed.instruments.find(
        (s) => s.replace('/', '') === chartMarket.symbol.replace('/', ''),
      ) ?? chartMarket.symbol;
    if (!viewed.instruments.includes(symbol)) viewed.instruments.push(symbol);
    draft.symbol = symbol;
  } else if (market.source_type === 'custom' && market.symbol) {
    draft.source += ' · Historical only';
  }
  openDraft(draft);
}
async function fromRun(run?: BacktestRun, backtestName?: string) {
  if (!run) return openDraft(runDraft());
  const request = ++openRequest;
  const index = props.index;
  const [installed] = await Promise.all([
    fetchStrategyCatalog().catch(() => null),
    markets.all.length ? Promise.resolve() : markets.fetch(),
  ]);
  if (request !== openRequest || props.index !== index) return;
  if (installed) catalog.value = installed;
  const draft = runDraft(run, backtestName);
  const account = props.accounts[index];
  const [symbol] = run.request.symbols;
  const market = markets.all.find((m) =>
    run.request.instrument
      ? m.symbol_id === run.request.instrument.symbol_id
      : m.symbol === symbol && m.exchange === run.request.exchange,
  );
  if (
    run.request.symbols.length === 1 &&
    market?.source_type === 'broker' &&
    market.broker_environment === account.environment
  ) {
    draft.symbol =
      account.instruments.find(
        (s) => s.replace('/', '') === market.symbol.replace('/', ''),
      ) ?? market.symbol;
    if (!account.instruments.includes(draft.symbol))
      account.instruments.push(draft.symbol);
  }
  openDraft(draft);
}
function inspect(item: Bot, next: 'configuration' | 'start' | 'stop') {
  openRequest++;
  selected.value = item;
  accountIndex.value = props.index;
  startRequested.value = next === 'start';
  screen.value = next === 'start' ? 'configuration' : next;
  notice.value = '';
  entryCommands.value = [];
  cancelEntries.value = true;
}
defineExpose({ fromChart, fromRun, inspect });
function copyConfiguration() {
  const original = bot.value;
  draft.value = {
    ...structuredClone(toRaw(original)),
    name: original.name + ' copy',
    predecessor: original.name,
    source: '',
    running: false,
    waiting: false,
    run: 0,
    history: [],
  };
  screen.value = 'draft';
  step.value = 0;
  notice.value = '';
  entryCommands.value = [];
}
function createBot() {
  if (!isDraft.value || step.value !== groups.length - 1 || validation.value)
    return;
  const item = structuredClone(toRaw(draft.value));
  item.name = item.name.trim();
  account.value.bots.push(item);
  screen.value = null;
  emit('saved', accountIndex.value);
}
function startExecution() {
  if (block.value || bot.value.running) return;
  bot.value.running = true;
  bot.value.run++;
  bot.value.history.unshift(newExecution(bot.value.run));
  screen.value = null;
}
function stopExecution() {
  if (!bot.value.running) return;
  entryCommands.value = cancelEntries.value
    ? entries.value.map((o) => o.id)
    : [];
  startRequested.value = false;
  stop(account.value, bot.value, cancelEntries.value, props.outcome);
  screen.value = 'configuration';
  notice.value = 'Execution ' + bot.value.run + ' stopped.';
}
onMounted(() => {
  if (route.query.create === 'chart') fromChart();
  if (route.query.create === 'sample') fromRun();
});
</script>
<template>
  <BaseStepModal
    v-if="isDraft"
    class="bot-setup"
    :show="true"
    :title="title"
    :steps="groups"
    v-model:step="step"
    @update:show="screen = null"
  >
    <p
      v-if="draft.source && step === 0"
      class="bot-source"
      >{{ draft.source }}</p
    >
    <BotDraftFields
      v-if="step < groups.length - 1"
      v-model="draft"
      v-model:account-index="accountIndex"
      :accounts="accounts"
      :step="step"
    />
    <template v-else>
      <BotConfigurationSummary
        :account="account"
        :bot="draft"
      />
    </template>
    <p
      v-if="validation && step >= 2"
      class="flow-hint"
      role="status"
      >{{ validation }}</p
    >
    <template #footer>
      <p
        v-if="step === groups.length - 1"
        class="bot-source"
        >Start this Bot separately from the Bot tab on
        {{ account.identity }}.</p
      >
      <div class="flow-foot">
        <n-button
          v-if="step > 0"
          @click="step--"
          >Back</n-button
        >
        <n-button
          v-if="step < groups.length - 1"
          type="primary"
          @click="step++"
          >{{ step === 2 ? 'Review configuration' : 'Continue' }}</n-button
        >
        <n-button
          v-else
          type="primary"
          :disabled="!!validation"
          @click="createBot"
          >Create Bot</n-button
        >
      </div>
    </template>
  </BaseStepModal>
  <BaseStepModal
    v-else-if="screen"
    :show="true"
    class="bot-inspection"
    :title="title"
    @update:show="screen = null"
  >
    <p
      v-if="screen === 'stop'"
      class="bot-source"
      >{{ account.identity }} · {{ bot.name }} · {{ bot.symbol }} ·
      {{ bot.running ? 'Running' : 'Stopped' }}</p
    >
    <main class="flow-body">
      <template v-if="screen === 'configuration'">
        <p
          v-if="notice"
          role="status"
          class="flow-feedback"
          >{{ notice }}</p
        >
        <p
          v-for="c in results"
          :key="c.id"
          role="status"
          >Cancel {{ c.id }} · {{ c.status }}</p
        >
      </template>
      <template v-if="screen === 'stop'">
        <h3>Execution {{ bot.run }}</h3>
        <p
          >{{ managed.length }} managed positions stay open with broker
          protections. Active strategy management ends.</p
        >
        <p
          v-for="p in managed"
          :key="p.id"
          >{{ p.id }} · {{ p.side }} {{ p.units }} {{ p.symbol }}</p
        >
        <template v-if="entries.length"
          ><p
            >{{ entries.length }} pending entries ·
            {{ entries.map((e) => e.id).join(', ') }}</p
          >
          <n-checkbox v-model:checked="cancelEntries"
            >Cancel this execution’s pending entries</n-checkbox
          >
          <p v-if="!cancelEntries"
            >Retained entries can fill after Stop under execution
            {{ bot.run }}.</p
          ></template
        >
        <p v-else>No pending entries for this execution.</p>
      </template>
      <template v-else>
        <ExecutionHistory
          v-if="!startRequested && bot.history.length"
          :runs="bot.history"
        />
        <BotConfigurationSummary
          :account="account"
          :bot="bot"
        />
        <p
          v-if="!bot.running && block"
          class="flow-hint"
          ><b>Start unavailable</b> · {{ block }}</p
        >
      </template>
    </main>
    <template #footer
      ><div class="flow-foot">
        <template v-if="screen === 'configuration'">
          <n-button
            v-if="index !== accountIndex"
            @click="
              emit('saved', accountIndex);
              screen = null;
            "
            >View Trading Account’s Bots</n-button
          >
          <n-button @click="copyConfiguration">Copy configuration</n-button>
          <n-button
            v-if="bot.running"
            type="primary"
            @click="
              screen = 'stop';
              cancelEntries = true;
            "
            >Stop Bot</n-button
          >
          <n-button
            v-else
            type="primary"
            :disabled="!!block"
            @click="startExecution"
            >Confirm Start</n-button
          >
        </template>
        <template v-else>
          <n-button @click="screen = 'configuration'"
            >Back to configuration</n-button
          >
          <n-button
            v-if="screen === 'stop'"
            type="primary"
            @click="stopExecution"
            >Confirm Stop</n-button
          >
        </template>
      </div></template
    >
  </BaseStepModal>
</template>
