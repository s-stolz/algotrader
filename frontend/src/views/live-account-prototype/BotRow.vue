<script setup lang="ts">
import { ref, watch, computed } from 'vue';
import type { Account, Bot } from './accounts';
import {
  NButton,
  NModal,
  NCheckbox,
  NDescriptions,
  NDescriptionsItem,
} from 'naive-ui';
import StatusTag from './StatusTag.vue';
import { stop, hasUnsettledBotInstrumentCommand } from './commands';
const props = defineProps<{ account: Account; bot: Bot; outcome: string }>();
const configurationOpen = ref(false);
const review = ref(false);
const cancelEntries = ref(true);

const exposures = computed(() =>
  [...props.account.positions, ...props.account.orders].filter(
    (row) => row.symbol === props.bot.symbol,
  ),
);
const startBlocked = computed(
  () =>
    !props.bot.running &&
    props.account.mode === 'Netted' &&
    (exposures.value.length > 0 ||
      hasUnsettledBotInstrumentCommand(props.account, props.bot.symbol)),
);
const permitted = computed(
  () =>
    (props.account.connection === 'Ready' ||
      (props.account.connection === 'Checking ownership' &&
        props.account.recoverySymbol !== props.bot.symbol)) &&
    !startBlocked.value,
);
watch([() => props.account, () => props.account.connection], () => {
  review.value = false;
  configurationOpen.value = false;
});
function confirm() {
  if (!permitted.value) return;
  if (props.bot.running)
    stop(props.account, props.bot, cancelEntries.value, props.outcome);
  else {
    props.bot.running = true;
    props.bot.run++;
    props.bot.history.unshift(
      'Execution ' + props.bot.run + ' · Started · Waiting for a fresh signal',
    );
  }
  review.value = false;
}

const context = computed(() => {
  if (
    props.account.connection === 'Checking ownership' &&
    props.bot.symbol === props.account.recoverySymbol
  )
    return {
      label: 'Checking ownership',
      detail:
        'Ownership is being reconciled before commands for this instrument resume.',
    };
  if (props.bot.waiting)
    return {
      label: 'Waiting for flat',
      detail:
        'Manual management. Waiting for the instrument to clear before the next fresh signal.',
    };
  if (startBlocked.value)
    return {
      label: 'Start blocked',
      detail:
        'Start requires a flat instrument, zero pending orders and settled commands.',
    };
  return null;
});
</script>
<template>
  <tr>
    <td class="bot-name"
      ><b>{{ bot.name }}</b
      ><small>{{ bot.strategy }}</small></td
    >
    <td class="bot-instrument">{{ bot.symbol }}</td
    ><td class="bot-timeframe">{{ bot.timeframe }}</td>
    <td class="bot-status"
      ><div class="bot-states">
        <StatusTag
          :label="bot.running ? 'Running' : 'Stopped'"
          :tone="bot.running ? 'success' : 'default'"
          :detail="
            bot.running
              ? 'The current Bot Execution is active on ' +
                account.identity +
                '.'
              : 'The saved Bot is stopped. Starting it creates a new execution.'
          "
        />
        <StatusTag
          v-if="context"
          v-bind="context"
          tone="warning"
        /> </div
    ></td>
    <td class="bot-action-cell"
      ><div class="bot-actions">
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
          >{{ bot.running ? 'Stop Bot' : 'Start Bot' }}</n-button
        >
      </div>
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
          <n-descriptions-item label="Bot">{{ bot.name }}</n-descriptions-item>
          <n-descriptions-item label="Trading account"
            >{{ account.identity }} · {{ account.mode }}</n-descriptions-item
          >
          <n-descriptions-item label="Instrument">{{
            bot.symbol
          }}</n-descriptions-item>
          <n-descriptions-item label="Timeframe">{{
            bot.timeframe
          }}</n-descriptions-item>
          <n-descriptions-item label="Strategy"
            >{{ bot.strategy }} · v{{ bot.version }}</n-descriptions-item
          >
          <n-descriptions-item
            v-for="param in bot.parameters"
            :key="param.label"
            :label="param.label"
            >{{ param.value }}</n-descriptions-item
          >
          <n-descriptions-item label="Sizing">{{
            bot.sizing
          }}</n-descriptions-item>
        </n-descriptions>
      </n-modal>
      <n-modal
        v-model:show="review"
        preset="card"
        :title="bot.running ? 'Stop Bot' : 'Start Bot'"
        :style="{ width: 'min(440px, 94vw)' }"
      >
        <strong>{{ bot.name }}</strong
        ><p>{{ account.identity }} · {{ bot.symbol }} · {{ bot.timeframe }}</p>
        <template v-if="bot.running">
          <p
            >Active management ends.
            {{
              account.positions.filter((row) => row.manager === bot.name).length
            }}
            managed positions stay open with broker protections.</p
          >
          <n-checkbox
            v-if="account.orders.some((row) => row.manager === bot.name)"
            v-model:checked="cancelEntries"
            >Cancel this execution’s pending entries</n-checkbox
          >
          <p v-if="!cancelEntries">Retained entries can fill after Stop.</p>
        </template>
        <p v-else
          >{{ bot.strategy }} v{{ bot.version }} · {{ bot.sizing }}. Start a new
          execution and wait for a fresh signal.</p
        >
        <template #footer
          ><div class="dialog-actions"
            ><n-button @click="review = false">Back</n-button
            ><n-button
              type="primary"
              :disabled="!permitted"
              @click="confirm"
              >{{ bot.running ? 'Confirm Stop' : 'Confirm Start' }}</n-button
            ></div
          ></template
        >
      </n-modal>
    </td>
  </tr>
</template>
