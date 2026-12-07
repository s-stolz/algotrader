<script setup lang="ts">
import { computed, inject } from 'vue';
import { NButton } from 'naive-ui';
import { registration } from './bot-flow/strategyCatalog';
import StatusTag from './StatusTag.vue';
import type { Account, Bot } from './accounts';
import { botFlowKey, startReason } from './bot-flow/review';
const props = defineProps<{ account: Account; bot: Bot }>();
const flow = inject(botFlowKey)!;
const blocked = computed(() =>
  props.bot.running ? '' : startReason(props.account, props.bot),
);
</script>
<template>
  <tr>
    <td class="bot-name"
      ><b>{{ bot.name }}</b
      ><small>{{
        registration(bot.strategy)?.display_name ?? bot.strategy
      }}</small></td
    >
    <td class="bot-instrument">{{ bot.symbol }}</td
    ><td class="bot-timeframe">{{ bot.timeframe }}</td>
    <td class="bot-status"
      ><div class="bot-states">
        <StatusTag
          :label="bot.running ? 'Running' : 'Stopped'"
          :tone="bot.running ? 'success' : 'default'"
          :detail="account.identity"
        />
        <StatusTag
          v-if="blocked || bot.waiting"
          :label="blocked ? 'Start blocked' : 'Waiting for flat'"
          tone="warning"
          :detail="
            blocked || 'Waiting for a fresh signal after the instrument clears.'
          "
        /> </div
    ></td>
    <td class="bot-action-cell"
      ><div class="bot-actions">
        <n-button
          size="small"
          @click="flow.inspect(bot, 'configuration')"
          >View configuration</n-button
        >
        <n-button
          size="small"
          :disabled="!!blocked"
          @click="flow.inspect(bot, bot.running ? 'stop' : 'start')"
          >{{ bot.running ? 'Stop Bot' : 'Start Bot' }}</n-button
        >
      </div></td
    >
  </tr>
</template>
