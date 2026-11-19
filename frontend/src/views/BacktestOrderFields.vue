<script setup lang="ts">
import { computed } from 'vue';
import BacktestFieldHelp from './BacktestFieldHelp.vue';
import { NInputNumber } from 'naive-ui';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import type { BacktestExecutionPayload } from '@/types/backtest/requests';
const execution = defineModel<BacktestExecutionPayload>('execution', {
  required: true,
});
defineProps<{ errors: Record<string, string> }>();
const emit = defineEmits<{ change: [field: string] }>();
const policy = computed({
  get: () =>
    execution.value.intrabar_execution_policy ??
    (execution.value.intrabar_exit_policy === 'take_profit_first'
      ? 'optimistic'
      : execution.value.intrabar_exit_policy === 'error'
        ? 'error'
        : 'conservative'),
  set: (value: 'conservative' | 'optimistic' | 'error') => {
    execution.value.intrabar_execution_policy = value;
    emit('change', 'intrabar_execution_policy');
  },
});
</script>
<template>
  <div
    v-if="execution.spread"
    class="field"
    data-setup-field="candle_quote"
    ><span class="field-label"
      >Candle quote
      <BacktestFieldHelp label="candle quote">
        <p>Choose the price your candles record: bid, ask, or midpoint.</p>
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
  <template v-if="execution.execution_mode === 'orders'">
    <div
      class="field"
      data-setup-field="max_position_quantity"
      ><span class="field-label"
        >Maximum position quantity
        <BacktestFieldHelp label="maximum position quantity">
          <p
            >Optional cap on the absolute net position, using the same quantity
            units as the strategy. Leave empty for unlimited exposure.</p
          >
          <p
            >This does not set each order's quantity. An order that would exceed
            the cap is cancelled rather than resized. Reducing exposure remains
            allowed.</p
          >
        </BacktestFieldHelp>
      </span>
      <n-input-number
        v-model:value="execution.max_position_quantity"
        placeholder="Unlimited"
        :input-props="{ 'aria-label': 'Maximum position quantity' }"
        :status="errors.max_position_quantity ? 'error' : undefined"
        @update:value="emit('change', 'max_position_quantity')"
      />
      <small
        v-if="errors.max_position_quantity"
        role="alert"
        >{{ errors.max_position_quantity }}</small
      >
    </div>
    <div
      class="field"
      data-setup-field="intrabar_execution_policy"
      ><span class="field-label"
        >Intrabar execution policy
        <BacktestFieldHelp label="intrabar execution policy">
          <p
            >A minute candle can touch an entry, stop loss and take profit
            without revealing which came first. The backtester compares
            open–high–low–close and open–low–high–close paths.</p
          >
          <p
            ><strong>Conservative:</strong> Choose the path with lower equity at
            the minute close.</p
          >
          <p
            ><strong>Optimistic:</strong> Choose the path with higher equity at
            the minute close.</p
          >
          <p
            ><strong>Error:</strong> Fail the run if the paths produce different
            execution outcomes.</p
          >
          <p
            >Exits can only execute after entry. Opening gaps are processed
            first; trading costs still apply. These are OHLC path assumptions,
            not the actual tick sequence.</p
          >
        </BacktestFieldHelp>
      </span>
      <BaseSelect
        v-model:value="policy"
        aria-label="Intrabar execution policy"
        :options="[
          { label: 'Conservative', value: 'conservative' },
          { label: 'Optimistic', value: 'optimistic' },
          { label: 'Error', value: 'error' },
        ]"
      />
    </div>
  </template>
</template>
<style scoped>
.field {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.field {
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
