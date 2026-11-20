<script setup lang="ts">
import { NInputNumber } from 'naive-ui';
import type { BacktestExecutionPayload } from '@/types/backtest/requests';
import BacktestCommissionFields from './BacktestCommissionFields.vue';
import BacktestSpreadFields from './BacktestSpreadFields.vue';
const execution = defineModel<BacktestExecutionPayload>('execution', {
  required: true,
});
defineProps<{ errors: Record<string, string> }>();
const emit = defineEmits<{ change: [field: string] }>();
</script>
<template>
  <div class="settings-grid">
    <BacktestCommissionFields
      v-model:execution="execution"
      :errors="errors"
      @change="emit('change', $event)"
    />
  </div>
  <div class="settings-grid">
    <div class="field-group">
      <BacktestSpreadFields
        v-model:execution="execution"
        :errors="errors"
        @change="emit('change', $event)"
      />
    </div>
    <label data-setup-field="slippage_bps">
      Slippage (bps)
      <n-input-number
        v-model:value="execution.slippage_bps"
        :min="0"
        :status="errors.slippage_bps ? 'error' : undefined"
        :input-props="{
          'aria-label': 'Slippage (bps)',
          'aria-invalid': !!errors.slippage_bps,
          'aria-describedby': errors.slippage_bps
            ? 'slippage_bps-error'
            : undefined,
        }"
        @update:value="emit('change', 'slippage_bps')"
      />
      <small
        v-if="errors.slippage_bps"
        id="slippage_bps-error"
        role="alert"
        >{{ errors.slippage_bps }}</small
      >
    </label>
  </div>
</template>
<style scoped>
.settings-grid {
  align-items: start;
}
</style>
