<script setup lang="ts">
import BaseDataTable from '@/components/Common/BaseDataTable.vue';
import BotRow from './BotRow.vue';
import type { Account } from './accounts';
defineProps<{ account: Account; outcome: string }>();
</script>
<template>
  <BaseDataTable
    class="bot-table"
    size="small"
  >
    <thead
      ><tr
        ><th>Bot</th><th>Instrument</th><th>Timeframe</th><th>Status</th
        ><th class="bot-action-cell">Actions</th></tr
      ></thead
    >
    <tbody
      ><BotRow
        v-for="bot in account.bots"
        :key="bot.name"
        :account="account"
        :bot="bot"
        :outcome="outcome"
    /></tbody>
  </BaseDataTable>
</template>
