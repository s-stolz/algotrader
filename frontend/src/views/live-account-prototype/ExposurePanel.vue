<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import {
  NButton,
  NIcon,
  NModal,
  NInputNumber,
  NFormItem,
  NEmpty,
} from 'naive-ui';
import CloseOutline from '@vicons/ionicons5/es/CloseOutline';
import EllipsisHorizontal from '@vicons/ionicons5/es/EllipsisHorizontal';
import BaseDataTable from '@/components/Common/BaseDataTable.vue';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { type Account, type Exposure, format } from './accounts';
import { submit, waitingOnBroker } from './commands';
const props = defineProps<{ account: Account; tab: string; outcome: string }>();
const orders = computed(() => props.tab === 'Pending orders');
const rows = computed(() =>
  orders.value ? props.account.orders : props.account.positions,
);
const action = computed(() => (orders.value ? 'Cancel' : 'Close'));
const dialog = ref(false);
const batch = ref(false);
const ids = ref<string[]>([]);
const units = ref<number | null>(null);
const chosen = computed(() =>
  rows.value.filter((row) => ids.value.includes(row.id)),
);
const quantityInput = computed(() => !orders.value && !batch.value);
const results = computed(() =>
  props.account.commands.filter((cmd) => cmd.action === action.value),
);
function uncertain(row: Exposure) {
  return (
    props.account.connection === 'Checking ownership' &&
    row.symbol === props.account.symbol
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
function review(row?: Exposure) {
  batch.value = !row;
  ids.value = row ? [row.id] : [];
  units.value = row?.units ?? null;
  dialog.value = true;
}
const permitted = computed(
  () =>
    chosen.value.length > 0 &&
    chosen.value.length === ids.value.length &&
    !chosen.value.some(locked) &&
    (!quantityInput.value ||
      (Number.isInteger(units.value) &&
        Number(units.value) > 0 &&
        Number(units.value) <= chosen.value[0].units)),
);
function confirm() {
  if (!permitted.value) return;
  chosen.value.forEach((row, i) =>
    submit(
      props.account,
      row,
      quantityInput.value ? Number(units.value) : row.units,
      orders.value,
      props.outcome === 'Mixed'
        ? i % 2
          ? 'Reject'
          : 'Confirm'
        : props.outcome,
    ),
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
        <th class="action-cell"
          ><n-button
            quaternary
            circle
            size="tiny"
            :disabled="rows.filter((r) => !locked(r)).length < 2"
            :title="
              orders ? 'Cancel multiple orders' : 'Close multiple positions'
            "
            :aria-label="
              orders ? 'Cancel multiple orders' : 'Close multiple positions'
            "
            @click="review()"
            ><template #icon
              ><n-icon
                :component="
                  EllipsisHorizontal
                " /></template></n-button></th></tr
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
  <n-modal
    v-model:show="dialog"
    preset="card"
    class="command-dialog"
    :title="
      orders
        ? 'Cancel pending order' + (batch ? 's' : '')
        : 'Close position' + (batch ? 's' : '')
    "
    :style="{ width: 'min(440px, 94vw)' }"
  >
    <p class="dialog-account">{{ account.identity }} · {{ account.mode }}</p>
    <n-form-item
      v-if="batch"
      :label="orders ? 'Orders' : 'Positions'"
      :show-feedback="false"
      ><BaseSelect
        v-model:value="ids"
        multiple
        :options="
          rows.map((r) => ({
            label: r.id + ' · ' + r.symbol,
            value: r.id,
            disabled: locked(r),
          }))
        "
    /></n-form-item>
    <div
      v-for="row in chosen"
      :key="row.id"
      class="review-line"
      ><b>{{ row.symbol }}</b
      ><span>{{ row.id }} · {{ row.side }}</span
      ><span>{{ format(row.units) }} units</span></div
    >
    <n-form-item
      v-if="quantityInput && chosen.length"
      label="Units to close"
      :show-feedback="false"
      ><n-input-number
        v-model:value="units"
        aria-label="Units to close"
        :min="1"
        :max="chosen[0].units"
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
  </n-modal>
</template>
