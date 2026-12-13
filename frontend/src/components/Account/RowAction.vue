<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { NButton, NIcon, NModal, NInput, NFormItem } from 'naive-ui';
import AddOutline from '@vicons/ionicons5/es/AddOutline';
import RemoveOutline from '@vicons/ionicons5/es/RemoveOutline';
import CloseOutline from '@vicons/ionicons5/es/CloseOutline';
import { designCssProperties } from '@/design/cssProperties';
import type { Account, Activity } from './useAccount';
import type { Review } from './useManualActions';

const props = defineProps<{
  account: Account;
  row: Activity;
  action: Review['action'];
  disabled: boolean;
  orderKind?: string;
}>();
const emit = defineEmits<{ submit: [review: Review] }>();
const review = ref<Review | null>(null);
const units = ref('');
const cancel = computed(() => props.action === 'cancel');
const label = computed(() => (cancel.value ? 'Cancel' : 'Close'));
watch(
  () =>
    [
      props.account.accountId,
      props.account.environment,
      props.row.id,
      props.row.instrumentId,
      props.row.side,
      props.row.quantity,
      props.action,
      props.disabled,
    ] as const,
  (current, previous) => {
    if (current.some((part, i) => part !== previous[i])) review.value = null;
  },
  { flush: 'sync' },
);
function open() {
  const { account, row, action } = props;
  units.value = row.quantity;
  review.value = {
    accountId: account.accountId,
    environment: account.environment,
    row: { ...row },
    action,
    quantity: null,
  };
}
function hundredths(value: string) {
  if (!/^[0-9]{1,17}(\.[0-9]{1,2})?$/.test(value)) return 0n;
  const [whole, fraction = ''] = value.split('.');
  return BigInt(whole + fraction.padEnd(2, '0'));
}
function adjust(delta: bigint) {
  const size = hundredths(units.value) + delta;
  if (size <= 0n || size > hundredths(props.row.quantity)) return;
  units.value =
    String(size / 100n) + '.' + String(size % 100n).padStart(2, '0');
}
const permitted = computed(
  () =>
    !props.disabled &&
    (cancel.value ||
      (hundredths(units.value) > 0n &&
        hundredths(units.value) <= hundredths(props.row.quantity))),
);
function confirm() {
  if (!review.value || !permitted.value) return;
  emit('submit', {
    ...review.value,
    quantity: cancel.value ? null : units.value,
  });
  review.value = null;
}
</script>
<template>
  <n-button
    quaternary
    circle
    size="small"
    :title="label + ' ' + row.symbol"
    :aria-label="label + ' ' + row.id"
    :disabled="disabled"
    @click="open"
  >
    <template #icon><n-icon :component="CloseOutline" /></template>
  </n-button>
  <n-modal
    :show="!!review"
    :style="designCssProperties"
    preset="card"
    class="command-dialog base-step-modal"
    :title="cancel ? 'Cancel pending order' : 'Close position'"
    @update:show="review = null"
  >
    <p class="dialog-account"
      >{{ account.broker }} · {{ account.accountId }} ·
      {{ account.environment }} · {{ account.mode }}</p
    >
    <div class="review-line"
      ><b>{{ row.symbol }}</b
      ><span v-if="cancel"
        >O-{{ row.id }} · {{ row.side === 'BUY' ? 'Buy' : 'Sell' }}
        {{ orderKind }}</span
      >
      <span v-else>{{ row.id }} · {{ row.side }}</span
      ><span>{{ row.quantity }} units</span></div
    >
    <n-form-item
      v-if="!cancel"
      label="Units to close"
      :show-feedback="false"
    >
      <n-input
        v-model:value="units"
        :input-props="{ 'aria-label': 'Units to close', inputmode: 'decimal' }"
        :status="permitted ? undefined : 'error'"
      >
        <template #suffix>
          <n-button
            text
            aria-label="Decrease by 0.01"
            :disabled="hundredths(units) <= 1n"
            @click="adjust(-1n)"
          >
            <n-icon :component="RemoveOutline" />
          </n-button>
          <n-button
            text
            aria-label="Increase by 0.01"
            :disabled="hundredths(units) >= hundredths(row.quantity)"
            @click="adjust(1n)"
          >
            <n-icon :component="AddOutline" />
          </n-button>
        </template>
      </n-input>
    </n-form-item>
    <template #footer
      ><div class="dialog-actions">
        <n-button @click="review = null">Back</n-button>
        <n-button
          type="primary"
          :disabled="!permitted"
          @click="confirm"
          >{{ cancel ? 'Confirm cancellation' : 'Confirm close' }}</n-button
        >
      </div></template
    >
  </n-modal>
</template>
<style>
.command-dialog .n-input {
  width: min(230px, 100%);
}
.command-dialog.base-step-modal.n-card {
  background: var(--design-color-panel);
  border: 1px solid var(--design-color-border);
  border-radius: var(--design-radius-panel);
  font-family: var(--design-font-ui);
  font-size: var(--design-text-body);
  height: auto;
  margin: auto;
  width: min(440px, calc(100vw - 32px));
  max-height: calc(100dvh - 48px);
  overflow: auto;
}
.command-dialog .dialog-account {
  margin: 0 0 14px;
  color: var(--design-color-muted);
}
.command-dialog .review-line,
.command-dialog .dialog-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.command-dialog .review-line {
  padding: 8px 0 12px;
}
.command-dialog .review-line span:last-child {
  margin-left: auto;
}
.command-dialog .dialog-actions {
  justify-content: flex-end;
}
</style>
