<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, toRaw, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { NButton } from 'naive-ui';
import type { Account, Bot } from '../accounts';
import type { BacktestRun } from '@/types/backtesterContracts';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useCurrentTimeframeStore } from '@/stores/currentTimeframeStore';
import { stop } from '../commands';
import {
  draftIssue,
  configurationRows,
  chartDraft,
  runDraft,
  revisions,
  defaults,
  strategies,
  symbols,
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
const router = useRouter(),
  route = useRoute();
const layouts = ['sheet', 'steps', 'side'];
const names = ['Review sheet', 'Guided setup', 'Chart inspector'];
const layout = computed(() =>
  layouts.includes(String(route.query.variant))
    ? String(route.query.variant)
    : 'sheet',
);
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
const groups = ['Trading Account', 'Strategy', 'Execution settings'];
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
function groupVisible(i: number) {
  return layout.value !== 'steps' || step.value === i;
}
function openDraft(value: Bot) {
  accountIndex.value = props.index;
  draft.value = value;
  step.value = 0;
  screen.value = 'draft';
  notice.value = '';
  entryCommands.value = [];
}
function fromChart() {
  const matched = symbols.find(
    (s) => s.replace('/', '') === market.symbol?.replace('/', ''),
  );
  const d = chartDraft(
    market.source_type === 'broker' ? (matched ?? '') : '',
    chartTime.value,
  );
  d.source = market.symbol
    ? 'Chart · ' + market.symbol + ' · ' + chartTime.value
    : 'Chart';
  openDraft(d);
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
function changeAccount(event: Event) {
  accountIndex.value = Number((event.target as HTMLSelectElement).value);
  draft.value.symbol = '';
}
function chooseStrategy(event: Event) {
  const name = (event.target as HTMLSelectElement).value;
  const previous = draft.value.strategy;
  draft.value.strategy = name;
  draft.value.version = 2;
  draft.value.revision = revisions[name];
  if (previous !== name && previous !== revisions[name].split(' · ')[0])
    draft.value.parameters = defaults(name);
}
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
function switchLayout(delta: number) {
  const index =
    (layouts.indexOf(layout.value) + delta + layouts.length) % layouts.length;
  void router.replace({ query: { ...route.query, variant: layouts[index] } });
}
function hotkey(e: KeyboardEvent) {
  if (
    e.defaultPrevented ||
    (e.target as HTMLElement)?.closest(
      'input,textarea,select,[contenteditable=true],[role=menubar]',
    )
  )
    return;
  if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
    e.preventDefault();
    switchLayout(e.key === 'ArrowRight' ? 1 : -1);
  }
}
const dialog = ref<HTMLDialogElement | null>(null);
watch(
  screen,
  (value) => {
    if (value && !dialog.value?.open) dialog.value?.showModal();
    else if (!value) dialog.value?.close();
  },
  { flush: 'post' },
);
onMounted(() => {
  window.addEventListener('keydown', hotkey);
  if (route.query.create === 'chart') fromChart();
  if (route.query.create === 'sample') fromRun();
});
onUnmounted(() => window.removeEventListener('keydown', hotkey));
</script>
<template>
  <div
    v-if="!screen"
    class="flow-switch"
  >
    <button
      aria-label="Previous layout"
      @click="switchLayout(-1)"
      >‹</button
    >
    <span>Prototype · {{ names[layouts.indexOf(layout)] }}</span>
    <button
      aria-label="Next layout"
      @click="switchLayout(1)"
      >›</button
    >
  </div>
  <dialog
    ref="dialog"
    class="flow-dialog"
    :class="'flow-' + layout"
    aria-labelledby="flow-title"
    @cancel="screen = null"
  >
    <template v-if="screen">
      <header class="flow-head"
        ><div class="flow-kicker">{{
          isDraft ? draft.source : account.identity
        }}</div>
        <div class="flow-line"
          ><h2 id="flow-title">{{ title }}</h2
          ><button
            aria-label="Close review"
            @click="screen = null"
            >×</button
          ></div
        >
        <p v-if="!isDraft"
          >{{ bot.name }} · {{ bot.symbol }} ·
          {{ bot.running ? 'Running' : 'Stopped' }}</p
        >
      </header>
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
        <template v-if="isDraft">
          <div
            v-if="layout === 'steps'"
            class="flow-steps"
            ><button
              v-for="(g, i) in groups"
              :key="g"
              :aria-current="step === i ? 'step' : undefined"
              @click="step = i"
              >{{ i + 1 }} · {{ g }}</button
            ></div
          >
          <div class="flow-form">
            <fieldset v-if="groupVisible(0)"
              ><legend>Trading Account</legend>
              <label
                >Bot name<input
                  v-model="draft.name"
                  placeholder="Name this Bot"
              /></label>
              <label
                >Trading Account<select
                  :value="accountIndex"
                  @change="changeAccount"
                  ><option
                    v-for="(a, i) in accounts"
                    :key="a.identity"
                    :value="i"
                    >{{ a.identity }} · {{ a.mode }}</option
                  ></select
                ></label
              >
              <label
                >Broker instrument<select v-model="draft.symbol"
                  ><option
                    disabled
                    value=""
                    >Choose on this account</option
                  ><option
                    v-for="s in symbols"
                    :key="s"
                    >{{ s }}</option
                  ></select
                ></label
              >
            </fieldset>
            <fieldset v-if="groupVisible(1)"
              ><legend>Strategy</legend>
              <label
                >Installed strategy<select
                  :value="
                    revisions[draft.strategy] === draft.revision
                      ? draft.strategy
                      : ''
                  "
                  @change="chooseStrategy"
                >
                  <option
                    disabled
                    value=""
                    >Choose installed revision</option
                  ><option
                    v-for="s in strategies"
                    :key="s"
                    >{{ s }}</option
                  ></select
                ></label
              >
              <p>Revision · {{ draft.revision }}</p>
              <label>Timeframe<input v-model="draft.timeframe" /></label>
              <label
                v-for="p in draft.parameters"
                :key="p.label"
                >{{ p.label }}<input v-model="p.value"
              /></label>
            </fieldset>
            <fieldset v-if="groupVisible(2)"
              ><legend>Execution settings</legend>
              <label>Sizing<input v-model="draft.sizing" /></label
              ><label>Protections<input v-model="draft.protection" /></label>
            </fieldset>
          </div>
          <p v-if="draft.predecessor"
            >Saving creates a successor to {{ draft.predecessor }}. Its previous
            executions stay with that Bot.</p
          >
          <p
            v-if="validation && (layout !== 'steps' || step === 2)"
            class="flow-hint"
            >{{ validation }}</p
          >
        </template>
        <ExecutionHistory
          v-else-if="screen === 'executions'"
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
            <label class="flow-check"
              ><input
                type="checkbox"
                v-model="cancelEntries"
              />Cancel this execution’s pending entries</label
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
      <footer class="flow-foot">
        <template v-if="isDraft">
          <n-button
            v-if="layout === 'steps' && step > 0"
            @click="step--"
            >Back</n-button
          >
          <n-button
            v-if="layout === 'steps' && step < 2"
            type="primary"
            @click="step++"
            >Continue</n-button
          >
          <n-button
            v-else
            :disabled="!!validation"
            type="primary"
            @click="save"
            >Save {{ draft.predecessor ? 'successor' : 'Bot' }}</n-button
          >
        </template>
        <template v-else-if="screen === 'configuration'">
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
      </footer>
      <div class="flow-compare"
        ><button
          aria-label="Previous layout"
          @click="switchLayout(-1)"
          >‹</button
        >Prototype · {{ names[layouts.indexOf(layout)]
        }}<button
          aria-label="Next layout"
          @click="switchLayout(1)"
          >›</button
        ></div
      >
    </template>
  </dialog>
</template>
