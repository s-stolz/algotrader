<script setup lang="ts">
import BacktestFieldHelp from './BacktestFieldHelp.vue';
import { NInputNumber } from 'naive-ui';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import type { BacktestExecutionPayload } from '@/types/backtest/requests';
const execution = defineModel<BacktestExecutionPayload>('execution', {
  required: true,
});
defineProps<{ errors: Record<string, string> }>();
const emit = defineEmits<{ change: [field: string] }>();
</script>
<template>
  <div
    class="field"
    data-setup-field="spread"
    >Spread (price units)
    <n-input-number
      v-model:value="execution.spread"
      :min="0"
      :input-props="{ 'aria-label': 'Spread (price units)' }"
      :status="errors.spread ? 'error' : undefined"
      @update:value="emit('change', 'spread')"
    />
    <small
      v-if="errors.spread"
      role="alert"
      >{{ errors.spread }}</small
    >
  </div>
  <div
    v-if="execution.spread"
    class="field"
    data-setup-field="candle_quote"
    ><span class="field-label"
      >Candle quote
      <BacktestFieldHelp label="candle quote">
        <p
          >The candle quote identifies whether the recorded prices are bid
          prices, ask prices, or the midpoint between them.</p
        >
        <p
          >Buys use the ask and sells use the bid. The spread is the difference
          between them. With midpoint candles at 100 and a spread of 0.10, the
          ask is 100.05 and the bid is 99.95.</p
        >
        <p
          >A long position’s stop is checked against the bid. A short position’s
          stop is checked against the ask.</p
        >
      </BacktestFieldHelp>
    </span>
    <BaseSelect
      v-model:value="execution.candle_quote"
      aria-label="Candle quote"
      :clearable="false"
      :options="[
        { label: 'Bid', value: 'bid' },
        { label: 'Ask', value: 'ask' },
        { label: 'Mid', value: 'mid' },
      ]"
      @update:value="emit('change', 'candle_quote')"
    />
  </div>
</template>
<style scoped>
.field {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
  font-size: var(--design-text-secondary);
}
.field-label {
  display: flex;
  align-items: center;
  gap: 6px;
}
small {
  line-height: 1.5;
}
</style>
