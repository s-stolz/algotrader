<script setup lang="ts">
import { computed } from 'vue';
import { NInput, NInputNumber } from 'naive-ui';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import BaseTimePicker from '@/components/Common/BaseTimePicker.vue';
import BacktestRiskFields from '@/views/BacktestRiskFields.vue';
import { timeframeOptions } from '@/views/creation/creationOptions';
import {
  defaults,
  choiceValues,
  parameterOptions,
} from '@/views/creation/creationParameters';
import { riskIssues } from '@/views/creation/setup/riskSettings';
import {
  effectiveProtection,
  reconcileStrategySizing,
} from '@/views/creation/setup/strategySources';
import TradingRules from './TradingRules.vue';
import {
  accountKey,
  activeParameter,
  initialRisk,
  identity,
  parameterLabel,
  type Draft,
  type Catalog,
  type Instrument,
} from './botConfiguration';
const props = defineProps<{
  catalog: Catalog;
  instruments: Instrument[];
  step: number;
}>();
const draft = defineModel<Draft>({ required: true });
function chooseAccount(key: string) {
  draft.value.account = props.catalog.accounts.find(
    (a) => accountKey(a) === key,
  )!;
  draft.value.instrument_id = '';
}
function chooseStrategy(id: string) {
  const strategy = props.catalog.strategies.find((s) => s.strategy_id === id)!;
  if (strategy === draft.value.strategy) return;
  draft.value.strategy = strategy;
  draft.value.parameters = defaults(strategy);
  const risk = draft.value.risk;
  reconcileStrategySizing(risk, strategy);
  for (const key of ['stop_loss', 'take_profit'] as const)
    risk[key] =
      strategy.strategy_id === 'rsi_momentum'
        ? initialRisk(strategy)[key]
        : (effectiveProtection(risk, key, strategy) ?? risk[key]);
}
const fields = computed(
  () =>
    draft.value.strategy?.parameters
      .filter((p) => activeParameter(draft.value, p))
      .map((p) => ({
        ...p,
        label: parameterLabel(p.name, draft.value.strategy!.strategy_id, p),
      })) ?? [],
);
</script>
<template>
  <div class="bot-fields">
    <template v-if="step === 0">
      <label class="bot-wide"
        >Bot name<n-input
          v-model:value="draft.name"
          :maxlength="128"
          placeholder="Name this Bot"
          :input-props="{ 'aria-label': 'Bot name' }"
      /></label>
      <label
        >Trading Account<BaseSelect
          :value="accountKey(draft.account)"
          :input-props="{ 'aria-label': 'Trading Account' }"
          :options="
            catalog.accounts.map((a) => ({
              label: identity(a) + ' · ' + a.mode,
              value: accountKey(a),
            }))
          "
          @update:value="chooseAccount"
      /></label>
      <label
        >Broker instrument<BaseSelect
          :value="draft.instrument_id || null"
          @update:value="draft.instrument_id = $event"
          filterable
          placeholder="Choose on this account"
          :input-props="{ 'aria-label': 'Broker instrument' }"
          :options="instruments.map((i) => ({ label: i.symbol, value: i.id }))"
          :fallback-option="false"
      /></label>
      <label
        >Strategy<BaseSelect
          :value="draft.strategy?.strategy_id ?? null"
          placeholder="Choose strategy"
          :input-props="{ 'aria-label': 'Strategy' }"
          :options="
            catalog.strategies.map((s) => ({
              value: s.strategy_id,
              label: s.display_name + ' · v' + s.strategy_version,
            }))
          "
          @update:value="chooseStrategy"
      /></label>
      <p
        v-if="!draft.strategy"
        class="flow-hint bot-wide"
      >
        <template v-if="draft.unavailable"
          >{{ draft.unavailable }} is unavailable.</template
        >
        Choose an installed strategy.
      </p>
      <label
        >Timeframe<BaseSelect
          v-model:value="draft.timeframe"
          :input-props="{ 'aria-label': 'Timeframe' }"
          :options="timeframeOptions"
      /></label>
    </template>
    <template v-else-if="step === 1">
      <p v-if="!fields.length">This strategy has no configurable parameters.</p>
      <label
        v-for="p in fields"
        :key="p.name"
        >{{ p.label }}
        <BaseSelect
          v-if="p.type === 'bool' || p.choices"
          :value="choiceValues(p).indexOf(draft.parameters[p.name])"
          :options="parameterOptions(p)"
          :input-props="{ 'aria-label': p.label }"
          @update:value="draft.parameters[p.name] = choiceValues(p)[$event]"
        />
        <n-input-number
          v-else-if="p.type === 'int' || p.type === 'float'"
          :value="draft.parameters[p.name] as number | null"
          :input-props="{ 'aria-label': p.label }"
          @update:value="draft.parameters[p.name] = $event"
        />
        <BaseTimePicker
          v-else-if="p.input_format === 'time'"
          :formatted-value="draft.parameters[p.name] as string | null"
          format="HH:mm"
          value-format="HH:mm"
          @update:formatted-value="draft.parameters[p.name] = $event"
        />
        <n-input
          v-else
          :value="draft.parameters[p.name] as string | null"
          :input-props="{ 'aria-label': p.label }"
          :clearable="p.nullable"
          @update:value="draft.parameters[p.name] = $event"
          @clear="draft.parameters[p.name] = null"
        />
      </label>
    </template>
    <template v-else>
      <BacktestRiskFields
        class="bot-wide"
        v-model="draft.risk"
        :strategy="draft.strategy"
        :errors="riskIssues(draft.risk, draft.strategy)"
      />
      <TradingRules v-model="draft.rules" />
    </template>
  </div>
</template>
