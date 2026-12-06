<script setup lang="ts">
import { ref, watch, computed } from 'vue';
import type { Account } from './accounts';
import { NButton, NModal, NCheckbox, NTag, NList, NListItem } from 'naive-ui';
import { stop, hasUnsettledBotInstrumentCommand } from './commands';
const props = defineProps<{ account: Account; outcome: string }>();
const review = ref(false);
const cancelEntries = ref(true);

const exposures = computed(() =>
  [...props.account.positions, ...props.account.orders].filter(
    (row) => row.symbol === props.account.symbol,
  ),
);
const startBlocked = computed(
  () =>
    !props.account.running &&
    props.account.mode === 'Netted' &&
    (exposures.value.length > 0 ||
      hasUnsettledBotInstrumentCommand(props.account)),
);
const permitted = computed(
  () => props.account.connection === 'Ready' && !startBlocked.value,
);
watch([() => props.account, () => props.account.connection], () => {
  review.value = false;
});
function confirm() {
  if (!permitted.value) return;
  if (props.account.running)
    stop(
      props.account,
      cancelEntries.value,
      props.outcome === 'Mixed' ? 'Confirm' : props.outcome,
    );
  else {
    props.account.running = true;
    props.account.run++;
    props.account.history.unshift(
      'Execution ' +
        props.account.run +
        ' · Started · Waiting for a fresh signal',
    );
  }
  review.value = false;
}
</script>
<template>
  <div class="bot-summary">
    <div
      ><h3>{{ account.bot }}</h3
      ><small
        >{{ account.symbol }} · 15 min · Execution
        {{ String(account.run).padStart(2, '0') }}</small
      ></div
    >
    <n-tag
      size="small"
      :bordered="false"
      :type="account.running ? 'success' : 'default'"
      >{{ account.running ? 'Running' : 'Stopped' }}</n-tag
    >
    <div class="bot-account"
      ><small>Trading account</small>{{ account.identity }}</div
    >
    <n-button
      size="small"
      :disabled="!permitted"
      @click="
        review = true;
        cancelEntries = true;
      "
      >{{ account.running ? 'Stop Bot' : 'Start Bot' }}</n-button
    >
  </div>
  <p
    v-if="account.connection === 'Checking ownership'"
    class="notice"
    >Checking ownership before strategy commands resume.</p
  >
  <p
    v-else-if="account.waiting"
    class="notice"
    >Manual management. Waiting for the instrument to clear before the next
    fresh signal.</p
  >
  <p
    v-if="startBlocked"
    class="notice"
    >Start requires a flat instrument, zero pending orders and settled
    commands.</p
  >
  <div class="bot-history"
    ><small>Execution history</small
    ><n-list size="small"
      ><n-list-item
        v-for="(event, i) in account.history"
        :key="i"
        >{{ event }}</n-list-item
      ></n-list
    ></div
  >
  <n-modal
    v-model:show="review"
    preset="card"
    :title="account.running ? 'Stop Bot' : 'Start Bot'"
    :style="{ width: 'min(440px, 94vw)' }"
  >
    <strong>{{ account.bot }}</strong
    ><p>{{ account.identity }} · {{ account.symbol }} · 15 min</p>
    <template v-if="account.running">
      <p
        >Active management ends.
        {{
          account.positions.filter((row) => row.manager === account.bot).length
        }}
        managed positions stay open with broker protections.</p
      >
      <n-checkbox
        v-if="account.orders.some((row) => row.manager === account.bot)"
        v-model:checked="cancelEntries"
        >Cancel this execution’s pending entries</n-checkbox
      >
      <p v-if="!cancelEntries">Retained entries can fill after Stop.</p>
    </template>
    <p v-else
      >Strategy v1 · 1% equity sizing. Start a new execution and wait for a
      fresh signal.</p
    >
    <template #footer
      ><div class="dialog-actions"
        ><n-button @click="review = false">Back</n-button
        ><n-button
          type="primary"
          :disabled="!permitted"
          @click="confirm"
          >{{ account.running ? 'Confirm Stop' : 'Confirm Start' }}</n-button
        ></div
      ></template
    >
  </n-modal>
</template>
