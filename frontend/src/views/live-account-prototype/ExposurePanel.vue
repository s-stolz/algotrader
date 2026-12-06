<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import type { Account, Exposure } from './accounts';
import { format } from './accounts';
import { submit, waitingOnBroker } from './commands';
const props = defineProps<{ account: Account; outcome: string }>();
const tab = ref('Positions');
const selected = ref<string[]>([]);
const reviewing = ref(false);
const quantity = ref(0);
const isOrder = computed(() => tab.value === 'Pending orders');
const rows = computed(() =>
  isOrder.value ? props.account.orders : props.account.positions,
);
const chosen = computed(() =>
  rows.value.filter((row) => selected.value.includes(row.id)),
);
const isPartial = computed(() => !isOrder.value && chosen.value.length === 1);
const ready = computed(() =>
  ['Ready', 'Checking ownership'].includes(props.account.connection),
);
function locked(row: Exposure) {
  return (
    !ready.value ||
    props.account.commands.some(
      (item) => item.id === row.id && waitingOnBroker(item),
    ) ||
    (props.account.connection === 'Checking ownership' &&
      row.symbol === props.account.symbol)
  );
}
function review() {
  quantity.value = chosen.value[0]?.units ?? 0;
  reviewing.value = true;
}
function confirm() {
  if (!ready.value || chosen.value.some(locked)) return;
  chosen.value.forEach((row, i) => {
    const outcome =
      props.outcome === 'Mixed'
        ? i % 2
          ? 'Reject'
          : 'Confirm'
        : props.outcome;
    submit(
      props.account,
      row,
      isPartial.value ? quantity.value : row.units,
      isOrder.value,
      outcome,
    );
  });
  selected.value = [];
  reviewing.value = false;
}
watch([tab, () => props.account, () => props.account.connection], () => {
  selected.value = [];
  reviewing.value = false;
});
</script>
<template>
  <section class="block exposure">
    <h2>Account activity</h2>
    <div class="tabs">
      <button
        v-for="name in ['Positions', 'Pending orders', 'Deals']"
        :key="name"
        :aria-pressed="tab === name"
        @click="tab = name"
        >{{ name }}
        <span v-if="name !== 'Deals'">{{
          name === 'Positions'
            ? account.positions.length
            : account.orders.length
        }}</span></button
      >
    </div>
    <ul v-if="tab === 'Deals'"
      ><li
        v-for="(deal, i) in account.deals"
        :key="i"
        >{{ deal }}</li
      ></ul
    >
    <template v-else>
      <div class="scroll"
        ><table>
          <thead
            ><tr
              ><th></th><th>Instrument</th><th>Side</th><th>Units</th
              ><th>Origin</th><th>Managed by</th
              ><th v-if="!isOrder">P&amp;L</th></tr
            ></thead
          >
          <tbody
            ><tr
              v-for="row in rows"
              :key="row.id"
            >
              <td
                ><input
                  v-model="selected"
                  type="checkbox"
                  :value="row.id"
                  :disabled="locked(row) || reviewing"
                  :aria-label="'Select ' + row.id"
              /></td>
              <td
                ><b>{{ row.symbol }}</b
                ><small>{{ row.id }}</small></td
              ><td>{{ row.side }}</td
              ><td>{{ format(row.units) }}</td>
              <td>{{
                account.connection === 'Checking ownership' &&
                row.symbol === account.symbol
                  ? 'Checking attribution'
                  : row.origin
              }}</td>
              <td>{{
                account.connection === 'Checking ownership' &&
                row.symbol === account.symbol
                  ? 'Checking ownership'
                  : row.manager
              }}</td>
              <td
                v-if="!isOrder"
                :class="row.pnl < 0 ? 'loss' : 'gain'"
                >{{ format(row.pnl) }}</td
              >
            </tr></tbody
          >
        </table></div
      >
      <p v-if="!rows.length"
        >No {{ isOrder ? 'pending orders' : 'open positions' }}.</p
      >
      <button
        v-if="!reviewing"
        :disabled="!chosen.length || !ready || chosen.some(locked)"
        @click="review"
        >{{
          isOrder ? 'Cancel selected orders' : 'Close selected positions'
        }}</button
      >
      <form
        v-else
        class="review"
        @submit.prevent="confirm"
      >
        <b
          >Review {{ isOrder ? 'cancellation' : 'close' }} ·
          {{ account.identity }}</b
        >
        <div
          v-for="row in chosen"
          :key="row.id"
          >{{ row.id }} · {{ row.symbol }} · {{ row.side }} ·
          {{ format(isPartial ? quantity : row.units) }} units</div
        >
        <label v-if="isPartial"
          >Units to close
          <input
            v-model.number="quantity"
            type="number"
            min="1"
            :max="chosen[0].units"
            step="1"
            required
        /></label>
        <div
          ><button
            type="submit"
            class="primary"
            >Confirm {{ isOrder ? 'cancellation' : 'close' }}</button
          >
          <button
            type="button"
            @click="reviewing = false"
            >Back</button
          ></div
        >
      </form>
    </template>
    <div
      v-if="account.commands.length"
      class="results"
      role="status"
      ><h3>Command results</h3
      ><div
        v-for="(cmd, i) in account.commands"
        :key="i"
        >{{ cmd.id }} · {{ cmd.action }} {{ format(cmd.units) }} ·
        <b>{{ cmd.status }}</b></div
      ></div
    >
  </section>
</template>
