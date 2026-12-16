<script setup lang="ts">
import { computed } from 'vue';
import {
  identity,
  parameterLabel,
  type Bot,
  type Account,
} from './botConfiguration';
import { rulesFromRun, rulesRows } from './tradingRules';
import { riskRows } from './botRisk';
import type { StrategyCatalogEntry } from '@/types/backtest/requests';
const props = defineProps<{
  bot: Bot;
  account: Account;
  strategy?: StrategyCatalogEntry;
}>();
const rows = computed(() => {
  const c = props.bot.configuration;
  const e = c.execution;
  const rules = rulesFromRun(e);
  return [
    ['Bot', props.bot.name],
    ['Trading Account', identity(props.account) + ' · ' + props.account.mode],
    ['Instrument', c.symbol],
    ['Timeframe', c.timeframe],
    ...Object.entries(c.inputs ?? {}).map(([asset, input]) => [
      'Broker Market ' + input.market_id,
      asset + ' · ' + input.timeframe,
    ]),
    ...(c.additional_inputs?.length && !Object.keys(c.inputs ?? {}).length
      ? [['Additional inputs', c.additional_inputs.join(', ')]]
      : []),
    ['Strategy', c.display_name + ' · v' + c.strategy_version],
    ...Object.entries(c.parameters).map(([key, value]) => [
      c.parameter_labels?.[key] ??
        parameterLabel(
          key,
          c.strategy_id,
          props.strategy?.parameters.find((p) => p.name === key),
        ),
      String(value),
    ]),
    ...riskRows(e),
    ...(props.bot.start_restriction
      ? [['Start blocked', props.bot.start_restriction]]
      : []),
    ...rulesRows(rules),
  ];
});
</script>
<template>
  <dl class="flow-facts"
    ><template
      v-for="([label, value], index) in rows"
      :key="index"
      ><dt>{{ label }}</dt
      ><dd>{{ value }}</dd></template
    ></dl
  >
</template>
