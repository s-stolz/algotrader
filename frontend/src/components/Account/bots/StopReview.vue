<script setup lang="ts">
import { computed } from 'vue';
import { NCheckbox } from 'naive-ui';
import type { Bot } from './botConfiguration';
import { placesOrders } from './botRisk';
import { pendingEntries } from './stopEntries';

const props = defineProps<{ bot: Bot; pending: boolean }>();
const cancel = defineModel<boolean>({ required: true });
const entries = computed(() => pendingEntries(props.bot.history![0]));
</script>
<template>
  <h3>Execution {{ bot.history?.length }}</h3>
  <p>
    {{
      placesOrders(bot) && !bot.open_positions
        ? 'Position details unavailable. Positions stay open.'
        : bot.open_positions?.length === 1
          ? '1 managed position stays open.'
          : (bot.open_positions?.length ?? 0) + ' managed positions stay open.'
    }}
    Any existing broker protections remain unchanged. Active strategy management
    ends.
  </p>
  <p
    v-for="position in bot.open_positions"
    :key="position.id"
  >
    {{ position.id }} · {{ position.side }} {{ position.quantity }}
    {{ bot.configuration.symbol }}
  </p>
  <template v-if="entries.length">
    <p>Pending entries · {{ entries.length }}</p>
    <p
      v-for="entry in entries"
      :key="entry.command_id"
    >
      {{ entry.order_id ?? 'Awaiting order ID' }} · {{ entry.side }}
      {{ entry.remaining ?? entry.quantity }} {{ bot.configuration.symbol }} ·
      {{ entry.status === 'partial' ? 'partially filled' : entry.status }}
    </p>
    <n-checkbox
      v-model:checked="cancel"
      :disabled="pending"
    >
      Cancel this execution’s pending entries
    </n-checkbox>
    <p v-if="!cancel">
      Retained entries can fill after Stop under execution
      {{ bot.history?.length }}.
      <template v-if="entries.some((entry) => entry.oco_group)">
        A fill still triggers a request to cancel linked orders. Both can fill
        before cancellation.
      </template>
    </p>
  </template>
  <p v-else>No pending entries for this execution.</p>
</template>
