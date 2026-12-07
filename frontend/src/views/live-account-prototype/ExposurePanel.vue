<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { NButton, NIcon, NInputNumber, NFormItem, NEmpty } from 'naive-ui';
import CloseOutline from '@vicons/ionicons5/es/CloseOutline';
import BaseStepModal from '@/components/Common/BaseStepModal.vue';
import BaseDataTable from '@/components/Common/BaseDataTable.vue';
import { type Account, type Exposure, format } from './accounts';
import { submit, waitingOnBroker } from './commands';
const props = defineProps<{ account: Account; tab: string; outcome: string }>();
const orders = computed(() => props.tab === 'Pending orders');
const rows = computed(() =>
  orders.value ? props.account.orders : props.account.positions,
);
const action = computed(() => (orders.value ? 'Cancel' : 'Close'));
const dialog = ref(false);
const rowId = ref<string | null>(null);
const units = ref<number | null>(null);
const selected = computed(() =>
  rows.value.find((row) => row.id === rowId.value),
);
const results = computed(() =>
  props.account.commands.filter((cmd) => cmd.action === action.value),
);
function uncertain(row: Exposure) {
  return (
    props.account.connection === 'Checking ownership' &&
    row.symbol === props.account.recoverySymbol
  );
}
function locked(row: Exposure) {
  return (
    !['Ready', 'Checking ownership'].includes(props.account.connection) ||
    uncertain(row) ||
    props.account.commands.some(
      (cmd) => cmd.id === row.id && waitingOnBroker(cmd),
    )
  );
}
function review(row: Exposure) {
  rowId.value = row.id;
  units.value = row.units;
  dialog.value = true;
}
const permitted = computed(
  () =>
    selected.value &&
    !locked(selected.value) &&
    (orders.value ||
      (Number.isInteger(units.value) &&
        Number(units.value) > 0 &&
        Number(units.value) <= selected.value.units)),
);
function confirm() {
  const row = selected.value;
  if (!row || !permitted.value) return;
  submit(
    props.account,
    row,
    orders.value ? row.units : Number(units.value),
    orders.value,
    props.outcome,
  );
  dialog.value = false;
}
watch([() => props.account, () => props.account.connection], () => {
  dialog.value = false;
});
</script>
<template>
  <BaseDataTable
    size="small"
    :scroll-x="740"
  >
    <thead
      ><tr
        ><th>Instrument</th><th>{{ orders ? 'Order type' : 'Side' }}</th
        ><th class="num">Units</th
        ><th class="num">{{ orders ? 'Limit price' : 'Entry price' }}</th
        ><th
          v-if="!orders"
          class="num"
          >P&amp;L (USD)</th
        ><th>Origin</th><th>Managed by</th>
        <th
          class="action-cell"
          aria-label="Row action"
        ></th></tr
    ></thead>
    <tbody
      ><tr
        v-for="row in rows"
        :key="row.id"
      >
        <td
          ><b>{{ row.symbol }}</b
          ><small>{{ row.id }}</small></td
        ><td>{{ row.side }}</td
        ><td class="num">{{ format(row.units) }}</td
        ><td class="num">{{
          row.price.toFixed(row.symbol.endsWith('JPY') ? 3 : 5)
        }}</td>
        <td
          v-if="!orders"
          class="num"
          :class="row.pnl < 0 ? 'loss' : 'gain'"
          >{{ row.pnl > 0 ? '+' : '' }}{{ format(row.pnl) }}</td
        >
        <td>{{ uncertain(row) ? 'Checking attribution' : row.origin }}</td
        ><td>{{ uncertain(row) ? 'Checking ownership' : row.manager }}</td>
        <td class="action-cell"
          ><n-button
            quaternary
            circle
            size="small"
            :title="action + ' ' + row.symbol"
            :aria-label="action + ' ' + row.id"
            :disabled="locked(row)"
            @click="review(row)"
            ><template #icon
              ><n-icon :component="CloseOutline" /></template></n-button
        ></td> </tr
    ></tbody>
  </BaseDataTable>
  <n-empty
    v-if="!rows.length"
    class="drawer-empty"
    :description="orders ? 'No pending orders.' : 'No open positions.'"
  />
  <div
    v-if="results.length"
    class="command-results"
    role="status"
    ><div
      v-for="(cmd, i) in results"
      :key="i"
      >{{ cmd.symbol }} · {{ cmd.id }} · {{ cmd.action }}
      {{ format(cmd.units) }} <b>{{ cmd.status }}</b></div
    ></div
  >
  <BaseStepModal
    v-model:show="dialog"
    mask-closable
    class="command-dialog"
    :title="orders ? 'Cancel pending order' : 'Close position'"
  >
    <p class="dialog-account">{{ account.identity }} · {{ account.mode }}</p>
    <div
      v-if="selected"
      class="review-line"
      ><b>{{ selected.symbol }}</b
      ><span>{{ selected.id }} · {{ selected.side }}</span
      ><span>{{ format(selected.units) }} units</span></div
    >
    <n-form-item
      v-if="!orders && selected"
      label="Units to close"
      :show-feedback="false"
      ><n-input-number
        v-model:value="units"
        aria-label="Units to close"
        :min="1"
        :max="selected.units"
        :precision="0"
    /></n-form-item>
    <template #footer
      ><div class="dialog-actions"
        ><n-button @click="dialog = false">Back</n-button
        ><n-button
          type="primary"
          :disabled="!permitted"
          @click="confirm"
          >{{ orders ? 'Confirm cancellation' : 'Confirm close' }}</n-button
        ></div
      ></template
    >
  </BaseStepModal>
</template>
