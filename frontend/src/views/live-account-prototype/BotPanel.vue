<script setup lang="ts">
import { ref, watch, computed } from 'vue';
import type { Account } from './accounts';
import { stop, hasUnsettledBotInstrumentCommand } from './commands';
const props = defineProps<{ account: Account; outcome: string }>();
const review = ref(false);
const cancelEntries = ref(true);
const history = ref(false);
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
  history.value = false;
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
  <section class="block bot">
    <h2>{{ account.bot }}</h2
    ><p
      ><strong class="status">{{
        account.running ? 'Running' : 'Stopped'
      }}</strong>
      · Execution {{ String(account.run).padStart(2, '0') }}</p
    >
    <small>Trading Account</small><b>{{ account.identity }}</b
    ><p>{{ account.symbol }} · 15 min</p>
    <p
      v-if="account.connection === 'Checking ownership'"
      class="warn"
      >Checking ownership before strategy commands resume.</p
    >
    <p
      v-else-if="account.connection === 'Disconnected'"
      class="warn"
      >Connection lost. Commands held for reconciliation.</p
    >
    <p
      v-else-if="account.waiting"
      class="warn"
      >Manual management. Waiting for the instrument to clear before the next
      fresh signal.</p
    >
    <p
      v-if="startBlocked"
      class="warn"
      >Start requires a flat instrument, zero pending orders and settled
      commands.</p
    >
    <button
      v-if="!review"
      :disabled="!permitted"
      @click="
        review = true;
        cancelEntries = true;
      "
      >{{ account.running ? 'Stop Bot' : 'Start Bot' }}</button
    >
    <div
      v-else
      class="review"
      ><b
        >{{ account.running ? 'Review Stop' : 'Review Start' }} ·
        {{ account.identity }}</b
      >
      <template v-if="account.running">
        <p
          >Active management ends.
          {{
            account.positions.filter((row) => row.manager === account.bot)
              .length
          }}
          managed positions stay open with broker protections.</p
        >
        <label v-if="account.orders.some((row) => row.manager === account.bot)"
          ><input
            v-model="cancelEntries"
            type="checkbox"
          />
          Cancel this execution’s pending entries</label
        >
        <p v-if="!cancelEntries">Retained entries can fill after Stop.</p>
      </template>
      <p v-else
        >{{ account.symbol }} · 15 min · {{ account.bot }} v1 · 1% equity
        sizing. Start a new execution and wait for a fresh signal.</p
      >
      <div
        ><button
          class="primary"
          @click="confirm"
          >{{ account.running ? 'Confirm Stop' : 'Confirm Start' }}</button
        >
        <button @click="review = false">Back</button></div
      >
    </div>
    <details
      :open="history"
      @toggle="history = ($event.target as HTMLDetailsElement).open"
      ><summary>Bot execution history</summary
      ><ul
        ><li
          v-for="(event, i) in account.history"
          :key="i"
          >{{ event }}</li
        ></ul
      ></details
    >
  </section>
</template>
