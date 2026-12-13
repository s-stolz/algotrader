<script setup lang="ts">
import { ref, watch, computed } from 'vue';
import { NButton } from 'naive-ui';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { timeframeOptions } from '@/views/creation/creationOptions';
import BaseStepModal from '@/components/Common/BaseStepModal.vue';
import { useMarketsStore } from '@/stores/marketsStore';
import { useCurrentMarketStore } from '@/stores/currentMarketStore';
import { useCurrentTimeframeStore } from '@/stores/currentTimeframeStore';
import { parameterIssue } from '@/views/creation/creationParameters';
import { riskIssues } from '@/views/creation/setup/riskSettings';
import { rulesIssue } from './tradingRules';
import BotDraftFields from './BotDraftFields.vue';
import BotConfigurationSummary from './BotConfigurationSummary.vue';
import {
  accountKey,
  activeParameter,
  identity,
  botRequest,
  draftFrom,
  submission,
  type Bot,
  type Account,
  type Instrument,
  type Catalog,
} from './botConfiguration';
import { useModalStore } from '@/stores/modalStore';
import { draftFromRun, runSourceLabel } from './runDraft';
import './flow.css';
const props = defineProps<{
  account: Account;
  catalog: Catalog;
  original?: Bot;
}>();
const emit = defineEmits<{ close: []; saved: [Account, Bot] }>();
const market = useCurrentMarketStore();
const markets = useMarketsStore();
const chart = markets.all.find((m) => m.symbol_id === market.symbol_id);
const timeframe = useCurrentTimeframeStore().value;
const runSource = useModalStore().botRun;
const draft = ref(
  runSource
    ? draftFromRun(runSource, props.catalog, props.account)
    : draftFrom(
        props.account,
        props.catalog.strategies,
        timeframe,
        chart,
        props.original,
      ),
);
const source = runSource
  ? runSourceLabel(runSource)
  : props.original
    ? ''
    : [
        'Chart',
        market.symbol,
        timeframe,
        chart?.source_type === 'custom' ? 'Historical only' : '',
      ]
        .filter(Boolean)
        .join(' · ');
