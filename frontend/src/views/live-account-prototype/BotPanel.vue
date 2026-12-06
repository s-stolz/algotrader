<script setup lang="ts">
import { ref, watch, computed } from 'vue';
import type { Account } from './accounts';
import {
  NButton,
  NModal,
  NCheckbox,
  NTag,
  NDescriptions,
  NDescriptionsItem,
} from 'naive-ui';
import { stop, hasUnsettledBotInstrumentCommand } from './commands';
const props = defineProps<{ account: Account; outcome: string }>();
const configurationOpen = ref(false);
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
  configurationOpen.value = false;
});
function confirm() {
  if (!permitted.value) return;
  if (props.account.running)
    stop(props.account, cancelEntries.value, props.outcome);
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
  <section class="bot-overview">
    <div class="bot-summary">
      <h3>{{ account.bot }}</h3>
      <n-tag
        size="small"
        :bordered="false"
        :type="account.running ? 'success' : 'default'"
        >{{ account.running ? 'Running' : 'Stopped' }}</n-tag
      >
      <div class="bot-actions">
        <n-button
          size="small"
          @click="configurationOpen = true"
          >View configuration</n-button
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
    </div>
    <dl class="bot-facts">
      <div
        ><dt>Trading account</dt><dd>{{ account.identity }}</dd></div
      >
      <div
        ><dt>Instrument</dt><dd>{{ account.symbol }}</dd></div
      >
      <div
        ><dt>Timeframe</dt><dd>{{ account.timeframe }}</dd></div
      >
    </dl>
  </section>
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
  <n-modal
    v-model:show="configurationOpen"
    preset="card"
    title="Bot configuration"
    :style="{ width: 'min(490px, 94vw)' }"
  >
    <n-descriptions
      :column="1"
      label-placement="left"
      bordered
      size="small"
    >
      <n-descriptions-item label="Bot">{{ account.bot }}</n-descriptions-item>
      <n-descriptions-item label="Trading account"
        >{{ account.identity }} · {{ account.mode }}</n-descriptions-item
      >
      <n-descriptions-item label="Instrument">{{
        account.symbol
      }}</n-descriptions-item>
      <n-descriptions-item label="Timeframe">{{
        account.timeframe
      }}</n-descriptions-item>
      <n-descriptions-item label="Strategy"
        >{{ account.strategy }} · v{{ account.version }}</n-descriptions-item
      >
      <n-descriptions-item
        v-for="param in account.parameters"
        :key="param.label"
        :label="param.label"
        >{{ param.value }}</n-descriptions-item
      >
      <n-descriptions-item label="Sizing">{{
        account.sizing
      }}</n-descriptions-item>
    </n-descriptions>
  </n-modal>
  <n-modal
    v-model:show="review"
    preset="card"
    :title="account.running ? 'Stop Bot' : 'Start Bot'"
    :style="{ width: 'min(440px, 94vw)' }"
  >
    <strong>{{ account.bot }}</strong
    ><p
      >{{ account.identity }} · {{ account.symbol }} ·
      {{ account.timeframe }}</p
    >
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
      >{{ account.strategy }} v{{ account.version }} · {{ account.sizing }}.
      Start a new execution and wait for a fresh signal.</p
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
