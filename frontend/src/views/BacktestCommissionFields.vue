<script setup lang="ts">
import { computed, useId } from 'vue';
import { NInputNumber } from 'naive-ui';
import BacktestFieldHelp from './BacktestFieldHelp.vue';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import type { BacktestExecutionPayload } from '@/types/backtest/requests';
const execution = defineModel<BacktestExecutionPayload>('execution', {
  required: true,
});
defineProps<{ errors: Record<string, string> }>();
const emit = defineEmits<{ change: [field: string] }>();
const fieldId = useId();
const commissionMode = computed(() => {
  if (execution.value.round_turn_commission) return 'round_turn';
  return execution.value.commission_bps === 0 ? 'none' : 'bps';
});
function setCommission(mode: string) {
  if (mode === 'round_turn') {
    execution.value.commission_bps = 0;
    execution.value.round_turn_commission = { rate: 3.5, units_per_lot: 1 };
  } else {
    delete execution.value.round_turn_commission;
    execution.value.commission_bps = mode === 'bps' ? 1 : 0;
  }
  emit('change', 'commission_bps');
}
</script>
<template>
  <label
    >Commission type<BaseSelect
      :value="commissionMode"
      aria-label="Commission type"
      :clearable="false"
      :options="[
        { label: 'None', value: 'none' },
        { label: 'Percentage of traded value', value: 'bps' },
        {
          label: 'Fixed per contract or lot (round turn)',
          value: 'round_turn',
        },
      ]"
      @update:value="setCommission"
  /></label>
  <div
    class="fixed-values"
    v-if="execution.round_turn_commission"
  >
    <div
      class="fixed-field"
      v-for="field in ['rate', 'units_per_lot'] as const"
      :key="field"
      :data-setup-field="field"
    >
      <div class="field-heading">
        <label :for="`${fieldId}-${field}`">{{
          field === 'rate' ? 'Round-turn fee' : 'Units per lot'
        }}</label>
        <BacktestFieldHelp
          :label="field === 'rate' ? 'round-turn fee' : 'units per lot'"
        >
          <p v-if="field === 'rate'"
            >The total commission for opening and closing one contract or lot,
            measured in the instrument’s settlement currency. A $3.50 round-turn
            fee costs $1.75 on entry and $1.75 on exit for one lot.</p
          >
          <p v-else
            >The number of position units that count as one lot for commission.
            At 100,000 units per lot, a 50,000-unit trade pays half the per-lot
            fee. A value of 1 means the position size already counts contracts
            or lots.</p
          >
        </BacktestFieldHelp>
      </div>
      <n-input-number
        v-model:value="execution.round_turn_commission[field]"
        :input-props="{ id: `${fieldId}-${field}` }"
        :min="0"
        :status="errors[field] ? 'error' : undefined"
        @update:value="emit('change', field)"
      />
      <small
        v-if="errors[field]"
        role="alert"
        >{{ errors[field] }}</small
      >
    </div>
  </div>
  <label
    v-else-if="commissionMode === 'bps'"
    data-setup-field="commission_bps"
  >
    Commission (bps)
    <n-input-number
      v-model:value="execution.commission_bps"
      :min="0"
      :status="errors.commission_bps ? 'error' : undefined"
      :input-props="{
        'aria-label': 'Commission (bps)',
        'aria-invalid': !!errors.commission_bps,
        'aria-describedby': errors.commission_bps
          ? 'commission_bps-error'
          : undefined,
      }"
      @update:value="emit('change', 'commission_bps')"
    />
    <small
      v-if="errors.commission_bps"
      id="commission_bps-error"
      role="alert"
      >{{ errors.commission_bps }}</small
    >
  </label>
</template>
<style scoped>
label,
.fixed-field {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 7px;
  font-size: var(--design-text-secondary);
}
.field-heading {
  display: flex;
  align-items: center;
  gap: 6px;
}
.fixed-values {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
</style>
