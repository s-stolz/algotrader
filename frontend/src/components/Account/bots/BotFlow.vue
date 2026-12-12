<script setup lang="ts">
import { ref, watch, computed } from 'vue';
import { NButton } from 'naive-ui';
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
const chart = useMarketsStore().all.find(
  (m) => m.symbol_id === market.symbol_id,
);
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
const instruments = ref<Instrument[]>([]);
const review = ref<Bot>();
const error = ref('');
const saving = ref(false);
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
    if (field.purpose && d.risk[field.purpose].mode !== 'strategy') continue;
    const issue = parameterIssue(field, d.parameters[field.name]);
    if (issue) return (field.display_name ?? field.name) + ' · ' + issue;
  }
  return (
    rulesIssue(d.rules) ??
    Object.values(riskIssues(d.risk, d.strategy))[0] ??
    ''
  );
}
watch(step, async (next, _, cleanup) => {
  review.value = undefined;
  error.value = '';
  if (next !== 3) return;
  error.value = problem();
  if (error.value) return;
  let current = true;
  cleanup(() => (current = false));
  try {
    const result = await botRequest<Bot>(
      key.value + '/preview',
      submission(draft.value),
    );
    if (current) review.value = result;
  } catch (e) {
    if (current) error.value = (e as Error).message;
  }
});
async function save() {
  if (!review.value || saving.value) return;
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
    <BotConfigurationSummary
      v-else-if="review"
      :account="draft.account"
      :bot="review"
      :strategy="draft.strategy"
    />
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
        v-if="step === 3"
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
          :disabled="!review"
          :loading="saving"
          @click="save"
          >Create Bot</n-button
        >
      </div></template
    >
  </BaseStepModal>
</template>