const step = ref(0);
const saving = ref(false);
watch([() => props.catalog.strategies, saving], ([strategies, pending]) => {
  if (pending) return;
  const selected = draft.value.strategy;
  if (
    !selected ||
    strategies.some(
      (s) =>
        s.strategy_id === selected.strategy_id &&
        s.strategy_version === selected.strategy_version,
    )
  )
    return;
  draft.value.unavailable =
    selected.display_name + ' · v' + selected.strategy_version;
  draft.value.strategy = undefined;
  draft.value.parameters = {};
  step.value = 0;
});
const instruments = ref<Instrument[]>([]);
const review = ref<Bot>();
const error = ref('');
const key = computed(() => accountKey(draft.value.account));
watch(
  key,
  async (path, _, cleanup) => {
    let current = true;
    cleanup(() => (current = false));
    instruments.value = [];
    error.value = '';
    try {
      const list = await botRequest<Instrument[]>(path + '/instruments');
      if (!current) return;
      instruments.value = list;
      if (!list.some((i) => i.id === draft.value.instrument_id))
        draft.value.instrument_id = '';
    } catch {
      if (current) error.value = 'Could not load broker instruments.';
    }
  },
  { immediate: true },
);
function problem() {
  const d = draft.value;
  if (
    !d.name.trim() ||
    !instruments.value.some((i) => i.id === d.instrument_id)
  )
    return 'Choose a name and broker instrument.';
  if (!d.strategy) return 'Choose an installed strategy version.';
  for (const field of d.strategy.parameters) {
    if (!activeParameter(d, field)) continue;
    const issue = parameterIssue(field, d.parameters[field.name]);
    if (issue) return (field.display_name ?? field.name) + ' · ' + issue;
  }
  return (
    rulesIssue(d.rules) ??
    Object.values(riskIssues(d.risk, d.strategy))[0] ??
    ''
  );
}
watch(
  () => [key.value, draft.value.instrument_id, draft.value.strategy],
  () => {
    draft.value.inputs = {};
  },
);
const intervals = timeframeOptions.filter(
  (o) => !['W1', 'MN1'].includes(String(o.value)),
);
const required = computed(() => review.value?.required_inputs ?? []);
function choices(asset: string) {
  const account = draft.value.account;
  return markets.all.filter(
    (m) =>
      m.symbol === asset &&
      m.source_type === 'broker' &&
      m.broker_provider === 'ctrader' &&
      m.broker_environment === account.environment &&
      m.broker_account_id === account.account_id &&
      Number.isSafeInteger(m.broker_symbol_id),
  );
}
function selectMarket(asset: string, id: number) {
  const market = choices(asset).find((m) => m.symbol_id === id)!;
  draft.value.inputs[asset] = {
    market_id: id,
    instrument_id: String(market.broker_symbol_id),
    timeframe: draft.value.inputs[asset]?.timeframe ?? draft.value.timeframe,
  };
}
const ready = computed(
  () =>
    review.value &&
    required.value.every((asset) => {
      const input = draft.value.inputs[asset];
      return (
        input &&
        choices(asset).some(
          (m) =>
            m.symbol_id === input.market_id &&
            String(m.broker_symbol_id) === input.instrument_id,
        )
      );
    }),
);
watch(step, async (next, _, cleanup) => {
  review.value = undefined;
  error.value = '';
  if (next !== 3) return;
  error.value = problem();
  if (error.value) return;
  let current = true;
  cleanup(() => (current = false));
  try {
    const result = await botRequest<Bot>(key.value + '/preview', {
      ...submission(draft.value),
      inputs: {},
    });
    if (current) {
      review.value = result;
      for (const asset of Object.keys(draft.value.inputs))
        if (!required.value.includes(asset)) delete draft.value.inputs[asset];
    }
  } catch (e) {
    if (current) error.value = (e as Error).message;
  }
});
async function save() {
  if (!ready.value || saving.value) return;
  saving.value = true;
  try {
    const saved = await botRequest<Bot>(key.value, submission(draft.value));
    emit('saved', draft.value.account, saved);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    saving.value = false;
  }
}
</script>
<template>
  <BaseStepModal
    class="bot-setup"
    :show="true"
    title="Create Bot"
    :steps="['Setup', 'Parameters', 'Execution', 'Review']"
    :step="step"
    @update:step="!saving && (step = $event)"
    @update:show="!saving && emit('close')"
  >
    <p
      v-if="source && step === 0"
      class="bot-source"
      >{{ source }}</p
    >
    <BotDraftFields
      v-if="step < 3"
      v-model="draft"
      :catalog="catalog"
      :instruments="instruments"
      :step="step"
    />
    <template v-else-if="review">
      <div
        v-if="required.length"
        class="bot-fields"
      >
        <strong class="bot-wide">Additional inputs</strong>
        <template
          v-for="asset in required"
          :key="asset"
        >
          <label
            >{{ asset }} Broker Market
            <BaseSelect
              :value="draft.inputs[asset]?.market_id ?? null"
              :fallback-option="false"
              :input-props="{ 'aria-label': asset + ' Broker Market' }"
              :options="
                choices(asset).map((m) => ({
                  label: m.symbol + ' · ' + m.exchange + ' · ' + m.symbol_id,
                  value: m.symbol_id,
                }))
              "
              placeholder="Choose on this account"
              @update:value="selectMarket(asset, $event)"
            />
          </label>
          <label
            >{{ asset }} timeframe
            <BaseSelect
              :disabled="!draft.inputs[asset]"
              :value="draft.inputs[asset]?.timeframe ?? draft.timeframe"
              :input-props="{ 'aria-label': asset + ' timeframe' }"
              :options="intervals"
              @update:value="draft.inputs[asset].timeframe = $event"
            />
          </label>
          <p
            v-if="!choices(asset).length"
            class="flow-hint bot-wide"
            >Add {{ asset }} as a Broker Market on this account.</p
          >
        </template>
      </div>
      <BotConfigurationSummary
        :account="draft.account"
        :bot="{
          ...review,
          configuration: { ...review.configuration, inputs: draft.inputs },
        }"
        :strategy="draft.strategy"
      />
    </template>
    <p
      v-else-if="!error"
      role="status"
      >Checking configuration…</p
    >
    <p
      v-if="error"
      class="flow-hint"
      role="alert"
      >{{ error }}</p
    >
    <template #footer>
      <p
        v-if="step === 3 && !review?.start_restriction"
        class="bot-source"
        >Start this Bot separately from the Bot tab on
        {{ identity(draft.account) }}.</p
      >
      <div class="flow-foot">
        <n-button
          v-if="step > 0"
          :disabled="saving"
          @click="step--"
          >Back</n-button
        >
        <n-button
          v-if="step < 3"
          type="primary"
          @click="step++"
          >{{ step === 2 ? 'Review configuration' : 'Continue' }}</n-button
        >
        <n-button
          v-else
          type="primary"
          :disabled="!ready"
          :loading="saving"
          @click="save"
          >Create Bot</n-button
        >
      </div></template
    >
  </BaseStepModal>
</template>
