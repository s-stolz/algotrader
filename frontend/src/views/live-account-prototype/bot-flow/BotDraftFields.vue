<script setup lang="ts">
import { NInput, NInputNumber, NCheckbox } from 'naive-ui';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import BaseTimePicker from '@/components/Common/BaseTimePicker.vue';
import { timeframeOptions } from '@/views/creation/creationOptions';
import type { Account, Bot } from '../accounts';
import BacktestRiskFields from '@/views/BacktestRiskFields.vue';
import { riskIssues } from '@/views/creation/setup/riskSettings';
import { applyStrategySources, strategySources } from './botRisk';
import {
  defaults,
  revisions,
  strategies,
  installedVersion,
  strategyLabel,
} from './review';

defineProps<{ accounts: Account[]; step: number }>();
const draft = defineModel<Bot>({ required: true });
const accountIndex = defineModel<number>('accountIndex', { required: true });
const options = (values: string[]) =>
  values.map((value) => ({ label: value, value }));
function changeAccount(index: number) {
  accountIndex.value = index;
  draft.value.symbol = '';
}
function chooseStrategy(name: string) {
  const previous = draft.value.strategy;
  draft.value.strategy = name;
  draft.value.version = installedVersion;
  draft.value.revision = revisions[name];
  applyStrategySources(draft.value.execution, name);
  if (previous !== name && previous !== revisions[name].split(' · ')[0])
    draft.value.parameters = defaults(name);
}
</script>
<template>
  <div class="bot-fields">
    <template v-if="step === 0">
      <label class="bot-wide"
        >Bot name<n-input
          v-model:value="draft.name"
          placeholder="Name this Bot"
          :input-props="{ 'aria-label': 'Bot name' }"
      /></label>
      <label
        >Trading Account<BaseSelect
          :value="accountIndex"
          :input-props="{ 'aria-label': 'Trading Account' }"
          :options="
            accounts.map((a, i) => ({
              label: a.identity + ' · ' + a.mode,
              value: i,
            }))
          "
          @update:value="changeAccount"
      /></label>
      <label
        >Broker instrument<BaseSelect
          :value="draft.symbol || null"
          @update:value="draft.symbol = $event"
          filterable
          placeholder="Choose on this account"
          :input-props="{ 'aria-label': 'Broker instrument' }"
          :options="options(accounts[accountIndex].instruments)"
      /></label>
      <label
        >Strategy<BaseSelect
          aria-label="Strategy"
          :value="
            revisions[draft.strategy] === draft.revision ? draft.strategy : null
          "
          placeholder="Choose strategy"
          :input-props="{ 'aria-label': 'Strategy' }"
          :options="
            strategies.map((value) => ({
              value,
              label: strategyLabel(value, installedVersion),
            }))
          "
          @update:value="chooseStrategy"
      /></label>
      <label
        >Timeframe<BaseSelect
          v-model:value="draft.timeframe"
          :input-props="{ 'aria-label': 'Timeframe' }"
          :options="timeframeOptions"
      /></label>
    </template>
    <template v-else-if="step === 1">
      <p v-if="!draft.parameters.length"
        >This strategy has no configurable parameters.</p
      >
      <label
        v-for="p in draft.parameters"
        :key="p.label"
      >
        <template v-if="p.kind === 'boolean'"
          ><n-checkbox
            :checked="p.value === 'true'"
            @update:checked="p.value = String($event)"
            >{{ p.label }}</n-checkbox
          ></template
        >
        <template v-else
          >{{ p.label }}
          <n-input-number
            v-if="p.kind === 'number'"
            :value="p.value === '' ? null : Number(p.value)"
            :input-props="{ 'aria-label': p.label }"
            @update:value="p.value = $event == null ? '' : String($event)"
          />
          <BaseTimePicker
            v-else-if="p.kind === 'time'"
            :formatted-value="p.value || null"
            format="HH:mm"
            value-format="HH:mm"
            :input-props="{ 'aria-label': p.label }"
            @update:formatted-value="p.value = $event ?? ''"
          />
          <n-input
            v-else
            v-model:value="p.value"
            :input-props="{ 'aria-label': p.label }"
          />
        </template>
      </label>
    </template>
    <BacktestRiskFields
      v-else
      class="bot-wide"
      v-model="draft.execution"
      :strategy="strategySources(draft.strategy)"
      :errors="riskIssues(draft.execution, strategySources(draft.strategy))"
    />
  </div>
</template>
