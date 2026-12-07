<script setup lang="ts">
import { computed, onMounted, ref, toRaw } from 'vue';
import { useRoute } from 'vue-router';
import { NButton, NModal, NCheckbox } from 'naive-ui';
import BaseStepModal from '@/components/Common/BaseStepModal.vue';
import { designCssProperties } from '@/design/cssProperties';
import BotDraftFields from './BotDraftFields.vue';
import type { Account, Bot } from '../accounts';
import type { BacktestRun } from '@/types/backtesterContracts';
import { useMarketsStore } from '@/stores/marketsStore';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useCurrentTimeframeStore } from '@/stores/currentTimeframeStore';
import { stop } from '../commands';
import {
  draftIssue,
  configurationRows,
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
const groups = ['Account', 'Strategy', 'Execution'];
const title = computed(
  () =>
    ({
      draft: draft.value.predecessor ? 'Create successor' : 'Create Bot',
      configuration: 'Saved configuration',
      start: 'Confirm Start',
      stop: 'Stop Bot',
      executions: 'Bot Executions',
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
function openDraft(value: Bot) {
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
function fromRun(run?: BacktestRun) {
  openDraft(runDraft(run));
}
function inspect(item: Bot, next: Screen) {
  selected.value = item;
  accountIndex.value = props.index;
  screen.value = next;
  notice.value = '';
  entryCommands.value = [];
  cancelEntries.value = true;
}
defineExpose({ fromChart, fromRun, inspect });
function successor() {
  const original = bot.value;
  draft.value = {
    ...structuredClone(toRaw(original)),
    name: original.name + ' copy',
    predecessor: original.name,
    source: 'Saved Bot · ' + original.name,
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
function save() {
  if (validation.value) return;
  const item = structuredClone(toRaw(draft.value));
  item.name = item.name.trim();
  account.value.bots.push(item);
  selected.value = account.value.bots[account.value.bots.length - 1];
  screen.value = 'configuration';
  notice.value = 'Saved · Stopped';
  if (accountIndex.value === props.index) emit('saved', accountIndex.value);
}
function startExecution() {
  if (block.value || bot.value.running) return;
  bot.value.running = true;
  bot.value.run++;
  bot.value.history.unshift(
    'Execution ' + bot.value.run + ' · Started · Waiting for a fresh signal',
  );
  screen.value = 'configuration';
  notice.value =
    'Execution ' + bot.value.run + ' started. Waiting for a fresh signal.';
}
function stopExecution() {
  if (!bot.value.running) return;
  entryCommands.value = cancelEntries.value
    ? entries.value.map((o) => o.id)
    : [];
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
    <p class="bot-source">{{ draft.source }}</p>
    <BotDraftFields
      v-model="draft"
      v-model:account-index="accountIndex"
      :accounts="accounts"
      :step="step"
    />
    <p v-if="draft.predecessor"
      >Saving creates a successor to {{ draft.predecessor }}. Its previous
      executions stay with that Bot.</p
    >
    <p
      v-if="validation && step === 2"
      class="flow-hint"
      role="status"
      >{{ validation }}</p
    >
    <template #footer
      ><div class="flow-foot">
        <n-button
          v-if="step > 0"
          @click="step--"
          >Back</n-button
        >
        <n-button
          v-if="step < 2"
          type="primary"
          @click="step++"
          >Continue</n-button
        >
        <n-button
          v-else
          type="primary"
          :disabled="!!validation"
          @click="save"
          >Save {{ draft.predecessor ? 'successor' : 'Bot' }}</n-button
        >
      </div></template
    >
  </BaseStepModal>
  <n-modal
    v-else-if="screen"
    :show="true"
    preset="card"
    class="bot-inspection"
    :style="designCssProperties"
    :title="title"
    :mask-closable="false"
    @update:show="screen = null"
  >
    <p class="bot-source"
      >{{ account.identity }} · {{ bot.name }} · {{ bot.symbol }} ·
      {{ bot.running ? 'Running' : 'Stopped' }}</p
    >
    <main class="flow-body">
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
      <ExecutionHistory
        v-if="screen === 'executions'"
        :bot="bot"
      />
      <template v-else-if="screen === 'stop'">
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
        <p
          v-if="screen === 'start'"
          class="flow-feedback"
          >Start execution {{ bot.run + 1 }} on {{ account.identity }}. Only
          fresh signals are eligible.</p
        >
        <dl class="flow-facts"
          ><template
            v-for="[k, v] in configurationRows(account, bot)"
            :key="k"
            ><dt>{{ k }}</dt
            ><dd>{{ v }}</dd></template
          ></dl
        >
        <p v-if="bot.predecessor">Successor to {{ bot.predecessor }}</p>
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
          <n-button @click="successor">Create successor</n-button>
          <n-button
            v-if="bot.run"
            @click="screen = 'executions'"
            >Execution history</n-button
          >
          <n-button
            type="primary"
            :disabled="!bot.running && !!block"
            @click="
              screen = bot.running ? 'stop' : 'start';
              cancelEntries = true;
            "
            >{{ bot.running ? 'Stop Bot' : 'Start Bot' }}</n-button
          >
        </template>
        <template v-else
          ><n-button @click="screen = 'configuration'"
            >Back to configuration</n-button
          >
          <n-button
            v-if="screen === 'start'"
            type="primary"
            :disabled="!!block"
            @click="startExecution"
            >Confirm Start</n-button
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
  </n-modal>
</template>
